"""Multi-step tool calling on top of a streaming LLM: speak text as it arrives, run tools between steps."""

from __future__ import annotations

import json
import logging
import re
from collections.abc import AsyncIterator, Callable, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from da_orchestrator.providers import ProviderError, ToolCall, ToolCallingLLM

log = logging.getLogger(__name__)

_SENTENCE_END = "。！？；，、,.!?;…"
# A turn that already said this much needs no words after a tool whose result is only "done" (showing a page).
QUIET_AFTER_CHARS = 20
MIN_ANSWER_CHARS = 10
# Text spoken in the same step as a tool call is heard before the tool runs; Qwen3.6 then often said it again after the
# result (a settings page described twice). The next step is told what the caller has already heard.
SPOKEN_NOTE = ("[系统提示] 工具已经执行。你在调用工具前已经对对方说过：“{spoken}”。"
               "不要重复已经说过的内容，只补充工具结果带来的新信息；如果没有新内容，就不要再说话。")
# Out of tool rounds, Qwen3.6 with tool_choice "none" sometimes answered nothing at all (the caller heard "我查一下。"
# and then silence): the last round gets no tools and this note.
FINAL_NOTE = ("[系统提示 / System] 不能再调用工具了。现在直接回答对方（用对方说话的语言）："
              "根据工具查到的内容回答；查不到就如实说没查到，不要猜。")
# What the model said it did, held back because no tool did it (see run_tool_loop), and the tools could not fix it.
HONEST_NOTE = ("[系统提示 / System] 你刚才想说“{held}”，但没有工具做成这件事，所以这句话没有说给对方听。"
               "现在用对方说话的语言，用一两句话如实回答：没做成就说没做成或做不到，需要对方先确认或补充信息就直接问，"
               "不要说已经或正在做这件事，也不要提系统提示。")
_CLAUSE_END_RE = re.compile(r"[，,。！？!?；;\n.…]")
_QUESTION_END = "？?"
_SENTENCE_FINAL = "。！？!?；;\n.…"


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
    """Optional executor methods: the avatar must not tell the caller it did something no tool did."""

    def missed_action(self, spoken: str, done: Sequence[str]) -> Reminder | None:
        """A reminder to act if ``spoken`` says the avatar is doing something (\"我把窗口共享给您\") that none of the
        tools in ``done`` did, else None."""
        ...

    def unproven(self, clause: str, sentence: str, done: Sequence[str]) -> bool:
        """Whether ``clause`` (the last one of ``sentence`` so far) claims something none of the tools in ``done``
        achieved, so the caller must not hear it yet."""
        ...

    def wait_line(self) -> str:
        """Said instead of a held claim while the tool runs."""
        ...

    def give_up_line(self) -> str:
        """Said when the model has nothing true to say about what it claimed."""
        ...


class ClaimGate:
    """Lets text through clause by clause and holds everything from the first unproven claim on.

    TTS waits for a clause end anyway, so this adds no delay to ordinary replies.
    """

    def __init__(self, unproven: Callable[[str, str], bool]) -> None:
        self._unproven = unproven
        self._tail = ""
        self._sentence = ""
        self.held = ""

    def feed(self, text: str) -> str:
        self._tail += text
        passed = ""
        while (end := _CLAUSE_END_RE.search(self._tail)) is not None:
            clause, self._tail = self._tail[:end.end()], self._tail[end.end():]
            passed += self._clause(clause)
        return passed

    def flush(self) -> str:
        """The end of the text: what follows the last punctuation mark is a clause too."""
        clause, self._tail = self._tail, ""
        return self._clause(clause) if clause.strip() else ""

    def _clause(self, clause: str) -> str:
        self._sentence += clause
        first = self._sentence == clause
        if self.held or self._unproven(clause, self._sentence):
            self.held += clause
        ended = clause[-1] in _SENTENCE_FINAL
        held_here = self.held and self._sentence.endswith(self.held)
        if held_here and clause[-1] in _QUESTION_END and not first:
            released, self.held = self.held, ""  # "我把窗口共享给您，可以吗？" asks, it does not claim
            clause = released
        if ended:
            self._sentence = ""
        return "" if self.held else clause


def tool_failed(result: str) -> bool:
    """Whether a tool result says ``{"ok": false}``; results in any other form count as done."""
    try:
        parsed = json.loads(result)
    except ValueError:
        return False
    return isinstance(parsed, dict) and parsed.get("ok") is False


async def run_tool_loop(llm: ToolCallingLLM, messages: Sequence[dict[str, Any]], tools: Sequence[dict[str, Any]],
                        executor: ToolExecutor, *, max_tokens: int, max_steps: int,
                        first_call: ToolCall | None = None) -> AsyncIterator[str]:
    """Yield the text to speak. After ``max_steps`` tool rounds the model must answer without tools.

    With an executor that checks claims (``ActionChecker``), a clause that says the avatar did something no tool did is
    held back together with what follows it. It is spoken once a tool of that kind has succeeded. Otherwise the model
    gets one silent extra round in which it must call such a tool, and if that does not help either, the held text is
    dropped and the model answers truthfully.

    ``first_call``: a tool that must run before the model says anything.
    """
    history = list(messages)
    last_char = ""
    spoken: list[str] = []
    done: list[str] = []  # tools that succeeded
    tried: list[str] = []
    held = ""  # carried over a reminder round
    reminded = repairing = honest = False
    round_tools: Sequence[dict[str, Any]] = tools
    choice = "auto"
    check = getattr(executor, "missed_action", None)
    unproven = getattr(executor, "unproven", None)

    def give_up() -> str:
        line = getattr(executor, "give_up_line", None)
        return "" if spoken or line is None else str(line())

    if first_call is not None:
        if note := executor.preamble(first_call):
            last_char = note.rstrip()[-1:]
            yield note
        result = await executor.execute(first_call)
        log.info("tool call", extra={"tool": first_call.name, "step": -1, "result_chars": len(result)})
        history += [{"role": "assistant", "content": "", "tool_calls": [first_call.as_message_entry()]},
                    {"role": "tool", "tool_call_id": first_call.id, "content": result}]
        tried.append(first_call.name)
        if not tool_failed(result):
            done.append(first_call.name)

    for step in range(max_steps + 1):
        final = step == max_steps or honest
        repairing = repairing and not final
        if final and step > 0 and not honest:
            history.append({"role": "user", "content": FINAL_NOTE})
        text: list[str] = []
        calls: list[ToolCall] = []
        gate = None if unproven is None else ClaimGate(lambda clause, sentence: unproven(clause, sentence, done))
        try:
            async for item in llm.stream_chat_tools(history, tools=[] if final else round_tools,
                                                    max_tokens=max_tokens, tool_choice="none" if final else choice):
                if isinstance(item, ToolCall):
                    calls.append(item)
                    continue
                if not item or repairing:
                    continue
                piece = item if gate is None else gate.feed(item)
                if not piece:
                    continue
                if not text and last_char and last_char not in _SENTENCE_END:
                    yield "。"  # keep TTS from gluing text spoken before and after a tool call
                text.append(piece)
                spoken.append(piece)
                last_char = piece.rstrip()[-1:] or last_char
                yield piece
        except ProviderError as exc:
            if not repairing and not honest:
                raise
            log.warning("claimed action: the extra round failed: %s", exc)  # what was said stands
            if line := give_up():
                yield line
            return
        if gate is not None and (piece := gate.flush()):
            if not text and last_char and last_char not in _SENTENCE_END:
                yield "。"
            text.append(piece)
            spoken.append(piece)
            last_char = piece.rstrip()[-1:] or last_char
            yield piece
        if gate is not None and gate.held:
            held = gate.held
        if not calls or final:
            if final:
                if held:
                    log.info("claimed action: not said, no tool did it")
                    if line := give_up():
                        yield line
                return
            claimed = "".join(spoken) + held
            reminder = None if reminded or check is None else check(claimed, tried)
            if reminder is not None:
                history += [{"role": "assistant", "content": "".join(text) + held},
                            {"role": "user", "content": reminder.note}]
                reminded = repairing = True
                able = reminder.tools(tools)
                round_tools, choice = (able, "required" if reminder.force else "auto") if able else (tools, "auto")
                continue
            if repairing:
                log.info("claimed action: the model did not act on the reminder")
            if not held or (tried and len("".join(text).strip()) >= MIN_ANSWER_CHARS):
                return  # after a failed tool, what was said already answers the caller
            history.append({"role": "user", "content": HONEST_NOTE.format(held=held[-300:])})
            held, repairing, honest = "", False, True
            continue
        if repairing:
            log.info("claimed action: the model acted on the reminder", extra={"tools": [c.name for c in calls]})
        repairing = False
        round_tools, choice = tools, "auto"
        history.append({"role": "assistant", "content": "".join(text),
                        "tool_calls": [call.as_message_entry() for call in calls]})
        results: list[str] = []
        for call in calls:
            note = executor.preamble(call)
            if not note and held:
                note = getattr(executor, "wait_line", lambda: "")()
            if note and not last_char:
                last_char = note.rstrip()[-1:]
                yield note
            result = await executor.execute(call)
            log.info("tool call", extra={"tool": call.name, "step": step, "result_chars": len(result)})
            history.append({"role": "tool", "tool_call_id": call.id, "content": result})
            results.append(result)
            tried.append(call.name)
            if not tool_failed(result):
                done.append(call.name)
        unsaid = False
        if held and unproven is not None:
            gate = ClaimGate(lambda clause, sentence: unproven(clause, sentence, done))
            proven = gate.feed(held) + gate.flush()
            unsaid = bool(gate.held)
            if unsaid:
                log.info("claimed action: not said, the tools did not do it",
                         extra={"tools": [c.name for c in calls]})
                history.append({"role": "user", "content": HONEST_NOTE.format(held=gate.held[-300:])})
            if proven:
                spoken.append(proven)
                last_char = proven.rstrip()[-1:] or last_char
                yield proven
            held = ""
        quiet = getattr(executor, "quiet_after", None)
        if (quiet is not None and not unsaid and len("".join(spoken).strip()) >= QUIET_AFTER_CHARS
                and all(quiet(call, result) for call, result in zip(calls, results, strict=True))):
            # Qwen3.6 described a settings page again after showing it, even when told it had said it already.
            log.info("tool step needs no more words", extra={"tools": [c.name for c in calls]})
            return
        if spoken and not unsaid:
            history.append({"role": "user", "content": SPOKEN_NOTE.format(spoken="".join(spoken)[-300:])})
