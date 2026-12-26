"use client";

import { BellRing, CheckCircle2, ListTodo, Pin, PinOff, Plus, Send, Trash2, Unplug } from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import { PageHeader } from "@/components/stat";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Field, Input, Select } from "@/components/ui/input";
import { Table, Td, Th } from "@/components/ui/table";
import { AgentRun } from "@/components/agent-run";
import { WorkerCard } from "@/components/worker-card";
import {
  api,
  type AlertRule,
  type NotifySettings,
  type SentAlert,
  type Subscription,
  type WorkerRequest,
  type TaskEffort,
  type TaskFit,
  type TaskKind,
  type TaskStatus,
  type WindowClass,
  type WorkTask,
} from "@/lib/api";
import { clock } from "@/lib/format";

const CLASS_INFO: Record<WindowClass, { label: string; hint: string }> = {
  short: { label: "Okna kilkugodzinne", hint: "np. 5 godzin w Claude Pro i planach ChatGPT" },
  week: { label: "Okna tygodniowe", hint: "limit tygodniowy" },
  long: { label: "Okna dłuższe", hint: "np. 30 dni w planie darmowym" },
};
const KIND: Record<TaskKind, string> = {
  spec: "specyfikacja", build: "budowa", test: "testy", review: "przegląd", deploy: "wdrożenie", research: "research",
};
const EFFORT: Record<TaskEffort, string> = { S: "S · do 1 h", M: "M · do 1 dnia", L: "L · kilka dni" };
const FIT: Record<TaskFit, string> = { any: "dowolne narzędzie", claude: "Claude Code", chatgpt: "Codex" };
const STATUS: Record<TaskStatus, string> = {
  queued: "w kolejce", in_progress: "w toku", blocked: "zablokowane", done: "zrobione", dropped: "porzucone",
};

// „24h, 6h” ↔ [1440, 360]
function formatLeads(minutes: number[]) {
  return minutes
    .map((m) => (m % 1440 === 0 ? `${m / 1440}d` : m % 60 === 0 ? `${m / 60}h` : `${m} min`))
    .join(", ");
}
function parseLeads(text: string): number[] | null {
  const parts = text.split(/[,;]+/).map((p) => p.trim()).filter(Boolean);
  const out: number[] = [];
  for (const p of parts) {
    const m = p.match(/^(\d+(?:[.,]\d+)?)\s*(m|min|h|godz|d|dni)?$/i);
    if (!m) return null;
    const n = parseFloat(m[1].replace(",", "."));
    const unit = (m[2] ?? "h").toLowerCase();
    out.push(Math.round(unit.startsWith("m") ? n : unit.startsWith("d") ? n * 1440 : n * 60));
  }
  return out.length ? out : null;
}

export default function AlertsPage() {
  const [settings, setSettings] = useState<NotifySettings | null>(null);
  const [history, setHistory] = useState<SentAlert[]>([]);
  const [tasks, setTasks] = useState<WorkTask[]>([]);

  const load = useCallback(async () => {
    const [s, h, t] = await Promise.all([
      api<NotifySettings>("/api/notifications"),
      api<SentAlert[]>("/api/notifications/alerts?limit=30"),
      api<WorkTask[]>("/api/tasks"),
    ]);
    setSettings(s);
    setHistory(h);
    setTasks(t);
  }, []);
  useEffect(() => {
    load();
  }, [load]);

  if (!settings) return <p className="text-sm text-muted-foreground">Ładowanie…</p>;

  return (
    <>
      <PageHeader
        title="Alerty"
        description="Ostrzeżenie na Telegram, gdy okno limitu abonamentu (Claude Pro, ChatGPT Plus/Business) zaraz się zresetuje, a zostało dużo niewykorzystanej puli — razem z propozycją zadań z kolejki, którymi można ją jeszcze wykorzystać."
      />
      <div className="grid gap-3 xl:grid-cols-2">
        <TelegramCard settings={settings} onChange={setSettings} />
        <RulesCard settings={settings} onChange={setSettings} />
      </div>
      <div className="mt-3 grid gap-3">
        <WorkerCard />
        <TasksCard tasks={tasks} onChange={load} />
        <HistoryCard history={history} />
      </div>
    </>
  );
}

function Message({ text, error }: { text: string | null; error?: boolean }) {
  if (!text) return null;
  return <p className={error ? "text-xs text-destructive" : "text-xs text-good"}>{text}</p>;
}

function TelegramCard({ settings, onChange }: { settings: NotifySettings; onChange: (s: NotifySettings) => void }) {
  const tg = settings.telegram;
  const [token, setToken] = useState("");
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<{ text: string; error?: boolean } | null>(null);

  async function run(action: () => Promise<NotifySettings | void>, ok: string) {
    setBusy(true);
    setMsg(null);
    try {
      const next = await action();
      if (next) onChange(next);
      setMsg({ text: ok });
    } catch (e) {
      setMsg({ text: (e as Error).message, error: true });
    } finally {
      setBusy(false);
    }
  }

  const botLink = tg.bot ? `https://t.me/${tg.bot.replace(/^@/, "")}` : null;

  return (
    <Card>
      <CardHeader>
        <CardTitle className="flex items-center gap-2">
          <Send className="h-4 w-4" /> Telegram
          {tg.chat_connected ? <Badge tone="good">połączony</Badge> : <Badge tone="warning">niepołączony</Badge>}
        </CardTitle>
        <CardDescription>Oficjalne Bot API — Twój własny bot, wiadomości trafiają tylko do Twojego czatu.</CardDescription>
      </CardHeader>
      <CardContent className="flex flex-col gap-4 text-sm">
        <Step n={1} done={!!tg.bot} title="Utwórz bota">
          W Telegramie otwórz <b>@BotFather</b>, wyślij <code>/newbot</code>, nadaj nazwę i skopiuj token.
          <div className="mt-2 flex gap-2">
            <Input
              type="password"
              autoComplete="off"
              placeholder={tg.token_hint ? `zapisany: ${tg.token_hint}` : "123456789:AA…"}
              value={token}
              onChange={(e) => setToken(e.target.value)}
            />
            <Button
              disabled={busy || token.length < 20}
              onClick={() =>
                run(async () => {
                  const s = await api<NotifySettings>("/api/notifications/telegram", { method: "PUT", json: { token } });
                  setToken("");
                  return s;
                }, "Token przyjęty — teraz krok 2.")
              }
            >
              Zapisz
            </Button>
          </div>
        </Step>
        <Step n={2} done={tg.chat_connected} title="Połącz swój czat">
          {botLink ? (
            <>
              Otwórz{" "}
              <a className="text-primary underline" href={botLink} target="_blank" rel="noreferrer">
                {tg.bot}
              </a>
              , naciśnij <b>Start</b> (albo wyślij <code>/start</code>), potem kliknij:
            </>
          ) : (
            "Najpierw zapisz token bota."
          )}
          <div className="mt-2">
            <Button
              variant="outline"
              size="sm"
              disabled={busy || !tg.bot}
              onClick={() =>
                run(() => api<NotifySettings>("/api/notifications/telegram/detect", { method: "POST" }), "Czat połączony — sprawdź wiadomość w Telegramie.")
              }
            >
              Wykryj czat
            </Button>
            {tg.chat_name && <span className="ml-2 text-xs text-muted-foreground">czat: {tg.chat_name}</span>}
          </div>
        </Step>
        <Step n={3} done={false} title="Sprawdź">
          Próbny alert z aktualnych odczytów abonamentów i Twojej kolejki zadań.
          <div className="mt-2 flex flex-wrap gap-2">
            <Button
              size="sm"
              disabled={busy || !tg.chat_connected}
              onClick={() => run(async () => void (await api("/api/notifications/test", { method: "POST" })), "Wysłano próbny alert.")}
            >
              <BellRing className="mr-1 h-3.5 w-3.5" /> Wyślij próbny alert
            </Button>
            {tg.bot && (
              <Button
                variant="ghost"
                size="sm"
                disabled={busy}
                onClick={() =>
                  run(async () => {
                    await api("/api/notifications/telegram", { method: "DELETE" });
                    return api<NotifySettings>("/api/notifications");
                  }, "Odłączono bota.")
                }
              >
                <Unplug className="mr-1 h-3.5 w-3.5" /> Odłącz
              </Button>
            )}
          </div>
        </Step>
        <Message text={msg?.text ?? null} error={msg?.error} />
      </CardContent>
    </Card>
  );
}

function Step({ n, done, title, children }: { n: number; done: boolean; title: string; children: React.ReactNode }) {
  return (
    <div className="flex gap-3">
      <div
        className={
          "mt-0.5 flex h-6 w-6 shrink-0 items-center justify-center rounded-full text-xs font-semibold " +
          (done ? "bg-good/15 text-good" : "bg-muted text-muted-foreground")
        }
      >
        {done ? <CheckCircle2 className="h-4 w-4" /> : n}
      </div>
      <div className="min-w-0 flex-1">
        <div className="font-medium">{title}</div>
        <div className="text-muted-foreground">{children}</div>
      </div>
    </div>
  );
}

function RulesCard({ settings, onChange }: { settings: NotifySettings; onChange: (s: NotifySettings) => void }) {
  const classes = Object.keys(CLASS_INFO) as WindowClass[];
  const [enabled, setEnabled] = useState(settings.enabled);
  const [draft, setDraft] = useState(() =>
    Object.fromEntries(
      classes.map((c) => [c, { on: settings.rules[c].enabled !== false, leads: formatLeads(settings.rules[c].leads_min), min: String(settings.rules[c].min_remaining) }]),
    ) as Record<WindowClass, { on: boolean; leads: string; min: string }>,
  );
  const [quiet, setQuiet] = useState({ from: settings.quiet_from, to: settings.quiet_to });
  const [msg, setMsg] = useState<{ text: string; error?: boolean } | null>(null);

  async function save() {
    const rules: Partial<Record<WindowClass, AlertRule>> = {};
    for (const c of classes) {
      const leads = parseLeads(draft[c].leads);
      const min = Number(draft[c].min);
      if (!leads || Number.isNaN(min)) {
        setMsg({ text: `${CLASS_INFO[c].label}: wpisz progi jak „24h, 6h” albo „45 min”, i % od 0 do 100`, error: true });
        return;
      }
      rules[c] = { enabled: draft[c].on, leads_min: leads, min_remaining: min };
    }
    try {
      const s = await api<NotifySettings>("/api/notifications", {
        method: "PUT",
        json: { enabled, rules, quiet_from: quiet.from, quiet_to: quiet.to },
      });
      onChange(s);
      setMsg({ text: "Zapisano." });
    } catch (e) {
      setMsg({ text: (e as Error).message, error: true });
    }
  }

  const hours = Array.from({ length: 24 }, (_, h) => h);
  return (
    <Card>
      <CardHeader>
        <CardTitle className="flex items-center gap-2">
          <BellRing className="h-4 w-4" /> Kiedy ostrzegać
        </CardTitle>
        <CardDescription>
          Alert przychodzi, gdy do resetu okna zostało mniej niż próg, a niewykorzystana pula jest co najmniej taka, jak ustawisz. Jeden alert na każdy próg w danym oknie.
        </CardDescription>
      </CardHeader>
      <CardContent className="flex flex-col gap-4 text-sm">
        <label className="flex items-center gap-2">
          <input type="checkbox" checked={enabled} onChange={(e) => setEnabled(e.target.checked)} />
          Alerty włączone
        </label>
        {classes.map((c) => (
          <div key={c} className="grid grid-cols-[auto_1fr_1fr] items-end gap-3">
            <input
              type="checkbox"
              className="mb-3"
              checked={draft[c].on}
              onChange={(e) => setDraft({ ...draft, [c]: { ...draft[c], on: e.target.checked } })}
              aria-label={CLASS_INFO[c].label}
            />
            <Field label={`${CLASS_INFO[c].label} — ostrzegaj przed resetem`} hint={CLASS_INFO[c].hint}>
              <Input value={draft[c].leads} onChange={(e) => setDraft({ ...draft, [c]: { ...draft[c], leads: e.target.value } })} />
            </Field>
            <Field label="gdy zostało co najmniej (%)">
              <Input
                type="number"
                min={0}
                max={100}
                value={draft[c].min}
                onChange={(e) => setDraft({ ...draft, [c]: { ...draft[c], min: e.target.value } })}
              />
            </Field>
          </div>
        ))}
        <div className="grid grid-cols-2 gap-3">
          <Field label="Cisza nocna od (bez dźwięku)">
            <Select value={quiet.from} onChange={(e) => setQuiet({ ...quiet, from: Number(e.target.value) })}>
              {hours.map((h) => (
                <option key={h} value={h}>{`${h}:00`}</option>
              ))}
            </Select>
          </Field>
          <Field label="do">
            <Select value={quiet.to} onChange={(e) => setQuiet({ ...quiet, to: Number(e.target.value) })}>
              {hours.map((h) => (
                <option key={h} value={h}>{`${h}:00`}</option>
              ))}
            </Select>
          </Field>
        </div>
        <div className="flex items-center gap-3">
          <Button onClick={save}>Zapisz</Button>
          <Message text={msg?.text ?? null} error={msg?.error} />
        </div>
      </CardContent>
    </Card>
  );
}

const EMPTY_TASK = { title: "", project: "", description: "", kind: "build" as TaskKind, effort: "M" as TaskEffort, fit: "any" as TaskFit, priority: 50 };

function TasksCard({ tasks, onChange }: { tasks: WorkTask[]; onChange: () => void }) {
  const [form, setForm] = useState(EMPTY_TASK);
  const [open, setOpen] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [accounts, setAccounts] = useState<Subscription[]>([]);
  const [requests, setRequests] = useState<WorkerRequest[]>([]);

  const loadAgent = useCallback(() => {
    api<WorkerRequest[]>("/api/worker/requests").then(setRequests).catch(() => {});
  }, []);
  useEffect(() => {
    api<Subscription[]>("/api/subscriptions").then(setAccounts).catch(() => {});
    loadAgent();
    const id = setInterval(() => { loadAgent(); onChange(); }, 60_000);   // zlecenie znika, gdy agent je weźmie
    return () => clearInterval(id);
  }, [loadAgent, onChange]);

  async function add() {
    setError(null);
    try {
      await api("/api/tasks", { method: "POST", json: form });
      setForm(EMPTY_TASK);
      setOpen(false);
      onChange();
    } catch (e) {
      setError((e as Error).message);
    }
  }
  async function patch(id: string, json: Partial<WorkTask> & { pinned?: boolean }) {
    await api(`/api/tasks/${id}`, { method: "PATCH", json });
    onChange();
  }
  async function remove(id: string) {
    await api(`/api/tasks/${id}`, { method: "DELETE" });
    onChange();
  }

  const queued = tasks.filter((t) => t.status === "queued").length;
  return (
    <Card>
      <CardHeader className="flex flex-row items-start justify-between gap-3">
        <div>
          <CardTitle className="flex items-center gap-2">
            <ListTodo className="h-4 w-4" /> Kolejka zadań <Badge tone="primary">{queued} w kolejce</Badge>
          </CardTitle>
          <CardDescription>
            Z tej listy alert dobiera do 3 zadań, a agent bierze pierwsze pasujące, gdy kończy się okno. Pinezka stawia zadanie na początku kolejki. „Zleć agentowi” wskazuje konkretne zadanie — teraz na wybranym koncie albo przed najbliższym resetem.
          </CardDescription>
        </div>
        <Button size="sm" variant="outline" onClick={() => setOpen(!open)}>
          <Plus className="mr-1 h-3.5 w-3.5" /> Dodaj
        </Button>
      </CardHeader>
      <CardContent className="flex flex-col gap-3 text-sm">
        {open && (
          <div className="grid gap-3 rounded-md border border-border p-3 md:grid-cols-6">
            <div className="md:col-span-3">
              <Field label="Zadanie">
                <Input value={form.title} onChange={(e) => setForm({ ...form, title: e.target.value })} placeholder="np. Specyfikacja MVP WalletController" />
              </Field>
            </div>
            <div className="md:col-span-3">
              <Field label="Aplikacja / pomysł">
                <Input value={form.project} onChange={(e) => setForm({ ...form, project: e.target.value })} />
              </Field>
            </div>
            <div className="md:col-span-6">
              <Field label="Opis (co dokładnie zrobić)">
                <Input value={form.description} onChange={(e) => setForm({ ...form, description: e.target.value })} />
              </Field>
            </div>
            <Field label="Rodzaj">
              <Select value={form.kind} onChange={(e) => setForm({ ...form, kind: e.target.value as TaskKind })}>
                {Object.entries(KIND).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
              </Select>
            </Field>
            <Field label="Wielkość">
              <Select value={form.effort} onChange={(e) => setForm({ ...form, effort: e.target.value as TaskEffort })}>
                {Object.entries(EFFORT).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
              </Select>
            </Field>
            <div className="md:col-span-2">
              <Field label="Narzędzie">
                <Select value={form.fit} onChange={(e) => setForm({ ...form, fit: e.target.value as TaskFit })}>
                  {Object.entries(FIT).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
                </Select>
              </Field>
            </div>
            <Field label="Priorytet (0–100)">
              <Input type="number" min={0} max={100} value={form.priority} onChange={(e) => setForm({ ...form, priority: Number(e.target.value) })} />
            </Field>
            <div className="flex items-end">
              <Button className="w-full" disabled={form.title.trim().length < 3} onClick={add}>Dodaj</Button>
            </div>
            {error && <p className="text-xs text-destructive md:col-span-6">{error}</p>}
          </div>
        )}
        {tasks.length === 0 ? (
          <p className="text-muted-foreground">
            Kolejka jest pusta. Dodaj zadania tutaj, na karcie „Zadania” w arkuszu albo importem ocen w App design.
          </p>
        ) : (
          <Table>
            <thead>
              <tr>
                <Th>Zadanie</Th>
                <Th>Rodzaj</Th>
                <Th>Wielkość</Th>
                <Th>Narzędzie</Th>
                <Th className="text-right">Priorytet</Th>
                <Th>Status</Th>
                <Th>Agent</Th>
                <Th />
              </tr>
            </thead>
            <tbody>
              {tasks.map((t) => (
                <tr key={t.id} className={t.status === "done" || t.status === "dropped" ? "opacity-50" : undefined}>
                  <Td>
                    {t.pinned_at && t.status === "queued" && (
                      <Badge tone="primary" className="mb-1"><Pin className="mr-1 h-3 w-3" /> Pierwsze w kolejce</Badge>
                    )}
                    <div className="font-medium">{t.title}</div>
                    <div className="text-xs text-muted-foreground">{[t.project, t.description].filter(Boolean).join(" · ")}</div>
                  </Td>
                  <Td>{KIND[t.kind]}</Td>
                  <Td>{t.effort}</Td>
                  <Td>{FIT[t.fit]}</Td>
                  <Td className="text-right tabular-nums">{t.priority}</Td>
                  <Td>
                    <Select className="h-8 w-36" value={t.status} onChange={(e) => patch(t.id, { status: e.target.value as TaskStatus })}>
                      {Object.entries(STATUS).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
                    </Select>
                  </Td>
                  <Td>
                    <AgentRun task={t} accounts={accounts} request={requests.find((r) => r.task_id === t.id)}
                      onChange={() => { loadAgent(); onChange(); }} />
                  </Td>
                  <Td className="whitespace-nowrap">
                    {t.status === "queued" && (
                      <Button variant="ghost" size="icon"
                        aria-label={t.pinned_at ? "Odepnij z początku kolejki" : "Na początek kolejki"}
                        title={t.pinned_at ? "Odepnij z początku kolejki" : "Na początek kolejki — agent i alerty wezmą je pierwsze"}
                        onClick={() => patch(t.id, { pinned: !t.pinned_at })}>
                        {t.pinned_at ? <PinOff className="h-4 w-4" /> : <Pin className="h-4 w-4" />}
                      </Button>
                    )}
                    <Button variant="ghost" size="icon" aria-label="Usuń zadanie" onClick={() => remove(t.id)}>
                      <Trash2 className="h-4 w-4" />
                    </Button>
                  </Td>
                </tr>
              ))}
            </tbody>
          </Table>
        )}
      </CardContent>
    </Card>
  );
}

function HistoryCard({ history }: { history: SentAlert[] }) {
  return (
    <Card>
      <CardHeader>
        <CardTitle>Wysłane alerty</CardTitle>
        <CardDescription>Ostatnie 30 · czas polski · historia przechowywana 90 dni.</CardDescription>
      </CardHeader>
      <CardContent>
        {history.length === 0 ? (
          <p className="text-sm text-muted-foreground">Jeszcze nic nie wysłano.</p>
        ) : (
          <Table>
            <thead>
              <tr>
                <Th>Wysłano</Th>
                <Th>Abonament</Th>
                <Th>Okno</Th>
                <Th className="text-right">Zostało</Th>
                <Th>Reset</Th>
                <Th>Status</Th>
              </tr>
            </thead>
            <tbody>
              {history.map((a) => (
                <tr key={`${a.account_key}-${a.window_id}-${a.sent_at}`}>
                  <Td>{clock(a.sent_at)}</Td>
                  <Td>{a.account_label ?? a.account_key}</Td>
                  <Td>{a.window_id}</Td>
                  <Td className="text-right tabular-nums">{a.remaining_percent == null ? "—" : `${Math.round(a.remaining_percent)}%`}</Td>
                  <Td>{a.resets_at ? clock(a.resets_at) : "—"}</Td>
                  <Td>
                    {a.status === "sent" ? <Badge tone="good">wysłany</Badge> : <Badge tone="critical">{a.error ?? "błąd"}</Badge>}
                  </Td>
                </tr>
              ))}
            </tbody>
          </Table>
        )}
      </CardContent>
    </Card>
  );
}
