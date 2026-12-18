"""Minimalny klient Google Sheets API v4 dla konta serwisowego (bez google-api-python-client).

Uwierzytelnienie: podpisany kluczem konta serwisowego JWT (RS256) wymieniany na token OAuth
(https://developers.google.com/identity/protocols/oauth2/service-account#httprest).
Konto serwisowe widzi tylko arkusze, które mu jawnie udostępniono (Edytor) — nic więcej.
"""
from __future__ import annotations

import json
import re
import time
from urllib.parse import quote

import httpx
import jwt

from .config import get_settings

SCOPE = "https://www.googleapis.com/auth/spreadsheets"
TIMEOUT = httpx.Timeout(20.0)
_SHEET_URL = re.compile(r"/spreadsheets/d/([A-Za-z0-9_-]{20,})")
_SHEET_ID = re.compile(r"^[A-Za-z0-9_-]{20,}$")

# Token OAuth w pamięci procesu: klucz = e-mail konta serwisowego
_tokens: dict[str, tuple[str, float]] = {}


class SheetsError(Exception):
    pass


def parse_sheet_id(value: str) -> str:
    """ID arkusza z pełnego linku albo samego ID."""
    value = value.strip()
    m = _SHEET_URL.search(value)
    if m:
        return m.group(1)
    if _SHEET_ID.match(value):
        return value
    raise SheetsError("To nie wygląda na link do arkusza Google (…/spreadsheets/d/<ID>/…)")


def parse_service_account(raw: str) -> dict:
    """Waliduje JSON klucza konta serwisowego; zwraca tylko potrzebne pola."""
    try:
        data = json.loads(raw)
    except ValueError:
        raise SheetsError("Plik nie jest poprawnym JSON-em") from None
    if not isinstance(data, dict) or data.get("type") != "service_account":
        raise SheetsError("To nie jest klucz konta serwisowego (oczekiwano \"type\": \"service_account\")")
    for field in ("client_email", "private_key"):
        if not isinstance(data.get(field), str) or not data[field]:
            raise SheetsError(f"Brak pola {field} w kluczu konta serwisowego")
    if "PRIVATE KEY" not in data["private_key"]:
        raise SheetsError("Pole private_key nie zawiera klucza prywatnego")
    return {"client_email": data["client_email"], "private_key": data["private_key"],
            "private_key_id": data.get("private_key_id")}


def _client() -> httpx.AsyncClient:
    # IPv4 + ponowienia nawiązania połączenia — kontenery zwykle nie mają trasy IPv6 (jak w notify.py)
    transport = httpx.AsyncHTTPTransport(local_address="0.0.0.0", retries=2)
    return httpx.AsyncClient(timeout=TIMEOUT, transport=transport)


def _error(res: httpx.Response) -> SheetsError:
    try:
        err = res.json().get("error")
        msg = err.get("message") if isinstance(err, dict) else (res.json().get("error_description") or err)
    except ValueError:
        msg = None
    if res.status_code == 403:
        return SheetsError("Brak dostępu — udostępnij arkusz adresowi konta serwisowego jako Edytor"
                           + (f" ({msg})" if msg else ""))
    if res.status_code == 404:
        return SheetsError("Nie znaleziono arkusza — sprawdź link")
    return SheetsError(f"Google API: HTTP {res.status_code}" + (f" — {msg}" if msg else ""))


async def access_token(sa: dict) -> str:
    cached = _tokens.get(sa["client_email"])
    if cached and cached[1] > time.time() + 60:
        return cached[0]
    s = get_settings()
    now = int(time.time())
    headers = {"kid": sa["private_key_id"]} if sa.get("private_key_id") else None
    try:
        assertion = jwt.encode(
            {"iss": sa["client_email"], "scope": SCOPE, "aud": s.google_token_url, "iat": now, "exp": now + 3600},
            sa["private_key"], algorithm="RS256", headers=headers,
        )
    except (ValueError, TypeError, jwt.PyJWTError):
        raise SheetsError("Nie da się podpisać tokenu kluczem z pliku — plik jest uszkodzony?") from None
    try:
        async with _client() as c:
            res = await c.post(s.google_token_url, data={
                "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer", "assertion": assertion})
    except httpx.HTTPError as exc:
        raise SheetsError(f"Google niedostępny: {type(exc).__name__}") from None
    if res.status_code != 200:
        raise _error(res)
    data = res.json()
    _tokens[sa["client_email"]] = (data["access_token"], time.time() + int(data.get("expires_in", 3600)))
    return data["access_token"]


async def _request(sa: dict, method: str, path: str, **kw) -> dict:
    token = await access_token(sa)
    url = get_settings().sheets_api_url.rstrip("/") + path
    try:
        async with _client() as c:
            res = await c.request(method, url, headers={"Authorization": f"Bearer {token}"}, **kw)
    except httpx.HTTPError as exc:
        raise SheetsError(f"Google Sheets niedostępny: {type(exc).__name__}") from None
    if res.status_code >= 400:
        raise _error(res)
    return res.json() if res.content else {}


def a1(tab: str, rng: str = "") -> str:
    """Zakres A1 z nazwą karty w apostrofach (nazwy ze spacjami/polskimi znakami)."""
    name = "'" + tab.replace("'", "''") + "'"
    return f"{name}!{rng}" if rng else name


async def tabs(sa: dict, sheet_id: str) -> list[str]:
    data = await _request(sa, "GET", f"/spreadsheets/{sheet_id}", params={"fields": "sheets.properties.title"})
    return [s["properties"]["title"] for s in data.get("sheets", [])]


async def read(sa: dict, sheet_id: str, rng: str) -> list[list[str]]:
    data = await _request(sa, "GET", f"/spreadsheets/{sheet_id}/values/{quote(rng, safe='')}",
                          params={"valueRenderOption": "FORMATTED_VALUE"})
    return data.get("values", [])


async def write(sa: dict, sheet_id: str, updates: list[tuple[str, list[list]]]) -> None:
    """Zapis wielu zakresów jednym wywołaniem (values:batchUpdate, RAW — bez interpretacji formuł)."""
    if not updates:
        return
    await _request(sa, "POST", f"/spreadsheets/{sheet_id}/values:batchUpdate", json={
        "valueInputOption": "RAW",
        "data": [{"range": rng, "values": values} for rng, values in updates],
    })


async def add_tab(sa: dict, sheet_id: str, title: str) -> None:
    await _request(sa, "POST", f"/spreadsheets/{sheet_id}:batchUpdate", json={
        "requests": [{"addSheet": {"properties": {"title": title, "gridProperties": {"frozenRowCount": 1}}}}],
    })
