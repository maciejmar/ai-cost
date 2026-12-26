# AIGateway-X

Bramka AI dla Company AI OS: jeden OpenAI-kompatybilny endpoint dla wszystkich agentów i aplikacji,
z routingiem modeli, fallbackiem, limitami tokenów i ledgerem kosztów per aplikacja.
Dashboard: [`../gateway-ui`](../gateway-ui) (Next.js).

```
agent ──(OpenAI SDK, base_url=bramka, Bearer agx_…, X-App-ID)──▶ gateway :8090
                                                                   │ routing.yml (tiery + fallback)
                                                                   ├─▶ api.anthropic.com  (tłumaczenie ⇄ OpenAI)
                                                                   ├─▶ api.openai.com     (1:1)
                                                                   └─▶ LiteLLM/Ollama GPU (1:1)
Postgres: użytkownicy, klucze (Fernet), aplikacje, cennik, gw_token_logs, okna limitów
Redis:    liczniki kwot aplikacji, TPM, okna subskrypcji, snapshot nagłówków rate-limit, cost:* (CostGate)
```

## Uruchomienie

```bash
make gateway-keys            # wklej GATEWAY_JWT_SECRET i GATEWAY_ENCRYPTION_KEY do .env.agents
make gateway                 # gateway :8090 + dashboard :3100 (profil `gateway`, startuje też z `agents`)
```

Pierwsze zarejestrowane konto zostaje adminem. Kolejne rejestracje działają tylko przy `GATEWAY_ALLOW_SIGNUP=true`.
Produkcja: https://ai-cost.webaby.io (serwer 187.126.17.17, vhost [`nginx/ai-cost.webaby.io.conf`](../nginx/ai-cost.webaby.io.conf)).
Wdrożenia robi GitHub Actions — patrz [`deploy/README.md`](../deploy/README.md).

## Użycie z agenta

```python
from openai import OpenAI

client = OpenAI(base_url="http://gateway:8090/v1", api_key="agx_…",
                default_headers={"X-App-ID": "Content-Agent-01"})
client.chat.completions.create(
    model="auto",                                  # albo model z katalogu, np. "claude-sonnet-5-5"
    messages=[{"role": "user", "content": "…"}],
    extra_headers={"X-Gateway-Strategy": "cheap"}, # cheap | smart | fast | auto (domyślna z aplikacji)
)
```

`BaseAgent.call_llm()` robi to automatycznie, gdy ustawione są `GATEWAY_URL` i `GATEWAY_APP_KEY`.
Nazwa aplikacji w bramce musi wtedy być równa `AGENT_NAME`. Stare nazwy modeli z LiteLLM
(`claude-sonnet-4` …) są mapowane przez `aliases` w `routing.yml`.

Nagłówki odpowiedzi: `X-Gateway-Model`, `X-Gateway-Provider`, `X-Gateway-Strategy`,
`X-Gateway-Complexity` (dla `auto`), `X-Gateway-Fallbacks`, `X-Gateway-Cost-USD` (bez streamingu),
`X-Gateway-Quota-Warning` (po przekroczeniu miękkiego progu).

## Jak to działa

| Mechanizm | Zachowanie |
|---|---|
| Kolejność źródeł | Zawsze: **subskrypcja** (klucz oznaczony w dashboardzie jako subskrypcja, do wyczerpania okna) → **klucze API** (modele premium do limitu tokenów premium, potem tanie do limitu tokenów tanich) → **darmowe** (darmowe tiery w chmurze, lokalna Ollama). Nagłówek odpowiedzi `X-Gateway-Lane`. |
| Dopasowanie do zadania | W każdym źródle model wybierany wg poziomu (`tier: smart/balanced/cheap` w `routing.yml`). Strategia (`X-Gateway-Strategy` albo `auto`) wyznacza kolejność poziomów. `auto` liczy heurystyczną złożoność promptu (długość, słowa kluczowe PL/EN, kod, tools) bez dodatkowego wywołania LLM. Proste zadanie na kluczu API idzie od razu do tanich modeli. |
| Dostawcy | Sekcja `providers` w `routing.yml` (protokół OpenAI albo Anthropic + `base_url`). Nowy dostawca = wpis tam + modele z `provider`, `class`, `tier`; klucz dodaje się w dashboardzie. |
| Fallback | 429 / 5xx / 401 / timeout → następny kandydat. 400/413/422 zwracane od razu (inny provider też by odrzucił). Provider bez klucza albo z wyczerpanym oknem jest pomijany. |
| Limity providera | Nagłówki `x-ratelimit-*` (OpenAI) i `anthropic-ratelimit-*` zapisywane per użytkownik. `remaining = 0` → provider pomijany do resetu. 429 bez nagłówków → 30 s kwarantanny. |
| Limity per źródło | Subskrypcja: okno, np. 5M tokenów / 5h, startuje przy pierwszym użyciu. Klucz API: osobne limity tokenów dla modeli premium i tanich na dzień/tydzień/miesiąc. Darmowe: tylko limity zgłaszane przez providera. |
| Kwoty aplikacji | Twardy limit tokenów na dzień/tydzień/miesiąc (429), miękki próg % (wymusza tier `soft_limit_strategy`) i TPM. |
| Ledger | Każde zapytanie (też błędy i przerwane strumienie) trafia do `gw_token_logs` z kosztem z `gw_model_pricing` (subskrypcja i darmowe modele: koszt 0) i pasem (`lane`). Wydatki zwiększają też liczniki `cost:daily:*` / `cost:monthly:*`, więc budżety `shared/cost_gate.py` je widzą. |

Uwagi do tłumaczenia Anthropic: modele 5.x odrzucają `temperature`/`top_p` (usuwane przez `drop_params`)
oraz wymuszone `tool_choice` (`required`/konkretne narzędzie → `auto`). Bloki `thinking` są pomijane.

## Abonamenty (Claude Pro/Max, ChatGPT Plus/Business)

Zakładka **Abonamenty** pokazuje, ile zostało w bieżących oknach limitów (5 h, tygodniowym
i modelowych): procent zużycia, reset (przewidywany albo potwierdzony), pulę dostępną po
potwierdzonym resecie i historię odczytów. Dostawcy podają tylko procenty — bramka nie
przelicza ich na tokeny. Ruch z claude.ai / chatgpt.com nie przechodzi przez bramkę, więc dane
wysyła kolektor z komputera użytkownika — `app/collector/agx_usage.py` (Python 3.9+, bez
zależności, do pobrania z dashboardu). Korzysta wyłącznie z oficjalnych narzędzi dostawców:

| Konto | Źródło | Automatyzacja |
|-------|--------|---------------|
| ChatGPT Plus/Business | `codex app-server` → `account/rateLimits/read` (Codex CLI albo codex z rozszerzenia ChatGPT w VS Code); każde konto to osobny `CODEX_HOME`. Zapasowo: ostatnie zdarzenie `token_count` z `<CODEX_HOME>/sessions` | pełna, co 5 min |
| Claude Pro/Max | status line Claude Code (`rate_limits.five_hour/seven_day`) — `agx_usage.py statusline` jako `statusLine` w `~/.claude/settings.json` | podczas pracy w Claude Code w terminalu; poza tym wpis ręczny w dashboardzie |

Kolektor uwierzytelnia się kluczem aplikacji (`usage-collector`) i wysyła tylko liczby
(`POST /api/subscriptions/report`); hasła, tokeny logowania i treści rozmów nie opuszczają
komputera. Bez sieci raporty czekają w `~/.agx-usage/outbox.jsonl`. Ostatni odczyt na konto
trafia do `gw_subscription_usage`, każdy odczyt do `gw_subscription_snapshots` (idempotentnie
po `observed_at`, retencja 90 dni). Reset jest *przewidywany*, gdy minął czas resetu bez nowego
odczytu, i *potwierdzony*, gdy następny odczyt pokazał spadek zużycia — wtedy znamy pulę po
resecie (może być niepełna). Endpointy: `GET /api/subscriptions`, `GET /api/subscriptions/{key}/history`,
`POST /api/subscriptions/{key}/manual`. Ograniczenia: limitów wiadomości czatu chatgpt.com OpenAI
nie udostępnia (nieznane); wielkość puli w tokenach i dostępność modeli po resecie — nieznane.
Rollback migracji: `DROP TABLE gw_subscription_snapshots; ALTER TABLE gw_subscription_usage DROP COLUMN extras;`.

## Alerty o kończących się oknach limitów (Telegram)

Gdy okno limitu abonamentu zaraz się zresetuje, a dużo puli zostało niewykorzystane, bramka wysyła
wiadomość na Telegram z propozycją do 3 zadań z kolejki (`/alerts` w dashboardzie).

- **Źródło danych** — ostatnie odczyty kolektora (`gw_subscription_usage`); alert tylko dla okna w stanie
  `active` (zużycie > 0, reset w przyszłości), nie na podstawie odczytu starszego niż całe okno.
- **Reguły** (edytowalne w UI) per klasa okna: `short` ≤ 6 h (domyślnie 60 min przed resetem, gdy zostało ≥ 40%),
  `week` ≤ 8 dni (24 h i 6 h, ≥ 30%), `long` (72 h, ≥ 50%). Cisza nocna 23–7 (Europe/Warsaw) = wiadomość bez dźwięku.
- **Idempotencja** — przed wysyłką wiersz w `gw_limit_alerts` na (konto, okno, cykl = reset zaokrąglony do 15 min, próg);
  pętla (`ALERTS_INTERVAL_S`, domyślnie 120 s, `0` = wyłączona) działa na jednej replice dzięki blokadzie w Redisie.
  Błąd wysyłki: 2 ponowienia w kolejnych przebiegach, potem wpis `failed` widoczny w historii.
- **Propozycje zadań** — `gw_work_tasks` (`/api/tasks`); dobór wg narzędzia (Claude Code / Codex / dowolne),
  priorytetu i czasu do resetu (≤ 2 h → tylko S, ≤ 24 h → S/M).
- **Telegram** — oficjalne Bot API. Token bota szyfrowany Fernetem, nigdy nie wraca z API ani nie trafia do logów
  (komunikaty błędów są z niego czyszczone). Łączenie czatu: `/start` do bota → „Wykryj czat” (`getUpdates`).
- Endpointy: `GET/PUT /api/notifications`, `PUT/DELETE /api/notifications/telegram`,
  `POST /api/notifications/telegram/detect`, `POST /api/notifications/test`, `GET /api/notifications/alerts`,
  `GET/POST /api/tasks`, `PATCH/DELETE /api/tasks/{id}`.
- Rollback: `DROP TABLE gw_limit_alerts, gw_work_tasks, gw_notify_settings;` + `ALERTS_INTERVAL_S=0`.

## Backlog pomysłów i dashboard App design (Google Sheets)

Zakładka **App design** pokazuje bank pomysłów z arkusza Google: ocenę szans rynkowych, kategorię,
znacznik „AI”, rozmiar MVP, serwer docelowy i zadania. Do wyboru są 3 palety (Neon Noir, Emerald Circuit, Ember Wine).

- **Połączenie:** konto serwisowe Google (Sheets API, bez ról w projekcie), a w UI link do arkusza i plik klucza JSON.
  Klucz jest szyfrowany Fernetem i nigdy nie wraca do przeglądarki. Arkusz trzeba udostępnić adresowi konta
  serwisowego jako Edytor.
- **Arkusz jest źródłem prawdy:**
  - bramka dopisuje brakujące kolumny (ID, Kategoria, AI, Szansa rynkowa (0–100), Uzasadnienie oceny, Dla kogo,
    Rozmiar MVP, Serwer docelowy, Uwagi). Kolumny są szukane po nagłówku, nie po pozycji;
  - nadaje stałe ID (`APP-07`, `T-012`) i zakłada kartę **Zadania**;
  - synchronizuje co `BACKLOG_SYNC_INTERVAL_S` (domyślnie 600 s, 0 = wyłączone).
- **Zadania z karty „Zadania”** trafiają do kolejki proponowanej w alertach (`gw_work_tasks`, `source='sheet'`).
  Zmiana statusu w AGX wraca do arkusza.
- **Import ocen:** `POST /api/backlog/import` (przycisk „Importuj oceny”) przyjmuje plik JSON z ocenami i rozbiciem
  na zadania. Import jest idempotentny i nie nadpisuje kolumn użytkownika (Tytuł, Opis, Status) ani wpisanego serwera.
  Opcjonalne pole `specs: [{idea, markdown}]` dodaje specyfikacje jako szkice. Zaakceptowanych nie nadpisuje.
- **Karta aplikacji** `/app-design/APP-xx` pokazuje specyfikację MVP sformatowaną z Markdown (`gw_app_specs`).
  - Specyfikację można zaakceptować, odesłać do poprawy z uwagami, edytować, wgrać jako plik .md albo wygenerować
    przez AI (`POST /api/backlog/ideas/{id}/spec/generate`, z uwzględnieniem uwag).
  - **Ocena AI** (`POST …/ideas/{id}/assess`, zbiorczo `POST /api/backlog/assess-missing`) wpisuje kolumny oceny
    do arkusza i bazy.
  - Wywołania AI idą routingiem bramki przez klucze API użytkownika, nigdy przez abonamenty. Koszt księgowany jest
    w aplikacji `agx-app-design`.
- **Treść pomysłów nie trafia do repozytorium.** Żyje tylko w arkuszu i w bazie.

## Agent lokalny (Claude Code / Codex na abonamencie)

`app/collector/agx_worker.py` działa na komputerze użytkownika, obok kolektora. Używa jego konfiguracji
(`~/.agx-usage/config.json`, klucz `agx_`).

- **Instalacja:** `python agx_worker.py install` zakłada zadanie harmonogramu `agx-worker` (co 5 min).
  `uninstall` je usuwa, `status` pokazuje ostatnie sesje.
- **Kiedy agent pracuje:**
  - okno 5 h kończy się z niewykorzystaną pulą — te same progi co alerty (domyślnie 60 min przed resetem, ≥40%);
  - albo trwają godziny nocne (domyślnie 1:00–7:00, nie startuje, gdy jakieś okno ma <10%).
- **Ustawienia:** dashboard → Alerty → Agent lokalny (`off` / `start` / `full`, godziny nocne).
- **Zlecenie konkretnego zadania:** Alerty → Kolejka zadań → „Zleć agentowi”. „Teraz na koncie X” — start przy
  najbliższym cyklu wykonawcy (do 5 min, sesja do 60 min, gdy konto ma choć 3% puli); „Przed najbliższym resetem” —
  zadanie ma pierwszeństwo w pierwszym kończącym się oknie albo w nocy. Zlecenie pomija tryb i wielkość zadania,
  ale nie zasady bezpieczeństwa (bez wdrożeń, budowa tylko z zaakceptowaną specyfikacją). Tabela `gw_worker_requests`.
  „Automatycznie — najmniej zużyte” wybiera konto, którego najbardziej wykorzystane okno (5 h albo tydzień) ma
  najniższy procent zużycia (`worker.used_percent`); procenty różnych planów nie są tokenami 1:1.
- **Podgląd na żywo i rozmowa** (opcja „Podgląd i rozmowa”, domyślnie wyłączona): zakładka **Agent** pokazuje
  przebieg sesji jak w terminalu — wypowiedzi agenta, polecenia, zmiany plików, skrócone wyniki — i pozwala pisać do
  agenta (też z telefonu). Wykonawca uruchamia CLI w trybie strumienia zdarzeń (`claude -p --output-format stream-json`,
  `codex exec --json`), co ~3 s dosyła zdarzenia (`POST /api/worker/runs/{id}/live`) i odbiera wiadomości. Po każdym
  kroku czeka na odpowiedź (pytanie agenta `STATUS: QUESTION` — 30 min, po zakończonym kroku — 10 min) i wznawia tę
  samą sesję (`claude --resume`, `codex exec resume`). „Przerwij i wyślij” przerywa bieżący krok; „Zakończ sesję”
  kończy z commitem. Wiadomość przedłuża sesję o 30 min (najwyżej 4 h od startu). Tabele `gw_worker_events`,
  `gw_worker_messages`, kasowane po 7 dniach; bez podglądu bramka dostaje tylko końcowe podsumowanie.
- **Przebieg sesji:**
  1. Bramka rezerwuje zadanie (`POST /api/worker/claim`; status „w toku”, także w arkuszu).
  2. Wykonawca uruchamia oficjalne CLI:
     - Claude: `claude -p --permission-mode dontAsk` z listą dozwolonych narzędzi, bez `git push`, SSH, Dockera,
       curl;
     - ChatGPT: `codex exec -s workspace-write`, `CODEX_HOME` konta.
  3. Każda aplikacja ma lokalne repo `~/Documents/AGX/apps/APP-xx`, gałąź `agx/APP-xx`, `SPEC.md` z dashboardu,
     `NOTES.md` jako pamięć między sesjami. Commity robi wykonawca.
  4. Raport (`POST /api/worker/runs/{id}/finish`) zawiera tylko status, liczbę commitów i plików oraz krótkie
     podsumowanie. Idzie na Telegram, a zadanie zmienia status w kolejce i arkuszu.
- **Zakres pracy:**
  - budowa tylko według zaakceptowanej specyfikacji;
  - `start` = specyfikacje/research + zadania budowy S;
  - wdrożeń agent nie robi nigdy.
- **Logi agenta** zostają lokalnie w `~/.agx-usage/worker/logs`.

## Testy

```bash
cd gateway && python -m pytest -q                      # testy jednostkowe (routing, nagłówki, tłumaczenie, koszty)

# e2e: Postgres + Redis + atrapa OpenAI/Anthropic, klient = oficjalny SDK openai
uvicorn tests.fake_upstream:app --port 9999 &
OPENAI_BASE_URL=http://localhost:9999/openai/v1 ANTHROPIC_BASE_URL=http://localhost:9999/anthropic/v1 \
  DATABASE_URL=… REDIS_URL=… GATEWAY_JWT_SECRET=… GATEWAY_ENCRYPTION_KEY=… GATEWAY_COOKIE_SECURE=false \
  uvicorn app.main:app --port 8090 &
pip install openai && python tests/e2e.py http://localhost:8090
```

Cennik w `database/gateway.sql` to stan na 2026-10. Zmiany robi admin w dashboardzie (zakładka Cennik).
