"""Backlog pomysłów (Google Sheets) — dashboard App design: połączenie, synchronizacja, import ocen."""
from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from .. import backlog, db, gsheets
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


class ImportIn(BaseModel):
    ideas: list[IdeaImport] = Field(default_factory=list, max_length=500)
    tasks: list[TaskImport] = Field(default_factory=list, max_length=1000)


class IdeaPatch(BaseModel):
    target_server: str = Field(max_length=120)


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
             "synced_at": i["synced_at"].isoformat(), "tasks": by_idea.get(i["idea_key"], [])}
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
    """Serwer docelowy aplikacji — zapis do arkusza i bazy (deploy tylko tam, gdzie wskazano)."""
    value = body.target_server.strip()
    try:
        await backlog.write_idea_field(user["id"], idea_key, "target_server", value)
    except (backlog.BacklogError, gsheets.SheetsError) as exc:
        raise HTTPException(502, str(exc)) from None
    res = await db.pool().execute(
        "UPDATE gw_app_ideas SET target_server = $3 WHERE user_id = $1 AND idea_key = $2", user["id"], idea_key, value)
    if res == "UPDATE 0":
        raise HTTPException(404, "Nie ma takiego pomysłu")
    return {"idea_key": idea_key, "target_server": value}
