"""Multi-step tool calling on top of a streaming LLM: speak text as it arrives, run tools between steps."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from da_orchestrator.providers import ProviderError, ToolCall, ToolCallingLLM

log = logging.getLogger(__name__)

_SENTENCE_END = "。！？；，、,.!?;…"
# A turn that already said this much needs no words after a tool whose result is only "done" (showing a page).
QUIET_AFTER_CHARS = 20
# Text spoken in the same step as a tool call is heard before the tool runs; Qwen3.6 then often said it again after the
# result (a settings page described twice). The next step is told what the caller has already heard.
SPOKEN_NOTE = ("[系统提示] 工具已经执行。你在调用工具前已经对对方说过：“{spoken}”。"
               "不要重复已经说过的内容，只补充工具结果带来的新信息；如果没有新内容，就不要再说话。")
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


@dataclass(frozen=True)
class Reminder:
    note: str
    # The reminder round may only call a tool whose name contains one of these words (if any is offered); with
    # ``force`` it must call one. Showing or looking something up is forced; sending and booking act for the owner,
    # so the model may still decide not to.
    tool_words: tuple[str, ...] = ()
    force: bool = True

    def tools(self, offered: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
        """The offered tools that can do the claimed thing (never one that stops or ends something)."""
        names = [str(t.get("function", {}).get("name", "")) for t in offered]
        return [t for t, name in zip(offered, names, strict=True)
                if any(word in name for word in self.tool_words) and not name.startswith(("stop_", "end_"))]


class ActionChecker(Protocol):
    def missed_action(self, spoken: str, done: Sequence[str]) -> Reminder | None:
        """A reminder to act if ``spoken`` says the avatar is doing something (\"我把窗口共享给您\") that none of the
        tools in ``done`` did, else None."""
        ...


async def run_tool_loop(llm: ToolCallingLLM, messages: Sequence[dict[str, Any]], tools: Sequence[dict[str, Any]],
                        executor: ToolExecutor, *, max_tokens: int, max_steps: int) -> AsyncIterator[str]:
    """Yield the text to speak. After ``max_steps`` tool rounds the model must answer without tools.

    A turn that says it is doing something no tool did gets one silent extra round (``executor.missed_action``): the
    model is told nothing happened and must call a tool that does it (``tool_choice`` "required", only those tools);
    whatever it says in that round is dropped.
    """
    history = list(messages)
    last_char = ""
    spoken: list[str] = []
    done: list[str] = []
    reminded = repairing = False
    round_tools: Sequence[dict[str, Any]] = tools
    choice = "auto"
    for step in range(max_steps + 1):
        final = step == max_steps
        if final and step > 0:
            history.append({"role": "user", "content": FINAL_NOTE})
        text: list[str] = []
        calls: list[ToolCall] = []
        try:
            async for item in llm.stream_chat_tools(history, tools=[] if final else round_tools,
                                                    max_tokens=max_tokens, tool_choice="none" if final else choice):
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
        except ProviderError as exc:
            if not repairing:
                raise
            log.warning("claimed action: the reminder round failed: %s", exc)  # what was said stands
            return
        if not calls:
            check = getattr(executor, "missed_action", None)
            reminder = None if final or reminded or check is None else check("".join(spoken), done)
            if reminder is None:
                if repairing:
                    log.info("claimed action: the model did not act on the reminder")
                return
            history += [{"role": "assistant", "content": "".join(text)}, {"role": "user", "content": reminder.note}]
            reminded = repairing = True
            able = reminder.tools(tools)
            round_tools, choice = (able, "required" if reminder.force else "auto") if able else (tools, "auto")
            continue
        if final:
            return
        if repairing:
            log.info("claimed action: the model acted on the reminder", extra={"tools": [c.name for c in calls]})
        repairing = False
        round_tools, choice = tools, "auto"
        done += [call.name for call in calls]
        history.append({"role": "assistant", "content": "".join(text),
                        "tool_calls": [call.as_message_entry() for call in calls]})
        results: list[str] = []
        for call in calls:
            note = executor.preamble(call)
            if note and not last_char:
                last_char = note[-1]
                yield note
            result = await executor.execute(call)
            log.info("tool call", extra={"tool": call.name, "step": step, "result_chars": len(result)})
            history.append({"role": "tool", "tool_call_id": call.id, "content": result})
            results.append(result)
        quiet = getattr(executor, "quiet_after", None)
        if (quiet is not None and len("".join(spoken).strip()) >= QUIET_AFTER_CHARS
                and all(quiet(call, result) for call, result in zip(calls, results, strict=True))):
            # Qwen3.6 described a settings page again after showing it, even when told it had said it already.
            log.info("tool step needs no more words", extra={"tools": [c.name for c in calls]})
            return
        if spoken:
            history.append({"role": "user", "content": SPOKEN_NOTE.format(spoken="".join(spoken)[-300:])})
