"use client";

import { AlertTriangle, History, Loader2, PencilLine, RefreshCw, Trash2 } from "lucide-react";
import { useEffect, useState } from "react";
import { useNow } from "@/components/session";
import { TokenRing } from "@/components/token-ring";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Field, Input } from "@/components/ui/input";
import { api, type Subscription, type SubscriptionHistory, type SubscriptionWindow } from "@/lib/api";
import { clock, compact, duration } from "@/lib/format";

const SOURCE_LABEL: Record<string, string> = {
  "codex-app-server": "Codex (oficjalny odczyt konta)",
  "codex-logs": "ostatnia sesja Codex",
  "claude-code-statusline": "Claude Code (status line)",
  manual: "wpis ręczny",
  none: "brak odczytu",
};

const PRODUCT_NOTE: Record<Subscription["product"], string> = {
  claude: "Limit wspólny dla claude.ai, aplikacji Claude i Claude Code. Anthropic podaje tylko procenty — bez wielkości puli w tokenach.",
  chatgpt:
    "Limity Codex w planie ChatGPT, podawane w procentach — bez wielkości puli w tokenach. Limitów wiadomości w czacie chatgpt.com OpenAI nigdzie nie udostępnia (nieznane).",
};

const TOOL: Record<Subscription["product"], string> = { claude: "Claude Code", chatgpt: "Codex" };

export function SubscriptionCard({
  s,
  onDelete,
  onSaved,
}: {
  s: Subscription;
  onDelete?: () => void;
  onSaved?: () => void;
}) {
  const now = useNow(30_000);
  const [panel, setPanel] = useState<"none" | "manual" | "history">("none");
  const observedAgo = s.observed_at ? Math.max((now - new Date(s.observed_at).getTime()) / 1000, 0) : null;
  const hasReading = s.windows.some((w) => w.used_percent != null);
  // Wszystkie okna po czasie resetu albo nieużywane → wiek odczytu nie zmienia stanu
  const stale = s.stale && !s.windows.every((w) => w.state === "reset_predicted" || w.state === "idle");
  const x = s.extras ?? {};
  const [asked, setAsked] = useState(false);
  const refreshing = asked || !!s.refresh_pending;
  async function refresh() {
    setAsked(true);
    try {
      await api(`/api/subscriptions/${s.key}/refresh`, { method: "POST" });
      onSaved?.();
    } catch {
      setAsked(false);
    }
  }
  useEffect(() => { if (!s.refresh_pending) setAsked(false); }, [s.observed_at, s.refresh_pending]);

  return (
    <Card>
      <CardHeader>
        <CardTitle className="flex flex-wrap items-center gap-2">
          {s.label}
          {s.plan && <Badge tone="primary">{s.plan}</Badge>}
          {x.limit_reached && (
            <Badge tone="critical">
              <AlertTriangle className="h-3 w-3" /> limit osiągnięty
            </Badge>
          )}
          {x.usage_allowed === false && !x.limit_reached && (
            <Badge tone="critical">
              <AlertTriangle className="h-3 w-3" /> użycie zablokowane
            </Badge>
          )}
          {hasReading && stale && (
            <Badge tone="warning">
              <AlertTriangle className="h-3 w-3" /> nieaktualny odczyt
            </Badge>
          )}
          <span className="ml-auto flex gap-1">
            {s.source !== "manual" && (
              <Button variant="ghost" size="icon" aria-label="Odśwież odczyt" disabled={refreshing}
                title={refreshing ? "Odczyt zlecony — kolektor zrobi go w ciągu 5 min" : "Odśwież odczyt teraz (kolektor na komputerze, do 5 min)"}
                onClick={refresh}>
                {refreshing ? <Loader2 className="h-4 w-4 animate-spin" /> : <RefreshCw className="h-4 w-4" />}
              </Button>
            )}
            <Button variant="ghost" size="icon" aria-label="Historia" title="Historia odczytów" onClick={() => setPanel(panel === "history" ? "none" : "history")}>
              <History className="h-4 w-4" />
            </Button>
            <Button variant="ghost" size="icon" aria-label="Wpisz ręcznie" title="Wpisz stan ręcznie" onClick={() => setPanel(panel === "manual" ? "none" : "manual")}>
              <PencilLine className="h-4 w-4" />
            </Button>
            {onDelete && (
              <Button variant="ghost" size="icon" aria-label={`Usuń ${s.label}`} onClick={onDelete}>
                <Trash2 className="h-4 w-4" />
              </Button>
            )}
          </span>
        </CardTitle>
        <CardDescription>
          Źródło: {SOURCE_LABEL[s.source] ?? s.source}
          {s.host && s.host !== "dashboard" && ` · ${s.host}`}
          {observedAgo != null && s.observed_at && ` · odczyt ${clock(s.observed_at)} (${duration(observedAgo)} temu)`}
        </CardDescription>
      </CardHeader>
      <CardContent className="flex flex-col gap-4">
        <div className="grid grid-cols-2 gap-2 sm:gap-4">
          {s.windows.map((w) => (
            <WindowView key={w.id} w={w} tool={TOOL[s.product]} />
          ))}
        </div>
        {(x.reset_credits_available != null || x.credits_balance != null || x.credits_unlimited) && (
          <p className="text-xs text-muted-foreground">
            {x.reset_credits_available != null && (
              <>
                Darmowe pełne resety limitu do wykorzystania:{" "}
                <span className="tabular font-medium text-foreground">{x.reset_credits_available}</span>
              </>
            )}
            {x.credits_unlimited && " · kredyty: bez limitu"}
            {x.credits_balance != null && (
              <>
                {" "}
                · saldo kredytów: <span className="tabular font-medium text-foreground">{x.credits_balance}</span>
              </>
            )}
          </p>
        )}
        {s.source === "claude-code-statusline" && (
          <p className={stale ? "text-xs text-warning" : "text-xs text-muted-foreground"}>
            Stan limitów podaje tylko Claude Code (terminal albo zapytanie kolektora). Gdy pracujesz w Claude Code — także
            w VS Code — kolektor co 15 min sam robi minimalne zapytanie (Haiku, ułamek puli) i odświeża odczyt.
            Przy pracy tylko w claude.ai kliknij <RefreshCw className="inline h-3 w-3" /> (odczyt w ciągu 5 min) albo wpisz
            stan ręcznie (ołówek).
            {refreshing && <span className="block font-medium text-foreground">Odczyt zlecony — pojawi się w ciągu 5 min.</span>}
          </p>
        )}
        {hasReading && stale && s.source !== "claude-code-statusline" && (
          <p className="text-xs text-warning">
            {s.source === "manual"
              ? "Wpis ręczny sprzed ponad 30 min — zużycie od tego czasu nie jest widoczne."
              : `Odczyt sprzed ponad 30 min. Sprawdź, czy kolektor działa (zadanie agx-usage) i czy ${TOOL[s.product]} jest zalogowany.`}
          </p>
        )}
        {s.error && <p className="text-xs text-destructive">{s.error}</p>}
        {panel === "manual" && (
          <ManualForm
            s={s}
            onDone={() => {
              setPanel("none");
              onSaved?.();
            }}
          />
        )}
        {panel === "history" && <HistoryView subKey={s.key} />}
        <p className="text-xs text-muted-foreground">{PRODUCT_NOTE[s.product]}</p>
      </CardContent>
    </Card>
  );
}

function WindowView({ w, tool }: { w: SubscriptionWindow; tool: string }) {
  const known = w.used_percent != null;
  return (
    <div className="flex flex-col items-center gap-1 text-center text-[11px]">
      <TokenRing
        title={`Okno: ${w.label}`}
        used={w.used_percent}
        limit={known ? 100 : null}
        resetAt={w.state === "active" ? w.resets_at : null}
        unit="%"
        caption={known ? `zostało ${Math.round(w.remaining_percent!)}%` : undefined}
        emptyHint={w.tokens ? "% nieznany — narzędzie nie podało tego okna" : "nieznane — brak odczytu"}
        hideReset={w.state !== "active"}
      />
      {w.state === "active" && w.resets_at && (
        <span className="text-muted-foreground">
          reset przewidywany: <span className="tabular text-foreground">{clock(w.resets_at)}</span>
        </span>
      )}
      {w.state === "idle" && (
        <span className="text-good">pełna pula — okno startuje przy pierwszym użyciu</span>
      )}
      {w.state === "reset_predicted" && (
        <span className="text-good">czas resetu minął — pula odnowiona (przewidywane, czeka na odczyt)</span>
      )}
      {w.last_reset && (
        <span className="text-muted-foreground">
          potwierdzony reset {clock(w.last_reset.at)} · po nim dostępne{" "}
          <span className="tabular font-medium text-foreground">{Math.round(w.last_reset.remaining_after_percent)}%</span>
        </span>
      )}
      {w.tokens != null && w.state === "unknown" && w.tokens > 0 && (
        <span className="text-muted-foreground" title="Tokeny z lokalnych sesji na tym komputerze (terminal i VS Code) w oknie kroczącym. Nie przeliczamy ich na procent puli — Anthropic nie podaje jej wielkości.">
          w ostatnich {w.label}: <span className="tabular font-medium text-foreground">{compact(w.tokens)}</span> tok. lokalnie
          {w.cached_tokens ? ` (+${compact(w.cached_tokens)} z cache)` : ""}
        </span>
      )}
      {w.tokens != null && w.state === "active" && (
        <span className="text-muted-foreground" title="Tokeny policzone z lokalnych sesji na tym komputerze. To nie jest saldo abonamentu.">
          lokalny licznik {tool}: <span className="tabular">{compact(w.tokens)}</span> tok.
          {w.cached_tokens ? ` (+${compact(w.cached_tokens)} z cache)` : ""}
        </span>
      )}
    </div>
  );
}

function toLocalInput(isoTime: string | null) {
  if (!isoTime) return "";
  const d = new Date(isoTime);
  return new Date(d.getTime() - d.getTimezoneOffset() * 60_000).toISOString().slice(0, 16);
}

function ManualForm({ s, onDone }: { s: Subscription; onDone: () => void }) {
  const [values, setValues] = useState(() =>
    Object.fromEntries(
      s.windows.map((w) => [w.id, { used: w.used_percent != null ? String(w.used_percent) : "", reset: toLocalInput(w.resets_at) }]),
    ),
  );
  const [error, setError] = useState<string | null>(null);

  async function save(e: React.FormEvent) {
    e.preventDefault();
    const windows = s.windows
      .filter((w) => values[w.id]?.used !== "")
      .map((w) => ({
        id: w.id,
        label: w.label,
        window_seconds: w.window_seconds,
        used_percent: Number(values[w.id].used),
        resets_at: values[w.id].reset ? new Date(values[w.id].reset).toISOString() : null,
      }));
    if (windows.length === 0) return setError("Wpisz procent zużycia przynajmniej jednego okna.");
    try {
      await api(`/api/subscriptions/${s.key}/manual`, {
        method: "POST",
        json: { label: s.label, product: s.product, plan: s.plan, windows },
      });
      onDone();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Nie udało się zapisać");
    }
  }

  return (
    <form onSubmit={save} className="flex flex-col gap-3 rounded-md border border-border p-3">
      <p className="text-xs text-muted-foreground">
        Przepisz stan z {s.product === "claude" ? "claude.ai → Ustawienia → Użycie" : "ChatGPT → Ustawienia → Codex / Użycie"}.
        Wpis zostanie oznaczony jako ręczny; nowszy odczyt kolektora go zastąpi.
      </p>
      {s.windows.map((w) => (
        <div key={w.id} className="grid grid-cols-2 gap-2">
          <Field label={`${w.label}: zużyte %`}>
            <Input
              type="number"
              min={0}
              max={100}
              step="0.1"
              inputMode="decimal"
              value={values[w.id]?.used ?? ""}
              onChange={(e) => setValues({ ...values, [w.id]: { ...values[w.id], used: e.target.value } })}
            />
          </Field>
          <Field label="reset (czas lokalny)">
            <Input
              type="datetime-local"
              value={values[w.id]?.reset ?? ""}
              onChange={(e) => setValues({ ...values, [w.id]: { ...values[w.id], reset: e.target.value } })}
            />
          </Field>
        </div>
      ))}
      {error && <p className="text-xs text-destructive">{error}</p>}
      <Button type="submit" size="sm" className="self-start">
        Zapisz odczyt
      </Button>
    </form>
  );
}

function HistoryView({ subKey }: { subKey: string }) {
  const [data, setData] = useState<SubscriptionHistory | null>(null);
  const [hours, setHours] = useState(48);

  useEffect(() => {
    let live = true;
    api<SubscriptionHistory>(`/api/subscriptions/${subKey}/history?hours=${hours}`).then((d) => live && setData(d));
    return () => {
      live = false;
    };
  }, [subKey, hours]);

  if (data === null) return <p className="text-xs text-muted-foreground">Ładowanie historii…</p>;

  const ids = Array.from(new Map(data.points.flatMap((p) => p.windows.map((w) => [w.id, w.label] as const))).entries());

  return (
    <div className="flex flex-col gap-3 rounded-md border border-border p-3 text-xs">
      <div className="flex items-center gap-2">
        <span className="font-medium">Historia odczytów</span>
        {[48, 168].map((h) => (
          <button
            key={h}
            className={h === hours ? "font-medium text-foreground" : "text-muted-foreground hover:text-foreground"}
            onClick={() => {
              setHours(h);
              setData(null);
            }}
          >
            {h === 48 ? "48 h" : "7 dni"}
          </button>
        ))}
      </div>
      {data.points.length === 0 ? (
        <p className="text-muted-foreground">Brak odczytów w tym okresie.</p>
      ) : (
        ids.map(([id, label]) => (
          <div key={id} className="flex flex-col gap-1">
            <span className="text-muted-foreground">{label} — zużycie %</span>
            <div className="flex h-10 items-end gap-px" role="img" aria-label={`Historia zużycia okna ${label}`}>
              {data.points.map((p) => {
                const v = p.windows.find((w) => w.id === id)?.used_percent;
                return (
                  <div
                    key={p.observed_at}
                    className="min-w-[2px] flex-1 rounded-t-sm bg-[var(--series-1)]"
                    style={{ height: `${Math.max(v ?? 0, 2)}%`, opacity: v == null ? 0.25 : 1 }}
                    title={`${clock(p.observed_at)}: ${v == null ? "brak" : `${v}%`}`}
                  />
                );
              })}
            </div>
          </div>
        ))
      )}
      {data.resets.length > 0 && (
        <ul className="flex flex-col gap-0.5 text-muted-foreground">
          {data.resets
            .slice()
            .reverse()
            .map((r) => (
              <li key={`${r.window_id}-${r.at}`}>
                Reset potwierdzony {clock(r.at)} ({ids.find(([id]) => id === r.window_id)?.[1] ?? r.window_id}): z{" "}
                {Math.round(r.used_before_percent)}% → dostępne {Math.round(r.remaining_after_percent)}%
              </li>
            ))}
        </ul>
      )}
    </div>
  );
}
