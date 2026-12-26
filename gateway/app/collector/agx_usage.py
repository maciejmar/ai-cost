#!/usr/bin/env python3
"""
AIGateway-X — kolektor zużycia abonamentów (Claude Pro/Max, ChatGPT Plus/Business).

Działa na Twoim komputerze, nie na serwerze. Pyta oficjalne narzędzia dostawców o liczniki
limitów i wysyła do bramki tylko liczby: procent zużycia okna i czas resetu. Hasła, tokeny
logowania i treści rozmów nie opuszczają komputera — kolektor ich nawet nie czyta.

Źródła (tylko oficjalne narzędzia, żadnych nieudokumentowanych endpointów HTTP):
  codex   — `codex app-server` (oficjalny Codex CLI albo codex.exe z rozszerzenia ChatGPT w VS Code),
            metoda JSON-RPC account/rateLimits/read: okno 5 h i tygodniowe, % zużycia, reset, plan.
            Każde konto ChatGPT = osobny CODEX_HOME (np. ~/.codex-business, `CODEX_HOME=… codex login`).
            Gdy Codex jest niedostępny: ostatni odczyt z plików sesji (<codex_home>/sessions).
  claude  — Claude Code przekazuje skryptowi status line pola rate_limits.five_hour / seven_day.
            Podłącz `python agx_usage.py statusline` jako statusLine w ~/.claude/settings.json.
            Odczyt pojawia się tylko podczas pracy w Claude Code; poza tym wpis ręczny w dashboardzie.

Tokeny liczone z lokalnych transkryptów to licznik Twojej pracy w narzędziu, nie saldo abonamentu.

Wysyłka: nieudane raporty trafiają do ~/.agx-usage/outbox.jsonl i idą przy następnym uruchomieniu.

Użycie:
  python agx_usage.py show                 # pokaż, co zostałoby wysłane
  python agx_usage.py push                 # wyślij raz (plus zaległe z bufora)
  python agx_usage.py push --loop 300      # wysyłaj co 5 minut
  python agx_usage.py statusline           # wywoływane przez Claude Code (stdin = JSON)

Konfiguracja: ~/.agx-usage/config.json (albo --config). Tylko biblioteka standardowa Pythona 3.9+.
"""
from __future__ import annotations

import argparse
import json
import os
import queue
import shutil
import socket
import subprocess
import tempfile
import sys
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

CONFIG_PATH = Path.home() / ".agx-usage" / "config.json"
STATUSLINE_CACHE = "agx-usage-statusline.json"
ORDER = {"five_hour": 0, "seven_day": 1, "seven_day_opus": 2, "seven_day_sonnet": 3}
OUTBOX_MAX = 500               # ~1,7 doby raportów co 5 min
APP_SERVER_TIMEOUT = 30
PROBE_EVERY = 15 * 60          # odczyt limitów Claude przez `claude -p` najwyżej tak często, tylko gdy Claude Code pracuje
PROBE_TIMEOUT = 90
# Najtańsze możliwe zapytanie: Haiku, bez narzędzi, MCP, skilli i zapisu sesji (nie tworzy też transkryptu)
PROBE_ARGS = ["-p", "--model", "haiku", "--tools", "", "--strict-mcp-config", "--disable-slash-commands",
              "--no-session-persistence", "--output-format", "stream-json", "--verbose"]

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
        save_limits(home, limits, "statusline")
    model = (data.get("model") or {}).get("display_name") or ""
    parts = [model] if model else []
    for w in claude_windows_from_limits(limits or {}, "used_percentage"):
        if w["id"] not in ("five_hour", "seven_day"):
            continue
        reset = to_ts(w["resets_at"])
        left = f" (reset {fmt_left(reset - now_ts())})" if reset and reset > now_ts() else ""
        parts.append(f"{'5h' if w['id'] == 'five_hour' else 'tydz.'} {w['used_percent']:.0f}%{left}")
    return " · ".join(parts)


def save_limits(home: Path, limits: dict, via: str) -> None:
    """Odczyt limitów Claude (format status line) do pliku, z którego czyta `collect_claude`."""
    try:
        (home / STATUSLINE_CACHE).write_text(
            json.dumps({"observed_at": now_ts(), "rate_limits": limits, "via": via}), encoding="utf-8")
    except OSError:
        pass


def limits_from_event(obj: dict) -> dict | None:
    """Zdarzenie `rate_limit_event` ze strumienia `claude -p --output-format stream-json` → format status line.
    `utilization` to ułamek (0.09 = 9%)."""
    if not isinstance(obj, dict) or obj.get("type") != "rate_limit_event":
        return None
    windows = (obj.get("rate_limit_info") or {}).get("unifiedWindows") or {}
    out = {wid: {"used_percentage": round(float(w["utilization"]) * 100, 1), "resets_at": w.get("resetsAt")}
           for wid, w in windows.items() if isinstance(w, dict) and w.get("utilization") is not None}
    return out or None


def claude_env(account: dict | None) -> dict:
    env = dict(os.environ)
    home = claude_home(account)
    if home != expand("~/.claude"):
        env["CLAUDE_CONFIG_DIR"] = str(home)
    return env


def probe_claude(account: dict, exe: str | None = None) -> bool:
    """Minimalne zapytanie oficjalnym Claude Code, tylko po to, żeby dostać stan limitów (rate_limit_event).
    Zużywa ułamek puli; uruchamiane rzadko i tylko gdy Claude i tak pracuje albo na prośbę z dashboardu."""
    exe = exe or shutil.which("claude")
    if not exe:
        return False
    try:
        r = subprocess.run([exe, *PROBE_ARGS], input="OK", capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=PROBE_TIMEOUT, cwd=tempfile.gettempdir(), env=claude_env(account),
                           creationflags=0x08000000 if os.name == "nt" else 0)
    except (OSError, subprocess.TimeoutExpired):
        return False
    for line in r.stdout.splitlines():
        try:
            limits = limits_from_event(json.loads(line))
        except ValueError:
            continue
        if limits:
            save_limits(claude_home(account), limits, "probe")
            return True
    return False


def maybe_probe(account: dict, now: float, force: bool = False, exe: str | None = None) -> bool:
    """Odśwież odczyt, gdy jest stary, a Claude Code pracował w tym czasie (wtedy okno 5 h i tak trwa —
    próba nie uruchamia nowego). `force` — prośba z dashboardu."""
    home = claude_home(account)
    try:
        observed = json.loads((home / STATUSLINE_CACHE).read_text(encoding="utf-8")).get("observed_at") or 0
    except (OSError, ValueError):
        observed = 0
    if not force:
        if now - observed < PROBE_EVERY or not recent_files(home / "projects", "*.jsonl", now - PROBE_EVERY):
            return False
    return probe_claude(account, exe)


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


def collect_claude(account: dict, now: float | None = None) -> dict:
    now = now or now_ts()
    home = claude_home(account)
    snap = base_snapshot(account, "claude", claude_plan(home))
    try:
        cache = json.loads((home / STATUSLINE_CACHE).read_text(encoding="utf-8"))
        snap["windows"] = claude_windows_from_limits(cache.get("rate_limits") or {}, "used_percentage")
        snap["source"], snap["observed_at"] = "claude-code-statusline", iso(cache.get("observed_at"))
    except FileNotFoundError:
        snap["error"] = ("Brak odczytu limitów — uruchom `claude` w terminalu (status line) "
                         "albo wpisz stan ręcznie w dashboardzie")
    except Exception as e:  # noqa: BLE001 — błąd jednego konta nie blokuje pozostałych
        snap["error"] = f"{type(e).__name__}: {e}"[:300]
    # Claude Code nie zawsze podaje oba okna — brakujące pokazujemy jako „brak odczytu”, a nie znikające okno.
    # Bez procentów i tak liczymy tokeny w oknach kroczących.
    have = {w["id"] for w in snap["windows"]}
    base = [window(wid, WINDOW_LABELS[wid], secs, None, None)
            for wid, secs in (("five_hour", 18000), ("seven_day", 604800)) if wid not in have]
    snap["windows"] = sorted(base + snap["windows"], key=lambda w: ORDER.get(w["id"], 9))
    claude_tokens(home, snap["windows"], now)
    return snap


# ─── Codex / ChatGPT ──────────────────────────────────────────────────────

def codex_home(account: dict | None = None) -> Path:
    if account and account.get("home"):
        return expand(account["home"])
    return expand(os.environ.get("CODEX_HOME") or "~/.codex")


def codex_executable(config_path: str | None = None) -> str | None:
    """Codex CLI z PATH, a gdy go nie ma — codex z rozszerzenia ChatGPT w VS Code (najnowsza wersja)."""
    if config_path:
        return str(expand(config_path))
    for name in ("codex.cmd", "codex.exe", "codex") if os.name == "nt" else ("codex",):
        found = shutil.which(name)
        if found:
            return found
    candidates = []
    for ext_root in (Path.home() / ".vscode" / "extensions", Path.home() / ".cursor" / "extensions"):
        if ext_root.is_dir():
            candidates += [p for p in ext_root.glob("openai.chatgpt-*/bin/*/codex*")
                           if p.name in ("codex", "codex.exe") and p.is_file()]
    return str(max(candidates, key=lambda p: p.stat().st_mtime)) if candidates else None


def _stop(proc: subprocess.Popen) -> None:
    """Zamknięcie stdin kończy app-server; przy opornym procesie zabijamy całe drzewo (shim npm na Windows)."""
    try:
        proc.stdin.close()
        proc.wait(timeout=5)
        return
    except Exception:  # noqa: BLE001
        pass
    if os.name == "nt":
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True)
    else:
        proc.kill()


def codex_app_server(home: Path, exe: str | list[str], timeout: float = APP_SERVER_TIMEOUT) -> dict:
    """Oficjalny `codex app-server` (JSON-RPC na stdio) → wynik account/rateLimits/read."""
    env = {**os.environ, "CODEX_HOME": str(home)}
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    cmd = list(exe) if isinstance(exe, list) else [exe]
    proc = subprocess.Popen(cmd + ["app-server"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, env=env, text=True, encoding="utf-8",
                            creationflags=flags)
    lines: queue.Queue = queue.Queue()

    def reader():
        for line in proc.stdout:
            lines.put(line)
        lines.put(None)

    threading.Thread(target=reader, daemon=True).start()
    deadline = time.monotonic() + timeout

    def send(msg: dict) -> None:
        proc.stdin.write(json.dumps(msg) + "\n")
        proc.stdin.flush()

    def wait_for(msg_id: int) -> dict:
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                raise TimeoutError("codex app-server nie odpowiedział na czas")
            try:
                line = lines.get(timeout=left)
            except queue.Empty:
                continue
            if line is None:
                raise RuntimeError("codex app-server zakończył się przed odpowiedzią")
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            if msg.get("id") == msg_id:
                if msg.get("error"):
                    raise RuntimeError(str((msg["error"] or {}).get("message") or msg["error"])[:200])
                return msg.get("result") or {}

    try:
        send({"id": 0, "method": "initialize",
              "params": {"clientInfo": {"name": "agx_usage", "title": "AIGateway-X usage collector", "version": "2"}}})
        wait_for(0)
        send({"method": "initialized"})
        send({"id": 1, "method": "account/read", "params": {}})
        account = (wait_for(1).get("account") or {})
        if not account:
            raise PermissionError("konto niezalogowane")
        send({"id": 2, "method": "account/rateLimits/read"})
        return wait_for(2)
    finally:
        _stop(proc)


def codex_windows_from_limits(rl: dict, event_ts: float | None) -> list[dict]:
    """rate_limits w formacie plików sesji (snake_case)."""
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


def from_app_server(result: dict) -> tuple[list[dict], str | None, dict]:
    """Wynik account/rateLimits/read (camelCase) → okna, plan i dodatkowe fakty o koncie."""
    by_id = result.get("rateLimitsByLimitId") or {}
    if not by_id and isinstance(result.get("rateLimits"), dict):
        by_id = {result["rateLimits"].get("limitId") or "codex": result["rateLimits"]}
    windows, plan, main = [], None, None
    for lid in sorted(by_id, key=lambda k: k != "codex"):
        rl = by_id[lid] or {}
        converted = {"limit_id": lid, "limit_name": rl.get("limitName")}
        for key in ("primary", "secondary"):
            w = rl.get(key)
            if isinstance(w, dict):
                converted[key] = {"used_percent": w.get("usedPercent"), "window_minutes": w.get("windowDurationMins"),
                                  "resets_at": w.get("resetsAt")}
        windows += codex_windows_from_limits(converted, None)
        plan = plan or rl.get("planType")
        main = main or rl
    main = main or {}
    credits = main.get("credits") or {}
    resets = result.get("rateLimitResetCredits") or {}
    extras = {
        "usage_allowed": result.get("ordinaryUsageAllowed"),
        "limit_reached": main.get("rateLimitReachedType"),
        "reset_credits_available": resets.get("availableCount"),
        "credits_balance": credits.get("balance") if credits.get("hasCredits") else None,
        "credits_unlimited": credits.get("unlimited") or None,
    }
    return windows, plan, {k: v for k, v in extras.items() if v is not None}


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


def collect_codex(account: dict, now: float | None = None, exe: str | list[str] | None = None) -> dict:
    now = now or now_ts()
    home = codex_home(account)
    latest, series = codex_scan(home, now - 604800 - 86400)
    snap = base_snapshot(account, "chatgpt", None)
    app_error = None
    if exe and account.get("source") != "logs":
        try:
            if not home.is_dir():
                raise FileNotFoundError(f"brak katalogu {home}")
            snap["windows"], snap["plan"], snap["extras"] = from_app_server(codex_app_server(home, exe))
            snap["plan"] = account.get("plan") or snap["plan"]
            snap["source"], snap["observed_at"] = "codex-app-server", iso(now)
        except PermissionError:
            app_error = f"Konto niezalogowane w Codex — zaloguj: CODEX_HOME={home} codex login"
        except Exception as e:  # noqa: BLE001
            app_error = f"codex app-server: {type(e).__name__}: {e}"[:300]
    elif not exe and account.get("source") != "logs":
        app_error = "Nie znaleziono Codex (CLI ani rozszerzenia ChatGPT w VS Code) — tylko odczyt z plików sesji"
    if snap["source"] == "none" and latest:
        observed = max(ts for ts, _ in latest.values())
        for lid in sorted(latest, key=lambda k: k != "codex"):
            ts, rl = latest[lid]
            snap["windows"] += codex_windows_from_limits(rl, ts)
            snap["plan"] = snap["plan"] or rl.get("plan_type")
        snap["source"], snap["observed_at"] = "codex-logs", iso(observed)
    if snap["source"] == "none":
        snap["error"] = app_error or f"Brak odczytu: zaloguj konto (CODEX_HOME={home} codex login)"
    elif snap["source"] == "codex-logs" and app_error:
        snap["error"] = app_error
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
        "extras": {},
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


def collect(config: dict, refresh: set[str] | None = None) -> list[dict]:
    out = []
    exe = codex_executable(config.get("codex_path"))
    for account in config.get("accounts") or DEFAULT_ACCOUNTS:
        kind = account.get("type")
        if kind == "claude":
            if config.get("claude_probe", True):
                maybe_probe(account, now_ts(), force=account.get("key") in (refresh or set()),
                            exe=(config.get("worker") or {}).get("claude_exe"))
            out.append(collect_claude(account))
        elif kind == "codex":
            out.append(collect_codex(account, exe=exe))
        else:
            print(f"Pomijam konto {account.get('key')}: nieznany type {kind!r} (claude|codex)", file=sys.stderr)
    return out


def outbox_path(config_path: Path) -> Path:
    return config_path.parent / "outbox.jsonl"


def read_outbox(path: Path) -> list[dict]:
    out = []
    for line in path.read_text(encoding="utf-8").splitlines() if path.exists() else []:
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return out


def write_outbox(path: Path, reports: list[dict]) -> None:
    reports = reports[-OUTBOX_MAX:]
    if not reports:
        path.unlink(missing_ok=True)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in reports), encoding="utf-8")


def send_report(config: dict, report: dict) -> dict:
    url = config.get("gateway_url", "").rstrip("/")
    return http_json(
        f"{url}/api/subscriptions/report",
        {"Authorization": f"Bearer {config['api_key']}", "X-App-ID": config.get("app_id", "usage-collector")},
        report,
    )


def push(config: dict, accounts: list[dict], outbox: Path) -> tuple[int, set[str]]:
    """Wysyła zaległe raporty (od najstarszego) i bieżący. Zwraca (wysłane, konta do odświeżenia na prośbę z dashboardu)."""
    if not config.get("gateway_url") or not str(config.get("api_key", "")).startswith("agx_"):
        raise SystemExit("W konfiguracji brakuje gateway_url albo klucza api_key (agx_…)")
    pending = read_outbox(outbox) + [{"host": socket.gethostname(), "accounts": accounts}]
    sent, last = 0, {}
    try:
        for report in pending:
            last = send_report(config, report) or {}
            sent += 1
    except urllib.error.HTTPError as e:
        if 400 <= e.code < 500 and e.code not in (408, 429):
            # Raport odrzucony (np. zły klucz) — ponawianie nic nie da, nie zapychamy bufora
            write_outbox(outbox, pending[sent + 1:])
            raise
        write_outbox(outbox, pending[sent:])
        raise
    except (urllib.error.URLError, OSError):
        write_outbox(outbox, pending[sent:])
        raise
    write_outbox(outbox, [])
    return sent, set(last.get("refresh") or [])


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

    outbox = outbox_path(args.config)
    while True:
        try:
            sent, refresh = push(config, collect(config), outbox)
            if refresh:      # „Odśwież odczyt” w dashboardzie — od razu nowy odczyt i drugi raport
                push(config, collect(config, refresh), outbox)
            print(f"{datetime.now():%H:%M:%S} wysłano raportów: {sent}", flush=True)
        except (urllib.error.URLError, OSError) as e:
            queued = len(read_outbox(outbox))
            print(f"{datetime.now():%H:%M:%S} błąd wysyłki: {e} (w buforze: {queued})", file=sys.stderr, flush=True)
            if not args.loop:
                return 1
        if not args.loop:
            return 0
        time.sleep(max(args.loop, 60))


if __name__ == "__main__":
    sys.exit(main())
