"""LLM providers. All providers stream plain text deltas and must honour task cancellation."""

from __future__ import annotations

import asyncio
import json
import logging
import math
import re
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable

import httpx

log = logging.getLogger(__name__)

ChatMessage = dict[str, Any]


class ProviderError(Exception):
    def __init__(self, message: str, *, timeout: bool = False) -> None:
        super().__init__(message)
        self.timeout = timeout


def _text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return " ".join(str(part.get("text", "")) for part in content if isinstance(part, dict))
    return ""


def merge_system_messages(messages: Sequence[ChatMessage]) -> list[ChatMessage]:
    """All system messages folded into one leading message, in order.

    The orchestrator adds context as extra system messages, but some chat templates (Qwen3.5 and later)
    reject a system message anywhere except first ("System message must be at the beginning").
    """
    system = [msg for msg in messages if msg.get("role") == "system"]
    if len(system) <= 1 and (not system or messages[0] is system[0]):
        return list(messages)
    merged = "\n\n".join(text for msg in system if (text := _text(msg.get("content")).strip()))
    rest = [msg for msg in messages if msg.get("role") != "system"]
    return ([{"role": "system", "content": merged}] if merged else []) + rest


@dataclass(frozen=True)
class ToolCall:
    """A complete function call requested by the model (OpenAI ``tool_calls`` entry)."""

    id: str
    name: str
    arguments: str

    def as_message_entry(self) -> dict[str, Any]:
        return {"id": self.id, "type": "function", "function": {"name": self.name, "arguments": self.arguments}}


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


@runtime_checkable
class ToolCallingLLM(Protocol):
    """Optional capability: stream text deltas and, at the end of a step, the tool calls the model made."""

    def stream_chat_tools(self, messages: Sequence[ChatMessage], *, tools: Sequence[dict[str, Any]],
                          max_tokens: int, tool_choice: str = "auto") -> AsyncIterator[str | ToolCall]: ...


class _ToolCallBuffer:
    """Accumulates streamed ``delta.tool_calls`` fragments by index."""

    def __init__(self) -> None:
        self._calls: dict[int, dict[str, str]] = {}

    def add(self, fragments: list[dict[str, Any]]) -> None:
        for fragment in fragments:
            entry = self._calls.setdefault(int(fragment.get("index", 0)), {"id": "", "name": "", "arguments": ""})
            if fragment.get("id"):
                entry["id"] = str(fragment["id"])
            function = fragment.get("function") or {}
            if function.get("name"):
                entry["name"] += str(function["name"])
            if function.get("arguments"):
                entry["arguments"] += str(function["arguments"])

    def calls(self) -> list[ToolCall]:
        return [ToolCall(id=c["id"] or f"call_{i}", name=c["name"], arguments=c["arguments"] or "{}")
                for i, c in sorted(self._calls.items()) if c["name"]]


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
        body = {"model": self._model, "messages": merge_system_messages(messages), "stream": True,
                "max_tokens": max_tokens}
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

    async def binary_probability(self, system: str, user: str, *, timeout_s: float) -> float:
        """P("1") over P("1") + P("0") for a prompt that asks for one digit; one generated token, no thinking."""
        body = {"model": self._model, "messages": [{"role": "system", "content": system},
                                                   {"role": "user", "content": user}],
                "max_tokens": 1, "temperature": 0, "logprobs": True, "top_logprobs": 5,
                "chat_template_kwargs": {"enable_thinking": False}}
        try:
            resp = await self._client.post("chat/completions", json=body, timeout=timeout_s)
        except httpx.TimeoutException as exc:
            raise ProviderError("LLM upstream timeout", timeout=True) from exc
        except httpx.HTTPError as exc:
            raise ProviderError(f"LLM upstream error: {exc.__class__.__name__}") from exc
        if resp.status_code >= 400:
            raise ProviderError(f"LLM upstream HTTP {resp.status_code}: {resp.text[:300]}")
        try:
            top = resp.json()["choices"][0]["logprobs"]["content"][0]["top_logprobs"]
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            raise ProviderError("LLM upstream returned no logprobs") from exc
        yes = sum(math.exp(t["logprob"]) for t in top if str(t.get("token", "")).strip() == "1")
        no = sum(math.exp(t["logprob"]) for t in top if str(t.get("token", "")).strip() == "0")
        if yes + no <= 0:
            raise ProviderError("LLM answered neither 1 nor 0")
        return yes / (yes + no)

    async def stream_chat_tools(self, messages: Sequence[ChatMessage], *, tools: Sequence[dict[str, Any]],
                                max_tokens: int, tool_choice: str = "auto") -> AsyncIterator[str | ToolCall]:
        """Like ``stream_chat`` but with OpenAI ``tools``; complete tool calls are yielded after the text."""
        body: dict[str, Any] = {"model": self._model, "messages": merge_system_messages(messages), "stream": True,
                                "max_tokens": max_tokens}
        if tools:
            body["tools"] = list(tools)
            body["tool_choice"] = tool_choice
        buffer = _ToolCallBuffer()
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
                        delta = choice.get("delta") or {}
                        if delta.get("content"):
                            yield delta["content"]
                        if delta.get("tool_calls"):
                            buffer.add(delta["tool_calls"])
        except httpx.TimeoutException as exc:
            raise ProviderError("LLM upstream timeout", timeout=True) from exc
        except httpx.HTTPError as exc:
            raise ProviderError(f"LLM upstream error: {exc.__class__.__name__}") from exc
        for call in buffer.calls():
            yield call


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
        narration = re.search(r"现在讲第 (\d+) 页", context)
        if narration:
            title = re.search(r"本页标题：(.*)", context)
            return f"现在讲第{narration.group(1)}页，{(title.group(1).strip() if title else '')}。"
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

    _PATH_RE = re.compile(r"(?:/|[A-Za-z]:\\)[^\n\"'<>|*?]*?\.pptx", re.IGNORECASE)

    async def stream_chat_tools(self, messages: Sequence[ChatMessage], *, tools: Sequence[dict[str, Any]],
                                max_tokens: int, tool_choice: str = "auto") -> AsyncIterator[str | ToolCall]:
        """Scripted presenter agent: open the deck named in the skills, start, and follow simple commands."""
        names = {str(t.get("function", {}).get("name")) for t in tools} if tool_choice != "none" else set()
        last = messages[-1] if messages else {}
        call: ToolCall | None = None
        reply = ""
        if last.get("role") == "tool":
            previous = next((m for m in reversed(messages) if m.get("role") == "assistant" and m.get("tool_calls")),
                            None)
            called = previous["tool_calls"][-1]["function"]["name"] if previous else ""
            ok = '"ok": true' in str(last.get("content", ""))
            if called == "open_presentation" and ok and "start_presentation" in names:
                call = ToolCall("mock_start", "start_presentation", "{}")
            elif called == "start_presentation" and ok:
                reply = "好的，PPT 已经打开，我们现在开始讲解。"
            else:
                reply = "好的。" if ok else "抱歉，PPT 没能打开。"
        elif last.get("role") == "user":
            text = str(last.get("content", ""))
            system = "\n".join(str(m.get("content", "")) for m in messages if m.get("role") == "system")
            path = self._PATH_RE.search(system)
            if "继续" in text and "control_presentation" in names:
                call = ToolCall("mock_resume", "control_presentation", '{"action": "resume"}')
            elif "下一页" in text and "control_presentation" in names:
                call = ToolCall("mock_next", "control_presentation", '{"action": "next"}')
            elif re.search(r"讲解|介绍", text) and path and "open_presentation" in names:
                call = ToolCall("mock_open", "open_presentation", json.dumps({"path": path.group(0)}))
            else:
                reply = self.compose_reply(messages)
        else:
            reply = self.compose_reply(messages)
        for piece in re.findall(r"[^，。！？,.!?]+[，。！？,.!?]?", reply):
            await asyncio.sleep(self._delay)
            yield piece
        if call is not None:
            yield call