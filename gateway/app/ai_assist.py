"""Wywołania modeli z wnętrza bramki (ocena szans rynkowych, specyfikacje aplikacji).

Idą tym samym routingiem co /v1/chat/completions (routing.yml, klucze API użytkownika, fallback),
a koszt księguje się na wewnętrzną aplikację `agx-app-design` — widać go w dashboardzie kosztów.
Nie używa tokenów sesji abonamentów (Claude Pro/ChatGPT) — tylko kluczy API z „Providerzy i limity”.
"""
from __future__ import annotations

import json
import re
import time

import httpx
import structlog

from . import catalog, db, limits
from .providers import PROVIDERS, UpstreamError, Usage

log = structlog.get_logger().bind(service="gateway", component="ai_assist")

APP_NAME = "agx-app-design"


class AIError(Exception):
    pass


async def internal_app(user_id) -> dict:
    """Wewnętrzna aplikacja do księgowania kosztów (bez kluczy agx_ — nie da się jej użyć z zewnątrz)."""
    row = await db.pool().fetchrow(
        """INSERT INTO gw_applications (user_id, app_name, default_strategy) VALUES ($1, $2, 'smart')
           ON CONFLICT (user_id, app_name) DO UPDATE SET app_name = EXCLUDED.app_name RETURNING *""",
        user_id, APP_NAME,
    )
    return dict(row)


async def complete(user_id, system: str, prompt: str, *, max_tokens: int = 2000) -> tuple[str, str]:
    """Zwraca (tekst odpowiedzi, model). Kolejni kandydaci z routingu przy błędach dostawców."""
    from .routers.proxy import _account, resolve_credentials     # import lokalny: brak cyklu przy starcie

    app = await internal_app(user_id)
    if not app["active"]:
        raise AIError(f"Aplikacja {APP_NAME} jest wyłączona w „Aplikacje i klucze”")
    credentials, billing = await resolve_credentials(user_id)
    messages = [{"role": "system", "content": system}, {"role": "user", "content": prompt}]
    plan = catalog.resolve_plan(model=None, strategy="smart", messages=messages, tools=None,
                                response_format=None, billing=billing)
    window_cfgs = await limits.load_window_configs(str(user_id))
    errors = []
    for cand in plan.candidates:
        spec = cand.spec
        key = credentials.get(spec.provider)
        if not key or spec.provider == "litellm":
            continue
        if await limits.provider_blocked(str(user_id), spec.provider, cand.lane, window_cfgs.get(spec.provider)):
            continue
        started = time.monotonic()
        body = {"model": spec.name, "messages": messages, "max_tokens": max_tokens}
        try:
            result = await PROVIDERS[spec.provider].complete(spec, key, body)
        except UpstreamError as e:
            errors.append(f"{spec.name}: {e.status}")
            await _account(app, cand, plan, Usage(), started, len(errors), None, "error", e.message[:300])
            continue
        except httpx.TransportError as e:
            errors.append(f"{spec.name}: {type(e).__name__}")
            continue
        await _account(app, cand, plan, result.usage, started, len(errors), window_cfgs.get(spec.provider))
        try:
            text = result.body["choices"][0]["message"]["content"] or ""
        except (KeyError, IndexError, TypeError):
            errors.append(f"{spec.name}: pusta odpowiedź")
            continue
        return text, spec.name
    if not errors:
        raise AIError("Brak kluczy API dostawców — dodaj klucz Anthropic lub OpenAI w „Providerzy i limity”")
    raise AIError("Żaden model nie odpowiedział: " + ", ".join(errors))


def parse_json(text: str) -> dict:
    """Pierwszy obiekt JSON z odpowiedzi (modele czasem dodają ```json … ``` albo zdanie wstępu)."""
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        raise AIError("Model nie zwrócił JSON-a")
    try:
        data = json.loads(m.group())
    except ValueError:
        raise AIError("Model zwrócił niepoprawny JSON") from None
    if not isinstance(data, dict):
        raise AIError("Model zwrócił JSON innego kształtu")
    return data


# ─── Ocena szans rynkowych ────────────────────────────────────────────────

ASSESS_SYSTEM = """Jesteś krytycznym analitykiem produktowym w małej (2 osoby) polskiej firmie budującej aplikacje z AI.
Oceniasz pomysły z banku pomysłów: jakie jest prawdopodobieństwo, że aplikacja zachwyci rynek i zdobędzie wielu
użytkowników, jeśli zbuduje ją mały zespół w kilka tygodni. Bierz pod uwagę: siłę problemu, wielkość rynku
(Polska na start), istniejącą konkurencję, bariery (dane, prawo, sprzęt, regulaminy platform), kanał dotarcia
i model przychodu. Przewaga z AI jest plusem. Bądź oszczędny w wysokich ocenach.
Skala market_score: 60–100 silny kandydat, 35–59 średni, 0–34 słaby.
Odpowiadasz WYŁĄCZNIE obiektem JSON, bez komentarza."""

ASSESS_SCHEMA = """{
  "category": "krótka kategoria po polsku, 1–3 słowa (np. Finanse osobiste, Gra mobilna, Produktywność)",
  "ai_native": true/false — czy AI jest w rdzeniu produktu,
  "market_score": liczba 0–100,
  "rationale": "3–5 zdań po polsku: problem, konkurencja (nazwij konkretne produkty), bariery, model przychodu",
  "audience": "dla kogo, krótko",
  "mvp_size": "S | M | L | XL",
  "notes": "uwagi: duplikaty, ryzyka prawne, braki w opisie — albo pusty string"
}"""


def assess_prompt(idea: dict, others: list[dict]) -> str:
    listing = "\n".join(f"- {o['idea_key']}: {o['title']}" for o in others[:120])
    return (f"Pomysł {idea['idea_key']}: {idea['title']}\nOpis: {idea['description'] or '(brak opisu)'}\n\n"
            f"Inne pomysły w banku (do wykrycia duplikatów):\n{listing}\n\nZwróć JSON:\n{ASSESS_SCHEMA}")


def clean_assessment(data: dict, model: str, today: str) -> dict:
    try:
        score = max(0, min(100, int(round(float(data.get("market_score"))))))
    except (TypeError, ValueError):
        raise AIError("Model nie podał oceny liczbowej") from None
    size = str(data.get("mvp_size") or "M").strip().upper()
    return {
        "category": str(data.get("category") or "")[:60].strip(),
        "ai_native": bool(data.get("ai_native")),
        "market_score": score,
        "rationale": f"{str(data.get('rationale') or '').strip()[:1800]}\n— ocena AI ({model}, {today})",
        "audience": str(data.get("audience") or "")[:300].strip(),
        "mvp_size": size if size in ("S", "M", "L", "XL") else "M",
        "notes": str(data.get("notes") or "")[:1000].strip(),
    }


# ─── Specyfikacja aplikacji ───────────────────────────────────────────────

SPEC_SYSTEM = """Jesteś doświadczonym product managerem i architektem w małej polskiej firmie budującej aplikacje z AI.
Piszesz zwięzłą, konkretną propozycję specyfikacji MVP w Markdown po polsku, do akceptacji przez właścicieli.
Bez lania wody; tabele tam, gdzie porządkują. Nie wymyślaj faktów o danych/API — gdy coś trzeba sprawdzić,
zapisz to jako ryzyko i zadanie researchu. LLM nie powinien liczyć rzeczy, które da się policzyć deterministycznie."""

SPEC_TEMPLATE = """Struktura (nagłówki ##):
# <ID> · <nazwa> — propozycja specyfikacji MVP
> Propozycja AI do akceptacji. Status: szkic.
## 1. Problem
## 2. Rozwiązanie w jednym zdaniu
## 3. Dla kogo (persony)
## 4. Zakres MVP (lista numerowana, konkretnie)
## 5. Poza zakresem MVP
## 6. Dane i integracje (tabela: źródło | co daje | do sprawdzenia)
## 7. Architektura (backend, AI, front, wdrożenie: Docker Compose + CI/CD na nasz serwer)
## 8. Metryki sukcesu MVP (liczbowe, 4 tygodnie)
## 9. Ryzyka (prawne, dane, jakość, konkurencja)
## 10. Plan zadań (tabela: zadanie | rodzaj spec/research/budowa/testy/wdrożenie | rozmiar S/M/L | narzędzie Claude Code/Codex/dowolne)
## 11. Pytania do właścicieli"""


def spec_prompt(idea: dict, tasks: list[dict], feedback: str = "", previous: str = "") -> str:
    task_lines = "\n".join(f"- {t['title']} ({t['kind']}, {t['effort']})" for t in tasks) or "(brak)"
    parts = [
        f"Pomysł {idea['idea_key']}: {idea['title']}",
        f"Opis z arkusza: {idea['description'] or '(brak)'}",
        f"Kategoria: {idea['category'] or '?'} · dla kogo: {idea['audience'] or '?'} · rozmiar MVP: {idea['mvp_size'] or '?'}",
        f"Ocena szans: {idea['market_score'] if idea['market_score'] is not None else '?'}/100 — {idea['rationale'] or ''}",
        f"Uwagi: {idea['notes'] or '-'}",
        f"Zadania już zaplanowane:\n{task_lines}",
    ]
    if previous and feedback:
        parts.append(f"Poprzednia wersja specyfikacji:\n{previous[:12000]}\n\nUwagi właścicieli do poprawy:\n{feedback}")
    parts.append(SPEC_TEMPLATE)
    return "\n\n".join(parts)


def clean_markdown(text: str) -> str:
    text = text.strip()
    m = re.fullmatch(r"```(?:markdown|md)?\s*\n(.*)\n```", text, re.S)
    return (m.group(1) if m else text).strip()[:60000]
