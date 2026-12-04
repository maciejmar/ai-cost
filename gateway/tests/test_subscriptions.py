import json
import os
from datetime import datetime, timedelta, timezone

from app.collector import agx_usage as c
from app.routers.subscriptions import present, present_window

NOW = 1_800_000_000.0


def iso(ts):
    return datetime.fromtimestamp(ts, timezone.utc).isoformat().replace("+00:00", "Z")


def write_jsonl(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    os.utime(path, (NOW - 60, NOW - 60))        # kolektor pomija pliki starsze niż okna


# ─── Codex ────────────────────────────────────────────────────────────────

def token_event(ts, total_in, cached, out, rate_limits=None):
    payload = {"type": "token_count", "info": {"total_token_usage": {
        "input_tokens": total_in, "cached_input_tokens": cached, "output_tokens": out}}}
    if rate_limits:
        payload["rate_limits"] = rate_limits
    return {"timestamp": iso(ts), "type": "event_msg", "payload": payload}


def test_codex_latest_limits_and_tokens_in_window(tmp_path):
    limits = lambda pct: {"limit_id": "codex", "plan_type": "business",
                          "primary": {"used_percent": pct, "window_minutes": 300, "resets_at": int(NOW + 3600)},
                          "secondary": {"used_percent": 7.0, "window_minutes": 10080, "resets_in_seconds": 86400}}
    # Okno 5 h zaczęło się o NOW-4h; licznik sesji jest narastający
    write_jsonl(tmp_path / "sessions/2026/12/01/rollout-a.jsonl", [
        token_event(NOW - 5 * 3600, 1000, 0, 100),                 # przed oknem 5 h
        {"type": "response_item", "payload": {"content": "token_count w treści"}},
        token_event(NOW - 3600, 5000, 2000, 600, limits(40.0)),
        token_event(NOW - 600, 9000, 4000, 1000, limits(55.5)),
    ])
    account = {"key": "chatgpt-business", "label": "ChatGPT Business", "type": "codex", "home": str(tmp_path)}
    snap = c.collect_codex(account, now=NOW)

    assert snap["plan"] == "business" and snap["source"] == "codex-logs" and snap["error"] is None
    five, week = snap["windows"]
    assert (five["label"], five["used_percent"], five["window_seconds"]) == ("5 godzin", 55.5, 18000)
    assert five["resets_at"].startswith(iso(NOW + 3600)[:19])
    # fresh = input - cached + output: 6000 na końcu vs 1100 przed oknem
    assert five["tokens"] == 6000 - 1100 and five["cached_tokens"] == 4000
    assert week["label"] == "tydzień" and week["used_percent"] == 7.0
    assert week["tokens"] == 6000                                   # cała sesja w oknie tygodniowym


def test_codex_without_sessions_reports_error(tmp_path):
    snap = c.collect_codex({"key": "x", "type": "codex", "home": str(tmp_path)}, now=NOW)
    assert snap["error"] and snap["source"] == "none"
    assert [w["used_percent"] for w in snap["windows"]] == [None, None]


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


def test_claude_without_statusline_still_counts_rolling_tokens(tmp_path):
    snap = c.collect_claude({"key": "claude", "type": "claude", "home": str(tmp_path)}, now=NOW)
    assert "statusLine" in snap["error"]
    assert [w["id"] for w in snap["windows"]] == ["five_hour", "seven_day"]


def test_to_ts_accepts_epoch_ms_and_iso():
    assert c.to_ts(1_700_000_000_000) == 1_700_000_000
    assert c.to_ts("2026-01-01T00:00:00Z") == datetime(2026, 1, 1, tzinfo=timezone.utc).timestamp()
    assert c.to_ts(None) is None and c.to_ts("nonsense") is None


# ─── Prezentacja w bramce ─────────────────────────────────────────────────

def test_window_after_reset_is_renewed():
    now = datetime(2026, 12, 4, 12, tzinfo=timezone.utc)
    old = {"id": "primary", "label": "5 godzin", "window_seconds": 18000, "used_percent": 82.0,
           "resets_at": (now - timedelta(hours=1)).isoformat(), "tokens": 5000}
    w = present_window(old, now)
    assert w["renewed"] and w["used_percent"] == 0 and w["remaining_percent"] == 100 and w["tokens"] is None


def test_window_estimates_remaining_tokens():
    now = datetime(2026, 12, 4, 12, tzinfo=timezone.utc)
    w = present_window({"id": "five_hour", "label": "5 godzin", "used_percent": 25.0,
                        "resets_at": (now + timedelta(hours=2)).isoformat(), "tokens": 100_000}, now)
    assert w["remaining_percent"] == 75 and w["estimated_remaining_tokens"] == 300_000
    tiny = present_window({"id": "x", "label": "x", "used_percent": 1.0, "tokens": 100}, now)
    assert tiny["estimated_remaining_tokens"] is None


def test_present_marks_stale_reading():
    now = datetime(2026, 12, 4, 12, tzinfo=timezone.utc)
    row = {"account_key": "k", "label": "L", "product": "claude", "plan": "pro", "source": "live", "host": "h",
           "error": None, "observed_at": now - timedelta(hours=2), "reported_at": now, "windows": "[]"}
    assert present(row, now)["stale"] is True
    row["observed_at"] = now - timedelta(minutes=5)
    assert present(row, now)["stale"] is False
