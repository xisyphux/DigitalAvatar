# DigitalAvatar orchestrator image (CPU only).
# Build from the repository root:  docker build -f deploy/docker/orchestrator.Dockerfile -t da-orchestrator .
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

FROM python:3.12-slim
RUN useradd --system --uid 10001 --home /app da
COPY --from=build /app/.venv /app/.venv
ENV PATH="/app/.venv/bin:$PATH" PYTHONUNBUFFERED=1 DA_HOST=0.0.0.0 DA_PORT=8100
USER da
WORKDIR /app
EXPOSE 8100
HEALTHCHECK --interval=15s --timeout=3s --start-period=10s \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8100/healthz',timeout=2).status==200 else 1)"
CMD ["da-orchestrator"]
