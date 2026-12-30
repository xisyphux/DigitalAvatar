"""OpenAI-compatible `/llm/v1/chat/completions` endpoint consumed by OpenAvatarChat's LLM handler.

OAC keeps doing VAD → ASR → (this endpoint) → TTS → avatar rendering. This endpoint is where
the orchestrator fuses perception context, resolves non-verbal triggers, performs consented
vision lookups, routes to the configured LLM, and enforces interrupt/cancellation.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import json
import logging
import re
import time
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal
from zoneinfo import ZoneInfo

from da_protocol import models as m
from fastapi import APIRouter, Header, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse

from da_orchestrator.agent import ToolExecutor, run_tool_loop
from da_orchestrator.auth import Authenticator, AuthError
from da_orchestrator.client_actions import (
    HOST_INSTRUCTION_PREFIX,
    MEETING_CLOSING_TRIGGER,
    MEETING_TRIGGER_PREFIX,
    VIEW_PREAMBLE,
    VIEW_PREAMBLE_EN,
    VIEW_TOOL_NAME,
    ClientActionExecutor,
    action_notes,
    action_tools,
    addresses_avatar,
    can_view,
    client_skills_message,
    is_blind_call,
    is_display_tool,
    language_rule,
    late_tool_message,
)
from da_orchestrator.config import Settings
from da_orchestrator.fusion import build_context_message, clock_text, needs_vision
from da_orchestrator.metrics import Metrics
from da_orchestrator.motions import MotionRouter
from da_orchestrator.presentation import (
    TOOLS,
    TRIGGER_PREFIX,
    PresentationService,
    Presenter,
    cap_narration,
    skills_message,
    trim_page_opener,
)
from da_orchestrator.providers import LLMProvider, ProviderError, ScreenReader, ToolCall, ToolCallingLLM, VLMProvider
from da_orchestrator.screen_judge import may_be_about_screen, needs_look
from da_orchestrator.session import Session, SessionManager, Turn

log = logging.getLogger(__name__)

SESSION_HEADER = "X-DA-Session-Id"
WEBEX_DUPLEX_HEADER = "X-DA-Webex-Duplex"
AVATAR_TEXT_STREAM_HEADER = "X-DA-Avatar-Text-Stream"
FALLBACK_REPLY = "抱歉，我这边出了点问题，请再说一次。"
# OAC's openai_compatible handler checks for cancellation only when a stream chunk arrives. Without
# heartbeats a superseded request (e.g. VAD split an utterance at a comma) blocks that handler until the
# LLM's first token (2.5-4 s with Codex) before the follow-up request can even be sent.
SSE_HEARTBEAT_S = 0.25
# A presenter command this short ("好的，继续吧") is confirmed with a fixed sentence instead of the LLM.
BARE_COMMAND_CHARS = 16
_END = object()


@dataclass
class PreparedTurn:
    messages: list[dict[str, Any]]
    used_vision: bool
    suppressed: bool = False  # e.g. expired trigger: answer with silence
    suppressed_detail: str = "trigger expired or unknown"
    # "agent": skills are active and the model may call presenter tools; "narration": one slide of a talk.
    kind: Literal["chat", "agent", "narration"] = "chat"
    tools: list[dict[str, Any]] | None = None
    # Runs the tool calls: the presenter, or a ClientActionExecutor in front of it (protocol 1.9 client actions).
    executor: ToolExecutor | None = None
    presenter: Presenter | None = None
    token: str | None = None
    # Spoken instead of asking the LLM (a bare presenter command such as "继续").
    fixed_reply: str | None = None
    # A narration under a time budget is ended at the first sentence end past this many spoken characters.
    max_chars: int | None = None
    avatar_text_stream_key: str | None = None
    # Runs before the model speaks: a look at the screen the caller shares, when their question is about it.
    first_call: ToolCall | None = None


def message_text(message: dict[str, Any]) -> str:
    content = message.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return " ".join(str(p.get("text", "")) for p in content if isinstance(p, dict))
    return ""


def _last_reply(rest: list[dict[str, Any]]) -> str:
    return next((message_text(msg) for msg in reversed(rest[:-1]) if msg.get("role") == "assistant"), "")


def _replace_text(message: dict[str, Any], text: str) -> dict[str, Any]:
    return {**message, "content": text}


def trim_history(messages: list[dict[str, Any]], max_chars: int) -> list[dict[str, Any]]:
    """Newest messages within ``max_chars`` (the last one is always kept)."""
    kept: list[dict[str, Any]] = []
    total = 0
    for msg in reversed(messages):
        size = len(message_text(msg))
        if kept and total + size > max_chars:
            break
        kept.append(msg)
        total += size
    kept.reverse()
    while len(kept) > 1 and kept[0].get("role") == "assistant":
        kept.pop(0)
    return kept


# Since 1.10 (CreateSessionRequest.profile): written by the user the avatar stands in for.
PROFILE_NOTE = ("[用户档案] 你是下面这位用户的数字人替身，代表他（她）和对方交流。以下是用户本人填写的档案："
                "涉及用户本人的问题以档案为准，档案里没有的个人信息不要编造，可以说会转告用户；"
                "档案里的要求优先于你的其他习惯。\n{profile}")


def profile_message(session: Session | None) -> dict[str, str] | None:
    if session is None or not session.profile:
        return None
    return {"role": "system", "content": PROFILE_NOTE.format(profile=session.profile)}


class LLMProxy:
    def __init__(self, settings: Settings, manager: SessionManager, auth: Authenticator, metrics: Metrics,
                 llm: LLMProvider, vlm: VLMProvider, motions: MotionRouter | None = None,
                 presentations: PresentationService | None = None) -> None:
        self.motions = motions
        self.presentations = presentations
        self.settings = settings
        self.manager = manager
        self.auth = auth
        self.metrics = metrics
        self.llm = llm
        self.vlm = vlm
        clock = settings.llm_clock_context
        if clock is None:
            clock = getattr(llm, "name", "") == "openai"
        self._zone = ZoneInfo(settings.timezone) if clock else None

    # ------------------------------------------------------------------ preparation

    async def prepare(self, session: Session | None, turn: Turn | None,
                      messages: list[dict[str, Any]], *, avatar_text_stream_key: str | None = None) -> PreparedTurn:
        system = [msg for msg in messages if msg.get("role") == "system"]
        rest = [msg for msg in messages if msg.get("role") != "system"]
        if session is not None and session.prior_history:
            rest = [*session.prior_history, *rest]
        if self.settings.persona_prompt:
            system = [{"role": "system", "content": self.settings.persona_prompt}]

        # Historic trigger tokens must not leak into the prompt (the last message is resolved below).
        for i, msg in enumerate(rest[:-1]):
            text = message_text(msg)
            if m.TRIGGER_TOKEN_RE.search(text):
                rest[i] = _replace_text(msg, m.TRIGGER_TOKEN_RE.sub("[触发事件]", text))
        if not rest or rest[-1].get("role") != "user":
            return PreparedTurn(messages=system + rest, used_vision=False)

        user_text = message_text(rest[-1])
        closing = False
        token_match = m.TRIGGER_TOKEN_RE.search(user_text)
        if token_match:
            trigger = session.consume_trigger(token_match.group(0)) if session else None
            if trigger is None:
                self.metrics.inc("triggers_rejected_total")
                return PreparedTurn(messages=[], used_vision=False, suppressed=True)
            if trigger.reason.startswith(TRIGGER_PREFIX):
                presenter = session.presenter if session is not None else None
                narration = presenter.begin_narration(trigger, system) if presenter is not None else None
                if narration is None:  # the user moved to another slide before this one was spoken
                    self.metrics.inc("triggers_rejected_total")
                    return PreparedTurn(messages=[], used_vision=False, suppressed=True)
                self.metrics.inc("presentation_narrations_total")
                return PreparedTurn(messages=narration.messages, used_vision=False, kind="narration",
                                    presenter=presenter, token=narration.token, max_chars=narration.max_chars,
                                    avatar_text_stream_key=avatar_text_stream_key)
            self.metrics.inc("triggers_consumed_total", reason=trigger.reason)
            if trigger.reason.startswith(MEETING_TRIGGER_PREFIX):
                rest[-1] = _replace_text(rest[-1], f"{HOST_INSTRUCTION_PREFIX} {trigger.instruction}")
                closing = trigger.reason == MEETING_CLOSING_TRIGGER
            else:
                rest[-1] = _replace_text(rest[-1], f"[触发事件] {trigger.instruction}")
            user_text = ""

        # In a meeting the avatar only answers when it is addressed (or instructed by its client).
        if session is not None and user_text and not addresses_avatar(session, user_text):
            self.metrics.inc("meeting_utterances_ignored_total")
            return PreparedTurn(messages=[], used_vision=False, suppressed=True,
                                suppressed_detail="meeting utterance not addressed to the avatar")

        presenter = self._presenter_for(session)
        command = None
        duration_note = None
        if presenter is not None and user_text:
            await presenter.on_user_turn(turn, avatar_text_stream_key, user_text=user_text)
            duration_note = await presenter.note_duration_request(user_text)
            command = await presenter.apply_spoken_command(user_text)

        vision_note: str | None = None
        unavailable: str | None = None
        used_vision = False
        deck_on_screen = presenter is not None and presenter.active
        blind = session is not None and is_blind_call(session)  # its call note already says what it cannot see
        if session is not None and user_text and not deck_on_screen and not blind and needs_vision(user_text):
            vision_note, unavailable = await self._vision_lookup(session, turn, user_text)
            used_vision = vision_note is not None

        motion_note = await self._voice_motion(session, user_text)
        summary = session.perception.summary() if session is not None else ""
        clock = clock_text(datetime.now(self._zone)) if self._zone is not None else None
        context = build_context_message(summary, vision_note=vision_note, vision_unavailable_reason=unavailable,
                                        clock=clock)
        extra = [{"role": "system", "content": note} for note in (context, motion_note) if note]
        if (profile := profile_message(session)) is not None:
            extra.insert(0, profile)
        if session is not None and (late := late_tool_message(session)) is not None:
            extra.append({"role": "system", "content": late})
        client_tools = (action_tools(session, reserved=frozenset(t["function"]["name"] for t in TOOLS))
                        if isinstance(self.llm, ToolCallingLLM) else [])
        if (session is not None and blind and client_tools and user_text
                and await self._asks_about_unseen_screen(session, user_text, rest)):
            # "你能识别 PPT 吗？" made the model open its own settings window, which also blocks the caller's own share.
            client_tools = [tool for tool in client_tools if not is_display_tool(tool["function"]["name"])]
        viewer = functools.partial(self._view_shared_screen, session, turn) if session is not None else None
        if client_tools:
            greeted = any(msg.get("role") == "assistant" for msg in rest[:-1])
            extra += [{"role": "system", "content": note}
                      for note in action_notes(session, message_text(rest[-1]), greeted=greeted)]
        if presenter is not None and session is not None:
            extra += [{"role": "system", "content": skills_message(session.skills)},
                      {"role": "system", "content": presenter.context_message()}]
            if duration_note is not None:
                extra.append({"role": "system", "content": duration_note})
            if command is not None:
                extra.append({"role": "system", "content": command.note})
            rest = trim_history(rest, self.settings.presentation_history_chars)
            # An executed spoken command must not be repeated by a tool call (it would skip a slide twice). A bare
            # command gets a fixed confirmation: models tend to start narrating (and inventing) the next slide.
            bare = command is not None and len(re.sub(r"\s+", "", user_text)) <= BARE_COMMAND_CHARS
            executor: ToolExecutor = (ClientActionExecutor(session, self.metrics, presenter, user_text=user_text,
                                                           closing=closing, viewer=viewer)
                                      if client_tools else presenter)
            return PreparedTurn(messages=system + extra + rest, used_vision=used_vision, kind="agent",
                                tools=None if command is not None else [*TOOLS, *client_tools], executor=executor,
                                presenter=presenter,
                                fixed_reply=command.reply if bare and command is not None else None,
                                avatar_text_stream_key=avatar_text_stream_key)
        client_skills = session is not None and (session.client_tools or session.meeting is not None) and session.skills
        if client_skills:
            assert session is not None
            extra.append({"role": "system", "content": client_skills_message(session.skills)})
        if session is not None and user_text and (client_skills or session.meeting is not None):
            # Closest to the utterance: Chinese skills, agendas and openings otherwise pull replies to English into
            # Chinese (the call note's own language rule comes before them).
            extra.append({"role": "system", "content": language_rule(user_text)})
        if client_tools and session is not None:
            return PreparedTurn(messages=system + extra + rest, used_vision=used_vision, tools=client_tools,
                                first_call=await self._first_look(session, user_text, rest),
                                executor=ClientActionExecutor(session, self.metrics, user_text=user_text,
                                                              closing=closing, viewer=viewer))
        return PreparedTurn(messages=system + extra + rest, used_vision=used_vision)

    def _presenter_for(self, session: Session | None) -> Presenter | None:
        """Skill turns: the user enabled skills and the LLM provider can call tools.

        A client with its own tools (protocol 1.11 client_tools) handles its skills itself, and a meeting's skills
        are its client's agenda: no presenter."""
        if (session is None or session.client_tools or session.meeting is not None or self.presentations is None
                or not self.settings.presentation_enabled
                or not session.skills or not isinstance(self.llm, ToolCallingLLM)):
            return None
        return self.presentations.presenter(session)

    async def _voice_motion(self, session: Session | None, user_text: str) -> str | None:
        """Play a preset motion the user asked for ("把手抬起来") and tell the LLM it is happening."""
        if self.motions is None or session is None or not user_text:
            return None
        motion = self.motions.match(session, user_text)
        if motion is None or not await self.motions.apply(session, motion.id, "voice"):
            return None
        return (f"[动作指令] 用户请你做“{motion.label}”这个动作，你的形象已经在做了。"
                "请用一句简短自然的话回应，不要解释技术细节。")

    async def _vision_lookup(self, session: Session, turn: Turn | None,
                             question: str) -> tuple[str | None, str | None]:
        if not session.consent.camera_upload:
            self.metrics.inc("vision_lookups_total", outcome="no_consent")
            return None, "用户尚未授权上传摄像头画面。如果用户询问画面内容，请礼貌说明需要在客户端开启“允许上传画面”。"
        started = time.perf_counter()
        if turn is not None:
            await session.emit(m.AssistantTurn, m.TurnPayload(
                turn_id=turn.turn_id, phase=m.TurnPhase.VISION_LOOKUP, elapsed_ms=turn.elapsed_ms(),
            ))
        frame = await session.request_frame(reason="user asked about something visual")
        if frame is None:
            self.metrics.inc("vision_lookups_total", outcome="no_frame")
            return None, "暂时无法获取摄像头画面（客户端未响应或已关闭摄像头）。"
        try:
            description = await asyncio.wait_for(
                self.vlm.describe(image_b64=frame.data_b64, mime=frame.mime, question=question),
                self.settings.vlm_timeout_s,
            )
        except (TimeoutError, ProviderError) as exc:
            self.metrics.inc("vision_lookups_total", outcome="error")
            log.warning("vision lookup failed", extra={"session_id": session.id, "error": str(exc)})
            return None, "视觉服务暂时不可用。"
        finally:
            self.metrics.observe("vision_lookup_ms", (time.perf_counter() - started) * 1000)
        self.metrics.inc("vision_lookups_total", outcome="ok")
        return description, None

    async def _asks_about_unseen_screen(self, session: Session, user_text: str, rest: list[dict[str, Any]]) -> bool:
        """The caller means their own screen, which the avatar does not see (they share nothing, or it may not look)."""
        if can_view(session) and session.remote_share_active:
            return False
        if any(is_display_tool(name) for name in session.succeeded_tools):
            return False  # "这一页" may be the avatar's own window
        return may_be_about_screen(user_text) and await needs_look(self.llm, user_text, _last_reply(rest))

    async def _first_look(self, session: Session, user_text: str, rest: list[dict[str, Any]]) -> ToolCall | None:
        if not user_text or not session.remote_share_active or not can_view(session):
            return None
        last_reply = _last_reply(rest)
        if not await needs_look(self.llm, user_text, last_reply):
            return None
        question = user_text
        earlier = [message_text(msg) for msg in rest[:-1] if msg.get("role") == "user"]
        if earlier and last_reply.startswith((VIEW_PREAMBLE, VIEW_PREAMBLE_EN)):  # "那华东呢？"
            question = f"{user_text}（上一个问题：{earlier[-1][:100]}）"
        return ToolCall(f"look_{uuid.uuid4().hex[:8]}", VIEW_TOOL_NAME,
                        json.dumps({"question": question}, ensure_ascii=False))

    async def _view_shared_screen(self, session: Session, turn: Turn | None, question: str) -> tuple[str | None, str]:
        """What the caller's shared screen shows now, or None and why it could not be seen."""
        if not isinstance(self.vlm, ScreenReader):
            return None, "这台服务器没有启用看图"
        started = time.perf_counter()
        if turn is not None:
            await session.emit(m.AssistantTurn, m.TurnPayload(
                turn_id=turn.turn_id, phase=m.TurnPhase.VISION_LOOKUP, elapsed_ms=turn.elapsed_ms(),
            ))
        if not session.frame_bucket.allow():
            self.metrics.inc("shared_screen_views_total", outcome="rate_limited")
            return None, "看得太频繁了，请稍等几秒再问"
        frame = await session.request_shared_screen(reason="caller asked about the shared screen")
        if frame is None:
            stopped = not session.remote_share_active
            self.metrics.inc("shared_screen_views_total", outcome="stopped" if stopped else "no_frame")
            return None, "对方已经停止共享" if stopped else "没有收到共享的画面"
        received = time.perf_counter()
        try:
            content = await asyncio.wait_for(
                self.vlm.read_screen(image_b64=frame.data_b64, mime=frame.mime, question=question),
                self.settings.vlm_timeout_s)
        except (TimeoutError, ProviderError) as exc:
            self.metrics.inc("shared_screen_views_total", outcome="error")
            log.warning("reading the shared screen failed", extra={"session_id": session.id, "error": str(exc)})
            return None, "看图服务暂时不可用"
        if not session.remote_share_active:  # stopped (or not allowed any more) while the model was reading
            self.metrics.inc("shared_screen_views_total", outcome="stopped")
            return None, "对方已经停止共享"
        self.metrics.inc("shared_screen_views_total", outcome="ok" if content else "error")
        self.metrics.observe("shared_screen_view_ms", (time.perf_counter() - started) * 1000)
        log.info("shared screen read", extra={
            "session_id": session.id, "width": frame.width, "height": frame.height,
            "frame_ms": round((received - started) * 1000), "vlm_ms": round((time.perf_counter() - received) * 1000)})
        return (content, "") if content else (None, "没能读出画面内容")

    # ------------------------------------------------------------------ streaming

    async def generate(self, session: Session | None, turn: Turn | None,
                       prepared: PreparedTurn) -> AsyncIterator[str]:
        """Yield text deltas, stopping promptly when the turn is interrupted or superseded."""
        if prepared.suppressed:
            self.metrics.inc("turns_total", outcome="suppressed")
            if session is not None and turn is not None:
                session.end_turn(turn)
                await session.emit(m.AssistantTurn, m.TurnPayload(
                    turn_id=turn.turn_id, phase=m.TurnPhase.CANCELLED, elapsed_ms=turn.elapsed_ms(),
                    detail=prepared.suppressed_detail,
                ))
            return
        queue: asyncio.Queue[object] = asyncio.Queue(maxsize=256)

        async def produce() -> None:
            try:
                stream: AsyncIterator[str]
                if prepared.fixed_reply is not None:
                    stream = _single(prepared.fixed_reply)
                elif prepared.tools and prepared.executor is not None and isinstance(self.llm, ToolCallingLLM):
                    stream = run_tool_loop(self.llm, prepared.messages, prepared.tools, prepared.executor,
                                           max_tokens=self.settings.llm_max_tokens,
                                           max_steps=self.settings.presentation_tool_steps,
                                           first_call=prepared.first_call)
                else:
                    stream = self.llm.stream_chat(
                        prepared.messages, max_tokens=self.settings.llm_max_tokens,
                        conversation_id=session.id if session is not None else None,
                    )
                    if prepared.kind == "narration":
                        stream = trim_page_opener(stream)
                        if prepared.max_chars is not None:
                            stream = cap_narration(stream, prepared.max_chars)
                async for delta in stream:
                    await queue.put(delta)
            except ProviderError as exc:
                await queue.put(exc)
            except Exception as exc:
                log.warning("LLM response processing failed", extra={"error_type": type(exc).__name__})
                await queue.put(ProviderError("LLM response processing failed"))
            finally:
                await queue.put(_END)

        producer = asyncio.create_task(produce())
        cancel_wait: asyncio.Task[bool] | None = (
            asyncio.create_task(turn.cancel_event.wait()) if turn is not None else None
        )
        outcome = m.TurnPhase.COMPLETED
        first = True
        spoken: list[str] = []
        try:
            while True:
                getter = asyncio.create_task(queue.get())
                waiters: set[asyncio.Task[Any]] = {getter}
                if cancel_wait is not None:
                    waiters.add(cancel_wait)
                done, _ = await asyncio.wait(waiters, return_when=asyncio.FIRST_COMPLETED)
                if getter not in done:
                    getter.cancel()
                    outcome = m.TurnPhase.CANCELLED
                    break
                item = getter.result()
                if item is _END:
                    break
                if isinstance(item, ProviderError):
                    outcome = m.TurnPhase.FAILED
                    log.warning("llm provider error", extra={"error": str(item)})
                    yield FALLBACK_REPLY
                    break
                if session is not None and turn is not None and not session.is_turn_current(turn):
                    outcome = m.TurnPhase.CANCELLED
                    break
                if first and session is not None and turn is not None:
                    first = False
                    self.metrics.observe("turn_first_token_ms", turn.elapsed_ms())
                    await session.emit(m.AssistantTurn, m.TurnPayload(
                        turn_id=turn.turn_id, phase=m.TurnPhase.FIRST_TOKEN, elapsed_ms=turn.elapsed_ms(),
                        used_vision=prepared.used_vision,
                    ))
                spoken.append(str(item))
                yield str(item)
        except asyncio.CancelledError:
            outcome = m.TurnPhase.CANCELLED  # OAC closed the HTTP stream (barge-in inside OAC)
            raise
        finally:
            producer.cancel()
            if cancel_wait is not None:
                cancel_wait.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await producer
            self.metrics.inc("turns_total", outcome=outcome.value)
            if prepared.presenter is not None and prepared.kind != "chat":
                prepared.presenter.on_turn_finished(prepared.kind, outcome, "".join(spoken), prepared.token,
                                                     turn=turn, avatar_text_stream_key=prepared.avatar_text_stream_key)
            if session is not None and turn is not None:
                session.end_turn(turn)
                with contextlib.suppress(Exception):
                    await asyncio.shield(session.emit(m.AssistantTurn, m.TurnPayload(
                        turn_id=turn.turn_id, phase=outcome, elapsed_ms=turn.elapsed_ms(),
                        used_vision=prepared.used_vision,
                    )))

    # ------------------------------------------------------------------ HTTP

    def router(self) -> APIRouter:
        router = APIRouter()

        @router.get("/llm/v1/models")
        async def list_models(authorization: str | None = Header(default=None)) -> dict[str, Any]:
            self._check_auth(authorization)
            return {"object": "list", "data": [{"id": "da-orchestrator", "object": "model"}]}

        @router.post("/llm/v1/chat/completions", response_model=None)
        async def chat_completions(
            request: Request,
            authorization: str | None = Header(default=None),
            x_da_session_id: str | None = Header(default=None, alias=SESSION_HEADER),
            x_da_avatar_text_stream: str | None = Header(default=None, alias=AVATAR_TEXT_STREAM_HEADER),
        ) -> StreamingResponse | JSONResponse:
            self._check_auth(authorization)
            try:
                body = await request.json()
            except json.JSONDecodeError as exc:
                raise HTTPException(status_code=400, detail="invalid JSON") from exc
            messages = body.get("messages") if isinstance(body, dict) else None
            if not isinstance(messages, list) or not all(isinstance(x, dict) for x in messages):
                raise HTTPException(status_code=400, detail="messages must be a list of objects")
            model = str(body.get("model") or "da-orchestrator")
            stream = bool(body.get("stream", False))

            session = self.manager.resolve_for_avatar(x_da_session_id)
            if session is None:
                self.metrics.inc("llm_requests_unbound_total")
                log.warning("LLM request without resolvable session; no fusion applied",
                            extra={"avatar_session_id": x_da_session_id})
            turn = session.begin_turn() if session is not None else None
            if session is not None and turn is not None:
                await session.emit(m.AssistantTurn, m.TurnPayload(
                    turn_id=turn.turn_id, phase=m.TurnPhase.STARTED, elapsed_ms=0,
                ))
            # Playback from another OAC peer must not be mistaken for this answer after reconnect.
            text_stream_key = x_da_avatar_text_stream
            if (session is None or x_da_session_id is None or not text_stream_key or len(text_stream_key) > 128
                    or not text_stream_key.startswith(x_da_session_id + ":")
                    or not re.fullmatch(m.AVATAR_TEXT_STREAM_KEY_PATTERN, text_stream_key)):
                text_stream_key = None
            try:
                prepared = await self.prepare(session, turn, messages, avatar_text_stream_key=text_stream_key)
            except BaseException:
                if session is not None and turn is not None:
                    session.end_turn(turn)
                raise
            deltas = self.generate(session, turn, prepared)
            completion_id = f"chatcmpl-{uuid.uuid4().hex[:24]}"
            # Webex sessions supply an isolated receive track, which can stay open while avatar audio plays.
            duplex_headers = {WEBEX_DUPLEX_HEADER: "1"} if session and session.presentation_auto_resume else {}
            if stream:
                return StreamingResponse(
                    _sse(deltas, completion_id, model), media_type="text/event-stream",
                    headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no", **duplex_headers},
                )
            text = "".join([d async for d in deltas])
            return JSONResponse({
                "id": completion_id, "object": "chat.completion", "created": int(time.time()), "model": model,
                "choices": [{"index": 0, "message": {"role": "assistant", "content": text},
                             "finish_reason": "stop"}],
            }, headers=duplex_headers)

        return router

    def _check_auth(self, authorization: str | None) -> None:
        try:
            self.auth.verify_internal_key(authorization)
        except AuthError as exc:
            raise HTTPException(status_code=401, detail=exc.code) from exc


async def _sse(deltas: AsyncIterator[str], completion_id: str, model: str,
               heartbeat_s: float = SSE_HEARTBEAT_S) -> AsyncIterator[str]:
    created = int(time.time())

    def chunk(delta: dict[str, Any], finish: str | None) -> str:
        return "data: " + json.dumps({
            "id": completion_id, "object": "chat.completion.chunk", "created": created, "model": model,
            "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
        }, ensure_ascii=False) + "\n\n"

    yield chunk({"role": "assistant", "content": ""}, None)
    pending: asyncio.Task[str] | None = None
    try:
        while True:
            if pending is None:
                pending = asyncio.create_task(_next_delta(deltas))
            done, _ = await asyncio.wait({pending}, timeout=heartbeat_s)
            if not done:
                yield chunk({}, None)  # empty delta: lets the client notice its own cancellation
                continue
            task, pending = pending, None
            try:
                text = task.result()
            except StopAsyncIteration:
                break
            yield chunk({"content": text}, None)
        yield chunk({}, "stop")
        yield "data: [DONE]\n\n"
    finally:
        if pending is not None:
            pending.cancel()  # runs generate()'s cancellation path (turn outcome, Codex interrupt)
            await asyncio.wait({pending})
        aclose = getattr(deltas, "aclose", None)
        if aclose is not None:
            await aclose()


async def _single(text: str) -> AsyncIterator[str]:
    yield text


async def _next_delta(deltas: AsyncIterator[str]) -> str:
    return await anext(deltas)
