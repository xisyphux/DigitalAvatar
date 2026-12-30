"""OAC LLM handler that routes every turn through the DigitalAvatar orchestrator.

Differences from upstream ``LLMOpenAICompatible``:
* the API key defaults to ``DA_INTERNAL_LLM_KEY`` (the orchestrator's internal key), not a cloud key;
* every request carries ``X-DA-Session-Id: <OAC session id>`` so the orchestrator can fuse the
  matching client's perception events, resolve trigger tokens and apply interrupts;
* completion requests carry the current OAC avatar text stream key for correlation with playback;
* a longer request timeout, because the orchestrator may perform a consented vision lookup
  (frame request + VLM) before the first token;
* an optional short filler (``filler_text``, e.g. "嗯，") streamed as soon as the user's turn is complete,
  marked with the ``da_filler`` meta so TTS speaks it at once. It never enters the chat history, which keeps
  the orchestrator's Codex thread reuse matching the previous reply;
* the chat history keeps the punctuation that carries meaning (``spoken_text.filter_text``): upstream's filter made
  the model read its own "16:00" back as "1600".

Everything else (history, streaming into TTS, STREAM_CANCEL handling) is inherited unchanged.

Note: OAC's ``import_class`` returns the first non-abstract ``HandlerBase`` subclass found among the
module's attributes, so the upstream module is imported as a module alias (``_upstream``) to make
sure only the bridge class is visible at module level.
"""

from __future__ import annotations

import os
import re
from typing import Dict, Optional

import handlers.llm.openai_compatible.chat_history_manager as _upstream_history
import handlers.llm.openai_compatible.llm_handler_openai_compatible as _upstream
import httpx
from chat_engine.common.handler_base import HandlerDataInfo
from chat_engine.contexts.handler_context import HandlerContext
from chat_engine.data_models.chat_data.chat_data_model import ChatData
from chat_engine.data_models.chat_data_type import ChatDataType
from chat_engine.data_models.chat_engine_config_data import ChatEngineConfigModel
from chat_engine.data_models.chat_stream_config import ChatStreamConfig
from chat_engine.data_models.runtime_data.data_bundle import DataBundle
from loguru import logger
from openai import DefaultHttpxClient, OpenAI
from pydantic import BaseModel, Field

from da_bridge.playback_correlation import (
    AVATAR_TEXT_STREAM_HEADER,
    WEBEX_DUPLEX_HEADER,
    WEBEX_DUPLEX_STATE,
    scoped_text_stream_key,
)
from da_bridge.spoken_text import filter_text

SESSION_HEADER = "X-DA-Session-Id"
FILLER_META = "da_filler"

_upstream_history.filter_text = filter_text


def _identify_reply(context: HandlerContext, request: httpx.Request) -> None:
    # The upstream handler opens this stream before calling the completion API. Read the same
    # stream here so split input and the optional filler keep their existing lifecycle.
    submitter = context.data_submitter
    streamer = submitter.get_streamer(ChatDataType.AVATAR_TEXT) if submitter is not None else None
    stream = streamer.current_stream if streamer is not None else None
    key = scoped_text_stream_key(context.session_id, stream.identity.stream_key_str if stream else None)
    if key is not None:
        request.headers[AVATAR_TEXT_STREAM_HEADER] = key


class OrchestratorBridgeLLMConfig(_upstream.LLMConfig):
    model_name: str = Field(default="da-orchestrator")
    # repr=False: OAC's handler_manager logs every handler config with f"{config}".
    api_key: str = Field(default_factory=lambda: os.getenv("DA_INTERNAL_LLM_KEY", ""), repr=False)
    api_url: str = Field(default="http://127.0.0.1:8100/llm/v1")
    request_timeout_s: float = Field(default=30.0)
    session_header: str = Field(default=SESSION_HEADER)
    filler_text: str = Field(
        default="", max_length=8,
        description="Spoken right after the user's turn while the reply is generated; empty = off.")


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
        shared_states = getattr(session_context, "shared_states", None)
        try:
            context.client.close()
        except Exception:  # pragma: no cover - best effort
            pass

        def update_webex_duplex(response: httpx.Response) -> None:
            # The authenticated orchestrator enables this only for an explicitly isolated Webex audio route.
            if shared_states is not None and response.is_success:
                setattr(shared_states, WEBEX_DUPLEX_STATE, response.headers.get(WEBEX_DUPLEX_HEADER) == "1")

        context.client = OpenAI(
            api_key=handler_config.api_key,
            base_url=handler_config.api_url,
            timeout=handler_config.request_timeout_s,
            max_retries=0,
            default_headers={handler_config.session_header: str(session_id)},
            http_client=DefaultHttpxClient(
                event_hooks={"request": [lambda request: _identify_reply(context, request)],
                             "response": [update_webex_duplex]},
            ),
        )
        context.da_filler_text = handler_config.filler_text
        logger.info(f"DigitalAvatar bridge: session {session_id} -> {handler_config.api_url}")
        return context

    def handle(self, context: HandlerContext, inputs: ChatData,
               output_definitions: Dict[ChatDataType, HandlerDataInfo]):
        filler = getattr(context, "da_filler_text", "")
        if filler and inputs.type == ChatDataType.HUMAN_TEXT and inputs.is_last_data:
            # Same emptiness test upstream applies before it calls the LLM.
            turn = context.input_texts + (inputs.data.get_main_data() or "")
            if re.sub(r"<\|.*?\|>", "", turn):
                self._say_filler(context, inputs, output_definitions, filler)
        super().handle(context, inputs, output_definitions)

    @staticmethod
    def _say_filler(context: HandlerContext, inputs: ChatData,
                    output_definitions: Dict[ChatDataType, HandlerDataInfo], filler: str) -> None:
        streamer = context.data_submitter.get_streamer(ChatDataType.AVATAR_TEXT)
        if streamer.current_stream is None:  # upstream then streams the reply into this same stream
            streamer.new_stream(sources=[inputs.stream_id], name="openai_compatible",
                                config=ChatStreamConfig(cancelable=True))
        output = DataBundle(output_definitions[ChatDataType.AVATAR_TEXT].definition)
        output.set_main_data(filler)
        output.add_meta(FILLER_META, True)
        streamer.stream_data(output)
