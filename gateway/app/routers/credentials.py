"""Klucze upstream (szyfrowane), typ rozliczenia i limity tokenów per provider."""
from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from .. import catalog, db
from ..deps import current_user
from ..security import encrypt_secret, key_hint

router = APIRouter(prefix="/api", tags=["credentials"])

Billing = Literal["subscription", "api"]


def _provider(name: str, *, with_key: bool = True) -> str:
    """Provider musi być w routing.yml; litellm bierze klucz z env, więc nie przyjmuje klucza z dashboardu."""
    if name not in catalog.get_catalog().providers or (with_key and name in catalog.ENV_PROVIDERS):
        raise HTTPException(404, f"Unknown provider '{name}'")
    return name


class CredentialIn(BaseModel):
    api_key: str = Field(min_length=10, max_length=512)
    billing: Billing = "api"


class BillingIn(BaseModel):
    billing: Billing


class WindowIn(BaseModel):
    # subscription: token_limit w oknie window_seconds; api: token_limit (premium) i cheap_token_limit na budget_period
    token_limit:       int | None = Field(default=None, ge=1)
    window_seconds:    int | None = Field(default=None, ge=60, le=31 * 86400)
    budget_period:     Literal["day", "week", "month"] = "month"
    cheap_token_limit: int | None = Field(default=None, ge=1)


@router.get("/credentials")
async def list_credentials(user: dict = Depends(current_user)):
    rows = await db.pool().fetch(
        "SELECT provider_name, key_hint, billing, created_at FROM gw_provider_credentials WHERE user_id = $1",
        user["id"],
    )
    return [dict(r) for r in rows]


@router.put("/credentials/{provider}")
async def set_credential(provider: str, body: CredentialIn, user: dict = Depends(current_user)):
    _provider(provider)
    key = body.api_key.strip()
    await db.pool().execute(
        """
        INSERT INTO gw_provider_credentials (user_id, provider_name, encrypted_api_key, key_hint, billing)
        VALUES ($1, $2, $3, $4, $5)
        ON CONFLICT (user_id, provider_name) DO UPDATE
           SET encrypted_api_key = EXCLUDED.encrypted_api_key, key_hint = EXCLUDED.key_hint,
               billing = EXCLUDED.billing, created_at = NOW()
        """,
        user["id"], provider, encrypt_secret(key), key_hint(key), body.billing,
    )
    return {"provider_name": provider, "key_hint": key_hint(key), "billing": body.billing}


@router.patch("/credentials/{provider}")
async def set_billing(provider: str, body: BillingIn, user: dict = Depends(current_user)):
    _provider(provider)
    result = await db.pool().execute(
        "UPDATE gw_provider_credentials SET billing = $3 WHERE user_id = $1 AND provider_name = $2",
        user["id"], provider, body.billing,
    )
    if result.endswith(" 0"):
        raise HTTPException(404, f"No credential for '{provider}'")
    return {"provider_name": provider, "billing": body.billing}


@router.delete("/credentials/{provider}", status_code=204)
async def delete_credential(provider: str, user: dict = Depends(current_user)):
    await db.pool().execute(
        "DELETE FROM gw_provider_credentials WHERE user_id = $1 AND provider_name = $2", user["id"], provider,
    )


@router.put("/windows/{provider}")
async def set_window(provider: str, body: WindowIn, user: dict = Depends(current_user)):
    """Limity tokenów providera. Puste pola = bez limitu po stronie bramki."""
    _provider(provider, with_key=False)
    await db.pool().execute(
        """
        INSERT INTO gw_rate_limit_windows (user_id, provider_name, token_limit, window_seconds,
                                           budget_period, cheap_token_limit)
        VALUES ($1, $2, $3, $4, $5, $6)
        ON CONFLICT (user_id, provider_name) DO UPDATE
           SET token_limit = EXCLUDED.token_limit, window_seconds = EXCLUDED.window_seconds,
               budget_period = EXCLUDED.budget_period, cheap_token_limit = EXCLUDED.cheap_token_limit,
               updated_at = NOW()
        """,
        user["id"], provider, body.token_limit, body.window_seconds, body.budget_period, body.cheap_token_limit,
    )
    return {"provider": provider, **body.model_dump()}
