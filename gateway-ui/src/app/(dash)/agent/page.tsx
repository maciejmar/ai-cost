"use client";

import { Bot, ChevronRight, MessagesSquare } from "lucide-react";
import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { PhaseBadge, RUN_STATUS, TOOL } from "@/components/agent-chat";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { LiveField } from "@/components/worker-card";
import { api, type WorkerRun, type WorkerSettings } from "@/lib/api";
import { clock } from "@/lib/format";

/** Sesje lokalnego agenta: trwające na górze, z wejściem w podgląd na żywo i rozmowę. */
export default function AgentPage() {
  const [runs, setRuns] = useState<WorkerRun[] | null>(null);
  const [settings, setSettings] = useState<WorkerSettings | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      const [r, s] = await Promise.all([
        api<{ runs: WorkerRun[] }>("/api/worker/runs"),
        api<WorkerSettings>("/api/worker/settings"),
      ]);
      setRuns(r.runs);
      setSettings(s);
      setError(null);
    } catch (e) {
      setError((e as Error).message);
    }
  }, []);
  useEffect(() => {
    load();
    const t = setInterval(load, 15000);
    return () => clearInterval(t);
  }, [load]);

  const save = async (patch: Partial<WorkerSettings>) => {
    if (!settings) return;
    try {
      setSettings(await api<WorkerSettings>("/api/worker/settings", { method: "PUT", json: { ...settings, ...patch } }));
    } catch (e) {
      setError((e as Error).message);
    }
  };

  const running = (runs ?? []).filter((r) => r.status === "running");
  const past = (runs ?? []).filter((r) => r.status !== "running");

  return (
    <div className="mx-auto max-w-3xl space-y-6">
      <div>
        <h1 className="flex items-center gap-2 text-xl font-semibold"><Bot className="h-5 w-5" /> Agent</h1>
        <p className="mt-1 text-sm text-muted-foreground">
          Sesje Claude Code i Codex na Twoim komputerze. Zadanie zlecasz w{" "}
          <Link className="underline" href="/alerts">Alerty → Zadania</Link> („Zleć agentowi” → „Automatycznie — najmniej zużyte”).
        </p>
      </div>
      {error && <p className="text-sm text-destructive">{error}</p>}

      {settings && (
        <Card>
          <CardContent className="grid gap-3 pt-5 sm:grid-cols-[1fr_1.2fr] sm:items-end">
            <LiveField settings={settings} save={save} />
            <p className="text-xs text-muted-foreground">
              {settings.live
                ? "Nowe sesje będą widoczne tu na żywo — możesz odpowiadać na pytania agenta i dopisywać polecenia."
                : "Podgląd wyłączony: agent pracuje w tle, a tu i na Telegramie widać tylko końcowe podsumowanie. Włącz, żeby obserwować i rozmawiać."}
              {settings.mode === "off" && <span className="block text-destructive">Agent jest wyłączony (tryb w Alerty → Agent lokalny).</span>}
            </p>
          </CardContent>
        </Card>
      )}

      <section className="space-y-2">
        <h2 className="text-sm font-medium text-muted-foreground">Trwające</h2>
        {runs && running.length === 0 && (
          <p className="text-sm text-muted-foreground">Agent teraz nie pracuje. Zleconą sesję wykonawca startuje w ciągu 5 minut.</p>
        )}
        {running.map((r) => <RunRow key={r.id} run={r} />)}
      </section>

      {past.length > 0 && (
        <section className="space-y-2">
          <h2 className="text-sm font-medium text-muted-foreground">Ostatnie</h2>
          {past.map((r) => <RunRow key={r.id} run={r} />)}
        </section>
      )}
    </div>
  );
}

function RunRow({ run }: { run: WorkerRun }) {
  const body = (
    <>
      <div className="min-w-0 flex-1">
        <div className="truncate font-medium">{run.task_key} {run.task_title}</div>
        <div className="mt-0.5 flex flex-wrap items-center gap-x-2 gap-y-1 text-xs text-muted-foreground">
          <span>{clock(run.started_at)}</span>
          <span>{TOOL[run.product] ?? run.product} · {run.account_key}</span>
          {run.status === "running" && run.live ? <PhaseBadge run={run} />
            : <Badge tone={RUN_STATUS[run.status].tone}>{RUN_STATUS[run.status].label}</Badge>}
          {!run.live && <span>bez podglądu</span>}
        </div>
      </div>
      {run.live && (run.status === "running"
        ? <span className="inline-flex shrink-0 items-center gap-1 text-xs font-medium text-primary"><MessagesSquare className="h-4 w-4" /> Otwórz</span>
        : <ChevronRight className="h-4 w-4 shrink-0 text-muted-foreground" />)}
    </>
  );
  const cls = "flex items-center gap-3 rounded-lg border border-border bg-surface px-4 py-3 text-sm";
  return run.live
    ? <Link href={`/agent/${run.id}`} className={`${cls} hover:bg-muted`}>{body}</Link>
    : <div className={cls}>{body}</div>;
}
