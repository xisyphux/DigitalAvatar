"""Application factory."""

from __future__ import annotations

import asyncio
import logging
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
from da_orchestrator.motions import MotionRouter
from da_orchestrator.presentation import PresentationService
from da_orchestrator.providers import LLMProvider, VLMProvider, build_llm, build_vlm
from da_orchestrator.session import SessionManager
from da_orchestrator.speech import SpeechServiceClient
from da_orchestrator.transcript_judge import TranscriptJudge
from da_orchestrator.turn_judge import TurnJudge
from da_orchestrator.ws import ControlChannel

log = logging.getLogger(__name__)


async def _warmup(llm: LLMProvider | VLMProvider) -> None:
    """Optionally pre-start slow providers (e.g. `codex app-server`); failures only log."""
    warmup = getattr(llm, "warmup", None)
    if warmup is None:
        return
    try:
        await warmup()
    except Exception as exc:  # never let warmup break startup/shutdown
        log.warning("llm warmup failed: %s", exc, extra={"provider": getattr(llm, "name", "?")})


def create_app(settings: Settings | None = None, *, llm: LLMProvider | None = None,
               vlm: VLMProvider | None = None, signaling: OacSignalingClient | None = None,
               speech: SpeechServiceClient | None = None, cleanup_interval_s: float = 5.0) -> FastAPI:
    settings = settings or Settings()
    metrics = Metrics()
    manager = SessionManager(settings, metrics)
    auth = Authenticator(settings)
    llm = llm or build_llm(settings)
    vlm = vlm or build_vlm(settings, llm)
    signaling = signaling or OacSignalingClient(
        settings.oac_base_url, verify_tls=settings.oac_verify_tls, timeout_s=settings.oac_request_timeout_s,
        internal_key=settings.internal_llm_key.get_secret_value(),
    )
    if speech is None and settings.speech_url:
        speech = SpeechServiceClient(settings.speech_url, token=settings.internal_llm_key.get_secret_value(),
                                     timeout_s=settings.speech_timeout_s)
    motions = MotionRouter(signaling, metrics)
    presentations = PresentationService(settings, metrics) if settings.presentation_enabled else None
    control = ControlChannel(settings, manager, auth, metrics, motions, presentations)
    api = Api(settings, manager, auth, metrics, control, signaling, presentations, speech)
    proxy = LLMProxy(settings, manager, auth, metrics, llm, vlm, motions, presentations)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        manager.start(cleanup_interval_s)
        warmups = [asyncio.create_task(_warmup(provider)) for provider in (llm, vlm)]
        try:
            yield
        finally:
            for warmup in warmups:
                warmup.cancel()
            await asyncio.gather(*warmups, return_exceptions=True)
            await manager.shutdown()
            await llm.aclose()
            await vlm.aclose()
            await signaling.aclose()
            if speech is not None:
                await speech.aclose()

    app = FastAPI(title="DigitalAvatar Orchestrator", version="0.1.0", lifespan=lifespan)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type"],
        allow_credentials=False,
    )
    app.include_router(api.router())
    app.include_router(proxy.router())
    app.include_router(TurnJudge(llm, auth, metrics).router())
    app.include_router(TranscriptJudge(llm, auth, metrics).router())
    app.state.settings = settings
    app.state.manager = manager
    app.state.metrics = metrics
    app.state.auth = auth
    return app
