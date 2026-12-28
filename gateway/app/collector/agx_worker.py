#!/usr/bin/env python3
"""
AIGateway-X — lokalny agent: wykorzystuje kończące się okna abonamentów (i noc) na zadania z backlogu.

Działa na Twoim komputerze obok kolektora (agx_usage.py) i używa jego konfiguracji (~/.agx-usage/config.json).
Co 5 minut pyta bramkę, czy któreś konto ma teraz okazję do pracy:
  • okno 5 h kończy się z niewykorzystaną pulą (te same progi co alerty — domyślnie 60 min przed resetem, ≥40%),
  • albo trwają godziny nocne (domyślnie 1:00–7:00, ustawienia w dashboardzie → Alerty → Agent lokalny).
Bramka wybiera i rezerwuje zadanie; agent uruchamia oficjalne CLI na Twojej subskrypcji:
  Claude → `claude -p` (Claude Code), ChatGPT → `codex exec` (Codex, CODEX_HOME konta).

Bezpieczniki: każda aplikacja to osobny lokalny repozytorium git (domyślnie ~/Documents/AGX/apps/APP-xx),
praca na gałęzi agx/APP-xx, bez git push i bez wdrożeń, limit czasu do resetu okna / końca nocy.
Bramka dostaje tylko status, liczbę commitów/plików i krótkie podsumowanie agenta (Telegram).
Wyjątek: z włączonym „Podgląd i rozmowa” wykonawca dosyła na bieżąco przebieg sesji (wypowiedzi agenta, użyte
narzędzia, skrócone wyniki) i odbiera wiadomości właściciela — agent pyta, właściciel odpowiada w ai-cost.
Pełne logi zostają lokalnie w ~/.agx-usage/worker/logs.

Użycie:
  python agx_worker.py tick        # jedno sprawdzenie; gdy jest praca — działa do jej końca (harmonogram co 5 min)
  python agx_worker.py loop        # bez końca, co 5 min (kontener: docker-compose.agent.yml)
  python agx_worker.py status      # ostatnie sesje z lokalnych logów
  python agx_worker.py install     # kopiuje skrypty do ~/.agx-usage i zakłada zadanie harmonogramu „agx-worker”
  python agx_worker.py uninstall   # usuwa zadanie harmonogramu
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import agx_usage as au  # noqa: E402

WORKER_DIR = Path.home() / ".agx-usage" / "worker"
DEFAULT_APPS_DIR = "~/Documents/AGX/apps"
POLL_S = 300
SAFETY_S = 120                  # zakończ sesję tyle przed terminem, żeby zdążyć zacommitować i zaraportować
MIN_SESSION_S = 300
SYNC_S = 3                      # co ile sekund przebieg idzie do podglądu w ai-cost
WAIT_POLL_S = 4
WAIT_QUESTION_S = 30 * 60       # tyle agent czeka na odpowiedź na pytanie
WAIT_AFTER_S = 10 * 60          # tyle czeka na kolejne polecenie po zakończonym kroku
TASK_NAME = "agx-worker"
NO_WINDOW = 0x08000000 if os.name == "nt" else 0
PRODUCT = {"claude": "claude", "codex": "chatgpt"}

READ_TOOLS = ["Read", "Write", "Edit", "Glob", "Grep", "TodoWrite"]
WEB_TOOLS = ["WebSearch", "WebFetch"]
BUILD_TOOLS = [f"Bash({c}:*)" for c in (
    "npm", "npx", "node", "pnpm", "yarn", "python", "py", "pip", "pytest", "uv", "ruff", "tsc",
    "git status", "git diff", "git log", "git show", "ls", "dir", "mkdir", "cat", "type",
)]
# W kontenerze (docker-compose.agent.yml) piaskownicą jest kontener: agent może instalować zależności i narzędzia
# (npm install, go mod download, go install, pip), ale nadal bez push, zmian remote, SSH i Dockera.
IN_CONTAINER = os.environ.get("AGX_CONTAINER") == "1"
CONTAINER_NOTE = """
Działasz w kontenerze Docker AGX (Linux, bash) z Go, Node.js i Pythonem. Możesz pobierać zależności z rejestrów
pakietów (npm install, go mod download, go install, pip install) i uruchamiać testy oraz budowanie — rób to,
zamiast zgłaszać brak narzędzi. Interfejs sprawdzaj w przeglądarce: Playwright z Chromium (bez okna) jest
zainstalowany globalnie (`npx playwright …` albo skrypt Node z `require("playwright")`); zrzuty ekranu zapisuj
w `docs/screenshots/`. Nadal: bez git push, bez wdrożeń, bez łączenia z serwerami aplikacji.
"""
DENIED_TOOLS = ["Bash(git push:*)", "Bash(git remote:*)", "Bash(ssh:*)", "Bash(scp:*)", "Bash(docker:*)",
                "Bash(curl:*)", "Bash(wget:*)"]

NET_TOOLS = ["Bash(curl:*)", "Bash(wget:*)"]

RULES_MD = """# Zasady dla agentów AI (AGX)

- Pracujesz wyłącznie w tym folderze. Nie wykonuj `git push`, nie zmieniaj zdalnych repozytoriów, nie wdrażaj,
  nie łącz się z serwerami (SSH, Docker, hosting).
- Nie twórz i nie wpisuj sekretów (klucze API, hasła, tokeny). Konfiguracja przez `.env.example` z pustymi wartościami.
- Specyfikacja produktu: `SPEC.md`. Zakres MVP zmieniaj tylko z uzasadnieniem w `NOTES.md`.
- `NOTES.md` to pamięć między sesjami: zacznij od przeczytania, na końcu dopisz co zrobione / co dalej / problemy.
- Małe, działające kroki z testami są lepsze niż duży niedokończony kod.
- Commity robi wykonawca AGX — nie commituj samodzielnie.
"""

KIND_GUIDE = {
    "spec": "Wynik: dopracowany `SPEC.md` (propozycja do akceptacji przez właścicieli; struktura: problem, persony, "
            "zakres MVP, poza zakresem, dane i integracje, architektura, metryki, ryzyka, plan zadań, pytania).",
    "research": "Wynik: notatka w `docs/research/` (Markdown) z konkretnymi źródłami (linki), wnioskami "
                "i rekomendacją; fakty sprawdzaj w źródłach, niczego nie zmyślaj.",
    "build": "Wynik: działający kod zgodny ze `SPEC.md` + testy; instrukcja uruchomienia w README.md.",
    "test": "Wynik: testy automatyczne dla istniejącego kodu i poprawki znalezionych błędów.",
    "review": "Wynik: przegląd kodu w `docs/review/` (błędy, bezpieczeństwo, jakość) i poprawki oczywistych błędów.",
}


# ─── Pomocnicze ───────────────────────────────────────────────────────────

def log_line(msg: str) -> None:
    WORKER_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with open(WORKER_DIR / "worker.log", "a", encoding="utf-8") as f:
        f.write(f"{stamp} {msg}\n")


def api(config: dict, path: str, body: dict) -> dict:
    url = config.get("gateway_url", "").rstrip("/")
    headers = {"Authorization": f"Bearer {config['api_key']}", "X-App-ID": config.get("app_id", "usage-collector")}
    return au.http_json(f"{url}{path}", headers, body, timeout=30)


def git(cwd: Path, *args: str, check: bool = True) -> str:
    r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8",
                       errors="replace", creationflags=NO_WINDOW)
    if check and r.returncode:
        raise RuntimeError(f"git {' '.join(args)}: {(r.stderr or r.stdout).strip()[:300]}")
    return r.stdout.strip()


def parse_status(text: str) -> tuple[str | None, str]:
    """Ostatnia linia STATUS: DONE / CONTINUE / BLOCKED[: powód] z odpowiedzi agenta."""
    matches = list(re.finditer(r"STATUS:\s*(DONE|CONTINUE|BLOCKED|QUESTION)\b[:\s-]*(.*)", text or "", re.I))
    if not matches:
        return None, ""
    m = matches[-1]
    return m.group(1).lower(), m.group(2).strip()


def hit_limit(text: str) -> bool:
    return bool(re.search(r"usage limit|limit reached|rate.?limit|hit your limit|quota exceeded|out of credits",
                          text or "", re.I))


def summary_of(text: str) -> str:
    text = re.sub(r"STATUS:\s*(DONE|CONTINUE|BLOCKED|QUESTION).*", "", text or "", flags=re.I).strip()
    return text[-1500:]


# ─── Repozytorium aplikacji ───────────────────────────────────────────────

PUBLIC_REPO = re.compile(r"^https://[\w.-]+(:\d+)?/[\w.~/-]+$")
GITIGNORE = ["node_modules/", ".venv/", "__pycache__/", ".env", "*.log", "dist/", "build/", ".next/"]


def clone_source(url: str, path: Path) -> None:
    """Repozytorium startowe (publiczne) — klon bez logowania; jego remote zostaje jako „upstream”."""
    if not PUBLIC_REPO.match(url) or "@" in url:
        raise RuntimeError(f"Repozytorium startowe musi być publicznym adresem https:// bez loginu: {url}")
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never"}
    try:
        r = subprocess.run(["git", "clone", "--", url, str(path)], capture_output=True, text=True, encoding="utf-8",
                           errors="replace", creationflags=NO_WINDOW, env=env, timeout=600)
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"Pobieranie {url} trwało ponad 10 min — przerwane") from None
    if r.returncode:
        raise RuntimeError(f"Nie udało się pobrać repozytorium startowego {url} (czy jest publiczne?): "
                           f"{(r.stderr or r.stdout).strip()[-300:]}")
    git(path, "remote", "rename", "origin", "upstream")


def set_target(path: Path, url: str) -> None:
    """Repozytorium docelowe jako remote „origin” — agent nie wypycha, push robi właściciel."""
    if not url:
        return
    current = git(path, "remote", "get-url", "origin", check=False)
    if current != url:
        git(path, "remote", "set-url" if current else "add", "origin", url)


def start_files(path: Path, key: str, idea: dict) -> None:
    gi = path / ".gitignore"
    lines = gi.read_text(encoding="utf-8").splitlines() if gi.exists() else []
    missing = [x for x in GITIGNORE if x not in lines]
    if missing:
        gi.write_text("\n".join(lines + missing) + "\n", encoding="utf-8")
    if not (path / "README.md").exists():
        (path / "README.md").write_text(f"# {key} · {idea.get('title', '')}\n\n{idea.get('description') or ''}\n",
                                        encoding="utf-8")
    if not (path / "NOTES.md").exists():
        (path / "NOTES.md").write_text("# Notatki agenta (pamięć między sesjami)\n", encoding="utf-8")
    for name in ("AGENTS.md", "CLAUDE.md"):
        f = path / name
        old = f.read_text(encoding="utf-8") if f.exists() else ""
        if RULES_MD not in old:            # zasady AGX dopisane do zasad z repozytorium startowego
            f.write_text(f"{old.rstrip()}\n\n{RULES_MD}" if old.strip() else RULES_MD, encoding="utf-8")


def prepare(ctx: dict, apps_dir: Path) -> tuple[Path, str]:
    idea = ctx.get("idea") or {}
    key = idea.get("key") or "zadania"
    source = (idea.get("source_repo") or "").strip()
    path = apps_dir / key
    if not (path / ".git").exists():
        if source:
            if path.exists() and any(path.iterdir()):
                raise RuntimeError(f"Folder {path} nie jest pusty — przenieś go, żeby agent mógł pobrać {source}")
            path.parent.mkdir(parents=True, exist_ok=True)
            clone_source(source, path)
        else:
            path.mkdir(parents=True, exist_ok=True)
            git(path, "init", "-b", "main")
        git(path, "config", "user.name", "AGX agent")
        git(path, "config", "user.email", "agx-agent@localhost")
        start_files(path, key, idea)
        git(path, "add", "-A")
        git(path, "commit", "-m", f"agx: start projektu {key}" + (f" na bazie {source}" if source else ""))
    elif source and not git(path, "remote", "get-url", "upstream", check=False):
        raise RuntimeError(f"Folder {path} powstał bez repozytorium startowego — zmień jego nazwę, "
                           f"a agent przy następnej sesji pobierze {source}")
    set_target(path, (idea.get("target_repo") or "").strip())
    if git(path, "status", "--porcelain"):
        raise RuntimeError(f"Folder {path} ma niezacommitowane zmiany — zacommituj albo cofnij je, agent ich nie ruszy")
    branch = f"agx/{key}"
    if git(path, "rev-parse", "--verify", "--quiet", branch, check=False):
        git(path, "checkout", branch)
    else:
        git(path, "checkout", "-b", branch)
    spec = ctx.get("spec")
    if spec and spec.get("markdown"):
        target = path / "SPEC.md"
        lf = lambda t: t.replace("\r\n", "\n")  # noqa: E731 — kopie robocze z Windows mają CRLF
        if not target.exists() or lf(target.read_text(encoding="utf-8")) != lf(spec["markdown"]):
            target.write_text(spec["markdown"], encoding="utf-8")
            git(path, "add", "SPEC.md")
            if git(path, "diff", "--cached", "--name-only"):   # git może nie widzieć różnicy (np. same końce linii)
                git(path, "commit", "-m", f"agx: specyfikacja z dashboardu ({spec.get('status')})")
    return path, branch


def repo_lines(idea: dict) -> str:
    out = []
    if idea.get("source_repo"):
        out.append(f"Kod startowy: {idea['source_repo']} (pobrany do tego folderu, remote `upstream`) — rozwijasz "
                   "istniejącą aplikację: najpierw poznaj jej strukturę, README i sposób uruchamiania.")
    if idea.get("target_repo"):
        out.append(f"Repozytorium docelowe: {idea['target_repo']} (remote `origin`) — wypycha je właściciel, nie Ty.")
    return "".join(x + "\n" for x in out) + ("\n" if out else "")


def build_prompt(ctx: dict, minutes: int, live: bool = False) -> str:
    t, idea, spec = ctx["task"], ctx.get("idea") or {}, ctx.get("spec")
    spec_line = (f"`SPEC.md` — specyfikacja ({'ZAAKCEPTOWANA — trzymaj się zakresu' if spec['status'] == 'accepted' else 'propozycja, jeszcze niezaakceptowana'})"
                 if spec else "brak `SPEC.md` — specyfikacja nie powstała")
    return f"""Jesteś autonomicznym agentem AGX. Repozytorium aplikacji {idea.get('key', '')} · {idea.get('title', '')}.
Dla kogo: {idea.get('audience') or '?'} · opis pomysłu: {idea.get('description') or '(brak)'}

ZADANIE {t['key']}: {t['title']}
Rodzaj: {t['kind']} · rozmiar: {t['effort']}
{t['description'] or ''}

{KIND_GUIDE.get(t['kind'], '')}

{repo_lines(idea)}Kontekst w repozytorium: {spec_line}; `NOTES.md` — notatki z poprzednich sesji (przeczytaj najpierw); `AGENTS.md` — zasady.
Masz około {minutes} minut. Pracuj w małych krokach — lepiej mniej, ale działające i opisane.

Zasady: pracuj tylko w tym folderze; bez git push, bez wdrożeń, bez łączenia z serwerami; bez sekretów;
nie commituj (zrobi to wykonawca). Na końcu dopisz do `NOTES.md` sekcję
"## {datetime.now():%Y-%m-%d %H:%M} · {t['key']}" (co zrobione, co dalej, problemy/pytania do właścicieli).

Odpowiedz krótkim podsumowaniem po polsku (3–6 zdań: co zrobiłeś, co dalej), a w ostatniej linii dokładnie jedno z:
STATUS: DONE — zadanie ukończone
STATUS: CONTINUE — potrzebna kolejna sesja
STATUS: BLOCKED: <powód> — potrzebna decyzja właściciela{LIVE_NOTE if live else ""}
{CONTAINER_NOTE if IN_CONTAINER else ""}"""


LIVE_NOTE = """
STATUS: QUESTION — zadajesz właścicielowi pytanie (napisz je konkretnie, z wariantami do wyboru)

Właściciel obserwuje tę sesję na żywo w ai-cost i może odpisać. Gdy potrzebujesz jego decyzji, zamiast zgadywać
zadaj pytanie i zakończ odpowiedź linią STATUS: QUESTION — jego odpowiedź przyjdzie jako kolejna wiadomość.
Jego kolejne wiadomości traktuj jak polecenia w ramach tego zadania (te same zasady bezpieczeństwa)."""


# ─── Podgląd na żywo i rozmowa (opcjonalne, włączane w dashboardzie) ─────

def clip(text, n: int) -> str:
    text = str(text or "").replace("\x00", "").encode("utf-8", "replace").decode("utf-8").strip()
    return text if len(text) <= n else text[:n] + "…"


def tool_summary(name: str, inp) -> str:
    if not isinstance(inp, dict):
        return clip(inp, 600)
    if name == "TodoWrite" and isinstance(inp.get("todos"), list):
        mark = {"completed": "x", "in_progress": ">"}
        return "\n".join(f"[{mark.get(t.get('status'), ' ')}] {t.get('content', '')}" for t in inp["todos"])
    for key in ("command", "file_path", "path", "pattern", "query", "url", "description", "prompt"):
        if inp.get(key):
            return clip(inp[key], 600)
    return clip(json.dumps(inp, ensure_ascii=False), 600)


def result_text(content) -> str:
    if isinstance(content, list):
        return "\n".join(str(c.get("text", "")) for c in content if isinstance(c, dict))
    return str(content or "")


def claude_events(obj: dict) -> list[tuple[str, str, str]]:
    """Zdarzenia `claude -p --output-format stream-json` → (rodzaj, tytuł, treść) do podglądu."""
    kind, out = obj.get("type"), []
    content = (obj.get("message") or {}).get("content")
    if kind == "assistant" and isinstance(content, list):
        for b in content:
            if b.get("type") == "text" and b.get("text", "").strip():
                out.append(("assistant", "", b["text"].strip()))
            elif b.get("type") == "tool_use":
                out.append(("tool", str(b.get("name", "")), tool_summary(b.get("name", ""), b.get("input"))))
    elif kind == "user" and isinstance(content, list):
        for b in content:
            if b.get("type") == "tool_result":
                out.append(("tool_result", "błąd" if b.get("is_error") else "", clip(result_text(b.get("content")), 1500)))
    elif kind == "system" and obj.get("subtype") == "init":
        out.append(("status", "", f"Claude Code · model {obj.get('model', '?')}"))
    return out


def codex_events(obj: dict) -> list[tuple[str, str, str]]:
    """Zdarzenia `codex exec --json` → (rodzaj, tytuł, treść)."""
    kind, item = obj.get("type"), obj.get("item") or {}
    it = item.get("type")
    if kind == "item.started" and it == "command_execution":
        return [("tool", "Polecenie", clip(item.get("command"), 600))]
    if kind == "item.completed":
        if it == "agent_message" and str(item.get("text", "")).strip():
            return [("assistant", "", str(item["text"]).strip())]
        if it == "command_execution":
            code = item.get("exit_code")
            return [("tool_result", f"kod {code}" if code not in (0, None) else "", clip(item.get("aggregated_output"), 1500))]
        if it == "file_change":
            return [("tool", "Zmiana plików", "\n".join(f"{c.get('kind', '')} {c.get('path', '')}"
                                                       for c in item.get("changes") or []))]
        if it == "web_search":
            return [("tool", "Wyszukiwanie", clip(item.get("query"), 300))]
        if it == "mcp_tool_call":
            return [("tool", f"{item.get('server', '')}.{item.get('tool', '')}", "")]
        if it == "todo_list":
            return [("tool", "Plan", "\n".join(f"[{'x' if t.get('completed') else ' '}] {t.get('text', '')}"
                                               for t in item.get("items") or []))]
    if kind == "turn.failed":
        return [("error", "", clip((obj.get("error") or {}).get("message"), 1000))]
    if kind == "error":
        return [("error", "", clip(obj.get("message"), 1000))]
    return []


class Live:
    """Łącze z bramką w trakcie sesji z podglądem: przebieg → bramka, wiadomości właściciela ← bramka.
    Bez podglądu nic nie wysyła (bramka dostaje wtedy tylko końcowy raport)."""

    def __init__(self, config: dict, run_id: str, enabled: bool, deadline: datetime):
        self.config, self.run_id, self.enabled, self.deadline = config, run_id, enabled, deadline
        self.lock = threading.Lock()
        self.buf: list[dict] = []
        self.inbox: list[dict] = []
        self.stop = False
        self.last = 0.0

    def add(self, kind: str, title: str = "", body: str = "") -> None:
        if self.enabled:
            with self.lock:
                self.buf.append({"kind": kind, "title": clip(title, 290), "body": clip(body, 7900)})

    def sync(self, phase: str | None = None, force: bool = False) -> None:
        if not self.enabled or (not force and time.time() - self.last < SYNC_S):
            return
        with self.lock:
            events, self.buf = self.buf[:300], self.buf[300:]
        try:
            r = api(self.config, f"/api/worker/runs/{self.run_id}/live", {"events": events, "phase": phase})
        except Exception as exc:  # noqa: BLE001
            log_line(f"podgląd {self.run_id}: {exc}")
            with self.lock:
                self.buf = (events + self.buf)[-2000:]
            self.last = time.time()
            return
        self.last = time.time()
        with self.lock:
            self.inbox.extend(r.get("messages") or [])
        self.stop = bool(r.get("stop"))
        if r.get("deadline"):
            self.deadline = datetime.fromisoformat(r["deadline"])

    def interrupted(self) -> bool:
        with self.lock:
            return any(m.get("interrupt") for m in self.inbox)

    def take(self) -> list[str]:
        with self.lock:
            msgs, self.inbox = self.inbox, []
        return [m["text"] for m in msgs]

    def seconds_left(self) -> float:
        return self.deadline.timestamp() - time.time() - SAFETY_S

    def wait(self, seconds: float) -> list[str]:
        """Czeka na wiadomość właściciela (albo prośbę o zakończenie) najwyżej `seconds` i do terminu sesji."""
        end = time.time() + seconds
        self.sync(phase="waiting", force=True)
        while not self.stop and not self.inbox and time.time() < end and self.seconds_left() > 0:
            time.sleep(WAIT_POLL_S)
            self.sync(force=True)
        return self.take()


def follow_up(messages: list[str]) -> str:
    joined = "\n\n".join(messages)
    return (f"Wiadomość od właściciela (czat w ai-cost):\n{joined}\n\n"
            "Wykonaj to w ramach tego samego zadania i tych samych zasad. Na końcu odpowiedzi znowu jedna linia: "
            "STATUS: DONE / STATUS: CONTINUE / STATUS: BLOCKED: <powód> / STATUS: QUESTION")


# ─── Uruchomienie agenta ──────────────────────────────────────────────────

def agent_command(ctx: dict, path: Path, account: dict, worker_cfg: dict, last_msg: Path,
                  session: str | None = None, resume: bool = False) -> tuple[list[str], dict]:
    """Polecenie jednego kroku. Pierwszy krok zakłada sesję, kolejne ją wznawiają (rozmowa z właścicielem)."""
    env = dict(os.environ)
    if ctx["product"] == "claude":
        exe = worker_cfg.get("claude_exe") or shutil.which("claude")
        if not exe:
            raise RuntimeError("Nie znaleziono Claude Code CLI (`claude`) — zainstaluj go albo ustaw worker.claude_exe")
        build = ["Bash"] if IN_CONTAINER else BUILD_TOOLS
        tools = READ_TOOLS + WEB_TOOLS + (build if ctx["task"]["kind"] in ("build", "test", "review") else [])
        # w kontenerze curl/wget służą do testów aplikacji uruchomionej lokalnie (http://127.0.0.1:…)
        denied = [d for d in DENIED_TOOLS if d not in NET_TOOLS] if IN_CONTAINER else DENIED_TOOLS
        if account.get("home") and au.expand(account["home"]) != Path.home() / ".claude":
            env["CLAUDE_CONFIG_DIR"] = str(au.expand(account["home"]))
        sess = (["--resume" if resume else "--session-id", session] if session else [])
        return [exe, "-p", *sess, "--output-format", "stream-json", "--verbose", "--permission-mode", "dontAsk",
                "--disallowedTools", *denied, "--allowedTools", *tools], env
    exe = au.codex_executable(worker_cfg.get("codex_exe"))
    if not exe:
        raise RuntimeError("Nie znaleziono Codex CLI — zainstaluj go albo ustaw worker.codex_exe")
    home = au.codex_home(account)
    env["CODEX_HOME"] = str(home)
    # approval_policy=never: bez pytań o zgodę (exec i tak by je odrzucał); granice wyznacza piaskownica folderu,
    # a w kontenerze sam kontener (piaskownica Codexa nie działa pod domyślnym seccomp Dockera i odcina sieć)
    sandbox = "danger-full-access" if IN_CONTAINER else "workspace-write"
    extra = windows_sandbox(home)
    if resume and session:
        return [exe, "exec", "resume", session, "--json", "-c", 'approval_policy="never"',
                "-c", f'sandbox_mode="{sandbox}"', *extra, "-o", str(last_msg), "-"], env
    return [exe, "exec", "--json", "-C", str(path), "-s", sandbox, "-c", 'approval_policy="never"',
            *extra, "-o", str(last_msg), "-"], env


def windows_sandbox(home: Path) -> list[str]:
    """Na Windows Codex bez ustawienia `[windows] sandbox` działa tylko do odczytu (agent nie zmieni plików).
    Gdy konto nie ma własnego ustawienia, użyj piaskownicy bez uprawnień administratora (jak `codex` domyślnie
    proponuje); zapis i tak ogranicza `workspace-write` do folderu aplikacji."""
    if os.name != "nt":
        return []
    cfg = home / "config.toml"
    text = cfg.read_text(encoding="utf-8", errors="replace") if cfg.exists() else ""
    return [] if re.search(r"^\s*\[windows\]", text, re.M) else ["-c", 'windows.sandbox="unelevated"']


def kill_tree(proc: subprocess.Popen) -> None:
    if os.name == "nt":
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True, creationflags=NO_WINDOW)
    else:
        proc.kill()


def run_turn(cmd: list[str], env: dict, path: Path, prompt: str, log_path: Path, product: str, live: Live) -> dict:
    """Jeden krok agenta: czyta strumień zdarzeń, przekazuje go do podglądu, pilnuje terminu i próśb właściciela."""
    out = {"text": "", "session": None, "why": "", "code": None}
    parse = claude_events if product == "claude" else codex_events
    with open(log_path, "ab") as log, open(log_path.with_suffix(".err.log"), "ab") as err:
        proc = subprocess.Popen(cmd, cwd=path, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=err,
                                creationflags=NO_WINDOW)
        try:
            proc.stdin.write(prompt.encode("utf-8"))
            proc.stdin.close()
        except OSError:
            pass

        def reader() -> None:
            texts = []
            for raw in proc.stdout:
                log.write(raw)
                line = raw.decode("utf-8", errors="replace").strip()
                if not line.startswith("{"):
                    continue
                try:
                    obj = json.loads(line)
                except ValueError:
                    continue
                for kind, title, body in parse(obj):
                    live.add(kind, title, body)
                    if kind == "assistant":
                        texts.append(body)
                if obj.get("type") == "result" and obj.get("result") is not None:
                    out["text"] = str(obj["result"])
                if obj.get("type") == "thread.started":
                    out["session"] = obj.get("thread_id")
                limits = au.limits_from_event(obj) if product == "claude" else None
                if limits:   # sesja agenta przy okazji odświeża odczyt limitów Claude w dashboardzie
                    au.save_limits(au.expand(env["CLAUDE_CONFIG_DIR"]) if env.get("CLAUDE_CONFIG_DIR")
                                   else au.claude_home(), limits, "agent")
            if not out["text"] and texts:
                out["text"] = texts[-1]

        t = threading.Thread(target=reader, daemon=True)
        t.start()
        while proc.poll() is None:
            live.sync()
            if live.seconds_left() <= 0:
                out["why"] = "timeout"
            elif live.stop:
                out["why"] = "stop"
            elif live.interrupted():
                out["why"] = "interrupt"
            if out["why"]:
                kill_tree(proc)
                break
            time.sleep(1)
        try:
            proc.wait(timeout=30)
        except subprocess.TimeoutExpired:
            kill_tree(proc)
        t.join(timeout=15)
        out["code"] = proc.returncode
    return out


NO_SUMMARY = "Krok agenta zakończył się bez podsumowania — stan prac w NOTES.md, szczegóły w logu sesji."


def last_assistant(raw: str) -> str:
    """Ostatnia wypowiedź agenta ze strumienia Claude (gdy brak zdarzenia `result`) — nigdy surowy JSON."""
    for line in reversed(raw.strip().splitlines()):
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if obj.get("type") == "assistant":
            parts = [c.get("text", "") for c in (obj.get("message") or {}).get("content") or []
                     if isinstance(c, dict) and c.get("type") == "text"]
            if any(p.strip() for p in parts):
                return "\n".join(parts).strip()
    return ""


def final_text(product: str, log_path: Path, last_msg: Path) -> str:
    raw = log_path.read_text(encoding="utf-8", errors="replace") if log_path.exists() else ""
    if product == "claude":
        for line in reversed(raw.strip().splitlines()):
            line = line.strip()
            if line.startswith("{") and '"result"' in line:
                try:
                    obj = json.loads(line)
                except ValueError:
                    continue
                if obj.get("type") == "result" or "type" not in obj:
                    return str(obj.get("result") or "")
        return last_assistant(raw) or NO_SUMMARY
    return last_msg.read_text(encoding="utf-8", errors="replace") if last_msg.exists() else NO_SUMMARY


def converse(ctx: dict, path: Path, account: dict, worker_cfg: dict, prompt: str, live: Live,
             log_path: Path, last_msg: Path) -> tuple[str, str, int | None]:
    """Sesja: pierwszy krok z zadaniem, potem (przy podglądzie) kolejne kroki z wiadomościami właściciela.
    Zwraca (tekst ostatniej odpowiedzi, powód przerwania, kod wyjścia)."""
    product = ctx["product"]
    session = str(uuid.uuid4()) if product == "claude" else None
    first, text, why, code = True, "", "", None
    while True:
        cmd, env = agent_command(ctx, path, account, worker_cfg, last_msg, session=session, resume=not first)
        live.sync(phase="working", force=True)
        if last_msg.exists():
            last_msg.unlink()
        r = run_turn(cmd, env, path, prompt, log_path, product, live)
        first, code, why = False, r["code"], r["why"]
        if not r["text"] and not why:
            log_line(f"krok {ctx['run_id']} bez odpowiedzi agenta (kod wyjścia {code})")
        session = session or r["session"]
        text = r["text"] or (final_text(product, log_path, last_msg) if why == "" else text)
        if why == "interrupt" and session:
            live.add("status", "", "Krok przerwany — przekazuję Twoją wiadomość.")
            prompt = follow_up(live.take())
            continue
        if why or not live.enabled or not session or (hit_limit(text) and parse_status(text)[0] is None):
            return text, why, code
        status, _ = parse_status(text)
        if status in ("question", "blocked"):
            wait, note = WAIT_QUESTION_S, "Agent czeka na Twoją odpowiedź"
        else:
            wait, note = WAIT_AFTER_S, "Krok zakończony — możesz dopisać kolejne polecenie, agent czeka"
        wait = min(wait, max(live.seconds_left(), 0))
        if wait < 60:
            return text, why, code
        live.add("status", "", f"{note} (do {int(wait // 60)} min).")
        msgs = live.wait(wait)
        if live.stop:
            return text, "stop", code
        if not msgs:
            return text, why, code
        prompt = follow_up(msgs)


def execute(config: dict, ctx: dict) -> dict:
    """Jedna sesja agenta nad zarezerwowanym zadaniem; zwraca raport dla bramki."""
    worker_cfg = config.get("worker") or {}
    account = next(a for a in config.get("accounts", []) if a.get("key") == ctx["account_key"])
    run_id, task = ctx["run_id"], ctx["task"]
    logs = WORKER_DIR / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    log_path, last_msg = logs / f"{run_id}.log", logs / f"{run_id}.last.txt"
    live = Live(config, run_id, bool(ctx.get("live")), datetime.fromisoformat(ctx["deadline"]))
    timeout_s = int(live.seconds_left())
    if timeout_s < MIN_SESSION_S:
        return {"status": "continue", "summary": "Za mało czasu do końca okna — zadanie wraca do kolejki."}
    try:
        path, branch = prepare(ctx, au.expand(worker_cfg.get("apps_dir") or DEFAULT_APPS_DIR))
    except Exception as exc:  # noqa: BLE001
        return {"status": "blocked", "summary": f"Nie udało się przygotować repozytorium: {exc}"[:1500]}
    before = git(path, "rev-parse", "HEAD")
    spec_before = (path / "SPEC.md").read_text(encoding="utf-8") if (path / "SPEC.md").exists() else None
    prompt = build_prompt(ctx, timeout_s // 60, live.enabled)
    try:
        agent_command(ctx, path, account, worker_cfg, last_msg)
    except RuntimeError as exc:
        return {"status": "blocked", "summary": str(exc), "branch": branch}
    log_line(f"start {run_id} {ctx['account_key']} {task['key']} {path.name} ({timeout_s // 60} min)")
    live.add("status", "", f"Start: {task['key']} · repozytorium {path.name} · gałąź {branch}")
    text, why, code = converse(ctx, path, account, worker_cfg, prompt, live, log_path, last_msg)
    status, reason = parse_status(text)
    if status == "question":
        status, reason = "blocked", reason or "pytanie do właściciela bez odpowiedzi"
    if why == "timeout":
        status, text = "continue", (text if status else "") + "\n(Sesja przerwana na koniec okna — kontynuacja w kolejnym.)"
    elif why == "stop":
        status, text = status or "continue", (text or "") + "\n(Sesję zakończył właściciel.)"
    elif hit_limit(text) and status is None:
        status, text = "continue", "Skończyła się pula okna — kontynuacja po resecie."
    elif status is None:
        status = "failed" if code else "continue"
    if status == "blocked" and reason:
        text = f"{summary_of(text)}\nPowód blokady: {reason}"

    git(path, "add", "-A")
    if git(path, "status", "--porcelain"):
        git(path, "commit", "-m", f"agx: {task['key']} {task['title']}"[:120])
    commits = int(git(path, "rev-list", "--count", f"{before}..HEAD") or 0)
    files = len([f for f in git(path, "diff", "--name-only", before, "HEAD").splitlines() if f])
    spec_after = (path / "SPEC.md").read_text(encoding="utf-8") if (path / "SPEC.md").exists() else None
    log_line(f"koniec {run_id} {status} commits={commits} files={files}")
    live.add("status", "", f"Koniec sesji: {status} · {commits} commit(y), {files} plików.")
    live.sync(force=True)
    return {
        "status": status, "summary": summary_of(text), "branch": branch, "commits": commits, "files": files,
        "spec_markdown": spec_after if task["kind"] == "spec" and spec_after and spec_after != spec_before else None,
    }


# ─── Pętla ────────────────────────────────────────────────────────────────

def report(config: dict, run_id: str, result: dict) -> None:
    pending = WORKER_DIR / "pending.jsonl"
    for attempt in range(3):
        try:
            api(config, f"/api/worker/runs/{run_id}/finish", result)
            return
        except Exception as exc:  # noqa: BLE001
            log_line(f"raport {run_id} nieudany ({attempt + 1}/3): {exc}")
            time.sleep(10)
    with open(pending, "a", encoding="utf-8") as f:
        f.write(json.dumps({"run_id": run_id, "result": result}, ensure_ascii=False) + "\n")


def flush_pending(config: dict) -> None:
    pending = WORKER_DIR / "pending.jsonl"
    if not pending.exists():
        return
    left = []
    for line in pending.read_text(encoding="utf-8").splitlines():
        try:
            item = json.loads(line)
            api(config, f"/api/worker/runs/{item['run_id']}/finish", item["result"])
        except Exception:  # noqa: BLE001
            left.append(line)
    pending.write_text("".join(f"{x}\n" for x in left), encoding="utf-8")


def session(config: dict, ctx: dict) -> None:
    try:
        result = execute(config, ctx)
    except Exception as exc:  # noqa: BLE001
        result = {"status": "failed", "summary": f"Błąd wykonawcy: {exc}"[:1500]}
        log_line(f"błąd {ctx['run_id']}: {exc}")
    report(config, ctx["run_id"], result)


def tick(config: dict) -> int:
    worker_cfg = config.get("worker") or {}
    if worker_cfg.get("enabled") is False:
        return 0
    accounts = [a["key"] for a in config.get("accounts", []) if a.get("type") in PRODUCT and a.get("key")]
    if not accounts or not config.get("api_key"):
        log_line("brak kont albo api_key w konfiguracji")
        return 1
    flush_pending(config)
    running: dict[str, threading.Thread] = {}
    while True:
        free = [k for k in accounts if not (k in running and running[k].is_alive())]
        if free:
            try:
                runs = api(config, "/api/worker/claim", {"accounts": free, "host": socket.gethostname()}).get("runs", [])
            except Exception as exc:  # noqa: BLE001
                log_line(f"claim nieudany: {exc}")
                runs = []
            for ctx in runs:
                t = threading.Thread(target=session, args=(config, ctx), daemon=False)
                running[ctx["account_key"]] = t
                t.start()
        if not any(t.is_alive() for t in running.values()):
            return 0
        time.sleep(POLL_S)


# ─── Instalacja ───────────────────────────────────────────────────────────

def install() -> int:
    target = Path.home() / ".agx-usage"
    target.mkdir(parents=True, exist_ok=True)
    here = Path(__file__).resolve().parent
    for name in ("agx_worker.py", "agx_usage.py"):
        if (here / name).resolve() != (target / name).resolve():
            shutil.copy2(here / name, target / name)
    pyw = Path(sys.executable).with_name("pythonw.exe")
    exe = str(pyw if pyw.exists() else sys.executable)
    cmd = ["schtasks", "/Create", "/F", "/TN", TASK_NAME, "/SC", "MINUTE", "/MO", "5",
           "/TR", f'"{exe}" "{target / "agx_worker.py"}" tick']
    r = subprocess.run(cmd, capture_output=True, text=True)
    print((r.stdout or r.stderr).strip())
    return r.returncode


def uninstall() -> int:
    r = subprocess.run(["schtasks", "/Delete", "/F", "/TN", TASK_NAME], capture_output=True, text=True)
    print((r.stdout or r.stderr).strip())
    return r.returncode


def status() -> int:
    log = WORKER_DIR / "worker.log"
    print("\n".join(log.read_text(encoding="utf-8").splitlines()[-30:]) if log.exists() else "Brak sesji.")
    return 0


def loop(config_path: Path) -> int:
    """Tryb kontenera: zamiast harmonogramu Windows — sprawdzenie co POLL_S, bez końca."""
    log_line(f"start pętli w kontenerze ({socket.gethostname()})")
    while True:
        try:
            tick(au.load_config(config_path))
        except Exception as exc:  # noqa: BLE001
            log_line(f"błąd pętli: {exc}")
        time.sleep(POLL_S)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="AIGateway-X — lokalny agent na abonamentach")
    p.add_argument("command", choices=["tick", "loop", "status", "install", "uninstall"])
    p.add_argument("--config", default=str(au.CONFIG_PATH))
    args = p.parse_args(argv)
    if args.command == "install":
        return install()
    if args.command == "uninstall":
        return uninstall()
    if args.command == "status":
        return status()
    if args.command == "loop":
        return loop(Path(args.config))
    return tick(au.load_config(Path(args.config)))


if __name__ == "__main__":
    sys.exit(main())
