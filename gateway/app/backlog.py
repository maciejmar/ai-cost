"""Backlog pomysłów z Google Sheets → dashboard App design + kolejka zadań (gw_work_tasks).

Arkusz jest źródłem prawdy. Bramka:
  * dopisuje brakujące kolumny oceny na karcie z pomysłami (nagłówki po polsku, szukane po nazwie,
    więc kolejność i nowe kolumny użytkownika nie przeszkadzają),
  * nadaje pomysłom i zadaniom stałe ID (APP-07, T-012), żeby przetrwały sortowanie i wstawianie wierszy,
  * trzyma zadania na osobnej karcie „Zadania” i synchronizuje je z kolejką proponowaną w alertach,
  * zapisuje zwrotnie zmiany z UI (status zadania, serwer docelowy).
Treść pomysłów nie trafia do repozytorium — żyje w arkuszu i w bazie.
"""
from __future__ import annotations

import asyncio
import re

import structlog

from . import db, gsheets
from .config import get_settings
from .security import decrypt_secret

log = structlog.get_logger().bind(service="gateway", component="backlog")

TASKS_TAB = "Zadania"
READ_RANGE = "A1:AZ2000"
LOCK_KEY = "gw:backlog:lock"

# Kolumny karty z pomysłami: pole → nagłówek. Pierwsze trzy są użytkownika (nie nadpisujemy treści).
IDEA_COLS: dict[str, str] = {
    "title": "Tytuł",
    "description": "Opis",
    "status": "Status wykonania",
    "idea_key": "ID",
    "category": "Kategoria",
    "ai_native": "AI",
    "market_score": "Szansa rynkowa (0–100)",
    "rationale": "Uzasadnienie oceny",
    "audience": "Dla kogo",
    "mvp_size": "Rozmiar MVP",
    "target_server": "Serwer docelowy",
    "source_repo": "Repozytorium startowe",
    "target_repo": "Repozytorium docelowe",
    "notes": "Uwagi",
}
USER_FIELDS = ("title", "description", "status")
ENRICH_FIELDS = ("category", "ai_native", "market_score", "rationale", "audience", "mvp_size", "notes")

TASK_COLS: dict[str, str] = {
    "task_key": "ID zadania",
    "idea_key": "ID pomysłu",
    "title": "Zadanie",
    "description": "Opis",
    "kind": "Rodzaj",
    "effort": "Rozmiar",
    "fit": "Narzędzie",
    "priority": "Priorytet",
    "status": "Status",
}

# Wartości w arkuszu po polsku ↔ kody w bazie
KIND_PL = {"spec": "specyfikacja", "build": "budowa", "test": "testy", "review": "przegląd",
           "deploy": "wdrożenie", "research": "research"}
FIT_PL = {"claude": "Claude Code", "chatgpt": "Codex", "any": "dowolne"}
STATUS_PL = {"queued": "do zrobienia", "in_progress": "w toku", "blocked": "zablokowane",
             "done": "zrobione", "dropped": "porzucone"}
EFFORTS = ("S", "M", "L")


class BacklogError(Exception):
    pass


# ─── Czyste funkcje (testowane bez sieci) ────────────────────────────────────────────────────

def norm(text) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip().casefold()


def col_letter(idx: int) -> str:
    """0 → A, 25 → Z, 26 → AA."""
    out = ""
    idx += 1
    while idx:
        idx, rem = divmod(idx - 1, 26)
        out = chr(65 + rem) + out
    return out


def cell(values: list[list[str]], r: int, c: int | None) -> str:
    if c is None or r >= len(values) or c >= len(values[r]):
        return ""
    return str(values[r][c]).strip()


def find_header(values: list[list[str]], marker: str, scan: int = 5) -> int | None:
    """Indeks wiersza nagłówka: pierwszy z pierwszych `scan` wierszy, w którym jest komórka `marker`."""
    for i, row in enumerate(values[:scan]):
        if any(norm(v) == norm(marker) for v in row):
            return i
    return None


def column_map(header_row: list[str], cols: dict[str, str]) -> tuple[dict[str, int], list[tuple[int, str]]]:
    """Pole → indeks kolumny; brakujące kolumny dostają kolejne wolne indeksy (do dopisania nagłówka)."""
    by_name = {}
    for i, v in enumerate(header_row):
        by_name.setdefault(norm(v), i)
    mapping, missing = {}, []
    nxt = len(header_row)
    for field, header in cols.items():
        if norm(header) in by_name:
            mapping[field] = by_name[norm(header)]
        else:
            mapping[field] = nxt
            missing.append((nxt, header))
            nxt += 1
    return mapping, missing


def _next_number(keys: list[str], prefix: str) -> int:
    nums = [int(m.group(1)) for k in keys if (m := re.fullmatch(prefix + r"-(\d+)", k or ""))]
    return max(nums, default=0) + 1


def parse_score(value) -> int | None:
    m = re.search(r"\d{1,3}", str(value or ""))
    return max(0, min(100, int(m.group()))) if m else None


def parse_bool(value) -> bool:
    return norm(value) in ("tak", "yes", "true", "1", "✓", "ai")


def _from_pl(value: str, table: dict[str, str], default: str) -> str:
    v = norm(value)
    for code, pl in table.items():
        if v in (code, norm(pl)):
            return code
    return default


def read_ideas(values: list[list[str]]) -> dict:
    """Wiersze pomysłów + plan zapisu (brakujące nagłówki i ID). Wiersze bez tytułu są pomijane."""
    h = find_header(values, IDEA_COLS["title"])
    if h is None:
        raise BacklogError(f"Nie znaleziono nagłówka „{IDEA_COLS['title']}” w pierwszych wierszach karty")
    cols, missing = column_map(values[h], IDEA_COLS)
    rows = []
    for r in range(h + 1, len(values)):
        title = cell(values, r, cols["title"])
        if not title:
            continue
        rows.append({
            "row_no": r + 1,
            **{f: cell(values, r, cols[f]) for f in IDEA_COLS},
        })
    # Stałe ID dla wierszy bez ID (kolejne numery po najwyższym istniejącym)
    n = _next_number([x["idea_key"] for x in rows], "APP")
    seen: set[str] = set()
    new_ids = []
    for x in rows:
        if not x["idea_key"] or x["idea_key"] in seen:        # brak albo zdublowane ID (skopiowany wiersz)
            x["idea_key"] = f"APP-{n:02d}"
            n += 1
            new_ids.append(x)
        seen.add(x["idea_key"])
    return {"header_row": h + 1, "cols": cols, "missing": missing, "rows": rows, "new_ids": new_ids}


def idea_record(x: dict) -> dict:
    return {
        "idea_key": x["idea_key"], "row_no": x["row_no"], "title": x["title"], "description": x["description"],
        "status": x["status"], "category": x["category"], "ai_native": parse_bool(x["ai_native"]),
        "market_score": parse_score(x["market_score"]), "rationale": x["rationale"], "audience": x["audience"],
        "mvp_size": x["mvp_size"], "target_server": x["target_server"], "source_repo": x["source_repo"],
        "target_repo": x["target_repo"], "notes": x["notes"],
    }


def read_tasks(values: list[list[str]]) -> dict:
    h = find_header(values, TASK_COLS["task_key"], scan=3)
    if h is None:                                   # pusta karta
        return {"header_row": 1, "cols": {f: i for i, f in enumerate(TASK_COLS)},
                "missing": list(enumerate(TASK_COLS.values())), "rows": [], "new_ids": [], "next_row": 2}
    cols, missing = column_map(values[h], TASK_COLS)
    rows = []
    for r in range(h + 1, len(values)):
        title = cell(values, r, cols["title"])
        if not title:
            continue
        rows.append({"row_no": r + 1, **{f: cell(values, r, cols[f]) for f in TASK_COLS}})
    n = _next_number([x["task_key"] for x in rows], "T")
    seen: set[str] = set()
    new_ids = []
    for x in rows:
        if not x["task_key"] or x["task_key"] in seen:
            x["task_key"] = f"T-{n:03d}"
            n += 1
            new_ids.append(x)
        seen.add(x["task_key"])
    return {"header_row": h + 1, "cols": cols, "missing": missing, "rows": rows, "new_ids": new_ids,
            "next_row": max([h + 2] + [x["row_no"] + 1 for x in rows])}


def task_record(x: dict) -> dict:
    priority = parse_score(x["priority"])
    effort = (x["effort"] or "M").strip().upper()[:1]
    return {
        "source_ref": x["task_key"], "idea_key": x["idea_key"], "title": x["title"][:200],
        "description": x["description"][:4000],
        "kind": _from_pl(x["kind"], KIND_PL, "build"),
        "effort": effort if effort in EFFORTS else "M",
        "fit": _from_pl(x["fit"], FIT_PL, "any"),
        "priority": 50 if priority is None else priority,
        "status": _from_pl(x["status"], STATUS_PL, "queued"),
    }


def header_updates(tab: str, header_row: int, missing: list[tuple[int, str]]) -> list[tuple[str, list[list]]]:
    return [(gsheets.a1(tab, f"{col_letter(c)}{header_row}"), [[name]]) for c, name in missing]


def match_import(rows: list[dict], items: list[dict]) -> tuple[dict[int, dict], list[str]]:
    """Dopasowanie pozycji importu do wierszy: znormalizowany tytuł + numer wystąpienia (duplikaty tytułów)."""
    by_title: dict[str, list[dict]] = {}
    for x in rows:
        by_title.setdefault(norm(x["title"]), []).append(x)
    matched, unmatched = {}, []
    for it in items:
        cands = by_title.get(norm(it.get("title")), [])
        occ = int(it.get("occurrence") or 1)
        if 1 <= occ <= len(cands):
            matched[cands[occ - 1]["row_no"]] = it
        else:
            unmatched.append(str(it.get("title")))
    return matched, unmatched


def sheet_value(field: str, value):
    if field == "ai_native":
        return "tak" if value else "nie"
    if field == "market_score":
        return None if value is None else int(value)
    return "" if value is None else str(value)


# ─── Dostęp do arkusza ───────────────────────────────────────────────────────────────────────

async def _settings(user_id) -> dict:
    row = await db.pool().fetchrow("SELECT * FROM gw_backlog_settings WHERE user_id = $1", user_id)
    if not row:
        raise BacklogError("Arkusz nie jest podłączony")
    return dict(row)


def _sa(settings: dict) -> dict:
    raw = decrypt_secret(settings["sa_key_enc"])
    if not raw:
        raise BacklogError("Nie da się odszyfrować klucza konta serwisowego — wgraj go ponownie")
    return gsheets.parse_service_account(raw)


async def _ideas_tab(sa: dict, settings: dict) -> str:
    """Karta z pomysłami: zapamiętana albo pierwsza, która ma nagłówek „Tytuł”."""
    tabs = await gsheets.tabs(sa, settings["sheet_id"])
    if settings.get("ideas_tab") in tabs:
        return settings["ideas_tab"]
    for tab in tabs:
        if tab == TASKS_TAB:
            continue
        head = await gsheets.read(sa, settings["sheet_id"], gsheets.a1(tab, "A1:Z5"))
        if find_header(head, IDEA_COLS["title"]) is not None:
            await db.pool().execute("UPDATE gw_backlog_settings SET ideas_tab = $2 WHERE user_id = $1",
                                    settings["user_id"], tab)
            return tab
    raise BacklogError(f"Żadna karta arkusza nie ma kolumny „{IDEA_COLS['title']}”")


async def _load(sa: dict, settings: dict) -> dict:
    sid = settings["sheet_id"]
    tab = await _ideas_tab(sa, settings)
    if TASKS_TAB not in await gsheets.tabs(sa, sid):
        await gsheets.add_tab(sa, sid, TASKS_TAB)
    ideas = read_ideas(await gsheets.read(sa, sid, gsheets.a1(tab, READ_RANGE)))
    tasks = read_tasks(await gsheets.read(sa, sid, gsheets.a1(TASKS_TAB, READ_RANGE)))
    return {"tab": tab, "ideas": ideas, "tasks": tasks}


def _structure_updates(sheet: dict) -> list[tuple[str, list[list]]]:
    """Brakujące nagłówki + nowe ID (pomysłów i zadań)."""
    tab, ideas, tasks = sheet["tab"], sheet["ideas"], sheet["tasks"]
    ups = header_updates(tab, ideas["header_row"], ideas["missing"])
    ups += header_updates(TASKS_TAB, tasks["header_row"], tasks["missing"])
    for x in ideas["new_ids"]:
        ups.append((gsheets.a1(tab, f"{col_letter(ideas['cols']['idea_key'])}{x['row_no']}"), [[x["idea_key"]]]))
    for x in tasks["new_ids"]:
        ups.append((gsheets.a1(TASKS_TAB, f"{col_letter(tasks['cols']['task_key'])}{x['row_no']}"), [[x["task_key"]]]))
    return ups


async def _store(user_id, sheet: dict) -> dict:
    """Kopia arkusza → baza. Zadania z arkusza trafiają do kolejki (source='sheet', source_ref=ID zadania)."""
    ideas = [idea_record(x) for x in sheet["ideas"]["rows"]]
    titles = {i["idea_key"]: i["title"] for i in ideas}
    tasks = [task_record(x) for x in sheet["tasks"]["rows"]]
    pool = db.pool()
    async with pool.acquire() as con, con.transaction():
        await con.execute("DELETE FROM gw_app_ideas WHERE user_id = $1 AND NOT (idea_key = ANY($2::text[]))",
                          user_id, [i["idea_key"] for i in ideas])
        for i in ideas:
            await con.execute(
                """
                INSERT INTO gw_app_ideas (user_id, idea_key, row_no, title, description, status, category, ai_native,
                                          market_score, rationale, audience, mvp_size, target_server, notes,
                                          source_repo, target_repo, synced_at)
                VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15,$16,NOW())
                ON CONFLICT (user_id, idea_key) DO UPDATE SET
                    row_no = EXCLUDED.row_no, title = EXCLUDED.title, description = EXCLUDED.description,
                    status = EXCLUDED.status, category = EXCLUDED.category, ai_native = EXCLUDED.ai_native,
                    market_score = EXCLUDED.market_score, rationale = EXCLUDED.rationale,
                    audience = EXCLUDED.audience, mvp_size = EXCLUDED.mvp_size,
                    target_server = EXCLUDED.target_server, notes = EXCLUDED.notes,
                    source_repo = EXCLUDED.source_repo, target_repo = EXCLUDED.target_repo, synced_at = NOW()
                """,
                user_id, i["idea_key"], i["row_no"], i["title"], i["description"], i["status"], i["category"],
                i["ai_native"], i["market_score"], i["rationale"], i["audience"], i["mvp_size"],
                i["target_server"], i["notes"], i["source_repo"], i["target_repo"],
            )
        await con.execute(
            "DELETE FROM gw_work_tasks WHERE user_id = $1 AND source = 'sheet' AND NOT (source_ref = ANY($2::text[]))",
            user_id, [t["source_ref"] for t in tasks],
        )
        for t in tasks:
            project = f"{t['idea_key']} · {titles[t['idea_key']]}" if t["idea_key"] in titles else t["idea_key"]
            updated = await con.execute(
                """UPDATE gw_work_tasks SET title = $3, description = $4, project = $5, kind = $6, effort = $7,
                          fit = $8, priority = $9, status = $10, updated_at = NOW()
                    WHERE user_id = $1 AND source = 'sheet' AND source_ref = $2""",
                user_id, t["source_ref"], t["title"], t["description"], project[:120], t["kind"], t["effort"],
                t["fit"], t["priority"], t["status"],
            )
            if updated == "UPDATE 0":
                await con.execute(
                    """INSERT INTO gw_work_tasks (user_id, title, description, project, kind, effort, fit, priority,
                                                  status, source, source_ref)
                       VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,'sheet',$10)""",
                    user_id, t["title"], t["description"], project[:120], t["kind"], t["effort"], t["fit"],
                    t["priority"], t["status"], t["source_ref"],
                )
        await con.execute(
            "UPDATE gw_backlog_settings SET last_sync_at = NOW(), last_error = NULL WHERE user_id = $1", user_id)
    return {"ideas": len(ideas), "tasks": len(tasks)}


async def _record_error(user_id, error: str) -> None:
    await db.pool().execute("UPDATE gw_backlog_settings SET last_error = $2 WHERE user_id = $1", user_id, error[:300])


async def sync_user(user_id) -> dict:
    settings = await _settings(user_id)
    try:
        sa = _sa(settings)
        sheet = await _load(sa, settings)
        await gsheets.write(sa, settings["sheet_id"], _structure_updates(sheet))
        return await _store(user_id, sheet)
    except (gsheets.SheetsError, BacklogError) as exc:
        await _record_error(user_id, str(exc))
        raise BacklogError(str(exc)) from None


async def import_enrichment(user_id, payload: dict) -> dict:
    """Wpisuje oceny i rozbicie na zadania (przygotowane przez Claude'a) do arkusza, potem synchronizuje.

    Idempotentne: ponowny import nadpisuje kolumny oceny, a zadania o tym samym tytule w tym samym pomyśle
    nie są dodawane drugi raz. Nie rusza kolumn użytkownika (Tytuł, Opis, Status) ani wpisanego serwera."""
    settings = await _settings(user_id)
    try:
        sa = _sa(settings)
        sid = settings["sheet_id"]
        sheet = await _load(sa, settings)
        tab, ideas, tasks = sheet["tab"], sheet["ideas"], sheet["tasks"]
        ups = _structure_updates(sheet)

        matched, unmatched = match_import(ideas["rows"], payload.get("ideas", []))
        id_map: dict[str, str] = {}                     # ID z pliku → ID w arkuszu
        rows_by_no = {x["row_no"]: x for x in ideas["rows"]}
        for row_no, it in matched.items():
            row = rows_by_no[row_no]
            if it.get("id"):
                id_map[it["id"]] = row["idea_key"]
            for f in ENRICH_FIELDS:
                if f in it:
                    ups.append((gsheets.a1(tab, f"{col_letter(ideas['cols'][f])}{row_no}"),
                                [[sheet_value(f, it[f])]]))
            if it.get("target_server") and not row["target_server"]:
                ups.append((gsheets.a1(tab, f"{col_letter(ideas['cols']['target_server'])}{row_no}"),
                            [[str(it["target_server"])]]))

        existing = {(x["idea_key"], norm(x["title"])) for x in tasks["rows"]}
        n = _next_number([x["task_key"] for x in tasks["rows"]], "T")
        new_rows, skipped = [], 0
        for t in payload.get("tasks", []):
            idea_key = id_map.get(t.get("idea"), t.get("idea"))
            if (idea_key, norm(t.get("title"))) in existing or not t.get("title"):
                skipped += 1
                continue
            existing.add((idea_key, norm(t["title"])))
            values = {
                "task_key": f"T-{n:03d}", "idea_key": idea_key or "", "title": t["title"],
                "description": t.get("description", ""), "kind": KIND_PL.get(t.get("kind"), t.get("kind") or ""),
                "effort": t.get("effort", "M"), "fit": FIT_PL.get(t.get("fit"), t.get("fit") or ""),
                "priority": int(t.get("priority", 50)), "status": STATUS_PL["queued"],
            }
            n += 1
            width = max(tasks["cols"].values()) + 1
            line = [""] * width
            for f, c in tasks["cols"].items():
                line[c] = values[f]
            new_rows.append(line)
        if new_rows:
            start = tasks["next_row"]
            ups.append((gsheets.a1(TASKS_TAB, f"A{start}:{col_letter(len(new_rows[0]) - 1)}{start + len(new_rows) - 1}"),
                        new_rows))
        await gsheets.write(sa, sid, ups)
        stored = await _store(user_id, await _load(sa, settings))
        specs = await store_specs(user_id, payload.get("specs", []), id_map)
    except (gsheets.SheetsError, BacklogError) as exc:
        await _record_error(user_id, str(exc))
        raise BacklogError(str(exc)) from None
    return {"matched": len(matched), "unmatched": unmatched, "tasks_added": len(new_rows),
            "tasks_skipped": skipped, "specs": specs, **stored}


async def _find_row(sa: dict, sid: str, tab: str, marker: str, key_header: str, key: str) -> tuple[int, dict] | None:
    values = await gsheets.read(sa, sid, gsheets.a1(tab, READ_RANGE))
    h = find_header(values, marker)
    if h is None:
        return None
    cols, _ = column_map(values[h], IDEA_COLS if tab != TASKS_TAB else TASK_COLS)
    key_col = cols[key_header]
    for r in range(h + 1, len(values)):
        if cell(values, r, key_col) == key:
            return r + 1, cols
    return None


async def write_task_status(user_id, task_key: str, status: str) -> None:
    """Zmiana statusu zadania w UI/alertach → kolumna „Status” na karcie Zadania (best effort)."""
    settings = await _settings(user_id)
    sa = _sa(settings)
    found = await _find_row(sa, settings["sheet_id"], TASKS_TAB, TASK_COLS["task_key"], "task_key", task_key)
    if found:
        row, cols = found
        await gsheets.write(sa, settings["sheet_id"], [
            (gsheets.a1(TASKS_TAB, f"{col_letter(cols['status'])}{row}"), [[STATUS_PL.get(status, status)]])])


async def write_idea_fields(user_id, idea_key: str, fields: dict) -> None:
    """Zapis kolumn pomysłu w arkuszu (wiersz szukany po ID — odporne na sortowanie/wstawianie wierszy)."""
    settings = await _settings(user_id)
    sa = _sa(settings)
    tab = await _ideas_tab(sa, settings)
    found = await _find_row(sa, settings["sheet_id"], tab, IDEA_COLS["title"], "idea_key", idea_key)
    if not found:
        raise BacklogError(f"Nie ma {idea_key} w arkuszu — zsynchronizuj")
    row, cols = found
    await gsheets.write(sa, settings["sheet_id"], [
        (gsheets.a1(tab, f"{col_letter(cols[f])}{row}"), [[sheet_value(f, v)]]) for f, v in fields.items()
    ])


async def write_idea_field(user_id, idea_key: str, field: str, value: str) -> None:
    await write_idea_fields(user_id, idea_key, {field: value})


async def store_specs(user_id, specs: list[dict], id_map: dict[str, str]) -> int:
    """Specyfikacje z importu (źródło: Claude). Zaakceptowanych nie nadpisuje."""
    n = 0
    for sp in specs:
        key = id_map.get(sp.get("idea"), sp.get("idea"))
        md = str(sp.get("markdown") or "").strip()
        if not key or not md:
            continue
        res = await db.pool().execute(
            """INSERT INTO gw_app_specs (user_id, idea_key, markdown, status, source)
               VALUES ($1, $2, $3, 'draft', 'claude')
               ON CONFLICT (user_id, idea_key) DO UPDATE SET markdown = EXCLUDED.markdown, source = 'claude',
                   status = 'draft', feedback = '', model = NULL, updated_at = NOW()
               WHERE gw_app_specs.status <> 'accepted'""",
            user_id, key, md[:60000],
        )
        n += res.endswith(" 1")
    return n


# ─── Pętla synchronizacji ────────────────────────────────────────────────────────────────────

async def sync_all() -> int:
    users = await db.pool().fetch("SELECT user_id FROM gw_backlog_settings")
    done = 0
    for u in users:
        try:
            await sync_user(u["user_id"])
            done += 1
        except BacklogError as exc:
            log.warning("backlog_sync_failed", user_id=str(u["user_id"]), error=str(exc))
        except Exception:
            log.exception("backlog_sync_crashed", user_id=str(u["user_id"]))
    return done


async def run_forever() -> None:
    interval = get_settings().backlog_sync_interval_s
    if interval <= 0:
        return
    while True:
        try:
            if await db.redis().set(LOCK_KEY, "1", nx=True, ex=max(interval - 5, 5)):
                await sync_all()
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("backlog_loop_failed")
        await asyncio.sleep(interval)
