import json
import re

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI

from app import backlog, db, gsheets
from app.deps import current_user
from app.routers import backlog as backlog_router

# Dane testowe są wymyślone — prawdziwy backlog nie trafia do repozytorium
HEADER = ["Tytuł", "Opis", "Status wykonania"]


def sheet_values():
    return [
        [],                                                    # pusty wiersz nad nagłówkiem
        HEADER,
        ["Kalkulator  snów", "Opis A", ""],
        ["Lampa z AI", "Opis B", "w toku"],
        ["", "", ""],                                          # dziura w danych
        ["Kalkulator snów", "Duplikat A", ""],
    ]


# ─── Czyste funkcje ───────────────────────────────────────────────────────

def test_col_letter():
    assert [backlog.col_letter(i) for i in (0, 25, 26, 51, 52)] == ["A", "Z", "AA", "AZ", "BA"]


def test_read_ideas_finds_header_adds_missing_columns_and_assigns_stable_ids():
    ideas = backlog.read_ideas(sheet_values())
    assert ideas["header_row"] == 2
    assert [x["row_no"] for x in ideas["rows"]] == [3, 4, 6]
    assert [x["idea_key"] for x in ideas["rows"]] == ["APP-01", "APP-02", "APP-03"]
    # Nowe kolumny dopisywane za ostatnią istniejącą, w stałej kolejności
    assert ideas["missing"][0] == (3, "ID") and ideas["missing"][-1] == (13, "Uwagi")
    assert ideas["rows"][1]["status"] == "w toku"


def test_existing_ids_are_kept_and_duplicated_ids_reassigned():
    values = [HEADER + ["ID"], ["a", "", "", "APP-07"], ["b", "", "", ""], ["c", "", "", "APP-07"]]
    keys = [x["idea_key"] for x in backlog.read_ideas(values)["rows"]]
    assert keys == ["APP-07", "APP-08", "APP-09"]


def test_columns_are_found_by_name_not_position():
    values = [["Uwagi", "ID", "Opis", "Tytuł", "Szansa rynkowa (0–100)", "AI"],
              ["dup", "APP-03", "x", "Pomysł", "71 %", "Tak"]]
    [row] = backlog.read_ideas(values)["rows"]
    rec = backlog.idea_record(row)
    assert (rec["idea_key"], rec["title"], rec["market_score"], rec["ai_native"], rec["notes"]) == \
           ("APP-03", "Pomysł", 71, True, "dup")


def test_missing_title_header_is_an_error():
    with pytest.raises(backlog.BacklogError):
        backlog.read_ideas([["Nazwa", "Opis"]])


def test_task_record_maps_polish_values_and_defaults():
    rec = backlog.task_record({"task_key": "T-001", "idea_key": "APP-01", "title": "Spec", "description": "",
                               "kind": "specyfikacja", "effort": "s", "fit": "Codex", "priority": "80",
                               "status": "W toku"})
    assert (rec["kind"], rec["effort"], rec["fit"], rec["priority"], rec["status"]) == \
           ("spec", "S", "chatgpt", 80, "in_progress")
    junk = backlog.task_record({"task_key": "T-2", "idea_key": "", "title": "x", "description": "",
                                "kind": "??", "effort": "XL", "fit": "", "priority": "", "status": ""})
    assert (junk["kind"], junk["effort"], junk["fit"], junk["priority"], junk["status"]) == \
           ("build", "M", "any", 50, "queued")


def test_match_import_uses_normalized_title_and_occurrence():
    rows = backlog.read_ideas(sheet_values())["rows"]
    matched, unmatched = backlog.match_import(rows, [
        {"title": "kalkulator snów", "occurrence": 2},
        {"title": "Kalkulator snów"},
        {"title": "Nie ma mnie"},
        {"title": "Lampa z AI", "occurrence": 2},
    ])
    assert sorted(matched) == [3, 6] and matched[6]["occurrence"] == 2
    assert unmatched == ["Nie ma mnie", "Lampa z AI"]


# ─── Import i synchronizacja na arkuszu w pamięci ─────────────────────────

class FakeSheet:
    """Arkusz w pamięci: obsługuje zakresy 'karta'!A1:AZ2000, 'karta'!C4 i 'karta'!A5:I7."""

    def __init__(self, tabs):
        self.tabs = {k: [list(r) for r in v] for k, v in tabs.items()}
        self.writes = []

    @staticmethod
    def _split(rng):
        m = re.fullmatch(r"'((?:[^']|'')+)'!([A-Z]+)(\d+)(?::([A-Z]+)(\d+))?", rng)
        tab = m.group(1).replace("''", "'")

        def col(letters):
            n = 0
            for ch in letters:
                n = n * 26 + ord(ch) - 64
            return n - 1
        return tab, col(m.group(2)), int(m.group(3)) - 1

    async def list_tabs(self, sa, sid):
        return list(self.tabs)

    async def read(self, sa, sid, rng):
        tab, _, _ = self._split(rng)
        rows = self.tabs[tab]
        while rows and not any(rows[-1]):
            rows = rows[:-1]
        return [list(r) for r in rows]

    async def write(self, sa, sid, updates):
        self.writes.append(updates)
        for rng, values in updates:
            tab, c0, r0 = self._split(rng)
            grid = self.tabs[tab]
            for dr, line in enumerate(values):
                while len(grid) <= r0 + dr:
                    grid.append([])
                row = grid[r0 + dr]
                for dc, v in enumerate(line):
                    while len(row) <= c0 + dc:
                        row.append("")
                    row[c0 + dc] = v

    async def add_tab(self, sa, sid, title):
        self.tabs[title] = []

    def column(self, tab, header):
        grid = self.tabs[tab]
        h = backlog.find_header(grid, header if tab != backlog.TASKS_TAB else "ID zadania")
        idx = grid[h].index(header)
        return [r[idx] if idx < len(r) else "" for r in grid[h + 1:]]


@pytest.fixture
def fake(monkeypatch):
    sheet = FakeSheet({"admin_to_do": [["To-Do", "Deadline"]], "pomysły na apps": sheet_values()})
    monkeypatch.setattr(gsheets, "tabs", sheet.list_tabs)
    monkeypatch.setattr(gsheets, "read", sheet.read)
    monkeypatch.setattr(gsheets, "write", sheet.write)
    monkeypatch.setattr(gsheets, "add_tab", sheet.add_tab)
    settings = {"user_id": "user-1", "sheet_id": "S" * 30, "ideas_tab": None, "sa_key_enc": "x"}

    async def _settings(user_id):
        return settings

    stored = []

    async def _store(user_id, loaded):
        stored.append(loaded)
        return {"ideas": len(loaded["ideas"]["rows"]), "tasks": len(loaded["tasks"]["rows"])}

    class Pool:
        async def execute(self, *a):
            return "UPDATE 1"

    monkeypatch.setattr(backlog, "_settings", _settings)
    monkeypatch.setattr(backlog, "_sa", lambda s: {"client_email": "sa@x.iam.gserviceaccount.com"})
    monkeypatch.setattr(backlog, "_store", _store)
    monkeypatch.setattr(db, "pool", lambda: Pool())
    sheet.stored = stored
    return sheet


PAYLOAD = {
    "ideas": [
        {"title": "Lampa z AI", "id": "APP-02", "category": "Dom", "ai_native": True, "market_score": 64,
         "rationale": "Mało konkurencji", "mvp_size": "M", "target_server": "srv-1"},
        {"title": "Kalkulator snów", "occurrence": 2, "id": "APP-03", "notes": "Duplikat APP-01", "market_score": 10},
        {"title": "Nieistniejący", "market_score": 99},
    ],
    "tasks": [
        {"idea": "APP-02", "title": "Specyfikacja MVP", "kind": "spec", "effort": "S", "fit": "any", "priority": 90},
        {"idea": "APP-02", "title": "Prototyp", "kind": "build", "effort": "M", "fit": "claude", "priority": 70},
    ],
}


@pytest.mark.asyncio
async def test_sync_adds_columns_ids_and_tasks_tab_without_touching_user_columns(fake):
    result = await backlog.sync_user("user-1")
    tab = "pomysły na apps"
    assert result == {"ideas": 3, "tasks": 0}
    assert fake.tabs[tab][1][:4] == HEADER + ["ID"] and fake.tabs[tab][1][-1] == "Uwagi"
    assert fake.column(tab, "ID")[:2] == ["APP-01", "APP-02"]
    assert fake.tabs[tab][3][:3] == ["Lampa z AI", "Opis B", "w toku"]
    assert fake.tabs["Zadania"][0] == list(backlog.TASK_COLS.values())
    assert fake.tabs["admin_to_do"] == [["To-Do", "Deadline"]]           # inne karty nietknięte


@pytest.mark.asyncio
async def test_import_writes_enrichment_and_tasks_and_is_idempotent(fake):
    first = await backlog.import_enrichment("user-1", PAYLOAD)
    tab = "pomysły na apps"
    assert first["matched"] == 2 and first["unmatched"] == ["Nieistniejący"] and first["tasks_added"] == 2
    assert fake.column(tab, "Szansa rynkowa (0–100)")[:4] == ["", 64, "", 10]
    assert fake.column(tab, "AI")[1] == "tak" and fake.column(tab, "Serwer docelowy")[1] == "srv-1"
    assert fake.column(tab, "Status wykonania")[1] == "w toku"                # kolumna użytkownika bez zmian
    tasks = fake.tabs["Zadania"]
    assert [r[0] for r in tasks[1:]] == ["T-001", "T-002"]
    assert tasks[1][1:3] == ["APP-02", "Specyfikacja MVP"] and tasks[1][4] == "specyfikacja"
    assert tasks[2][6] == "Claude Code" and tasks[2][8] == "do zrobienia"
    # ponowny import: oceny nadpisane, zadania nie dublują się, wpisany ręcznie serwer zostaje
    fake.tabs[tab][3][fake.tabs[tab][1].index("Serwer docelowy")] = "srv-ręczny"
    second = await backlog.import_enrichment("user-1", PAYLOAD)
    assert second["tasks_added"] == 0 and second["tasks_skipped"] == 2
    assert len(fake.tabs["Zadania"]) == 3 and fake.column(tab, "Serwer docelowy")[1] == "srv-ręczny"


@pytest.mark.asyncio
async def test_import_maps_task_ideas_to_ids_already_in_sheet(fake):
    tab = "pomysły na apps"
    fake.tabs[tab][1].append("ID")
    fake.tabs[tab][3] += ["", "APP-42"] if len(fake.tabs[tab][3]) == 2 else ["APP-42"]
    await backlog.import_enrichment("user-1", PAYLOAD)
    assert [r[1] for r in fake.tabs["Zadania"][1:]] == ["APP-42", "APP-42"]


@pytest.mark.asyncio
async def test_task_status_is_written_back_to_sheet(fake):
    await backlog.import_enrichment("user-1", PAYLOAD)
    await backlog.write_task_status("user-1", "T-002", "done")
    assert fake.tabs["Zadania"][2][8] == "zrobione"


# ─── Konto serwisowe i token OAuth ────────────────────────────────────────

def service_account():
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                            serialization.NoEncryption()).decode()
    raw = json.dumps({"type": "service_account", "client_email": "agx@proj.iam.gserviceaccount.com",
                      "private_key": pem, "private_key_id": "kid-1"})
    return raw, key.public_key()


def test_parse_inputs():
    assert gsheets.parse_sheet_id("https://docs.google.com/spreadsheets/d/1oKYAlj17F9xOh2Fe98O1eJGe/edit#gid=0") \
        == "1oKYAlj17F9xOh2Fe98O1eJGe"
    with pytest.raises(gsheets.SheetsError):
        gsheets.parse_sheet_id("https://example.com/nope")
    with pytest.raises(gsheets.SheetsError):
        gsheets.parse_service_account(json.dumps({"type": "authorized_user", "client_email": "a", "private_key": "b"}))
    with pytest.raises(gsheets.SheetsError):
        gsheets.parse_service_account("{not json")


@pytest.mark.asyncio
async def test_access_token_uses_signed_jwt_and_is_cached(monkeypatch):
    raw, public = service_account()
    sa = gsheets.parse_service_account(raw)
    calls = []

    def handler(request: httpx.Request):
        form = dict(x.split("=", 1) for x in request.content.decode().split("&"))
        claims = jwt.decode(form["assertion"], public, algorithms=["RS256"], audience="https://oauth2.googleapis.com/token")
        calls.append(claims)
        return httpx.Response(200, json={"access_token": "ya29.test", "expires_in": 3599})

    monkeypatch.setattr(gsheets, "_client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    gsheets._tokens.clear()
    assert await gsheets.access_token(sa) == "ya29.test"
    assert await gsheets.access_token(sa) == "ya29.test"
    assert len(calls) == 1 and calls[0]["iss"] == sa["client_email"] and "spreadsheets" in calls[0]["scope"]


@pytest.mark.asyncio
async def test_permission_error_explains_sharing(monkeypatch):
    def handler(request):
        return httpx.Response(403, json={"error": {"message": "The caller does not have permission"}})

    monkeypatch.setattr(gsheets, "_client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    gsheets._tokens["x@y"] = ("tok", 9e12)
    with pytest.raises(gsheets.SheetsError, match="udostępnij arkusz"):
        await gsheets.tabs({"client_email": "x@y"}, "S" * 30)


# ─── API ──────────────────────────────────────────────────────────────────

class SourcePool:
    def __init__(self):
        self.row = None

    async def execute(self, query, *args):
        if query.lstrip().startswith("INSERT INTO gw_backlog_settings"):
            self.row = {"sheet_id": args[1], "sa_email": args[2], "sa_key_enc": args[3], "ideas_tab": None,
                        "last_sync_at": None, "last_error": "Brak dostępu"}
        return "OK"

    async def fetchrow(self, query, *args):
        return {k: v for k, v in self.row.items() if k != "sa_key_enc"} if self.row else None


@pytest.mark.asyncio
async def test_connect_stores_encrypted_key_and_never_returns_it(monkeypatch):
    raw, _ = service_account()
    pool = SourcePool()
    monkeypatch.setattr(db, "pool", lambda: pool)
    monkeypatch.setattr(backlog_router, "encrypt_secret", lambda t: "ENC")

    async def failing_sync(user_id):
        raise backlog.BacklogError("Brak dostępu")

    monkeypatch.setattr(backlog, "sync_user", failing_sync)
    app = FastAPI()
    app.include_router(backlog_router.router)
    app.dependency_overrides[current_user] = lambda: {"id": "user-1", "role": "admin"}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        ok = await c.put("/api/backlog/source", json={
            "sheet_url": "https://docs.google.com/spreadsheets/d/1oKYAlj17F9xOh2Fe98O1eJGe/edit", "service_account": raw})
        bad = await c.put("/api/backlog/source", json={
            "sheet_url": "https://docs.google.com/spreadsheets/d/1oKYAlj17F9xOh2Fe98O1eJGe/edit",
            "service_account": json.dumps({"type": "authorized_user"}) + " " * 100})
    assert ok.status_code == 200 and bad.status_code == 422
    body = json.dumps(ok.json())
    assert "PRIVATE KEY" not in body and "ENC" not in body
    assert ok.json()["source"]["sa_email"] == "agx@proj.iam.gserviceaccount.com"
    assert ok.json()["source"]["last_error"] == "Brak dostępu" and pool.row["sa_key_enc"] == "ENC"


# ─── Ocena AI i specyfikacje ──────────────────────────────────────────────

from app import ai_assist  # noqa: E402


def test_parse_json_tolerates_fences_and_preamble():
    assert ai_assist.parse_json('Oto ocena:\n```json\n{"market_score": 61}\n```') == {"market_score": 61}
    with pytest.raises(ai_assist.AIError):
        ai_assist.parse_json("brak")


def test_clean_assessment_clamps_and_signs_rationale():
    out = ai_assist.clean_assessment({"market_score": "140", "mvp_size": "xxl", "ai_native": 1,
                                      "rationale": "Silny problem."}, "claude-x", "2026-12-18")
    assert out["market_score"] == 100 and out["mvp_size"] == "M" and out["ai_native"] is True
    assert out["rationale"].endswith("— ocena AI (claude-x, 2026-12-18)")
    with pytest.raises(ai_assist.AIError):
        ai_assist.clean_assessment({"market_score": "dużo"}, "m", "d")


def test_clean_markdown_strips_code_fence():
    assert ai_assist.clean_markdown("```markdown\n# Tytuł\n\ntekst\n```") == "# Tytuł\n\ntekst"


@pytest.mark.asyncio
async def test_assessment_is_written_to_sheet_by_id(fake):
    await backlog.import_enrichment("user-1", PAYLOAD)          # nadaje ID w arkuszu
    fields = ai_assist.clean_assessment({"market_score": 47, "category": "Dom", "mvp_size": "S",
                                         "rationale": "R"}, "m", "2026-12-18")
    await backlog.write_idea_fields("user-1", "APP-02", fields)
    tab = "pomysły na apps"
    assert fake.column(tab, "Szansa rynkowa (0–100)")[1] == 47
    assert fake.column(tab, "Rozmiar MVP")[1] == "S"
    assert fake.column(tab, "Tytuł")[1] == "Lampa z AI"


@pytest.mark.asyncio
async def test_import_stores_specs_for_matched_ideas(fake, monkeypatch):
    calls = []

    class Pool:
        async def execute(self, sql, *args):
            if "gw_app_specs" in sql:
                calls.append(args)
            return "INSERT 0 1"

    monkeypatch.setattr(db, "pool", lambda: Pool())
    payload = {**PAYLOAD, "specs": [{"idea": "APP-02", "markdown": "# APP-02 spec\n\ntreść"},
                                    {"idea": "APP-02", "markdown": ""}]}
    result = await backlog.import_enrichment("user-1", payload)
    assert result["specs"] == 1 and calls[0][1:] == ("APP-02", "# APP-02 spec\n\ntreść")


@pytest.mark.asyncio
async def test_assess_endpoint_writes_sheet_then_db_and_accepted_spec_blocks_generation(monkeypatch):
    from datetime import datetime, timezone
    idea = {"user_id": "user-1", "idea_key": "APP-07", "row_no": 9, "title": "Agent cen", "description": "D",
            "status": "", "category": "", "ai_native": False, "market_score": None, "rationale": "",
            "audience": "", "mvp_size": "", "target_server": "", "notes": "", "synced_at": datetime.now(timezone.utc)}
    executed, written = [], []

    class Pool:
        async def fetchrow(self, sql, *a):
            if "gw_app_ideas" in sql:
                return idea
            return {"markdown": "# spec", "status": "accepted", "source": "claude", "model": None,
                    "feedback": "", "updated_at": datetime.now(timezone.utc)}

        async def fetch(self, sql, *a):
            return []

        async def execute(self, sql, *a):
            executed.append(a)
            return "UPDATE 1"

    async def complete(user_id, system, prompt, max_tokens=2000):
        assert "APP-07" in prompt
        return '{"market_score": 58, "category": "Nieruchomości", "mvp_size": "M", "rationale": "OK"}', "model-x"

    async def write_fields(user_id, key, fields):
        written.append((key, fields))

    monkeypatch.setattr(db, "pool", lambda: Pool())
    monkeypatch.setattr(ai_assist, "complete", complete)
    monkeypatch.setattr(backlog, "write_idea_fields", write_fields)
    app = FastAPI()
    app.include_router(backlog_router.router)
    app.dependency_overrides[current_user] = lambda: {"id": "user-1", "role": "admin"}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        r = await c.post("/api/backlog/ideas/APP-07/assess")
        g = await c.post("/api/backlog/ideas/APP-07/spec/generate")
    assert r.status_code == 200 and r.json()["market_score"] == 58
    assert written[0][0] == "APP-07" and executed[0][4] == 58
    assert g.status_code == 409


# ─── Start pracy agenta z karty aplikacji ─────────────────────────────────

class AgentPool:
    def __init__(self, spec_status="accepted", tasks=None):
        self.spec_status, self.tasks, self.requests, self.inserted = spec_status, list(tasks or []), [], []

    async def fetchrow(self, query, *args):
        if "gw_app_ideas" in query:
            return {"idea_key": args[1], "title": "Wyszukiwarka", "description": "Rozwiń artex-plus"}
        if "gw_app_specs" in query:
            return None if self.spec_status is None else {
                "markdown": "# Spec", "status": self.spec_status, "source": "user", "model": None, "feedback": "",
                "updated_at": __import__("datetime").datetime(2026, 12, 26)}
        if "gw_worker_settings" in query:
            return None
        raise AssertionError(query)

    async def fetch(self, query, *args):
        return [t for t in self.tasks if t["project"].split(" · ")[0] == args[1]]

    async def fetchval(self, query, *args):
        if query.lstrip().startswith("UPDATE gw_work_tasks"):
            self.tasks[0].update(status="queued", pinned=True)
            return args[0]
        self.inserted.append(args)
        return "new-task"

    async def execute(self, query, *args):
        self.requests.append(args)
        return "INSERT 0 1"


async def agent_call(monkeypatch, pool, when="now"):
    monkeypatch.setattr(db, "pool", lambda: pool)
    app = FastAPI()
    app.include_router(backlog_router.router)
    app.dependency_overrides[current_user] = lambda: {"id": "user-1", "role": "admin"}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        return await c.post("/api/backlog/ideas/APP-77/agent", json={"when": when})


@pytest.mark.asyncio
async def test_agent_start_creates_pinned_build_task_and_now_request(monkeypatch):
    pool = AgentPool()
    r = await agent_call(monkeypatch, pool)
    assert r.status_code == 200 and r.json()["created"] and r.json()["task_id"] == "new-task"
    assert pool.inserted[0][3] == "APP-77 · Wyszukiwarka"          # projekt → idea_of = APP-77
    assert pool.requests == [("new-task", "user-1")]                 # zlecenie „teraz”, konto automatycznie


@pytest.mark.asyncio
async def test_agent_start_reuses_existing_task_and_queue_only(monkeypatch):
    pool = AgentPool(tasks=[{"id": "t1", "project": "APP-77 · X", "status": "blocked"}])
    r = await agent_call(monkeypatch, pool, when="queue")
    assert r.status_code == 200 and not r.json()["created"] and r.json()["task_id"] == "t1"
    assert pool.tasks[0]["status"] == "queued" and pool.tasks[0]["pinned"] and pool.requests == []


@pytest.mark.asyncio
async def test_agent_start_needs_accepted_spec_and_idle_agent(monkeypatch):
    assert (await agent_call(monkeypatch, AgentPool(spec_status="draft"))).status_code == 409
    busy = AgentPool(tasks=[{"id": "t1", "project": "APP-77 · X", "status": "in_progress"}])
    assert (await agent_call(monkeypatch, busy)).status_code == 409


# ─── Specyfikacja AI generowana w tle ─────────────────────────────────────

class MemRedis:
    def __init__(self):
        self.data = {}

    async def get(self, k):
        return self.data.get(k)

    async def set(self, k, v, ex=None):
        self.data[k] = v

    async def delete(self, k):
        self.data.pop(k, None)


def spec_app(monkeypatch, complete, spec_row=None):
    import asyncio
    from datetime import datetime, timezone
    from app import ai_assist
    idea = {"user_id": "user-1", "idea_key": "APP-78", "row_no": 3, "title": "Parkingi", "description": "D",
            "status": "", "category": "", "ai_native": False, "market_score": None, "rationale": "",
            "audience": "", "mvp_size": "", "target_server": "", "notes": "", "synced_at": datetime.now(timezone.utc)}
    saved = []

    class Pool:
        async def fetchrow(self, sql, *a):
            if "gw_app_ideas" in sql:
                return idea
            if "gw_app_specs" in sql:
                return saved[-1] if saved else spec_row
            return None

        async def fetch(self, sql, *a):
            return []

        async def execute(self, sql, *a):
            saved.append({"markdown": a[2], "status": "draft", "source": "ai", "model": a[3], "feedback": "",
                          "updated_at": datetime.now(timezone.utc)})
            return "INSERT 0 1"

    redis = MemRedis()
    monkeypatch.setattr(db, "pool", lambda: Pool())
    monkeypatch.setattr(db, "redis", lambda: redis)
    monkeypatch.setattr(ai_assist, "complete", complete)
    monkeypatch.setattr(backlog_router, "_source", lambda uid: asyncio.sleep(0))
    app = FastAPI()
    app.include_router(backlog_router.router)
    app.dependency_overrides[current_user] = lambda: {"id": "user-1", "role": "admin"}
    return app, saved, redis


async def drain():
    import asyncio
    while backlog_router._spec_tasks:
        await asyncio.gather(*list(backlog_router._spec_tasks))


@pytest.mark.asyncio
async def test_spec_generate_returns_at_once_and_card_shows_result_when_done(monkeypatch):
    import asyncio
    gate = asyncio.Event()
    calls = []

    async def complete(user_id, system, prompt, max_tokens=2000):
        calls.append(prompt)
        await gate.wait()
        return "# Specyfikacja APP-78\n\n" + "treść " * 80, "model-x"

    app, saved, _ = spec_app(monkeypatch, complete)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        g = await c.post("/api/backlog/ideas/APP-78/spec/generate")
        assert g.status_code == 202 and g.json()["spec_job"]["state"] == "running"
        await asyncio.sleep(0)
        again = await c.post("/api/backlog/ideas/APP-78/spec/generate")   # drugi klik nie płaci drugi raz
        card = (await c.get("/api/backlog/ideas/APP-78")).json()
        assert card["spec_job"]["state"] == "running" and card["spec"] is None
        gate.set()
        await drain()
        card = (await c.get("/api/backlog/ideas/APP-78")).json()
    assert again.status_code == 202 and len(calls) == 1
    assert card["spec_job"] is None and card["spec"]["model"] == "model-x" and saved


@pytest.mark.asyncio
async def test_spec_generate_error_is_shown_once(monkeypatch):
    from app import ai_assist

    async def complete(user_id, system, prompt, max_tokens=2000):
        raise ai_assist.AIError("Żaden model nie odpowiedział: x")

    app, saved, _ = spec_app(monkeypatch, complete)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        await c.post("/api/backlog/ideas/APP-78/spec/generate")
        await drain()
        first = (await c.get("/api/backlog/ideas/APP-78")).json()
        second = (await c.get("/api/backlog/ideas/APP-78")).json()
    assert first["spec_job"] == {"state": "error", "error": "Żaden model nie odpowiedział: x"}
    assert second["spec_job"] is None and not saved
