"use client";

import { Download } from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import { PageHeader } from "@/components/stat";
import { ResetTimeline } from "@/components/reset-timeline";
import { SubscriptionCard } from "@/components/subscription-card";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { api, type Subscription } from "@/lib/api";

export default function SubscriptionsPage() {
  const [subs, setSubs] = useState<Subscription[] | null>(null);
  const [origin, setOrigin] = useState("https://ai-cost.webaby.io");

  const load = useCallback(() => api<Subscription[]>("/api/subscriptions").then(setSubs), []);
  useEffect(() => {
    setOrigin(window.location.origin);
    load();
    const id = setInterval(load, 30_000);
    return () => clearInterval(id);
  }, [load]);

  async function remove(s: Subscription) {
    if (!confirm(`Usunąć ${s.label} z dashboardu? Kolektor doda je ponownie przy następnym raporcie.`)) return;
    await api(`/api/subscriptions/${s.key}`, { method: "DELETE" });
    load();
  }

  const config = JSON.stringify(
    {
      gateway_url: origin,
      api_key: "agx_… (klucz aplikacji usage-collector)",
      app_id: "usage-collector",
      accounts: [
        { key: "claude-pro", label: "Anthropic Pro", type: "claude", home: "~/.claude" },
        { key: "chatgpt-plus", label: "ChatGPT Plus", type: "codex", home: "~/.codex" },
        { key: "chatgpt-business", label: "ChatGPT Business", type: "codex", home: "~/.codex-business" },
      ],
    },
    null,
    2,
  );

  return (
    <>
      <PageHeader
        title="Abonamenty"
        description="Ile zostało w bieżących oknach limitów Claude i ChatGPT. Dane wysyła kolektor z Twojego komputera; odświeżane co 30 s."
      />

      {subs === null ? (
        <p className="text-sm text-muted-foreground">Ładowanie…</p>
      ) : subs.length === 0 ? (
        <p className="mb-6 text-sm text-muted-foreground">Brak raportów. Podłącz komputer według instrukcji poniżej.</p>
      ) : (
        <>
        <ResetTimeline subs={subs} />
        <div className="mb-6 grid gap-3 xl:grid-cols-2">
          {subs.map((s) => (
            <SubscriptionCard key={s.key} s={s} onDelete={() => remove(s)} onSaved={load} />
          ))}
        </div>
        </>
      )}

      <Card>
        <CardHeader>
          <CardTitle>Podłącz komputer</CardTitle>
          <CardDescription>
            Ruch z claude.ai i chatgpt.com nie przechodzi przez bramkę. Kolektor pyta oficjalne narzędzia dostawców (Codex,
            Claude Code) o liczniki limitów i wysyła tu tylko procenty i czasy resetu. Hasła, tokeny logowania i treści rozmów
            zostają na komputerze.
          </CardDescription>
        </CardHeader>
        <CardContent className="flex flex-col gap-4 text-sm">
          <Step n={1} title="Klucz dla kolektora">
            W zakładce „Aplikacje i klucze” utwórz aplikację <Code>usage-collector</Code> i wygeneruj dla niej klucz.
          </Step>
          <Step n={2} title="Pobierz kolektor (Python 3.9+, bez zależności)">
            <a href="/api/subscriptions/collector.py" className="inline-flex items-center gap-1 text-primary hover:underline" download>
              <Download className="h-4 w-4" /> agx_usage.py
            </a>{" "}
            — zapisz np. w <Code>C:\Users\…\.agx-usage\agx_usage.py</Code>.
          </Step>
          <Step n={3} title="Konfiguracja: ~/.agx-usage/config.json">
            Każde konto ChatGPT to osobny katalog Codex. Kolektor co 5 minut pyta oficjalny <Code>codex app-server</Code> o
            limity konta — bez otwierania Codex. Działa z Codex CLI (<Code>npm install -g @openai/codex</Code>) albo z
            rozszerzeniem ChatGPT w VS Code. Drugie konto zaloguj w PowerShell:{" "}
            <Code>New-Item -ItemType Directory -Force $HOME\.codex-business; $env:CODEX_HOME=&quot;$HOME\.codex-business&quot;; codex login --device-auth</Code>
            <Pre>{config}</Pre>
          </Step>
          <Step n={4} title="Claude: status line w Claude Code albo wpis ręczny">
            Anthropic udostępnia limity konta tylko w Claude Code, przez status line — odczyt pojawia się podczas pracy w Claude
            Code w terminalu (rozszerzenie VS Code go nie uruchamia). Dodaj do <Code>~/.claude/settings.json</Code>:
            <Pre>{`"statusLine": { "type": "command", "command": "python C:/Users/…/.agx-usage/agx_usage.py statusline" }`}</Pre>
            Między sesjami przepisz stan z claude.ai → Ustawienia → Użycie ikoną ołówka na karcie.
          </Step>
          <Step n={5} title="Wysyłaj co 5 minut">
            Sprawdź podgląd: <Code>python agx_usage.py show</Code>. Potem w Harmonogramie zadań Windows:
            <Pre>{`schtasks /Create /SC MINUTE /MO 5 /TN agx-usage /TR "pythonw C:\\Users\\…\\.agx-usage\\agx_usage.py push"`}</Pre>
            albo na Linux/macOS w cronie: <Code>*/5 * * * * python3 ~/.agx-usage/agx_usage.py push</Code>
          </Step>
          <p className="text-xs text-muted-foreground">
            Bez sieci kolektor odkłada raporty do <Code>~/.agx-usage/outbox.jsonl</Code> i wysyła je przy następnym
            uruchomieniu. Historia odczytów jest przechowywana 90 dni.
          </p>
        </CardContent>
      </Card>
    </>
  );
}

function Step({ n, title, children }: { n: number; title: string; children: React.ReactNode }) {
  return (
    <div className="flex gap-3">
      <span className="flex h-6 w-6 shrink-0 items-center justify-center rounded-full bg-muted text-xs font-medium">{n}</span>
      <div className="min-w-0 flex-1">
        <div className="font-medium">{title}</div>
        <div className="text-muted-foreground">{children}</div>
      </div>
    </div>
  );
}

function Code({ children }: { children: React.ReactNode }) {
  return <code className="break-all rounded-sm bg-muted px-1 py-0.5 font-mono text-xs text-foreground">{children}</code>;
}

function Pre({ children }: { children: React.ReactNode }) {
  return <pre className="mt-2 overflow-x-auto rounded-md bg-muted p-3 font-mono text-xs text-foreground">{children}</pre>;
}
