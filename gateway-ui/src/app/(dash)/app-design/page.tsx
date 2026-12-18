"use client";

import {
  ArrowRight,
  ArrowsClockwise,
  Brain,
  CaretDown,
  FileText,
  FunnelSimple,
  Hammer,
  LinkSimple,
  RocketLaunch,
  Sparkle,
  Table as TableIcon,
  UploadSimple,
} from "@phosphor-icons/react";
import Link from "next/link";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  Alerts,
  Block,
  categoryIcon,
  ideaHref,
  isDup,
  PalettePicker,
  ScoreMeter,
  SPEC_STATUS,
  STATUS,
  TaskList,
  usePalette,
} from "@/components/app-design/theme";
import { api, type AppIdea, type AssessBatch, type Backlog, type IdeaTask, type ImportResult } from "@/lib/api";
import { cn } from "@/lib/utils";

type Sort = "score" | "id" | "tasks";

// ─── Strona ───────────────────────────────────────────────────────────────
export default function AppDesignPage() {
  const [palette, choosePalette] = usePalette();
  const [data, setData] = useState<Backlog | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    try {
      setData(await api<Backlog>("/api/backlog"));
    } catch (e) {
      setError((e as Error).message);
    }
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  const run = async (fn: () => Promise<string | void>) => {
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const msg = await fn();
      if (msg) setNotice(msg);
      await load();
    } catch (e) {
      setError((e as Error).message);
      await load();
    } finally {
      setBusy(false);
    }
  };

  const sync = () =>
    run(async () => {
      const r = await api<{ ideas: number; tasks: number }>("/api/backlog/sync", { method: "POST" });
      return `Zsynchronizowano: ${r.ideas} pomysłów, ${r.tasks} zadań`;
    });

  const importFile = (file: File) =>
    run(async () => {
      let payload: unknown;
      try {
        payload = JSON.parse(await file.text());
      } catch {
        throw new Error("Plik nie jest poprawnym JSON-em");
      }
      const r = await api<ImportResult>("/api/backlog/import", { method: "POST", json: payload });
      return (
        `Zaimportowano oceny ${r.matched} pomysłów i ${r.tasks_added} nowych zadań` +
        (r.tasks_skipped ? ` (${r.tasks_skipped} już było)` : "") +
        (r.specs ? `, ${r.specs} specyfikacji` : "") +
        (r.unmatched.length ? `. Nie znaleziono w arkuszu: ${r.unmatched.join(", ")}` : "")
      );
    });

  // Ocena AI brakujących — po kilka na wywołanie, żeby pokazywać postęp i nie trzymać długiego żądania
  const [progress, setProgress] = useState<string | null>(null);
  const assessMissing = () =>
    run(async () => {
      let done = 0;
      const errors: string[] = [];
      for (let round = 0; round < 20; round++) {
        const r = await api<AssessBatch>("/api/backlog/assess-missing?limit=3", { method: "POST" });
        done += r.assessed.length;
        errors.push(...r.errors);
        setProgress(`Ocenianie przez AI… ${done} gotowych, zostało ${r.remaining}`);
        await load();
        if (!r.remaining || !r.assessed.length) break;
      }
      setProgress(null);
      if (errors.length && !done) throw new Error(errors[0]);
      return `AI oceniło ${done} pomysłów` + (errors.length ? ` · błędy: ${errors.slice(0, 3).join("; ")}` : "");
    }).finally(() => setProgress(null));

  const source = data?.source ?? null;
  const unrated = data?.ideas.filter((i) => i.market_score == null).length ?? 0;

  return (
    <div className="app-design -m-2 rounded-xl p-5 sm:p-7" data-palette={palette}>
      <header className="mb-6 flex flex-wrap items-end justify-between gap-4">
        <div>
          <p className="text-[11px] font-semibold uppercase tracking-[0.25em]" style={{ color: "var(--ad-muted)" }}>
            Bank pomysłów · Webaby
          </p>
          <h1 className="mt-1 flex items-center gap-2 text-2xl font-semibold tracking-tight">
            <Sparkle weight="duotone" className="ad-neon" size={26} />
            App design
          </h1>
          <p className="mt-1 max-w-2xl text-sm" style={{ color: "var(--ad-muted)" }}>
            Backlog aplikacji z arkusza Google z oceną szans rynkowych (Claude / AI bramki), specyfikacjami do akceptacji i rozbiciem na zadania, które
            wykorzystują kończące się okna limitów abonamentów.
          </p>
        </div>
        <PalettePicker value={palette} onChange={choosePalette} />
      </header>

      <Alerts error={error} notice={progress ?? notice} />

      {!data ? (
        <p className="text-sm" style={{ color: "var(--ad-muted)" }}>Ładowanie…</p>
      ) : !source ? (
        <ConnectPanel onDone={(msg) => run(async () => msg)} />
      ) : (
        <>
          <SourceBar source={source} busy={busy} unrated={unrated} onAssess={assessMissing} onSync={sync} onImport={importFile} onReconnect={() => run(async () => {
            await api("/api/backlog/source", { method: "DELETE" });
            return "Odłączono arkusz — połącz go ponownie poniżej";
          })} />
          <Kpis ideas={data.ideas} />
          <IdeasTable ideas={data.ideas} onChanged={load} onError={setError} />
        </>
      )}
    </div>
  );
}

// ─── Połączenie z arkuszem ────────────────────────────────────────────────
function ConnectPanel({ onDone }: { onDone: (msg: string) => void }) {
  const [url, setUrl] = useState("");
  const [file, setFile] = useState<File | null>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  const connect = async () => {
    if (!file) return;
    setBusy(true);
    setErr(null);
    try {
      const r = await api<{ source: { sa_email: string; last_error: string | null }; sync: { ideas: number } | null }>(
        "/api/backlog/source",
        { method: "PUT", json: { sheet_url: url, service_account: await file.text() } },
      );
      onDone(
        r.sync
          ? `Połączono — ${r.sync.ideas} pomysłów w dashboardzie`
          : `Zapisano. Teraz udostępnij arkusz adresowi ${r.source.sa_email} (Edytor) i kliknij „Synchronizuj”`,
      );
    } catch (e) {
      setErr((e as Error).message);
    } finally {
      setBusy(false);
    }
  };

  const steps = [
    {
      title: "Utwórz konto serwisowe Google",
      body: (
        <>
          W <a className="underline" style={{ color: "var(--ad-accent)" }} href="https://console.cloud.google.com/apis/library/sheets.googleapis.com" target="_blank" rel="noreferrer">Google Cloud Console</a>{" "}
          włącz <b>Google Sheets API</b>, potem w <a className="underline" style={{ color: "var(--ad-accent)" }} href="https://console.cloud.google.com/iam-admin/serviceaccounts" target="_blank" rel="noreferrer">Service Accounts</a>{" "}
          utwórz konto (bez ról) → Keys → Add key → JSON. Pobierze się plik z kluczem.
        </>
      ),
    },
    {
      title: "Wskaż arkusz i plik klucza",
      body: (
        <div className="mt-2 grid gap-2 sm:grid-cols-[1fr_auto_auto]">
          <input className="ad-input" placeholder="Link do arkusza Google (https://docs.google.com/spreadsheets/d/…)" value={url} onChange={(e) => setUrl(e.target.value)} />
          <label className="ad-btn cursor-pointer">
            <UploadSimple weight="duotone" size={16} />
            {file ? file.name : "Plik klucza JSON"}
            <input type="file" accept="application/json,.json" className="hidden" onChange={(e) => setFile(e.target.files?.[0] ?? null)} />
          </label>
          <button className="ad-btn ad-btn-primary" disabled={busy || !file || url.length < 20} onClick={connect}>
            <LinkSimple weight="bold" size={16} />
            Połącz
          </button>
        </div>
      ),
    },
    {
      title: "Udostępnij arkusz kontu serwisowemu",
      body: <>W arkuszu: Udostępnij → wklej adres konta serwisowego (…@….iam.gserviceaccount.com) → Edytor. Klucz jest szyfrowany i nigdy nie wraca do przeglądarki.</>,
    },
  ];

  return (
    <section className="ad-panel rounded-xl p-5">
      <h2 className="flex items-center gap-2 text-base font-semibold">
        <TableIcon weight="duotone" size={20} className="ad-neon" /> Połącz arkusz z pomysłami
      </h2>
      <ol className="mt-4 space-y-4">
        {steps.map((s, i) => (
          <li key={s.title} className="flex gap-3">
            <span className="flex h-6 w-6 shrink-0 items-center justify-center rounded-full text-xs font-semibold" style={{ background: "var(--ad-raised)", border: "1px solid var(--ad-border)" }}>
              {i + 1}
            </span>
            <div className="min-w-0 flex-1 text-sm">
              <p className="font-medium">{s.title}</p>
              <div style={{ color: "var(--ad-muted)" }}>{s.body}</div>
            </div>
          </li>
        ))}
      </ol>
      {err && <p className="mt-3 text-sm" style={{ color: "var(--ad-bad)" }}>{err}</p>}
    </section>
  );
}

function SourceBar({
  source, busy, unrated, onAssess, onSync, onImport, onReconnect,
}: {
  source: NonNullable<Backlog["source"]>;
  busy: boolean;
  unrated: number;
  onAssess: () => void;
  onSync: () => void;
  onImport: (f: File) => void;
  onReconnect: () => void;
}) {
  const input = useRef<HTMLInputElement>(null);
  return (
    <section className="ad-panel mb-5 flex flex-wrap items-center gap-3 rounded-xl px-4 py-3 text-sm">
      <TableIcon weight="duotone" size={20} style={{ color: "var(--ad-accent)" }} />
      <div className="min-w-0 flex-1">
        <a href={source.sheet_url} target="_blank" rel="noreferrer" className="font-medium hover:underline">
          Arkusz{source.ideas_tab ? ` · karta „${source.ideas_tab}”` : ""}
        </a>
        <p className="truncate text-xs" style={{ color: source.last_error ? "var(--ad-warn)" : "var(--ad-muted)" }}>
          {source.last_error
            ? `${source.last_error} — konto: ${source.sa_email}`
            : source.last_sync_at
              ? `Zsynchronizowano ${new Date(source.last_sync_at).toLocaleString("pl-PL")} · co 10 min automatycznie`
              : "Jeszcze nie zsynchronizowano"}
        </p>
      </div>
      <button className="ad-btn" disabled={busy} onClick={onSync}>
        <ArrowsClockwise weight="bold" size={16} className={busy ? "animate-spin" : ""} /> Synchronizuj
      </button>
      {unrated > 0 && (
        <button className="ad-btn ad-btn-primary" disabled={busy} onClick={onAssess} title="Ocena szans rynkowych przez AI bramki (Twoje klucze API, koszt w aplikacji agx-app-design)">
          <Brain weight="duotone" size={16} /> Oceń AI brakujące ({unrated})
        </button>
      )}
      <button className="ad-btn" disabled={busy} onClick={() => input.current?.click()} title="Plik JSON z ocenami i zadaniami przygotowany przez Claude'a">
        <UploadSimple weight="duotone" size={16} /> Importuj oceny
      </button>
      <input
        ref={input}
        type="file"
        accept="application/json,.json"
        className="hidden"
        onChange={(e) => {
          const f = e.target.files?.[0];
          if (f) onImport(f);
          e.target.value = "";
        }}
      />
      <button className="ad-btn" disabled={busy} onClick={onReconnect} title="Odłącz i połącz ponownie (inny arkusz lub klucz)">
        <LinkSimple weight="bold" size={16} /> Zmień
      </button>
    </section>
  );
}

// ─── KPI ──────────────────────────────────────────────────────────────────
function Kpis({ ideas }: { ideas: AppIdea[] }) {
  const rated = ideas.filter((i) => i.market_score != null);
  const ai = ideas.filter((i) => i.ai_native).length;
  const top = rated.reduce<AppIdea | null>((b, i) => (!b || (i.market_score ?? 0) > (b.market_score ?? 0) ? i : b), null);
  const tasks = ideas.flatMap((i) => i.tasks);
  const open = tasks.filter((t) => t.status === "queued" || t.status === "in_progress").length;
  const done = tasks.filter((t) => t.status === "done").length;
  const tiles = [
    { label: "Pomysły", value: String(ideas.length), sub: `${rated.length} ocenionych`, icon: Sparkle },
    { label: "Z AI w rdzeniu", value: String(ai), sub: ideas.length ? `${Math.round((ai / ideas.length) * 100)}% backlogu` : "—", icon: Brain },
    { label: "Najwyższa szansa", value: top ? `${top.market_score}` : "—", sub: top ? top.title : "brak ocen", icon: RocketLaunch, hot: true },
    { label: "Zadania", value: `${open}`, sub: `otwarte · ${done} zrobionych z ${tasks.length}`, icon: Hammer },
  ];
  return (
    <section className="mb-5 grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
      {tiles.map((t) => (
        <div key={t.label} className={cn("ad-panel rounded-xl p-4", t.hot && top && "ad-glow")}>
          <div className="flex items-center justify-between text-xs" style={{ color: "var(--ad-muted)" }}>
            {t.label}
            <t.icon weight="duotone" size={20} style={{ color: t.hot ? "var(--ad-accent)" : "var(--ad-muted)" }} />
          </div>
          <p className={cn("mt-1 text-3xl font-semibold tabular-nums", t.hot && top && "ad-neon")}>{t.value}</p>
          <p className="truncate text-xs" style={{ color: "var(--ad-muted)" }} title={t.sub}>{t.sub}</p>
        </div>
      ))}
    </section>
  );
}

// ─── Tabela pomysłów ──────────────────────────────────────────────────────
function IdeasTable({ ideas, onChanged, onError }: { ideas: AppIdea[]; onChanged: () => void; onError: (m: string) => void }) {
  const [query, setQuery] = useState("");
  const [category, setCategory] = useState("");
  const [aiOnly, setAiOnly] = useState(false);
  const [sort, setSort] = useState<Sort>("score");
  const [open, setOpen] = useState<string | null>(null);

  const categories = useMemo(() => [...new Set(ideas.map((i) => i.category).filter(Boolean))].sort(), [ideas]);
  const rows = useMemo(() => {
    const q = query.trim().toLowerCase();
    const out = ideas.filter(
      (i) =>
        (!q || `${i.title} ${i.description} ${i.idea_key} ${i.audience}`.toLowerCase().includes(q)) &&
        (!category || i.category === category) &&
        (!aiOnly || i.ai_native),
    );
    const by: Record<Sort, (a: AppIdea, b: AppIdea) => number> = {
      // duplikaty (wg „Uwagi”) pod oryginałami — mają tę samą ocenę, nie powinny zasłaniać listy
      score: (a, b) => isDup(a) - isDup(b) || (b.market_score ?? -1) - (a.market_score ?? -1) || a.row_no - b.row_no,
      id: (a, b) => a.row_no - b.row_no,
      tasks: (a, b) => b.tasks.length - a.tasks.length || (b.market_score ?? -1) - (a.market_score ?? -1),
    };
    return out.sort(by[sort]);
  }, [ideas, query, category, aiOnly, sort]);

  if (!ideas.length) {
    return (
      <section className="ad-panel rounded-xl p-8 text-center text-sm" style={{ color: "var(--ad-muted)" }}>
        Arkusz nie ma jeszcze pomysłów albo nie był synchronizowany.
      </section>
    );
  }

  return (
    <section className="ad-panel overflow-hidden rounded-xl">
      <div className="flex flex-wrap items-center gap-2 border-b px-4 py-3" style={{ borderColor: "var(--ad-border)" }}>
        <FunnelSimple weight="duotone" size={18} style={{ color: "var(--ad-muted)" }} />
        <input className="ad-input w-56" placeholder="Szukaj w tytułach i opisach…" value={query} onChange={(e) => setQuery(e.target.value)} />
        <select className="ad-input" value={category} onChange={(e) => setCategory(e.target.value)} aria-label="Kategoria">
          <option value="">Wszystkie kategorie</option>
          {categories.map((c) => <option key={c} value={c}>{c}</option>)}
        </select>
        <label className="flex cursor-pointer items-center gap-2 text-sm">
          <input type="checkbox" checked={aiOnly} onChange={(e) => setAiOnly(e.target.checked)} style={{ accentColor: "var(--ad-accent)" }} />
          Tylko AI
        </label>
        <select className="ad-input ml-auto" value={sort} onChange={(e) => setSort(e.target.value as Sort)} aria-label="Sortowanie">
          <option value="score">Sortuj: szansa rynkowa</option>
          <option value="id">Sortuj: kolejność w arkuszu</option>
          <option value="tasks">Sortuj: liczba zadań</option>
        </select>
        <span className="text-xs tabular-nums" style={{ color: "var(--ad-muted)" }}>{rows.length} / {ideas.length}</span>
      </div>

      <div className="overflow-x-auto">
        <table className="w-full min-w-[900px] text-sm">
          <thead>
            <tr className="text-left text-[11px] uppercase tracking-wider" style={{ color: "var(--ad-muted)" }}>
              <th className="px-4 py-2.5 font-medium">Pomysł</th>
              <th className="px-3 py-2.5 font-medium">Kategoria</th>
              <th className="px-3 py-2.5 font-medium">Szansa rynkowa</th>
              <th className="px-3 py-2.5 font-medium">MVP</th>
              <th className="px-3 py-2.5 font-medium">Specyfikacja</th>
              <th className="px-3 py-2.5 font-medium">Zadania</th>
              <th className="px-3 py-2.5 font-medium">Serwer</th>
              <th className="w-8" />
            </tr>
          </thead>
          <tbody>
            {rows.map((idea) => (
              <IdeaRow
                key={idea.idea_key}
                idea={idea}
                open={open === idea.idea_key}
                onToggle={() => setOpen(open === idea.idea_key ? null : idea.idea_key)}
                onChanged={onChanged}
                onError={onError}
              />
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}

function TaskProgress({ tasks }: { tasks: IdeaTask[] }) {
  if (!tasks.length) return <span style={{ color: "var(--ad-muted)" }}>—</span>;
  const done = tasks.filter((t) => t.status === "done").length;
  const active = tasks.some((t) => t.status === "in_progress");
  return (
    <div className="flex items-center gap-2">
      <div className="flex gap-0.5" aria-label={`${done} z ${tasks.length} zrobionych`}>
        {tasks.map((t) => (
          <span key={t.id} className="h-2.5 w-1.5 rounded-sm" title={`${t.title} — ${STATUS[t.status].label}`} style={{ background: t.status === "done" ? "var(--ad-good)" : t.status === "in_progress" ? "var(--ad-accent)" : "var(--ad-border)" }} />
        ))}
      </div>
      <span className="whitespace-nowrap text-xs tabular-nums" style={{ color: "var(--ad-muted)" }}>
        {done}/{tasks.length}{active ? " · w toku" : ""}
      </span>
    </div>
  );
}

function IdeaRow({
  idea, open, onToggle, onChanged, onError,
}: {
  idea: AppIdea;
  open: boolean;
  onToggle: () => void;
  onChanged: () => void;
  onError: (m: string) => void;
}) {
  const CatIcon = categoryIcon(idea.category || idea.title);
  const duplicate = isDup(idea) === 1;
  return (
    <>
      <tr className="ad-row cursor-pointer border-t align-middle" style={{ borderColor: "var(--ad-border)", opacity: duplicate ? 0.6 : 1 }} onClick={onToggle}>
        <td className="px-4 py-3">
          <div className="flex items-center gap-3">
            <span className="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg" style={{ background: "var(--ad-raised)", border: "1px solid var(--ad-border)" }}>
              <CatIcon weight="duotone" size={20} style={{ color: idea.ai_native ? "var(--ad-accent)" : "var(--ad-muted)" }} />
            </span>
            <div className="min-w-0">
              <div className="flex flex-wrap items-center gap-2">
                <Link href={ideaHref(idea.idea_key)} className="font-medium hover:underline" onClick={(e) => e.stopPropagation()}>
                  {idea.title}
                </Link>
                {idea.ai_native && (
                  <span className="rounded-full px-1.5 py-px text-[10px] font-bold tracking-wider" style={{ color: "var(--ad-bg)", background: "var(--ad-accent-2)", boxShadow: "0 0 10px rgb(var(--ad-glow-2) / 0.5)" }}>
                    AI
                  </span>
                )}
                {idea.status && (
                  <span className="rounded-full px-2 py-px text-[11px]" style={{ border: "1px solid var(--ad-border)", color: "var(--ad-muted)" }}>{idea.status}</span>
                )}
              </div>
              <p className="truncate text-xs" style={{ color: "var(--ad-muted)" }}>
                <span className="font-mono">{idea.idea_key}</span>
                {idea.audience && ` · ${idea.audience}`}
                {duplicate && " · duplikat"}
              </p>
            </div>
          </div>
        </td>
        <td className="px-3 py-3 text-xs" style={{ color: "var(--ad-muted)" }}>{idea.category || "—"}</td>
        <td className="px-3 py-3"><ScoreMeter score={idea.market_score} /></td>
        <td className="px-3 py-3 font-mono text-xs">{idea.mvp_size || "—"}</td>
        <td className="px-3 py-3"><SpecBadge idea={idea} /></td>
        <td className="px-3 py-3"><TaskProgress tasks={idea.tasks} /></td>
        <td className="whitespace-nowrap px-3 py-3 text-xs" style={{ color: idea.target_server ? "var(--ad-text)" : "var(--ad-muted)" }}>
          {idea.target_server || "nie wskazano"}
        </td>
        <td className="pr-4">
          <CaretDown size={16} weight="bold" className={cn("transition-transform", open && "rotate-180")} style={{ color: "var(--ad-muted)" }} />
        </td>
      </tr>
      {open && (
        <tr style={{ background: "color-mix(in srgb, var(--ad-bg) 60%, transparent)" }}>
          <td colSpan={8} className="px-4 pb-5 pt-2">
            <IdeaDetails idea={idea} onChanged={onChanged} onError={onError} />
          </td>
        </tr>
      )}
    </>
  );
}

function SpecBadge({ idea }: { idea: AppIdea }) {
  if (!idea.spec_status) {
    return (
      <Link href={ideaHref(idea.idea_key)} onClick={(e) => e.stopPropagation()} className="text-xs hover:underline" style={{ color: "var(--ad-muted)" }}>
        brak — utwórz
      </Link>
    );
  }
  const S = SPEC_STATUS[idea.spec_status];
  return (
    <Link href={ideaHref(idea.idea_key)} onClick={(e) => e.stopPropagation()} className="flex items-center gap-1.5 whitespace-nowrap text-xs hover:underline" style={{ color: S.color }}>
      <S.icon weight="duotone" size={16} /> {S.label}
    </Link>
  );
}

function IdeaDetails({ idea, onChanged, onError }: { idea: AppIdea; onChanged: () => void; onError: (m: string) => void }) {
  const [server, setServer] = useState(idea.target_server);
  const [saving, setSaving] = useState(false);

  const saveServer = async () => {
    setSaving(true);
    try {
      await api(`/api/backlog/ideas/${encodeURIComponent(idea.idea_key)}`, { method: "PATCH", json: { target_server: server } });
      onChanged();
    } catch (e) {
      onError((e as Error).message);
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="grid gap-5 lg:grid-cols-[minmax(0,2fr)_minmax(0,3fr)]">
      <div className="space-y-4 text-sm">
        <Link href={ideaHref(idea.idea_key)} className="ad-btn ad-btn-primary w-fit">
          <FileText weight="duotone" size={16} /> Karta aplikacji i specyfikacja <ArrowRight weight="bold" size={14} />
        </Link>
        <Block title="Opis z arkusza">{idea.description || "—"}</Block>
        {idea.rationale && (
          <Block title="Ocena szans" accent>
            {idea.rationale}
          </Block>
        )}
        {idea.notes && <Block title="Uwagi" warn={/duplikat|skopiowan|błęd/i.test(idea.notes)}>{idea.notes}</Block>}
        <div>
          <p className="mb-1 text-[11px] font-semibold uppercase tracking-wider" style={{ color: "var(--ad-muted)" }}>Serwer docelowy</p>
          <div className="flex gap-2">
            <input className="ad-input flex-1" placeholder="np. nazwa serwera / domena — deploy tylko tam" value={server} onChange={(e) => setServer(e.target.value)} onClick={(e) => e.stopPropagation()} />
            <button className="ad-btn" disabled={saving || server === idea.target_server} onClick={saveServer}>Zapisz</button>
          </div>
        </div>
      </div>
      <div>
        <p className="mb-2 text-[11px] font-semibold uppercase tracking-wider" style={{ color: "var(--ad-muted)" }}>
          Zadania ({idea.tasks.length})
        </p>
        <TaskList tasks={idea.tasks} onChanged={onChanged} onError={onError} />
      </div>
    </div>
  );
}
