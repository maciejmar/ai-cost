-- AIGateway-X — schemat bramki AI (proxy, limity, ledger kosztów)
-- Idempotentny: wykonywany przez usługę gateway przy każdym starcie,
-- więc działa także na istniejącej bazie (init.sql odpala się tylko raz).

CREATE EXTENSION IF NOT EXISTS "uuid-ossp";

-- ─── UŻYTKOWNICY ──────────────────────────────────────────────────────────

CREATE TABLE IF NOT EXISTS gw_users (
    id              UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    email           TEXT NOT NULL UNIQUE,
    password_hash   TEXT NOT NULL,
    role            TEXT NOT NULL DEFAULT 'user' CHECK (role IN ('admin', 'user')),
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- ─── KLUCZE UPSTREAM (zaszyfrowane Fernet) ────────────────────────────────

CREATE TABLE IF NOT EXISTS gw_provider_credentials (
    id                  UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    user_id             UUID NOT NULL REFERENCES gw_users(id) ON DELETE CASCADE,
    provider_name       TEXT NOT NULL,          -- klucz z sekcji providers w gateway/routing.yml
    encrypted_api_key   TEXT NOT NULL,
    key_hint            TEXT NOT NULL,          -- np. "sk-ant-…a1b2" do wyświetlania
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (user_id, provider_name)
);

-- Lista providerów żyje w routing.yml — walidacja w API, nie w CHECK
ALTER TABLE gw_provider_credentials DROP CONSTRAINT IF EXISTS gw_provider_credentials_provider_name_check;
-- subscription: abonament z limitem okna (pas 1); api: płatność za tokeny (pasy 2–3)
ALTER TABLE gw_provider_credentials
    ADD COLUMN IF NOT EXISTS billing TEXT NOT NULL DEFAULT 'api' CHECK (billing IN ('subscription', 'api'));

-- ─── KLUCZE DO RAPORTÓW ORGANIZACJI (osobne od kluczy inference) ───────────
CREATE TABLE IF NOT EXISTS gw_provider_usage_credentials (
    id                  UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    user_id             UUID NOT NULL REFERENCES gw_users(id) ON DELETE CASCADE,
    provider_name       TEXT NOT NULL CHECK (provider_name IN ('openai', 'anthropic')),
    display_name        TEXT NOT NULL,
    encrypted_api_key   TEXT NOT NULL,
    key_hint            TEXT NOT NULL,
    credit_grant_usd    NUMERIC(12, 2),
    cycle_start         DATE,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (user_id, provider_name)
);

-- ─── APLIKACJE (agenci korzystający z bramki) ─────────────────────────────

CREATE TABLE IF NOT EXISTS gw_applications (
    id                  UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    user_id             UUID NOT NULL REFERENCES gw_users(id) ON DELETE CASCADE,
    app_name            TEXT NOT NULL,          -- wartość nagłówka X-App-ID
    token_budget_limit  BIGINT,                 -- twardy limit tokenów na okres (NULL = brak)
    soft_limit_pct      INT NOT NULL DEFAULT 80 CHECK (soft_limit_pct BETWEEN 1 AND 100),
    budget_period       TEXT NOT NULL DEFAULT 'month' CHECK (budget_period IN ('day', 'week', 'month')),
    tpm_limit           INT,                    -- tokeny / minutę (NULL = brak)
    default_strategy    TEXT NOT NULL DEFAULT 'auto' CHECK (default_strategy IN ('auto', 'cheap', 'smart', 'fast')),
    active              BOOLEAN NOT NULL DEFAULT TRUE,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (user_id, app_name)
);

-- Klucze aplikacji: przechowujemy tylko SHA-256, pełny klucz widać raz przy tworzeniu
CREATE TABLE IF NOT EXISTS gw_app_keys (
    id              UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    app_id          UUID NOT NULL REFERENCES gw_applications(id) ON DELETE CASCADE,
    key_hash        TEXT NOT NULL UNIQUE,
    key_prefix      TEXT NOT NULL,
    revoked         BOOLEAN NOT NULL DEFAULT FALSE,
    last_used_at    TIMESTAMPTZ,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- ─── CENNIK ───────────────────────────────────────────────────────────────

CREATE TABLE IF NOT EXISTS gw_model_pricing (
    model                   TEXT PRIMARY KEY,
    provider_name           TEXT NOT NULL,
    input_per_mtok          NUMERIC(12, 4) NOT NULL,
    output_per_mtok         NUMERIC(12, 4) NOT NULL,
    cached_input_per_mtok   NUMERIC(12, 4) NOT NULL DEFAULT 0,
    cache_write_per_mtok    NUMERIC(12, 4) NOT NULL DEFAULT 0,
    updated_at              TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- Ceny USD / 1M tokenów (stan: 2026-10). Edytowalne w dashboardzie (admin).
INSERT INTO gw_model_pricing (model, provider_name, input_per_mtok, output_per_mtok, cached_input_per_mtok, cache_write_per_mtok) VALUES
    ('claude-opus-5-5',   'anthropic', 4.00,  20.00, 0.20,  5.00),
    ('claude-sonnet-5-5', 'anthropic', 2.00,  10.00, 0.20,  2.50),
    ('claude-haiku-5-5',  'anthropic', 0.10,   0.50, 0.01,  0.125),
    ('gpt-4.1',           'openai',    2.00,   8.00, 0.50,  0),
    ('gpt-4.1-mini',      'openai',    0.40,   1.60, 0.10,  0),
    ('gpt-4o',            'openai',    2.50,  10.00, 1.25,  0),
    ('gpt-4o-mini',       'openai',    0.15,   0.60, 0.075, 0),
    ('gpt-6-sol',         'openai',    2.00,  10.00, 0.20,  2.50),
    ('ollama-mistral',    'litellm',   0,      0,    0,     0),
    ('ollama-llama3-70b', 'litellm',   0,      0,    0,     0)
ON CONFLICT (model) DO NOTHING;

-- ─── LEDGER ───────────────────────────────────────────────────────────────

CREATE TABLE IF NOT EXISTS gw_token_logs (
    id                  BIGSERIAL PRIMARY KEY,
    app_id              UUID NOT NULL REFERENCES gw_applications(id) ON DELETE CASCADE,
    user_id             UUID NOT NULL REFERENCES gw_users(id) ON DELETE CASCADE,
    provider_name       TEXT NOT NULL,
    model_used          TEXT NOT NULL,
    requested_model     TEXT,
    strategy            TEXT,
    input_tokens        INT NOT NULL DEFAULT 0,     -- bez tokenów z cache
    output_tokens       INT NOT NULL DEFAULT 0,
    cached_tokens       INT NOT NULL DEFAULT 0,     -- odczyt z cache
    cache_write_tokens  INT NOT NULL DEFAULT 0,
    calculated_cost     NUMERIC(14, 8) NOT NULL DEFAULT 0,   -- USD
    latency_ms          INT,
    status              TEXT NOT NULL,              -- success | error
    fallback_count      INT NOT NULL DEFAULT 0,
    error               TEXT,
    timestamp           TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- Pas routingu: subscription | api | cheap | free (subscription i free mają koszt 0)
ALTER TABLE gw_token_logs ADD COLUMN IF NOT EXISTS lane TEXT;

CREATE INDEX IF NOT EXISTS idx_gw_logs_user_ts ON gw_token_logs(user_id, timestamp DESC);
CREATE INDEX IF NOT EXISTS idx_gw_logs_app_ts  ON gw_token_logs(app_id, timestamp DESC);

-- ─── OKNA LIMITÓW ─────────────────────────────────────────────────────────
-- Jeden wiersz na (użytkownik, provider). Łączy:
--   * klucz-subskrypcja: okno token_limit / window_seconds (np. 5M tokenów / 5h), od pierwszego użycia
--   * klucz API: token_limit (modele premium) i cheap_token_limit (tanie) na budget_period
--   * ostatni snapshot nagłówków rate-limit od providera (upstream_*)

CREATE TABLE IF NOT EXISTS gw_rate_limit_windows (
    id                          UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    user_id                     UUID NOT NULL REFERENCES gw_users(id) ON DELETE CASCADE,
    provider_name               TEXT NOT NULL,
    token_limit                 BIGINT,
    window_seconds              INT,
    current_token_count         BIGINT NOT NULL DEFAULT 0,
    window_reset_at             TIMESTAMPTZ,
    upstream_tokens_limit       BIGINT,
    upstream_tokens_remaining   BIGINT,
    upstream_tokens_reset_at    TIMESTAMPTZ,
    upstream_requests_limit     BIGINT,
    upstream_requests_remaining BIGINT,
    upstream_requests_reset_at  TIMESTAMPTZ,
    updated_at                  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (user_id, provider_name)
);

ALTER TABLE gw_rate_limit_windows
    ADD COLUMN IF NOT EXISTS budget_period TEXT NOT NULL DEFAULT 'month' CHECK (budget_period IN ('day', 'week', 'month'));
ALTER TABLE gw_rate_limit_windows ADD COLUMN IF NOT EXISTS cheap_token_limit BIGINT;
ALTER TABLE gw_rate_limit_windows ADD COLUMN IF NOT EXISTS cheap_token_count BIGINT NOT NULL DEFAULT 0;

-- Zużycie abonamentów (Claude Pro/Max, ChatGPT Plus/Business) raportowane przez kolektor
-- z komputerów użytkowników (gateway/app/collector/agx_usage.py). Ostatni odczyt na konto;
-- windows = [{id, label, window_seconds, used_percent, resets_at, tokens, cached_tokens}].
CREATE TABLE IF NOT EXISTS gw_subscription_usage (
    user_id     UUID NOT NULL REFERENCES gw_users(id) ON DELETE CASCADE,
    account_key TEXT NOT NULL,
    label       TEXT NOT NULL,
    product     TEXT NOT NULL CHECK (product IN ('claude', 'chatgpt')),
    plan        TEXT,
    source      TEXT NOT NULL,
    host        TEXT,
    windows     JSONB NOT NULL DEFAULT '[]',
    error       TEXT,
    observed_at TIMESTAMPTZ,                -- kiedy dostawca podał te liczby
    reported_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (user_id, account_key)
);
-- Fakty o koncie od dostawcy poza oknami (np. darmowe resety, osiągnięty limit), tylko liczby/flagi
ALTER TABLE gw_subscription_usage ADD COLUMN IF NOT EXISTS extras JSONB NOT NULL DEFAULT '{}';

-- Historia odczytów: jeden wiersz na odczyt dostawcy (idempotentnie po observed_at),
-- z niej liczymy potwierdzone resety i pulę dostępną po resecie. Retencja: 90 dni.
-- Rollback: DROP TABLE gw_subscription_snapshots; ALTER TABLE gw_subscription_usage DROP COLUMN extras;
CREATE TABLE IF NOT EXISTS gw_subscription_snapshots (
    user_id     UUID NOT NULL REFERENCES gw_users(id) ON DELETE CASCADE,
    account_key TEXT NOT NULL,
    observed_at TIMESTAMPTZ NOT NULL,
    source      TEXT NOT NULL,
    windows     JSONB NOT NULL DEFAULT '[]',
    extras      JSONB NOT NULL DEFAULT '{}',
    PRIMARY KEY (user_id, account_key, observed_at)
);

-- ─── Alerty o kończących się oknach limitów + kolejka zadań do wykorzystania puli ─────────────
-- Rollback: DROP TABLE gw_limit_alerts, gw_work_tasks, gw_notify_settings;

-- Ustawienia powiadomień per użytkownik. Token bota szyfrowany Fernetem (jak klucze upstream).
-- rules = {"short": {"leads_min": [60], "min_remaining": 40}, "week": {...}, "long": {...}}
CREATE TABLE IF NOT EXISTS gw_notify_settings (
    user_id            UUID PRIMARY KEY REFERENCES gw_users(id) ON DELETE CASCADE,
    enabled            BOOLEAN NOT NULL DEFAULT TRUE,
    telegram_token_enc TEXT,
    telegram_token_hint TEXT,
    telegram_chat_id   TEXT,
    telegram_bot       TEXT,                 -- @nazwa bota (z getMe)
    telegram_chat_name TEXT,
    rules              JSONB NOT NULL DEFAULT '{}',
    quiet_from         SMALLINT NOT NULL DEFAULT 23 CHECK (quiet_from BETWEEN 0 AND 23),  -- godz. Europe/Warsaw:
    quiet_to           SMALLINT NOT NULL DEFAULT 7  CHECK (quiet_to   BETWEEN 0 AND 23),  -- w tym czasie bez dźwięku
    updated_at         TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- Wysłane alerty: jeden na (konto, okno, cykl okna, próg czasowy) — idempotencja przy wielu workerach
CREATE TABLE IF NOT EXISTS gw_limit_alerts (
    user_id           UUID NOT NULL REFERENCES gw_users(id) ON DELETE CASCADE,
    account_key       TEXT NOT NULL,
    window_id         TEXT NOT NULL,
    cycle             TIMESTAMPTZ NOT NULL,         -- resets_at zaokrąglony do 15 min
    lead_min          INTEGER NOT NULL,
    remaining_percent REAL,
    resets_at         TIMESTAMPTZ,
    channel           TEXT NOT NULL DEFAULT 'telegram',
    status            TEXT NOT NULL DEFAULT 'sent' CHECK (status IN ('sent', 'failed')),
    error             TEXT,
    task_ids          UUID[] NOT NULL DEFAULT '{}',
    sent_at           TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (user_id, account_key, window_id, cycle, lead_min)
);

-- Kolejka zadań, którymi można wykorzystać kończącą się pulę (źródło: backlog pomysłów lub ręcznie)
CREATE TABLE IF NOT EXISTS gw_work_tasks (
    id          UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    user_id     UUID NOT NULL REFERENCES gw_users(id) ON DELETE CASCADE,
    title       TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    project     TEXT NOT NULL DEFAULT '',                -- aplikacja/pomysł, którego dotyczy
    kind        TEXT NOT NULL DEFAULT 'build' CHECK (kind IN ('spec', 'build', 'test', 'review', 'deploy', 'research')),
    effort      TEXT NOT NULL DEFAULT 'M' CHECK (effort IN ('S', 'M', 'L')),  -- S ≤ 1 h, M ≤ 1 dzień, L > 1 dzień
    fit         TEXT NOT NULL DEFAULT 'any' CHECK (fit IN ('claude', 'chatgpt', 'any')),
    priority    SMALLINT NOT NULL DEFAULT 50 CHECK (priority BETWEEN 0 AND 100),
    status      TEXT NOT NULL DEFAULT 'queued' CHECK (status IN ('queued', 'in_progress', 'blocked', 'done', 'dropped')),
    source      TEXT NOT NULL DEFAULT 'manual',
    source_ref  TEXT,                                    -- np. wiersz arkusza
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS gw_work_tasks_queue ON gw_work_tasks (user_id, status, priority DESC);

-- ─── Backlog pomysłów (Google Sheets) → dashboard App design ──────────────────────────────────
-- Rollback: DROP TABLE gw_app_ideas, gw_backlog_settings;
-- Źródłem prawdy jest arkusz; tu jest kopia do dashboardu i kolejki zadań (gw_work_tasks, source='sheet').

-- Połączenie z arkuszem: klucz konta serwisowego Google zaszyfrowany Fernetem (jak klucze upstream)
CREATE TABLE IF NOT EXISTS gw_backlog_settings (
    user_id        UUID PRIMARY KEY REFERENCES gw_users(id) ON DELETE CASCADE,
    sheet_id       TEXT NOT NULL,
    sa_email       TEXT NOT NULL,                 -- komu udostępnić arkusz (Edytor)
    sa_key_enc     TEXT NOT NULL,                 -- cały JSON konta serwisowego, zaszyfrowany
    ideas_tab      TEXT,                          -- nazwa karty z pomysłami (wykryta po nagłówku „Tytuł”)
    last_sync_at   TIMESTAMPTZ,
    last_error     TEXT,
    updated_at     TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- Pomysły z arkusza (+ kolumny oceny dopisane przez Claude'a: kategoria, AI, szansa rynkowa…)
CREATE TABLE IF NOT EXISTS gw_app_ideas (
    user_id        UUID NOT NULL REFERENCES gw_users(id) ON DELETE CASCADE,
    idea_key       TEXT NOT NULL,                 -- kolumna „ID” w arkuszu, np. APP-07
    row_no         INTEGER NOT NULL,              -- numer wiersza w arkuszu (do zapisu zwrotnego)
    title          TEXT NOT NULL,
    description    TEXT NOT NULL DEFAULT '',
    status         TEXT NOT NULL DEFAULT '',      -- „Status wykonania” (wolny tekst z arkusza)
    category       TEXT NOT NULL DEFAULT '',
    ai_native      BOOLEAN NOT NULL DEFAULT FALSE,
    market_score   SMALLINT CHECK (market_score BETWEEN 0 AND 100),
    rationale      TEXT NOT NULL DEFAULT '',
    audience       TEXT NOT NULL DEFAULT '',
    mvp_size       TEXT NOT NULL DEFAULT '',
    target_server  TEXT NOT NULL DEFAULT '',
    notes          TEXT NOT NULL DEFAULT '',
    synced_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (user_id, idea_key)
);

-- Specyfikacje aplikacji z backlogu (markdown) — propozycje Claude'a/AI albo wgrane przez użytkownika.
-- Akceptacja specyfikacji odblokowuje autonomiczne zadania budowy (etap 3). Treść tylko w bazie, nie w repo.
-- Rollback: DROP TABLE gw_app_specs;
CREATE TABLE IF NOT EXISTS gw_app_specs (
    user_id     UUID NOT NULL REFERENCES gw_users(id) ON DELETE CASCADE,
    idea_key    TEXT NOT NULL,
    markdown    TEXT NOT NULL,
    status      TEXT NOT NULL DEFAULT 'draft' CHECK (status IN ('draft', 'accepted', 'rejected')),
    source      TEXT NOT NULL DEFAULT 'user' CHECK (source IN ('claude', 'ai', 'user')),
    model       TEXT,                               -- model, który wygenerował (source = 'ai')
    feedback    TEXT NOT NULL DEFAULT '',           -- uwagi przy „do poprawy”
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (user_id, idea_key)
);

-- ─── Lokalny agent (Claude Code / Codex na komputerze użytkownika) ────────────────────────────
-- Rollback: DROP TABLE gw_worker_runs, gw_worker_settings;
-- mode: off — nie rusza; start — specyfikacje/research + małe (S) zadania budowy aplikacji z zaakceptowaną
-- specyfikacją; full — wszystko poza wdrożeniem. Wdrożenia zawsze robi człowiek.
CREATE TABLE IF NOT EXISTS gw_worker_settings (
    user_id       UUID PRIMARY KEY REFERENCES gw_users(id) ON DELETE CASCADE,
    mode          TEXT NOT NULL DEFAULT 'start' CHECK (mode IN ('off', 'start', 'full')),
    night_enabled BOOLEAN NOT NULL DEFAULT TRUE,
    night_from    SMALLINT NOT NULL DEFAULT 1 CHECK (night_from BETWEEN 0 AND 23),   -- godz. Europe/Warsaw
    night_to      SMALLINT NOT NULL DEFAULT 7 CHECK (night_to BETWEEN 0 AND 23),
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS gw_worker_runs (
    id          UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    user_id     UUID NOT NULL REFERENCES gw_users(id) ON DELETE CASCADE,
    task_id     UUID REFERENCES gw_work_tasks(id) ON DELETE SET NULL,
    task_key    TEXT,
    task_title  TEXT NOT NULL,
    idea_key    TEXT,
    account_key TEXT NOT NULL,
    product     TEXT NOT NULL,
    host        TEXT,
    reason      TEXT NOT NULL CHECK (reason IN ('window', 'night')),
    status      TEXT NOT NULL DEFAULT 'running'
                CHECK (status IN ('running', 'done', 'continue', 'blocked', 'failed', 'aborted')),
    branch      TEXT,
    commits     INT NOT NULL DEFAULT 0,
    files       INT NOT NULL DEFAULT 0,
    summary     TEXT NOT NULL DEFAULT '',
    started_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    deadline    TIMESTAMPTZ NOT NULL,
    finished_at TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS gw_worker_runs_recent ON gw_worker_runs (user_id, started_at DESC);

-- Zlecenia z dashboardu: konkretne zadanie dla agenta — „teraz” (najbliższe sprawdzenie, do 5 min)
-- albo „next” (pierwsza kończąca się pula / noc). account_key NULL = dowolne pasujące konto.
-- Rollback: DROP TABLE gw_worker_requests; przywróć CHECK reason IN ('window', 'night').
ALTER TABLE gw_worker_runs DROP CONSTRAINT IF EXISTS gw_worker_runs_reason_check;
ALTER TABLE gw_worker_runs ADD CONSTRAINT gw_worker_runs_reason_check CHECK (reason IN ('window', 'night', 'manual'));
CREATE TABLE IF NOT EXISTS gw_worker_requests (
    task_id     UUID PRIMARY KEY REFERENCES gw_work_tasks(id) ON DELETE CASCADE,
    user_id     UUID NOT NULL REFERENCES gw_users(id) ON DELETE CASCADE,
    account_key TEXT,
    run_when    TEXT NOT NULL CHECK (run_when IN ('now', 'next')),
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- Podgląd na żywo i rozmowa z agentem (włączane w ustawieniach agenta, domyślnie wyłączone):
-- przebieg sesji (wypowiedzi agenta, użyte narzędzia, skrócone wyniki) i wiadomości właściciela do agenta.
-- Kasowane po 7 dniach. Rollback: DROP TABLE gw_worker_events, gw_worker_messages;
-- ALTER TABLE gw_worker_settings DROP COLUMN live; ALTER TABLE gw_worker_runs DROP COLUMN live, DROP COLUMN phase,
-- DROP COLUMN stop_requested;
ALTER TABLE gw_worker_settings ADD COLUMN IF NOT EXISTS live BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE gw_worker_runs ADD COLUMN IF NOT EXISTS live BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE gw_worker_runs ADD COLUMN IF NOT EXISTS phase TEXT;            -- working / waiting (przy podglądzie)
ALTER TABLE gw_worker_runs ADD COLUMN IF NOT EXISTS stop_requested BOOLEAN NOT NULL DEFAULT FALSE;
CREATE TABLE IF NOT EXISTS gw_worker_events (
    id         BIGSERIAL PRIMARY KEY,
    run_id     UUID NOT NULL REFERENCES gw_worker_runs(id) ON DELETE CASCADE,
    kind       TEXT NOT NULL CHECK (kind IN ('assistant', 'tool', 'tool_result', 'user', 'status', 'error')),
    title      TEXT NOT NULL DEFAULT '',
    body       TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS gw_worker_events_run ON gw_worker_events (run_id, id);
CREATE TABLE IF NOT EXISTS gw_worker_messages (
    id           BIGSERIAL PRIMARY KEY,
    run_id       UUID NOT NULL REFERENCES gw_worker_runs(id) ON DELETE CASCADE,
    text         TEXT NOT NULL,
    interrupt    BOOLEAN NOT NULL DEFAULT FALSE,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    delivered_at TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS gw_worker_messages_run ON gw_worker_messages (run_id, id);

-- „Odśwież odczyt” z dashboardu: kolektor dostaje prośbę w odpowiedzi na raport i robi nowy odczyt
-- (Claude: minimalne `claude -p`, które zwraca stan limitów). Rollback: ALTER TABLE gw_subscription_usage
-- DROP COLUMN refresh_requested_at;
ALTER TABLE gw_subscription_usage ADD COLUMN IF NOT EXISTS refresh_requested_at TIMESTAMPTZ;

-- „Na początek” w kolejce zadań: przypięte zadanie agent i alerty biorą przed innymi (ostatnio przypięte
-- pierwsze), niezależnie od priorytetu z arkusza. Rollback: ALTER TABLE gw_work_tasks DROP COLUMN pinned_at;
ALTER TABLE gw_work_tasks ADD COLUMN IF NOT EXISTS pinned_at TIMESTAMPTZ;

-- Repozytoria aplikacji (kolumny w arkuszu): startowe — publiczne, agent klonuje je przy pierwszej sesji;
-- docelowe — ustawiane jako remote „origin”, push robi człowiek. Rollback: ALTER TABLE gw_app_ideas
-- DROP COLUMN source_repo, DROP COLUMN target_repo;
ALTER TABLE gw_app_ideas ADD COLUMN IF NOT EXISTS source_repo TEXT NOT NULL DEFAULT '';
ALTER TABLE gw_app_ideas ADD COLUMN IF NOT EXISTS target_repo TEXT NOT NULL DEFAULT '';
