"use client";

import { Lock, Trash2 } from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import { PageHeader } from "@/components/stat";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Field, Input, Select } from "@/components/ui/input";
import { api, type Billing, type Overview, type Routing } from "@/lib/api";
import { PERIOD_LABEL } from "@/lib/format";

type Credential = { provider_name: string; key_hint: string; billing: Billing; created_at: string };

const WINDOW_PRESETS = [
  { label: "1 godzina", seconds: 3600 },
  { label: "3 godziny", seconds: 10800 },
  { label: "5 godzin", seconds: 18000 },
  { label: "24 godziny", seconds: 86400 },
  { label: "7 dni", seconds: 604800 },
];

export default function ProvidersPage() {
  const [creds, setCreds] = useState<Credential[]>([]);
  const [windows, setWindows] = useState<Overview["windows"]>([]);
  const [routing, setRouting] = useState<Routing | null>(null);

  const load = useCallback(async () => {
    setCreds(await api<Credential[]>("/api/credentials"));
    setWindows((await api<Overview>("/api/stats/overview")).windows);
    setRouting(await api<Routing>("/api/routing"));
  }, []);
  useEffect(() => {
    load();
  }, [load]);

  if (!routing) return <p className="text-sm text-muted-foreground">Ładowanie…</p>;

  return (
    <>
      <PageHeader
        title="Providerzy i limity"
        description="Kolejność routingu: subskrypcja → klucze API (premium, potem tanie modele) → darmowe. Klucze są szyfrowane w bazie (Fernet)."
      />
      <div className="grid gap-3 lg:grid-cols-2">
        {Object.entries(routing.providers).map(([name, p]) => (
          <ProviderSettings
            key={name}
            provider={name}
            label={p.label}
            envCredential={p.env_credential}
            defaultBilling={p.default_billing}
            models={Object.entries(routing.models).filter(([, m]) => m.provider === name)}
            credential={creds.find((c) => c.provider_name === name)}
            window={windows.find((w) => w.provider === name)}
            onChange={load}
          />
        ))}
      </div>
    </>
  );
}

function ProviderSettings({
  provider,
  label,
  envCredential,
  defaultBilling,
  models,
  credential,
  window: w,
  onChange,
}: {
  provider: string;
  label: string;
  envCredential: boolean;
  defaultBilling: Billing;
  models: [string, Routing["models"][string]][];
  credential?: Credential;
  window?: Overview["windows"][number];
  onChange: () => void;
}) {
  const [key, setKey] = useState("");
  const [billing, setBilling] = useState<Billing>(defaultBilling);
  const [limit, setLimit] = useState<string>("");
  const [seconds, setSeconds] = useState<number>(18000);
  const [period, setPeriod] = useState<"day" | "week" | "month">("month");
  const [cheapLimit, setCheapLimit] = useState<string>("");
  const [msg, setMsg] = useState<string | null>(null);

  const onlyFree = models.length > 0 && models.every(([, m]) => m.class === "free");
  const hasCheap = models.some(([, m]) => m.class === "cheap");

  useEffect(() => {
    if (credential) setBilling(credential.billing);
  }, [credential]);

  useEffect(() => {
    setLimit(w?.subscription.token_limit?.toString() ?? "");
    if (w?.subscription.window_seconds) setSeconds(w.subscription.window_seconds);
    if (w?.budget.period) setPeriod(w.budget.period);
    setCheapLimit(w?.budget.cheap_limit?.toString() ?? "");
  }, [w]);

  async function saveKey(e: React.FormEvent) {
    e.preventDefault();
    try {
      await api(`/api/credentials/${provider}`, { method: "PUT", json: { api_key: key, billing } });
      setKey("");
      setMsg("Klucz zapisany.");
      onChange();
    } catch (err) {
      setMsg((err as Error).message);
    }
  }

  async function changeBilling(next: Billing) {
    setBilling(next);
    if (!credential) return;
    await api(`/api/credentials/${provider}`, { method: "PATCH", json: { billing: next } });
    setMsg(next === "subscription" ? "Klucz traktowany jako subskrypcja — idzie pierwszy." : "Klucz traktowany jako płatny za tokeny.");
    onChange();
  }

  async function removeKey() {
    if (!confirm(`Usunąć klucz ${label}?`)) return;
    await api(`/api/credentials/${provider}`, { method: "DELETE" });
    onChange();
  }

  async function saveLimits(e: React.FormEvent) {
    e.preventDefault();
    const n = (v: string) => (v ? Number(v) : null);
    // Wysyłamy wszystkie pola, żeby zmiana jednego trybu nie kasowała ustawień drugiego
    await api(`/api/windows/${provider}`, {
      method: "PUT",
      json: {
        token_limit: n(limit),
        window_seconds: billing === "subscription" ? (limit ? seconds : null) : (w?.subscription.window_seconds ?? null),
        budget_period: period,
        cheap_token_limit: n(cheapLimit),
      },
    });
    setMsg("Limity zapisane.");
    onChange();
  }

  return (
    <Card>
      <CardHeader>
        <CardTitle className="flex flex-wrap items-center gap-2">
          {label}
          {envCredential ? (
            <Badge>klucz z konfiguracji serwera</Badge>
          ) : credential ? (
            <Badge tone="good">
              <Lock className="h-3 w-3" /> {credential.key_hint}
            </Badge>
          ) : (
            <Badge tone="warning">brak klucza</Badge>
          )}
          {credential && !onlyFree && (
            <Badge tone="primary">{credential.billing === "subscription" ? "subskrypcja" : "klucz API"}</Badge>
          )}
        </CardTitle>
        <CardDescription>{models.map(([name]) => name).join(", ")}</CardDescription>
      </CardHeader>
      <CardContent className="flex flex-col gap-5">
        {!envCredential && (
          <form onSubmit={saveKey} className="flex flex-wrap items-end gap-2">
            <div className="min-w-48 flex-1">
              <Field label={credential ? "Zastąp klucz API" : "Klucz API"}>
                <Input
                  type="password"
                  autoComplete="off"
                  required
                  minLength={10}
                  value={key}
                  onChange={(e) => setKey(e.target.value)}
                  placeholder={provider === "anthropic" ? "sk-ant-…" : "klucz…"}
                />
              </Field>
            </div>
            {!onlyFree && (
              <Field label="Rozliczenie">
                <Select value={billing} onChange={(e) => changeBilling(e.target.value as Billing)}>
                  <option value="api">Płatny za tokeny</option>
                  <option value="subscription">Subskrypcja</option>
                </Select>
              </Field>
            )}
            <Button type="submit">Zapisz</Button>
            {credential && (
              <Button type="button" variant="ghost" size="icon" aria-label="Usuń klucz" onClick={removeKey}>
                <Trash2 className="h-4 w-4" />
              </Button>
            )}
          </form>
        )}

        {onlyFree ? (
          <p className="text-xs text-muted-foreground">
            Darmowe modele — ostatni krok routingu. Bramka pomija je tylko wtedy, gdy provider zwróci limit (429).
          </p>
        ) : billing === "subscription" ? (
          <form onSubmit={saveLimits} className="grid grid-cols-[1fr_1fr_auto] items-end gap-2">
            <Field label="Tokeny w oknie subskrypcji" hint="Po wyczerpaniu → klucze API">
              <Input type="number" min={1} value={limit} onChange={(e) => setLimit(e.target.value)} placeholder="5000000" />
            </Field>
            <Field label="Długość okna">
              <Select value={seconds} onChange={(e) => setSeconds(Number(e.target.value))}>
                {WINDOW_PRESETS.map((p) => (
                  <option key={p.seconds} value={p.seconds}>
                    {p.label}
                  </option>
                ))}
              </Select>
            </Field>
            <Button type="submit" variant="outline">
              Zapisz
            </Button>
          </form>
        ) : (
          <form onSubmit={saveLimits} className="grid grid-cols-2 items-end gap-2 sm:grid-cols-[1fr_1fr_1fr_auto]">
            <Field label="Tokeny premium" hint="Po wyczerpaniu → tanie">
              <Input type="number" min={1} value={limit} onChange={(e) => setLimit(e.target.value)} placeholder="bez limitu" />
            </Field>
            {hasCheap && (
              <Field label="Tokeny tanich modeli" hint="Po wyczerpaniu → darmowe">
                <Input type="number" min={1} value={cheapLimit} onChange={(e) => setCheapLimit(e.target.value)} placeholder="bez limitu" />
              </Field>
            )}
            <Field label="Na okres">
              <Select value={period} onChange={(e) => setPeriod(e.target.value as typeof period)}>
                {Object.entries(PERIOD_LABEL).map(([value, text]) => (
                  <option key={value} value={value}>
                    {text}
                  </option>
                ))}
              </Select>
            </Field>
            <Button type="submit" variant="outline">
              Zapisz
            </Button>
          </form>
        )}
        {msg && <p className="text-xs text-muted-foreground">{msg}</p>}
      </CardContent>
    </Card>
  );
}
