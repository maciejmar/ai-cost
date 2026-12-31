// Cienki klient REST — sesja w ciasteczku httpOnly ustawianym przez bramkę

export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
  ) {
    super(message);
  }
}

export async function api<T = unknown>(path: string, init: RequestInit & { json?: unknown } = {}): Promise<T> {
  const { json, headers, ...rest } = init;
  const res = await fetch(path, {
    credentials: "same-origin",
    ...rest,
    headers: { ...(json !== undefined ? { "Content-Type": "application/json" } : {}), ...headers },
    body: json !== undefined ? JSON.stringify(json) : rest.body,
  });
  if (res.status === 204) return undefined as T;
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    const detail = data?.detail;
    const message =
      typeof detail === "string"
        ? detail
        : Array.isArray(detail)
          ? detail.map((d: { loc?: string[]; msg: string }) => `${d.loc?.slice(-1)[0] ?? ""}: ${d.msg}`).join(", ")
          : (data?.error?.message ?? res.statusText);
    throw new ApiError(res.status, message);
  }
  return data as T;
}

export type User = { id: string; email: string; role: "admin" | "user" };

export type Billing = "subscription" | "api";
export type Lane = "subscription" | "api" | "cheap" | "free";

export type Window = {
  provider: string;
  label: string;
  free_only: boolean;
  billing: Billing | null;
  subscription: { token_limit: number | null; window_seconds: number | null; used: number; resets_at: string | null };
  budget: {
    period: "day" | "week" | "month";
    resets_at: string;
    api_limit: number | null;
    api_used: number;
    cheap_limit: number | null;
    cheap_used: number;
  };
  upstream: {
    tokens_limit: number | null;
    tokens_remaining: number | null;
    tokens_reset_at: string | null;
    requests_limit: number | null;
    requests_remaining: number | null;
    requests_reset_at: string | null;
  };
};

export type Totals = { cost_usd: number; tokens: number; requests: number };

export type Overview = {
  usd_pln: number;
  today: Totals;
  month: Totals;
  windows: Window[];
  recent: {
    timestamp: string;
    app_name: string;
    provider_name: string;
    model_used: string;
    strategy: string;
    lane: Lane | null;
    input_tokens: number;
    output_tokens: number;
    cached_tokens: number;
    calculated_cost: number;
    latency_ms: number;
    status: string;
    fallback_count: number;
  }[];
};

export type App = {
  id: string;
  app_name: string;
  token_budget_limit: number | null;
  soft_limit_pct: number;
  budget_period: "day" | "week" | "month";
  tpm_limit: number | null;
  default_strategy: "auto" | "cheap" | "smart" | "fast";
  active: boolean;
  usage?: { used: number; limit: number | null; soft_limit: number | null; resets_at: string; tpm_used: number };
  keys?: { id: string; prefix: string; revoked: boolean; last_used_at: string | null; created_at: string }[];
};

export type CostRow = { bucket: string; app_name: string; cost_usd: number; tokens: number; requests: number };
export type CostReport = {
  usd_pln: number;
  granularity: string;
  rows: CostRow[];
  by_model: {
    model: string;
    provider: string;
    cost_usd: number;
    input_tokens: number;
    output_tokens: number;
    cached_tokens: number;
    requests: number;
  }[];
};

export type Price = {
  model: string;
  provider_name: string;
  input_per_mtok: number;
  output_per_mtok: number;
  cached_input_per_mtok: number;
  cache_write_per_mtok: number;
  updated_at: string;
};

export type Routing = {
  lanes: Lane[];
  strategies: Record<string, string[]>;
  providers: Record<
    string,
    { label: string; protocol: string; env_credential: boolean; billing: Billing | null; default_billing: Billing }
  >;
  models: Record<string, { provider: string; class: "premium" | "cheap" | "free"; tier: string; lane: Lane }>;
  auto: { smart_threshold: number; balanced_threshold: number };
};

export type SubscriptionWindow = {
  id: string;
  label: string;
  window_seconds: number | null;
  used_percent: number | null;
  state: "unknown" | "idle" | "active" | "reset_predicted";
  remaining_percent: number | null;
  resets_at: string | null;
  renewed: boolean;
  /** Okna wielodniowe po minięciu resetu: kolejny termin wg stałego harmonogramu (szacunek). */
  next_reset_estimate?: string | null;
  /** Lokalny licznik pracy w Claude Code / Codex — nie saldo abonamentu. */
  tokens: number | null;
  cached_tokens: number | null;
  last_reset: SubscriptionReset | null;
};

export type SubscriptionReset = {
  window_id: string;
  at: string;
  confirmed_at: string;
  used_before_percent: number;
  remaining_after_percent: number;
};

export type SubscriptionHistory = {
  points: { observed_at: string; source: string; windows: { id: string; label: string; used_percent: number | null }[] }[];
  resets: SubscriptionReset[];
};

export type Subscription = {
  key: string;
  label: string;
  product: "claude" | "chatgpt";
  plan: string | null;
  source: string;
  host: string | null;
  refresh_pending?: boolean;
  error: string | null;
  observed_at: string | null;
  reported_at: string;
  age_seconds: number | null;
  stale: boolean;
  extras: {
    usage_allowed?: boolean;
    limit_reached?: string;
    reset_credits_available?: number;
    credits_balance?: string;
    credits_unlimited?: boolean;
  };
  windows: SubscriptionWindow[];
};

export type SubscriptionUsageCredential = {
  provider_name: "openai" | "anthropic";
  display_name: string;
  key_hint: string;
  credit_grant_usd: number | null;
  cycle_start: string | null;
  created_at: string;
};

export type SubscriptionUsageReport = {
  provider: "openai" | "anthropic";
  account: string;
  status: "ok" | "error";
  message?: string;
  period_start: string;
  period_end: string;
  period_source: string;
  tokens?: number;
  credit_usage_tokens?: number;
  requests?: number;
  cost_usd?: number;
  credit_usage_usd?: number;
  credit_grant_usd: number | null;
  credit_remaining_estimate_usd?: number | null;
  cost_basis?: string;
  billing_url: string;
};

export type SubscriptionUsageReports = {
  period_days: number;
  fetched_at: string;
  reports: SubscriptionUsageReport[];
  balance_note: string;
};

// ─── Alerty o kończących się oknach limitów ──────────────────────────────

export type WindowClass = "short" | "week" | "long";
export type AlertRule = { enabled?: boolean; leads_min: number[]; min_remaining: number };

export type NotifySettings = {
  enabled: boolean;
  telegram: { token_hint: string | null; bot: string | null; chat_connected: boolean; chat_name: string | null };
  rules: Record<WindowClass, AlertRule>;
  default_rules: Record<WindowClass, AlertRule>;
  quiet_from: number;
  quiet_to: number;
};

export type SentAlert = {
  account_key: string;
  account_label: string | null;
  window_id: string;
  lead_min: number;
  remaining_percent: number | null;
  resets_at: string | null;
  sent_at: string;
  status: "sent" | "failed";
  error: string | null;
};

export type TaskKind = "spec" | "build" | "test" | "review" | "deploy" | "research";
export type TaskEffort = "S" | "M" | "L";
export type TaskFit = "claude" | "chatgpt" | "any";
export type TaskStatus = "queued" | "in_progress" | "blocked" | "done" | "dropped";

export type WorkTask = {
  id: string;
  title: string;
  description: string;
  project: string;
  kind: TaskKind;
  effort: TaskEffort;
  fit: TaskFit;
  priority: number;
  status: TaskStatus;
  source: string;
  source_ref: string | null;
  pinned_at: string | null;
  created_at: string;
  updated_at: string;
};

// ─── Backlog pomysłów (Google Sheets) — dashboard App design ──────────────
export type BacklogSource = {
  sheet_id: string;
  sheet_url: string;
  sa_email: string;
  ideas_tab: string | null;
  last_sync_at: string | null;
  last_error: string | null;
};
export type IdeaTask = {
  id: string;
  key: string;
  title: string;
  description: string;
  kind: TaskKind;
  effort: TaskEffort;
  fit: TaskFit;
  priority: number;
  status: TaskStatus;
  updated_at: string;
};
export type AppIdea = {
  idea_key: string;
  row_no: number;
  title: string;
  description: string;
  status: string;
  category: string;
  ai_native: boolean;
  market_score: number | null;
  rationale: string;
  audience: string;
  mvp_size: string;
  target_server: string;
  source_repo: string;
  target_repo: string;
  notes: string;
  synced_at: string;
  tasks: IdeaTask[];
  spec_status: SpecStatus | null;
};
export type SpecStatus = "draft" | "accepted" | "rejected";
export type AppSpec = {
  markdown: string;
  status: SpecStatus;
  source: "claude" | "ai" | "user";
  model: string | null;
  feedback: string;
  updated_at: string;
};
export type SpecJob = { state: "running"; started_at: string } | { state: "error"; error: string };
export type IdeaCard = {
  idea: Omit<AppIdea, "tasks" | "spec_status">;
  tasks: IdeaTask[];
  spec: AppSpec | null;
  spec_job: SpecJob | null;
  source: BacklogSource | null;
};
export type Assessment = Pick<AppIdea, "category" | "ai_native" | "market_score" | "rationale" | "audience" | "mvp_size" | "notes">;
export type AssessBatch = { assessed: string[]; errors: string[]; remaining: number };
export type Backlog = { source: BacklogSource | null; ideas: AppIdea[] };
export type ImportResult = {
  matched: number;
  unmatched: string[];
  tasks_added: number;
  tasks_skipped: number;
  specs: number;
  ideas: number;
  tasks: number;
};

// ─── Lokalny agent (Claude Code / Codex na komputerze) ────────────────────
export type WorkerMode = "off" | "start" | "full";
export type WorkerSettings = { mode: WorkerMode; night_enabled: boolean; night_from: number; night_to: number; live: boolean };
export type WorkerRequest = { task_id: string; account_key: string | null; when: "now" | "next"; created_at: string };
export type WorkerRunStatus = "running" | "done" | "continue" | "blocked" | "failed" | "aborted";
export type WorkerRun = {
  id: string;
  task_key: string | null;
  task_title: string;
  idea_key: string | null;
  account_key: string;
  product: string;
  host: string | null;
  reason: "window" | "night" | "manual";
  status: WorkerRunStatus;
  branch: string | null;
  commits: number;
  files: number;
  summary: string;
  started_at: string;
  deadline: string;
  finished_at: string | null;
  live: boolean;
  phase: "working" | "waiting" | null;
};
export type WorkerEvent = {
  id: number;
  kind: "assistant" | "tool" | "tool_result" | "user" | "status" | "error";
  title: string;
  body: string;
  at: string;
};
export type WorkerPending = { id: number; text: string; interrupt: boolean; at: string };
export type WorkerRunDetail = {
  run: WorkerRun & { stop_requested: boolean };
  events: WorkerEvent[];
  pending: WorkerPending[];
};
