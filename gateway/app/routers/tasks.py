"""Kolejka zadań, którymi można wykorzystać kończącą się pulę abonamentu (proponowane w alertach)."""
from __future__ import annotations

from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from .. import backlog, db
from ..deps import current_user

router = APIRouter(prefix="/api/tasks", tags=["tasks"])

Kind = Literal["spec", "build", "test", "review", "deploy", "research"]
Effort = Literal["S", "M", "L"]
Fit = Literal["claude", "chatgpt", "any"]
Status = Literal["queued", "in_progress", "blocked", "done", "dropped"]


class TaskIn(BaseModel):
    title:       str = Field(min_length=3, max_length=200)
    description: str = Field(default="", max_length=4000)
    project:     str = Field(default="", max_length=120)
    kind:        Kind = "build"
    effort:      Effort = "M"
    fit:         Fit = "any"
    priority:    int = Field(default=50, ge=0, le=100)
    source:      str = Field(default="manual", max_length=40)
    source_ref:  str | None = Field(default=None, max_length=200)


class TaskPatch(BaseModel):
    title:       str | None = Field(default=None, min_length=3, max_length=200)
    description: str | None = Field(default=None, max_length=4000)
    project:     str | None = Field(default=None, max_length=120)
    kind:        Kind | None = None
    effort:      Effort | None = None
    fit:         Fit | None = None
    priority:    int | None = Field(default=None, ge=0, le=100)
    status:      Status | None = None
    pinned:      bool | None = None          # „Na początek”: True przypina (pinned_at = teraz), False odpina


def _out(row) -> dict:
    d = dict(row)
    d["id"] = str(d["id"])
    d.pop("user_id", None)
    for k in ("created_at", "updated_at", "pinned_at"):
        d[k] = d[k].isoformat() if d.get(k) else None
    return d


@router.get("")
async def list_tasks(status: Status | None = Query(None), user: dict = Depends(current_user)):
    rows = await db.pool().fetch(
        """SELECT * FROM gw_work_tasks WHERE user_id = $1 AND ($2::text IS NULL OR status = $2)
           ORDER BY status = 'queued' DESC, pinned_at DESC NULLS LAST, priority DESC, created_at""",
        user["id"], status,
    )
    return [_out(r) for r in rows]


@router.post("", status_code=201)
async def create_task(body: TaskIn, user: dict = Depends(current_user)):
    row = await db.pool().fetchrow(
        """INSERT INTO gw_work_tasks (user_id, title, description, project, kind, effort, fit, priority, source, source_ref)
           VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10) RETURNING *""",
        user["id"], body.title.strip(), body.description.strip(), body.project.strip(), body.kind, body.effort,
        body.fit, body.priority, body.source, body.source_ref,
    )
    return _out(row)


@router.patch("/{task_id}")
async def update_task(task_id: UUID, body: TaskPatch, user: dict = Depends(current_user)):
    changes = body.model_dump(exclude_none=True)
    if not changes:
        raise HTTPException(422, "Brak zmian")
    pinned = changes.pop("pinned", None)
    cols = list(changes)              # nazwy kolumn z modelu (whitelist), wartości jako parametry
    parts = [f"{c} = ${i + 3}" for i, c in enumerate(cols)]
    if pinned is not None:
        parts.append("pinned_at = NOW()" if pinned else "pinned_at = NULL")
    sets = ", ".join(parts)
    row = await db.pool().fetchrow(
        f"UPDATE gw_work_tasks SET {sets}, updated_at = NOW() WHERE id = $1 AND user_id = $2 RETURNING *",
        task_id, user["id"], *[changes[c] for c in cols],
    )
    if not row:
        raise HTTPException(404, "Nie ma takiego zadania")
    out = _out(row)
    # Zadanie z arkusza: status wraca do karty „Zadania” (arkusz jest źródłem prawdy przy synchronizacji)
    if row["source"] == "sheet" and "status" in changes and row["source_ref"]:
        try:
            await backlog.write_task_status(user["id"], row["source_ref"], changes["status"])
        except Exception as exc:              # zapis zwrotny nie blokuje zmiany w kolejce
            out["sheet_error"] = str(exc)[:200]
    return out


@router.delete("/{task_id}", status_code=204)
async def delete_task(task_id: UUID, user: dict = Depends(current_user)):
    source = await db.pool().fetchval(
        "SELECT source FROM gw_work_tasks WHERE id = $1 AND user_id = $2", task_id, user["id"])
    if source == "sheet":
        raise HTTPException(409, "To zadanie pochodzi z arkusza — ustaw status „porzucone” albo usuń wiersz w arkuszu")
    done = await db.pool().execute("DELETE FROM gw_work_tasks WHERE id = $1 AND user_id = $2", task_id, user["id"])
    if done.endswith(" 0"):
        raise HTTPException(404, "Nie ma takiego zadania")
