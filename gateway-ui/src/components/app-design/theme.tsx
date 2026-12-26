"use client";

// Wspólne elementy dashboardu App design: palety, ikony, oceny, statusy zadań
import {
  Brain,
  Briefcase,
  Buildings,
  CheckCircle,
  Church,
  Circle,
  CircleNotch,
  Compass,
  Cpu,
  FileText,
  GameController,
  GraduationCap,
  Hammer,
  Heartbeat,
  type Icon,
  Lightning,
  MagnifyingGlass,
  MusicNotes,
  Palette,
  PencilSimpleLine,
  RocketLaunch,
  SealCheck,
  ShieldCheck,
  ShoppingBag,
  Sparkle,
  StackSimple,
  TestTube,
  Translate,
  UsersThree,
  Wallet,
  Warning,
  XCircle,
} from "@phosphor-icons/react";
import { type ReactNode, useEffect, useState } from "react";
import { api, type AppIdea, type IdeaTask, type SpecStatus, type TaskFit, type TaskKind, type TaskStatus } from "@/lib/api";
import { cn } from "@/lib/utils";

// ─── Palety ───────────────────────────────────────────────────────────────
export const PALETTES = [
  { id: "sunset", name: "Retro Sunset", swatch: ["#2a1745", "#ff6b9a", "#ff8a5b", "#ffd166"] },
  { id: "obsidian", name: "Obsidian Gold", swatch: ["#1f1c16", "#d8b36a", "#8fc1ad"] },
  { id: "fjord", name: "Nordic Fjord", swatch: ["#142639", "#8fd0f2", "#b5d6a4"] },
] as const;
export type PaletteId = (typeof PALETTES)[number]["id"];
const PALETTE_KEY = "agx-app-design-palette";

export function usePalette(): [PaletteId, (id: PaletteId) => void] {
  const [palette, setPalette] = useState<PaletteId>("sunset");
  useEffect(() => {
    const saved = localStorage.getItem(PALETTE_KEY) as PaletteId | null;
    if (saved && PALETTES.some((p) => p.id === saved)) setPalette(saved);
  }, []);
  const choose = (id: PaletteId) => {
    setPalette(id);
    localStorage.setItem(PALETTE_KEY, id);
  };
  return [palette, choose];
}

export function PalettePicker({ value, onChange }: { value: PaletteId; onChange: (id: PaletteId) => void }) {
  return (
    <div className="ad-panel flex items-center gap-1 rounded-xl p-1" role="radiogroup" aria-label="Paleta kolorów">
      <Palette weight="duotone" size={18} className="mx-2" style={{ color: "var(--ad-muted)" }} />
      {PALETTES.map((p) => (
        <button
          key={p.id}
          role="radio"
          aria-checked={value === p.id}
          onClick={() => onChange(p.id)}
          className={cn("flex items-center gap-2 rounded-lg px-2.5 py-1.5 text-xs font-medium", value === p.id && "ad-glow")}
          style={{ background: value === p.id ? "var(--ad-raised)" : "transparent" }}
        >
          <span className="flex">
            {p.swatch.map((c, i) => (
              <span key={c} className="h-3.5 w-3.5 rounded-full" style={{ background: c, marginLeft: i ? -4 : 0, border: "1.5px solid var(--ad-bg)" }} />
            ))}
          </span>
          {p.name}
        </button>
      ))}
    </div>
  );
}

// ─── Ikony: kategoria (po słowach kluczowych), rodzaj zadania, status ─────
const CATEGORY_ICONS: [RegExp, Icon][] = [
  [/agent|asystent|\bai\b/i, Brain],
  [/finans|portfel|budżet|kredyt/i, Wallet],
  [/nieruchom/i, Buildings],
  [/gr[ay]|game/i, GameController],
  [/eduk|nauk/i, GraduationCap],
  [/zdrow/i, Heartbeat],
  [/muzy/i, MusicNotes],
  [/sprzęt|iot|hardware|elektron/i, Cpu],
  [/zakup|handel|commerce|wymian/i, ShoppingBag],
  [/społecz|social|media/i, UsersThree],
  [/wiar|duchow|modlit/i, Church],
  [/prac|zatrudn/i, Briefcase],
  [/platform|saas|szablon/i, StackSimple],
  [/bezpiecz|tożsam|autent|blockchain/i, ShieldCheck],
  [/produktyw|organiz/i, Lightning],
  [/język|tłumacz|czytan/i, Translate],
];
export function categoryIcon(category: string): Icon {
  return CATEGORY_ICONS.find(([re]) => re.test(category))?.[1] ?? Sparkle;
}

export const KIND: Record<TaskKind, { label: string; icon: Icon }> = {
  spec: { label: "specyfikacja", icon: FileText },
  build: { label: "budowa", icon: Hammer },
  test: { label: "testy", icon: TestTube },
  review: { label: "przegląd", icon: MagnifyingGlass },
  deploy: { label: "wdrożenie", icon: RocketLaunch },
  research: { label: "research", icon: Compass },
};
export const FIT: Record<TaskFit, string> = { any: "dowolne", claude: "Claude Code", chatgpt: "Codex" };
// Kolory statusów zarezerwowane (good/warn/bad) i zawsze z ikoną + etykietą
export const STATUS: Record<TaskStatus, { label: string; icon: Icon; color: string }> = {
  queued: { label: "do zrobienia", icon: Circle, color: "var(--ad-muted)" },
  in_progress: { label: "w toku", icon: CircleNotch, color: "var(--ad-accent)" },
  blocked: { label: "zablokowane", icon: Warning, color: "var(--ad-warn)" },
  done: { label: "zrobione", icon: CheckCircle, color: "var(--ad-good)" },
  dropped: { label: "porzucone", icon: XCircle, color: "var(--ad-bad)" },
};
export const SPEC_STATUS: Record<SpecStatus, { label: string; icon: Icon; color: string }> = {
  draft: { label: "propozycja do akceptacji", icon: PencilSimpleLine, color: "var(--ad-accent)" },
  accepted: { label: "zaakceptowana", icon: SealCheck, color: "var(--ad-good)" },
  rejected: { label: "do poprawy", icon: Warning, color: "var(--ad-warn)" },
};

export function tier(score: number | null) {
  if (score == null) return { label: "bez oceny", hot: false };
  if (score >= 60) return { label: "wysoka", hot: true };
  if (score >= 35) return { label: "średnia", hot: false };
  return { label: "niska", hot: false };
}

export const isDup = (i: Pick<AppIdea, "notes">) => (/duplikat/i.test(i.notes) ? 1 : 0);
export const ideaHref = (key: string) => `/app-design/${encodeURIComponent(key)}`;

export function ScoreMeter({ score, wide }: { score: number | null; wide?: boolean }) {
  const t = tier(score);
  return (
    <div className="flex items-center gap-2.5">
      <span className={cn("w-8 text-right text-base font-semibold tabular-nums", t.hot && "ad-neon")}>{score ?? "—"}</span>
      <div className={cn("h-1.5 overflow-hidden rounded-full", wide ? "w-40" : "w-24")} style={{ background: "var(--ad-border)" }} aria-hidden>
        {score != null && (
          <div
            className="h-full rounded-full"
            style={{
              width: `${score}%`,
              background: t.hot ? "var(--ad-accent)" : "color-mix(in srgb, var(--ad-accent) 55%, var(--ad-border))",
              boxShadow: t.hot ? "0 0 10px rgb(var(--ad-glow) / 0.7)" : undefined,
            }}
          />
        )}
      </div>
      <span className="text-xs" style={{ color: "var(--ad-muted)" }}>{t.label}</span>
    </div>
  );
}

export function Block({ title, children, accent, warn }: { title: string; children: ReactNode; accent?: boolean; warn?: boolean }) {
  return (
    <div
      className="rounded-lg p-3"
      style={{
        background: "var(--ad-surface)",
        border: `1px solid ${warn ? "var(--ad-warn)" : accent ? "color-mix(in srgb, var(--ad-accent) 45%, var(--ad-border))" : "var(--ad-border)"}`,
      }}
    >
      <p className="mb-1 flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-wider" style={{ color: warn ? "var(--ad-warn)" : accent ? "var(--ad-accent)" : "var(--ad-muted)" }}>
        {warn ? <Warning weight="duotone" size={14} /> : accent ? <Brain weight="duotone" size={14} /> : null}
        {title}
      </p>
      <p className="whitespace-pre-line leading-relaxed">{children}</p>
    </div>
  );
}

export function Alerts({ error, notice }: { error: string | null; notice: string | null }) {
  return (
    <>
      {error && (
        <div className="mb-4 flex items-start gap-2 rounded-lg px-3 py-2 text-sm" style={{ border: "1px solid var(--ad-bad)", color: "var(--ad-bad)" }}>
          <Warning weight="duotone" size={18} className="mt-0.5 shrink-0" />
          {error}
        </div>
      )}
      {notice && (
        <div className="mb-4 flex items-start gap-2 rounded-lg px-3 py-2 text-sm" style={{ border: "1px solid var(--ad-good)" }}>
          <CheckCircle weight="duotone" size={18} className="mt-0.5 shrink-0" style={{ color: "var(--ad-good)" }} />
          {notice}
        </div>
      )}
    </>
  );
}

// ─── Lista zadań pomysłu ze zmianą statusu (zapis wraca do arkusza) ───────
export function TaskList({ tasks, onChanged, onError }: { tasks: IdeaTask[]; onChanged: () => void; onError: (m: string) => void }) {
  const setStatus = async (task: IdeaTask, status: TaskStatus) => {
    try {
      const r = await api<{ sheet_error?: string }>(`/api/tasks/${task.id}`, { method: "PATCH", json: { status } });
      if (r.sheet_error) onError(`Status zapisany w AGX, ale nie w arkuszu: ${r.sheet_error}`);
      onChanged();
    } catch (e) {
      onError((e as Error).message);
    }
  };

  if (!tasks.length) {
    return <p className="text-sm" style={{ color: "var(--ad-muted)" }}>Brak zadań — dopisz je na karcie „Zadania” w arkuszu albo zaimportuj ocenę.</p>;
  }
  return (
    <ul className="space-y-2">
      {tasks.map((t) => {
        const K = KIND[t.kind];
        const S = STATUS[t.status];
        return (
          <li key={t.id} className="rounded-lg p-3" style={{ background: "var(--ad-surface)", border: "1px solid var(--ad-border)" }}>
            <div className="flex flex-wrap items-center gap-2">
              <K.icon weight="duotone" size={18} style={{ color: "var(--ad-accent)" }} />
              <span className="font-medium">{t.title}</span>
              <span className="font-mono text-[11px]" style={{ color: "var(--ad-muted)" }}>{t.key}</span>
              <span className="ml-auto flex items-center gap-1.5 text-xs" style={{ color: S.color }}>
                <S.icon weight="duotone" size={16} />
                <select
                  className="bg-transparent text-xs outline-none"
                  style={{ color: S.color }}
                  value={t.status}
                  onClick={(e) => e.stopPropagation()}
                  onChange={(e) => setStatus(t, e.target.value as TaskStatus)}
                  aria-label="Status zadania"
                >
                  {Object.entries(STATUS).map(([k, v]) => <option key={k} value={k} style={{ color: "#000" }}>{v.label}</option>)}
                </select>
              </span>
            </div>
            {t.description && <p className="mt-1.5 whitespace-pre-line text-xs leading-relaxed" style={{ color: "var(--ad-muted)" }}>{t.description}</p>}
            <p className="mt-2 flex flex-wrap gap-x-3 text-[11px]" style={{ color: "var(--ad-muted)" }}>
              <span>{K.label}</span>
              <span>rozmiar {t.effort}</span>
              <span>{FIT[t.fit]}</span>
              <span>priorytet {t.priority}</span>
            </p>
          </li>
        );
      })}
    </ul>
  );
}
