"""Backlog pomysłów (Google Sheets) — dashboard App design: połączenie, synchronizacja, import ocen."""
from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
from typing import Literal

import structlog
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from .. import ai_assist, backlog, db, gsheets, worker
from ..deps import current_user
from ..security import encrypt_secret

router = APIRouter(prefix="/api/backlog", tags=["backlog"])


class SourceIn(BaseModel):
    sheet_url:       str = Field(min_length=20, max_length=500)
    service_account: str = Field(min_length=100, max_length=20000)   # zawartość pliku JSON klucza


class IdeaImport(BaseModel):
    title:         str = Field(min_length=1, max_length=500)
    occurrence:    int = Field(default=1, ge=1, le=20)
    id:            str | None = Field(default=None, max_length=20)
    category:      str | None = Field(default=None, max_length=60)
    ai_native:     bool | None = None
    market_score:  int | None = Field(default=None, ge=0, le=100)
    rationale:     str | None = Field(default=None, max_length=2000)
    audience:      str | None = Field(default=None, max_length=300)
    mvp_size:      str | None = Field(default=None, max_length=20)
    target_server: str | None = Field(default=None, max_length=120)
    notes:         str | None = Field(default=None, max_length=1000)


class TaskImport(BaseModel):
    idea:        str = Field(min_length=1, max_length=20)
    title:       str = Field(min_length=3, max_length=200)
    description: str = Field(default="", max_length=4000)
    kind:        Literal["spec", "build", "test", "review", "deploy", "research"] = "build"
    effort:      Literal["S", "M", "L"] = "M"
    fit:         Literal["claude", "chatgpt", "any"] = "any"
    priority:    int = Field(default=50, ge=0, le=100)


class SpecImport(BaseModel):
    idea:     str = Field(min_length=1, max_length=20)
    markdown: str = Field(min_length=20, max_length=60000)


class ImportIn(BaseModel):
    ideas: list[IdeaImport] = Field(default_factory=list, max_length=500)
    tasks: list[TaskImport] = Field(default_factory=list, max_length=1000)
    specs: list[SpecImport] = Field(default_factory=list, max_length=200)


class SpecIn(BaseModel):
    markdown: str = Field(min_length=20, max_length=60000)


class SpecStatusIn(BaseModel):
    status:   Literal["draft", "accepted", "rejected"]
    feedback: str = Field(default="", max_length=4000)


REPO_URL = r"^(https://[\w.-]+(:\d+)?/[\w.~/-]+?(\.git)?/?|git@[\w.-]+:[\w.~/-]+?(\.git)?)$"


class IdeaPatch(BaseModel):
    target_server: str | None = Field(default=None, max_length=120)
    # Repo startowe — publiczne (agent je klonuje bez logowania); docelowe — tylko remote „origin”, push robi człowiek
    source_repo:   str | None = Field(default=None, max_length=300, pattern=r"^$|^https://[\w.-]+(:\d+)?/[\w.~/-]+?(\.git)?/?$")
    target_repo:   str | None = Field(default=None, max_length=300, pattern=r"^$|" + REPO_URL[1:])


async def _source(user_id) -> dict | None:
    row = await db.pool().fetchrow(
        "SELECT sheet_id, sa_email, ideas_tab, last_sync_at, last_error FROM gw_backlog_settings WHERE user_id = $1",
        user_id)
    if not row:
        return None
    d = dict(row)
    d["sheet_url"] = f"https://docs.google.com/spreadsheets/d/{d['sheet_id']}/edit"
    d["last_sync_at"] = d["last_sync_at"].isoformat() if d["last_sync_at"] else None
    return d


@router.get("")
async def overview(user: dict = Depends(current_user)):
    """Źródło + pomysły + zadania z arkusza (zgrupowane po ID pomysłu)."""
    ideas = await db.pool().fetch(
        "SELECT * FROM gw_app_ideas WHERE user_id = $1 ORDER BY market_score DESC NULLS LAST, row_no", user["id"])
    tasks = await db.pool().fetch(
        """SELECT id, title, description, kind, effort, fit, priority, status, source_ref, project, updated_at
             FROM gw_work_tasks WHERE user_id = $1 AND source = 'sheet' ORDER BY priority DESC, source_ref""",
        user["id"])
    specs = {r["idea_key"]: r["status"] for r in await db.pool().fetch(
        "SELECT idea_key, status FROM gw_app_specs WHERE user_id = $1", user["id"])}
    by_idea: dict[str, list] = {}
    for t in tasks:
        key = (t["project"] or "").split(" · ")[0]
        by_idea.setdefault(key, []).append({
            **{k: t[k] for k in ("title", "description", "kind", "effort", "fit", "priority", "status")},
            "id": str(t["id"]), "key": t["source_ref"], "updated_at": t["updated_at"].isoformat(),
        })
    return {
        "source": await _source(user["id"]),
        "ideas": [
            {**{k: v for k, v in dict(i).items() if k not in ("user_id", "synced_at")},
             "synced_at": i["synced_at"].isoformat(), "tasks": by_idea.get(i["idea_key"], []),
             "spec_status": specs.get(i["idea_key"])}
            for i in ideas
        ],
    }


@router.put("/source")
async def connect(body: SourceIn, user: dict = Depends(current_user)):
    """Zapisuje link arkusza i klucz konta serwisowego (zaszyfrowany), od razu próbuje synchronizacji.
    Klucz nigdy nie wraca w odpowiedziach — UI widzi tylko e-mail konta serwisowego."""
    try:
        sheet_id = gsheets.parse_sheet_id(body.sheet_url)
        sa = gsheets.parse_service_account(body.service_account)
    except gsheets.SheetsError as exc:
        raise HTTPException(422, str(exc)) from None
    await db.pool().execute(
        """
        INSERT INTO gw_backlog_settings (user_id, sheet_id, sa_email, sa_key_enc)
        VALUES ($1, $2, $3, $4)
        ON CONFLICT (user_id) DO UPDATE SET sheet_id = EXCLUDED.sheet_id, sa_email = EXCLUDED.sa_email,
            sa_key_enc = EXCLUDED.sa_key_enc, ideas_tab = NULL, last_error = NULL, updated_at = NOW()
        """,
        user["id"], sheet_id, sa["client_email"], encrypt_secret(body.service_account),
    )
    result = None
    try:
        result = await backlog.sync_user(user["id"])
    except backlog.BacklogError:
        pass                                    # błąd jest w source.last_error (np. arkusz jeszcze nieudostępniony)
    return {"source": await _source(user["id"]), "sync": result}


@router.delete("/source", status_code=204)
async def disconnect(user: dict = Depends(current_user)):
    await db.pool().execute("DELETE FROM gw_backlog_settings WHERE user_id = $1", user["id"])


@router.post("/sync")
async def sync(user: dict = Depends(current_user)):
    try:
        return await backlog.sync_user(user["id"])
    except backlog.BacklogError as exc:
        raise HTTPException(409 if "nie jest podłączony" in str(exc) else 502, str(exc)) from None


@router.post("/import")
async def import_enrichment(body: ImportIn, user: dict = Depends(current_user)):
    """Oceny pomysłów i rozbicie na zadania (plik JSON przygotowany przez Claude'a) → arkusz → baza."""
    try:
        return await backlog.import_enrichment(user["id"], body.model_dump(exclude_none=True))
    except backlog.BacklogError as exc:
        raise HTTPException(409 if "nie jest podłączony" in str(exc) else 502, str(exc)) from None


@router.patch("/ideas/{idea_key}")
async def update_idea(idea_key: str, body: IdeaPatch, user: dict = Depends(current_user)):
    """Serwer docelowy i repozytoria aplikacji — zapis do arkusza i bazy (deploy tylko tam, gdzie wskazano)."""
    fields = {k: v.strip() for k, v in body.model_dump(exclude_none=True).items()}
    if not fields:
        raise HTTPException(422, "Brak zmian")
    try:
        await backlog.write_idea_fields(user["id"], idea_key, fields)
    except (backlog.BacklogError, gsheets.SheetsError) as exc:
        raise HTTPException(502, str(exc)) from None
    cols = list(fields)                              # nazwy kolumn z modelu (whitelist)
    sets = ", ".join(f"{c} = ${i + 3}" for i, c in enumerate(cols))
    res = await db.pool().execute(
        f"UPDATE gw_app_ideas SET {sets} WHERE user_id = $1 AND idea_key = $2", user["id"], idea_key,
        *[fields[c] for c in cols])
    if res == "UPDATE 0":
        raise HTTPException(404, "Nie ma takiego pomysłu")
    return {"idea_key": idea_key, **fields}


# ─── Karta aplikacji: specyfikacja i ocena AI ─────────────────────────────

async def _idea(user_id, idea_key: str) -> dict:
    row = await db.pool().fetchrow("SELECT * FROM gw_app_ideas WHERE user_id = $1 AND idea_key = $2", user_id, idea_key)
    if not row:
        raise HTTPException(404, "Nie ma takiego pomysłu — zsynchronizuj arkusz")
    return dict(row)


async def _tasks(user_id, idea_key: str) -> list[dict]:
    rows = await db.pool().fetch(
        """SELECT id, title, description, kind, effort, fit, priority, status, source_ref, updated_at
             FROM gw_work_tasks WHERE user_id = $1 AND source = 'sheet' AND split_part(project, ' · ', 1) = $2
            ORDER BY priority DESC, source_ref""", user_id, idea_key)
    return [{**{k: r[k] for k in ("title", "description", "kind", "effort", "fit", "priority", "status")},
             "id": str(r["id"]), "key": r["source_ref"], "updated_at": r["updated_at"].isoformat()} for r in rows]


async def _spec(user_id, idea_key: str) -> dict | None:
    row = await db.pool().fetchrow("SELECT * FROM gw_app_specs WHERE user_id = $1 AND idea_key = $2", user_id, idea_key)
    if not row:
        return None
    d = {k: row[k] for k in ("markdown", "status", "source", "model", "feedback")}
    d["updated_at"] = row["updated_at"].isoformat()
    return d


def _idea_out(i: dict) -> dict:
    return {**{k: v for k, v in i.items() if k not in ("user_id", "synced_at")}, "synced_at": i["synced_at"].isoformat()}


@router.get("/ideas/{idea_key}")
async def idea_card(idea_key: str, user: dict = Depends(current_user)):
    idea = await _idea(user["id"], idea_key)
    return {"idea": _idea_out(idea), "tasks": await _tasks(user["id"], idea_key),
            "spec": await _spec(user["id"], idea_key), "spec_job": await _spec_job(user["id"], idea_key),
            "source": await _source(user["id"])}


@router.put("/ideas/{idea_key}/spec")
async def save_spec(idea_key: str, body: SpecIn, user: dict = Depends(current_user)):
    """Własna specyfikacja (wgrany plik .md albo edycja) — wraca do statusu szkicu."""
    await _idea(user["id"], idea_key)
    await db.pool().execute(
        """INSERT INTO gw_app_specs (user_id, idea_key, markdown, status, source) VALUES ($1, $2, $3, 'draft', 'user')
           ON CONFLICT (user_id, idea_key) DO UPDATE SET markdown = EXCLUDED.markdown, status = 'draft',
               source = 'user', model = NULL, updated_at = NOW()""",
        user["id"], idea_key, body.markdown.strip(),
    )
    return await _spec(user["id"], idea_key)


@router.post("/ideas/{idea_key}/spec/status")
async def spec_status(idea_key: str, body: SpecStatusIn, user: dict = Depends(current_user)):
    """Akceptacja odblokowuje zadania budowy tej aplikacji; „do poprawy” zapisuje uwagi do kolejnej wersji."""
    res = await db.pool().execute(
        "UPDATE gw_app_specs SET status = $3, feedback = $4, updated_at = NOW() WHERE user_id = $1 AND idea_key = $2",
        user["id"], idea_key, body.status, body.feedback.strip(),
    )
    if res == "UPDATE 0":
        raise HTTPException(404, "Ta aplikacja nie ma jeszcze specyfikacji")
    return await _spec(user["id"], idea_key)


SPEC_JOB_TTL = 900                     # s — po tym czasie „generuję…” wygasa nawet po padnięciu procesu
_spec_tasks: set[asyncio.Task] = set()  # referencje, żeby GC nie zebrał zadań w tle
log = structlog.get_logger().bind(service="gateway", component="spec")


def _job_key(user_id, idea_key: str) -> str:
    return f"specgen:{user_id}:{idea_key}"


async def _spec_job(user_id, idea_key: str) -> dict | None:
    """Stan generowania w tle (wspólny dla wszystkich procesów bramki). Błąd jest zwracany raz i znika."""
    try:
        r = db.redis()
        raw = await r.get(_job_key(user_id, idea_key))
        if not raw:
            return None
        job = json.loads(raw)
        if job.get("state") == "error":
            await r.delete(_job_key(user_id, idea_key))
        return job
    except Exception:                    # bez Redisa karta i tak ma się otworzyć
        log.warning("spec_job_read_failed", exc_info=True)
        return None


async def _run_spec_generation(user_id, idea_key: str, idea: dict, current: dict | None, feedback: str) -> None:
    key = _job_key(user_id, idea_key)
    try:
        text, model = await ai_assist.complete(
            user_id, ai_assist.SPEC_SYSTEM,
            ai_assist.spec_prompt(idea, await _tasks(user_id, idea_key), feedback, current["markdown"] if current else ""),
            max_tokens=6000,
        )
        md = ai_assist.clean_markdown(text)
        if len(md) < 200:
            raise ai_assist.AIError("Model zwrócił zbyt krótką specyfikację — spróbuj ponownie")
        await db.pool().execute(
            """INSERT INTO gw_app_specs (user_id, idea_key, markdown, status, source, model) VALUES ($1, $2, $3, 'draft', 'ai', $4)
               ON CONFLICT (user_id, idea_key) DO UPDATE SET markdown = EXCLUDED.markdown, status = 'draft', source = 'ai',
                   model = EXCLUDED.model, feedback = '', updated_at = NOW()""",
            user_id, idea_key, md, model,
        )
        await db.redis().delete(key)
    except Exception as exc:
        msg = str(exc) if isinstance(exc, ai_assist.AIError) else "Nie udało się wygenerować specyfikacji — spróbuj ponownie"
        if not isinstance(exc, ai_assist.AIError):
            log.exception("spec_generation_failed", idea=idea_key)
        try:
            await db.redis().set(key, json.dumps({"state": "error", "error": msg}), ex=SPEC_JOB_TTL)
        except Exception:
            log.warning("spec_job_write_failed", exc_info=True)


@router.post("/ideas/{idea_key}/spec/generate", status_code=202)
async def generate_spec(idea_key: str, user: dict = Depends(current_user)):
    """Propozycja specyfikacji od AI w tle (trwa dłużej niż limit proxy). Karta pokazuje postęp w `spec_job`."""
    idea = await _idea(user["id"], idea_key)
    current = await _spec(user["id"], idea_key)
    if current and current["status"] == "accepted":
        raise HTTPException(409, "Specyfikacja jest zaakceptowana — najpierw zmień jej status")
    feedback = current["feedback"] if current and current["status"] == "rejected" else ""
    job = {"state": "running", "started_at": datetime.now(timezone.utc).isoformat()}
    key = _job_key(user["id"], idea_key)
    r = db.redis()
    raw = await r.get(key)
    if raw and json.loads(raw).get("state") == "running":
        return {"spec_job": json.loads(raw)}          # już się generuje — bez drugiego płatnego wywołania
    await r.set(key, json.dumps(job), ex=SPEC_JOB_TTL)
    task = asyncio.create_task(_run_spec_generation(user["id"], idea_key, idea, current, feedback))
    _spec_tasks.add(task)
    task.add_done_callback(_spec_tasks.discard)
    return {"spec_job": job}


class AgentStartIn(BaseModel):
    when: Literal["now", "queue"] = "now"


BUILD_TITLE = "Zbuduj aplikację według specyfikacji"


@router.post("/ideas/{idea_key}/agent")
async def start_agent(idea_key: str, body: AgentStartIn, user: dict = Depends(current_user)):
    """Praca agenta nad aplikacją prosto z karty: zadanie budowy (tworzone, jeśli go nie ma) trafia
    na początek kolejki, a przy „now” od razu idzie zlecenie na najmniej zużyte konto."""
    idea = await _idea(user["id"], idea_key)
    spec = await _spec(user["id"], idea_key)
    if not spec or spec["status"] != "accepted":
        raise HTTPException(409, "Agent buduje tylko według zaakceptowanej specyfikacji — najpierw ją zaakceptuj")
    rows = [dict(r) for r in await db.pool().fetch(
        """SELECT * FROM gw_work_tasks WHERE user_id = $1 AND split_part(project, ' · ', 1) = $2
              AND kind = 'build' AND status IN ('queued', 'blocked', 'in_progress')
            ORDER BY status = 'in_progress' DESC, pinned_at DESC NULLS LAST, priority DESC, created_at""",
        user["id"], idea_key)]
    if rows and rows[0]["status"] == "in_progress":
        raise HTTPException(409, "Agent już pracuje nad tą aplikacją — zobacz zakładkę Agent")
    created = not rows
    if rows:
        task_id = await db.pool().fetchval(
            "UPDATE gw_work_tasks SET status = 'queued', pinned_at = NOW(), updated_at = NOW() WHERE id = $1 RETURNING id",
            rows[0]["id"])
    else:
        task_id = await db.pool().fetchval(
            """INSERT INTO gw_work_tasks (user_id, title, description, project, kind, effort, fit, priority, source,
                                         pinned_at)
               VALUES ($1, $2, $3, $4, 'build', 'L', 'any', 90, 'manual', NOW()) RETURNING id""",
            user["id"], BUILD_TITLE, (idea.get("description") or "")[:4000],
            f"{idea_key} · {idea['title']}"[:120])
    if body.when == "now":
        await db.pool().execute(
            """INSERT INTO gw_worker_requests (task_id, user_id, account_key, run_when) VALUES ($1, $2, NULL, 'now')
               ON CONFLICT (task_id) DO UPDATE SET account_key = NULL, run_when = 'now', created_at = NOW()""",
            task_id, user["id"])
    settings = await worker.get_settings_row(user["id"])
    return {"task_id": str(task_id), "created": created, "when": body.when,
            "agent_off": settings["mode"] == "off", "live": bool(settings["live"])}


async def _assess(user_id, idea: dict) -> dict:
    others = [dict(r) for r in await db.pool().fetch(
        "SELECT idea_key, title FROM gw_app_ideas WHERE user_id = $1 AND idea_key <> $2 ORDER BY row_no",
        user_id, idea["idea_key"])]
    text, model = await ai_assist.complete(user_id, ai_assist.ASSESS_SYSTEM, ai_assist.assess_prompt(idea, others),
                                           max_tokens=1500)
    fields = ai_assist.clean_assessment(ai_assist.parse_json(text), model,
                                        datetime.now(timezone.utc).strftime("%Y-%m-%d"))
    # Najpierw arkusz (źródło prawdy), potem kopia w bazie — następna synchronizacja i tak to potwierdzi
    await backlog.write_idea_fields(user_id, idea["idea_key"], fields)
    await db.pool().execute(
        """UPDATE gw_app_ideas SET category = $3, ai_native = $4, market_score = $5, rationale = $6, audience = $7,
                  mvp_size = $8, notes = $9 WHERE user_id = $1 AND idea_key = $2""",
        user_id, idea["idea_key"], fields["category"], fields["ai_native"], fields["market_score"],
        fields["rationale"], fields["audience"], fields["mvp_size"], fields["notes"],
    )
    return fields


@router.post("/ideas/{idea_key}/assess")
async def assess_idea(idea_key: str, user: dict = Depends(current_user)):
    """Ocena szans rynkowych przez AI — nadpisuje kolumny oceny w arkuszu (Tytuł/Opis/Status bez zmian)."""
    try:
        return await _assess(user["id"], await _idea(user["id"], idea_key))
    except (ai_assist.AIError, backlog.BacklogError, gsheets.SheetsError) as exc:
        raise HTTPException(502, str(exc)) from None


@router.post("/assess-missing")
async def assess_missing(limit: int = Query(5, ge=1, le=10), user: dict = Depends(current_user)):
    """Ocenia AI kolejne pomysły bez oceny (po kilka na wywołanie — UI woła w pętli i pokazuje postęp)."""
    rows = await db.pool().fetch(
        "SELECT * FROM gw_app_ideas WHERE user_id = $1 AND market_score IS NULL ORDER BY row_no LIMIT $2",
        user["id"], limit)
    done, errors = [], []
    for r in rows:
        try:
            await _assess(user["id"], dict(r))
            done.append(r["idea_key"])
        except (ai_assist.AIError, backlog.BacklogError, gsheets.SheetsError) as exc:
            errors.append(f"{r['idea_key']}: {exc}")
            if isinstance(exc, ai_assist.AIError) and "Brak kluczy" in str(exc):
                break
    remaining = await db.pool().fetchval(
        "SELECT COUNT(*) FROM gw_app_ideas WHERE user_id = $1 AND market_score IS NULL", user["id"])
    return {"assessed": done, "errors": errors, "remaining": remaining}
