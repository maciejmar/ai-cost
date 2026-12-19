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
Pełne logi zostają lokalnie w ~/.agx-usage/worker/logs.

Użycie:
  python agx_worker.py tick        # jedno sprawdzenie; gdy jest praca — działa do jej końca (harmonogram co 5 min)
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
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import agx_usage as au  # noqa: E402

WORKER_DIR = Path.home() / ".agx-usage" / "worker"
DEFAULT_APPS_DIR = "~/Documents/AGX/apps"
POLL_S = 300
SAFETY_S = 120                  # zakończ sesję tyle przed terminem, żeby zdążyć zacommitować i zaraportować
MIN_SESSION_S = 300
TASK_NAME = "agx-worker"
NO_WINDOW = 0x08000000 if os.name == "nt" else 0
PRODUCT = {"claude": "claude", "codex": "chatgpt"}

READ_TOOLS = ["Read", "Write", "Edit", "Glob", "Grep", "TodoWrite"]
WEB_TOOLS = ["WebSearch", "WebFetch"]
BUILD_TOOLS = [f"Bash({c}:*)" for c in (
    "npm", "npx", "node", "pnpm", "yarn", "python", "py", "pip", "pytest", "uv", "ruff", "tsc",
    "git status", "git diff", "git log", "git show", "ls", "dir", "mkdir", "cat", "type",
)]
DENIED_TOOLS = ["Bash(git push:*)", "Bash(git remote:*)", "Bash(ssh:*)", "Bash(scp:*)", "Bash(docker:*)",
                "Bash(curl:*)", "Bash(wget:*)"]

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
    matches = list(re.finditer(r"STATUS:\s*(DONE|CONTINUE|BLOCKED)\b[:\s-]*(.*)", text or "", re.I))
    if not matches:
        return None, ""
    m = matches[-1]
    return m.group(1).lower(), m.group(2).strip()


def hit_limit(text: str) -> bool:
    return bool(re.search(r"usage limit|limit reached|rate.?limit|hit your limit|quota exceeded|out of credits",
                          text or "", re.I))


def summary_of(text: str) -> str:
    text = re.sub(r"STATUS:\s*(DONE|CONTINUE|BLOCKED).*", "", text or "", flags=re.I).strip()
    return text[-1500:]


# ─── Repozytorium aplikacji ───────────────────────────────────────────────

def prepare(ctx: dict, apps_dir: Path) -> tuple[Path, str]:
    idea = ctx.get("idea") or {}
    key = idea.get("key") or "zadania"
    path = apps_dir / key
    path.mkdir(parents=True, exist_ok=True)
    if not (path / ".git").exists():
        git(path, "init", "-b", "main")
        git(path, "config", "user.name", "AGX agent")
        git(path, "config", "user.email", "agx-agent@localhost")
        (path / ".gitignore").write_text("node_modules/\n.venv/\n__pycache__/\n.env\n*.log\ndist/\nbuild/\n.next/\n",
                                         encoding="utf-8")
        (path / "README.md").write_text(f"# {key} · {idea.get('title', '')}\n\n{idea.get('description') or ''}\n",
                                        encoding="utf-8")
        (path / "NOTES.md").write_text("# Notatki agenta (pamięć między sesjami)\n", encoding="utf-8")
        for name in ("AGENTS.md", "CLAUDE.md"):
            (path / name).write_text(RULES_MD, encoding="utf-8")
        git(path, "add", "-A")
        git(path, "commit", "-m", f"agx: start projektu {key}")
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
        if not target.exists() or target.read_text(encoding="utf-8") != spec["markdown"]:
            target.write_text(spec["markdown"], encoding="utf-8")
            git(path, "add", "SPEC.md")
            git(path, "commit", "-m", f"agx: specyfikacja z dashboardu ({spec.get('status')})")
    return path, branch


def build_prompt(ctx: dict, minutes: int) -> str:
    t, idea, spec = ctx["task"], ctx.get("idea") or {}, ctx.get("spec")
    spec_line = (f"`SPEC.md` — specyfikacja ({'ZAAKCEPTOWANA — trzymaj się zakresu' if spec['status'] == 'accepted' else 'propozycja, jeszcze niezaakceptowana'})"
                 if spec else "brak `SPEC.md` — specyfikacja nie powstała")
    return f"""Jesteś autonomicznym agentem AGX. Repozytorium aplikacji {idea.get('key', '')} · {idea.get('title', '')}.
Dla kogo: {idea.get('audience') or '?'} · opis pomysłu: {idea.get('description') or '(brak)'}

ZADANIE {t['key']}: {t['title']}
Rodzaj: {t['kind']} · rozmiar: {t['effort']}
{t['description'] or ''}

{KIND_GUIDE.get(t['kind'], '')}

Kontekst w repozytorium: {spec_line}; `NOTES.md` — notatki z poprzednich sesji (przeczytaj najpierw); `AGENTS.md` — zasady.
Masz około {minutes} minut. Pracuj w małych krokach — lepiej mniej, ale działające i opisane.

Zasady: pracuj tylko w tym folderze; bez git push, bez wdrożeń, bez łączenia z serwerami; bez sekretów;
nie commituj (zrobi to wykonawca). Na końcu dopisz do `NOTES.md` sekcję
"## {datetime.now():%Y-%m-%d %H:%M} · {t['key']}" (co zrobione, co dalej, problemy/pytania do właścicieli).

Odpowiedz krótkim podsumowaniem po polsku (3–6 zdań: co zrobiłeś, co dalej), a w ostatniej linii dokładnie jedno z:
STATUS: DONE — zadanie ukończone
STATUS: CONTINUE — potrzebna kolejna sesja
STATUS: BLOCKED: <powód> — potrzebna decyzja właściciela
"""


# ─── Uruchomienie agenta ──────────────────────────────────────────────────

def agent_command(ctx: dict, path: Path, account: dict, worker_cfg: dict, last_msg: Path) -> tuple[list[str], dict]:
    env = dict(os.environ)
    if ctx["product"] == "claude":
        exe = worker_cfg.get("claude_exe") or shutil.which("claude")
        if not exe:
            raise RuntimeError("Nie znaleziono Claude Code CLI (`claude`) — zainstaluj go albo ustaw worker.claude_exe")
        tools = READ_TOOLS + WEB_TOOLS + (BUILD_TOOLS if ctx["task"]["kind"] in ("build", "test", "review") else [])
        if account.get("home") and au.expand(account["home"]) != Path.home() / ".claude":
            env["CLAUDE_CONFIG_DIR"] = str(au.expand(account["home"]))
        return [exe, "-p", "--output-format", "json", "--permission-mode", "dontAsk",
                "--disallowedTools", *DENIED_TOOLS, "--allowedTools", *tools], env
    exe = au.codex_executable(worker_cfg.get("codex_exe"))
    if not exe:
        raise RuntimeError("Nie znaleziono Codex CLI — zainstaluj go albo ustaw worker.codex_exe")
    env["CODEX_HOME"] = str(au.codex_home(account))
    # approval_policy=never: bez pytań o zgodę (exec i tak by je odrzucał); granice wyznacza piaskownica folderu
    return [exe, "exec", "-C", str(path), "-s", "workspace-write", "-c", 'approval_policy="never"',
            "-o", str(last_msg), "-"], env


def run_agent(cmd: list[str], env: dict, path: Path, prompt: str, timeout_s: int, log_path: Path) -> tuple[int | None, str]:
    with open(log_path, "ab") as out:
        proc = subprocess.Popen(cmd, cwd=path, env=env, stdin=subprocess.PIPE, stdout=out, stderr=subprocess.STDOUT,
                                creationflags=NO_WINDOW)
        try:
            proc.stdin.write(prompt.encode("utf-8"))
            proc.stdin.close()
        except OSError:
            pass
        try:
            return proc.wait(timeout=timeout_s), ""
        except subprocess.TimeoutExpired:
            if os.name == "nt":
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True,
                               creationflags=NO_WINDOW)
            else:
                proc.kill()
            proc.wait(timeout=30)
            return None, "timeout"


def final_text(product: str, log_path: Path, last_msg: Path) -> str:
    raw = log_path.read_text(encoding="utf-8", errors="replace")
    if product == "claude":
        for line in reversed(raw.strip().splitlines()):
            line = line.strip()
            if line.startswith("{") and '"result"' in line:
                try:
                    return str(json.loads(line).get("result") or "")
                except ValueError:
                    break
        return raw[-3000:]
    return last_msg.read_text(encoding="utf-8", errors="replace") if last_msg.exists() else raw[-3000:]


def execute(config: dict, ctx: dict) -> dict:
    """Jedna sesja agenta nad zarezerwowanym zadaniem; zwraca raport dla bramki."""
    worker_cfg = config.get("worker") or {}
    account = next(a for a in config.get("accounts", []) if a.get("key") == ctx["account_key"])
    run_id, task = ctx["run_id"], ctx["task"]
    logs = WORKER_DIR / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    log_path, last_msg = logs / f"{run_id}.log", logs / f"{run_id}.last.txt"
    deadline = datetime.fromisoformat(ctx["deadline"]).timestamp()
    timeout_s = int(deadline - time.time() - SAFETY_S)
    if timeout_s < MIN_SESSION_S:
        return {"status": "continue", "summary": "Za mało czasu do końca okna — zadanie wraca do kolejki."}
    try:
        path, branch = prepare(ctx, au.expand(worker_cfg.get("apps_dir") or DEFAULT_APPS_DIR))
    except Exception as exc:  # noqa: BLE001
        return {"status": "blocked", "summary": f"Nie udało się przygotować repozytorium: {exc}"[:1500]}
    before = git(path, "rev-parse", "HEAD")
    spec_before = (path / "SPEC.md").read_text(encoding="utf-8") if (path / "SPEC.md").exists() else None
    prompt = build_prompt(ctx, timeout_s // 60)
    try:
        cmd, env = agent_command(ctx, path, account, worker_cfg, last_msg)
    except RuntimeError as exc:
        return {"status": "blocked", "summary": str(exc), "branch": branch}
    log_line(f"start {run_id} {ctx['account_key']} {task['key']} {path.name} ({timeout_s // 60} min)")
    code, why = run_agent(cmd, env, path, prompt, timeout_s, log_path)
    text = final_text(ctx["product"], log_path, last_msg)
    status, reason = parse_status(text)
    if why == "timeout":
        status, text = "continue", (text if status else "") + "\n(Sesja przerwana na koniec okna — kontynuacja w kolejnym.)"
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


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="AIGateway-X — lokalny agent na abonamentach")
    p.add_argument("command", choices=["tick", "status", "install", "uninstall"])
    p.add_argument("--config", default=str(au.CONFIG_PATH))
    args = p.parse_args(argv)
    if args.command == "install":
        return install()
    if args.command == "uninstall":
        return uninstall()
    if args.command == "status":
        return status()
    return tick(au.load_config(Path(args.config)))


if __name__ == "__main__":
    sys.exit(main())
