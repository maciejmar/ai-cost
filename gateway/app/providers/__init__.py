"""Rejestr providerów upstream z routing.yml (współdzielony klient HTTP)."""
from __future__ import annotations

import httpx

from ..catalog import get_catalog
from ..config import get_settings
from .anthropic import AnthropicProvider
from .base import CompletionResult, RateLimitSnapshot, StreamHandle, UpstreamError, Usage
from .openai_compat import OpenAICompatProvider

PROVIDERS: dict[str, OpenAICompatProvider | AnthropicProvider] = {}
_client: httpx.AsyncClient | None = None


def _base_url(name: str, configured: str | None) -> str:
    s = get_settings()
    # Adresy z ustawień mają pierwszeństwo — pozwalają podmienić upstream (testy, proxy firmowe)
    overrides = {
        "openai":    s.openai_base_url,
        "anthropic": s.anthropic_base_url,
        "litellm":   f"{s.litellm_url.rstrip('/')}/v1",
    }
    url = overrides.get(name) or configured
    if not url:
        raise ValueError(f"routing.yml: provider {name} needs base_url")
    return url


async def init() -> None:
    global _client
    s = get_settings()
    _client = httpx.AsyncClient(timeout=httpx.Timeout(s.upstream_timeout_s, connect=10.0))
    for name, p in get_catalog().providers.items():
        url = _base_url(name, p.base_url)
        if p.protocol == "anthropic":
            PROVIDERS[name] = AnthropicProvider(_client, url, s.anthropic_version)
        else:
            PROVIDERS[name] = OpenAICompatProvider(_client, url, parse_headers=p.rate_limit_headers)


async def close() -> None:
    if _client:
        await _client.aclose()


__all__ = [
    "PROVIDERS", "init", "close",
    "CompletionResult", "RateLimitSnapshot", "StreamHandle", "UpstreamError", "Usage",
]
