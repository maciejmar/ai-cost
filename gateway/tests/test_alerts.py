import json
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from fastapi import FastAPI

from app import alerts, db, notify
from app.deps import current_user
from app.routers import notifications, tasks
from app.routers.subscriptions import present

NOW = datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc)   # 13:00 w Warszawie


def account(windows, *, observed=NOW - timedelta(minutes=3), product="chatgpt", key="chatgpt-plus"):
    return {
        "account_key": key, "label": "ChatGPT Plus", "product": product, "plan": "plus",
        "source": "codex-app-server", "host": "PC", "error": None, "extras": {},
        "observed_at": observed, "reported_at": observed, "windows": json.dumps(windows),
    }


def win(wid, used, resets_in: timedelta | None, seconds=18000):
    return {"id": wid, "label": "5 godzin" if seconds == 18000 else "tydzień", "window_seconds": seconds,
            "used_percent": used, "resets_at": (NOW + resets_in).isoformat() if resets_in else None}


RULES = alerts.merge_rules(None)


def due(windows, **kw):
    return alerts.due_alerts(present(account(windows, **kw), NOW), RULES, NOW)


# ─── Reguły ───────────────────────────────────────────────────────────────

def test_short_window_alerts_within_lead_when_much_is_left():
    [a] = due([win("primary", 30.0, timedelta(minutes=45))])
    assert (a["window_id"], a["leads"], a["remaining_percent"]) == ("primary", [60], 70.0)
    assert round(a["minutes_left"]) == 45


@pytest.mark.parametrize("used,resets_in", [
    (30.0, timedelta(minutes=90)),     # jeszcze za wcześnie (próg 60 min)
    (75.0, timedelta(minutes=30)),     # zostało tylko 25% < 40%
    (0.0, timedelta(hours=5)),         # idle — okno nie wystartowało (reset = odczyt + 5 h)
    (30.0, timedelta(minutes=-5)),     # reset już minął
    (None, None),                      # brak odczytu
])
def test_no_alert(used, resets_in):
    assert due([win("primary", used, resets_in)]) == []


def test_weekly_window_collects_all_reached_leads_in_one_alert():
    [a] = due([win("secondary", 20.0, timedelta(hours=5), seconds=604800)])
    assert a["leads"] == [360, 1440]


def test_reading_older_than_window_is_ignored():
    assert due([win("primary", 30.0, timedelta(minutes=30))], observed=NOW - timedelta(hours=6)) == []


def test_custom_rules_override_defaults_and_can_disable_class():
    rules = alerts.merge_rules({"short": {"leads_min": [120], "min_remaining": 10}, "week": {"enabled": False}})
    assert rules["short"] == {"leads_min": [120], "min_remaining": 10}
    assert rules["long"] == alerts.DEFAULT_RULES["long"]
    acc = present(account([win("primary", 80.0, timedelta(minutes=100)),
                           win("secondary", 10.0, timedelta(hours=2), seconds=604800)]), NOW)
    assert [a["window_id"] for a in alerts.due_alerts(acc, rules, NOW)] == ["primary"]


def test_cycle_is_stable_against_jitter_of_reset_time():
    base = NOW + timedelta(minutes=45)
    assert alerts.cycle_of(base) == alerts.cycle_of(base + timedelta(seconds=40))


@pytest.mark.parametrize("hour_utc,quiet", [(22, True), (5, True), (6, False), (12, False)])
def test_quiet_hours_in_warsaw_time(hour_utc, quiet):
    # 23–7 czasu PL = 22–6 UTC zimą
    assert alerts.is_quiet(NOW.replace(hour=hour_utc), 23, 7) is quiet


# ─── Propozycje zadań i treść ─────────────────────────────────────────────

TASKS = [
    {"id": "1", "title": "Specyfikacja WalletController", "kind": "spec", "effort": "S", "fit": "any",
     "priority": 70, "status": "queued", "project": "WalletController", "description": "Szkic MVP"},
    {"id": "2", "title": "Backend skanowania paragonów", "kind": "build", "effort": "L", "fit": "claude",
     "priority": 90, "status": "queued", "project": "WalletController", "description": ""},
    {"id": "3", "title": "Testy e2e", "kind": "test", "effort": "M", "fit": "chatgpt",
     "priority": 60, "status": "queued", "project": "Agent kredytowy", "description": ""},
    {"id": "4", "title": "Zrobione", "kind": "build", "effort": "S", "fit": "any",
     "priority": 99, "status": "done", "project": "", "description": ""},
]


def test_pick_tasks_matches_tool_and_time_left():
    assert [t["id"] for t in alerts.pick_tasks(TASKS, "chatgpt", 45)] == ["1"]
    assert [t["id"] for t in alerts.pick_tasks(TASKS, "chatgpt", 600)] == ["1", "3"]
    assert [t["id"] for t in alerts.pick_tasks(TASKS, "claude", 3000)] == ["2", "1"]


def test_pick_tasks_falls_back_to_smallest_when_nothing_fits():
    only_big = [t for t in TASKS if t["id"] == "2"]
    assert [t["id"] for t in alerts.pick_tasks(only_big, "claude", 30)] == ["2"]


def test_pick_tasks_puts_pinned_first_even_when_bigger():
    from datetime import datetime, timezone
    early, late = datetime(2026, 12, 1, tzinfo=timezone.utc), datetime(2026, 12, 2, tzinfo=timezone.utc)
    tasks = [dict(TASKS[0]), {**TASKS[2], "fit": "any", "priority": 10, "effort": "L", "pinned_at": early},
             {**TASKS[1], "fit": "any", "priority": 5, "pinned_at": late}]
    assert [t["id"] for t in alerts.pick_tasks(tasks, "chatgpt", 45)] == ["2", "3", "1"]
    assert [t["id"] for t in alerts.pick_tasks(tasks, "chatgpt", 45, limit=1)] == ["2"]


def test_message_is_escaped_and_in_warsaw_time():
    [a] = due([win("primary", 30.0, timedelta(minutes=45))])
    a["account_label"] = "Plus <b>&"
    msg = alerts.build_message(a, [TASKS[0]], "https://ai-cost.webaby.io/")
    assert "Plus &lt;b&gt;&amp;" in msg
    assert "kończy się za <b>45 min</b>" in msg and "<b>70%</b>" in msg
    assert "reset 18.12 o 13:45" in msg                    # 12:45 UTC = 13:45 w Warszawie
    assert "Specyfikacja WalletController" in msg and "w Codex" in msg
    assert msg.endswith("https://ai-cost.webaby.io/alerts")


def test_message_mentions_stale_reading_and_empty_queue():
    [a] = due([win("primary", 30.0, timedelta(minutes=45))], observed=NOW - timedelta(minutes=40))
    msg = alerts.build_message(a, [], "https://x")
    assert "Odczyt sprzed 40 min" in msg and "Kolejka zadań jest pusta" in msg


# ─── Pętla: idempotencja i błędy ──────────────────────────────────────────

class AlertPool:
    def __init__(self, rows, tasks=()):
        self.rows, self.tasks, self.sent_keys, self.deleted, self.failed = rows, list(tasks), set(), 0, 0

    async def fetch(self, query, *args):
        if "gw_subscription_usage" in query:
            return self.rows
        if "FROM gw_work_tasks" in query:
            return self.tasks
        if "INSERT INTO gw_limit_alerts" in query:
            _uid, acc, wid, cycle, leads = args[:5]
            new = [lead for lead in leads if (acc, wid, cycle, lead) not in self.sent_keys]
            self.sent_keys |= {(acc, wid, cycle, lead) for lead in new}
            return [{"lead_min": lead} for lead in new]
        raise AssertionError(query)

    async def execute(self, query, *args):
        if query.lstrip().startswith("DELETE"):
            self.deleted += 1
            self.sent_keys = {k for k in self.sent_keys if not (k[0] == args[1] and k[1] == args[2])}
        else:
            self.failed += 1


class FakeRedis:
    def __init__(self):
        self.n = 0

    async def incr(self, _key):
        self.n += 1
        return self.n

    async def expire(self, *_):
        return True


SETTINGS = {"user_id": "user-1", "telegram_token_enc": "enc", "telegram_chat_id": "42", "rules": "{}",
            "quiet_from": 23, "quiet_to": 7}


@pytest.fixture
def loop_env(monkeypatch):
    pool = AlertPool([account([win("primary", 30.0, timedelta(minutes=45))])], TASKS)
    sent = []

    async def fake_send(token, chat, text, *, silent=False):
        sent.append((token, chat, text, silent))

    monkeypatch.setattr(db, "pool", lambda: pool)
    monkeypatch.setattr(db, "redis", lambda: FakeRedis())
    monkeypatch.setattr(alerts, "decrypt_secret", lambda enc: "123:TOKEN")
    monkeypatch.setattr(notify, "send", fake_send)
    return pool, sent


@pytest.mark.asyncio
async def test_alert_is_sent_once_per_window_cycle(loop_env):
    pool, sent = loop_env
    assert await alerts.check_user(SETTINGS, NOW) == 1
    assert await alerts.check_user(SETTINGS, NOW + timedelta(minutes=2)) == 0
    token, chat, text, silent = sent[0]
    assert (token, chat, silent) == ("123:TOKEN", "42", False) and "ChatGPT Plus" in text


@pytest.mark.asyncio
async def test_failed_send_is_retried_then_marked_failed(loop_env, monkeypatch):
    pool, _ = loop_env

    async def broken(*_a, **_k):
        raise notify.NotifyError("Telegram: Forbidden")

    monkeypatch.setattr(notify, "send", broken)
    redis = FakeRedis()
    monkeypatch.setattr(db, "redis", lambda: redis)
    for _ in range(alerts.MAX_RETRIES):
        assert await alerts.check_user(SETTINGS, NOW) == 0
    assert (pool.deleted, pool.failed) == (alerts.MAX_RETRIES - 1, 1)


@pytest.mark.asyncio
async def test_user_without_chat_gets_nothing(loop_env):
    _, sent = loop_env
    assert await alerts.check_user({**SETTINGS, "telegram_chat_id": None}, NOW) == 0 and sent == []


# ─── Telegram ─────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_telegram_errors_never_contain_token(monkeypatch):
    token = "123456:SECRET-token_value"

    class Boom(httpx.AsyncClient):
        async def post(self, url, **kw):
            raise httpx.ConnectError(f"failed {url}")

    monkeypatch.setattr(notify.httpx, "AsyncClient", Boom)
    with pytest.raises(notify.NotifyError) as err:
        await notify.send(token, "1", "hi")
    assert token not in str(err.value)


@pytest.mark.asyncio
async def test_detect_chat_takes_latest_private_chat(monkeypatch):
    async def fake_call(_token, method, payload=None):
        assert method == "getUpdates"
        return [{"message": {"chat": {"id": 1, "first_name": "Stary"}}},
                {"message": {"chat": {"id": 777, "first_name": "Maciej", "last_name": "M"}}}]

    monkeypatch.setattr(notify, "_call", fake_call)
    assert await notify.detect_chat("t") == {"chat_id": "777", "name": "Maciej M"}


# ─── Endpointy ────────────────────────────────────────────────────────────

class SettingsPool:
    def __init__(self):
        self.row = None
        self.executed = []

    async def fetchrow(self, query, *args):
        return self.row

    async def execute(self, query, *args):
        self.executed.append((query, args))
        if "telegram_token_enc" in query and "INSERT" in query:
            self.row = {"user_id": args[0], "enabled": True, "telegram_token_enc": args[1],
                        "telegram_token_hint": args[2], "telegram_bot": args[3], "telegram_chat_id": None,
                        "telegram_chat_name": None, "rules": "{}", "quiet_from": 23, "quiet_to": 7}


def client(monkeypatch, pool, *routers):
    monkeypatch.setattr(db, "pool", lambda: pool)
    app = FastAPI()
    for r in routers:
        app.include_router(r)
    app.dependency_overrides[current_user] = lambda: {"id": "user-1", "role": "admin"}
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


@pytest.mark.asyncio
async def test_telegram_token_is_validated_encrypted_and_never_returned(monkeypatch):
    pool = SettingsPool()

    async def bot_name(token):
        if token.endswith("bad"):
            raise notify.NotifyError("Telegram: Unauthorized")
        return "@webaby_limits_bot"

    monkeypatch.setattr(notify, "bot_name", bot_name)
    monkeypatch.setattr(notifications, "encrypt_secret", lambda t: "ENC(" + t[::-1] + ")")
    token = "1234567890:AAH-secret_token_value_xyz"
    async with client(monkeypatch, pool, notifications.router) as c:
        bad = await c.put("/api/notifications/telegram", json={"token": "1234567890:AAH-secret_token_bad"})
        ok = await c.put("/api/notifications/telegram", json={"token": token})
        junk = await c.put("/api/notifications/telegram", json={"token": "not a token at all !!!"})
    assert bad.status_code == 422 and junk.status_code == 422
    body = ok.json()
    assert ok.status_code == 200 and body["telegram"]["bot"] == "@webaby_limits_bot"
    assert token not in json.dumps(body) and pool.row["telegram_token_enc"].startswith("ENC(")
    assert body["telegram"]["chat_connected"] is False


@pytest.mark.asyncio
async def test_rules_are_validated(monkeypatch):
    pool = SettingsPool()
    async with client(monkeypatch, pool, notifications.router) as c:
        too_short = await c.put("/api/notifications", json={"rules": {"short": {"leads_min": [1], "min_remaining": 40}}})
        unknown = await c.put("/api/notifications", json={"rules": {"daily": {"leads_min": [60], "min_remaining": 40}}})
        ok = await c.put("/api/notifications", json={"rules": {"short": {"leads_min": [30, 90, 30], "min_remaining": 25}}})
    assert too_short.status_code == 422 and unknown.status_code == 422 and ok.status_code == 200
    saved = json.loads(pool.executed[-1][1][2])
    assert saved["short"] == {"enabled": True, "leads_min": [90, 30], "min_remaining": 25.0}


@pytest.mark.asyncio
async def test_test_message_requires_connected_chat(monkeypatch):
    pool = SettingsPool()
    async with client(monkeypatch, pool, notifications.router) as c:
        r = await c.post("/api/notifications/test")
    assert r.status_code == 409


class TaskPool:
    def __init__(self):
        self.queries = []

    async def fetchrow(self, query, *args):
        self.queries.append((query, args))
        if query.startswith("UPDATE") and "nope" in query:
            return None
        return {"id": "00000000-0000-0000-0000-000000000001", "user_id": "user-1", "title": "t", "description": "",
                "project": "", "kind": "build", "effort": "M", "fit": "any", "priority": 50, "status": "queued",
                "source": "manual", "source_ref": None, "created_at": NOW, "updated_at": NOW}


@pytest.mark.asyncio
async def test_task_patch_only_touches_whitelisted_columns(monkeypatch):
    pool = TaskPool()
    tid = "00000000-0000-0000-0000-000000000001"
    async with client(monkeypatch, pool, tasks.router) as c:
        created = await c.post("/api/tasks", json={"title": "Spec WalletController", "kind": "spec", "effort": "S"})
        patched = await c.patch(f"/api/tasks/{tid}", json={"status": "done", "user_id": "someone-else"})
        empty = await c.patch(f"/api/tasks/{tid}", json={})
        bad = await c.post("/api/tasks", json={"title": "x", "effort": "XL"})
    assert created.status_code == 201 and "user_id" not in created.json()
    assert patched.status_code == 200 and empty.status_code == 422 and bad.status_code == 422
    query, args = pool.queries[1]
    assert "SET status = $3, updated_at" in query and "user_id = $2" in query and args[2] == "done"


def test_backlog_suggestions_when_queue_is_empty():
    ideas = [
        {"idea_key": "APP-28", "title": "Agent cen", "market_score": 62, "notes": "", "spec_status": "draft"},
        {"idea_key": "APP-29", "title": "Kopia", "market_score": 62, "notes": "Duplikat APP-28", "spec_status": None},
        {"idea_key": "APP-74", "title": "Promocje", "market_score": 58, "notes": "", "spec_status": None},
        {"idea_key": "APP-01", "title": "Gotowa", "market_score": 50, "notes": "", "spec_status": "accepted"},
        {"idea_key": "APP-05", "title": "Nowa", "market_score": None, "notes": "", "spec_status": None},
    ]
    out = alerts.backlog_suggestions(ideas, "https://ai-cost.webaby.io/")
    assert [t["project"] for t in out] == ["APP-28", "APP-74", "APP-05"]
    assert out[0]["title"].startswith("Przejrzyj") and out[1]["title"].startswith("Napisz specyfikację")
    assert out[2]["title"].startswith("Oceń") and out[0]["url"] == "https://ai-cost.webaby.io/app-design/APP-28"
    a = {"account_label": "Claude Pro", "window_label": "5 h", "minutes_left": 50, "remaining_percent": 70,
         "resets_at": NOW + timedelta(minutes=50), "product": "claude"}
    msg = alerts.build_message(a, out, "https://x")
    assert "propozycje z banku pomysłów" in msg and "/app-design/APP-74" in msg
