"""Powiadomienia przez oficjalne Telegram Bot API (sendMessage, getMe, getUpdates).

Token bota jest częścią URL-a, a wyjątki httpx zawierają URL — dlatego każdy komunikat błędu
przechodzi przez _scrub, żeby token nie trafił do logów, bazy ani odpowiedzi API."""
from __future__ import annotations

import httpx

from .config import get_settings

TIMEOUT = httpx.Timeout(15.0)
MAX_TEXT = 4096                      # limit długości wiadomości Telegrama


class NotifyError(Exception):
    pass


def _scrub(text: str, token: str) -> str:
    return text.replace(token, "<token>") if token else text


async def _call(token: str, method: str, payload: dict | None = None) -> dict:
    url = f"{get_settings().telegram_api_url.rstrip('/')}/bot{token}/{method}"
    try:
        # local_address="0.0.0.0" wymusza IPv4: api.telegram.org ma też rekord AAAA, a kontenery Dockera
        # zwykle nie mają trasy IPv6 — httpx nie robi fallbacku, więc bez tego łapał losowe ConnectError.
        # retries ponawia tylko nieudane nawiązanie połączenia (bezpieczne, żądanie nie zostało wysłane).
        transport = httpx.AsyncHTTPTransport(local_address="0.0.0.0", retries=2)
        async with httpx.AsyncClient(timeout=TIMEOUT, transport=transport) as client:
            res = await client.post(url, json=payload or {})
    except httpx.HTTPError as exc:
        raise NotifyError(_scrub(f"Telegram niedostępny: {type(exc).__name__}", token)) from None
    try:
        data = res.json()
    except ValueError:
        raise NotifyError(f"Telegram: HTTP {res.status_code}") from None
    if not data.get("ok"):
        raise NotifyError(_scrub(f"Telegram: {data.get('description') or res.status_code}", token))
    return data.get("result") or {}


async def bot_name(token: str) -> str:
    """Sprawdza token; zwraca @nazwę bota."""
    me = await _call(token, "getMe")
    return "@" + (me.get("username") or "bot")


async def detect_chat(token: str) -> dict:
    """Ostatni czat, z którego ktoś napisał do bota (po /start) — tak użytkownik łączy swój czat."""
    updates = await _call(token, "getUpdates", {"limit": 50, "allowed_updates": ["message"]})
    for upd in reversed(updates if isinstance(updates, list) else []):
        chat = (upd.get("message") or {}).get("chat") or {}
        if chat.get("id") is not None:
            name = chat.get("title") or " ".join(filter(None, [chat.get("first_name"), chat.get("last_name")]))
            return {"chat_id": str(chat["id"]), "name": name or chat.get("username") or "czat"}
    raise NotifyError("Brak wiadomości do bota — otwórz bota w Telegramie, wyślij /start i spróbuj ponownie")


async def send(token: str, chat_id: str, html: str, *, silent: bool = False) -> None:
    if len(html) > MAX_TEXT:
        html = html[: MAX_TEXT - 1] + "…"
    await _call(token, "sendMessage", {
        "chat_id": chat_id,
        "text": html,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
        "disable_notification": silent,
    })
