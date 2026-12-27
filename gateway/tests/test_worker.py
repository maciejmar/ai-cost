from datetime import datetime, timedelta, timezone

from app import alerts, worker

NOW = datetime(2026, 12, 19, 13, 0, tzinfo=timezone.utc)          # 14:00 w Warszawie
NIGHT = datetime(2026, 12, 19, 1, 30, tzinfo=timezone.utc)        # 2:30 w Warszawie
RULES = alerts.merge_rules(None)
SETTINGS = {"mode": "start", "night_enabled": True, "night_from": 1, "night_to": 7}


def account(minutes_left, remaining, product="claude", age=120):
    return {"key": "claude-pro", "label": "Anthropic Pro", "product": product, "age_seconds": age, "windows": [{
        "id": "five_hour", "label": "5 godzin", "window_seconds": 5 * 3600, "state": "active",
        "remaining_percent": remaining, "resets_at": (NOW + timedelta(minutes=minutes_left)).isoformat()}]}


def task(kind="spec", effort="S", fit="any", project="APP-28 · Agent cen", priority=50, id_="t"):
    return {"id": id_, "kind": kind, "effort": effort, "fit": fit, "project": project, "priority": priority,
            "status": "queued", "title": f"{kind} {effort}"}


def test_window_opportunity_uses_alert_thresholds():
    opp = worker.opportunity(account(45, 70), RULES, SETTINGS, NOW)
    assert opp["reason"] == "window" and round(opp["minutes_left"]) == 45
    assert worker.opportunity(account(45, 20), RULES, SETTINGS, NOW) is None       # mało puli: nie zaczynaj
    assert worker.opportunity(account(180, 90), RULES, SETTINGS, NOW) is None      # okno jeszcze trwa


def test_night_opportunity_respects_hours_and_nearly_empty_windows():
    acc = account(200, 60)
    acc["windows"][0]["resets_at"] = (NIGHT + timedelta(minutes=200)).isoformat()
    opp = worker.opportunity(acc, RULES, SETTINGS, NIGHT)
    assert opp["reason"] == "night" and opp["deadline"] == NIGHT + worker.RUN_CAP
    acc["windows"][0]["remaining_percent"] = 5
    assert worker.opportunity(acc, RULES, SETTINGS, NIGHT) is None
    assert worker.opportunity(account(200, 60), RULES, {**SETTINGS, "night_enabled": False}, NOW) is None


def test_night_deadline_stops_at_end_of_night():
    late = datetime(2026, 12, 19, 5, 30, tzinfo=timezone.utc)      # 6:30 w Warszawie
    acc = account(0, 100)
    acc["windows"] = []
    opp = worker.opportunity(acc, RULES, SETTINGS, late)
    assert opp["deadline"] == datetime(2026, 12, 19, 6, 0, tzinfo=timezone.utc)


def test_eligibility_by_mode_spec_and_never_deploy():
    accepted = {"APP-28"}
    assert worker.eligible(task("spec", "M"), "claude", "start", set())
    assert not worker.eligible(task("build", "S"), "claude", "start", set())         # brak zaakceptowanej spec.
    assert worker.eligible(task("build", "S"), "claude", "start", accepted)
    assert not worker.eligible(task("build", "M"), "claude", "start", accepted)
    assert worker.eligible(task("build", "M"), "claude", "full", accepted)
    assert not worker.eligible(task("deploy", "S"), "claude", "full", accepted)
    assert not worker.eligible(task("spec", fit="chatgpt"), "claude", "full", accepted)
    assert not worker.eligible(task("spec"), "claude", "off", accepted)


def test_choose_prefers_priority_within_time():
    tasks = [task("spec", "M", priority=90, id_="big"), task("research", "S", priority=60, id_="small")]
    assert worker.choose(tasks, "claude", "start", set(), 50)["id"] == "small"
    assert worker.choose(tasks, "claude", "start", set(), 600)["id"] == "big"


def test_run_message():
    msg = worker.run_message({"product": "claude", "account_key": "claude-pro", "status": "continue",
                              "task_key": "T-283", "task_title": "Prototyp <wyceny>", "idea_key": "APP-28",
                              "branch": "agx/APP-28", "commits": 2, "files": 7, "summary": "Zrobiłem parser."},
                             "https://ai-cost.webaby.io")
    assert "do kontynuacji" in msg and "&lt;wyceny&gt;" in msg and "/app-design/APP-28" in msg


def test_manual_request_skips_mode_and_size_but_not_safety():
    accepted = {"APP-28"}
    assert worker.manual_ok(task(kind="build", effort="L"), "claude", accepted)        # duże też, gdy zlecone
    assert not worker.manual_ok(task(kind="build", project="APP-99 · X"), "claude", accepted)  # bez specyfikacji
    assert not worker.manual_ok(task(kind="deploy"), "claude", accepted)              # wdrożeń nigdy
    assert not worker.manual_ok(task(fit="chatgpt"), "claude", accepted)              # inne narzędzie


def test_requested_task_matches_account_and_when():
    acc = account(200, 60)
    tasks = [task(id_="a"), task(id_="b")]
    reqs = [{"task_id": "b", "account_key": None, "run_when": "now"},
            {"task_id": "a", "account_key": "chatgpt-plus", "run_when": "now"}]
    assert worker.requested(tasks, reqs, acc, "now", set())["id"] == "b"
    assert worker.requested(tasks, reqs, acc, "next", set()) is None
    assert worker.requested(tasks, reqs[1:], acc, "now", set()) is None              # zlecone innemu kontu


def test_manual_run_needs_some_quota_left():
    assert worker.has_room(account(200, 60))
    assert not worker.has_room(account(200, 1))


def two_windows(key, short_left, week_left, product="chatgpt"):
    return {"key": key, "product": product, "windows": [
        {"id": "primary", "window_seconds": 5 * 3600, "state": "active", "remaining_percent": short_left},
        {"id": "secondary", "window_seconds": 7 * 86400, "state": "active", "remaining_percent": week_left}]}


def test_least_used_account_counts_the_most_used_window():
    plus = two_windows("chatgpt-plus", 100, 1)            # 5 h wolne, ale tydzień prawie wyczerpany
    business = two_windows("chatgpt-business", 100, 98)
    claude = {"key": "claude-pro", "product": "claude", "windows": [
        {"id": "five_hour", "window_seconds": 5 * 3600, "state": "unknown", "remaining_percent": None},
        {"id": "seven_day", "window_seconds": 7 * 86400, "state": "active", "remaining_percent": 96}]}
    assert worker.used_percent(plus) == 99 and worker.used_percent(claude) == 4
    assert worker.least_used([plus, business, claude], task(), set()) == "chatgpt-business"
    assert worker.least_used([plus, claude], task(), set()) == "claude-pro"
    assert worker.least_used([plus, claude], task(fit="chatgpt"), set()) is None       # plus bez wolnej puli


def test_auto_request_goes_only_to_the_picked_account():
    acc = account(200, 60)
    reqs = [{"task_id": "a", "account_key": None, "run_when": "now"}]
    assert worker.requested([task(id_="a")], reqs, acc, "now", set(), {"a": "chatgpt-business"}) is None
    assert worker.requested([task(id_="a")], reqs, acc, "now", set(), {"a": "claude-pro"})["id"] == "a"


def test_chat_extends_deadline_with_cap():
    start = NOW - timedelta(hours=1)
    assert worker.extended_deadline(NOW + timedelta(minutes=5), start, NOW) == NOW + timedelta(minutes=30)
    assert worker.extended_deadline(NOW + timedelta(hours=2), start, NOW) == NOW + timedelta(hours=2)
    late = NOW - timedelta(hours=3, minutes=50)
    assert worker.extended_deadline(NOW, late, NOW) == late + timedelta(hours=4)


def test_pg_text_strips_what_postgres_rejects():
    assert worker.pg_text("x\x00y\udfffz", 300) == "xy?z"
    assert worker.pg_text("abcdef", 3) == "abc"
