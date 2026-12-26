"use client";

import { Bot, Play, Sparkles, TimerReset, X } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { api, type Subscription, type WorkerRequest, type WorkTask } from "@/lib/api";
import { leastUsed, usedPercent } from "@/lib/agent";
import { cn } from "@/lib/utils";

const TOOL: Record<string, string> = { claude: "Claude Code", chatgpt: "Codex" };

/** Zlecenie zadania lokalnemu agentowi: teraz (na najmniej zużytym albo wybranym koncie) albo przed resetem. */
export function AgentRun({ task, accounts, request, onChange }: {
  task: WorkTask; accounts: Subscription[]; request?: WorkerRequest; onChange: () => void;
}) {
  // Menu w pozycji fixed — tabela ma overflow, który przycinałby zwykłe rozwijane menu
  const [open, setOpen] = useState<{ top: number; right: number } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const box = useRef<HTMLDivElement>(null);
  const btn = useRef<HTMLButtonElement>(null);
  const place = () => {
    const r = btn.current?.getBoundingClientRect();
    return r ? { top: r.bottom + 4, right: window.innerWidth - r.right } : null;
  };

  useEffect(() => {
    if (!open) return;
    const close = (e: MouseEvent) => { if (!box.current?.contains(e.target as Node)) setOpen(null); };
    const drop = () => setOpen(place());          // menu podąża za przyciskiem
    document.addEventListener("mousedown", close);
    window.addEventListener("scroll", drop, true);
    window.addEventListener("resize", drop);
    return () => {
      document.removeEventListener("mousedown", close);
      window.removeEventListener("scroll", drop, true);
      window.removeEventListener("resize", drop);
    };
  }, [open !== null]); // eslint-disable-line react-hooks/exhaustive-deps

  if (task.status !== "queued" || task.kind === "deploy") return null;
  const fitting = accounts.filter((a) => a.product in TOOL && (task.fit === "any" || task.fit === a.product));
  const best = leastUsed(fitting);

  async function send(when: "now" | "next", account_key: string | null) {
    setBusy(true);
    setError(null);
    try {
      const r = await api<{ agent_off: boolean }>("/api/worker/requests", { method: "POST", json: { task_id: task.id, when, account_key } });
      if (r.agent_off) setError("Zlecone, ale agent jest wyłączony — włącz go w karcie „Agent lokalny”.");
      setOpen(null);
      onChange();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  async function cancel() {
    await api(`/api/worker/requests/${task.id}`, { method: "DELETE" });
    onChange();
  }

  if (request) {
    const acc = accounts.find((a) => a.key === request.account_key);
    return (
      <div className="flex flex-col items-start gap-1">
        <span className="inline-flex items-center gap-1.5 rounded-full border border-primary/40 bg-primary/10 px-2 py-0.5 text-xs text-foreground">
          {request.when === "now" ? <Play className="h-3 w-3" /> : <TimerReset className="h-3 w-3" />}
          {request.when === "now" ? `teraz · ${acc?.label ?? "najmniej zużyte konto"}` : "przed resetem"}
          <button aria-label="Anuluj zlecenie" onClick={cancel} className="ml-0.5 rounded-full hover:text-destructive"><X className="h-3 w-3" /></button>
        </span>
        {request.when === "now" && <span className="text-[11px] text-muted-foreground">ruszy przy najbliższym sprawdzeniu (do 5 min)</span>}
        {error && <span className="max-w-56 text-[11px] text-destructive">{error}</span>}
      </div>
    );
  }

  return (
    <div ref={box}>
      <button ref={btn} disabled={busy} onClick={() => setOpen(open ? null : place())}
        className="inline-flex items-center gap-1.5 rounded-md border border-border px-2.5 py-1 text-xs font-medium hover:bg-muted">
        <Bot className="h-3.5 w-3.5" /> Zleć agentowi
      </button>
      {error && <div className="mt-1 max-w-56 text-[11px] text-destructive">{error}</div>}
      {open && (
        <div className="fixed z-50 w-72 rounded-md border border-border bg-surface p-1 text-xs shadow-lg" style={{ top: open.top, right: open.right }}>
          <div className="px-2 pb-1 pt-1.5 text-[11px] uppercase tracking-wide text-muted-foreground">Uruchom teraz</div>
          {fitting.length === 0 && <div className="px-2 py-1.5 text-muted-foreground">Brak konta z odczytem pasującego do zadania.</div>}
          {fitting.length > 0 && (
            <button onClick={() => send("now", null)} disabled={!best}
              className="flex w-full items-start gap-1.5 rounded px-2 py-1.5 text-left hover:bg-muted disabled:opacity-50">
              <Sparkles className="mt-0.5 h-3.5 w-3.5 shrink-0 text-primary" />
              <span>
                <span className="font-medium">Automatycznie — najmniej zużyte</span>
                <span className="block text-muted-foreground">
                  {best ? `teraz: ${best.label} · zużyte ${Math.round(usedPercent(best) ?? 0)}%` : "żadne konto nie ma teraz wolnej puli"}
                </span>
              </span>
            </button>
          )}
          {fitting.map((a) => {
            const used = usedPercent(a);
            const free = used == null ? null : 100 - used;
            return (
              <button key={a.key} onClick={() => send("now", a.key)}
                className="flex w-full items-center justify-between gap-2 rounded px-2 py-1.5 text-left hover:bg-muted">
                <span className="flex items-center gap-1.5"><Play className="h-3.5 w-3.5" /> {a.label} <span className="text-muted-foreground">· {TOOL[a.product]}</span></span>
                {free != null && <span className={cn("tabular-nums", free < 10 ? "text-destructive" : "text-muted-foreground")}>{Math.round(used ?? 0)}% zużyte</span>}
              </button>
            );
          })}
          <div className="my-1 border-t border-border" />
          <button onClick={() => send("next", null)} className="flex w-full items-start gap-1.5 rounded px-2 py-1.5 text-left hover:bg-muted">
            <TimerReset className="mt-0.5 h-3.5 w-3.5 shrink-0" />
            <span>Przed najbliższym resetem<span className="block text-muted-foreground">w pierwszym kończącym się oknie z wolną pulą albo w nocy</span></span>
          </button>
        </div>
      )}
    </div>
  );
}
