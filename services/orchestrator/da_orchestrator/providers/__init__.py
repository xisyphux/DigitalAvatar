from __future__ import annotations

from da_orchestrator.config import Settings
from da_orchestrator.providers.llm import LLMProvider, MockLLM, OpenAICompatibleLLM, ProviderError
from da_orchestrator.providers.vlm import MockVLM, OpenAICompatibleVLM, VLMProvider

__all__ = ["LLMProvider", "ProviderError", "VLMProvider", "build_llm", "build_vlm"]


def build_llm(settings: Settings) -> LLMProvider:
    if settings.llm_provider == "openai":
        return OpenAICompatibleLLM(
            settings.llm_base_url, settings.llm_api_key.get_secret_value(), settings.llm_model,
            settings.llm_timeout_s,
        )
    return MockLLM(settings.mock_llm_chunk_delay_ms)


def build_vlm(settings: Settings) -> VLMProvider:
    if settings.vlm_provider == "openai":
        return OpenAICompatibleVLM(
            settings.vlm_base_url, settings.vlm_api_key.get_secret_value(), settings.vlm_model,
            settings.vlm_timeout_s,
        )
    return MockVLM()
