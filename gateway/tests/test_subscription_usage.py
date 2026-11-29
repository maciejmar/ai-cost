from decimal import Decimal
from datetime import datetime, timedelta

import httpx
import pytest

from app.providers.subscription_usage import (
    aggregate_anthropic_cost,
    aggregate_anthropic_usage,
    aggregate_openai_cost,
    aggregate_openai_usage,
    estimate_remaining_credits,
    fetch_anthropic_organization_usage,
    fetch_openai_organization_usage,
)


def test_openai_usage_aggregates_organization_buckets():
    page = {
        "data": [
            {"results": [{"input_tokens": 120, "output_tokens": 30, "num_model_requests": 2}]},
            {"results": [{"input_tokens": 80, "output_tokens": 20, "num_model_requests": 1}]},
        ],
        "has_more": False,
    }

    assert aggregate_openai_usage([page]) == {
        "input_tokens": 200,
        "output_tokens": 50,
        "requests": 3,
    }


def test_openai_cost_aggregates_amounts_in_usd():
    pages = [{"data": [{"results": [{"amount": {"value": 1.25, "currency": "usd"}}]}]}]

    assert aggregate_openai_cost(pages) == Decimal("1.25")


def test_anthropic_usage_aggregates_provider_total_tokens():
    pages = [{"data": [
        {"usage": {"total_tokens": 100, "requests": 2}},
        {"usage": {"total_tokens": 40, "requests": 1}},
    ]}]

    assert aggregate_anthropic_usage(pages) == {"tokens": 140, "requests": 3}


def test_anthropic_cost_converts_decimal_cents_to_usd():
    pages = [{"data": [
        {"cost": {"amount": "41280.000000", "currency": "USD"}},
        {"cost": {"amount": "250.000000", "currency": "USD"}},
    ]}]

    assert aggregate_anthropic_cost(pages) == Decimal("415.30")


def test_provider_aggregators_treat_empty_reports_as_zero():
    assert aggregate_openai_usage([]) == {"input_tokens": 0, "output_tokens": 0, "requests": 0}
    assert aggregate_openai_cost([]) == Decimal("0")
    assert aggregate_anthropic_usage([]) == {"tokens": 0, "requests": 0}
    assert aggregate_anthropic_cost([]) == Decimal("0")


def test_remaining_credit_is_an_estimate_capped_at_zero():
    assert estimate_remaining_credits(Decimal("100"), Decimal("35.50")) == Decimal("64.50")
    assert estimate_remaining_credits(Decimal("100"), Decimal("135")) == Decimal("0")
    assert estimate_remaining_credits(None, Decimal("10")) is None


@pytest.mark.asyncio
async def test_openai_report_uses_admin_endpoints_and_combines_results():
    requests = []

    def respond(request):
        requests.append(request)
        if request.url.path.endswith("/usage/completions"):
            payload = {"data": [{"results": [{"input_tokens": 11, "output_tokens": 4, "num_model_requests": 2}]}]}
        else:
            payload = {"data": [{"results": [{"amount": {"value": 0.15, "currency": "usd"}}]}]}
        return httpx.Response(200, json=payload)

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        report = await fetch_openai_organization_usage(client, "admin-secret", 100, 200)

    assert report == {
        "provider": "openai",
        "input_tokens": 11,
        "output_tokens": 4,
        "requests": 2,
        "cost_usd": Decimal("0.15"),
        "cost_basis": "organization API costs",
    }
    assert all(request.headers["authorization"] == "Bearer admin-secret" for request in requests)
    assert {request.url.path for request in requests} == {
        "/v1/organization/usage/completions",
        "/v1/organization/costs",
    }


@pytest.mark.asyncio
async def test_anthropic_report_uses_analytics_headers_and_converts_cents():
    requests = []

    def respond(request):
        requests.append(request)
        if request.url.path.endswith("/usage"):
            payload = {"data": [{"usage": {"total_tokens": 90, "requests": 3}}]}
        else:
            payload = {"data": [{"cost": {"amount": "100.000000", "currency": "USD"}}]}
        return httpx.Response(200, json=payload)

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        report = await fetch_anthropic_organization_usage(client, "analytics-secret", "2026-11-01T00:00:00Z", "2026-12-01T00:00:00Z")

    assert report == {
        "provider": "anthropic",
        "tokens": 90,
        "requests": 3,
        "cost_usd": Decimal("1"),
        "cost_basis": "organization API cost before credits",
    }
    assert all(request.headers["x-api-key"] == "analytics-secret" for request in requests)
    assert all(request.headers["anthropic-beta"] == "analytics-usage-cost-2026-08-24" for request in requests)


@pytest.mark.asyncio
async def test_anthropic_report_splits_ranges_longer_than_31_days():
    requests = []

    def respond(request):
        requests.append(request)
        if request.url.path.endswith("/usage"):
            payload = {"data": [{"usage": {"total_tokens": 10, "requests": 1}}]}
        else:
            payload = {"data": [{"cost": {"amount": "100.000000", "currency": "USD"}}]}
        return httpx.Response(200, json=payload)

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        report = await fetch_anthropic_organization_usage(
            client, "analytics-secret", "2026-10-01T00:00:00Z", "2026-11-15T00:00:00Z",
        )

    assert report["tokens"] == 20
    assert report["requests"] == 2
    assert report["cost_usd"] == Decimal("2")
    assert len(requests) == 4
    for request in requests:
        start = datetime.fromisoformat(request.url.params["starting_at"].replace("Z", "+00:00"))
        end = datetime.fromisoformat(request.url.params["ending_at"].replace("Z", "+00:00"))
        assert end - start <= timedelta(days=31)
