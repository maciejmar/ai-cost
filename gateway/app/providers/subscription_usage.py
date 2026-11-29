"""Read organization-level token usage and API cost reports."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Any

import httpx

OPENAI_USAGE_URL = "https://api.openai.com/v1/organization/usage/completions"
OPENAI_COST_URL = "https://api.openai.com/v1/organization/costs"
ANTHROPIC_USAGE_URL = "https://api.anthropic.com/v1/organizations/analytics/usage"
ANTHROPIC_COST_URL = "https://api.anthropic.com/v1/organizations/analytics/cost"
ANTHROPIC_VERSION = "2026-10-21"
ANTHROPIC_BETA = "analytics-usage-cost-2026-08-24"
ANTHROPIC_API_CREDIT_PRODUCTS = (
    "claude_console",
    "managed_agents_api",
    "message_batches_api",
    "messages_api",
)


def split_anthropic_range(starting_at: str, ending_at: str) -> list[tuple[str, str]]:
    """The Anthropic analytics endpoints accept at most 31 days per request."""
    start = datetime.fromisoformat(starting_at.replace("Z", "+00:00"))
    end = datetime.fromisoformat(ending_at.replace("Z", "+00:00"))
    if start.tzinfo is None or end.tzinfo is None:
        raise ValueError("Anthropic analytics range must include timezone information")
    start = start.astimezone(timezone.utc)
    end = end.astimezone(timezone.utc)
    if end <= start:
        raise ValueError("Anthropic analytics end must be after start")
    ranges = []
    while start < end:
        window_end = min(start + timedelta(days=31), end)
        ranges.append((start.isoformat().replace("+00:00", "Z"), window_end.isoformat().replace("+00:00", "Z")))
        start = window_end
    return ranges


def _pages_rows(pages: list[dict[str, Any]]):
    for page in pages:
        for bucket in page.get("data", []):
            if isinstance(bucket, dict) and isinstance(bucket.get("results"), list):
                yield from bucket["results"]
            elif isinstance(bucket, dict):
                yield bucket


def aggregate_openai_usage(pages: list[dict[str, Any]]) -> dict[str, int]:
    totals = {"input_tokens": 0, "output_tokens": 0, "requests": 0}
    for row in _pages_rows(pages):
        totals["input_tokens"] += int(row.get("input_tokens") or 0)
        totals["output_tokens"] += int(row.get("output_tokens") or 0)
        totals["requests"] += int(row.get("num_model_requests") or 0)
    return totals


def aggregate_openai_cost(pages: list[dict[str, Any]]) -> Decimal:
    total = Decimal("0")
    for row in _pages_rows(pages):
        amount = row.get("amount") or {}
        if amount.get("currency", "usd").lower() != "usd":
            raise ValueError("OpenAI organization costs returned a non-USD currency")
        try:
            total += Decimal(str(amount.get("value") or 0))
        except InvalidOperation as exc:
            raise ValueError("OpenAI organization costs returned an invalid amount") from exc
    return total


def aggregate_anthropic_usage(pages: list[dict[str, Any]]) -> dict[str, int]:
    totals = {"tokens": 0, "requests": 0}
    for page in pages:
        for row in page.get("data", []):
            usage = row.get("usage") or {}
            totals["tokens"] += int(usage.get("total_tokens") or 0)
            totals["requests"] += int(usage.get("requests") or 0)
    return totals


def aggregate_anthropic_cost(pages: list[dict[str, Any]]) -> Decimal:
    """Anthropic reports decimal cents; return USD, before credits are applied."""
    cents = Decimal("0")
    for page in pages:
        for row in page.get("data", []):
            cost = row.get("cost") or {}
            if cost.get("currency", "USD").upper() != "USD":
                raise ValueError("Anthropic organization costs returned a non-USD currency")
            try:
                cents += Decimal(str(cost.get("amount") or 0))
            except InvalidOperation as exc:
                raise ValueError("Anthropic organization costs returned an invalid amount") from exc
    return cents / Decimal("100")


def estimate_remaining_credits(grant_usd: Decimal | None, reported_cost_usd: Decimal) -> Decimal | None:
    """Estimate, not provider balance: the usage APIs report spend, not current credit balance."""
    if grant_usd is None:
        return None
    return max(grant_usd - reported_cost_usd, Decimal("0"))


async def _openai_pages(
    client: httpx.AsyncClient,
    url: str,
    api_key: str,
    start_time: int,
    end_time: int,
) -> list[dict[str, Any]]:
    pages: list[dict[str, Any]] = []
    params: dict[str, Any] = {
        "start_time": start_time,
        "end_time": end_time,
        "bucket_width": "1d",
        "limit": 31,
    }
    seen: set[str] = set()
    while True:
        response = await client.get(
            url,
            params=params,
            headers={"Authorization": f"Bearer {api_key}"},
        )
        response.raise_for_status()
        page = response.json()
        pages.append(page)
        next_page = page.get("next_page")
        if not page.get("has_more") or not next_page or next_page in seen:
            break
        seen.add(next_page)
        params = {**params, "page": next_page}
    return pages


async def fetch_openai_organization_usage(
    client: httpx.AsyncClient,
    api_key: str,
    start_time: int,
    end_time: int,
) -> dict[str, Any]:
    usage_pages = await _openai_pages(client, OPENAI_USAGE_URL, api_key, start_time, end_time)
    cost_pages = await _openai_pages(client, OPENAI_COST_URL, api_key, start_time, end_time)
    return {
        "provider": "openai",
        **aggregate_openai_usage(usage_pages),
        "cost_usd": aggregate_openai_cost(cost_pages),
        "cost_basis": "organization API costs",
    }


async def _anthropic_report(
    client: httpx.AsyncClient,
    url: str,
    api_key: str,
    starting_at: str,
    ending_at: str,
    products: tuple[str, ...] | None = None,
) -> list[dict[str, Any]]:
    params: dict[str, str | list[str]] = {"starting_at": starting_at, "ending_at": ending_at}
    if products:
        params["products[]"] = list(products)
    response = await client.get(
        url,
        params=params,
        headers={
            "x-api-key": api_key,
            "anthropic-version": ANTHROPIC_VERSION,
            "anthropic-beta": ANTHROPIC_BETA,
        },
    )
    response.raise_for_status()
    return [response.json()]


async def fetch_anthropic_organization_usage(
    client: httpx.AsyncClient,
    api_key: str,
    starting_at: str,
    ending_at: str,
) -> dict[str, Any]:
    usage_pages = []
    cost_pages = []
    credit_usage_pages = []
    credit_cost_pages = []
    for window_start, window_end in split_anthropic_range(starting_at, ending_at):
        usage_pages.extend(await _anthropic_report(client, ANTHROPIC_USAGE_URL, api_key, window_start, window_end))
        cost_pages.extend(await _anthropic_report(client, ANTHROPIC_COST_URL, api_key, window_start, window_end))
        credit_usage_pages.extend(await _anthropic_report(
            client, ANTHROPIC_USAGE_URL, api_key, window_start, window_end, ANTHROPIC_API_CREDIT_PRODUCTS,
        ))
        credit_cost_pages.extend(await _anthropic_report(
            client, ANTHROPIC_COST_URL, api_key, window_start, window_end, ANTHROPIC_API_CREDIT_PRODUCTS,
        ))
    credit_usage = aggregate_anthropic_usage(credit_usage_pages)
    return {
        "provider": "anthropic",
        **aggregate_anthropic_usage(usage_pages),
        "cost_usd": aggregate_anthropic_cost(cost_pages),
        "credit_eligible_tokens": credit_usage["tokens"],
        "credit_eligible_requests": credit_usage["requests"],
        "credit_eligible_cost_usd": aggregate_anthropic_cost(credit_cost_pages),
        "cost_basis": "organization API cost before credits",
    }
