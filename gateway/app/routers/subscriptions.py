"""
Zużycie abonamentów (Claude Pro/Max, ChatGPT Plus/Business).

Ruch z claude.ai / chatgpt.com nie przechodzi przez bramkę, więc liczby dostarcza
kolektor uruchomiony na komputerze użytkownika (app/collector/agx_usage.py) albo wpis
ręczny w dashboardzie. Dostawcy podają tylko procent zużycia okna i czas resetu — bez
wielkości puli w tokenach, więc bramka niczego na tokeny nie przelicza.

Każdy odczyt trafia do historii (gw_subscription_snapshots). Reset jest:
  * przewidywany — minął czas resetu z ostatniego odczytu, nowego odczytu jeszcze nie ma;
  * potwierdzony — kolejny odczyt po czasie resetu pokazał spadek zużycia; wtedy znamy też
    pulę dostępną zaraz po resecie (100 − zużycie z pierwszego odczytu po nim).
Kolektor uwierzytelnia się zwykłym kluczem aplikacji (Bearer agx_… + X-App-ID).
"""
from __future__ import annotations

import json
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Union

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field, field_validator

from .. import db
from ..deps import app_from_key, current_user

router = APIRouter(prefix="/api/subscriptions", tags=["subscriptions"])

COLLECTOR = Path(__file__).resolve().parent.parent / "collector" / "agx_usage.py"
STALE_AFTER = 30 * 60          # odczyt starszy niż 30 min oznaczamy jako nieaktualny
RESET_LOOKBACK = timedelta(days=8)
RETENTION = timedelta(days=90)

Scalar = Union[bool, int, float, str, None]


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
    extras:      dict[str, Scalar] = Field(default_factory=dict)
    error:       str | None = Field(default=None, max_length=300)

    @field_validator("extras")
    @classmethod
    def small_extras(cls, v: dict) -> dict:
        if len(v) > 20 or any(len(k) > 40 or (isinstance(x, str) and len(x) > 80) for k, x in v.items()):
            raise ValueError("extras: max 20 pól, klucze ≤ 40 znaków, teksty ≤ 80 znaków")
        return v


class ReportIn(BaseModel):
    host:     str | None = Field(default=None, max_length=120)
    accounts: list[AccountIn] = Field(max_length=20)


class ManualWindowIn(BaseModel):
    id:             str = Field(min_length=1, max_length=64)
    label:          str = Field(min_length=1, max_length=64)
    window_seconds: int | None = Field(default=None, ge=60, le=60 * 86400)
    used_percent:   float = Field(ge=0, le=100)
    resets_at:      datetime | None = None


class ManualIn(BaseModel):
    label:   str = Field(min_length=1, max_length=80)
    product: str = Field(pattern=r"^(claude|chatgpt)$")
    plan:    str | None = Field(default=None, max_length=40)
    windows: list[ManualWindowIn] = Field(min_length=1, max_length=6)


async def save(user_id, a: AccountIn, host: str | None) -> None:
    windows = json.dumps([w.model_dump(mode="json") for w in a.windows])
    extras = json.dumps(a.extras)
    async with db.pool().acquire() as conn, conn.transaction():
        # Ten sam abonament może raportować kilka komputerów — zostaje świeższy odczyt dostawcy
        await conn.execute(
            """
            INSERT INTO gw_subscription_usage
                (user_id, account_key, label, product, plan, source, host, windows, extras, error, observed_at, reported_at)
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8::jsonb, $9::jsonb, $10, $11, NOW())
            ON CONFLICT (user_id, account_key) DO UPDATE SET
                label = EXCLUDED.label, product = EXCLUDED.product, plan = EXCLUDED.plan,
                source = EXCLUDED.source, host = EXCLUDED.host, windows = EXCLUDED.windows,
                extras = EXCLUDED.extras, error = EXCLUDED.error, observed_at = EXCLUDED.observed_at,
                reported_at = NOW()
            WHERE gw_subscription_usage.observed_at IS NULL
               OR EXCLUDED.observed_at >= gw_subscription_usage.observed_at
               OR EXCLUDED.observed_at IS NULL AND gw_subscription_usage.source = 'none'
            """,
            user_id, a.key, a.label, a.product, a.plan, a.source, host, windows, extras, a.error, a.observed_at,
        )
        if a.observed_at is None or not any(w.used_percent is not None for w in a.windows):
            return
        # Idempotentnie: ponowiony raport (bufor kolektora) nie dubluje historii
        await conn.execute(
            """
            INSERT INTO gw_subscription_snapshots (user_id, account_key, observed_at, source, windows, extras)
            VALUES ($1, $2, $3, $4, $5::jsonb, $6::jsonb)
            ON CONFLICT DO NOTHING
            """,
            user_id, a.key, a.observed_at, a.source, windows, extras,
        )
        await conn.execute(
            "DELETE FROM gw_subscription_snapshots WHERE user_id = $1 AND account_key = $2 AND observed_at < $3",
            user_id, a.key, datetime.now(timezone.utc) - RETENTION,
        )


@router.post("/report")
async def report(body: ReportIn, app: dict = Depends(app_from_key)):
    for a in body.accounts:
        await save(app["user_id"], a, body.host)
    keys = [a.key for a in body.accounts]
    refresh = await db.pool().fetch(
        """UPDATE gw_subscription_usage SET refresh_requested_at = NULL
            WHERE user_id = $1 AND account_key = ANY($2::text[]) AND refresh_requested_at > NOW() - INTERVAL '30 minutes'
        RETURNING account_key""", app["user_id"], keys)
    return {"accepted": len(body.accounts), "refresh": [r["account_key"] for r in refresh]}


@router.post("/{key}/refresh")
async def request_refresh(key: str, user: dict = Depends(current_user)):
    """Prośba o świeży odczyt — kolektor zrobi go przy najbliższym raporcie (do 5 min)."""
    done = await db.pool().fetchval(
        "UPDATE gw_subscription_usage SET refresh_requested_at = NOW() WHERE user_id = $1 AND account_key = $2 "
        "RETURNING account_key", user["id"], key)
    if not done:
        raise HTTPException(404, "Nie ma takiego konta")
    return {"ok": True}


@router.post("/{key}/manual")
async def manual(key: str, body: ManualIn, user: dict = Depends(current_user)):
    """Stan przepisany ręcznie (np. claude.ai → Ustawienia → Użycie), gdy kolektor nie ma odczytu."""
    account = AccountIn(
        key=key, label=body.label, product=body.product, plan=body.plan, source="manual",
        observed_at=datetime.now(timezone.utc),
        windows=[WindowIn(**w.model_dump()) for w in body.windows],
    )
    await save(user["id"], account, "dashboard")
    return {"ok": True}


# ─── Prezentacja ──────────────────────────────────────────────────────────

def _dt(value) -> datetime | None:
    if value is None or isinstance(value, datetime):
        return value
    return datetime.fromisoformat(str(value).replace("Z", "+00:00"))


def _windows(value) -> list[dict]:
    return json.loads(value) if isinstance(value, str) else (value or [])


def detect_resets(snapshots: list[dict]) -> list[dict]:
    """Potwierdzone resety: odczyt po czasie resetu z poprzedniego odczytu pokazuje spadek zużycia.

    Pula po resecie to stan z pierwszego odczytu po nim — może być niepełna, jeśli coś zużyto
    między resetem a odczytem, albo jeśli dostawca odnowił limit tylko częściowo."""
    out = []
    ordered = sorted(snapshots, key=lambda s: s["observed_at"])
    for prev, cur in zip(ordered, ordered[1:]):
        before = {w["id"]: w for w in _windows(prev["windows"])}
        for w in _windows(cur["windows"]):
            p = before.get(w["id"])
            if not p or p.get("used_percent") is None or w.get("used_percent") is None:
                continue
            reset_at = _dt(p.get("resets_at"))
            if not reset_at or reset_at > cur["observed_at"] or p["used_percent"] <= 0:
                continue
            new_reset = _dt(w.get("resets_at"))
            if w["used_percent"] < p["used_percent"] or (new_reset and new_reset > reset_at):
                out.append({
                    "window_id": w["id"],
                    "at": reset_at.isoformat(),
                    "confirmed_at": cur["observed_at"].isoformat(),
                    "used_before_percent": p["used_percent"],
                    "remaining_after_percent": round(100 - w["used_percent"], 2),
                })
    return out


def _not_started(resets_at: datetime | None, observed: datetime | None, span: int) -> bool:
    """Nieużywane okno raportuje reset = chwila odczytu + długość okna (liczy się od teraz)."""
    if resets_at is None or observed is None or not span:
        return True
    return abs((resets_at - observed).total_seconds() - span) <= 300


def present_window(w: dict, now: datetime, last_reset: dict | None = None,
                   observed: datetime | None = None) -> dict:
    """Stan okna na teraz.

    state: unknown — brak odczytu; idle — 0% zużycia (okno startuje przy pierwszym użyciu, więc czas
    resetu nic nie znaczy); active — trwa okno; reset_predicted — minął czas resetu, czekamy na odczyt."""
    resets_at = _dt(w.get("resets_at"))
    used = w.get("used_percent")
    renewed = used is not None and resets_at is not None and resets_at <= now
    tokens, cached = w.get("tokens"), w.get("cached_tokens")
    span = w.get("window_seconds") or 0
    next_estimate = None
    if used is None:
        state = "unknown"
    elif renewed:
        # Okna wielodniowe mają stały harmonogram — następny reset to kolejna wielokrotność długości okna.
        # Okna kilkugodzinne startują od pierwszego użycia, więc dla nich nic nie zgadujemy.
        if span >= 86400:
            steps = int((now - resets_at).total_seconds() // span) + 1
            next_estimate = resets_at + timedelta(seconds=span * steps)
        state, used, tokens, cached, resets_at = "reset_predicted", 0.0, None, None, None
    elif used == 0 and _not_started(resets_at, observed, span):
        state, resets_at = "idle", None
    else:
        # 0% po zaokrągleniu, ale okno już biegnie (reset ≠ odczyt + długość okna) — termin jest prawdziwy
        state = "active"
    return {
        "id": w.get("id"),
        "label": w.get("label"),
        "window_seconds": w.get("window_seconds"),
        "state": state,
        "used_percent": used,
        "remaining_percent": None if used is None else round(100 - used, 2),
        "resets_at": resets_at.isoformat() if resets_at else None,
        "renewed": renewed,
        "next_reset_estimate": next_estimate.isoformat() if next_estimate else None,
        "tokens": tokens,                  # lokalny licznik pracy w narzędziu, nie saldo abonamentu
        "cached_tokens": cached,
        "last_reset": last_reset,
    }


def present(row: dict, now: datetime | None = None, snapshots: list[dict] | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    observed = row["observed_at"]
    age = (now - observed).total_seconds() if observed else None
    last_resets: dict[str, dict] = {}
    for r in detect_resets(snapshots or []):
        last_resets[r["window_id"]] = r          # chronologicznie, więc zostaje ostatni
    extras = row.get("extras") or {}
    return {
        "key": row["account_key"],
        "label": row["label"],
        "product": row["product"],
        "plan": row["plan"],
        "source": row["source"],
        "host": row["host"],
        "refresh_pending": bool(row.get("refresh_requested_at")),
        "error": row["error"],
        "observed_at": observed.isoformat() if observed else None,
        "reported_at": row["reported_at"].isoformat(),
        "age_seconds": age,
        "stale": age is None or age > STALE_AFTER,
        "extras": json.loads(extras) if isinstance(extras, str) else extras,
        "windows": [present_window(w, now, last_resets.get(w.get("id")), observed) for w in _windows(row["windows"])],
    }


@router.get("")
async def list_subscriptions(user: dict = Depends(current_user)):
    rows = await db.pool().fetch(
        "SELECT * FROM gw_subscription_usage WHERE user_id = $1 ORDER BY product, label", user["id"],
    )
    snaps = await db.pool().fetch(
        """SELECT account_key, observed_at, windows FROM gw_subscription_snapshots
           WHERE user_id = $1 AND observed_at > $2 ORDER BY observed_at""",
        user["id"], datetime.now(timezone.utc) - RESET_LOOKBACK,
    )
    by_account: dict[str, list[dict]] = defaultdict(list)
    for s in snaps:
        by_account[s["account_key"]].append(dict(s))
    return [present(dict(r), snapshots=by_account.get(r["account_key"])) for r in rows]


@router.get("/{key}/history")
async def history(key: str, hours: int = Query(168, ge=1, le=24 * 90), user: dict = Depends(current_user)):
    rows = await db.pool().fetch(
        """SELECT observed_at, source, windows FROM gw_subscription_snapshots
           WHERE user_id = $1 AND account_key = $2 AND observed_at > $3 ORDER BY observed_at""",
        user["id"], key, datetime.now(timezone.utc) - timedelta(hours=hours),
    )
    snaps = [dict(r) for r in rows]
    return {
        "points": [
            {"observed_at": s["observed_at"].isoformat(), "source": s["source"],
             "windows": [{"id": w["id"], "label": w.get("label"), "used_percent": w.get("used_percent")}
                         for w in _windows(s["windows"])]}
            for s in snaps
        ],
        "resets": detect_resets(snaps),
    }


@router.delete("/{key}", status_code=204)
async def delete_subscription(key: str, user: dict = Depends(current_user)):
    async with db.pool().acquire() as conn, conn.transaction():
        result = await conn.execute(
            "DELETE FROM gw_subscription_usage WHERE user_id = $1 AND account_key = $2", user["id"], key,
        )
        await conn.execute(
            "DELETE FROM gw_subscription_snapshots WHERE user_id = $1 AND account_key = $2", user["id"], key,
        )
    if result.endswith(" 0"):
        raise HTTPException(404, "Unknown subscription")


@router.get("/collector.py")
async def collector(_user: dict = Depends(current_user)):
    return FileResponse(COLLECTOR, media_type="text/x-python", filename="agx_usage.py")
