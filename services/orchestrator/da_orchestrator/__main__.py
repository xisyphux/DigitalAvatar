"""`python -m da_orchestrator` / `da-orchestrator` entry point."""

from __future__ import annotations

import sys

import uvicorn

from da_orchestrator.app import create_app
from da_orchestrator.config import Settings
from da_orchestrator.logging_setup import configure_logging


def main() -> None:
    settings = Settings()
    configure_logging(settings.log_level)
    try:
        settings.validate_secrets()
    except ValueError as exc:
        print(f"配置错误: {exc}", file=sys.stderr)
        sys.exit(2)
    uvicorn.run(create_app(settings), host=settings.host, port=settings.port, log_config=None,
                ws_max_size=settings.max_ws_message_bytes, proxy_headers=True)


if __name__ == "__main__":
    main()
