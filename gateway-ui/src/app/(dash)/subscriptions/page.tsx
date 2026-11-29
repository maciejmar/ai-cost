"use client";

import { useCallback, useEffect, useState } from "react";
import { ExternalLink, Lock, RefreshCw, Trash2 } from "lucide-react";
import { PageHeader } from "@/components/stat";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Field, Input } from "@/components/ui/input";
import { api } from "@/lib/api";
import { int, money } from "@/lib/format";

type Provider = "openai" | "anthropic";
type UsageCredential = {
  provider_name: Provider;
  display_name: string;
  key_hint: string;
  credit_grant_usd: number | null;
  cycle_start: string | null;
  created_at: string;
};
type UsageReport = {
  provider: Provider;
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
type Reports = { reports: UsageReport[]; balance_note: string; fetched_at: string };

const ACCOUNT_META: Record<Provider, { title: string; hint: string }> = {
  openai: { title: "OpenAI Business — API credits", hint: "Klucz raportowy organizacji API; nie służy do wysyłania zapytań modelowych." },
  anthropic: { title: "Anthropic Console — usage", hint: "Raport Usage and Cost Analytics organizacji Claude Console; uprawnione do kredytów API produkty są rozliczane osobno." },
};

export default function SubscriptionsPage() {
  const [credentials, setCredentials] = useState<UsageCredential[]>([]);
  const [reports, setReports] = useState<Reports | null>(null);
  const [loading, setLoading] = useState(false);
  const [message, setMessage] = useState<string | null>(null);

  const loadCredentials = useCallback(async () => {
    setCredentials(await api<UsageCredential[]>("/api/subscription-usage/credentials"));
  }, []);

  const refreshReports = useCallback(async () => {
    setLoading(true);
    try {
      setReports(await api<Reports>("/api/subscription-usage/reports?days=30"));
      setMessage(null);
    } catch (err) {
      setMessage((err as Error).message);
    } finally {
      setLoading(false);
    }
  }, []);

  const reloadAll = useCallback(async () => {
    await loadCredentials();
    await refreshReports();
  }, [loadCredentials, refreshReports]);

  useEffect(() => {
    loadCredentials().catch((err) => setMessage((err as Error).message));
    refreshReports();
  }, [loadCredentials, refreshReports]);

  const reportByProvider = new Map((reports?.reports ?? []).map((report) => [report.provider, report]));

  return (
    <>
      <PageHeader title="Zużycie aplikacji i abonamentów" description="Osobne liczniki ruchu AIGateway-X oraz kosztów API raportowanych przez organizacje OpenAI i Anthropic." />
      <div className="mb-4 rounded-lg border border-border bg-muted/30 p-4 text-sm text-muted-foreground">
        <p><strong className="text-foreground">Tokeny aplikacji:</strong> zakładka Koszty obejmuje żądania przechodzące przez AIGateway-X. Ruch wysłany bezpośrednio do dostawcy nie pojawi się w tym liczniku.</p>
        <ul className="mt-2 list-inside list-disc space-y-1">
          <li><strong className="text-foreground">OpenAI Business:</strong> utwórz osobny <a className="underline" href="https://platform.openai.com/settings/organization/admin-keys" target="_blank" rel="noreferrer">Admin API key</a> dla połączonej organizacji. To nie jest klucz do zapytań modelowych.</li>
          <li><strong className="text-foreground">Anthropic:</strong> użyj klucza raportowego organizacji Claude Console; <a className="underline" href="https://platform.claude.com/docs/en/manage-claude/admin-api-keys#create-a-key-for-a-claude-console-organization" target="_blank" rel="noreferrer">instrukcja utworzenia</a>.</li>
          <li>OpenAI Business pokazuje połączoną organizację API, nie czat Business. Anthropic pokazuje produkty raportowane dla Console; szacunek puli pomija interaktywne Claude Code i Claude apps. Użycie przez API-key z Claude Agent SDK lub <code>claude -p</code> może być rozliczane z połączonej organizacji.</li>
          <li>Wpisz pulę i datę początku bieżącego cyklu z Billing, aby zobaczyć szacowane saldo. Raporty użycia/kosztu nie zawierają bieżącego salda dostawcy.</li>
          <li><strong className="text-foreground">ChatGPT Plus:</strong> pełne zużycie konta sprawdzisz w Settings → Usage; oficjalny interfejs nie udostępnia go temu dashboardowi.</li>
        </ul>
      </div>

      <div className="mb-4 grid gap-3 lg:grid-cols-2">
        <Card>
          <CardHeader>
            <CardTitle>ChatGPT Plus</CardTitle>
            <CardDescription>Pełnego zużycia konta Plus nie da się pobrać do AIGateway-X przez udokumentowany endpoint. Połączenie OAuth do kierowania ruchu przez bramkę nie jest jeszcze wdrożone.</CardDescription>
          </CardHeader>
          <CardContent className="flex flex-wrap items-center justify-between gap-3">
            <p className="text-sm text-muted-foreground">Pełne użycie i limity aplikacji sprawdzisz w ChatGPT.</p>
            <a className="inline-flex h-9 items-center justify-center gap-2 rounded-md border border-border bg-surface px-4 text-sm font-medium hover:bg-muted" href="https://chatgpt.com/settings/usage" target="_blank" rel="noreferrer">Settings → Usage <ExternalLink className="h-4 w-4" /></a>
          </CardContent>
        </Card>
        <Card>
          <CardHeader>
            <CardTitle>Tokeny aplikacji przez AIGateway-X</CardTitle>
            <CardDescription>Pokazuje ruch wszystkich aplikacji, które kierują żądania przez bramkę.</CardDescription>
          </CardHeader>
          <CardContent><a className="inline-flex h-9 items-center justify-center gap-2 rounded-md border border-border bg-surface px-4 text-sm font-medium hover:bg-muted" href="/costs">Otwórz raport aplikacji</a></CardContent>
        </Card>
      </div>

      <div className="mb-4 flex items-center justify-between gap-3">
        <div className="text-sm text-muted-foreground">Raport organizacji API: ostatnie 30 dni lub od skonfigurowanego początku cyklu.</div>
        <Button variant="outline" onClick={refreshReports} disabled={loading}><RefreshCw className={`mr-2 h-4 w-4 ${loading ? "animate-spin" : ""}`} /> Odśwież</Button>
      </div>

      <div className="grid gap-3 lg:grid-cols-2">
        {(["openai", "anthropic"] as const).map((provider) => (
          <UsageAccountCard key={provider} provider={provider} credential={credentials.find((entry) => entry.provider_name === provider)} report={reportByProvider.get(provider)} onSaved={reloadAll} onDeleted={reloadAll} onMessage={setMessage} />
        ))}
      </div>
      {message && <p className="mt-4 text-sm text-destructive">{message}</p>}
      {reports && <p className="mt-4 text-xs text-muted-foreground">Raport pobrano: {new Date(reports.fetched_at).toLocaleString("pl-PL")}. {reports.balance_note}</p>}
    </>
  );
}

function UsageAccountCard({
  provider,
  credential,
  report,
  onSaved,
  onDeleted,
  onMessage,
}: {
  provider: Provider;
  credential?: UsageCredential;
  report?: UsageReport;
  onSaved: () => Promise<void>;
  onDeleted: () => Promise<void>;
  onMessage: (message: string | null) => void;
}) {
  const [apiKey, setApiKey] = useState("");
  const [grant, setGrant] = useState(credential?.credit_grant_usd?.toString() ?? "");
  const [cycleStart, setCycleStart] = useState(credential?.cycle_start ?? "");
  const [displayName, setDisplayName] = useState(credential?.display_name ?? ACCOUNT_META[provider].title);
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    setGrant(credential?.credit_grant_usd?.toString() ?? "");
    setCycleStart(credential?.cycle_start ?? "");
    setDisplayName(credential?.display_name ?? ACCOUNT_META[provider].title);
  }, [credential, provider]);

  async function save(e: React.FormEvent) {
    e.preventDefault();
    setSaving(true);
    try {
      await api(`/api/subscription-usage/credentials/${provider}`, {
        method: "PUT",
        json: { api_key: apiKey || null, display_name: displayName, credit_grant_usd: grant ? Number(grant) : null, cycle_start: cycleStart || null },
      });
      setApiKey("");
      onMessage(null);
      await onSaved();
    } catch (err) {
      onMessage((err as Error).message);
    } finally {
      setSaving(false);
    }
  }

  async function remove() {
    if (!confirm(`Usunąć klucz raportowy ${ACCOUNT_META[provider].title}?`)) return;
    try {
      await api(`/api/subscription-usage/credentials/${provider}`, { method: "DELETE" });
      await onDeleted();
    } catch (err) {
      onMessage((err as Error).message);
    }
  }

  return (
    <Card>
      <CardHeader>
        <CardTitle className="flex items-center gap-2">
          {ACCOUNT_META[provider].title}
          {credential ? <Badge tone="good"><Lock className="h-3 w-3" /> {credential.key_hint}</Badge> : <Badge tone="warning">brak klucza raportowego</Badge>}
        </CardTitle>
        <CardDescription>{ACCOUNT_META[provider].hint} Raport obejmuje użycie całej organizacji raportowane przez dostawcę, także spoza AIGateway-X.{provider === "anthropic" ? " Miesięczne kredyty API są dla Max, Ultra lub Team po połączeniu organizacji; Pro się nie kwalifikuje." : ""}</CardDescription>
      </CardHeader>
      <CardContent className="flex flex-col gap-5">
        {report?.status === "ok" ? (
          <div className="grid grid-cols-2 gap-3 rounded-md border border-border p-3 text-sm">
            <Metric label="Tokeny organizacji" value={int(report.tokens ?? 0)} />
            <Metric label="Tokeny w puli API" value={int(report.credit_usage_tokens ?? report.tokens ?? 0)} />
            <Metric label="Zapytania API" value={int(report.requests ?? 0)} />
            <Metric label="Koszt organizacji" value={money(report.cost_usd ?? 0, "USD", 1)} />
            <Metric label="Zużycie puli API" value={money(report.credit_usage_usd ?? report.cost_usd ?? 0, "USD", 1)} />
            <Metric label="Szacowane saldo" value={report.credit_remaining_estimate_usd == null ? "—" : money(report.credit_remaining_estimate_usd, "USD", 1)} />
            <p className="col-span-2 text-xs text-muted-foreground">Okres: {new Date(report.period_start).toLocaleDateString("pl-PL")} – {new Date(report.period_end).toLocaleDateString("pl-PL")} ({report.period_source === "configured_cycle_start" ? "ustawiony cykl" : "ostatnie 30 dni"}). {report.cost_basis}. Szacunek, nie saldo odczytane z Billing.</p>
            <a className="col-span-2 inline-flex items-center gap-1 text-xs underline" href={report.billing_url} target="_blank" rel="noreferrer">Sprawdź faktyczne saldo w Billing <ExternalLink className="h-3 w-3" /></a>
          </div>
        ) : report?.status === "error" ? (
          <p className="rounded-md border border-destructive/40 p-3 text-sm text-destructive">Raport niedostępny: {report.message}</p>
        ) : (
          <p className="rounded-md border border-border p-3 text-sm text-muted-foreground">Po dodaniu klucza i odświeżeniu pojawią się raporty użycia organizacji API.</p>
        )}
        <form onSubmit={save} className="flex flex-col gap-3">
          <Field label="Nazwa konta"><Input required maxLength={80} value={displayName} onChange={(e) => setDisplayName(e.target.value)} /></Field>
          <Field label={credential ? "Zastąp klucz raportowy" : "Klucz raportowy Usage/Admin API"} hint="Użyj klucza z dostępem tylko do raportów, jeśli dostawca go oferuje. Wartość jest szyfrowana w bazie i nie trafia do zapytań modeli.">
            <Input type="password" autoComplete="off" required={!credential} minLength={apiKey ? 10 : undefined} value={apiKey} onChange={(e) => setApiKey(e.target.value)} placeholder={credential ? "Pozostaw puste, aby zachować klucz" : "Klucz raportowy organizacji"} />
          </Field>
          <div className="grid grid-cols-2 gap-3">
            <Field label="Pula kredytów USD" hint="Opcjonalnie; przepisz z Billing"><Input type="number" min="0" step="0.01" value={grant} onChange={(e) => setGrant(e.target.value)} placeholder="np. 100" /></Field>
            <Field label="Początek cyklu" hint="Puste = ostatnie 30 dni"><Input type="date" value={cycleStart} onChange={(e) => setCycleStart(e.target.value)} /></Field>
          </div>
          <div className="flex gap-2">
            <Button type="submit" disabled={saving}>{saving ? "Zapisywanie…" : "Zapisz klucz raportowy"}</Button>
            {credential && <Button type="button" variant="ghost" size="icon" aria-label="Usuń klucz raportowy" onClick={remove}><Trash2 className="h-4 w-4" /></Button>}
          </div>
        </form>
      </CardContent>
    </Card>
  );
}

function Metric({ label, value }: { label: string; value: string }) {
  return <div><div className="text-xs text-muted-foreground">{label}</div><div className="mt-1 font-medium tabular-nums">{value}</div></div>;
}
