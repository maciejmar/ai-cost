"""Lokalny agent: decyzja, kiedy i nad czym ma pracować Claude Code / Codex na komputerze użytkownika.

Wykonawca (`agx_worker.py`, obok kolektora) co kilka minut pyta bramkę, czy któreś z jego kont ma teraz
„okazję”: kończące się okno 5 h z niewykorzystaną pulą (te same progi co alerty) albo godziny nocne.
Bramka wybiera zadanie z kolejki, rezerwuje je (status „w toku”, też w arkuszu) i zwraca kontekst.
Po pracy wykonawca raportuje wynik; bramka zapisuje go, zmienia status zadania i wysyła podsumowanie
na Telegram. Bramka nigdy nie dostaje kodu ani tokenów abonamentu — tylko krótkie podsumowanie."""
from __future__ import annotations

import html
from datetime import datetime, timedelta, timezone

import structlog

from . import alerts, backlog, db, notify
from .config import get_settings
from .routers.subscriptions import present
from .security import decrypt_secret

log = structlog.get_logger().bind(service="gateway", component="worker")

SPEC_KINDS = {"spec", "research"}
BUILD_KINDS = {"build", "test", "review"}         # „deploy” nigdy — wdrożenia robi człowiek
RUN_CAP = timedelta(minutes=90)                    # najdłuższa pojedyncza sesja w nocy
NIGHT_MIN_REMAINING = 10.0                         # w nocy nie zaczynaj, gdy którekolwiek okno jest prawie puste
MANUAL_RUN = timedelta(minutes=60)                 # sesja zlecona „teraz” z dashboardu
MANUAL_MIN_REMAINING = 3.0                         # „teraz” nie startuje na wyczerpanej puli
STALE_GRACE = timedelta(minutes=30)                # sesja bez raportu tyle po terminie = przerwana
TOOL = {"claude": "Claude Code", "chatgpt": "Codex"}
RESULT_STATUS = {"done": "done", "continue": "queued", "blocked": "blocked", "failed": "queued"}

LIVE_RETENTION = timedelta(days=7)                 # przebieg sesji z podglądu kasowany po tylu dniach
CHAT_EXTEND = timedelta(minutes=30)                # wiadomość od właściciela przedłuża sesję o tyle…
CHAT_MAX = timedelta(hours=4)                      # …ale najwyżej do tylu od startu

DEFAULT_SETTINGS = {"mode": "start", "night_enabled": True, "night_from": 1, "night_to": 7, "live": False}


def in_hours(hour: int, start: int, end: int) -> bool:
    return start <= hour < end if start <= end else hour >= start or hour < end


def night_end(now: datetime, end_hour: int) -> datetime:
    local = now.astimezone(alerts.WARSAW)
    end = local.replace(hour=end_hour, minute=0, second=0, microsecond=0)
    if end <= local:
        end += timedelta(days=1)
    return end.astimezone(timezone.utc)


def opportunity(account: dict, rules: dict, settings: dict, now: datetime) -> dict | None:
    """Czy konto (wynik present()) może teraz pracować: kończące się okno 5 h albo noc."""
    short_only = {"short": rules["short"], "week": {"enabled": False}, "long": {"enabled": False}}
    due = alerts.due_alerts(account, short_only, now)
    if due:
        d = min(due, key=lambda a: a["resets_at"])
        return {"reason": "window", "deadline": d["resets_at"], "minutes_left": d["minutes_left"],
                "remaining_percent": d["remaining_percent"]}
    if not settings.get("night_enabled"):
        return None
    if not in_hours(now.astimezone(alerts.WARSAW).hour, settings["night_from"], settings["night_to"]):
        return None
    for w in account.get("windows") or []:
        if w.get("state") == "active" and w.get("remaining_percent") is not None \
                and w["remaining_percent"] < NIGHT_MIN_REMAINING:
            return None
    deadline = min(now + RUN_CAP, night_end(now, settings["night_to"]))
    return {"reason": "night", "deadline": deadline, "minutes_left": (deadline - now).total_seconds() / 60,
            "remaining_percent": None}


def idea_of(task: dict) -> str | None:
    project = (task.get("project") or "").split(" · ", 1)[0].strip()
    return project or None


def eligible(task: dict, product: str, mode: str, accepted: set[str]) -> bool:
    if task.get("status") != "queued" or task.get("fit") not in (product, "any"):
        return False
    kind = task.get("kind")
    if kind in SPEC_KINDS:
        return mode in ("start", "full")
    if kind not in BUILD_KINDS or idea_of(task) not in accepted:
        return False                    # budowa tylko według zaakceptowanej specyfikacji
    return mode == "full" or (mode == "start" and task.get("effort") == "S")


def manual_ok(task: dict, product: str, accepted: set[str]) -> bool:
    """Zlecenie ręczne pomija tryb i wielkość, ale nie zasady bezpieczeństwa: bez wdrożeń,
    budowa tylko według zaakceptowanej specyfikacji, narzędzie musi pasować."""
    if task.get("status") != "queued" or task.get("fit") not in (product, "any"):
        return False
    kind = task.get("kind")
    return kind in SPEC_KINDS or (kind in BUILD_KINDS and idea_of(task) in accepted)


def has_room(account: dict) -> bool:
    return all(w.get("state") != "active" or w.get("remaining_percent") is None
               or w["remaining_percent"] >= MANUAL_MIN_REMAINING for w in account.get("windows") or [])


def used_percent(account: dict) -> float | None:
    """Ile puli konto już zużyło: najbardziej wykorzystane okno (ono ogranicza pracę).
    Okno nierozpoczęte albo po resecie = 0%; okno bez odczytu pomijamy."""
    known = []
    for w in account.get("windows") or []:
        if w.get("state") == "active" and w.get("remaining_percent") is not None:
            known.append(100.0 - float(w["remaining_percent"]))
        elif w.get("state") in ("idle", "reset_predicted"):
            known.append(0.0)
    return max(known) if known else None


def usage_rank(account: dict) -> tuple:
    used = used_percent(account)
    short = next((100.0 - float(w["remaining_percent"]) for w in account.get("windows") or []
                  if w.get("state") == "active" and w.get("remaining_percent") is not None
                  and 0 < (w.get("window_seconds") or 0) <= 6 * 3600), 0.0)
    return (used is None, used if used is not None else 0.0, short, account["key"])


def least_used(accounts: list[dict], task: dict, accepted: set[str]) -> str | None:
    """Konto z najmniejszym zużyciem spośród pasujących do zadania i z wolną pulą."""
    fits = [a for a in accounts if has_room(a) and manual_ok(task, a["product"], accepted)]
    return min(fits, key=usage_rank)["key"] if fits else None


def requested(tasks: list[dict], requests: list[dict], account: dict, when: str, accepted: set[str],
              auto: dict | None = None) -> dict | None:
    """auto: task_id → konto wybrane automatycznie (najmniej zużyte) dla zleceń „teraz” bez wskazanego konta."""
    by_id = {t["id"]: t for t in tasks}
    for r in requests:                              # najstarsze zlecenie pierwsze
        t = by_id.get(r["task_id"])
        if r["run_when"] != when or not t or not manual_ok(t, account["product"], accepted):
            continue
        if r["account_key"] == account["key"]:
            return t
        if r["account_key"] is None and (auto is None or auto.get(r["task_id"]) == account["key"]):
            return t
    return None


def choose(tasks: list[dict], product: str, mode: str, accepted: set[str], minutes_left: float) -> dict | None:
    fitting = [t for t in tasks if eligible(t, product, mode, accepted)]
    picked = alerts.pick_tasks(fitting, product, minutes_left, limit=1)
    return picked[0] if picked else None


# ─── Baza ──────────────────────────────────────────────────────────────────

async def get_settings_row(user_id) -> dict:
    row = await db.pool().fetchrow("SELECT * FROM gw_worker_settings WHERE user_id = $1", user_id)
    return {**DEFAULT_SETTINGS, **({k: row[k] for k in DEFAULT_SETTINGS} if row else {})}


async def _sheet_status(user_id, task: dict, status: str) -> None:
    if task.get("source") == "sheet" and task.get("source_ref"):
        try:
            await backlog.write_task_status(user_id, task["source_ref"], status)
        except Exception as exc:                   # arkusz nie blokuje pracy agenta
            log.warning("worker_sheet_status_failed", task=task["source_ref"], error=str(exc)[:200])


async def expire_stale(user_id, now: datetime) -> None:
    rows = await db.pool().fetch(
        """UPDATE gw_worker_runs SET status = 'aborted', finished_at = $2,
                  summary = 'Brak raportu od wykonawcy (komputer wyłączony albo proces przerwany).'
            WHERE user_id = $1 AND status = 'running' AND deadline < $3 RETURNING task_id""",
        user_id, now, now - STALE_GRACE,
    )
    for r in rows:
        if r["task_id"]:
            task = await db.pool().fetchrow(
                "UPDATE gw_work_tasks SET status = 'queued', updated_at = NOW() WHERE id = $1 AND status = 'in_progress' "
                "RETURNING *", r["task_id"])
            if task:
                await _sheet_status(user_id, dict(task), "queued")


async def claim(user_id, accounts: list[str], host: str, now: datetime | None = None) -> list[dict]:
    """Rezerwuje po jednym zadaniu dla kont wykonawcy, które mają teraz okazję do pracy."""
    now = now or datetime.now(timezone.utc)
    settings = await get_settings_row(user_id)
    if settings["mode"] == "off":
        return []
    await expire_stale(user_id, now)
    busy = {r["account_key"] for r in await db.pool().fetch(
        "SELECT account_key FROM gw_worker_runs WHERE user_id = $1 AND status = 'running'", user_id)}
    notify_row = await db.pool().fetchrow("SELECT rules FROM gw_notify_settings WHERE user_id = $1", user_id)
    rules = alerts.merge_rules(notify_row["rules"] if notify_row else None)
    usage = await db.pool().fetch(
        "SELECT * FROM gw_subscription_usage WHERE user_id = $1 AND account_key = ANY($2::text[])", user_id, accounts)
    accepted = {r["idea_key"] for r in await db.pool().fetch(
        "SELECT idea_key FROM gw_app_specs WHERE user_id = $1 AND status = 'accepted'", user_id)}
    tasks = [dict(r) for r in await db.pool().fetch(
        "SELECT * FROM gw_work_tasks WHERE user_id = $1 AND status = 'queued' "
        "ORDER BY pinned_at DESC NULLS LAST, priority DESC, created_at", user_id)]
    requests = [dict(r) for r in await db.pool().fetch(
        "SELECT * FROM gw_worker_requests WHERE user_id = $1 ORDER BY created_at", user_id)]
    await db.pool().execute(
        "DELETE FROM gw_worker_events e USING gw_worker_runs r WHERE e.run_id = r.id AND r.user_id = $1 "
        "AND e.created_at < $2", user_id, now - LIVE_RETENTION)
    await db.pool().execute(
        "DELETE FROM gw_worker_messages m USING gw_worker_runs r WHERE m.run_id = r.id AND r.user_id = $1 "
        "AND m.created_at < $2", user_id, now - LIVE_RETENTION)
    free = [a for a in (present(dict(row), now) for row in usage) if a["key"] not in busy and a["product"] in TOOL]
    out = []
    for account in free:
        # Zlecenia „teraz” bez wskazanego konta idą do najmniej zużytego z wolnych kont wykonawcy
        others = [a for a in free if a["key"] not in busy]
        auto = {r["task_id"]: least_used(others, t, accepted) for r in requests if r["account_key"] is None
                for t in tasks if t["id"] == r["task_id"]}
        task = requested(tasks, requests, account, "now", accepted, auto) if has_room(account) else None
        if task:
            deadline = now + MANUAL_RUN
            opp = {"reason": "manual", "deadline": deadline, "minutes_left": MANUAL_RUN.total_seconds() / 60,
                   "remaining_percent": None}
        else:
            opp = opportunity(account, rules, settings, now)
            if not opp:
                continue
            # W nocy sesje się powtarzają (notatki w repo), więc można zaczynać też zadania M
            budget = opp["minutes_left"] if opp["reason"] == "window" else 600
            task = requested(tasks, requests, account, "next", accepted) \
                or choose(tasks, account["product"], settings["mode"], accepted, budget)
        if not task:
            continue
        locked = await db.pool().fetchrow(
            "UPDATE gw_work_tasks SET status = 'in_progress', updated_at = NOW() "
            "WHERE id = $1 AND status = 'queued' RETURNING *", task["id"])
        if not locked:
            continue
        tasks = [t for t in tasks if t["id"] != task["id"]]
        requests = [r for r in requests if r["task_id"] != task["id"]]
        await db.pool().execute("DELETE FROM gw_worker_requests WHERE task_id = $1", task["id"])
        idea_key = idea_of(task)
        busy.add(account["key"])
        run_id = await db.pool().fetchval(
            """INSERT INTO gw_worker_runs (user_id, task_id, task_key, task_title, idea_key, account_key, product,
                                          host, reason, deadline, live, phase)
               VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12) RETURNING id""",
            user_id, task["id"], task.get("source_ref"), task["title"], idea_key, account["key"],
            account["product"], host[:120], opp["reason"], opp["deadline"], settings["live"],
            "working" if settings["live"] else None,
        )
        await _sheet_status(user_id, task, "in_progress")
        out.append(await _context(user_id, run_id, task, idea_key, account, opp, settings))
    return out


# ─── Podgląd na żywo i rozmowa ────────────────────────────────────────────

def pg_text(text: str, n: int) -> str:
    """Postgres TEXT nie przyjmie bajtu NUL ani samotnych surogatów (np. z wyjścia narzędzi na plikach binarnych)."""
    return str(text or "").replace("\x00", "").encode("utf-8", "replace").decode("utf-8")[:n]


async def live_sync(user_id, run_id, events: list[dict], phase: str | None, now: datetime | None = None) -> dict | None:
    """Wykonawca dosyła przebieg sesji i odbiera wiadomości właściciela (oraz prośbę o zakończenie)."""
    now = now or datetime.now(timezone.utc)
    run = await db.pool().fetchrow(
        "SELECT id, live, status, deadline, stop_requested FROM gw_worker_runs WHERE id = $1 AND user_id = $2",
        run_id, user_id)
    if not run or not run["live"] or run["status"] != "running":
        return None
    if events:
        await db.pool().executemany(
            "INSERT INTO gw_worker_events (run_id, kind, title, body, created_at) VALUES ($1, $2, $3, $4, $5)",
            [(run_id, e["kind"], pg_text(e.get("title", ""), 300), pg_text(e.get("body", ""), 8000), now)
             for e in events])
    if phase:
        await db.pool().execute("UPDATE gw_worker_runs SET phase = $2 WHERE id = $1", run_id, phase)
    msgs = await db.pool().fetch(
        """UPDATE gw_worker_messages SET delivered_at = $2 WHERE run_id = $1 AND delivered_at IS NULL
           RETURNING id, text, interrupt""", run_id, now)
    msgs = sorted(msgs, key=lambda m: m["id"])
    if msgs:   # wiadomość trafia do przebiegu dopiero, gdy agent ją dostał — kolejność zgadza się z sesją
        await db.pool().executemany(
            "INSERT INTO gw_worker_events (run_id, kind, title, body, created_at) VALUES ($1, 'user', '', $2, $3)",
            [(run_id, m["text"], now) for m in msgs])
    return {"messages": [{"text": m["text"], "interrupt": m["interrupt"]} for m in msgs],
            "stop": run["stop_requested"], "deadline": run["deadline"].isoformat()}


def extended_deadline(deadline: datetime, started_at: datetime, now: datetime) -> datetime:
    """Rozmowa przedłuża sesję, żeby agent nie kończył w połowie odpowiedzi — z górnym limitem."""
    return max(deadline, min(now + CHAT_EXTEND, started_at + CHAT_MAX))


async def post_message(user_id, run_id, text: str, interrupt: bool, now: datetime | None = None) -> str | None:
    now = now or datetime.now(timezone.utc)
    run = await db.pool().fetchrow(
        "SELECT live, status, deadline, started_at FROM gw_worker_runs WHERE id = $1 AND user_id = $2", run_id, user_id)
    if not run:
        return "missing"
    if not run["live"]:
        return "not_live"
    if run["status"] != "running":
        return "finished"
    await db.pool().execute("INSERT INTO gw_worker_messages (run_id, text, interrupt) VALUES ($1, $2, $3)",
                            run_id, text, interrupt)
    await db.pool().execute("UPDATE gw_worker_runs SET deadline = $2 WHERE id = $1", run_id,
                            extended_deadline(run["deadline"], run["started_at"], now))
    return None


async def _context(user_id, run_id, task: dict, idea_key: str | None, account: dict, opp: dict, settings: dict) -> dict:
    idea = spec = None
    if idea_key:
        idea = await db.pool().fetchrow(
            "SELECT title, description, audience, mvp_size, notes, source_repo, target_repo FROM gw_app_ideas "
            "WHERE user_id = $1 AND idea_key = $2",
            user_id, idea_key)
        spec = await db.pool().fetchrow(
            "SELECT markdown, status FROM gw_app_specs WHERE user_id = $1 AND idea_key = $2", user_id, idea_key)
    return {
        "run_id": str(run_id), "account_key": account["key"], "product": account["product"],
        "mode": settings["mode"], "live": bool(settings["live"]),
        "reason": opp["reason"], "deadline": opp["deadline"].isoformat(),
        "task": {"id": str(task["id"]), "key": task.get("source_ref") or str(task["id"])[:8], "title": task["title"],
                 "description": task["description"], "kind": task["kind"], "effort": task["effort"]},
        "idea": {"key": idea_key, **(dict(idea) if idea else {"title": task.get("project") or ""})} if idea_key else None,
        "spec": {"markdown": spec["markdown"], "status": spec["status"]} if spec else None,
    }


async def finish(user_id, run_id, result: dict, now: datetime | None = None) -> dict | None:
    now = now or datetime.now(timezone.utc)
    run = await db.pool().fetchrow(
        """UPDATE gw_worker_runs SET status = $3, branch = $4, commits = $5, files = $6, summary = $7, finished_at = $8
            WHERE id = $1 AND user_id = $2 AND status IN ('running', 'aborted') RETURNING *""",
        run_id, user_id, result["status"], result.get("branch"), result.get("commits", 0), result.get("files", 0),
        result.get("summary", "")[:4000], now,
    )
    if not run:
        return None
    run = dict(run)
    if run["task_id"]:
        task = await db.pool().fetchrow(
            "UPDATE gw_work_tasks SET status = $2, updated_at = NOW() WHERE id = $1 RETURNING *",
            run["task_id"], RESULT_STATUS[result["status"]])
        if task:
            await _sheet_status(user_id, dict(task), RESULT_STATUS[result["status"]])
    if result.get("spec_markdown") and run["idea_key"]:
        # Specyfikacja napisana przez agenta trafia na kartę aplikacji jako propozycja (zaakceptowanej nie rusza)
        await db.pool().execute(
            """INSERT INTO gw_app_specs (user_id, idea_key, markdown, status, source, model)
               VALUES ($1, $2, $3, 'draft', 'claude', $4)
               ON CONFLICT (user_id, idea_key) DO UPDATE SET markdown = EXCLUDED.markdown, status = 'draft',
                   source = 'claude', model = EXCLUDED.model, feedback = '', updated_at = NOW()
               WHERE gw_app_specs.status <> 'accepted'""",
            user_id, run["idea_key"], result["spec_markdown"][:60000], TOOL.get(run["product"]),
        )
    await _telegram(user_id, run, now)
    return run


ICON = {"done": "✅", "continue": "⏸", "blocked": "⚠️", "failed": "❌", "aborted": "❌"}
LABEL = {"done": "zrobione", "continue": "do kontynuacji w kolejnym oknie", "blocked": "zablokowane — potrzebna decyzja",
         "failed": "błąd — zadanie wraca do kolejki", "aborted": "przerwane"}


def run_message(run: dict, public_url: str) -> str:
    e = html.escape
    lines = [
        f"🤖 <b>Agent AGX</b> · {e(TOOL.get(run['product'], run['product']))} · {e(run['account_key'])}",
        f"{ICON.get(run['status'], '•')} <b>{e(run.get('task_key') or '')} {e(alerts._clip(run['task_title'], 90))}</b>"
        f" — {LABEL.get(run['status'], run['status'])}",
    ]
    meta = [run.get("idea_key"), f"gałąź {run['branch']}" if run.get("branch") else None,
            f"{run.get('commits', 0)} commit(y), {run.get('files', 0)} plików" if run.get("commits") else "bez zmian w kodzie"]
    lines.append(" · ".join(e(m) for m in meta if m))
    if run.get("summary"):
        lines += ["", e(alerts._clip(run["summary"], 700))]
    if run.get("idea_key"):
        lines += ["", f"🔗 {e(public_url.rstrip('/'))}/app-design/{e(run['idea_key'])}"]
    return "\n".join(lines)


async def _telegram(user_id, run: dict, now: datetime) -> None:
    s = await db.pool().fetchrow("SELECT * FROM gw_notify_settings WHERE user_id = $1 AND enabled", user_id)
    token = decrypt_secret(s["telegram_token_enc"] or "") if s else ""
    if not token or not s["telegram_chat_id"]:
        return
    try:
        await notify.send(token, s["telegram_chat_id"], run_message(run, get_settings().gateway_public_url),
                          silent=alerts.is_quiet(now, s["quiet_from"], s["quiet_to"]))
    except notify.NotifyError as exc:
        log.warning("worker_telegram_failed", error=str(exc)[:200])
