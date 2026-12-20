"use client";

import { CalendarClock, Table2, Waypoints } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Table, Td, Th } from "@/components/ui/table";
import { api, type NotifySettings, type Subscription, type SubscriptionWindow, type WorkerSettings } from "@/lib/api";
import { cn } from "@/lib/utils";

// Kolor podąża za kontem (nie za kolejnością na liście) — stałe przypisanie znanych kont
const ACCOUNT_SLOT: Record<string, number> = { "chatgpt-business": 1, "claude-pro": 2, "chatgpt-plus": 3 };
const RANGES = [
  { hours: 12, label: "12 h", tickH: 2 },
  { hours: 48, label: "48 h", tickH: 6 },
  { hours: 192, label: "8 dni", tickH: 24 },
] as const;
const GUTTER = 188;
const ROW_H = 44;
const AXIS_H = 30;
const PAD_R = 16;
const HOUR = 3_600_000;
const TZ = "Europe/Warsaw";

const hourFmt = new Intl.DateTimeFormat("pl-PL", { timeZone: TZ, hour: "2-digit", hourCycle: "h23" });
const timeFmt = new Intl.DateTimeFormat("pl-PL", { timeZone: TZ, hour: "2-digit", minute: "2-digit" });
const dayFmt = new Intl.DateTimeFormat("pl-PL", { timeZone: TZ, weekday: "short", day: "2-digit", month: "2-digit" });
const fullFmt = new Intl.DateTimeFormat("pl-PL", {
  timeZone: TZ, weekday: "long", day: "numeric", month: "long", hour: "2-digit", minute: "2-digit",
});
const warsawHour = (t: number) => Number(hourFmt.format(t));

function left(ms: number) {
  const min = Math.max(0, Math.round(ms / 60000));
  if (min < 60) return `${min} min`;
  const h = Math.floor(min / 60);
  if (h < 48) return `${h} h ${String(min % 60).padStart(2, "0")} min`;
  return `${Math.floor(h / 24)} d ${h % 24} h`;
}

type Row = {
  key: string;
  account: string;
  color: string;
  window: SubscriptionWindow;
  start: number | null;
  reset: number | null;
  /** reset wyliczony z harmonogramu okna (brak świeżego odczytu) */
  estimate: boolean;
  agentFrom: number | null;
};

export function ResetTimeline({ subs }: { subs: Subscription[] }) {
  // null = automatycznie: najkrótszy zakres, w którym mieszczą się wszystkie resety
  const [picked, setPicked] = useState<(typeof RANGES)[number] | null>(null);
  const [view, setView] = useState<"chart" | "table">("chart");
  const [now, setNow] = useState(() => Date.now());
  const [width, setWidth] = useState(900);
  const [hover, setHover] = useState<{ x: number; row: Row | null; y: number } | null>(null);
  const [rule, setRule] = useState({ lead: 60, minRemaining: 40 });
  const [night, setNight] = useState<WorkerSettings | null>(null);
  const box = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const id = setInterval(() => setNow(Date.now()), 30_000);
    return () => clearInterval(id);
  }, []);
  useEffect(() => {
    if (!box.current) return;
    const ro = new ResizeObserver(([e]) => setWidth(Math.max(560, e.contentRect.width)));
    ro.observe(box.current);
    return () => ro.disconnect();
  }, [view]);
  useEffect(() => {
    // Progi startu agenta = progi alertów okien kilkugodzinnych; noc z ustawień agenta
    api<NotifySettings>("/api/notifications")
      .then((s) => {
        const short = s.rules?.short;
        if (short) setRule({ lead: Math.max(...short.leads_min, 0), minRemaining: short.min_remaining });
      })
      .catch(() => {});
    api<WorkerSettings>("/api/worker/settings").then(setNight).catch(() => {});
  }, []);

  const rows: Row[] = useMemo(() => {
    let spare = 4;
    return subs.flatMap((s) => {
      const slot = ACCOUNT_SLOT[s.key] ?? spare++;
      return s.windows.map((w) => {
        const estimate = w.state === "reset_predicted" && !!w.next_reset_estimate;
        const iso = w.state === "active" ? w.resets_at : estimate ? w.next_reset_estimate : null;
        const reset = iso ? new Date(iso).getTime() : null;
        const short = (w.window_seconds ?? 0) > 0 && (w.window_seconds ?? 0) <= 6 * 3600;
        return {
          key: `${s.key}:${w.id}`,
          account: s.label,
          color: `var(--series-${Math.min(slot, 8)})`,
          window: w,
          reset,
          estimate,
          start: reset && w.window_seconds ? reset - w.window_seconds * 1000 : null,
          agentFrom: reset && !estimate && short && (w.remaining_percent ?? 0) >= rule.minRemaining ? reset - rule.lead * 60000 : null,
        };
      });
    });
  }, [subs, rule]);

  const lastReset = Math.max(0, ...rows.map((r) => (r.reset && r.reset > now ? r.reset - now : 0)));
  const range = picked ?? RANGES.find((g) => g.hours * HOUR >= lastReset * 1.08) ?? RANGES[RANGES.length - 1];
  const t0 = now - range.hours * HOUR * 0.06;
  const t1 = now + range.hours * HOUR;
  const plotW = width - GUTTER - PAD_R;
  const x = (t: number) => GUTTER + ((t - t0) / (t1 - t0)) * plotW;
  const height = AXIS_H + rows.length * ROW_H + 8;

  // Siatka i pasma nocy liczone po pełnych godzinach czasu polskiego (poprawnie przy zmianie czasu)
  const { ticks, nights } = useMemo(() => {
    const ticks: { t: number; label: string; day: boolean }[] = [];
    const nights: [number, number][] = [];
    const nightOn = night && night.mode !== "off" && night.night_enabled;
    let runStart: number | null = null;
    for (let t = Math.ceil(t0 / HOUR) * HOUR; t <= t1; t += HOUR) {
      const h = warsawHour(t);
      if (h % range.tickH === 0) ticks.push({ t, label: h === 0 ? dayFmt.format(t) : timeFmt.format(t), day: h === 0 });
      if (nightOn) {
        const inside = night.night_from <= night.night_to
          ? h >= night.night_from && h < night.night_to
          : h >= night.night_from || h < night.night_to;
        if (inside && runStart === null) runStart = t;
        if (!inside && runStart !== null) {
          nights.push([runStart, t]);
          runStart = null;
        }
      }
    }
    if (runStart !== null) nights.push([runStart, t1]);
    return { ticks, nights };
  }, [t0, t1, range.tickH, night]);

  const accounts = [...new Map(rows.map((r) => [r.account, r.color])).entries()];
  const nextReset = rows.filter((r) => r.reset && r.reset > now).sort((a, b) => a.reset! - b.reset!)[0];

  return (
    <Card className="mb-6">
      <CardHeader>
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div>
            <CardTitle className="flex items-center gap-2">
              <CalendarClock className="h-4 w-4" /> Oś resetów limitów
            </CardTitle>
            <CardDescription>
              {nextReset
                ? <>Najbliższy reset: <b className="text-foreground">{nextReset.account} · {nextReset.window.label}</b> {nextReset.estimate ? "ok." : ""} {resetLabel(nextReset.reset!, now)} (za {left(nextReset.reset! - now)}), {nextReset.estimate ? "termin z harmonogramu okna" : `wolne ${Math.round(nextReset.window.remaining_percent ?? 0)}% puli`}.</>
                : "Żadne okno nie odlicza teraz czasu — okna 5-godzinne ruszają przy pierwszym użyciu, a od tej chwili ich reset pojawi się na osi."}
            </CardDescription>
          </div>
          <div className="flex items-center gap-2">
            <div className="flex rounded-md border border-border p-0.5" role="radiogroup" aria-label="Zakres czasu">
              {RANGES.map((r) => (
                <button key={r.hours} role="radio" aria-checked={range.hours === r.hours} onClick={() => setPicked(r)}
                  className={cn("rounded px-2.5 py-1 text-xs", range.hours === r.hours ? "bg-muted font-medium" : "text-muted-foreground hover:text-foreground")}>
                  {r.label}
                </button>
              ))}
            </div>
            <button onClick={() => setView(view === "chart" ? "table" : "chart")}
              className="flex items-center gap-1.5 rounded-md border border-border px-2.5 py-1.5 text-xs text-muted-foreground hover:text-foreground">
              {view === "chart" ? <><Table2 className="h-3.5 w-3.5" /> Tabela</> : <><Waypoints className="h-3.5 w-3.5" /> Wykres</>}
            </button>
          </div>
        </div>
      </CardHeader>
      <CardContent>
        {rows.length === 0 ? (
          <p className="text-sm text-muted-foreground">Brak okien do pokazania.</p>
        ) : view === "table" ? (
          <ResetTable rows={rows} now={now} />
        ) : (
          <>
            <UpcomingResets rows={rows} now={now} />
            <Legend accounts={accounts} night={nights.length > 0} rule={rule} />
            <div ref={box} className="relative w-full select-none">
              <svg width={width} height={height} role="img" aria-label="Oś czasu resetów limitów abonamentów"
                onMouseLeave={() => setHover(null)}
                onMouseMove={(e) => {
                  const rect = (e.currentTarget as SVGSVGElement).getBoundingClientRect();
                  const px = e.clientX - rect.left;
                  const py = e.clientY - rect.top;
                  if (px < GUTTER || px > width - PAD_R) return setHover(null);
                  const i = Math.floor((py - AXIS_H) / ROW_H);
                  setHover({ x: px, y: py, row: rows[i] ?? null });
                }}>
                <defs>
                  <pattern id="agx-agent-hatch" width="6" height="6" patternUnits="userSpaceOnUse" patternTransform="rotate(45)">
                    <line x1="0" y1="0" x2="0" y2="6" stroke="var(--viz-axis)" strokeWidth="1.5" opacity="0.55" />
                  </pattern>
                  <clipPath id="agx-plot"><rect x={GUTTER} y={0} width={plotW} height={height} /></clipPath>
                </defs>

                {/* pasma nocy */}
                {nights.map(([a, b]) => (
                  <g key={a}>
                    <rect x={x(a)} y={AXIS_H - 6} width={Math.max(0, x(b) - x(a))} height={height - AXIS_H + 6} fill="var(--viz-grid)" opacity={0.35} rx={4} />
                    {x(b) - x(a) > 34 && <text x={(x(a) + x(b)) / 2} y={height - 10} textAnchor="middle" fontSize={10} fill="var(--viz-axis)">noc</text>}
                  </g>
                ))}

                {/* siatka i oś */}
                {ticks.map((tk) => (
                  <g key={tk.t}>
                    <line x1={x(tk.t)} x2={x(tk.t)} y1={AXIS_H - 4} y2={height - 4} stroke="var(--viz-grid)" strokeWidth={tk.day ? 1.25 : 1} strokeDasharray={tk.day ? undefined : "2 4"} />
                    {Math.abs(x(tk.t) - x(now)) > (tk.day ? 62 : 44) && (
                      <text x={x(tk.t)} y={AXIS_H - 12} textAnchor="middle" fontSize={11} fill="var(--viz-axis)" fontWeight={tk.day ? 600 : 400}>{tk.label}</text>
                    )}
                  </g>
                ))}

                {rows.map((r, i) => (
                  <TimelineRow key={r.key} r={r} y={AXIS_H + i * ROW_H} x={x} t0={t0} t1={t1} now={now} highlight={hover?.row?.key === r.key} />
                ))}

                {/* teraz */}
                <line x1={x(now)} x2={x(now)} y1={AXIS_H - 6} y2={height - 4} stroke="rgb(var(--foreground))" strokeWidth={2} />
                <rect x={x(now) - 21} y={2} width={42} height={16} rx={8} fill="rgb(var(--foreground))" />
                <text x={x(now)} y={13.5} textAnchor="middle" fontSize={10} fontWeight={600} fill="var(--viz-surface)">teraz</text>

                {/* krzyżak */}
                {hover && (
                  <line x1={hover.x} x2={hover.x} y1={AXIS_H - 6} y2={height - 4} stroke="var(--viz-axis)" strokeWidth={1} strokeDasharray="3 3" />
                )}
              </svg>
              {hover && <Tip hover={hover} t={t0 + ((hover.x - GUTTER) / plotW) * (t1 - t0)} now={now} width={width} height={height} rule={rule} />}
            </div>
          </>
        )}
      </CardContent>
    </Card>
  );
}

function TimelineRow({ r, y, x, t0, t1, now, highlight }: {
  r: Row; y: number; x: (t: number) => number; t0: number; t1: number; now: number; highlight: boolean;
}) {
  const cy = y + ROW_H / 2;
  const w = r.window;
  const free = w.remaining_percent;
  const clip = (t: number) => Math.min(Math.max(t, t0), t1);
  return (
    <g>
      {highlight && <rect x={0} y={y + 2} width="100%" height={ROW_H - 4} rx={6} fill="var(--viz-grid)" opacity={0.25} />}
      {/* etykieta wiersza: tekst w kolorze tekstu, kolor konta tylko na kropce */}
      <circle cx={10} cy={cy - 7} r={4} fill={r.color} />
      <text x={20} y={cy - 3} fontSize={12} fontWeight={600} fill="rgb(var(--foreground))">{r.account.length > 22 ? `${r.account.slice(0, 21)}…` : r.account}</text>
      <text x={20} y={cy + 12} fontSize={11} fill="var(--viz-axis)">
        {w.label}{free != null && w.state === "active" ? ` · ${Math.round(free)}% wolne` : ""}
      </text>
      <line x1={GUTTER} x2={x(t1)} y1={cy} y2={cy} stroke="var(--viz-track)" strokeWidth={1} />

      <g clipPath="url(#agx-plot)">
        {r.start != null && r.reset != null && (
          <>
            {/* trwające okno: przebyta część mocniej, pozostała jaśniej */}
            <rect x={x(clip(r.start))} y={cy - 5} width={Math.max(0, x(clip(r.reset)) - x(clip(r.start)))} height={10} rx={5}
              fill={`color-mix(in srgb, ${r.color} 32%, transparent)`} />
            <rect x={x(clip(r.start))} y={cy - 5} width={Math.max(0, x(clip(Math.min(now, r.reset))) - x(clip(r.start)))} height={10} rx={5}
              fill={`color-mix(in srgb, ${r.color} 78%, transparent)`} />
            {r.agentFrom != null && r.agentFrom < t1 && (
              <rect x={x(clip(r.agentFrom))} y={cy - 9} width={Math.max(0, x(clip(r.reset)) - x(clip(r.agentFrom)))} height={18} rx={4}
                fill="url(#agx-agent-hatch)" stroke="var(--viz-axis)" strokeOpacity={0.35} />
            )}
          </>
        )}
      </g>

      {r.reset != null && r.reset <= t1 && (
        <ResetMarker x={x(r.reset)} cy={cy} color={r.color} hollow={r.estimate} label={`${r.estimate ? "≈ reset" : "reset"} ${resetLabel(r.reset, now)}`} sub={r.reset > now ? `za ${left(r.reset - now)}` : "teraz"} right={x(r.reset) > x(t1) - 130} />
      )}
      {r.reset != null && r.reset > t1 && (
        <g>
          <text x={x(t1) - 4} y={cy - 2} textAnchor="end" fontSize={11} fontWeight={600} fill="rgb(var(--foreground))" className="tabular-nums">
            {r.estimate ? "≈ reset" : "reset"} {dayFmt.format(r.reset)} {timeFmt.format(r.reset)} →
          </text>
          <text x={x(t1) - 4} y={cy + 12} textAnchor="end" fontSize={10} fill="var(--viz-axis)">za {left(r.reset - now)} · poza zakresem</text>
        </g>
      )}
      {r.reset == null && (
        <text x={x(now) + 10} y={cy + 4} fontSize={11} fontWeight={500} fill="rgb(var(--foreground))" opacity={0.75}>
          {w.state === "reset_predicted" ? "zresetowane — pełna pula do wykorzystania"
            : w.state === "idle" ? "nie wystartowało — odliczanie ruszy przy pierwszym użyciu" : "brak odczytu"}
        </text>
      )}
    </g>
  );
}

function ResetMarker({ x, cy, color, label, sub, right, hollow }: {
  x: number; cy: number; color: string; label: string; sub: string; right: boolean; hollow?: boolean;
}) {
  const tx = right ? x - 13 : x + 13;
  const anchor = right ? "end" : "start";
  return (
    <g>
      <line x1={x} x2={x} y1={cy - ROW_H / 2 + 4} y2={cy + ROW_H / 2 - 4} stroke={color} strokeWidth={2} strokeLinecap="round"
        strokeDasharray={hollow ? "3 3" : undefined} />
      {hollow ? (
        <circle cx={x} cy={cy} r={7} fill="var(--viz-surface)" stroke={color} strokeWidth={2.5} />
      ) : (
        <>
          <circle cx={x} cy={cy} r={8} fill={color} stroke="var(--viz-surface)" strokeWidth={2} />
          <circle cx={x} cy={cy} r={2.5} fill="var(--viz-surface)" />
        </>
      )}
      <text x={tx} y={cy - 2} textAnchor={anchor} fontSize={11.5} fontWeight={700} fill="rgb(var(--foreground))" className="tabular-nums">{label}</text>
      <text x={tx} y={cy + 12} textAnchor={anchor} fontSize={10.5} fill="var(--viz-axis)" className="tabular-nums">{sub}</text>
    </g>
  );
}

// "16:23" dziś, "jutro 09:10", dalej "wt., 22.12 13:36"
function resetLabel(t: number, now: number) {
  const dayKey = (v: number) => new Intl.DateTimeFormat("en-CA", { timeZone: TZ }).format(v);
  if (dayKey(t) === dayKey(now)) return timeFmt.format(t);
  if (dayKey(t) === dayKey(now + 24 * HOUR)) return `jutro ${timeFmt.format(t)}`;
  return `${dayFmt.format(t)} ${timeFmt.format(t)}`;
}

// Zawsze widoczna lista: co się kończy i kiedy — od najbliższego resetu
function UpcomingResets({ rows, now }: { rows: Row[]; now: number }) {
  const sorted = [...rows].sort((a, b) => (a.reset ?? Infinity) - (b.reset ?? Infinity));
  return (
    <ol className="mb-4 grid gap-2 sm:grid-cols-2 xl:grid-cols-3" aria-label="Kolejne resety">
      {sorted.map((r) => {
        const w = r.window;
        const soon = r.reset != null && r.reset - now <= 2 * HOUR;
        return (
          <li key={r.key} className={cn("flex items-center gap-3 rounded-md border border-border px-3 py-2", soon && "border-foreground/30 bg-muted/40")}>
            <span className="h-2.5 w-2.5 shrink-0 rounded-full" style={{ background: r.color }} />
            <div className="min-w-0 flex-1">
              <div className="truncate text-xs text-muted-foreground">{r.account} · <span className="text-foreground">{w.label}</span></div>
              <div className="text-sm font-semibold tabular-nums">
                {r.reset
                  ? <>{r.estimate ? "≈ reset" : "reset"} {resetLabel(r.reset, now)} <span className="font-normal text-muted-foreground">· za {left(r.reset - now)}</span></>
                  : <span className="font-normal text-muted-foreground">{w.state === "reset_predicted" ? "zresetowane — pełna pula" : w.state === "idle" ? "nie wystartowało — reset liczy się od 1. użycia" : "brak odczytu"}</span>}
              </div>
            </div>
            {r.estimate && <span className="text-[10px] text-muted-foreground">szacunek</span>}
            {w.remaining_percent != null && w.state === "active" && (
              <div className="text-right">
                <div className="text-sm font-semibold tabular-nums">{Math.round(w.remaining_percent)}%</div>
                <div className="text-[10px] text-muted-foreground">wolne</div>
              </div>
            )}
          </li>
        );
      })}
    </ol>
  );
}

function Legend({ accounts, night, rule }: { accounts: [string, string][]; night: boolean; rule: { lead: number; minRemaining: number } }) {
  return (
    <div className="mb-3 flex flex-wrap items-center gap-x-5 gap-y-1.5 text-xs text-muted-foreground">
      {accounts.map(([name, color]) => (
        <span key={name} className="flex items-center gap-1.5">
          <span className="h-2.5 w-2.5 rounded-full" style={{ background: color }} /> {name}
        </span>
      ))}
      <span className="flex items-center gap-1.5">
        <svg width="14" height="14" aria-hidden><circle cx="7" cy="7" r="5.5" fill="var(--viz-axis)" stroke="var(--viz-surface)" strokeWidth="1.5" /><circle cx="7" cy="7" r="2" fill="var(--viz-surface)" /></svg>
        reset
      </span>
      <span className="flex items-center gap-1.5">
        <svg width="18" height="12" aria-hidden><rect width="18" height="12" rx="3" fill="url(#agx-agent-hatch)" stroke="var(--viz-axis)" strokeOpacity="0.35" /></svg>
        start agenta ({rule.lead} min przed resetem, gdy ≥ {rule.minRemaining}% wolne)
      </span>
      {night && (
        <span className="flex items-center gap-1.5">
          <span className="h-3 w-4 rounded-sm" style={{ background: "var(--viz-grid)", opacity: 0.6 }} /> noc — praca agenta
        </span>
      )}
    </div>
  );
}

function Tip({ hover, t, now, width, height, rule }: {
  hover: { x: number; y: number; row: Row | null }; t: number; now: number; width: number; height: number;
  rule: { lead: number; minRemaining: number };
}) {
  const r = hover.row;
  const w = r?.window;
  const flip = hover.x > width - 260;
  // Dymek pod wierszem (nie zasłania znacznika resetu), przy dole wykresu — nad nim
  const rowBottom = AXIS_H + (Math.floor((hover.y - AXIS_H) / ROW_H) + 1) * ROW_H;
  const below = rowBottom + 150 < height + 120;
  return (
    <div className="pointer-events-none absolute z-10 min-w-56 rounded-md border border-border bg-surface p-2.5 text-xs shadow-md"
      style={{
        left: flip ? hover.x - 12 : hover.x + 12,
        top: below ? rowBottom + 2 : rowBottom - ROW_H - 2,
        transform: `${flip ? "translateX(-100%)" : ""} ${below ? "" : "translateY(-100%)"}`.trim() || undefined,
      }}>
      <div className="mb-1 text-muted-foreground">{fullFmt.format(t)}</div>
      {r && w && (
        <>
          <div className="flex items-center gap-1.5 font-medium">
            <span className="h-2 w-2 rounded-full" style={{ background: r.color }} /> {r.account} · {w.label}
          </div>
          {r.reset ? (
            <div className="mt-1 space-y-0.5">
              <Line k={r.estimate ? "Reset (szacunek)" : "Reset"} v={`${fullFmt.format(r.reset)}`} />
              <Line k="Do resetu" v={r.reset > now ? left(r.reset - now) : "teraz"} />
              <Line k="Wolne / zużyte" v={`${Math.round(w.remaining_percent ?? 0)}% / ${Math.round(w.used_percent ?? 0)}%`} />
              {r.agentFrom && <Line k="Start agenta" v={`od ${timeFmt.format(r.agentFrom)}`} />}
              {!r.agentFrom && (r.window.window_seconds ?? 0) <= 6 * 3600 && (
                <div className="text-muted-foreground">Agent nie ruszy: wolne poniżej {rule.minRemaining}%.</div>
              )}
            </div>
          ) : (
            <div className="mt-1 text-muted-foreground">Bez terminu resetu ({w.state === "idle" ? "okno nieużywane" : w.state === "reset_predicted" ? "już zresetowane" : "brak odczytu"}).</div>
          )}
        </>
      )}
    </div>
  );
}

function Line({ k, v }: { k: string; v: string }) {
  return (
    <div className="flex justify-between gap-4">
      <span className="text-muted-foreground">{k}</span>
      <span className="tabular-nums text-foreground">{v}</span>
    </div>
  );
}

function ResetTable({ rows, now }: { rows: Row[]; now: number }) {
  const sorted = [...rows].sort((a, b) => (a.reset ?? Infinity) - (b.reset ?? Infinity));
  return (
    <Table>
      <thead>
        <tr>
          <Th>Abonament</Th>
          <Th>Okno</Th>
          <Th>Reset</Th>
          <Th className="text-right">Za</Th>
          <Th className="text-right">Wolne</Th>
          <Th>Start agenta</Th>
        </tr>
      </thead>
      <tbody>
        {sorted.map((r) => (
          <tr key={r.key}>
            <Td><span className="mr-1.5 inline-block h-2 w-2 rounded-full" style={{ background: r.color }} />{r.account}</Td>
            <Td>{r.window.label}</Td>
            <Td>{r.reset ? `${r.estimate ? "≈ " : ""}${fullFmt.format(r.reset)}` : r.window.state === "idle" ? "nieużywane" : r.window.state === "reset_predicted" ? "zresetowane" : "—"}</Td>
            <Td className="text-right tabular-nums">{r.reset && r.reset > now ? left(r.reset - now) : "—"}</Td>
            <Td className="text-right tabular-nums">{r.window.remaining_percent == null ? "—" : `${Math.round(r.window.remaining_percent)}%`}</Td>
            <Td>{r.agentFrom ? timeFmt.format(r.agentFrom) : "—"}</Td>
          </tr>
        ))}
      </tbody>
    </Table>
  );
}
