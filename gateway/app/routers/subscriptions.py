"""
Zużycie abonamentów (Claude Pro/Max, ChatGPT Plus/Business).

Ruch z claude.ai / chatgpt.com nie przechodzi przez bramkę, więc liczby dostarcza
kolektor uruchomiony na komputerze użytkownika (app/collector/agx_usage.py):
procent zużycia okna i czas resetu podane przez dostawcę + tokeny policzone lokalnie.
Kolektor uwierzytelnia się zwykłym kluczem aplikacji (Bearer agx_… + X-App-ID).
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from .. import db
from ..deps import app_from_key, current_user

router = APIRouter(prefix="/api/subscriptions", tags=["subscriptions"])

COLLECTOR = Path(__file__).resolve().parent.parent / "collector" / "agx_usage.py"
STALE_AFTER = 30 * 60          # odczyt starszy niż 30 min oznaczamy jako nieaktualny
MIN_PCT_FOR_ESTIMATE = 3.0     # poniżej tego procentu szacunek pozostałych tokenów jest szumem


class WindowIn(BaseModel):
    id:             str = Field(min_length=1, max_length=64)
    label:          str = Field(min_length=1, max_length=64)
    window_seconds: int | None = Field(default=None, ge=60, le=60 * 86400)
    used_percent:   float | None = Field(default=None, ge=0, le=100)
    resets_at:      datetime | None = None
    tokens:         int | None = Field(default=None, ge=0)
    cached_tokens:  int | None = Field(default=None, ge=0)


class AccountIn(BaseModel):
    key:         str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_.-]+$")
    label:       str = Field(min_length=1, max_length=80)
    product:     str = Field(pattern=r"^(claude|chatgpt)$")
    plan:        str | None = Field(default=None, max_length=40)
    source:      str = Field(min_length=1, max_length=40)
    observed_at: datetime | None = None
    windows:     list[WindowIn] = Field(default_factory=list, max_length=12)
    error:       str | None = Field(default=None, max_length=300)


class ReportIn(BaseModel):
    host:     str | None = Field(default=None, max_length=120)
    accounts: list[AccountIn] = Field(max_length=20)


@router.post("/report")
async def report(body: ReportIn, app: dict = Depends(app_from_key)):
    for a in body.accounts:
        windows = json.dumps([w.model_dump(mode="json") for w in a.windows])
        # Ten sam abonament może raportować kilka komputerów — zostaje świeższy odczyt dostawcy
        await db.pool().execute(
            """
            INSERT INTO gw_subscription_usage
                (user_id, account_key, label, product, plan, source, host, windows, error, observed_at, reported_at)
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8::jsonb, $9, $10, NOW())
            ON CONFLICT (user_id, account_key) DO UPDATE SET
                label = EXCLUDED.label, product = EXCLUDED.product, plan = EXCLUDED.plan,
                source = EXCLUDED.source, host = EXCLUDED.host, windows = EXCLUDED.windows,
                error = EXCLUDED.error, observed_at = EXCLUDED.observed_at, reported_at = NOW()
            WHERE gw_subscription_usage.observed_at IS NULL
               OR EXCLUDED.observed_at >= gw_subscription_usage.observed_at
               OR EXCLUDED.observed_at IS NULL AND gw_subscription_usage.source = 'none'
            """,
            app["user_id"], a.key, a.label, a.product, a.plan, a.source, body.host,
            windows, a.error, a.observed_at,
        )
    return {"accepted": len(body.accounts)}


def _dt(value) -> datetime | None:
    if value is None or isinstance(value, datetime):
        return value
    return datetime.fromisoformat(str(value).replace("Z", "+00:00"))


def present_window(w: dict, now: datetime) -> dict:
    """Stan okna na teraz: po resecie zużycie wraca do zera, nawet jeśli odczyt jest stary."""
    resets_at = _dt(w.get("resets_at"))
    used = w.get("used_percent")
    renewed = resets_at is not None and resets_at <= now
    tokens = w.get("tokens")
    if renewed:
        used, tokens, resets_at = (0.0 if used is not None else None), None, None
    remaining = None if used is None else round(100 - used, 2)
    estimate = None
    if used is not None and used >= MIN_PCT_FOR_ESTIMATE and tokens:
        estimate = int(tokens / used * (100 - used))
    return {
        "id": w.get("id"),
        "label": w.get("label"),
        "window_seconds": w.get("window_seconds"),
        "used_percent": used,
        "remaining_percent": remaining,
        "resets_at": resets_at.isoformat() if resets_at else None,
        "renewed": renewed,
        "tokens": tokens,
        "cached_tokens": None if renewed else w.get("cached_tokens"),
        "estimated_remaining_tokens": estimate,
    }


def present(row: dict, now: datetime | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    windows = row["windows"]
    if isinstance(windows, str):
        windows = json.loads(windows)
    observed = row["observed_at"]
    age = (now - observed).total_seconds() if observed else None
    return {
        "key": row["account_key"],
        "label": row["label"],
        "product": row["product"],
        "plan": row["plan"],
        "source": row["source"],
        "host": row["host"],
        "error": row["error"],
        "observed_at": observed.isoformat() if observed else None,
        "reported_at": row["reported_at"].isoformat(),
        "age_seconds": age,
        "stale": age is None or age > STALE_AFTER,
        "windows": [present_window(w, now) for w in windows],
    }


@router.get("")
async def list_subscriptions(user: dict = Depends(current_user)):
    rows = await db.pool().fetch(
        "SELECT * FROM gw_subscription_usage WHERE user_id = $1 ORDER BY product, label", user["id"],
    )
    return [present(dict(r)) for r in rows]


@router.delete("/{key}", status_code=204)
async def delete_subscription(key: str, user: dict = Depends(current_user)):
    result = await db.pool().execute(
        "DELETE FROM gw_subscription_usage WHERE user_id = $1 AND account_key = $2", user["id"], key,
    )
    if result.endswith(" 0"):
        raise HTTPException(404, "Unknown subscription")


@router.get("/collector.py")
async def collector(_user: dict = Depends(current_user)):
    return FileResponse(COLLECTOR, media_type="text/x-python", filename="agx_usage.py")
