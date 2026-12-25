"""Client actions (protocol 1.9): LLM tools that ask the connected client to act, e.g. hang up a phone call.

Since 1.10 a client can also share one of the session's ``share_targets`` on screen (``share`` / ``stop_share``).

A client opts in per action by listing ``action.<name>`` in ``session.hello.capabilities``; other clients never
see these tools. The tool only sends ``client.action_request``. The client decides whether and when to act
(``after_speech``: once the avatar has finished its goodbye) and reports back with ``client.action_result``.
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any

from da_protocol import models as m

from da_orchestrator.agent import ToolExecutor
from da_orchestrator.metrics import Metrics
from da_orchestrator.providers import ToolCall
from da_orchestrator.session import Session, new_id

log = logging.getLogger(__name__)

END_CALL_TOOL: dict[str, Any] = {"type": "function", "function": {
    "name": "end_call",
    "description": "挂断你正在接听的这通电话。只在来电方明确道别（如“再见”“Bye”）或明确要求挂断时调用；"
                   "来电方提问或你帮不上忙时不要调用。调用后再用一句简短的话道别，说完电话会自动挂断。",
    "parameters": {"type": "object", "properties": {
        "reason": {"type": "string", "description": "挂断原因，例如“来电方说再见”"}},
        "required": []},
}}
SHARE_TOOL_NAME = "share_screen"
STOP_SHARE_TOOL: dict[str, Any] = {"type": "function", "function": {
    "name": "stop_share",
    "description": "停止共享屏幕。来电方说看完了、不用看了，或者话题已经转到别的事情时调用。",
    "parameters": {"type": "object", "properties": {}, "required": []},
}}
TOOL_ACTIONS: dict[str, m.ClientAction] = {"end_call": m.ClientAction.END_CALL,
                                           SHARE_TOOL_NAME: m.ClientAction.SHARE,
                                           "stop_share": m.ClientAction.STOP_SHARE}
MAX_TRACKED_REQUESTS = 64

# Measured against Qwen3.6-35B-A3B (2026-12-24/25, see docs/benchmarks/container-stack.md): a looser note hung up on
# 3 of 6 ordinary questions, and the model still calls end_call for some (hence the goodbye check below). Without
# GREETED it repeated the client's greeting for 12 of 32 unclear inputs (the "say exactly this" request stays in the
# history); without the language rule the Chinese persona prompt made it answer English callers in Chinese.
CALL_NOTE = ("[电话] 你正在替用户接听一通电话。{greeted}{language}"
             "只有当来电方这句话明确道别（例如“再见”“拜拜”“Bye”）或明确请你挂断时，才调用 end_call 工具，"
             "然后用同一种语言说一句简短的告别语。来电方提问、打招呼、询问你是谁、说“没事”或你帮不上忙时，都不要调用，"
             "正常回答即可。拿不准就不要调用。")
GREETED = ("开场白已经说过了，不要再重复开场白或完整的自我介绍，直接回应来电方刚才说的话；"
           "来电方的话听不清、不完整或没有意义时，礼貌地请对方再说一遍。")
END_CALL_RESULT = "通话会在你说完这句话后自动挂断。现在只用{language}说一句简短的告别语，不要再提问。"
SHARE_NOTE = ("[共享屏幕] 通话中你可以把下面这些内容共享到来电方的屏幕上（名称：什么时候共享）：\n{targets}\n"
              "只有来电方想看、或者你回答时确实需要展示其中某一项时，才调用 share_screen（target 填上面的名称），"
              "然后用一句话告诉来电方你在共享什么。你看不到共享出去的画面，不要描述画面里的具体内容。"
              "来电方说看完了或不用看了时调用 stop_share。不要共享列表以外的内容。")
SHARE_RESULT = ("已经开始把“{target}”共享到来电方的屏幕上，一两秒后对方就能看到。"
                "用{language}说一句话告诉来电方你在共享什么，不要描述你看不到的画面内容。")
STOP_SHARE_RESULT = "共享已停止。用{language}简短确认一下就好。"
NOT_A_GOODBYE = "来电方没有道别，也没有要求挂断。不要挂断，接着正常回答来电方刚才说的话。"
# The model alone is not trusted to hang up: the caller's own words must contain a goodbye or a hang-up request.
_GOODBYE_RE = re.compile(
    r"再见|拜拜|拜了|挂了|挂吧|挂掉|挂断|挂电话|先这样|就这样吧|没别的事|没有别的事|没其他事|没有其他事|不打扰|"
    r"回头聊|下次聊|改天聊|结束通话|\b(?:good\s*)?bye\b|bye-?bye|hang\s*up|that'?s\s+all|that\s+is\s+all|"
    r"talk\s+(?:to\s+you\s+)?later|see\s+you|(?:gotta|have\s+to|got\s+to)\s+go|end\s+(?:the|this)\s+call|take\s+care",
    re.IGNORECASE)


def is_goodbye(text: str) -> bool:
    return bool(_GOODBYE_RE.search(text))


def language_rule(text: str) -> str:
    language = reply_language(text)
    if language in {"中文", "英文"}:
        return f"来电方这句话是{language}，请用{language}回答。"
    return "请用来电方这句话的语言回答。"


def reply_language(text: str) -> str:
    """The deployed persona prompt asks for Chinese; a goodbye to an English caller must still be in English."""
    if re.search(r"[\u3400-\u9fff]", text):
        return "中文"
    if re.search(r"[A-Za-z]", text) and not re.search(r"[^\x00-\x7f\u2018\u2019\u201c\u201d]", text):
        return "英文"
    return "来电方刚才使用的语言"


def capability(action: m.ClientAction) -> str:
    return m.ACTION_CAPABILITY_PREFIX + action.value


def share_tool(targets: list[m.ShareTarget]) -> dict[str, Any]:
    return {"type": "function", "function": {
        "name": SHARE_TOOL_NAME,
        "description": "把用户事先准备好的一项内容（网页或应用）共享到来电方的屏幕上。target 只能从可选值里选。",
        "parameters": {"type": "object", "properties": {
            "target": {"type": "string", "enum": [t.name for t in targets], "description": "要共享的内容名称"},
            "reason": {"type": "string", "description": "为什么共享，例如“来电方想看产品介绍”"}},
            "required": ["target"]},
    }}


def can_share(session: Session | None) -> bool:
    return (session is not None and bool(session.share_targets)
            and session.supports(capability(m.ClientAction.SHARE)))


def action_tools(session: Session | None) -> list[dict[str, Any]]:
    """Tools for the client actions this session's client announced."""
    if session is None:
        return []
    tools = [END_CALL_TOOL] if session.supports(capability(m.ClientAction.END_CALL)) else []
    if can_share(session):
        tools.append(share_tool(session.share_targets))
        if session.supports(capability(m.ClientAction.STOP_SHARE)):
            tools.append(STOP_SHARE_TOOL)
    return tools


def action_notes(session: Session | None, user_text: str = "", *, greeted: bool = False) -> list[str]:
    """``greeted``: the avatar already replied in this conversation (the greeting is only said once)."""
    notes: list[str] = []
    if session is not None and session.supports(capability(m.ClientAction.END_CALL)):
        notes.append(CALL_NOTE.format(greeted=GREETED if greeted else "", language=language_rule(user_text)))
    if can_share(session):
        assert session is not None
        targets = "\n".join(f"- {t.name}：{t.description or '来电方问到相关内容时'}" for t in session.share_targets)
        notes.append(SHARE_NOTE.format(targets=targets))
    return notes


def _result(ok: bool, **fields: Any) -> str:
    return json.dumps({"ok": ok, **fields}, ensure_ascii=False)


async def request_action(session: Session, metrics: Metrics, action: m.ClientAction, reason: str,
                         language: str = "来电方刚才使用的语言", target: str | None = None) -> str:
    """Send ``client.action_request`` (end_call only once per session); the text is the tool result for the LLM."""
    if not session.supports(capability(action)):
        return _result(False, error="当前客户端不支持这个操作")
    once = action == m.ClientAction.END_CALL
    if once and action in session.requested_actions:
        return _result(True, result="已经安排过了，不要再调用。" + END_CALL_RESULT.format(language=language))
    if not session.connected:
        metrics.inc("client_actions_total", action=action.value, outcome="offline")
        return _result(False, error="客户端已断开，无法执行")
    request_id = new_id("act")
    if once:
        session.requested_actions[action] = request_id
    session.action_requests[request_id] = action
    while len(session.action_requests) > MAX_TRACKED_REQUESTS:
        session.action_requests.pop(next(iter(session.action_requests)))
    # A share starts while the avatar says what it is showing; only hanging up waits for the goodbye.
    await session.emit(m.ClientActionRequest, m.ClientActionRequestPayload(
        request_id=request_id, action=action, reason=reason[:256], after_speech=once, target=target))
    metrics.inc("client_actions_total", action=action.value, outcome="requested")
    log.info("client action requested", extra={"session_id": session.id, "action": action.value,
                                               "request_id": request_id, "target": target})
    if action == m.ClientAction.SHARE:
        return _result(True, result=SHARE_RESULT.format(target=target, language=language))
    if action == m.ClientAction.STOP_SHARE:
        return _result(True, result=STOP_SHARE_RESULT.format(language=language))
    return _result(True, result=END_CALL_RESULT.format(language=language))


class ClientActionExecutor:
    """Runs client-action tools and hands every other tool to ``fallback`` (the PPT presenter)."""

    def __init__(self, session: Session, metrics: Metrics, fallback: ToolExecutor | None = None, *,
                 user_text: str = "") -> None:
        self.session = session
        self.metrics = metrics
        self.fallback = fallback
        self.user_text = user_text

    def preamble(self, call: ToolCall) -> str | None:
        if call.name in TOOL_ACTIONS or self.fallback is None:
            return None
        return self.fallback.preamble(call)

    async def execute(self, call: ToolCall) -> str:
        action = TOOL_ACTIONS.get(call.name)
        if action is None:
            if self.fallback is not None:
                return await self.fallback.execute(call)
            return _result(False, error=f"未知工具 {call.name}")
        try:
            args = json.loads(call.arguments or "{}")
        except json.JSONDecodeError:
            args = {}
        if not isinstance(args, dict):
            args = {}
        reason = str(args.get("reason") or "")
        if action == m.ClientAction.END_CALL and not is_goodbye(self.user_text):
            self.metrics.inc("client_actions_total", action=action.value, outcome="blocked")
            log.info("end_call without a goodbye from the caller ignored", extra={"session_id": self.session.id})
            return _result(False, error=NOT_A_GOODBYE)
        target: str | None = None
        if action == m.ClientAction.SHARE:
            names = [t.name for t in self.session.share_targets]
            target = str(args.get("target") or "").strip()
            if target not in names:
                self.metrics.inc("client_actions_total", action=action.value, outcome="unknown_target")
                return _result(False, error=f"没有“{target}”这项共享内容，只能选：{'、'.join(names)}")
        return await request_action(self.session, self.metrics, action, reason, reply_language(self.user_text),
                                    target=target)
