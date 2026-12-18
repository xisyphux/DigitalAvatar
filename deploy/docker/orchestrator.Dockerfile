# DigitalAvatar orchestrator image (CPU only). Two targets:
#   runtime  mock / OpenAI-compatible providers only
#   codex    runtime + Codex CLI 0.171.0 (static musl binary, no Node) for DA_*_PROVIDER=codex
#            (prototype only, ADR-0007). The Codex login is NOT in the image: CODEX_HOME is
#            bind-mounted at runtime by deploy/docker-compose.codex.yml.
# Build from the repository root:
#   docker build -f deploy/docker/orchestrator.Dockerfile --target runtime -t da-orchestrator:dev .
#   docker build -f deploy/docker/orchestrator.Dockerfile --target codex -t da-orchestrator:dev-codex .
FROM python:3.12-slim AS build
COPY --from=ghcr.io/astral-sh/uv:0.8 /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
# Same path as the runtime stage: venv console scripts embed absolute shebangs.
WORKDIR /app
COPY pyproject.toml uv.lock ./
COPY packages/protocol/python packages/protocol/python
COPY services/orchestrator services/orchestrator
COPY services/avatar-adapter services/avatar-adapter
RUN uv sync --frozen --no-dev --no-editable --package da-orchestrator

FROM python:3.12-slim AS codex-dist
# npm tarball of @openai/codex@0.171.0-linux-x64; sha256 verified against the registry's sha512
# integrity. Only the native vendor tree is kept.
ADD --checksum=sha256:e13d67afb0533cc6160b5f4140e4ad07e2acd87adbaa081bbf69b82e90cf4e55 \
    https://registry.npmjs.org/@openai/codex/-/codex-0.171.0-linux-x64.tgz /tmp/codex.tgz
RUN mkdir -p /opt/codex \
 && tar -xzf /tmp/codex.tgz -C /opt/codex --strip-components=3 package/vendor/x86_64-unknown-linux-musl \
 && /opt/codex/bin/codex --version

FROM python:3.12-slim AS runtime
# PPT presenter slide images: LibreOffice (PPTX → PDF), Poppler (PDF → PNG), CJK and metric-compatible
# fonts. Without them the presenter still works; the desktop then shows slide text instead of images.
RUN apt-get update \
 && apt-get install -y --no-install-recommends libreoffice-impress poppler-utils fontconfig \
      fonts-noto-cjk fonts-liberation2 fonts-crosextra-carlito \
 && rm -rf /var/lib/apt/lists/*
COPY deploy/docker/orchestrator/fonts.conf /etc/fonts/local.conf
RUN useradd --system --uid 10001 --home /app da
COPY --from=build /app/.venv /app/.venv
ENV PATH="/app/.venv/bin:$PATH" PYTHONUNBUFFERED=1 DA_HOST=0.0.0.0 DA_PORT=8100
USER da
WORKDIR /app
EXPOSE 8100
HEALTHCHECK --interval=15s --timeout=3s --start-period=10s \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8100/healthz',timeout=2).status==200 else 1)"
CMD ["da-orchestrator"]

FROM runtime AS codex
COPY --from=codex-dist /opt/codex /opt/codex
ENV PATH="/opt/codex/bin:$PATH"
