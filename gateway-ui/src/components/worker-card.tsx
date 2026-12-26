"use client";

import { Bot, MessagesSquare, Moon, Play, Timer } from "lucide-react";
import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Field, Select } from "@/components/ui/input";
import { Table, Td, Th } from "@/components/ui/table";
import { api, type WorkerMode, type WorkerRun, type WorkerRunStatus, type WorkerSettings } from "@/lib/api";
import { clock } from "@/lib/format";

const MODES: Record<WorkerMode, { label: string; hint: string }> = {
  off: { label: "Wyłączony", hint: "Agent nie uruchamia się. Alerty działają jak dotąd." },
  start: {
    label: "Start (zalecany)",
    hint: "Specyfikacje i research, a budowa tylko małych zadań (S) aplikacji z zaakceptowaną specyfikacją.",
  },
  full: { label: "Pełny", hint: "Też większe zadania budowy, testy i przeglądy — nadal bez wdrożeń i bez git push." },
};
const STATUS: Record<WorkerRunStatus, { label: string; tone: "neutral" | "good" | "warning" | "critical" | "primary" }> = {
  running: { label: "pracuje", tone: "primary" },
  done: { label: "zrobione", tone: "good" },
  continue: { label: "do kontynuacji", tone: "neutral" },
  blocked: { label: "zablokowane", tone: "warning" },
  failed: { label: "błąd", tone: "critical" },
  aborted: { label: "przerwane", tone: "critical" },
};
const TOOL: Record<string, string> = { claude: "Claude Code", chatgpt: "Codex" };
const HOURS = Array.from({ length: 24 }, (_, h) => h);

export function WorkerCard() {
  const [settings, setSettings] = useState<WorkerSettings | null>(null);
  const [runs, setRuns] = useState<WorkerRun[]>([]);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      const [s, r] = await Promise.all([
        api<WorkerSettings>("/api/worker/settings"),
        api<{ runs: WorkerRun[] }>("/api/worker/runs"),
      ]);
      setSettings(s);
      setRuns(r.runs);
    } catch (e) {
      setError((e as Error).message);
    }
  }, []);
  useEffect(() => {
    load();
  }, [load]);

  const save = async (patch: Partial<WorkerSettings>) => {
    if (!settings) return;
    const next = { ...settings, ...patch };
    setSettings(next);
    try {
      setSettings(await api<WorkerSettings>("/api/worker/settings", { method: "PUT", json: next }));
      setError(null);
    } catch (e) {
      setError((e as Error).message);
    }
  };

  return (
    <Card>
      <CardHeader>
        <CardTitle className="flex items-center gap-2">
          <Bot className="h-4 w-4" /> Agent lokalny
        </CardTitle>
        <CardDescription>
          Gdy okno 5 h kończy się z niewykorzystaną pulą (progi jak w alertach) albo w godzinach nocnych, wykonawca na
          Twoim komputerze uruchamia Claude Code lub Codex na zadaniu z kolejki. Każda aplikacja ma lokalne repo
          (Dokumenty\AGX\apps\APP-xx, gałąź agx/APP-xx). Agent nie pushuje i nie wdraża — wynik przychodzi na Telegram.
          Z włączonym podglądem pracę agenta widzisz na żywo w zakładce <Link className="underline" href="/agent">Agent</Link>{" "}
          i możesz z nim rozmawiać (także z telefonu).
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-4">
        {error && <p className="text-sm text-destructive">{error}</p>}
        {settings && (
          <div className="grid gap-3 md:grid-cols-[2fr_1.4fr_1fr_1fr_1fr]">
            <Field label="Tryb" hint={MODES[settings.mode].hint}>
              <Select value={settings.mode} onChange={(e) => save({ mode: e.target.value as WorkerMode })}>
                {Object.entries(MODES).map(([k, v]) => <option key={k} value={k}>{v.label}</option>)}
              </Select>
            </Field>
            <LiveField settings={settings} save={save} />
            <Field label="Praca nocą" hint="Niezależnie od progów okna">
              <Select value={settings.night_enabled ? "1" : "0"} onChange={(e) => save({ night_enabled: e.target.value === "1" })}>
                <option value="1">włączona</option>
                <option value="0">wyłączona</option>
              </Select>
            </Field>
            <Field label="Noc od">
              <Select value={settings.night_from} disabled={!settings.night_enabled} onChange={(e) => save({ night_from: Number(e.target.value) })}>
                {HOURS.map((h) => <option key={h} value={h}>{h}:00</option>)}
              </Select>
            </Field>
            <Field label="Noc do">
              <Select value={settings.night_to} disabled={!settings.night_enabled} onChange={(e) => save({ night_to: Number(e.target.value) })}>
                {HOURS.map((h) => <option key={h} value={h}>{h}:00</option>)}
              </Select>
            </Field>
          </div>
        )}

        {runs.length === 0 ? (
          <p className="text-sm text-muted-foreground">
            Agent jeszcze nie pracował. Na komputerze musi działać wykonawca: <code>python agx_worker.py install</code>{" "}
            (zadanie harmonogramu „agx-worker” co 5 min).
          </p>
        ) : (
          <Table>
            <thead>
              <tr>
                <Th>Start</Th>
                <Th>Zadanie</Th>
                <Th>Narzędzie</Th>
                <Th>Powód</Th>
                <Th>Wynik</Th>
                <Th className="text-right">Commity</Th>
              </tr>
            </thead>
            <tbody>
              {runs.map((r) => (
                <tr key={r.id} className="align-top">
                  <Td className="whitespace-nowrap">{clock(r.started_at)}</Td>
                  <Td>
                    <div className="font-medium">
                      {r.task_key} {r.task_title}
                    </div>
                    <div className="text-xs text-muted-foreground">
                      {r.idea_key && <Link className="hover:underline" href={`/app-design/${r.idea_key}`}>{r.idea_key}</Link>}
                      {r.branch && ` · ${r.branch}`}
                    </div>
                    {r.summary && <p className="mt-1 max-w-xl whitespace-pre-line text-xs text-muted-foreground">{r.summary}</p>}
                    {r.live && (
                      <Link href={`/agent/${r.id}`} className="mt-1 inline-flex items-center gap-1 text-xs font-medium text-primary hover:underline">
                        <MessagesSquare className="h-3.5 w-3.5" /> {r.status === "running" ? "Podgląd na żywo i rozmowa" : "Przebieg sesji"}
                      </Link>
                    )}
                  </Td>
                  <Td className="whitespace-nowrap">{TOOL[r.product] ?? r.product}<div className="text-xs text-muted-foreground">{r.account_key}</div></Td>
                  <Td className="whitespace-nowrap">
                    {r.reason === "manual" ? <span className="inline-flex items-center gap-1"><Play className="h-3.5 w-3.5" /> zlecone</span>
                      : r.reason === "night" ? <span className="inline-flex items-center gap-1"><Moon className="h-3.5 w-3.5" /> noc</span>
                      : <span className="inline-flex items-center gap-1"><Timer className="h-3.5 w-3.5" /> koniec okna</span>}
                  </Td>
                  <Td><Badge tone={STATUS[r.status].tone}>{STATUS[r.status].label}</Badge></Td>
                  <Td className="text-right tabular-nums">{r.commits}{r.files ? <span className="text-xs text-muted-foreground"> · {r.files} pl.</span> : null}</Td>
                </tr>
              ))}
            </tbody>
          </Table>
        )}
      </CardContent>
    </Card>
  );
}

export function LiveField({ settings, save }: { settings: WorkerSettings; save: (p: Partial<WorkerSettings>) => void }) {
  return (
    <Field label="Podgląd i rozmowa" hint="Przebieg sesji trafia do ai-cost i jest kasowany po 7 dniach">
      <Select value={settings.live ? "1" : "0"} onChange={(e) => save({ live: e.target.value === "1" })}>
        <option value="0">wyłączone</option>
        <option value="1">włączone</option>
      </Select>
    </Field>
  );
}
