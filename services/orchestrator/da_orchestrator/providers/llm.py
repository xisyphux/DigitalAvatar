"""LLM providers. All providers stream plain text deltas and must honour task cancellation."""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import AsyncIterator, Sequence
from typing import Any, Protocol

import httpx

log = logging.getLogger(__name__)

ChatMessage = dict[str, Any]


class ProviderError(Exception):
    def __init__(self, message: str, *, timeout: bool = False) -> None:
        super().__init__(message)
        self.timeout = timeout


class LLMProvider(Protocol):
    name: str

    def stream_chat(self, messages: Sequence[ChatMessage], *, max_tokens: int,
                    conversation_id: str | None = None) -> AsyncIterator[str]:
        """Stream the reply to ``messages`` (full OpenAI-style history every call).

        ``conversation_id`` is an opaque per-conversation key; stateful backends may use it to
        reuse server-side state between turns, stateless ones ignore it.
        """
        ...

    async def aclose(self) -> None: ...


class OpenAICompatibleLLM:
    """Streams chat completions from any OpenAI-compatible endpoint (DashScope, vLLM, Ollama...)."""

    name = "openai"

    def __init__(self, base_url: str, api_key: str, model: str, timeout_s: float,
                 transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._model = model
        self._client = httpx.AsyncClient(
            base_url=base_url.rstrip("/") + "/",
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=httpx.Timeout(timeout_s, connect=5.0),
            transport=transport,
        )

    async def stream_chat(self, messages: Sequence[ChatMessage], *, max_tokens: int,
                          conversation_id: str | None = None) -> AsyncIterator[str]:
        body = {"model": self._model, "messages": list(messages), "stream": True, "max_tokens": max_tokens}
        try:
            async with self._client.stream("POST", "chat/completions", json=body) as resp:
                if resp.status_code >= 400:
                    detail = (await resp.aread())[:300].decode(errors="replace")
                    raise ProviderError(f"LLM upstream HTTP {resp.status_code}: {detail}")
                async for line in resp.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        break
                    try:
                        chunk = json.loads(data)
                    except json.JSONDecodeError:
                        log.warning("llm: skipping malformed SSE chunk")
                        continue
                    for choice in chunk.get("choices") or []:
                        content = (choice.get("delta") or {}).get("content")
                        if content:
                            yield content
        except httpx.TimeoutException as exc:
            raise ProviderError("LLM upstream timeout", timeout=True) from exc
        except httpx.HTTPError as exc:
            raise ProviderError(f"LLM upstream error: {exc.__class__.__name__}") from exc

    async def aclose(self) -> None:
        await self._client.aclose()


class MockLLM:
    """Deterministic offline LLM used for tests and the GPU PoC when no LLM key is configured.

    It reads the fused context system message so the end-to-end path (gesture → trigger,
    vision → description) is observable without a real model.
    """

    name = "mock"

    def __init__(self, chunk_delay_ms: int = 30) -> None:
        self._delay = chunk_delay_ms / 1000.0

    @staticmethod
    def compose_reply(messages: Sequence[ChatMessage]) -> str:
        context = "\n".join(
            str(m.get("content", "")) for m in messages if m.get("role") == "system"
        )
        user = ""
        for m in reversed(messages):
            if m.get("role") == "user":
                content = m.get("content")
                if isinstance(content, str):
                    user = content
                elif isinstance(content, list):
                    user = " ".join(str(p.get("text", "")) for p in content if isinstance(p, dict))
                break
        vision = re.search(r"\[视觉观察\](.+)", context)
        if "[触发事件]" in user:
            return "你好呀！很高兴见到你，有什么我可以帮你的吗？"
        if vision:
            return f"我看到{vision.group(1).strip()}。还有什么想了解的吗？"
        if "[视觉不可用]" in context:
            return "抱歉，我现在看不到画面。如果需要我帮你看，请在客户端打开允许上传画面的开关。"
        user = user.strip() or "你好"
        return f"你刚才说：{user}。我是测试模式下的数字人助手，目前使用的是模拟语言模型。"

    async def stream_chat(self, messages: Sequence[ChatMessage], *, max_tokens: int,
                          conversation_id: str | None = None) -> AsyncIterator[str]:
        reply = self.compose_reply(messages)
        # Emit punctuation-delimited chunks, similar to real token streaming granularity for TTS.
        for piece in re.findall(r"[^，。！？,.!?]+[，。！？,.!?]?", reply)[: max(1, max_tokens)]:
            await asyncio.sleep(self._delay)
            yield piece

    async def aclose(self) -> None:
        return None
