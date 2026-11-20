"""OAC LLM handler that routes every turn through the DigitalAvatar orchestrator.

Differences from upstream ``LLMOpenAICompatible``:
* the API key defaults to ``DA_INTERNAL_LLM_KEY`` (the orchestrator's internal key), not a cloud key;
* every request carries ``X-DA-Session-Id: <OAC session id>`` so the orchestrator can fuse the
  matching client's perception events, resolve trigger tokens and apply interrupts;
* a longer request timeout, because the orchestrator may perform a consented vision lookup
  (frame request + VLM) before the first token.

Everything else (history, streaming into TTS, STREAM_CANCEL handling) is inherited unchanged.

Note: OAC's ``import_class`` returns the first non-abstract ``HandlerBase`` subclass found among the
module's attributes, so the upstream module is imported as a module alias (``_upstream``) to make
sure only the bridge class is visible at module level.
"""

from __future__ import annotations

import os
from typing import Optional

import handlers.llm.openai_compatible.llm_handler_openai_compatible as _upstream
from chat_engine.data_models.chat_engine_config_data import ChatEngineConfigModel
from loguru import logger
from openai import OpenAI
from pydantic import BaseModel, Field

SESSION_HEADER = "X-DA-Session-Id"


class OrchestratorBridgeLLMConfig(_upstream.LLMConfig):
    model_name: str = Field(default="da-orchestrator")
    # repr=False: OAC's handler_manager logs every handler config with f"{config}".
    api_key: str = Field(default_factory=lambda: os.getenv("DA_INTERNAL_LLM_KEY", ""), repr=False)
    api_url: str = Field(default="http://127.0.0.1:8100/llm/v1")
    request_timeout_s: float = Field(default=30.0)
    session_header: str = Field(default=SESSION_HEADER)


class HandlerLLMOrchestratorBridge(_upstream.HandlerLLM):
    def get_handler_info(self):
        info = super().get_handler_info()
        info.config_model = OrchestratorBridgeLLMConfig
        return info

    def load(self, engine_config: ChatEngineConfigModel, handler_config: Optional[BaseModel] = None):
        if isinstance(handler_config, OrchestratorBridgeLLMConfig) and not handler_config.api_key:
            raise ValueError("DA_INTERNAL_LLM_KEY is not set; the orchestrator bridge cannot authenticate")
        super().load(engine_config, handler_config)

    def create_context(self, session_context, handler_config=None):
        if not isinstance(handler_config, OrchestratorBridgeLLMConfig):
            handler_config = OrchestratorBridgeLLMConfig()
        context = super().create_context(session_context, handler_config)
        session_id = session_context.session_info.session_id
        try:
            context.client.close()
        except Exception:  # pragma: no cover - best effort
            pass
        context.client = OpenAI(
            api_key=handler_config.api_key,
            base_url=handler_config.api_url,
            timeout=handler_config.request_timeout_s,
            max_retries=0,
            default_headers={handler_config.session_header: str(session_id)},
        )
        logger.info(f"DigitalAvatar bridge: session {session_id} -> {handler_config.api_url}")
        return context
