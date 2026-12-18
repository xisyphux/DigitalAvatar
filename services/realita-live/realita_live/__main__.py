"""``python -m realita_live``: serve live Realita sessions on REALITA_HOST:REALITA_PORT."""

from __future__ import annotations

import asyncio
import logging
import os
import signal

from realita_live import library
from realita_live.server import RealitaServer

DEFAULT_PORT = 8390
# 384x640 is the largest canvas measured near real time on one RTX 5090; larger canvases fall behind.
DEFAULT_MAX_PIXELS = 384 * 640


async def _serve() -> None:
    host = os.environ.get("REALITA_HOST", "127.0.0.1")
    port = int(os.environ.get("REALITA_PORT", str(DEFAULT_PORT)))
    max_pixels = int(os.environ.get("REALITA_MAX_PIXELS", str(DEFAULT_MAX_PIXELS)))
    motions = library.load()

    warm_sizes = [size for size in os.environ.get("REALITA_WARMUP", "384x576").split(",") if size.strip()]

    def factory():  # type: ignore[no-untyped-def]
        from realita_live.engine import EngineSettings, RealitaEngine

        engine = RealitaEngine(EngineSettings.from_env(), motions.texts())
        for size in warm_sizes:
            width, height = (int(value) for value in size.strip().split("x"))
            seconds = engine.warm_up(width, height, global_prompt=motions.global_prompt, motion=motions.base)
            logging.getLogger("realita_live").info("warmed up %dx%d in %.1f s", width, height, seconds)
        return engine

    token = os.environ.get("REALITA_TOKEN", "")
    if not token:
        logging.getLogger("realita_live").warning("REALITA_TOKEN is empty: any local process may start sessions")
    server = RealitaServer(factory, motions, max_pixels=max_pixels, token=token)
    listener = await asyncio.start_server(server.handle, host, port, limit=2**20)
    logging.getLogger("realita_live").info("listening on %s:%d", host, port)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)
    loading = asyncio.create_task(server.load())
    async with listener:
        await stop.wait()
    loading.cancel()


def main() -> None:
    logging.basicConfig(level=os.environ.get("REALITA_LOG_LEVEL", "INFO"),
                        format="%(asctime)s %(levelname)s %(name)s %(message)s")
    asyncio.run(_serve())


if __name__ == "__main__":
    main()
