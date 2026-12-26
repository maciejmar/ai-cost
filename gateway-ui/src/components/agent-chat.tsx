"use client";

import {
  AlertTriangle, ArrowDown, ChevronDown, CircleStop, FileCode2, Globe, ListChecks, Loader2, MessageCircleQuestion,
  Search, Send, SquareTerminal, Wrench, Zap,
} from "lucide-react";
import Link from "next/link";
import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  api, type WorkerEvent, type WorkerPending, type WorkerRun, type WorkerRunDetail, type WorkerRunStatus,
} from "@/lib/api";
import { clock } from "@/lib/format";
import { cn } from "@/lib/utils";

export const TOOL: Record<string, string> = { claude: "Claude Code", chatgpt: "Codex" };
export const RUN_STATUS: Record<WorkerRunStatus, { label: string; tone: "neutral" | "good" | "warning" | "critical" | "primary" }> = {
  running: { label: "pracuje", tone: "primary" },
  done: { label: "zrobione", tone: "good" },
  continue: { label: "do kontynuacji", tone: "neutral" },
  blocked: { label: "zablokowane", tone: "warning" },
  failed: { label: "błąd", tone: "critical" },
  aborted: { label: "przerwane", tone: "critical" },
};
const POLL_MS = 2500;

export function PhaseBadge({ run }: { run: WorkerRun & { stop_requested?: boolean } }) {
  if (run.stop_requested) return <Badge tone="neutral"><Loader2 className="h-3 w-3 animate-spin" /> kończy sesję</Badge>;
  if (run.phase === "waiting") return <Badge tone="warning"><MessageCircleQuestion className="h-3 w-3" /> czeka na Ciebie</Badge>;
  return <Badge tone="primary"><Loader2 className="h-3 w-3 animate-spin" /> pracuje</Badge>;
}

type Item = { ev: WorkerEvent; result?: WorkerEvent };

/** Wynik narzędzia przyklejony do wywołania, żeby przebieg czytał się jak w terminalu. */
function group(events: WorkerEvent[]): Item[] {
  const out: Item[] = [];
  for (const ev of events) {
    const last = out[out.length - 1];
    if (ev.kind === "tool_result" && last?.ev.kind === "tool" && !last.result) last.result = ev;
    else out.push({ ev });
  }
  return out;
}

function toolIcon(title: string) {
  const t = title.toLowerCase();
  if (t === "bash" || t === "polecenie") return SquareTerminal;
  if (["read", "write", "edit", "zmiana plików", "notebookedit"].includes(t)) return FileCode2;
  if (["glob", "grep"].includes(t)) return Search;
  if (["websearch", "webfetch", "wyszukiwanie"].includes(t)) return Globe;
  if (t === "todowrite" || t === "plan") return ListChecks;
  return Wrench;
}

/** Podgląd sesji agenta na żywo: przebieg jak w terminalu + rozmowa (pytania agenta, Twoje polecenia). */
export function AgentChat({ runId }: { runId: string }) {
  const [run, setRun] = useState<WorkerRunDetail["run"] | null>(null);
  const [events, setEvents] = useState<WorkerEvent[]>([]);
  const [pending, setPending] = useState<WorkerPending[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [text, setText] = useState("");
  const [sending, setSending] = useState(false);
  const [atBottom, setAtBottom] = useState(true);
  const after = useRef(0);
  const stick = useRef(true);

  const load = useCallback(async () => {
    try {
      const d = await api<WorkerRunDetail>(`/api/worker/runs/${runId}?after=${after.current}`);
      setRun(d.run);
      setPending(d.pending);
      if (d.events.length) {
        after.current = Math.max(after.current, d.events[d.events.length - 1].id);
        // nakładające się odświeżenia (wolna sieć w telefonie) nie mogą zdublować przebiegu
        setEvents((prev) => {
          const last = prev.length ? prev[prev.length - 1].id : 0;
          const fresh = d.events.filter((e) => e.id > last);
          return fresh.length ? [...prev, ...fresh] : prev;
        });
      }
      setError(null);
      return d.run.status === "running";
    } catch (e) {
      setError((e as Error).message);
      return true;
    }
  }, [runId]);

  useEffect(() => {
    let alive = true;
    let timer: ReturnType<typeof setTimeout>;
    const tick = async () => {
      const again = await load();
      if (alive && again) timer = setTimeout(tick, document.hidden ? POLL_MS * 4 : POLL_MS);
    };
    tick();
    return () => { alive = false; clearTimeout(timer); };
  }, [load]);

  useEffect(() => {
    const onScroll = () => {
      const near = window.innerHeight + window.scrollY >= document.documentElement.scrollHeight - 160;
      stick.current = near;
      setAtBottom(near);
    };
    window.addEventListener("scroll", onScroll, { passive: true });
    return () => window.removeEventListener("scroll", onScroll);
  }, []);
  useLayoutEffect(() => {
    // na sam dół strony — pole odpowiedzi jest przyklejone u dołu i zasłoniłoby ostatnią wiadomość
    if (stick.current) window.scrollTo({ top: document.documentElement.scrollHeight });
  }, [events.length, pending.length, run?.status]);

  async function send(interrupt: boolean) {
    const msg = text.trim();
    if (!msg) return;
    setSending(true);
    try {
      await api(`/api/worker/runs/${runId}/messages`, { method: "POST", json: { text: msg, interrupt } });
      setText("");
      stick.current = true;
      await load();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setSending(false);
    }
  }
  async function stop() {
    if (!confirm("Zakończyć sesję agenta? Zmiany do tej pory zostaną zacommitowane na gałęzi agx/…")) return;
    try {
      await api(`/api/worker/runs/${runId}/stop`, { method: "POST" });
      await load();
    } catch (e) {
      setError((e as Error).message);
    }
  }

  if (!run) {
    return <div className="py-10 text-center text-sm text-muted-foreground">{error ?? "Ładowanie…"}</div>;
  }
  const running = run.status === "running";
  const waiting = running && run.phase === "waiting";

  return (
    <div className="mx-auto flex max-w-3xl flex-col">
      <header className="sticky top-0 z-20 -mx-4 border-b border-border bg-background/90 px-4 py-3 backdrop-blur md:-mx-8 md:px-8">
        <Link href="/agent" className="text-xs text-muted-foreground hover:underline">← Sesje agenta</Link>
        <div className="mt-1 flex flex-wrap items-center gap-2">
          <h1 className="min-w-0 flex-1 truncate text-base font-semibold">{run.task_key} {run.task_title}</h1>
          {running ? <PhaseBadge run={run} /> : <Badge tone={RUN_STATUS[run.status].tone}>{RUN_STATUS[run.status].label}</Badge>}
        </div>
        <div className="mt-0.5 flex flex-wrap gap-x-3 text-xs text-muted-foreground">
          <span>{TOOL[run.product] ?? run.product} · {run.account_key}</span>
          {run.idea_key && <Link className="hover:underline" href={`/app-design/${run.idea_key}`}>{run.idea_key}</Link>}
          {run.branch && <span>{run.branch}</span>}
          <span>start {clock(run.started_at)}</span>
          {running && <span>sesja do {clock(run.deadline)}</span>}
        </div>
      </header>

      {!run.live && (
        <p className="mt-4 rounded-md border border-border bg-muted/40 p-3 text-sm text-muted-foreground">
          Ta sesja ruszyła bez podglądu — widać tylko końcowe podsumowanie. Podgląd włączysz w zakładce <Link className="underline" href="/agent">Agent</Link>.
        </p>
      )}

      <div className="space-y-3 py-4">
        {run.live && events.length === 0 && running && (
          <p className="text-center text-sm text-muted-foreground"><Loader2 className="mr-1 inline h-4 w-4 animate-spin" /> Czekam na pierwsze kroki agenta…</p>
        )}
        {group(events).map((it) => <EventView key={it.ev.id} item={it} />)}
        {pending.map((m) => (
          <div key={`p${m.id}`} className="flex justify-end">
            <div className="max-w-[85%] rounded-2xl rounded-br-sm border border-dashed border-primary/50 px-3 py-2 text-sm opacity-80">
              <div className="whitespace-pre-wrap">{m.text}</div>
              <div className="mt-1 text-[11px] text-muted-foreground">
                {m.interrupt ? "przerywa bieżący krok — dotrze za kilka sekund" : "dotrze do agenta po zakończeniu bieżącego kroku"}
              </div>
            </div>
          </div>
        ))}
        {!running && run.summary && (
          <div className="rounded-md border border-border bg-muted/40 p-3 text-sm">
            <div className="mb-1 text-xs font-medium text-muted-foreground">
              Koniec sesji{run.finished_at ? ` · ${clock(run.finished_at)}` : ""} · {run.commits} commit(y), {run.files} plików
            </div>
            <div className="whitespace-pre-line">{run.summary}</div>
          </div>
        )}
      </div>

      {!atBottom && events.length > 0 && (
        <button onClick={() => { stick.current = true; window.scrollTo({ top: document.documentElement.scrollHeight, behavior: "smooth" }); }}
          className="fixed bottom-28 right-5 z-30 rounded-full border border-border bg-surface p-2 shadow-lg" aria-label="Na dół">
          <ArrowDown className="h-4 w-4" />
        </button>
      )}

      {running && run.live && (
        <div className="sticky bottom-0 z-20 -mx-4 border-t border-border bg-background/95 px-4 pb-4 pt-3 backdrop-blur md:-mx-8 md:px-8">
          {error && <p className="mb-2 text-xs text-destructive">{error}</p>}
          <textarea
            value={text}
            onChange={(e) => setText(e.target.value)}
            onKeyDown={(e) => { if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) send(false); }}
            rows={2}
            placeholder={waiting ? "Odpowiedz agentowi…" : "Dopisz wskazówkę — agent dostanie ją po bieżącym kroku…"}
            className="w-full resize-y rounded-md border border-border bg-surface px-3 py-2 text-sm outline-none focus:ring-2 focus:ring-primary/40"
          />
          <div className="mt-2 flex flex-wrap items-center gap-2">
            <Button size="sm" disabled={sending || !text.trim()} onClick={() => send(false)}>
              <Send className="h-3.5 w-3.5" /> {waiting ? "Wyślij" : "Wyślij po kroku"}
            </Button>
            {!waiting && (
              <Button size="sm" variant="outline" disabled={sending || !text.trim()} onClick={() => send(true)}
                title="Przerywa to, co agent właśnie robi, i od razu przekazuje wiadomość (jak Esc w terminalu)">
                <Zap className="h-3.5 w-3.5" /> Przerwij i wyślij
              </Button>
            )}
            <Button size="sm" variant="ghost" className="ml-auto text-muted-foreground" disabled={run.stop_requested} onClick={stop}>
              <CircleStop className="h-3.5 w-3.5" /> Zakończ sesję
            </Button>
          </div>
        </div>
      )}
    </div>
  );
}

function EventView({ item }: { item: Item }) {
  const { ev, result } = item;
  if (ev.kind === "assistant") {
    return (
      <div className="agent-md max-w-[95%] rounded-2xl rounded-bl-sm bg-muted/60 px-3 py-2 text-sm">
        <ReactMarkdown remarkPlugins={[remarkGfm]}>{ev.body}</ReactMarkdown>
      </div>
    );
  }
  if (ev.kind === "user") {
    return (
      <div className="flex justify-end">
        <div className="max-w-[85%] whitespace-pre-wrap rounded-2xl rounded-br-sm bg-primary px-3 py-2 text-sm text-primary-foreground">{ev.body}</div>
      </div>
    );
  }
  if (ev.kind === "status") {
    return <div className="text-center text-[11px] text-muted-foreground">{clock(ev.at)} · {ev.body}</div>;
  }
  if (ev.kind === "error") {
    return (
      <div className="flex items-start gap-2 rounded-md border border-destructive/40 bg-destructive/5 px-3 py-2 text-xs text-destructive">
        <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" /> <span className="whitespace-pre-wrap">{ev.body}</span>
      </div>
    );
  }
  const r = ev.kind === "tool_result" ? ev : result;
  const Icon = toolIcon(ev.title);
  return <ToolView icon={Icon} title={ev.kind === "tool" ? ev.title : "wynik"} body={ev.kind === "tool" ? ev.body : ""} result={r} />;
}

function ToolView({ icon: Icon, title, body, result }: {
  icon: typeof Wrench; title: string; body: string; result?: WorkerEvent;
}) {
  const [open, setOpen] = useState(false);
  const failed = !!result?.title;
  const multiline = body.includes("\n");
  return (
    <div className="rounded-md border border-border bg-surface text-xs">
      <button onClick={() => result?.body && setOpen(!open)} className={cn("flex w-full items-start gap-2 px-3 py-1.5 text-left", result?.body && "hover:bg-muted/50")}>
        <Icon className={cn("mt-0.5 h-3.5 w-3.5 shrink-0", failed ? "text-destructive" : "text-muted-foreground")} />
        <span className="min-w-0 flex-1">
          <span className="font-medium">{title}</span>
          {body && !multiline && <span className="ml-1.5 break-all font-mono text-muted-foreground">{body}</span>}
          {failed && <span className="ml-1.5 text-destructive">· {result?.title}</span>}
        </span>
        {result?.body && <ChevronDown className={cn("mt-0.5 h-3.5 w-3.5 shrink-0 text-muted-foreground transition-transform", open && "rotate-180")} />}
      </button>
      {multiline && <pre className="whitespace-pre-wrap break-words border-t border-border px-3 py-1.5 font-mono text-muted-foreground">{body}</pre>}
      {open && result?.body && (
        <pre className="max-h-72 overflow-auto whitespace-pre-wrap break-words border-t border-border bg-muted/30 px-3 py-1.5 font-mono">{result.body}</pre>
      )}
    </div>
  );
}
