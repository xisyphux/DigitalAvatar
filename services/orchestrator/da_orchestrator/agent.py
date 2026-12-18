"""Multi-step tool calling on top of a streaming LLM: speak text as it arrives, run tools between steps."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Sequence
from typing import Any, Protocol

from da_orchestrator.providers import ToolCall, ToolCallingLLM

log = logging.getLogger(__name__)

_SENTENCE_END = "。！？；，、,.!?;…"


class ToolExecutor(Protocol):
    def preamble(self, call: ToolCall) -> str | None:
        """Something to say before a slow tool runs, if nothing was said yet this turn."""
        ...

    async def execute(self, call: ToolCall) -> str:
        """Run the tool; the returned text becomes the ``tool`` message for the next model step."""
        ...


async def run_tool_loop(llm: ToolCallingLLM, messages: Sequence[dict[str, Any]], tools: Sequence[dict[str, Any]],
                        executor: ToolExecutor, *, max_tokens: int, max_steps: int) -> AsyncIterator[str]:
    """Yield the text to speak. After ``max_steps`` tool rounds the model must answer without tools."""
    history = list(messages)
    last_char = ""
    for step in range(max_steps + 1):
        final = step == max_steps
        text: list[str] = []
        calls: list[ToolCall] = []
        async for item in llm.stream_chat_tools(history, tools=tools, max_tokens=max_tokens,
                                                tool_choice="none" if final else "auto"):
            if isinstance(item, ToolCall):
                calls.append(item)
                continue
            if not item:
                continue
            if not text and last_char and last_char not in _SENTENCE_END:
                yield "。"  # keep TTS from gluing text spoken before and after a tool call
            text.append(item)
            last_char = item.rstrip()[-1:] or last_char
            yield item
        if not calls or final:
            return
        history.append({"role": "assistant", "content": "".join(text),
                        "tool_calls": [call.as_message_entry() for call in calls]})
        for call in calls:
            note = executor.preamble(call)
            if note and not last_char:
                last_char = note[-1]
                yield note
            result = await executor.execute(call)
            log.info("tool call", extra={"tool": call.name, "step": step, "result_chars": len(result)})
            history.append({"role": "tool", "tool_call_id": call.id, "content": result})
