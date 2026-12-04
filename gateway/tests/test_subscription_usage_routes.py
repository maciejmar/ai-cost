from datetime import date, timedelta
from decimal import Decimal

import httpx
import pytest
from fastapi import FastAPI

from app import db
from app.deps import current_user
from app.routers import subscription_usage


class FakePool:
    def __init__(self):
        self.rows = []
        self.executed = None
        self.existing = None

    async def fetch(self, _query, user_id):
        assert user_id == "user-1"
        return self.rows

    async def execute(self, _query, *args):
        self.executed = args
        self.rows = [{
            "provider_name": args[1],
            "display_name": args[2],
            "key_hint": args[4],
            "credit_grant_usd": args[5],
            "cycle_start": args[6],
            "created_at": "2026-11-28T00:00:00Z",
        }]

    async def fetchrow(self, _query, user_id, provider):
        assert user_id == "user-1"
        assert provider == "openai"
        return self.existing


@pytest.mark.asyncio
async def test_usage_key_is_encrypted_and_never_returned(monkeypatch):
    pool = FakePool()
    monkeypatch.setattr(db, "pool", lambda: pool)
    monkeypatch.setattr(subscription_usage, "encrypt_secret", lambda value: f"encrypted::{value}")
    monkeypatch.setattr(subscription_usage, "key_hint", lambda _value: "usage-…hint")

    app = FastAPI()
    app.include_router(subscription_usage.router)
    app.dependency_overrides[current_user] = lambda: {"id": "user-1", "role": "admin"}

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        saved = await client.put(
            "/api/subscription-usage/credentials/openai",
            json={
                "api_key": "test-report-key-not-secret",
                "display_name": "OpenAI Business",
                "credit_grant_usd": "100.00",
                "cycle_start": "2026-11-01",
            },
        )
        listed = await client.get("/api/subscription-usage/credentials")

    assert saved.status_code == 200
    assert listed.status_code == 200
    assert "test-report-key-not-secret" not in saved.text + listed.text
    assert pool.executed is not None
    assert pool.executed[0] == "user-1"
    assert pool.executed[1] == "openai"
    assert pool.executed[3] == "encrypted::test-report-key-not-secret"
    assert pool.executed[4] == "usage-…hint"
    assert pool.executed[5] == 100
    assert pool.executed[6] == date(2026, 11, 1)
    assert listed.json()[0]["display_name"] == "OpenAI Business"
    assert listed.json()[0]["credit_grant_usd"] == 100.0


@pytest.mark.asyncio
async def test_updating_cycle_settings_does_not_require_resubmitting_secret(monkeypatch):
    pool = FakePool()
    pool.existing = {
        "encrypted_api_key": "encrypted::existing-secret",
        "key_hint": "usage-…hint",
    }
    monkeypatch.setattr(db, "pool", lambda: pool)
    monkeypatch.setattr(subscription_usage, "encrypt_secret", lambda _value: pytest.fail("unexpected re-encryption"))
    monkeypatch.setattr(subscription_usage, "key_hint", lambda _value: pytest.fail("unexpected key hint replacement"))

    app = FastAPI()
    app.include_router(subscription_usage.router)
    app.dependency_overrides[current_user] = lambda: {"id": "user-1", "role": "admin"}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await client.put(
            "/api/subscription-usage/credentials/openai",
            json={"display_name": "OpenAI Business", "credit_grant_usd": "120.00", "cycle_start": "2026-11-05"},
        )

    assert response.status_code == 200
    assert pool.executed is not None
    assert pool.executed[3] == "encrypted::existing-secret"
    assert pool.executed[4] == "usage-…hint"


@pytest.mark.asyncio
async def test_reports_route_returns_provider_usage_and_estimated_credit(monkeypatch):
    pool = FakePool()
    pool.rows = [{
        "provider_name": "anthropic",
        "display_name": "Anthropic Console",
        "encrypted_api_key": "ciphertext",
        "credit_grant_usd": Decimal("10.00"),
        # Względem dziś: Anthropic dzieli okresy > 31 dni na kilka zapytań, a atrapa zwraca w każdym to samo
        "cycle_start": date.today() - timedelta(days=10),
    }]
    monkeypatch.setattr(db, "pool", lambda: pool)
    monkeypatch.setattr(subscription_usage, "decrypt_secret", lambda _value: "reporting-key")
    real_async_client = httpx.AsyncClient

    def respond(request):
        eligible_products = request.url.params.get_list("products[]")
        if request.url.path.endswith("/usage"):
            tokens, requests = (120, 3) if eligible_products else (200, 4)
            payload = {"data": [{"usage": {"total_tokens": tokens, "requests": requests}}]}
        else:
            cents = "100.000000" if eligible_products else "250.000000"
            payload = {"data": [{"cost": {"amount": cents, "currency": "USD"}}]}
        return httpx.Response(200, json=payload)

    monkeypatch.setattr(
        subscription_usage.httpx,
        "AsyncClient",
        lambda **kwargs: real_async_client(transport=httpx.MockTransport(respond), **kwargs),
    )
    app = FastAPI()
    app.include_router(subscription_usage.router)
    app.dependency_overrides[current_user] = lambda: {"id": "user-1", "role": "admin"}

    async with real_async_client(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get("/api/subscription-usage/reports?days=30")

    assert response.status_code == 200
    report = response.json()["reports"][0]
    assert report["status"] == "ok"
    assert report["tokens"] == 200
    assert report["requests"] == 4
    assert report["cost_usd"] == 2.5
    assert report["credit_usage_tokens"] == 120
    assert report["credit_usage_usd"] == 1.0
    assert report["credit_remaining_estimate_usd"] == 9.0
    assert report["period_start"].startswith((date.today() - timedelta(days=10)).isoformat())
