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
    live:          bool = False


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


class LiveEvent(BaseModel):
    kind:  Literal["assistant", "tool", "tool_result", "status", "error"]
    title: str = Field(default="", max_length=300)
    body:  str = Field(default="", max_length=8000)


class LiveIn(BaseModel):
    events: list[LiveEvent] = Field(default_factory=list, max_length=300)
    phase:  Literal["working", "waiting"] | None = None


class MessageIn(BaseModel):
    text:      str = Field(min_length=1, max_length=4000)
    interrupt: bool = False


class RequestIn(BaseModel):
    task_id:     UUID
    when:        Literal["now", "next"]
    account_key: str | None = Field(default=None, max_length=80)


def _run_out(r) -> dict:
    d = {k: r[k] for k in ("task_key", "task_title", "idea_key", "account_key", "product", "host", "reason",
                           "status", "branch", "commits", "files", "summary", "live", "phase")}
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
        """INSERT INTO gw_worker_settings (user_id, mode, night_enabled, night_from, night_to, live)
           VALUES ($1, $2, $3, $4, $5, $6)
           ON CONFLICT (user_id) DO UPDATE SET mode = EXCLUDED.mode, night_enabled = EXCLUDED.night_enabled,
               night_from = EXCLUDED.night_from, night_to = EXCLUDED.night_to, live = EXCLUDED.live,
               updated_at = NOW()""",
        user["id"], body.mode, body.night_enabled, body.night_from, body.night_to, body.live,
    )
    return await worker.get_settings_row(user["id"])


@router.get("/runs")
async def runs(user: dict = Depends(current_user)):
    rows = await db.pool().fetch(
        "SELECT * FROM gw_worker_runs WHERE user_id = $1 ORDER BY started_at DESC LIMIT 30", user["id"])
    last_seen = await db.pool().fetchval(
        "SELECT MAX(started_at) FROM gw_worker_runs WHERE user_id = $1", user["id"])
    return {"runs": [_run_out(r) for r in rows], "last_run_at": last_seen.isoformat() if last_seen else None}


@router.get("/runs/{run_id}")
async def run_detail(run_id: UUID, after: int = 0, user: dict = Depends(current_user)):
    """Sesja z przebiegiem (od zdarzenia `after`) i wiadomościami, które jeszcze nie dotarły do agenta."""
    run = await db.pool().fetchrow("SELECT * FROM gw_worker_runs WHERE id = $1 AND user_id = $2", run_id, user["id"])
    if not run:
        raise HTTPException(404, "Nie ma takiej sesji")
    events = await db.pool().fetch(
        "SELECT id, kind, title, body, created_at FROM gw_worker_events WHERE run_id = $1 AND id > $2 ORDER BY id LIMIT 500",
        run_id, after)
    pending = await db.pool().fetch(
        "SELECT id, text, interrupt, created_at FROM gw_worker_messages WHERE run_id = $1 AND delivered_at IS NULL "
        "ORDER BY id", run_id)
    return {
        "run": {**_run_out(run), "stop_requested": run["stop_requested"]},
        "events": [{"id": e["id"], "kind": e["kind"], "title": e["title"], "body": e["body"],
                    "at": e["created_at"].isoformat()} for e in events],
        "pending": [{"id": m["id"], "text": m["text"], "interrupt": m["interrupt"],
                     "at": m["created_at"].isoformat()} for m in pending],
    }


@router.post("/runs/{run_id}/messages")
async def send_message(run_id: UUID, body: MessageIn, user: dict = Depends(current_user)):
    err = await worker.post_message(user["id"], run_id, body.text.strip(), body.interrupt)
    if err == "missing":
        raise HTTPException(404, "Nie ma takiej sesji")
    if err == "not_live":
        raise HTTPException(409, "Ta sesja ruszyła bez podglądu — rozmowa działa w sesjach z włączonym podglądem")
    if err == "finished":
        raise HTTPException(409, "Sesja już się zakończyła")
    return {"ok": True}


@router.post("/runs/{run_id}/stop")
async def stop_run(run_id: UUID, user: dict = Depends(current_user)):
    done = await db.pool().fetchval(
        "UPDATE gw_worker_runs SET stop_requested = TRUE WHERE id = $1 AND user_id = $2 AND status = 'running' AND live "
        "RETURNING id", run_id, user["id"])
    if not done:
        raise HTTPException(409, "Sesja nie trwa albo ruszyła bez podglądu (wtedy kończy się sama)")
    return {"ok": True}


# ─── Zlecenia z dashboardu ────────────────────────────────────────────────

@router.get("/requests")
async def list_requests(user: dict = Depends(current_user)):
    rows = await db.pool().fetch(
        "SELECT task_id, account_key, run_when, created_at FROM gw_worker_requests WHERE user_id = $1", user["id"])
    return [{"task_id": str(r["task_id"]), "account_key": r["account_key"], "when": r["run_when"],
             "created_at": r["created_at"].isoformat()} for r in rows]


@router.post("/requests")
async def add_request(body: RequestIn, user: dict = Depends(current_user)):
    task = await db.pool().fetchrow(
        "SELECT * FROM gw_work_tasks WHERE id = $1 AND user_id = $2", body.task_id, user["id"])
    if not task:
        raise HTTPException(404, "Nie ma takiego zadania")
    if task["status"] != "queued":
        raise HTTPException(409, "Agent bierze tylko zadania ze statusem „w kolejce”")
    accepted = {r["idea_key"] for r in await db.pool().fetch(
        "SELECT idea_key FROM gw_app_specs WHERE user_id = $1 AND status = 'accepted'", user["id"])}
    products = ["claude", "chatgpt"]
    if body.account_key:
        product = await db.pool().fetchval(
            "SELECT product FROM gw_subscription_usage WHERE user_id = $1 AND account_key = $2",
            user["id"], body.account_key)
        if product not in worker.TOOL:
            raise HTTPException(404, "Nie ma takiego konta z odczytem z kolektora")
        products = [product]
    if not any(worker.manual_ok(dict(task), p, accepted) for p in products):
        if task["kind"] in worker.BUILD_KINDS and worker.idea_of(dict(task)) not in accepted:
            raise HTTPException(409, "Budowę agent robi tylko według zaakceptowanej specyfikacji — zaakceptuj ją w App design")
        if task["kind"] not in worker.SPEC_KINDS | worker.BUILD_KINDS:
            raise HTTPException(409, "Tego rodzaju zadań (np. wdrożenie) agent nie robi")
        raise HTTPException(409, "Zadanie jest przypisane do innego narzędzia niż wybrane konto")
    await db.pool().execute(
        """INSERT INTO gw_worker_requests (task_id, user_id, account_key, run_when) VALUES ($1, $2, $3, $4)
           ON CONFLICT (task_id) DO UPDATE SET account_key = EXCLUDED.account_key, run_when = EXCLUDED.run_when,
               created_at = NOW()""",
        body.task_id, user["id"], body.account_key, body.when,
    )
    settings = await worker.get_settings_row(user["id"])
    return {"ok": True, "agent_off": settings["mode"] == "off"}


@router.delete("/requests/{task_id}")
async def cancel_request(task_id: UUID, user: dict = Depends(current_user)):
    await db.pool().execute(
        "DELETE FROM gw_worker_requests WHERE task_id = $1 AND user_id = $2", task_id, user["id"])
    return {"ok": True}


# ─── Protokół wykonawcy (klucz agx_ jak kolektor) ─────────────────────────

@router.post("/claim")
async def claim(body: ClaimIn, app: dict = Depends(app_from_key)):
    return {"runs": await worker.claim(app["user_id"], body.accounts, body.host)}


@router.post("/runs/{run_id}/live")
async def live(run_id: UUID, body: LiveIn, app: dict = Depends(app_from_key)):
    out = await worker.live_sync(app["user_id"], run_id, [e.model_dump() for e in body.events], body.phase)
    if out is None:
        raise HTTPException(409, "Sesja bez podglądu albo już zakończona")
    return out


@router.post("/runs/{run_id}/finish")
async def finish(run_id: UUID, body: FinishIn, app: dict = Depends(app_from_key)):
    run = await worker.finish(app["user_id"], run_id, body.model_dump())
    if not run:
        raise HTTPException(404, "Nie ma takiej sesji albo już zakończona")
    return {"ok": True, "status": run["status"]}
