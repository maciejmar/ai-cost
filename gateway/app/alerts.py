"""Alerty: okno limitu abonamentu kończy się, a dużo puli zostaje niewykorzystane.

Co `alerts_interval_s` jedna replika (blokada w Redisie) sprawdza ostatnie odczyty kolektora
(gw_subscription_usage) i wysyła na Telegram wiadomość z propozycjami zadań z kolejki
(gw_work_tasks), którymi tę pulę można jeszcze wykorzystać. Każdy alert jest zapisywany
w gw_limit_alerts przed wysyłką, więc nie dubluje się przy kilku workerach ani po restarcie."""
from __future__ import annotations

import asyncio
import html
import json
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import structlog

from . import db, notify
from .config import get_settings
from .routers.subscriptions import present
from .security import decrypt_secret

log = structlog.get_logger().bind(service="gateway", component="alerts")

WARSAW = ZoneInfo("Europe/Warsaw")
LOCK_KEY = "gw:alerts:lock"
MAX_RETRIES = 3

# Klasa okna wg długości: short ≤ 6 h (okno 5 h), week ≤ 8 dni (tydzień), long — dłuższe (np. 30 dni w planie free).
# leads_min — ile minut przed resetem ostrzec (kilka progów = kilka przypomnień);
# min_remaining — ostrzegaj tylko, gdy niewykorzystane zostało co najmniej tyle % puli.
DEFAULT_RULES: dict[str, dict] = {
    "short": {"leads_min": [60], "min_remaining": 40},
    "week":  {"leads_min": [1440, 360], "min_remaining": 30},
    "long":  {"leads_min": [4320], "min_remaining": 50},
}
CLASS_LABEL = {"short": "okna kilkugodzinne", "week": "okna tygodniowe", "long": "okna dłuższe"}
TOOL = {"claude": "Claude Code", "chatgpt": "Codex"}
KIND_LABEL = {
    "spec": "specyfikacja", "build": "budowa", "test": "testy", "review": "przegląd",
    "deploy": "wdrożenie", "research": "research",
}
EFFORT_LABEL = {"S": "do 1 h", "M": "do 1 dnia", "L": "kilka dni"}


def window_class(seconds: int | None) -> str:
    if seconds and seconds <= 6 * 3600:
        return "short"
    if seconds and seconds <= 8 * 86400:
        return "week"
    return "long"


def merge_rules(custom: dict | str | None) -> dict[str, dict]:
    """Reguły użytkownika nałożone na domyślne; brakujące pola biorą wartości domyślne."""
    if isinstance(custom, str):
        custom = json.loads(custom or "{}")
    rules = {k: dict(v) for k, v in DEFAULT_RULES.items()}
    for cls, rule in (custom or {}).items():
        if cls in rules and isinstance(rule, dict):
            rules[cls].update({k: v for k, v in rule.items() if k in ("leads_min", "min_remaining", "enabled")})
    return rules


def cycle_of(resets_at: datetime) -> datetime:
    """Klucz cyklu okna: reset zaokrąglony do 15 min (dostawca podaje go z dokładnością do sekund i może drgać)."""
    epoch = resets_at.timestamp()
    return datetime.fromtimestamp(round(epoch / 900) * 900, tz=timezone.utc)


def due_alerts(account: dict, rules: dict[str, dict], now: datetime) -> list[dict]:
    """Okna konta, o których trzeba teraz ostrzec. `account` = wynik subscriptions.present().

    Ostrzegamy tylko o trwającym oknie (state=active) ze znanym resetem w przyszłości, gdy zostało
    min_remaining % puli i do resetu jest nie więcej niż któryś z progów. leads = wszystkie progi już
    osiągnięte — zapisujemy je razem, żeby przy kilku progach nie wysłać dwóch wiadomości naraz."""
    out = []
    age = account.get("age_seconds")
    for w in account.get("windows") or []:
        if w.get("state") != "active" or not w.get("resets_at") or w.get("remaining_percent") is None:
            continue
        cls = window_class(w.get("window_seconds"))
        rule = rules.get(cls) or {}
        if rule.get("enabled") is False:
            continue
        # Odczyt starszy niż całe okno opisuje poprzedni cykl — nie ostrzegamy na jego podstawie
        if age is None or (w.get("window_seconds") and age > w["window_seconds"]):
            continue
        resets_at = datetime.fromisoformat(w["resets_at"])
        minutes_left = (resets_at - now).total_seconds() / 60
        if minutes_left <= 0 or w["remaining_percent"] < float(rule.get("min_remaining", 0)):
            continue
        leads = sorted(int(m) for m in rule.get("leads_min", []) if minutes_left <= int(m))
        if not leads:
            continue
        out.append({
            "account_key": account["key"],
            "account_label": account["label"],
            "product": account["product"],
            "plan": account.get("plan"),
            "window_id": w["id"],
            "window_label": w.get("label") or w["id"],
            "remaining_percent": w["remaining_percent"],
            "resets_at": resets_at,
            "minutes_left": minutes_left,
            "cycle": cycle_of(resets_at),
            "leads": leads,
            "observed_age_s": age,
        })
    return out


def pick_tasks(tasks: list[dict], product: str, minutes_left: float, limit: int = 3) -> list[dict]:
    """Zadania z kolejki dopasowane do narzędzia i czasu do resetu: przy krótkim czasie małe zadania."""
    allowed = {"S"} if minutes_left <= 120 else {"S", "M"} if minutes_left <= 1440 else {"S", "M", "L"}
    order = {"S": 0, "M": 1, "L": 2}
    fitting = [t for t in tasks if t.get("status") == "queued" and t.get("fit") in (product, "any")]
    # „Na początek”: przypięte zadania idą pierwsze (ostatnio przypięte najpierw), nawet gdy są większe
    pinned = sorted((t for t in fitting if t.get("pinned_at")), key=lambda t: t["pinned_at"], reverse=True)
    rest = [t for t in fitting if not t.get("pinned_at")]
    best = sorted(
        (t for t in rest if t.get("effort") in allowed),
        key=lambda t: (-int(t.get("priority") or 0), order.get(t.get("effort"), 1)),
    )
    if not best and not pinned:   # nic nie mieści się w czasie — zaproponuj najmniejsze kawałki większych zadań
        best = sorted(rest, key=lambda t: (order.get(t.get("effort"), 1), -int(t.get("priority") or 0)))
    return (pinned + best)[:limit]


def backlog_suggestions(ideas: list[dict], public_url: str, limit: int = 3) -> list[dict]:
    """Gdy kolejka zadań jest pusta: propozycje z banku pomysłów (specyfikacja/ocena najlepszych aplikacji).

    `ideas` — wiersze gw_app_ideas z dołączonym `spec_status`, już posortowane od najwyższej oceny."""
    base = public_url.rstrip("/")
    out: list[dict] = []
    for i in ideas:
        if len(out) >= limit:
            break
        if "duplikat" in (i.get("notes") or "").lower() or i.get("spec_status") == "accepted":
            continue
        key, title = i["idea_key"], i["title"]
        score = f" (szansa {i['market_score']}/100)" if i.get("market_score") is not None else ""
        if i.get("spec_status") in ("draft", "rejected"):
            what = ("Popraw specyfikację wg uwag" if i["spec_status"] == "rejected"
                    else "Przejrzyj i dopracuj propozycję specyfikacji")
            desc = (f"{what}{score}: doprecyzuj zakres MVP, źródła danych i ryzyka. "
                    f"Gotową wersję wgraj na karcie i zaakceptuj.")
        elif i.get("market_score") is None:
            what, desc = "Oceń szanse rynkowe", "Konkurencja, bariery, model przychodu — wynik wpisz w arkusz albo kliknij „Oceń przez AI”."
        else:
            what = "Napisz specyfikację MVP"
            desc = f"Problem, persona, zakres MVP, dane, architektura, ryzyka, plan zadań{score}. Wgraj .md na karcie."
        out.append({"id": None, "title": f"{what}: {title}", "project": key, "kind": "spec", "effort": "S",
                    "description": desc, "url": f"{base}/app-design/{key}", "from_backlog": True})
    return out


def fmt_left(minutes: float) -> str:
    minutes = int(round(minutes))
    if minutes < 60:
        return f"{minutes} min"
    h, m = divmod(minutes, 60)
    if h < 48:
        return f"{h} h {m:02d} min" if m else f"{h} h"
    d, h = divmod(h, 24)
    return f"{d} d {h} h" if h else f"{d} d"


def _clip(text: str, n: int) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= n else text[: n - 1].rstrip() + "…"


def build_message(alert: dict, tasks: list[dict], public_url: str) -> str:
    e = html.escape
    at = alert["resets_at"].astimezone(WARSAW)
    tool = TOOL.get(alert["product"], alert["product"])
    lines = [
        f"⏳ <b>{e(alert['account_label'])}</b> · okno <b>{e(alert['window_label'])}</b>"
        f" kończy się za <b>{fmt_left(alert['minutes_left'])}</b>",
        f"Niewykorzystane: <b>{alert['remaining_percent']:.0f}%</b> puli · reset {at:%d.%m} o {at:%H:%M}",
    ]
    age = alert.get("observed_age_s") or 0
    if age > 600:
        lines.append(f"<i>Odczyt sprzed {fmt_left(age / 60)} — zużycie mogło od tego czasu wzrosnąć.</i>")
    lines.append("")
    if tasks:
        if all(t.get("from_backlog") for t in tasks):
            lines.append(f"💡 <b>Kolejka zadań jest pusta — propozycje z banku pomysłów na {e(tool)}</b>")
        else:
            lines.append(f"💡 <b>Co warto teraz zrobić w {e(tool)}</b>")
        for i, t in enumerate(tasks, 1):
            meta = " · ".join(filter(None, [
                e(t.get("project") or ""), KIND_LABEL.get(t.get("kind"), t.get("kind") or ""),
                EFFORT_LABEL.get(t.get("effort"), ""),
            ]))
            lines.append(f"{i}. <b>{e(_clip(t['title'], 90))}</b>" + (f" — {meta}" if meta else ""))
            if t.get("description"):
                lines.append(f"    {e(_clip(t['description'], 160))}")
            if t.get("url"):
                lines.append(f"    {e(t['url'])}")
    else:
        lines.append("💡 Kolejka zadań jest pusta — dodaj zadania w AIGateway-X, a będę je tu proponował.")
    if any(t.get("id") for t in tasks):
        lines += ["", "🤖 Chcesz, żeby agent zrobił jedno z nich teraz? Wybierz „Zleć agentowi” przy zadaniu:"]
    lines += ["", f"🔗 {e(public_url.rstrip('/'))}/alerts"]
    return "\n".join(lines)


def is_quiet(now: datetime, quiet_from: int, quiet_to: int) -> bool:
    """Cisza nocna (czas Europe/Warsaw): wiadomość przychodzi, ale bez dźwięku."""
    hour = now.astimezone(WARSAW).hour
    if quiet_from == quiet_to:
        return False
    if quiet_from < quiet_to:
        return quiet_from <= hour < quiet_to
    return hour >= quiet_from or hour < quiet_to


# ─── Pętla ──────────────────────────────────────────────────────────────────

async def load_tasks(user_id) -> list[dict]:
    rows = await db.pool().fetch(
        "SELECT * FROM gw_work_tasks WHERE user_id = $1 AND status = 'queued' "
        "ORDER BY pinned_at DESC NULLS LAST, priority DESC, created_at",
        user_id,
    )
    return [dict(r) for r in rows]


async def load_ideas(user_id) -> list[dict]:
    rows = await db.pool().fetch(
        """SELECT i.idea_key, i.title, i.market_score, i.notes, s.status AS spec_status
             FROM gw_app_ideas i LEFT JOIN gw_app_specs s ON s.user_id = i.user_id AND s.idea_key = i.idea_key
            WHERE i.user_id = $1
            ORDER BY i.market_score DESC NULLS LAST, i.row_no LIMIT 40""",
        user_id,
    )
    return [dict(r) for r in rows]


async def check_user(settings: dict, now: datetime) -> int:
    """Sprawdza konta jednego użytkownika; zwraca liczbę wysłanych alertów."""
    token = decrypt_secret(settings["telegram_token_enc"] or "")
    if not token or not settings["telegram_chat_id"]:
        return 0
    user_id = settings["user_id"]
    rules = merge_rules(settings["rules"])
    rows = await db.pool().fetch("SELECT * FROM gw_subscription_usage WHERE user_id = $1", user_id)
    alerts = [a for r in rows for a in due_alerts(present(dict(r), now), rules, now)]
    if not alerts:
        return 0
    tasks = await load_tasks(user_id)
    ideas: list[dict] | None = None
    sent = 0
    for a in alerts:
        picked = pick_tasks(tasks, a["product"], a["minutes_left"])
        if not picked:
            if ideas is None:
                ideas = await load_ideas(user_id)
            picked = backlog_suggestions(ideas, get_settings().gateway_public_url)
        # Rezerwacja przed wysyłką: wiersz na każdy osiągnięty próg; wysyłamy tylko, gdy coś jest nowe
        new = await db.pool().fetch(
            """
            INSERT INTO gw_limit_alerts (user_id, account_key, window_id, cycle, lead_min, remaining_percent,
                                         resets_at, task_ids)
            SELECT $1, $2, $3, $4, lead, $6, $7, $8 FROM unnest($5::int[]) AS lead
            ON CONFLICT DO NOTHING RETURNING lead_min
            """,
            user_id, a["account_key"], a["window_id"], a["cycle"], a["leads"],
            a["remaining_percent"], a["resets_at"], [t["id"] for t in picked if t.get("id")],
        )
        if not new:
            continue
        leads = [r["lead_min"] for r in new]
        try:
            await notify.send(
                token, settings["telegram_chat_id"],
                build_message(a, picked, get_settings().gateway_public_url),
                silent=is_quiet(now, settings["quiet_from"], settings["quiet_to"]),
            )
            sent += 1
        except notify.NotifyError as exc:
            await _failed(user_id, a, leads, str(exc))
    return sent


async def _failed(user_id, a: dict, leads: list[int], error: str) -> None:
    """Błąd wysyłki: kilka ponowień w kolejnych przebiegach, potem zostaje wpis 'failed' widoczny w UI."""
    key = f"gw:alerts:retry:{user_id}:{a['account_key']}:{a['window_id']}:{a['cycle'].isoformat()}"
    tries = await db.redis().incr(key)
    await db.redis().expire(key, 86400)
    log.warning("alert_send_failed", account=a["account_key"], window=a["window_id"], tries=tries, error=error)
    if tries < MAX_RETRIES:
        await db.pool().execute(
            """DELETE FROM gw_limit_alerts WHERE user_id = $1 AND account_key = $2 AND window_id = $3
               AND cycle = $4 AND lead_min = ANY($5::int[])""",
            user_id, a["account_key"], a["window_id"], a["cycle"], leads,
        )
    else:
        await db.pool().execute(
            """UPDATE gw_limit_alerts SET status = 'failed', error = $6 WHERE user_id = $1 AND account_key = $2
               AND window_id = $3 AND cycle = $4 AND lead_min = ANY($5::int[])""",
            user_id, a["account_key"], a["window_id"], a["cycle"], leads, error[:300],
        )


async def check_all(now: datetime | None = None) -> int:
    now = now or datetime.now(timezone.utc)
    users = await db.pool().fetch(
        """SELECT * FROM gw_notify_settings
           WHERE enabled AND telegram_token_enc IS NOT NULL AND telegram_chat_id IS NOT NULL""",
    )
    sent = 0
    for s in users:
        try:
            sent += await check_user(dict(s), now)
        except Exception:                                   # jeden użytkownik nie blokuje pozostałych
            log.exception("alerts_user_failed", user_id=str(s["user_id"]))
    # Historia alertów: 90 dni
    await db.pool().execute("DELETE FROM gw_limit_alerts WHERE sent_at < $1", now - timedelta(days=90))
    return sent


async def run_forever() -> None:
    interval = get_settings().alerts_interval_s
    if interval <= 0:
        return
    while True:
        try:
            # Jedna replika na przebieg; blokada wygasa przed kolejnym
            if await db.redis().set(LOCK_KEY, "1", nx=True, ex=max(interval - 5, 5)):
                sent = await check_all()
                if sent:
                    log.info("alerts_sent", count=sent)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("alerts_loop_failed")
        await asyncio.sleep(interval)
