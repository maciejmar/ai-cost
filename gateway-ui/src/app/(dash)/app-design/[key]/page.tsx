"use client";

import {
  ArrowCounterClockwise,
  ArrowLeft,
  Brain,
  CheckCircle,
  DownloadSimple,
  Eye,
  FileText,
  MagicWand,
  PencilSimple,
  Play,
  PushPin,
  Robot,
  SealCheck,
  UploadSimple,
  UsersThree,
  Warning,
} from "@phosphor-icons/react";
import Link from "next/link";
import { useParams } from "next/navigation";
import { useCallback, useEffect, useRef, useState } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import {
  Alerts,
  Block,
  categoryIcon,
  PalettePicker,
  ScoreMeter,
  SPEC_STATUS,
  TaskList,
  usePalette,
} from "@/components/app-design/theme";
import { api, type AppSpec, type Assessment, type IdeaCard } from "@/lib/api";
import { cn } from "@/lib/utils";

const SOURCE_LABEL: Record<AppSpec["source"], string> = {
  claude: "przygotował Claude",
  ai: "wygenerowało AI bramki",
  user: "Twoja wersja",
};

export default function IdeaPage() {
  const { key } = useParams<{ key: string }>();
  const ideaKey = decodeURIComponent(key);
  const [palette, choosePalette] = usePalette();
  const [card, setCard] = useState<IdeaCard | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [editing, setEditing] = useState<string | null>(null); // treść w edytorze
  const [preview, setPreview] = useState(false);
  const [feedback, setFeedback] = useState<string | null>(null); // formularz „do poprawy”
  const upload = useRef<HTMLInputElement>(null);
  const base = `/api/backlog/ideas/${encodeURIComponent(ideaKey)}`;

  const load = useCallback(async () => {
    try {
      const c = await api<IdeaCard>(base);
      setCard(c);
      if (c.spec_job?.state === "error") setError(c.spec_job.error);
      return c;
    } catch (e) {
      setError((e as Error).message);
      return null;
    }
  }, [base]);

  useEffect(() => {
    load();
  }, [load]);

  // Generowanie specyfikacji trwa w tle (1–3 min) — strona sama dociąga wynik, bez odświeżania
  const generating = card?.spec_job?.state === "running";
  useEffect(() => {
    if (!generating) return;
    const t = setInterval(async () => {
      const c = await load();
      if (c && !c.spec_job && c.spec)
        setNotice("AI przygotowało nową wersję specyfikacji — przejrzyj i zaakceptuj albo odeślij do poprawy");
    }, 3000);
    return () => clearInterval(t);
  }, [generating, load]);

  const run = async (label: string, fn: () => Promise<string | void>) => {
    setBusy(label);
    setError(null);
    setNotice(null);
    try {
      const msg = await fn();
      if (msg) setNotice(msg);
      await load();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(null);
    }
  };

  const assess = () =>
    run("assess", async () => {
      const r = await api<Assessment>(`${base}/assess`, { method: "POST" });
      return `Nowa ocena AI: ${r.market_score}/100 — zapisana w arkuszu`;
    });

  const generate = () =>
    run("generate", async () => {
      await api(`${base}/spec/generate`, { method: "POST" });
      return "AI pisze specyfikację (zwykle 1–3 min) — pojawi się tu sama";
    });

  const save = (markdown: string, msg: string) =>
    run("save", async () => {
      await api(`${base}/spec`, { method: "PUT", json: { markdown } });
      setEditing(null);
      return msg;
    });

  const setStatus = (status: AppSpec["status"], fb = "") =>
    run("status", async () => {
      await api(`${base}/spec/status`, { method: "POST", json: { status, feedback: fb } });
      setFeedback(null);
      return status === "accepted"
        ? "Specyfikacja zaakceptowana — zadania budowy tej aplikacji mogą ruszyć"
        : status === "rejected"
          ? "Zapisano uwagi — kliknij „Popraw z AI” albo wgraj własną wersję"
          : "Specyfikacja wróciła do szkicu";
    });

  const startAgent = (when: "now" | "queue") =>
    run("agent", async () => {
      const r = await api<{ created: boolean; agent_off: boolean; live: boolean }>(`${base}/agent`, { method: "POST", json: { when } });
      const what = r.created ? "Dodano zadanie budowy i postawiono je na początku kolejki" : "Zadanie budowy jest teraz pierwsze w kolejce";
      if (r.agent_off) return `${what}. Agent jest wyłączony — włącz go w Alerty → „Agent lokalny”.`;
      if (when === "queue") return `${what} — agent weźmie je przy najbliższej okazji (koniec okna albo noc).`;
      return `${what}. Agent ruszy na najmniej zużytym koncie w ciągu ~5 min — przebieg w zakładce Agent`
        + (r.live ? "." : " (włącz tam „Podgląd i rozmowa”, żeby go oglądać).");
    });

  const saveTargets = (fields: { source_repo: string; target_repo: string; target_server: string }) =>
    run("repos", async () => {
      await api(base, { method: "PATCH", json: fields });
      return "Zapisano repozytoria i serwer docelowy (także w arkuszu)";
    });

  const onUpload = async (file: File) => {
    const text = await file.text();
    if (text.trim().length < 20) return setError("Plik jest pusty albo za krótki");
    save(text, `Wgrano ${file.name} jako specyfikację (szkic do akceptacji)`);
  };

  const download = (spec: AppSpec) => {
    const url = URL.createObjectURL(new Blob([spec.markdown], { type: "text/markdown;charset=utf-8" }));
    const a = Object.assign(document.createElement("a"), { href: url, download: `${ideaKey}-specyfikacja.md` });
    a.click();
    URL.revokeObjectURL(url);
  };

  const idea = card?.idea;
  const spec = card?.spec ?? null;
  const specBusy = generating ? "generate" : busy; // przyciski specyfikacji zablokowane, póki AI pisze
  const CatIcon = categoryIcon(idea?.category || idea?.title || "");

  return (
    <div className="app-design -m-2 min-h-[80vh] rounded-xl p-5 sm:p-7" data-palette={palette}>
      <div className="mb-5 flex flex-wrap items-center justify-between gap-3">
        <Link href="/app-design" className="ad-btn">
          <ArrowLeft weight="bold" size={16} /> Bank pomysłów
        </Link>
        <PalettePicker value={palette} onChange={choosePalette} />
      </div>

      <Alerts error={error} notice={notice} />

      {!card || !idea ? (
        !error && <p className="text-sm" style={{ color: "var(--ad-muted)" }}>Ładowanie…</p>
      ) : (
        <>
          <header className="ad-panel mb-5 flex flex-wrap items-center gap-4 rounded-xl p-5">
            <span className="flex h-14 w-14 shrink-0 items-center justify-center rounded-xl ad-glow" style={{ background: "var(--ad-raised)" }}>
              <CatIcon weight="duotone" size={30} style={{ color: "var(--ad-accent)" }} />
            </span>
            <div className="min-w-0 flex-1">
              <p className="font-mono text-xs" style={{ color: "var(--ad-muted)" }}>
                {idea.idea_key}
                {idea.category && ` · ${idea.category}`}
                {idea.status && ` · ${idea.status}`}
              </p>
              <h1 className="mt-0.5 flex flex-wrap items-center gap-2 text-2xl font-semibold tracking-tight">
                {idea.title}
                {idea.ai_native && (
                  <span className="rounded-full px-2 py-0.5 text-[11px] font-bold tracking-wider" style={{ color: "var(--ad-bg)", background: "var(--ad-accent-2)", boxShadow: "0 0 10px rgb(var(--ad-glow-2) / 0.5)" }}>
                    AI
                  </span>
                )}
              </h1>
              {idea.audience && (
                <p className="mt-1 flex items-center gap-1.5 text-sm" style={{ color: "var(--ad-muted)" }}>
                  <UsersThree weight="duotone" size={16} /> {idea.audience}
                </p>
              )}
            </div>
            <div className="text-right">
              <p className="mb-1 text-[11px] font-semibold uppercase tracking-wider" style={{ color: "var(--ad-muted)" }}>Szansa rynkowa</p>
              <ScoreMeter score={idea.market_score} wide />
              <p className="mt-1 text-xs" style={{ color: "var(--ad-muted)" }}>MVP: <span className="font-mono">{idea.mvp_size || "—"}</span></p>
            </div>
          </header>

          <div className="grid gap-5 xl:grid-cols-[minmax(0,1fr)_380px]">
            {/* ── Specyfikacja ── */}
            <section className="ad-panel min-w-0 rounded-xl">
              <div className="flex flex-wrap items-center gap-2 border-b px-5 py-3" style={{ borderColor: "var(--ad-border)" }}>
                <FileText weight="duotone" size={20} style={{ color: "var(--ad-accent)" }} />
                <h2 className="font-semibold">Specyfikacja proponowanych zmian</h2>
                {spec && <SpecMeta spec={spec} />}
                <div className="ml-auto flex flex-wrap gap-2">
                  {spec && editing == null && (
                    <>
                      <button className="ad-btn" onClick={() => { setEditing(spec.markdown); setPreview(false); }} disabled={!!busy}>
                        <PencilSimple weight="duotone" size={16} /> Edytuj
                      </button>
                      <button className="ad-btn" onClick={() => download(spec)} title="Pobierz plik .md">
                        <DownloadSimple weight="bold" size={16} />
                      </button>
                    </>
                  )}
                  <button className="ad-btn" onClick={() => upload.current?.click()} disabled={!!busy} title="Wgraj własny plik specyfikacji .md">
                    <UploadSimple weight="duotone" size={16} /> Wgraj .md
                  </button>
                  <input ref={upload} type="file" accept=".md,.markdown,text/markdown,text/plain" className="hidden" onChange={(e) => {
                    const f = e.target.files?.[0];
                    if (f) onUpload(f);
                    e.target.value = "";
                  }} />
                </div>
              </div>

              {editing != null ? (
                <div className="p-5">
                  <div className="mb-3 flex gap-2">
                    <button className={cn("ad-btn", !preview && "ad-glow")} onClick={() => setPreview(false)}><PencilSimple size={16} /> Markdown</button>
                    <button className={cn("ad-btn", preview && "ad-glow")} onClick={() => setPreview(true)}><Eye weight="duotone" size={16} /> Podgląd</button>
                  </div>
                  {preview ? (
                    <Markdown text={editing} />
                  ) : (
                    <textarea className="ad-input min-h-[60vh] w-full font-mono text-[13px] leading-relaxed" value={editing} onChange={(e) => setEditing(e.target.value)} spellCheck={false} />
                  )}
                  <div className="mt-3 flex justify-end gap-2">
                    <button className="ad-btn" onClick={() => setEditing(null)}>Anuluj</button>
                    <button className="ad-btn ad-btn-primary" disabled={!!busy || editing.trim().length < 20} onClick={() => save(editing, "Zapisano Twoją wersję specyfikacji (szkic do akceptacji)")}>
                      Zapisz
                    </button>
                  </div>
                </div>
              ) : spec ? (
                <>
                  {generating && (
                    <p className="mx-5 mt-4 flex items-center gap-2 rounded-lg px-3 py-2 text-sm ad-glow" style={{ background: "var(--ad-raised)" }}>
                      <MagicWand weight="duotone" size={16} className="animate-pulse" style={{ color: "var(--ad-accent)" }} />
                      AI pisze nową wersję specyfikacji — podmieni się tu sama.
                    </p>
                  )}
                  <SpecActions
                    spec={spec}
                    busy={specBusy}
                    feedback={feedback}
                    setFeedback={setFeedback}
                    onAccept={() => setStatus("accepted")}
                    onReject={(fb) => setStatus("rejected", fb)}
                    onReopen={() => setStatus("draft", spec.feedback)}
                    onGenerate={generate}
                  />
                  <div className="px-5 pb-8 pt-2 sm:px-8">
                    <Markdown text={spec.markdown} />
                  </div>
                </>
              ) : (
                <EmptySpec busy={specBusy} onGenerate={generate} onUpload={() => upload.current?.click()} onWrite={() => { setEditing(starter(idea.idea_key, idea.title)); setPreview(false); }} />
              )}
            </section>

            {/* ── Panel boczny ── */}
            <aside className="space-y-4 text-sm">
              <div className="ad-panel rounded-xl p-4">
                <div className="mb-3 flex items-center justify-between">
                  <p className="flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-wider" style={{ color: "var(--ad-accent)" }}>
                    <Brain weight="duotone" size={16} /> Ocena szans rynkowych
                  </p>
                  <button className="ad-btn" disabled={!!busy} onClick={assess} title="Ocena przez AI bramki (Twoje klucze API) — nadpisuje kolumny oceny w arkuszu">
                    <MagicWand weight="duotone" size={16} className={busy === "assess" ? "animate-pulse" : ""} />
                    {busy === "assess" ? "Oceniam…" : idea.market_score == null ? "Oceń przez AI" : "Oceń ponownie"}
                  </button>
                </div>
                {idea.rationale ? (
                  <p className="whitespace-pre-line leading-relaxed">{idea.rationale}</p>
                ) : (
                  <p style={{ color: "var(--ad-muted)" }}>Brak oceny. AI oceni problem, rynek, konkurencję, bariery i model przychodu (ok. kilku groszy z klucza API).</p>
                )}
              </div>
              <Block title="Opis z arkusza">{idea.description || "—"}</Block>
              {idea.notes && <Block title="Uwagi" warn={/duplikat|skopiowan|błęd|ryzyk/i.test(idea.notes)}>{idea.notes}</Block>}
              <AgentPanel idea={idea} accepted={spec?.status === "accepted"} busy={busy} onStart={startAgent} onSave={saveTargets} />
              <div>
                <p className="mb-2 text-[11px] font-semibold uppercase tracking-wider" style={{ color: "var(--ad-muted)" }}>Zadania ({card.tasks.length})</p>
                <TaskList tasks={card.tasks} onChanged={load} onError={setError} />
              </div>
            </aside>
          </div>
        </>
      )}
    </div>
  );
}

function AgentPanel({ idea, accepted, busy, onStart, onSave }: {
  idea: IdeaCard["idea"]; accepted: boolean; busy: string | null;
  onStart: (when: "now" | "queue") => void;
  onSave: (fields: { source_repo: string; target_repo: string; target_server: string }) => void;
}) {
  const [source, setSource] = useState(idea.source_repo ?? "");
  const [target, setTarget] = useState(idea.target_repo ?? "");
  const [server, setServer] = useState(idea.target_server ?? "");
  useEffect(() => {
    setSource(idea.source_repo ?? ""); setTarget(idea.target_repo ?? ""); setServer(idea.target_server ?? "");
  }, [idea.source_repo, idea.target_repo, idea.target_server]);
  const changed = source.trim() !== (idea.source_repo ?? "") || target.trim() !== (idea.target_repo ?? "")
    || server.trim() !== (idea.target_server ?? "");
  const folder = `Documents\\AGX\\apps\\${idea.idea_key}`;
  return (
    <div className="ad-panel rounded-xl p-4">
      <p className="mb-2 flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-wider" style={{ color: "var(--ad-accent)" }}>
        <Robot weight="duotone" size={16} /> Praca agenta
      </p>
      <div className="mb-3 space-y-2">
        <label className="block">
          <span className="mb-1 block text-xs" style={{ color: "var(--ad-muted)" }}>Repozytorium startowe (publiczne — agent pobierze je przy pierwszej sesji)</span>
          <input className="ad-input w-full" placeholder="https://github.com/…/artex-plus" value={source} onChange={(e) => setSource(e.target.value)} />
        </label>
        <label className="block">
          <span className="mb-1 block text-xs" style={{ color: "var(--ad-muted)" }}>Repozytorium docelowe (agent nie wypycha — robisz to Ty)</span>
          <input className="ad-input w-full" placeholder="https://github.com/…/nowa-aplikacja" value={target} onChange={(e) => setTarget(e.target.value)} />
        </label>
        <label className="block">
          <span className="mb-1 block text-xs" style={{ color: "var(--ad-muted)" }}>Serwer docelowy (wdrażasz Ty — agent nie łączy się z serwerami)</span>
          <input className="ad-input w-full" placeholder="np. 187.126.17.17 albo domena aplikacji" value={server} onChange={(e) => setServer(e.target.value)} />
        </label>
        {changed && (
          <button className="ad-btn ad-btn-primary" disabled={!!busy}
            onClick={() => onSave({ source_repo: source.trim(), target_repo: target.trim(), target_server: server.trim() })}>
            {busy === "repos" ? "Zapisuję…" : "Zapisz"}
          </button>
        )}
        {idea.target_repo && (
          <p className="text-xs" style={{ color: "var(--ad-muted)" }}>
            Po sesji wypchniesz pracę agenta z folderu <code>{folder}</code>:{" "}
            <code className="select-all">git push origin agx/{idea.idea_key}</code>
          </p>
        )}
      </div>
      {accepted ? (
        <>
          <p className="mb-3" style={{ color: "var(--ad-muted)" }}>
            Agent zbuduje aplikację według zaakceptowanej specyfikacji (bez wdrożenia — to robisz Ty).
          </p>
          <div className="flex flex-wrap gap-2">
            <button className="ad-btn ad-btn-primary" disabled={!!busy} onClick={() => onStart("now")}
              title="Zadanie trafia na początek kolejki i od razu idzie na konto z najmniejszym zużyciem">
              <Play weight="fill" size={14} /> {busy === "agent" ? "Zlecam…" : "Zacznij teraz"}
            </button>
            <button className="ad-btn" disabled={!!busy} onClick={() => onStart("queue")}
              title="Pierwsze w kolejce — agent weźmie je przy najbliższym kończącym się oknie albo w nocy">
              <PushPin weight="duotone" size={14} /> Na początek kolejki
            </button>
          </div>
          <p className="mt-2 text-xs">
            <Link href="/agent" className="underline">Podgląd pracy agenta i rozmowa →</Link>
          </p>
        </>
      ) : (
        <p style={{ color: "var(--ad-muted)" }}>
          Najpierw zaakceptuj specyfikację po lewej — agent buduje tylko według zaakceptowanej specyfikacji.
        </p>
      )}
    </div>
  );
}

function Markdown({ text }: { text: string }) {
  return (
    <article className="ad-prose">
      <ReactMarkdown
        remarkPlugins={[remarkGfm]}
        components={{
          table: ({ children }) => <div className="ad-table"><table>{children}</table></div>,
          a: ({ href, children }) => <a href={href} target="_blank" rel="noreferrer noopener">{children}</a>,
        }}
      >
        {text}
      </ReactMarkdown>
    </article>
  );
}

function SpecMeta({ spec }: { spec: AppSpec }) {
  const S = SPEC_STATUS[spec.status];
  return (
    <span className="flex flex-wrap items-center gap-2 text-xs">
      <span className="flex items-center gap-1 rounded-full px-2 py-0.5" style={{ color: S.color, border: `1px solid ${S.color}` }}>
        <S.icon weight="duotone" size={14} /> {S.label}
      </span>
      <span style={{ color: "var(--ad-muted)" }}>
        {SOURCE_LABEL[spec.source]}
        {spec.model && ` (${spec.model})`} · {new Date(spec.updated_at).toLocaleString("pl-PL")}
      </span>
    </span>
  );
}

function SpecActions({
  spec, busy, feedback, setFeedback, onAccept, onReject, onReopen, onGenerate,
}: {
  spec: AppSpec;
  busy: string | null;
  feedback: string | null;
  setFeedback: (v: string | null) => void;
  onAccept: () => void;
  onReject: (fb: string) => void;
  onReopen: () => void;
  onGenerate: () => void;
}) {
  if (spec.status === "accepted") {
    return (
      <div className="mx-5 mt-4 flex flex-wrap items-center gap-3 rounded-lg px-4 py-3 text-sm" style={{ border: "1px solid var(--ad-good)", background: "color-mix(in srgb, var(--ad-good) 7%, transparent)" }}>
        <SealCheck weight="duotone" size={22} style={{ color: "var(--ad-good)" }} />
        <span className="flex-1">Zaakceptowana — to jest obowiązujący zakres MVP dla agentów budujących aplikację.</span>
        <button className="ad-btn" disabled={!!busy} onClick={onReopen}><ArrowCounterClockwise size={16} /> Cofnij akceptację</button>
      </div>
    );
  }
  return (
    <div className="mx-5 mt-4 rounded-lg px-4 py-3 text-sm" style={{ border: `1px solid ${spec.status === "rejected" ? "var(--ad-warn)" : "color-mix(in srgb, var(--ad-accent) 45%, var(--ad-border))"}`, background: "var(--ad-surface)" }}>
      <div className="flex flex-wrap items-center gap-2">
        <span className="mr-auto" style={{ color: "var(--ad-muted)" }}>
          {spec.status === "rejected" ? "Odesłana do poprawy." : "Propozycja czeka na Twoją decyzję."}
        </span>
        <button className="ad-btn ad-btn-primary" disabled={!!busy} onClick={onAccept}>
          <CheckCircle weight="bold" size={16} /> Akceptuję
        </button>
        {feedback == null && (
          <button className="ad-btn" disabled={!!busy} onClick={() => setFeedback(spec.feedback)}>
            <Warning weight="duotone" size={16} /> Do poprawy
          </button>
        )}
        {spec.status === "rejected" && (
          <button className="ad-btn" disabled={!!busy} onClick={onGenerate} title="Nowa wersja od AI z uwzględnieniem Twoich uwag">
            <MagicWand weight="duotone" size={16} className={busy === "generate" ? "animate-pulse" : ""} /> {busy === "generate" ? "Poprawiam…" : "Popraw z AI"}
          </button>
        )}
      </div>
      {spec.status === "rejected" && spec.feedback && feedback == null && (
        <p className="mt-2 whitespace-pre-line text-xs" style={{ color: "var(--ad-warn)" }}>Uwagi: {spec.feedback}</p>
      )}
      {feedback != null && (
        <div className="mt-3">
          <textarea className="ad-input min-h-24 w-full text-sm" placeholder="Co zmienić? np. „start tylko Kraków”, „bez płatności w MVP”, „dodaj eksport do PDF”" value={feedback} onChange={(e) => setFeedback(e.target.value)} autoFocus />
          <div className="mt-2 flex justify-end gap-2">
            <button className="ad-btn" onClick={() => setFeedback(null)}>Anuluj</button>
            <button className="ad-btn ad-btn-primary" disabled={!!busy || feedback.trim().length < 3} onClick={() => onReject(feedback)}>Zapisz uwagi</button>
          </div>
        </div>
      )}
    </div>
  );
}

function EmptySpec({ busy, onGenerate, onUpload, onWrite }: { busy: string | null; onGenerate: () => void; onUpload: () => void; onWrite: () => void }) {
  const options = [
    { icon: MagicWand, title: "Wygeneruj propozycję AI", body: "Pełna specyfikacja MVP z 11 sekcji na podstawie opisu, oceny i zadań. Kilkanaście groszy z klucza API.", action: onGenerate, primary: true, label: busy === "generate" ? "Generuję… (1–3 min)" : "Generuj" },
    { icon: UploadSimple, title: "Wgraj własny plik .md", body: "Masz już specyfikację? Wgraj ją — stanie się szkicem do akceptacji.", action: onUpload, label: "Wybierz plik" },
    { icon: PencilSimple, title: "Napisz od zera", body: "Edytor Markdown z podglądem i szablonem sekcji.", action: onWrite, label: "Otwórz edytor" },
  ];
  return (
    <div className="grid gap-3 p-5 md:grid-cols-3">
      {options.map((o) => (
        <div key={o.title} className={cn("flex flex-col rounded-xl p-4", o.primary && "ad-glow")} style={{ background: "var(--ad-surface)", border: "1px solid var(--ad-border)" }}>
          <o.icon weight="duotone" size={28} style={{ color: "var(--ad-accent)" }} />
          <p className="mt-2 font-medium">{o.title}</p>
          <p className="mt-1 flex-1 text-xs leading-relaxed" style={{ color: "var(--ad-muted)" }}>{o.body}</p>
          <button className={cn("ad-btn mt-3 w-fit", o.primary && "ad-btn-primary")} disabled={!!busy} onClick={o.action}>{o.label}</button>
        </div>
      ))}
    </div>
  );
}

function starter(key: string, title: string) {
  return `# ${key} · ${title} — specyfikacja MVP

## 1. Problem

## 2. Rozwiązanie w jednym zdaniu

## 3. Dla kogo

## 4. Zakres MVP
1.

## 5. Poza zakresem MVP

## 6. Dane i integracje
| Źródło | Co daje | Do sprawdzenia |
|---|---|---|

## 7. Architektura

## 8. Metryki sukcesu MVP

## 9. Ryzyka

## 10. Plan zadań
| Zadanie | Rodzaj | Rozmiar | Narzędzie |
|---|---|---|---|

## 11. Pytania
`;
}
