# Agent AGX w Dockerze

Agent (worker) działa w kontenerze na Twoim komputerze. W obrazie są Go, Node.js 22, Python 3, Playwright z Chromium (testy interfejsu),
Claude Code i Codex CLI. Agent może instalować zależności projektu (`npm install`, `go mod download`,
`go install`, `pip install`) i uruchamiać testy. Nie robi `git push`, nie zmienia remote, nie łączy się
przez SSH i nie używa Dockera. W kontenerze nie ma Twoich kluczy do GitHuba ani do serwerów.

Repozytoria aplikacji to te same foldery co wcześniej: `Documents\AGX\apps\APP-xx`.

## Na serwerze (Linux)

Katalog `~/agx-agent`: `config.json` (klucz agx_, prawa 644 w katalogu 700), `apps/` (repozytoria),
`logs/`, `src/` (ten plik compose, `agent-docker/`, skrypty workera) oraz `src/.env` z
`AGX_UID`/`AGX_GID` (= `id -u`/`id -g`) i ścieżkami `AGX_CONFIG`, `AGX_APPS`, `AGX_LOGS`.
Polecenia jak niżej, uruchamiane w `~/agx-agent/src`. Limity: `AGX_CPUS` (2), `AGX_MEM` (4g).

## Pierwsze uruchomienie na komputerze (PowerShell, z folderu repozytorium)

1. Wyłącz agenta z harmonogramu Windows, żeby nie działały dwa naraz:
   `python $HOME\.agx-usage\agx_worker.py uninstall`
2. Zbuduj obraz:
   `docker compose -f docker-compose.agent.yml build`
3. Zaloguj CLI w kontenerze (jednorazowo; logowanie zostaje w wolumenach Dockera):
   - Claude Pro: `docker compose -f docker-compose.agent.yml run --rm agx-agent claude`, w środku wpisz `/login`
     i dokończ w przeglądarce, potem `/exit`.
   - ChatGPT Plus: `docker compose -f docker-compose.agent.yml run --rm agx-agent codex login --device-auth`
   - ChatGPT Business: `docker compose -f docker-compose.agent.yml run --rm -e CODEX_HOME=/home/node/.codex-business agx-agent codex login --device-auth`
4. Uruchom:
   `docker compose -f docker-compose.agent.yml up -d`

Kontener uruchamia się ponownie razem z Docker Desktop. Co 5 minut pyta bramkę o pracę.

## Na co dzień

- Logi: `$HOME\.agx-usage\worker-docker\worker.log` albo `docker logs agx-agent`.
- Aktualizacja CLI i workera: `docker compose -f docker-compose.agent.yml up -d --build`.
- Zatrzymanie: `docker compose -f docker-compose.agent.yml down`.
- Powrót do trybu bez Dockera: `down`, potem `python gateway\app\collector\agx_worker.py install`.
- Wypchnięcie pracy agenta robisz Ty, z Windows: `cd Documents\AGX\apps\APP-xx; git push origin agx/APP-xx`.
