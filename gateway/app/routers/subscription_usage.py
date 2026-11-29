"""Organization-level API usage reports and encrypted reporting credentials."""
from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from typing import Literal

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from .. import db
from ..deps import current_user
from ..providers.subscription_usage import (
    estimate_remaining_credits,
    fetch_anthropic_organization_usage,
    fetch_openai_organization_usage,
)
from ..security import decrypt_secret, encrypt_secret, key_hint

router = APIRouter(prefix="/api/subscription-usage", tags=["subscription-usage"])
Provider = Literal["openai", "anthropic"]
DEFAULT_NAMES = {"openai": "OpenAI Business API", "anthropic": "Anthropic API"}
BILLING_URLS = {
    "openai": "https://platform.openai.com/settings/organization/billing/overview",
    "anthropic": "https://platform.claude.com/settings/billing",
}


class UsageCredentialIn(BaseModel):
    api_key: str | None = Field(default=None, min_length=10, max_length=512)
    display_name: str | None = Field(default=None, min_length=1, max_length=80)
    credit_grant_usd: Decimal | None = Field(default=None, ge=0, max_digits=12, decimal_places=2)
    cycle_start: date | None = None


@router.get("/credentials")
async def list_usage_credentials(user: dict = Depends(current_user)):
    rows = await db.pool().fetch(
        """
        SELECT provider_name, display_name, key_hint, credit_grant_usd, cycle_start, created_at
          FROM gw_provider_usage_credentials
         WHERE user_id = $1
         ORDER BY provider_name
        """,
        user["id"],
    )
    return [dict(row) for row in rows]


@router.put("/credentials/{provider}")
async def set_usage_credential(
    provider: Provider,
    body: UsageCredentialIn,
    user: dict = Depends(current_user),
):
    api_key = body.api_key.strip() if body.api_key else None
    if api_key is not None and len(api_key) < 10:
        raise HTTPException(422, "Usage API key is too short")
    display_name = (body.display_name or DEFAULT_NAMES[provider]).strip()
    if not display_name:
        raise HTTPException(422, "Display name cannot be empty")
    existing = await db.pool().fetchrow(
        """
        SELECT encrypted_api_key, key_hint
          FROM gw_provider_usage_credentials
         WHERE user_id = $1 AND provider_name = $2
        """,
        user["id"], provider,
    )
    if api_key is None and not existing:
        raise HTTPException(422, "Usage API key is required for a new account")
    encrypted_key = encrypt_secret(api_key) if api_key else existing["encrypted_api_key"]
    hint = key_hint(api_key) if api_key else existing["key_hint"]
    await db.pool().execute(
        """
        INSERT INTO gw_provider_usage_credentials
            (user_id, provider_name, display_name, encrypted_api_key, key_hint, credit_grant_usd, cycle_start)
        VALUES ($1, $2, $3, $4, $5, $6, $7)
        ON CONFLICT (user_id, provider_name) DO UPDATE
           SET display_name = EXCLUDED.display_name,
               encrypted_api_key = EXCLUDED.encrypted_api_key,
               key_hint = EXCLUDED.key_hint,
               credit_grant_usd = EXCLUDED.credit_grant_usd,
               cycle_start = EXCLUDED.cycle_start,
               created_at = NOW()
        """,
        user["id"], provider, display_name, encrypted_key, hint,
        body.credit_grant_usd, body.cycle_start,
    )
    return {
        "provider_name": provider,
        "display_name": display_name,
        "key_hint": hint,
        "credit_grant_usd": float(body.credit_grant_usd) if body.credit_grant_usd is not None else None,
        "cycle_start": body.cycle_start.isoformat() if body.cycle_start else None,
    }


@router.delete("/credentials/{provider}", status_code=204)
async def delete_usage_credential(provider: Provider, user: dict = Depends(current_user)):
    await db.pool().execute(
        "DELETE FROM gw_provider_usage_credentials WHERE user_id = $1 AND provider_name = $2",
        user["id"], provider,
    )


@router.get("/reports")
async def get_usage_reports(
    days: int = Query(default=30, ge=1, le=365),
    user: dict = Depends(current_user),
):
    now = datetime.now(timezone.utc)
    rows = await db.pool().fetch(
        """
        SELECT provider_name, display_name, encrypted_api_key, credit_grant_usd, cycle_start
          FROM gw_provider_usage_credentials
         WHERE user_id = $1
         ORDER BY provider_name
        """,
        user["id"],
    )
    reports = []
    async with httpx.AsyncClient(timeout=20.0, follow_redirects=False) as client:
        for row in rows:
            provider = row["provider_name"]
            start_date = row["cycle_start"] or (now.date() - timedelta(days=days - 1))
            start = datetime.combine(start_date, time.min, tzinfo=timezone.utc)
            secret = decrypt_secret(row["encrypted_api_key"])
            report = {
                "provider": provider,
                "account": row["display_name"],
                "period_start": start.isoformat(),
                "period_end": now.isoformat(),
                "period_source": "configured_cycle_start" if row["cycle_start"] else f"rolling_{days}_days",
                "credit_grant_usd": float(row["credit_grant_usd"]) if row["credit_grant_usd"] is not None else None,
                "billing_url": BILLING_URLS[provider],
            }
            if not secret:
                report.update(status="error", message="Stored usage credential cannot be decrypted; replace it in settings.")
                reports.append(report)
                continue
            try:
                if provider == "openai":
                    data = await fetch_openai_organization_usage(
                        client, secret, int(start.timestamp()), int(now.timestamp()),
                    )
                    token_count = data["input_tokens"] + data["output_tokens"]
                else:
                    data = await fetch_anthropic_organization_usage(
                        client, secret, start.isoformat().replace("+00:00", "Z"), now.isoformat().replace("+00:00", "Z"),
                    )
                    token_count = data["tokens"]
                cost = data["cost_usd"]
                credit_usage_cost = data.get("credit_eligible_cost_usd", cost)
                credit_usage_tokens = data.get("credit_eligible_tokens", token_count)
                grant = Decimal(str(row["credit_grant_usd"])) if row["credit_grant_usd"] is not None else None
                remaining = estimate_remaining_credits(grant, credit_usage_cost)
                report.update(
                    status="ok",
                    tokens=token_count,
                    credit_usage_tokens=credit_usage_tokens,
                    input_tokens=data.get("input_tokens"),
                    output_tokens=data.get("output_tokens"),
                    requests=data["requests"],
                    cost_usd=float(cost),
                    credit_usage_usd=float(credit_usage_cost),
                    credit_remaining_estimate_usd=float(remaining) if remaining is not None else None,
                    cost_basis=data["cost_basis"],
                    fetched_at=now.isoformat(),
                )
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code in (401, 403):
                    message = "Provider rejected the usage-report key or its permissions."
                elif exc.response.status_code == 429:
                    message = "Provider rate-limited the report request; retry later."
                else:
                    message = f"Provider report request failed (HTTP {exc.response.status_code})."
                report.update(status="error", message=message)
            except (httpx.HTTPError, ValueError):
                report.update(status="error", message="Could not retrieve or parse the provider usage report.")
            reports.append(report)
    return {
        "period_days": days,
        "fetched_at": now.isoformat(),
        "reports": reports,
        "balance_note": "Remaining API credit is an estimate from the configured grant minus reported API cost, not a live provider balance.",
    }
