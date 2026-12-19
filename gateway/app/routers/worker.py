"""Lokalny agent: ustawienia (dashboard) i protokół wykonawcy agx_worker.py (klucz agx_ kolektora)."""
from __future__ import annotations

from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from .. import db, worker
from ..deps import app_from_key, current_user

router = APIRouter(prefix="/api/worker", tags=["worker"])


class SettingsIn(BaseModel):
    mode:          Literal["off", "start", "full"]
    night_enabled: bool
    night_from:    int = Field(ge=0, le=23)
    night_to:      int = Field(ge=0, le=23)


class ClaimIn(BaseModel):
    accounts: list[str] = Field(min_length=1, max_length=10)
    host:     str = Field(default="", max_length=120)


class FinishIn(BaseModel):
    status:        Literal["done", "continue", "blocked", "failed"]
    summary:       str = Field(default="", max_length=4000)
    branch:        str | None = Field(default=None, max_length=120)
    commits:       int = Field(default=0, ge=0, le=10000)
    files:         int = Field(default=0, ge=0, le=100000)
    spec_markdown: str | None = Field(default=None, max_length=60000)


def _run_out(r) -> dict:
    d = {k: r[k] for k in ("task_key", "task_title", "idea_key", "account_key", "product", "host", "reason",
                           "status", "branch", "commits", "files", "summary")}
    d["id"] = str(r["id"])
    for k in ("started_at", "deadline", "finished_at"):
        d[k] = r[k].isoformat() if r[k] else None
    return d


@router.get("/settings")
async def get_settings(user: dict = Depends(current_user)):
    return await worker.get_settings_row(user["id"])


@router.put("/settings")
async def put_settings(body: SettingsIn, user: dict = Depends(current_user)):
    await db.pool().execute(
        """INSERT INTO gw_worker_settings (user_id, mode, night_enabled, night_from, night_to)
           VALUES ($1, $2, $3, $4, $5)
           ON CONFLICT (user_id) DO UPDATE SET mode = EXCLUDED.mode, night_enabled = EXCLUDED.night_enabled,
               night_from = EXCLUDED.night_from, night_to = EXCLUDED.night_to, updated_at = NOW()""",
        user["id"], body.mode, body.night_enabled, body.night_from, body.night_to,
    )
    return await worker.get_settings_row(user["id"])


@router.get("/runs")
async def runs(user: dict = Depends(current_user)):
    rows = await db.pool().fetch(
        "SELECT * FROM gw_worker_runs WHERE user_id = $1 ORDER BY started_at DESC LIMIT 30", user["id"])
    last_seen = await db.pool().fetchval(
        "SELECT MAX(started_at) FROM gw_worker_runs WHERE user_id = $1", user["id"])
    return {"runs": [_run_out(r) for r in rows], "last_run_at": last_seen.isoformat() if last_seen else None}


# ─── Protokół wykonawcy (klucz agx_ jak kolektor) ─────────────────────────

@router.post("/claim")
async def claim(body: ClaimIn, app: dict = Depends(app_from_key)):
    return {"runs": await worker.claim(app["user_id"], body.accounts, body.host)}


@router.post("/runs/{run_id}/finish")
async def finish(run_id: UUID, body: FinishIn, app: dict = Depends(app_from_key)):
    run = await worker.finish(app["user_id"], run_id, body.model_dump())
    if not run:
        raise HTTPException(404, "Nie ma takiej sesji albo już zakończona")
    return {"ok": True, "status": run["status"]}
