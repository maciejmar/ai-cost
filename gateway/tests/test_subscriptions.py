import json
import os
import sys
import urllib.error
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI

from app import db
from app.collector import agx_usage as c
from app.deps import current_user
from app.routers import subscriptions
from app.routers.subscriptions import detect_resets, present, present_window

NOW = 1_800_000_000.0
FAKE_CODEX = [sys.executable, str(Path(__file__).with_name("fake_codex_app_server.py"))]


def iso(ts):
    return datetime.fromtimestamp(ts, timezone.utc).isoformat().replace("+00:00", "Z")


def write_jsonl(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    os.utime(path, (NOW - 60, NOW - 60))        # kolektor pomija pliki starsze niż okna


# ─── Codex: oficjalny app-server ──────────────────────────────────────────

def test_codex_app_server_reads_limits_per_account(tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_CODEX_MODE", "ok")
    account = {"key": "chatgpt-business", "label": "ChatGPT Business", "type": "codex", "home": str(tmp_path)}
    snap = c.collect_codex(account, now=NOW, exe=FAKE_CODEX)

    assert snap["source"] == "codex-app-server" and snap["error"] is None and snap["plan"] == "business"
    assert snap["observed_at"] == datetime.fromtimestamp(NOW, timezone.utc).isoformat()
    by_id = {w["id"]: w for w in snap["windows"]}
    assert (by_id["primary"]["label"], by_id["primary"]["used_percent"]) == ("5 godzin", 42.0)
    assert by_id["secondary"]["window_seconds"] == 604800 and by_id["secondary"]["used_percent"] == 7.0
    # Osobne limity modelowe nie mieszają się z głównym oknem
    assert by_id["gpt-5-codex-mini_primary"]["label"] == "Codex Mini · 5 godzin"
    assert snap["extras"] == {"usage_allowed": True, "reset_credits_available": 1, "credits_balance": "12.5"}


def test_codex_logged_out_account_reports_login_hint(tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_CODEX_MODE", "logged_out")
    snap = c.collect_codex({"key": "b", "type": "codex", "home": str(tmp_path)}, now=NOW, exe=FAKE_CODEX)
    assert snap["source"] == "none" and "codex login" in snap["error"]
    assert [w["used_percent"] for w in snap["windows"]] == [None, None]


def test_codex_app_server_timeout_falls_back_to_session_logs(tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_CODEX_MODE", "silent")
    monkeypatch.setattr(c, "APP_SERVER_TIMEOUT", 2)
    monkeypatch.setattr(c.codex_app_server, "__defaults__", (2,))
    write_jsonl(tmp_path / "sessions/2026/12/01/rollout-a.jsonl", [
        token_event(NOW - 600, 9000, 4000, 1000, {"limit_id": "codex", "plan_type": "plus",
                                                  "primary": {"used_percent": 20, "window_minutes": 300,
                                                              "resets_at": int(NOW + 3600)}}),
    ])
    snap = c.collect_codex({"key": "p", "type": "codex", "home": str(tmp_path)}, now=NOW, exe=FAKE_CODEX)
    assert snap["source"] == "codex-logs" and snap["windows"][0]["used_percent"] == 20.0
    assert "TimeoutError" in snap["error"]                     # widać, że oficjalny odczyt zawiódł


# ─── Codex: pliki sesji (zapasowo) ────────────────────────────────────────

def token_event(ts, total_in, cached, out, rate_limits=None):
    payload = {"type": "token_count", "info": {"total_token_usage": {
        "input_tokens": total_in, "cached_input_tokens": cached, "output_tokens": out}}}
    if rate_limits:
        payload["rate_limits"] = rate_limits
    return {"timestamp": iso(ts), "type": "event_msg", "payload": payload}


def test_codex_logs_latest_limits_and_local_token_counter(tmp_path):
    limits = lambda pct: {"limit_id": "codex", "plan_type": "business",
                          "primary": {"used_percent": pct, "window_minutes": 300, "resets_at": int(NOW + 3600)},
                          "secondary": {"used_percent": 7.0, "window_minutes": 10080, "resets_in_seconds": 86400}}
    write_jsonl(tmp_path / "sessions/2026/12/01/rollout-a.jsonl", [
        token_event(NOW - 5 * 3600, 1000, 0, 100),                 # przed oknem 5 h
        {"type": "response_item", "payload": {"content": "token_count w treści"}},
        token_event(NOW - 3600, 5000, 2000, 600, limits(40.0)),
        token_event(NOW - 600, 9000, 4000, 1000, limits(55.5)),
    ])
    account = {"key": "chatgpt-business", "label": "ChatGPT Business", "type": "codex", "home": str(tmp_path), "source": "logs"}
    snap = c.collect_codex(account, now=NOW)

    assert snap["plan"] == "business" and snap["source"] == "codex-logs" and snap["error"] is None
    five, week = snap["windows"]
    assert (five["label"], five["used_percent"], five["window_seconds"]) == ("5 godzin", 55.5, 18000)
    assert five["resets_at"].startswith(iso(NOW + 3600)[:19])
    assert five["tokens"] == 6000 - 1100 and five["cached_tokens"] == 4000
    assert week["label"] == "tydzień" and week["used_percent"] == 7.0 and week["tokens"] == 6000


def test_codex_without_codex_and_sessions_reports_error(tmp_path):
    snap = c.collect_codex({"key": "x", "type": "codex", "home": str(tmp_path)}, now=NOW, exe=None)
    assert snap["error"] and snap["source"] == "none"


# ─── Claude ───────────────────────────────────────────────────────────────

def test_claude_statusline_cache_and_transcript_tokens(tmp_path, monkeypatch):
    monkeypatch.setattr(c, "now_ts", lambda: NOW)
    (tmp_path / ".credentials.json").write_text(json.dumps({"claudeAiOauth": {"accessToken": "x", "subscriptionType": "pro"}}))
    line = c.handle_statusline(json.dumps({
        "model": {"display_name": "Opus"},
        "rate_limits": {"five_hour": {"used_percentage": 34, "resets_at": int(NOW + 7200)},
                        "seven_day": {"used_percentage": 12.5, "resets_at": iso(NOW + 3 * 86400)}},
    }), home=tmp_path)
    assert line.startswith("Opus · 5h 34% (reset 2h00m) · tydz. 12%")

    usage = {"input_tokens": 10, "cache_creation_input_tokens": 90, "output_tokens": 400, "cache_read_input_tokens": 5000}
    msg = lambda ts, mid: {"type": "assistant", "timestamp": iso(ts), "requestId": "r" + mid,
                           "message": {"id": mid, "usage": usage}}
    write_jsonl(tmp_path / "projects/p/s.jsonl", [
        msg(NOW - 600, "m1"), msg(NOW - 600, "m1"),                 # ta sama wiadomość dwa razy (streaming)
        msg(NOW - 2 * 3600, "m2"),
        msg(NOW - 2 * 86400, "m3"),                                 # tylko w oknie tygodniowym
        {"type": "user", "timestamp": iso(NOW), "message": {"content": "usage"}},
    ])
    snap = c.collect_claude({"key": "claude-pro", "label": "Anthropic Pro", "type": "claude", "home": str(tmp_path)}, now=NOW)

    assert snap["plan"] == "pro" and snap["source"] == "claude-code-statusline"
    five, week = snap["windows"]
    assert (five["id"], five["used_percent"], week["used_percent"]) == ("five_hour", 34.0, 12.5)
    assert five["tokens"] == 2 * 500 and five["cached_tokens"] == 2 * 5000
    assert week["tokens"] == 3 * 500


def test_claude_reading_without_five_hour_keeps_it_as_unknown(tmp_path):
    (tmp_path / c.STATUSLINE_CACHE).write_text(json.dumps(
        {"observed_at": NOW - 60, "rate_limits": {"seven_day": {"used_percentage": 4, "resets_at": NOW + 86400}}}))
    snap = c.collect_claude({"key": "claude", "type": "claude", "home": str(tmp_path)}, now=NOW)
    five, week = snap["windows"]
    assert (five["id"], five["used_percent"]) == ("five_hour", None)
    assert (week["id"], week["used_percent"]) == ("seven_day", 4)


def test_claude_without_statusline_points_to_terminal_or_manual_entry(tmp_path):
    snap = c.collect_claude({"key": "claude", "type": "claude", "home": str(tmp_path)}, now=NOW)
    assert "ręcznie" in snap["error"] and snap["source"] == "none"
    assert [w["id"] for w in snap["windows"]] == ["five_hour", "seven_day"]


def test_to_ts_accepts_epoch_ms_and_iso():
    assert c.to_ts(1_700_000_000_000) == 1_700_000_000
    assert c.to_ts("2026-01-01T00:00:00Z") == datetime(2026, 1, 1, tzinfo=timezone.utc).timestamp()
    assert c.to_ts(None) is None and c.to_ts("nonsense") is None


def test_collector_has_no_session_token_endpoints():
    source = Path(c.__file__).read_text(encoding="utf-8")
    for forbidden in ("api/oauth/usage", "backend-api", "accessToken\"]", "access_token"):
        assert forbidden not in source


# ─── Bufor offline ────────────────────────────────────────────────────────

def test_push_buffers_offline_and_resends_in_order(tmp_path, monkeypatch):
    config = {"gateway_url": "https://gw", "api_key": "agx_test"}
    outbox = tmp_path / "outbox.jsonl"
    sent = []

    def offline(_config, _report):
        raise urllib.error.URLError("offline")

    monkeypatch.setattr(c, "send_report", offline)
    for i in range(2):
        with pytest.raises(urllib.error.URLError):
            c.push(config, [{"key": f"r{i}"}], outbox)
    assert [r["accounts"][0]["key"] for r in c.read_outbox(outbox)] == ["r0", "r1"]

    monkeypatch.setattr(c, "send_report", lambda _c, report: sent.append(report["accounts"][0]["key"]) or {})
    assert c.push(config, [{"key": "r2"}], outbox) == (3, set())
    assert sent == ["r0", "r1", "r2"] and not outbox.exists()


def test_push_drops_report_rejected_by_gateway(tmp_path, monkeypatch):
    outbox = tmp_path / "outbox.jsonl"

    def rejected(_config, _report):
        raise urllib.error.HTTPError("https://gw", 401, "Unauthorized", {}, None)

    monkeypatch.setattr(c, "send_report", rejected)
    with pytest.raises(urllib.error.HTTPError):
        c.push({"gateway_url": "https://gw", "api_key": "agx_bad"}, [{"key": "x"}], outbox)
    assert c.read_outbox(outbox) == []


# ─── Prezentacja w bramce ─────────────────────────────────────────────────

T0 = datetime(2026, 12, 4, 12, tzinfo=timezone.utc)


def win(wid, used, reset):
    return {"id": wid, "label": wid, "window_seconds": 18000, "used_percent": used,
            "resets_at": reset.isoformat() if reset else None}


def test_window_states():
    assert present_window(win("w", None, None), T0)["state"] == "unknown"
    idle = present_window(win("w", 0.0, T0 + timedelta(hours=5)), T0)
    assert idle["state"] == "idle" and idle["resets_at"] is None and idle["remaining_percent"] == 100
    active = present_window(win("w", 25.0, T0 + timedelta(hours=2)), T0)
    assert active["state"] == "active" and active["remaining_percent"] == 75
    assert "estimated_remaining_tokens" not in active               # żadnych przeliczeń % → tokeny


def test_zero_percent_window_that_already_runs_keeps_its_reset():
    week = {**win("secondary", 0.0, T0 + timedelta(days=6, hours=11)), "window_seconds": 604800}
    w = present_window(week, T0, observed=T0)
    assert w["state"] == "active" and w["resets_at"] == (T0 + timedelta(days=6, hours=11)).isoformat()
    fresh = present_window(win("primary", 0.0, T0 + timedelta(hours=5, seconds=30)), T0, observed=T0)
    assert fresh["state"] == "idle" and fresh["resets_at"] is None


def test_weekly_reset_predicted_gets_next_estimate():
    week = {**win("seven_day", 5.0, T0 - timedelta(hours=29)), "window_seconds": 604800}
    w = present_window(week, T0)
    assert w["state"] == "reset_predicted"
    assert w["next_reset_estimate"] == (T0 - timedelta(hours=29) + timedelta(days=7)).isoformat()
    short = present_window(win("five_hour", 40.0, T0 - timedelta(hours=1)), T0)
    assert short["next_reset_estimate"] is None


def test_window_after_reset_time_is_predicted_not_confirmed():
    w = present_window({**win("primary", 82.0, T0 - timedelta(hours=1)), "tokens": 5000}, T0)
    assert w["state"] == "reset_predicted" and w["used_percent"] == 0 and w["tokens"] is None


def snap(at, *windows):
    return {"observed_at": at, "windows": json.dumps(list(windows))}


def test_detect_confirmed_and_partial_reset():
    reset = T0 + timedelta(hours=1)
    snaps = [
        snap(T0, win("five_hour", 90.0, reset), win("seven_day", 40.0, T0 + timedelta(days=3))),
        snap(T0 + timedelta(hours=2), win("five_hour", 12.0, T0 + timedelta(hours=6)),
             win("seven_day", 41.0, T0 + timedelta(days=3))),
    ]
    resets = detect_resets(snaps)
    assert len(resets) == 1                                          # okno tygodniowe trwa dalej
    r = resets[0]
    assert r["window_id"] == "five_hour" and r["at"] == reset.isoformat()
    assert r["used_before_percent"] == 90.0 and r["remaining_after_percent"] == 88.0   # pula po resecie: niepełna


def test_no_false_reset_for_idle_window():
    # Przy 0% dostawca podaje czas resetu „od teraz” — przerwa w odczytach nie jest resetem
    snaps = [snap(T0, win("primary", 0.0, T0 + timedelta(hours=5))),
             snap(T0 + timedelta(hours=8), win("primary", 0.0, T0 + timedelta(hours=13)))]
    assert detect_resets(snaps) == []


def test_present_marks_stale_and_attaches_last_reset():
    reset = T0 - timedelta(hours=3)
    row = {"account_key": "k", "label": "L", "product": "claude", "plan": "pro", "source": "manual", "host": "h",
           "error": None, "observed_at": T0 - timedelta(hours=2), "reported_at": T0, "extras": "{}",
           "windows": json.dumps([win("five_hour", 5.0, T0 + timedelta(hours=2))])}
    snaps = [snap(T0 - timedelta(hours=4), win("five_hour", 70.0, reset)),
             snap(T0 - timedelta(hours=2), win("five_hour", 5.0, T0 + timedelta(hours=2)))]
    out = present(row, T0, snaps)
    assert out["stale"] is True and out["extras"] == {}
    assert out["windows"][0]["last_reset"]["remaining_after_percent"] == 95.0
    row["observed_at"] = T0 - timedelta(minutes=5)
    assert present(row, T0)["stale"] is False


# ─── Endpointy ────────────────────────────────────────────────────────────

class FakePool:
    def __init__(self, rows=(), snaps=()):
        self.rows, self.snaps = list(rows), list(snaps)

    async def fetch(self, query, *args):
        assert args[0] == "user-1"
        return self.snaps if "gw_subscription_snapshots" in query else self.rows


def client_for(pool, monkeypatch):
    monkeypatch.setattr(db, "pool", lambda: pool)
    app = FastAPI()
    app.include_router(subscriptions.router)
    app.dependency_overrides[current_user] = lambda: {"id": "user-1", "role": "admin"}
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


@pytest.mark.asyncio
async def test_manual_entry_is_saved_as_manual_reading(monkeypatch):
    saved = []

    async def fake_save(user_id, account, host):
        saved.append((user_id, account, host))

    monkeypatch.setattr(subscriptions, "save", fake_save)
    async with client_for(FakePool(), monkeypatch) as client:
        r = await client.post("/api/subscriptions/claude-pro/manual", json={
            "label": "Anthropic Pro", "product": "claude", "plan": "pro",
            "windows": [{"id": "five_hour", "label": "5 godzin", "window_seconds": 18000, "used_percent": 34,
                         "resets_at": "2026-12-04T15:00:00Z"}],
        })
        bad = await client.post("/api/subscriptions/claude-pro/manual", json={
            "label": "x", "product": "claude", "windows": [{"id": "w", "label": "w", "used_percent": 140}]})
    assert r.status_code == 200 and bad.status_code == 422
    user_id, account, host = saved[0]
    assert (user_id, account.key, account.source, host) == ("user-1", "claude-pro", "manual", "dashboard")
    assert account.observed_at is not None and account.windows[0].used_percent == 34


@pytest.mark.asyncio
async def test_history_returns_points_and_confirmed_resets(monkeypatch):
    reset = T0 + timedelta(hours=1)
    snaps = [{"observed_at": T0, "source": "codex-app-server", "windows": json.dumps([win("primary", 60.0, reset)])},
             {"observed_at": T0 + timedelta(hours=2), "source": "codex-app-server",
              "windows": json.dumps([win("primary", 0.0, T0 + timedelta(hours=7))])}]
    async with client_for(FakePool(snaps=snaps), monkeypatch) as client:
        r = await client.get("/api/subscriptions/chatgpt-plus/history?hours=24")
    body = r.json()
    assert [p["windows"][0]["used_percent"] for p in body["points"]] == [60.0, 0.0]
    assert body["resets"][0]["remaining_after_percent"] == 100.0


def test_report_rejects_oversized_extras():
    with pytest.raises(ValueError):
        subscriptions.AccountIn(key="k", label="L", product="chatgpt", source="x",
                                extras={f"k{i}": i for i in range(21)})


RATE_EVENT = {"type": "rate_limit_event", "rate_limit_info": {"unifiedWindows": {
    "five_hour": {"utilization": 0.09, "resetsAt": 1798295400, "status": "allowed"},
    "seven_day": {"utilization": 0.01, "resetsAt": 1798876800, "status": "allowed"}}}}


def test_rate_limit_event_becomes_claude_reading(tmp_path):
    limits = c.limits_from_event(RATE_EVENT)
    assert limits == {"five_hour": {"used_percentage": 9.0, "resets_at": 1798295400},
                      "seven_day": {"used_percentage": 1.0, "resets_at": 1798876800}}
    assert c.limits_from_event({"type": "assistant"}) is None
    c.save_limits(tmp_path, limits, "probe")
    snap = c.collect_claude({"key": "claude-pro", "type": "claude", "home": str(tmp_path)})
    assert [(w["id"], w["used_percent"]) for w in snap["windows"]] == [("five_hour", 9.0), ("seven_day", 1.0)]


def test_probe_only_when_reading_is_old_and_claude_is_working(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(c, "probe_claude", lambda account, exe=None: calls.append(account["key"]) or True)
    acc = {"key": "claude-pro", "type": "claude", "home": str(tmp_path)}
    now = c.now_ts()
    assert not c.maybe_probe(acc, now)                      # brak pracy Claude Code — nie zaczynamy okna 5 h
    (tmp_path / "projects" / "p").mkdir(parents=True)
    (tmp_path / "projects" / "p" / "s.jsonl").write_text("{}\n", encoding="utf-8")
    assert c.maybe_probe(acc, now) and calls == ["claude-pro"]          # pracuje + brak odczytu
    c.save_limits(tmp_path, {"five_hour": {"used_percentage": 1, "resets_at": None}}, "probe")
    assert not c.maybe_probe(acc, c.now_ts())                           # świeży odczyt
    assert c.maybe_probe(acc, c.now_ts(), force=True)                   # prośba z dashboardu
