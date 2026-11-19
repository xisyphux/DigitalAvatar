"""Application factory."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from da_avatar_adapter import OacSignalingClient
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from da_orchestrator.api import Api
from da_orchestrator.auth import Authenticator
from da_orchestrator.config import Settings
from da_orchestrator.llm_proxy import LLMProxy
from da_orchestrator.metrics import Metrics
from da_orchestrator.providers import LLMProvider, VLMProvider, build_llm, build_vlm
from da_orchestrator.session import SessionManager
from da_orchestrator.ws import ControlChannel


def create_app(settings: Settings | None = None, *, llm: LLMProvider | None = None,
               vlm: VLMProvider | None = None, signaling: OacSignalingClient | None = None,
               cleanup_interval_s: float = 5.0) -> FastAPI:
    settings = settings or Settings()
    metrics = Metrics()
    manager = SessionManager(settings, metrics)
    auth = Authenticator(settings)
    llm = llm or build_llm(settings)
    vlm = vlm or build_vlm(settings)
    signaling = signaling or OacSignalingClient(
        settings.oac_base_url, verify_tls=settings.oac_verify_tls, timeout_s=settings.oac_request_timeout_s
    )
    control = ControlChannel(settings, manager, auth, metrics)
    api = Api(settings, manager, auth, metrics, control, signaling)
    proxy = LLMProxy(settings, manager, auth, metrics, llm, vlm)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        manager.start(cleanup_interval_s)
        try:
            yield
        finally:
            await manager.shutdown()
            await llm.aclose()
            await vlm.aclose()
            await signaling.aclose()

    app = FastAPI(title="DigitalAvatar Orchestrator", version="0.1.0", lifespan=lifespan)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type"],
        allow_credentials=False,
    )
    app.include_router(api.router())
    app.include_router(proxy.router())
    app.state.settings = settings
    app.state.manager = manager
    app.state.metrics = metrics
    app.state.auth = auth
    return app
