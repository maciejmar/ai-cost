#!/usr/bin/env python3
"""
AIGateway-X — kolektor zużycia abonamentów (Claude Pro/Max, ChatGPT Plus/Business).

Działa na Twoim komputerze, nie na serwerze. Czyta liczniki limitów, które dostawcy
przekazują swoim narzędziom, i wysyła do bramki tylko liczby: procent zużycia okna,
czas resetu i liczbę tokenów zużytych w oknie. Tokeny logowania nie opuszczają komputera.

Źródła:
  claude  — Claude Code przekazuje skryptowi status line pola rate_limits.five_hour / seven_day.
            Podłącz `python agx_usage.py statusline` jako statusLine w ~/.claude/settings.json;
            każde odświeżenie paska zapisuje ostatni odczyt do <claude_home>/agx-usage-statusline.json.
            Tokeny w oknie liczone z transkryptów <claude_home>/projects/**/*.jsonl.
  codex   — Codex CLI zapisuje w plikach sesji (<codex_home>/sessions/**/rollout-*.jsonl)
            zdarzenia token_count z rate_limits (okno 5 h i tygodniowe) oraz typem planu.
            Każde konto ChatGPT = osobny CODEX_HOME (np. ~/.codex-business, `CODEX_HOME=… codex login`).

Opcjonalnie "live": true przy koncie odpytuje nieoficjalny endpoint zużycia dostawcy
lokalnym tokenem logowania (ten sam, którego używa /usage w Claude Code i /status w Codex).
Domyślnie wyłączone — endpointy są nieudokumentowane i mogą się zmienić.

Użycie:
  python agx_usage.py show                 # pokaż, co zostałoby wysłane
  python agx_usage.py push                 # wyślij raz
  python agx_usage.py push --loop 300      # wysyłaj co 5 minut
  python agx_usage.py statusline           # wywoływane przez Claude Code (stdin = JSON)

Konfiguracja: ~/.agx-usage/config.json (albo --config), przykład w README bramki.
Tylko biblioteka standardowa Pythona 3.9+.
"""
from __future__ import annotations

import argparse
import json
import os
import socket
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

CONFIG_PATH = Path.home() / ".agx-usage" / "config.json"
STATUSLINE_CACHE = "agx-usage-statusline.json"

WINDOW_LABELS = {
    "five_hour": "5 godzin",
    "seven_day": "tydzień",
    "seven_day_opus": "tydzień · Opus",
    "seven_day_sonnet": "tydzień · Sonnet",
}


# ─── Pomocnicze ───────────────────────────────────────────────────────────

def now_ts() -> float:
    return time.time()


def to_ts(value) -> float | None:
    """Epoch (s lub ms) albo ISO 8601 → epoch w sekundach."""
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        return float(value) / 1000 if value > 1e12 else float(value)
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def iso(ts: float | None) -> str | None:
    return datetime.fromtimestamp(ts, timezone.utc).isoformat() if ts else None


def expand(path: str) -> Path:
    return Path(os.path.expandvars(os.path.expanduser(path)))


def iter_jsonl(path: Path, needle: str):
    """Linie JSON zawierające `needle` — reszty (treści rozmów) nawet nie parsujemy."""
    try:
        with path.open(encoding="utf-8", errors="replace") as f:
            for line in f:
                if needle in line:
                    try:
                        yield json.loads(line)
                    except json.JSONDecodeError:
                        continue
    except OSError:
        return


def recent_files(root: Path, pattern: str, since: float) -> list[Path]:
    if not root.is_dir():
        return []
    out = []
    for p in root.rglob(pattern):
        try:
            if p.stat().st_mtime >= since:
                out.append(p)
        except OSError:
            continue
    return out


def window(wid: str, label: str, seconds: int | None, used_percent, resets_at: float | None) -> dict:
    return {
        "id": wid,
        "label": label,
        "window_seconds": seconds,
        "used_percent": None if used_percent is None else round(min(max(float(used_percent), 0.0), 100.0), 2),
        "resets_at": iso(resets_at),
        "tokens": None,
        "cached_tokens": None,
    }


def window_start(w: dict, now: float) -> float | None:
    if not w.get("window_seconds"):
        return None
    reset = to_ts(w.get("resets_at"))
    if reset and reset > now:
        return reset - w["window_seconds"]
    return now - w["window_seconds"]


def http_json(url: str, headers: dict, body: dict | None = None, timeout: int = 20) -> dict:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json", **headers})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read()
    return json.loads(raw) if raw else {}


# ─── Claude ───────────────────────────────────────────────────────────────

def claude_home(account: dict | None = None) -> Path:
    if account and account.get("home"):
        return expand(account["home"])
    return expand(os.environ.get("CLAUDE_CONFIG_DIR") or "~/.claude")


def claude_plan(home: Path) -> str | None:
    """Tylko pole subscriptionType — token logowania nie jest tu czytany ani przekazywany."""
    try:
        data = json.loads((home / ".credentials.json").read_text(encoding="utf-8"))
        return (data.get("claudeAiOauth") or {}).get("subscriptionType")
    except (OSError, ValueError):
        return None


def claude_windows_from_limits(rate_limits: dict, pct_field: str) -> list[dict]:
    out = []
    for wid, w in (rate_limits or {}).items():
        if not isinstance(w, dict) or w.get(pct_field) is None:
            continue
        seconds = 18000 if wid == "five_hour" else 604800 if wid.startswith("seven_day") else None
        out.append(window(wid, WINDOW_LABELS.get(wid, wid.replace("_", " ")), seconds, w[pct_field], to_ts(w.get("resets_at"))))
    return out


def handle_statusline(stdin_text: str, home: Path | None = None) -> str:
    """Wejście status line Claude Code → zapis odczytu limitów + krótki pasek do wyświetlenia."""
    try:
        data = json.loads(stdin_text or "{}")
    except json.JSONDecodeError:
        data = {}
    home = home or claude_home()
    limits = data.get("rate_limits")
    if isinstance(limits, dict) and limits:
        try:
            (home / STATUSLINE_CACHE).write_text(
                json.dumps({"observed_at": now_ts(), "rate_limits": limits}), encoding="utf-8",
            )
        except OSError:
            pass
    model = (data.get("model") or {}).get("display_name") or ""
    parts = [model] if model else []
    for w in claude_windows_from_limits(limits or {}, "used_percentage"):
        if w["id"] not in ("five_hour", "seven_day"):
            continue
        reset = to_ts(w["resets_at"])
        left = f" (reset {fmt_left(reset - now_ts())})" if reset and reset > now_ts() else ""
        parts.append(f"{'5h' if w['id'] == 'five_hour' else 'tydz.'} {w['used_percent']:.0f}%{left}")
    return " · ".join(parts)


def fmt_left(seconds: float) -> str:
    h, m = int(seconds // 3600), int(seconds % 3600 // 60)
    if h >= 24:
        return f"{h // 24}d {h % 24}h"
    return f"{h}h{m:02d}m" if h else f"{m}m"


def claude_tokens(home: Path, windows: list[dict], now: float) -> None:
    """Tokeny Claude Code w każdym oknie, z transkryptów; dedup po message.id + requestId."""
    starts = {w["id"]: window_start(w, now) for w in windows}
    valid = [s for s in starts.values() if s]
    if not valid:
        return
    earliest = min(valid)
    seen: set = set()
    totals = {wid: [0, 0] for wid in starts}
    for path in recent_files(home / "projects", "*.jsonl", earliest):
        for e in iter_jsonl(path, '"usage"'):
            msg = e.get("message") or {}
            usage = msg.get("usage")
            ts = to_ts(e.get("timestamp"))
            if e.get("type") != "assistant" or not isinstance(usage, dict) or not ts or ts < earliest:
                continue
            dedup = (msg.get("id"), e.get("requestId"))
            if dedup != (None, None):
                if dedup in seen:
                    continue
                seen.add(dedup)
            fresh = (usage.get("input_tokens") or 0) + (usage.get("cache_creation_input_tokens") or 0) + (usage.get("output_tokens") or 0)
            cached = usage.get("cache_read_input_tokens") or 0
            for wid, start in starts.items():
                if start and ts >= start:
                    totals[wid][0] += fresh
                    totals[wid][1] += cached
    for w in windows:
        if starts.get(w["id"]):
            w["tokens"], w["cached_tokens"] = totals[w["id"]]


def claude_live(home: Path) -> list[dict]:
    """Opcjonalnie: nieoficjalny endpoint zużycia (ten, z którego korzysta /usage w Claude Code)."""
    creds = json.loads((home / ".credentials.json").read_text(encoding="utf-8"))["claudeAiOauth"]
    data = http_json(
        "https://api.anthropic.com/api/oauth/usage",
        {"Authorization": f"Bearer {creds['accessToken']}", "anthropic-beta": "oauth-2025-04-20"},
    )
    return claude_windows_from_limits(data, "utilization")


def collect_claude(account: dict, now: float | None = None) -> dict:
    now = now or now_ts()
    home = claude_home(account)
    snap = base_snapshot(account, "claude", claude_plan(home))
    try:
        if account.get("live"):
            snap["windows"], snap["source"], snap["observed_at"] = claude_live(home), "live", iso(now)
        else:
            cache = json.loads((home / STATUSLINE_CACHE).read_text(encoding="utf-8"))
            snap["windows"] = claude_windows_from_limits(cache.get("rate_limits") or {}, "used_percentage")
            snap["source"], snap["observed_at"] = "claude-code-statusline", iso(cache.get("observed_at"))
    except FileNotFoundError:
        snap["error"] = "Brak odczytu limitów — podłącz `agx_usage.py statusline` jako statusLine w Claude Code"
    except Exception as e:  # noqa: BLE001 — błąd jednego konta nie blokuje pozostałych
        snap["error"] = f"{type(e).__name__}: {e}"[:300]
    if not snap["windows"]:
        # Bez procentów i tak liczymy tokeny w oknach kroczących
        snap["windows"] = [window("five_hour", "5 godzin", 18000, None, None), window("seven_day", "tydzień", 604800, None, None)]
    claude_tokens(home, snap["windows"], now)
    return snap


# ─── Codex / ChatGPT ──────────────────────────────────────────────────────

def codex_home(account: dict | None = None) -> Path:
    if account and account.get("home"):
        return expand(account["home"])
    return expand(os.environ.get("CODEX_HOME") or "~/.codex")


def codex_windows_from_limits(rl: dict, event_ts: float | None) -> list[dict]:
    out = []
    prefix = "" if rl.get("limit_id") in (None, "codex") else f"{rl.get('limit_name') or rl['limit_id']} · "
    for key in ("primary", "secondary"):
        w = rl.get(key)
        if not isinstance(w, dict) or w.get("used_percent") is None:
            continue
        minutes = w.get("window_minutes")
        seconds = int(minutes * 60) if minutes else None
        reset = to_ts(w.get("resets_at"))
        if reset is None and w.get("resets_in_seconds") is not None and event_ts:
            reset = event_ts + float(w["resets_in_seconds"])
        label = "5 godzin" if seconds == 18000 else "tydzień" if seconds == 604800 else (f"{minutes // 60} h" if minutes else key)
        wid = key if not prefix else f"{rl.get('limit_id')}_{key}"
        out.append(window(wid, prefix + label, seconds, w["used_percent"], reset))
    return out


def codex_scan(home: Path, since: float):
    """Najnowsze rate_limits na limit_id + szereg (ts, łączne tokeny) per plik sesji.

    Pliki od najnowszego; starsze niż `since` czytamy tylko, dopóki nie znajdziemy
    żadnego odczytu limitów (stary odczyt po resecie okna i tak oznacza 0% zużycia)."""
    latest: dict = {}
    series: list[list[tuple[float, int, int]]] = []
    files = sorted(recent_files(home / "sessions", "rollout-*.jsonl", 0), key=lambda p: p.stat().st_mtime, reverse=True)
    for path in files:
        old = path.stat().st_mtime < since
        if old and latest:
            break
        points = []
        for e in iter_jsonl(path, '"token_count"'):
            p = e.get("payload") or {}
            if p.get("type") != "token_count":
                continue
            ts = to_ts(e.get("timestamp"))
            rl = p.get("rate_limits")
            if isinstance(rl, dict) and ts:
                lid = rl.get("limit_id") or "codex"
                if lid not in latest or ts >= latest[lid][0]:
                    latest[lid] = (ts, rl)
            total = ((p.get("info") or {}).get("total_token_usage")) or {}
            if ts and total:
                cached = total.get("cached_input_tokens") or 0
                fresh = (total.get("input_tokens") or 0) - cached + (total.get("output_tokens") or 0)
                points.append((ts, fresh, cached))
        if points and not old:
            series.append(sorted(points))
    return latest, series


def codex_tokens(series, windows: list[dict], now: float) -> None:
    """Przyrost łącznych liczników sesji w oknie (liczniki w token_count są narastające)."""
    for w in windows:
        start = window_start(w, now)
        if not start:
            continue
        fresh = cached = 0
        for points in series:
            before = [p for p in points if p[0] < start]
            inside = [p for p in points if p[0] >= start]
            if not inside:
                continue
            base = before[-1] if before else (0, 0, 0)
            fresh += max(inside[-1][1] - base[1], 0)
            cached += max(inside[-1][2] - base[2], 0)
        w["tokens"], w["cached_tokens"] = fresh, cached


def codex_live(home: Path) -> tuple[list[dict], str | None]:
    """Opcjonalnie: nieoficjalny endpoint zużycia (ten, z którego korzysta /status w Codex)."""
    tokens = json.loads((home / "auth.json").read_text(encoding="utf-8"))["tokens"]
    data = http_json(
        "https://chatgpt.com/backend-api/wham/usage",
        {"Authorization": f"Bearer {tokens['access_token']}", "ChatGPT-Account-Id": tokens.get("account_id") or ""},
    )
    rl = data.get("rate_limit") or {}
    converted = {"limit_id": "codex"}
    for src, dst in (("primary_window", "primary"), ("secondary_window", "secondary")):
        w = rl.get(src)
        if isinstance(w, dict):
            converted[dst] = {
                "used_percent": w.get("used_percent"),
                "window_minutes": (w.get("limit_window_seconds") or 0) // 60 or None,
                "resets_at": w.get("reset_at"),
            }
    return codex_windows_from_limits(converted, now_ts()), data.get("plan_type")


def collect_codex(account: dict, now: float | None = None) -> dict:
    now = now or now_ts()
    home = codex_home(account)
    latest, series = codex_scan(home, now - 604800 - 86400)
    snap = base_snapshot(account, "chatgpt", None)
    try:
        if account.get("live"):
            snap["windows"], snap["plan"] = codex_live(home)
            snap["source"], snap["observed_at"] = "live", iso(now)
        elif latest:
            observed = max(ts for ts, _ in latest.values())
            for lid in sorted(latest, key=lambda k: k != "codex"):
                ts, rl = latest[lid]
                snap["windows"] += codex_windows_from_limits(rl, ts)
                snap["plan"] = snap["plan"] or rl.get("plan_type")
            snap["source"], snap["observed_at"] = "codex-logs", iso(observed)
        else:
            snap["error"] = f"Brak sesji Codex w {home} — zaloguj się i użyj Codex na tym koncie"
    except Exception as e:  # noqa: BLE001
        snap["error"] = f"{type(e).__name__}: {e}"[:300]
    if not snap["windows"]:
        snap["windows"] = [window("primary", "5 godzin", 18000, None, None), window("secondary", "tydzień", 604800, None, None)]
    codex_tokens(series, snap["windows"], now)
    return snap


# ─── Zbieranie i wysyłka ──────────────────────────────────────────────────

def base_snapshot(account: dict, product: str, plan: str | None) -> dict:
    return {
        "key": account["key"],
        "label": account.get("label") or account["key"],
        "product": product,
        "plan": account.get("plan") or plan,
        "source": "none",
        "observed_at": None,
        "windows": [],
        "error": None,
    }


DEFAULT_ACCOUNTS = [
    {"key": "claude", "label": "Claude", "type": "claude"},
    {"key": "chatgpt", "label": "ChatGPT", "type": "codex"},
]


def load_config(path: Path) -> dict:
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    return {"accounts": DEFAULT_ACCOUNTS}


def collect(config: dict) -> list[dict]:
    out = []
    for account in config.get("accounts") or DEFAULT_ACCOUNTS:
        kind = account.get("type")
        if kind == "claude":
            out.append(collect_claude(account))
        elif kind == "codex":
            out.append(collect_codex(account))
        else:
            print(f"Pomijam konto {account.get('key')}: nieznany type {kind!r} (claude|codex)", file=sys.stderr)
    return out


def push(config: dict, accounts: list[dict]) -> dict:
    url = config.get("gateway_url", "").rstrip("/")
    if not url or not config.get("api_key"):
        raise SystemExit("W konfiguracji brakuje gateway_url albo api_key")
    return http_json(
        f"{url}/api/subscriptions/report",
        {"Authorization": f"Bearer {config['api_key']}", "X-App-ID": config.get("app_id", "usage-collector")},
        {"host": socket.gethostname(), "accounts": accounts},
    )


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Kolektor zużycia abonamentów dla AIGateway-X")
    ap.add_argument("command", choices=("show", "push", "statusline"))
    ap.add_argument("--config", type=Path, default=CONFIG_PATH)
    ap.add_argument("--loop", type=int, default=0, help="push co N sekund (0 = raz)")
    args = ap.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")

    if args.command == "statusline":
        print(handle_statusline(sys.stdin.read()))
        return 0

    config = load_config(args.config)
    if args.command == "show":
        print(json.dumps(collect(config), indent=2, ensure_ascii=False))
        return 0

    while True:
        try:
            result = push(config, collect(config))
            print(f"{datetime.now():%H:%M:%S} wysłano: {result.get('accepted', '?')} kont", flush=True)
        except (urllib.error.URLError, OSError) as e:
            print(f"{datetime.now():%H:%M:%S} błąd wysyłki: {e}", file=sys.stderr, flush=True)
            if not args.loop:
                return 1
        if not args.loop:
            return 0
        time.sleep(max(args.loop, 60))


if __name__ == "__main__":
    sys.exit(main())
