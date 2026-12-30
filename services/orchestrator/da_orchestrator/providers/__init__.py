from __future__ import annotations

from da_orchestrator.config import Settings
from da_orchestrator.providers.codex import CodexAppServerLLM, CodexVLM
from da_orchestrator.providers.llm import (
    LLMProvider,
    MockLLM,
    OpenAICompatibleLLM,
    ProviderError,
    ToolCall,
    ToolCallingLLM,
)
from da_orchestrator.providers.vlm import LlmVLM, MockVLM, OpenAICompatibleVLM, ScreenReader, VLMProvider

__all__ = ["LLMProvider", "ProviderError", "ScreenReader", "ToolCall", "ToolCallingLLM", "VLMProvider", "build_llm",
           "build_vlm"]


def build_codex(settings: Settings) -> CodexAppServerLLM:
    return CodexAppServerLLM(
        codex_bin=settings.codex_bin, model=settings.codex_model, effort=settings.codex_effort,
        timeout_s=settings.llm_timeout_s, startup_timeout_s=settings.codex_startup_timeout_s,
        codex_home=settings.codex_home, workdir=settings.codex_workdir, extra_args=settings.codex_extra_args,
        reuse_threads=settings.codex_reuse_threads, prestart_threads=settings.codex_prestart_threads,
        thread_idle_s=settings.codex_thread_idle_s,
        warm_persona=[persona] if (persona := settings.persona_prompt or settings.codex_warm_persona) else [],
    )


def build_llm(settings: Settings) -> LLMProvider:
    if settings.llm_provider == "openai":
        return OpenAICompatibleLLM(
            settings.llm_base_url, settings.llm_api_key.get_secret_value(), settings.llm_model,
            settings.llm_timeout_s,
        )
    if settings.llm_provider == "codex":
        return build_codex(settings)
    return MockLLM(settings.mock_llm_chunk_delay_ms)


def build_vlm(settings: Settings, llm: LLMProvider | None = None) -> VLMProvider:
    if settings.vlm_provider == "openai":
        return OpenAICompatibleVLM(
            settings.vlm_base_url, settings.vlm_api_key.get_secret_value(), settings.vlm_model,
            settings.vlm_timeout_s,
        )
    if settings.vlm_provider == "llm":
        return LlmVLM(settings.llm_base_url, settings.llm_api_key.get_secret_value(), settings.llm_model,
                      settings.vlm_timeout_s)
    if settings.vlm_provider == "codex":
        # Share one `codex app-server` process with the Codex LLM when both are selected.
        if isinstance(llm, CodexAppServerLLM):
            return CodexVLM(llm)
        return CodexVLM(build_codex(settings), owns_backend=True)
    return MockVLM()
