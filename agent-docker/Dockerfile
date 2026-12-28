# AGX — lokalny agent w kontenerze: Claude Code + Codex CLI na Twoich abonamentach, Go/Node/Python do budowania.
# Uruchamiany na Twoim komputerze (Docker Desktop), nie na serwerze produkcyjnym. Zob. agent-docker/README.md.
FROM golang:bookworm AS go

FROM node:22-bookworm
COPY --from=go /usr/local/go /usr/local/go
RUN apt-get update \
 && apt-get install -y --no-install-recommends python3 python3-pip python3-venv ripgrep jq less \
 && rm -rf /var/lib/apt/lists/* \
 && npm install -g @anthropic-ai/claude-code @openai/codex playwright \
 # Chromium (bez okna) do testów interfejsu przez agenta; wspólny katalog, żeby użytkownik node go widział
 && PLAYWRIGHT_BROWSERS_PATH=/ms-playwright playwright install --with-deps chromium \
 && chmod -R a+rX /ms-playwright \
 && npm cache clean --force \
 # repozytoria są montowane z Windows: inny właściciel plików i końce linii CRLF z kopii roboczej
 && git config --system safe.directory '*' \
 && git config --system core.autocrlf input

ENV PATH=/usr/local/go/bin:/home/node/go/bin:$PATH \
    GOTOOLCHAIN=auto \
    AGX_CONTAINER=1 \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright \
    NODE_PATH=/usr/local/lib/node_modules \
    DISABLE_AUTOUPDATER=1 \
    PYTHONUNBUFFERED=1

# na serwerze UID/GID = użytkownik właściciela (np. deploy), żeby pliki w apps/ należały do niego
ARG AGX_UID=1000
ARG AGX_GID=1000
RUN if [ "$AGX_UID" != 1000 ] || [ "$AGX_GID" != 1000 ]; then \
      groupmod -g "$AGX_GID" node && usermod -u "$AGX_UID" -g "$AGX_GID" node && chown -R node:node /home/node; \
    fi

COPY gateway/app/collector/agx_usage.py gateway/app/collector/agx_worker.py /opt/agx/
USER node
WORKDIR /home/node
RUN mkdir -p .agx-usage/worker .claude .codex .codex-business .npm Documents/AGX/apps go
CMD ["python3", "/opt/agx/agx_worker.py", "loop"]
