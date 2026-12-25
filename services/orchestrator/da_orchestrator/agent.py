"""Multi-step tool calling on top of a streaming LLM: speak text as it arrives, run tools between steps."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Sequence
from typing import Any, Protocol

from da_orchestrator.providers import ToolCall, ToolCallingLLM

log = logging.getLogger(__name__)

_SENTENCE_END = "。！？；，、,.!?;…"
# Out of tool rounds, Qwen3.6 with tool_choice "none" sometimes answered nothing at all (the caller heard "我查一下。"
# and then silence): the last round gets no tools and this note.
FINAL_NOTE = ("[系统提示 / System] 不能再调用工具了。现在直接回答对方（用对方说话的语言）："
              "根据工具查到的内容回答；查不到就如实说没查到，不要猜。")


class ToolExecutor(Protocol):
    def preamble(self, call: ToolCall) -> str | None:
        """Something to say before a slow tool runs, if nothing was said yet this turn."""
        ...

    async def execute(self, call: ToolCall) -> str:
        """Run the tool; the returned text becomes the ``tool`` message for the next model step."""
        ...


class ActionChecker(Protocol):
    def missed_action(self, spoken: str, done: Sequence[str]) -> str | None:
        """A note asking the model to act if ``spoken`` says it is doing something (\"我把窗口共享给您\") that none of
        the tools in ``done`` did, else None."""
        ...


async def run_tool_loop(llm: ToolCallingLLM, messages: Sequence[dict[str, Any]], tools: Sequence[dict[str, Any]],
                        executor: ToolExecutor, *, max_tokens: int, max_steps: int) -> AsyncIterator[str]:
    """Yield the text to speak. After ``max_steps`` tool rounds the model must answer without tools.

    A turn that says it is doing something no tool did gets one silent extra round (``executor.missed_action``): the
    model is told nothing happened and may call the tool now; whatever it says in that round is dropped.
    """
    history = list(messages)
    last_char = ""
    spoken: list[str] = []
    done: list[str] = []
    reminded = repairing = False
    for step in range(max_steps + 1):
        final = step == max_steps
        if final and step > 0:
            history.append({"role": "user", "content": FINAL_NOTE})
        text: list[str] = []
        calls: list[ToolCall] = []
        async for item in llm.stream_chat_tools(history, tools=[] if final else tools, max_tokens=max_tokens,
                                                tool_choice="none" if final else "auto"):
            if isinstance(item, ToolCall):
                calls.append(item)
                continue
            if not item or repairing:
                continue
            if not text and last_char and last_char not in _SENTENCE_END:
                yield "。"  # keep TTS from gluing text spoken before and after a tool call
            text.append(item)
            spoken.append(item)
            last_char = item.rstrip()[-1:] or last_char
            yield item
        if not calls:
            check = getattr(executor, "missed_action", None)
            note = None if final or reminded or check is None else check("".join(spoken), done)
            if note is None:
                if repairing:
                    log.info("claimed action: the model did not act on the reminder")
                return
            history += [{"role": "assistant", "content": "".join(text)}, {"role": "user", "content": note}]
            reminded = repairing = True
            continue
        if final:
            return
        if repairing:
            log.info("claimed action: the model acted on the reminder", extra={"tools": [c.name for c in calls]})
        repairing = False
        done += [call.name for call in calls]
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
