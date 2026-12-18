"""PPT presenter: Agent-Skills documents plus LLM tools that open, show and narrate a slide deck.

Division of labour (ADR-0012):
* The LLM decides. It reads the user's skill document, calls ``open_presentation`` with the path
  written there, picks the slides, starts and steers the talk with tools, and writes each narration
  from the slide text.
* The orchestrator paces. Every slide is narrated in its own avatar turn (a directed trigger), and
  the next slide only starts after the client reports that the previous reply finished playing
  (``avatar.playback``), so slide changes follow the voice rather than the token stream.

The deck file lives on the user's machine: the client uploads it only for paths written in the
user's own skills, and the files are deleted with the session.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
import shutil
import tempfile
import time
import unicodedata
import urllib.parse
from collections.abc import AsyncIterator, Coroutine
from dataclasses import dataclass
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any, Literal

from da_protocol import models as m

from da_orchestrator.config import Settings
from da_orchestrator.deck import Deck, DeckError, parse_pptx, render_slides, renderer_available
from da_orchestrator.metrics import Metrics
from da_orchestrator.providers import ToolCall
from da_orchestrator.session import Session, Trigger, new_id

log = logging.getLogger(__name__)

TRIGGER_PREFIX = "presentation:"
CLOSING_REASON = "presentation:closing"
# Waiting for the reply that was just generated to be heard: it must start within this time...
PLAYBACK_START_TIMEOUT_S = 5.0
# ...and a reply counts as finished after this much silence (TTS may open a second stream).
PLAYBACK_QUIET_S = 0.6
PLAYBACK_MAX_S = 300.0
# Slide images are published as they are rendered, at most this often.
IMAGE_UPDATE_INTERVAL_S = 1.0
OPEN_PREAMBLE = "好的，我先打开这份PPT，请稍等。"
CONTEXT_SLIDE_CHARS = 800
# read_slides results stay well inside the 16K context together with history and the outline.
READ_SLIDES_MAX = 3
READ_TEXT_CHARS = 1000
READ_NOTES_CHARS = 400
OUTLINE_CHARS = 1600

# "这一页讲的是……" openers that Qwen3 keeps using despite the prompt; dropped from the spoken narration.
_PAGE_OPENER_RE = re.compile(
    r"^\s*(?:这一页|这页|本页|这张PPT|这张幻灯片)(?:主要)?"
    r"(?:讲的是|讲|介绍的是|介绍了|介绍|展示的是|展示了|是)?[，,：:\s]*"
)
_OPENER_BUFFER_CHARS = 12

_PATH_RE = re.compile(
    r"file://[^\s)\]>\"'`]+?\.pptx"
    r"|(?:^|(?<=[\s:：(（\[\"'`<]))(?:~|/)[^\n\"'`<>|*?]*?\.pptx"
    r"|[A-Za-z]:\\[^\n\"'`<>|*?]*?\.pptx",
    re.IGNORECASE | re.MULTILINE,
)

TOOLS: list[dict[str, Any]] = [
    {"type": "function", "function": {
        "name": "open_presentation",
        "description": "打开用户技能文档里指定的 PPT（.pptx）文件：读取每页文字，并在用户屏幕上显示。"
                       "path 必须是技能文档中写的完整路径。返回标题、页数和每页标题。",
        "parameters": {"type": "object", "properties": {
            "path": {"type": "string", "description": "技能文档中给出的 PPT 文件完整路径"}},
            "required": ["path"]},
    }},
    {"type": "function", "function": {
        "name": "read_slides",
        "description": "读取已打开 PPT 中第 start 到 end 页（一次最多 3 页）的文字和备注，用于回答关于具体页面的问题。",
        "parameters": {"type": "object", "properties": {
            "start": {"type": "integer", "minimum": 1}, "end": {"type": "integer", "minimum": 1}},
            "required": ["start"]},
    }},
    {"type": "function", "function": {
        "name": "start_presentation",
        "description": "在用户屏幕上展示已打开的 PPT 并开始逐页讲解。你这句回复播完后，系统会自动逐页讲解并同步翻页，"
                       "所以调用后只需用一句话告诉用户马上开始，不要自己讲具体页面。",
        "parameters": {"type": "object", "properties": {
            "from_slide": {"type": "integer", "minimum": 1, "description": "从第几页开始，默认第 1 页"},
            "slides": {"type": "array", "items": {"type": "integer", "minimum": 1},
                       "description": "只讲这些页（按顺序）；不填则讲全部未隐藏的页"}},
            "required": []},
    }},
    {"type": "function", "function": {
        "name": "control_presentation",
        "description": "控制讲解：next 下一页，previous 上一页，goto 跳到第 slide 页，pause 暂停，"
                       "resume 继续讲，stop 结束讲解。",
        "parameters": {"type": "object", "properties": {
            "action": {"type": "string", "enum": ["next", "previous", "goto", "pause", "resume", "stop"]},
            "slide": {"type": "integer", "minimum": 1, "description": "goto 的目标页码"}},
            "required": ["action"]},
    }},
]

TOOL_RULES = (
    "工具使用规则：\n"
    "- 打开 PPT 必须调用 open_presentation，path 用技能文档里写的完整路径，不要编造路径。\n"
    "- 打开成功后直接调用 start_presentation 开始讲解，两次调用之间不要说话（技能文档要求跳过的页不要放进 slides）。"
    "系统会在你这句回复播完后自动逐页讲解并翻页，所以调用后只用一句话告诉用户马上开始，不要自己讲页面内容。\n"
    "- 讲解中用户提问时，讲解会自动暂停：结合当前页内容简短回答，然后问用户是否继续。"
    "用户说继续时必须调用 control_presentation(action=\"resume\")，不要自己讲后面页面的内容；"
    "要求翻页、跳页、暂停、结束时调用 control_presentation。\n"
    "- 回答会被语音播报：用口语化中文，不要使用 Markdown、列表符号或表情。"
)


# --------------------------------------------------------------------------- skills


def file_url_to_path(url: str) -> str:
    path = urllib.parse.unquote(urllib.parse.urlparse(url).path)
    if re.match(r"^/[A-Za-z]:/", path):  # file:///C:/x.pptx
        path = path[1:].replace("/", "\\")
    return path


def deck_paths(text: str) -> list[str]:
    """``.pptx`` paths written in a skill body: POSIX, ``~/``, Windows or ``file://`` URLs (NFC-normalised)."""
    paths: list[str] = []
    for match in _PATH_RE.finditer(text):
        raw = match.group(0).strip()
        if raw.lower().startswith("file://"):
            raw = file_url_to_path(raw)
        path = unicodedata.normalize("NFC", raw)
        if path not in paths:
            paths.append(path)
    return paths


def allowed_paths(skills: list[m.SkillDocument]) -> list[str]:
    paths: list[str] = []
    for skill in skills:
        for path in deck_paths(skill.body):
            if path not in paths:
                paths.append(path)
    return paths


def _base_name(path: str) -> str:
    return PureWindowsPath(path).name if re.match(r"^[A-Za-z]:\\", path) else PurePosixPath(path).name


def resolve_requested_path(requested: str, allowed: list[str]) -> str | None:
    """The allowed path the model meant. Tolerates a mangled path when the choice is unambiguous."""
    candidate = requested.strip().strip("\"'`")
    if candidate.lower().startswith("file://"):
        candidate = file_url_to_path(candidate)
    candidate = unicodedata.normalize("NFC", candidate)
    if candidate in allowed:
        return candidate
    by_name = [path for path in allowed if _base_name(path) == _base_name(candidate)]
    if len(by_name) == 1:
        return by_name[0]
    return allowed[0] if len(allowed) == 1 else None


def skills_message(skills: list[m.SkillDocument]) -> str:
    parts = ["你可以使用下面这些技能（用户在客户端编写的技能文档）。当用户的请求符合某个技能的说明时，"
             "按该技能的要求，用提供的工具完成。"]
    for skill in skills:
        parts.append(f"### 技能 {skill.name}\n适用场景：{skill.description}\n{skill.body.strip()}")
    parts.append(TOOL_RULES)
    return "\n\n".join(parts)


async def trim_page_opener(stream: AsyncIterator[str]) -> AsyncIterator[str]:
    """Drops a leading "这一页讲的是" from a narration stream; only the first few characters are held back."""
    head = ""
    passing = False
    async for delta in stream:
        if passing:
            yield delta
            continue
        head += delta
        if len(head) >= _OPENER_BUFFER_CHARS:
            passing = True
            if trimmed := _PAGE_OPENER_RE.sub("", head, count=1):
                yield trimmed
    if not passing and head:
        yield _PAGE_OPENER_RE.sub("", head, count=1)


def _result(ok: bool, **fields: Any) -> str:
    return json.dumps({"ok": ok, **fields}, ensure_ascii=False)


# --------------------------------------------------------------------------- spoken commands

_CN_DIGITS = {"零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
_NEGATION_RE = re.compile(r"(?:不要|不用|别|先不|暂时不|不想|不再)")
_RESUME_RE = re.compile(r"继续|接着(?:讲|说|往下)|往下讲|讲下去")
_GOTO_RE = re.compile(r"(?:跳到|跳转到|翻到|回到|切到|去)\s*第\s*([0-9一二两三四五六七八九十百]+)\s*页")
_STOP_RE = re.compile(r"结束讲解|停止讲解|不讲了|讲解结束|结束演示")


def chinese_number(text: str) -> int | None:
    """'12', '十二', '二十七', '一百零三' → int (enough for slide numbers)."""
    if text.isdigit():
        return int(text)
    total, current = 0, 0
    for char in text:
        if char in _CN_DIGITS:
            current = _CN_DIGITS[char]
        elif char == "十":
            total += (current or 1) * 10
            current = 0
        elif char == "百":
            total += (current or 1) * 100
            current = 0
        else:
            return None
    return total + current or None


def match_spoken_command(text: str, status: m.PresentationStatus) -> tuple[m.PresentationAction, int | None] | None:
    """Unambiguous presenter commands in what the user said while a talk is running or paused.

    The LLM remains free to call control_presentation for anything else; these are executed directly because a
    smaller model sometimes answers "continue" by inventing the next slide instead of calling the tool.
    """
    if status not in (m.PresentationStatus.PRESENTING, m.PresentationStatus.PAUSED):
        return None
    compact = re.sub(r"\s+", "", text)
    if _STOP_RE.search(compact):
        return (m.PresentationAction.STOP, None)
    if goto := _GOTO_RE.search(compact):
        number = chinese_number(goto.group(1))
        return (m.PresentationAction.GOTO, number) if number else None
    if "下一页" in compact and not _NEGATION_RE.search(compact):
        return (m.PresentationAction.NEXT, None)
    if "上一页" in compact and not _NEGATION_RE.search(compact):
        return (m.PresentationAction.PREVIOUS, None)
    if (status == m.PresentationStatus.PAUSED and len(compact) <= 16 and _RESUME_RE.search(compact)
            and not _NEGATION_RE.search(compact)):
        return (m.PresentationAction.RESUME, None)
    return None


@dataclass(frozen=True)
class SpokenCommand:
    """An executed presenter command: a note for the LLM and, for a bare command, a fixed confirmation."""

    note: str
    reply: str | None


# --------------------------------------------------------------------------- file transfer


class FileRequestError(Exception):
    def __init__(self, status: m.PresentationFileStatus, message: str = "") -> None:
        super().__init__(message or status.value)
        self.status = status
        self.message = message


class UploadRejected(Exception):
    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


@dataclass
class _FileRequest:
    request_id: str
    session_id: str
    path: str
    target: Path
    future: asyncio.Future[Path]


class PresentationService:
    """App-wide part: pending uploads, per-session storage and the renderer configuration."""

    def __init__(self, settings: Settings, metrics: Metrics) -> None:
        self.settings = settings
        self.metrics = metrics
        root = settings.presentation_dir or str(Path(tempfile.gettempdir()) / "da-presentations")
        self.root = Path(root)
        self._requests: dict[str, _FileRequest] = {}
        soffice, pdftoppm = settings.presentation_soffice_bin, settings.presentation_pdftoppm_bin
        self.render_enabled = settings.presentation_render and renderer_available(soffice, pdftoppm)
        if settings.presentation_render and not self.render_enabled:
            log.warning("slide rendering disabled: %s / %s not found; clients will show slide text", soffice, pdftoppm)

    def presenter(self, session: Session) -> Presenter:
        if session.presenter is None:
            session.presenter = Presenter(self, session)
        presenter: Presenter = session.presenter
        return presenter

    def session_dir(self, session_id: str) -> Path:
        path = self.root / session_id
        path.mkdir(parents=True, exist_ok=True, mode=0o700)
        return path

    def remove_session_dir(self, session_id: str) -> None:
        shutil.rmtree(self.root / session_id, ignore_errors=True)

    def upload_url(self, session_id: str, request_id: str) -> str:
        base = self.settings.public_base_url.rstrip("/")
        return f"{base}/v1/sessions/{session_id}/presentation/file?request_id={request_id}"

    def image_url_template(self, session_id: str, deck_id: str) -> str:
        base = self.settings.public_base_url.rstrip("/")
        return f"{base}/v1/sessions/{session_id}/presentation/{deck_id}/slides/{{n}}.png"

    async def request_file(self, session: Session, path: str) -> Path:
        """Ask the client for the deck and wait for the upload (or its refusal)."""
        request_id = new_id("pfr")
        future: asyncio.Future[Path] = asyncio.get_running_loop().create_future()
        target = self.session_dir(session.id) / f"{request_id}.pptx"
        self._requests[request_id] = _FileRequest(request_id, session.id, path, target, future)
        timeout_s = self.settings.presentation_file_timeout_s
        try:
            await session.emit(m.PresentationFileRequest, m.PresentationFileRequestPayload(
                request_id=request_id, path=path[:1024], max_bytes=self.settings.presentation_max_bytes,
                upload_url=self.upload_url(session.id, request_id), timeout_ms=int(timeout_s * 1000),
            ))
            return await asyncio.wait_for(future, timeout_s)
        except BaseException:
            target.unlink(missing_ok=True)
            raise
        finally:
            self._requests.pop(request_id, None)

    async def accept_upload(self, session_id: str, request_id: str, chunks: AsyncIterator[bytes]) -> int:
        request = self._requests.get(request_id)
        if request is None or request.session_id != session_id or request.future.done():
            raise UploadRejected(404, "PRESENTATION_REQUEST_NOT_FOUND")
        size = 0
        try:
            with request.target.open("wb") as fh:
                async for chunk in chunks:
                    size += len(chunk)
                    if size > self.settings.presentation_max_bytes:
                        raise UploadRejected(413, "PRESENTATION_TOO_LARGE")
                    fh.write(chunk)
        except BaseException as exc:
            request.target.unlink(missing_ok=True)
            if isinstance(exc, UploadRejected) and not request.future.done():
                request.future.set_exception(FileRequestError(m.PresentationFileStatus.TOO_LARGE))
            raise
        if size == 0:
            request.target.unlink(missing_ok=True)
            raise UploadRejected(422, "PRESENTATION_EMPTY")
        if not request.future.done():
            request.future.set_result(request.target)
        self.metrics.inc("presentation_uploads_total")
        return size

    def reject(self, session_id: str, payload: m.PresentationFileStatusPayload) -> bool:
        request = self._requests.get(payload.request_id)
        if request is None or request.session_id != session_id or request.future.done():
            return False
        if payload.status == m.PresentationFileStatus.UPLOADING:
            return True
        request.future.set_exception(FileRequestError(payload.status, payload.message))
        return True


# --------------------------------------------------------------------------- presenter


@dataclass
class Narration:
    messages: list[dict[str, Any]]
    token: str
    slide: int | None  # None for the closing words


class Presenter:
    """Per-session deck, slide plan and pacing state machine.

    ``status`` is what the user sees; ``phase`` is what the presenter is waiting for while presenting:
    ``lead_in`` (a tool-driven reply such as "我们开始吧" must finish playing first) or ``narrating``.
    Every transition bumps ``_gen`` so stale watchers and late events become no-ops.
    """

    def __init__(self, service: PresentationService, session: Session) -> None:
        self.service = service
        self.session = session
        self.settings = service.settings
        self.status = m.PresentationStatus.IDLE
        self.deck: Deck | None = None
        self.images = m.SlideImages.PENDING
        self.plan: list[int] = []
        self.cursor = 0
        self.slide_done = False
        self.phase: Literal["idle", "lead_in", "narrating"] = "idle"
        self.message = ""
        self._gen = 0
        self._lead_pending = False
        self._narration_token: str | None = None
        self._narration_started = False
        # Slide whose narration was fully generated and is still being played; if that playback ends
        # normally the slide counts as told even when a question paused the talk meanwhile.
        self._heard_slide: int | None = None
        self._last_narration = ""
        self._playback: set[str] = set()
        self._playback_outcome = m.PlaybackPhase.ENDED
        self._pb_version = 0
        self._pb_cond = asyncio.Condition()
        self._tasks: set[asyncio.Task[Any]] = set()
        self._render_task: asyncio.Task[None] | None = None
        self._closed = False

    # ------------------------------------------------------------------ state

    @property
    def current_slide(self) -> int | None:
        if not self.plan or self.status not in (m.PresentationStatus.PRESENTING, m.PresentationStatus.PAUSED,
                                                m.PresentationStatus.FINISHED):
            return None
        return self.plan[min(self.cursor, len(self.plan) - 1)]

    @property
    def active(self) -> bool:
        """A deck is on screen, so camera vision lookups and gesture greetings would be off-topic."""
        return self.status in (m.PresentationStatus.PRESENTING, m.PresentationStatus.PAUSED,
                               m.PresentationStatus.LOADING)

    def _bump(self) -> int:
        self._gen += 1
        self._lead_pending = False
        return self._gen

    async def emit_state(self, *, include_slides: bool = False) -> None:
        deck = self.deck
        slides = None
        if include_slides and deck is not None:
            slides = [m.SlideSummary(number=s.number, title=s.title[:200], text=s.text[:600], hidden=s.hidden)
                      for s in deck.slides[:m.MAX_DECK_SLIDES]]
        await self.session.emit(m.PresentationState, m.PresentationStatePayload(
            status=self.status,
            deck_id=deck.deck_id if deck else None,
            title=deck.title[:256] if deck else "",
            file_name=deck.file_name[:256] if deck else "",
            slide_count=min(deck.slide_count, m.MAX_DECK_SLIDES) if deck else 0,
            current_slide=self.current_slide,
            plan=self.plan[:m.MAX_DECK_SLIDES],
            images=self.images,
            ready_slides=(sorted(deck.images)[:m.MAX_DECK_SLIDES]
                          if deck and self.images == m.SlideImages.PENDING else []),
            image_url_template=self.service.image_url_template(self.session.id, deck.deck_id) if deck else "",
            slides=slides,
            message=self.message[:512],
        ))

    def context_message(self) -> str:
        """What the LLM needs to know about the deck in ordinary (question / command) turns."""
        deck = self.deck
        if deck is None:
            if self.status == m.PresentationStatus.ERROR and self.message:
                return f"[PPT 讲解状态] 上次打开 PPT 失败：{self.message}"
            return "[PPT 讲解状态] 还没有打开 PPT。"
        lines = [f"[PPT 讲解状态] 已打开《{deck.title}》（{deck.file_name}），共 {deck.slide_count} 页。"]
        current = self.current_slide
        slide = deck.slide(current) if current else None
        if self.status == m.PresentationStatus.PRESENTING and slide:
            lines.append(f"正在讲第 {slide.number} 页「{slide.title}」。")
        elif self.status == m.PresentationStatus.PAUSED and slide:
            done = "已经讲完" if self.slide_done else "还没讲完"
            lines.append(f"讲解已暂停在第 {slide.number} 页「{slide.title}」，这一页{done}。"
                         "用户要求继续时调用 control_presentation(resume)，不要自己讲后面页面的内容。")
        elif self.status == m.PresentationStatus.FINISHED:
            lines.append("已经全部讲完。")
        else:
            lines.append("还没有开始讲解。")
        if self.plan:
            lines.append("本次讲解的页：" + "、".join(str(n) for n in self.plan) + "。")
        outline = "；".join(f"{s.number} {s.title}" for s in deck.slides)
        lines.append("各页标题：" + outline[:OUTLINE_CHARS])
        if slide is not None:
            lines.append(f"第 {slide.number} 页内容：{slide.text[:CONTEXT_SLIDE_CHARS]}")
        return "\n".join(lines)

    # ------------------------------------------------------------------ tools

    def preamble(self, call: ToolCall) -> str | None:
        return OPEN_PREAMBLE if call.name == "open_presentation" else None

    async def execute(self, call: ToolCall) -> str:
        try:
            args = json.loads(call.arguments or "{}")
        except json.JSONDecodeError:
            return _result(False, error="参数不是合法的 JSON")
        if not isinstance(args, dict):
            args = {}
        self.service.metrics.inc("presentation_tool_calls_total", tool=call.name)
        if call.name == "open_presentation":
            return await self._tool_open(str(args.get("path", "")))
        if call.name == "read_slides":
            return self._tool_read(args)
        if call.name == "start_presentation":
            return await self._tool_start(args)
        if call.name == "control_presentation":
            action, slide = args.get("action"), args.get("slide")
            try:
                parsed = m.PresentationAction(str(action))
            except ValueError:
                return _result(False, error=f"不支持的 action：{action}")
            return await self.control(parsed, _int_or_none(slide), via="voice")
        return _result(False, error=f"未知工具 {call.name}")

    async def _tool_open(self, requested: str) -> str:
        allowed = allowed_paths(self.session.skills)
        if not allowed:
            return _result(False, error="技能文档里没有写 .pptx 文件路径。请让用户在技能文档里写上 PPT 的完整路径。")
        path = resolve_requested_path(requested, allowed)
        if path is None:
            return _result(False, error="这个路径不在技能文档里。", allowed_paths=allowed)
        deck = self.deck
        if deck is not None and deck.source_path == path:
            return self._outline_result(deck, reused=True)
        self._bump()
        self._drop_deck()
        name = _base_name(path)
        self.status, self.phase, self.message = m.PresentationStatus.LOADING, "idle", f"正在打开 {name}"
        await self.emit_state()
        started = time.perf_counter()
        try:
            upload = await self.service.request_file(self.session, path)
        except FileRequestError as exc:
            return await self._open_failed(_file_error_text(exc))
        except TimeoutError:
            return await self._open_failed("客户端没有在规定时间内上传 PPT 文件。")
        try:
            data = await asyncio.to_thread(upload.read_bytes)
            deck_id = new_id("deck")
            deck = await asyncio.to_thread(parse_pptx, data, file_name=name, deck_id=deck_id,
                                           max_slide_chars=self.settings.presentation_slide_chars)
        except (DeckError, OSError) as exc:
            upload.unlink(missing_ok=True)
            return await self._open_failed(f"无法读取 PPT：{exc}")
        workdir = self.service.session_dir(self.session.id) / deck.deck_id
        workdir.mkdir(exist_ok=True)
        source = workdir / "source.pptx"
        upload.replace(source)
        deck.source_path, deck.workdir = path, workdir
        self.deck = deck
        self.status, self.message = m.PresentationStatus.READY, ""
        self.images = m.SlideImages.PENDING if self.service.render_enabled else m.SlideImages.UNAVAILABLE
        self.service.metrics.observe("presentation_open_ms", (time.perf_counter() - started) * 1000)
        log.info("deck opened", extra={"session_id": self.session.id, "slides": deck.slide_count,
                                       "bytes": len(data)})
        await self.emit_state(include_slides=True)
        if self.service.render_enabled:
            self._render_task = asyncio.create_task(self._render(deck, source))
        return self._outline_result(deck, reused=False)

    async def _open_failed(self, reason: str) -> str:
        self.status, self.message = m.PresentationStatus.ERROR, reason
        await self.emit_state()
        return _result(False, error=reason)

    def _outline_result(self, deck: Deck, *, reused: bool) -> str:
        return _result(
            True, title=deck.title, file_name=deck.file_name, slide_count=deck.slide_count, already_open=reused,
            slides=[{"n": s.number, "title": s.title} for s in deck.slides],
            hidden=[s.number for s in deck.slides if s.hidden],
            next_step="调用 start_presentation 开始讲解（按技能文档的要求选择要讲的页）。",
        )

    def _tool_read(self, args: dict[str, Any]) -> str:
        deck = self.deck
        if deck is None:
            return _result(False, error="还没有打开 PPT，请先调用 open_presentation。")
        start = max(1, _int_or_none(args.get("start")) or 1)
        end = min(deck.slide_count, max(start, _int_or_none(args.get("end")) or start), start + READ_SLIDES_MAX - 1)
        slides = [{"n": s.number, "title": s.title, "text": s.text[:READ_TEXT_CHARS],
                   "notes": s.notes[:READ_NOTES_CHARS]}
                  for n in range(start, end + 1) if (s := deck.slide(n)) is not None]
        return _result(bool(slides), slides=slides)

    async def _tool_start(self, args: dict[str, Any]) -> str:
        deck = self.deck
        if deck is None or self.status in (m.PresentationStatus.LOADING, m.PresentationStatus.ERROR):
            return _result(False, error="还没有成功打开 PPT，请先调用 open_presentation。")
        requested = args.get("slides")
        if isinstance(requested, list) and requested:
            plan: list[int] = []
            for value in requested:
                number = _int_or_none(value)
                if number is not None and 1 <= number <= deck.slide_count and number not in plan:
                    plan.append(number)
        else:
            first = _int_or_none(args.get("from_slide")) or 1
            plan = [n for n in deck.visible_numbers() if n >= first]
        if not plan:
            return _result(False, error="没有可以讲的页。")
        self.plan, self.cursor, self.slide_done = plan, 0, False
        self.status, self.message = m.PresentationStatus.PRESENTING, ""
        self._begin_lead_in()
        await self.emit_state()
        self.service.metrics.inc("presentations_started_total")
        return _result(True, plan=plan, next_step="讲解会在你这句回复播完后自动开始并自动翻页。"
                                                  "现在只用一句话告诉用户马上开始，"
                                                  "不要讲任何页面的内容。")

    # ------------------------------------------------------------------ control (tools and buttons)

    async def control(self, action: m.PresentationAction, slide: int | None, *,
                      via: Literal["voice", "client"]) -> str:
        deck = self.deck
        if action == m.PresentationAction.STOP:
            self._bump()
            self.plan, self.cursor, self.phase = [], 0, "idle"
            self.status = m.PresentationStatus.READY if deck else m.PresentationStatus.IDLE
            self.message = ""
            await self.emit_state()
            return _result(True, status=self.status.value)
        if deck is None or not self.plan:
            return _result(False, error="现在没有进行中的讲解，请先打开 PPT 并调用 start_presentation。")
        if action == m.PresentationAction.PAUSE:
            await self._pause("讲解已暂停。")
            return _result(True, status=self.status.value, slide=self.current_slide)
        if action == m.PresentationAction.NEXT:
            if self.cursor + 1 >= len(self.plan):
                return _result(False, error="已经是最后一页了。")
            self.cursor += 1
        elif action == m.PresentationAction.PREVIOUS:
            if self.cursor == 0:
                return _result(False, error="已经是第一页了。")
            self.cursor -= 1
        elif action == m.PresentationAction.GOTO:
            if slide is None or not 1 <= slide <= deck.slide_count:
                return _result(False, error=f"页码要在 1 到 {deck.slide_count} 之间。")
            if slide not in self.plan:
                later = next((i for i, n in enumerate(self.plan) if n > slide), len(self.plan))
                self.plan.insert(later, slide)
            self.cursor = self.plan.index(slide)
        elif action == m.PresentationAction.RESUME:
            if self.status == m.PresentationStatus.FINISHED:
                return _result(False, error="已经讲完了；要重讲某页请用 goto。")
            if self.slide_done:
                if self.cursor + 1 >= len(self.plan):
                    return _result(False, error="已经讲到最后一页了。")
                self.cursor += 1
        self.slide_done = False
        self.status, self.message = m.PresentationStatus.PRESENTING, ""
        target = self.plan[self.cursor]
        if via == "voice":
            self._begin_lead_in()
            await self.emit_state()
            return _result(True, slide=target,
                           next_step="你这句回复播完后会自动讲这一页。现在只用一句话简短确认，不要讲页面内容。")
        if action == m.PresentationAction.RESUME:
            # The client does not cut a reply that is still playing; narrate once it is over.
            gen = self._bump()
            self.phase = "lead_in"
            await self.emit_state()
            self._spawn(self._after_reply(gen, "lead_in", start_timeout=0.0))
        else:
            await self._narrate()
        return _result(True, slide=target)

    def _begin_lead_in(self) -> None:
        self._bump()
        self.phase = "lead_in"
        self._lead_pending = True

    async def _pause(self, message: str) -> None:
        self._bump()
        self.status, self.phase, self.message = m.PresentationStatus.PAUSED, "idle", message
        await self.emit_state()

    # ------------------------------------------------------------------ events

    async def on_user_turn(self) -> None:
        """The user spoke (or typed): a question while presenting pauses the talk."""
        if self.status == m.PresentationStatus.PRESENTING:
            await self._pause("讲解已暂停（用户提问）。")

    async def apply_spoken_command(self, text: str) -> SpokenCommand | None:
        """Runs an unambiguous spoken command and says what to tell the user; None when there was none."""
        if self.deck is None or not self.plan:
            return None
        command = match_spoken_command(text, self.status)
        if command is None:
            return None
        action, slide = command
        result = json.loads(await self.control(action, slide, via="voice"))
        self.service.metrics.inc("presentation_spoken_commands_total", action=action.value,
                                 ok=str(result["ok"]).lower())
        if not result["ok"]:
            note = f"[讲解指令] 用户要求{_ACTION_TEXT[action]}，但没有执行：{result.get('error', '')}请用一句话说明。"
            return SpokenCommand(note=note, reply=None)
        if action == m.PresentationAction.STOP:
            return SpokenCommand(note="[讲解指令] 用户要求结束讲解，系统已经结束。请用一句话简短确认。",
                                 reply="好的，讲解就到这里。")
        number = int(result["slide"])
        target = self.deck.slide(number)
        title = f"「{target.title}」" if target and target.title else ""
        note = (f"[讲解指令] 用户要求{_ACTION_TEXT[action]}，系统已经切到第 {number} 页{title}，"
                "你这句回复播完后会自动讲这一页。现在只用一句话简短确认，不要讲任何页面内容，也不要调用工具。")
        replies = {
            m.PresentationAction.RESUME: f"好的，我们继续讲第 {number} 页。",
            m.PresentationAction.NEXT: "好的，我们看下一页。",
            m.PresentationAction.PREVIOUS: "好的，回到上一页。",
            m.PresentationAction.GOTO: f"好的，我们跳到第 {number} 页。",
        }
        return SpokenCommand(note=note, reply=replies.get(action))

    async def on_interrupt(self) -> None:
        if self.status == m.PresentationStatus.PRESENTING:
            await self._pause("讲解已暂停。")

    async def on_playback(self, phase: m.PlaybackPhase, stream_key: str) -> None:
        if phase == m.PlaybackPhase.STARTED:
            self._playback.add(stream_key)
        else:
            self._playback.discard(stream_key)
            self._playback_outcome = phase
            heard = self._heard_slide
            if heard is not None and not self._playback:
                self._heard_slide = None
                if phase == m.PlaybackPhase.ENDED and self.current_slide == heard:
                    self.slide_done = True
        self._pb_version += 1
        async with self._pb_cond:
            self._pb_cond.notify_all()

    def on_turn_finished(self, kind: Literal["agent", "narration"], outcome: m.TurnPhase, text: str,
                         token: str | None = None) -> None:
        if self._closed:
            return
        if kind == "agent":
            if self._lead_pending and self.phase == "lead_in":
                self._lead_pending = False
                self._spawn(self._after_reply(self._gen, "lead_in"))
            return
        if token is None or token != self._narration_token or self.phase != "narrating":
            return
        if outcome == m.TurnPhase.COMPLETED:
            self._last_narration = text.strip()
            self._heard_slide = self.current_slide
            self._spawn(self._after_reply(self._gen, "narration"))
        elif self.status == m.PresentationStatus.PRESENTING:
            reason = "讲解被打断。" if outcome == m.TurnPhase.CANCELLED else "这一页的讲稿生成失败。"
            self._spawn(self._pause(reason + "说“继续”或点继续按钮接着讲。"))

    # ------------------------------------------------------------------ narration

    def begin_narration(self, trigger: Trigger, system: list[dict[str, Any]]) -> Narration | None:
        """Messages for a narration turn; None if the trigger is stale (the user moved on)."""
        deck = self.deck
        if deck is None or trigger.token != self._narration_token:
            return None
        self._narration_started = True
        persona = "\n".join(str(msg.get("content", "")) for msg in system).strip()
        if trigger.reason == CLOSING_REASON:
            content = (f"{persona}\n\n你刚刚讲完了 PPT《{deck.title}》。"
                       "请用一两句话简短收尾，感谢大家，并邀请听众提问。"
                       "不要使用 Markdown 或列表。")
            return Narration([{"role": "system", "content": content},
                              {"role": "user", "content": "讲解结束了，请收尾。"}], trigger.token, None)
        number = int(trigger.reason.rsplit(":", 1)[1])
        slide = deck.slide(number)
        if slide is None:
            return None
        position = self.plan.index(number) + 1 if number in self.plan else self.cursor + 1
        if position == 1:
            opening = "这是开场：先用一句话问好，并说明今天要介绍的主题，再讲本页。"
        elif position == len(self.plan):
            opening = "这是最后一页：讲完本页后，用一句话总结整份 PPT 的要点。"
        else:
            opening = "直接进入本页内容，不要再次问好。"
        skill_notes = "\n\n".join(s.body.strip() for s in self.session.skills if s.body.strip())
        parts = [
            persona,
            f"你正在作为数字人讲解员，现场为听众讲解 PPT《{deck.title}》。这份 PPT 共 {deck.slide_count} 页，"
            f"本次讲 {len(self.plan)} 页，现在讲第 {number} 页（本次讲解的第 {position}/{len(self.plan)} 部分）。",
            "讲解要求：\n"
            "1. 只讲本页，用口语化的中文，3 到 5 句话，大约 80 到 180 个字。\n"
            "2. 第一句直接点出本页主题，可以承接上一页自然过渡，但开头说法要和上一页不同，"
            "不要用“这一页”“本页”“这页”开头；再解释关键信息和它的意义。不要逐字照念，不要罗列全部文字，不要念页码。\n"
            "3. 数字、单位和百分比照抄幻灯片原文（保持阿拉伯数字，如“3.5 亿元”“12.6%”），"
            "不要换算、不要改写成汉字，也不要说幻灯片里没有的数字。\n"
            "   不要使用 Markdown、列表符号、括号注释或表情。\n"
            f"4. {opening}\n"
            "5. 和上一页自然衔接，但不要重复上一页讲过的话。",
        ]
        if skill_notes:
            parts.append(f"用户在技能文档中的讲解要求（优先遵守，其中的文件路径与讲解无关）：\n{skill_notes[:3000]}")
        parts.append(f"上一页的讲解：{self._last_narration or '（无，这是开场）'}")
        parts.append(f"本页标题：{slide.title}")
        parts.append(f"本页文字：\n{slide.text or '（本页没有可读取的文字，请根据标题简要说明）'}")
        if slide.notes:
            parts.append(f"演讲者备注（如果是编辑说明就忽略）：\n{slide.notes}")
        content = "\n\n".join(part for part in parts if part)
        return Narration([{"role": "system", "content": content},
                          {"role": "user", "content": f"请讲第 {number} 页。"}], trigger.token, number)

    async def _narrate(self) -> None:
        gen = self._bump()
        number = self.plan[self.cursor]
        self.phase, self.slide_done = "narrating", False
        trigger = self.session.create_directed_trigger(f"{TRIGGER_PREFIX}slide:{number}", f"讲解第 {number} 页")
        self._narration_token, self._narration_started = trigger.token, False
        await self.emit_state()
        await self._send_trigger(trigger)
        self._spawn(self._expect_narration(gen))

    async def _finish(self) -> None:
        self._bump()
        self.status, self.phase, self.message = m.PresentationStatus.FINISHED, "idle", ""
        await self.emit_state()
        self.service.metrics.inc("presentations_finished_total")
        trigger = self.session.create_directed_trigger(CLOSING_REASON, "讲解收尾")
        self._narration_token, self._narration_started = trigger.token, False
        await self._send_trigger(trigger)

    async def _send_trigger(self, trigger: Trigger) -> None:
        await self.session.emit(m.AvatarTrigger, m.TriggerPayload(
            trigger_id=trigger.trigger_id, token=trigger.token, reason=trigger.reason[:64],
            expires_at_ms=trigger.expires_at_ms,
        ))

    async def _expect_narration(self, gen: int) -> None:
        await asyncio.sleep(self.settings.trigger_ttl_s + 5.0)
        if gen == self._gen and self.phase == "narrating" and not self._narration_started:
            await self._pause("数字人没有响应讲解指令（可能连接中断），请稍后点继续。")

    async def _after_reply(self, gen: int, kind: Literal["lead_in", "narration"],
                           start_timeout: float | None = None) -> None:
        wait = PLAYBACK_START_TIMEOUT_S if start_timeout is None else start_timeout
        outcome = await self._wait_reply_played(gen, wait)
        if gen != self._gen or self.status != m.PresentationStatus.PRESENTING:
            return
        if kind == "lead_in":
            await self._narrate()
            return
        if outcome == m.PlaybackPhase.CANCELLED.value:
            await self._pause("讲解被打断。说“继续”或点继续按钮接着讲。")
            return
        self.slide_done = True
        if self.cursor + 1 < len(self.plan):
            self.cursor += 1
            await self._narrate()
        else:
            await self._finish()

    async def _wait_reply_played(self, gen: int, start_timeout: float) -> str:
        """Wait until the reply that was just generated has been heard; returns ended/cancelled/none/stale."""
        loop = asyncio.get_running_loop()
        start = loop.time()
        hard = start + PLAYBACK_MAX_S
        seen = False
        while True:
            version = self._pb_version
            if gen != self._gen:
                return "stale"
            now = loop.time()
            if now >= hard:
                return "timeout"
            if self._playback:
                seen = True
                await self._wait_change(version, hard - now)
            elif seen:
                if not await self._wait_change(version, PLAYBACK_QUIET_S):
                    return self._playback_outcome.value
            elif now - start >= start_timeout:
                return "none"
            else:
                await self._wait_change(version, start + start_timeout - now)

    async def _wait_change(self, version: int, wait_s: float) -> bool:
        if self._pb_version != version:
            return True
        async with self._pb_cond:
            try:
                await asyncio.wait_for(self._pb_cond.wait_for(lambda: self._pb_version != version), wait_s)
            except TimeoutError:
                return False
        return True

    # ------------------------------------------------------------------ rendering / lifecycle

    async def _render(self, deck: Deck, source: Path) -> None:
        assert deck.workdir is not None
        started = time.perf_counter()
        last_update = float("-inf")

        async def on_page(number: int, path: Path) -> None:
            nonlocal last_update
            if self.deck is not deck:
                return
            deck.images[number] = path
            now = time.perf_counter()
            if number == (self.current_slide or 1) or now - last_update >= IMAGE_UPDATE_INTERVAL_S:
                last_update = now
                await self.emit_state()

        try:
            images = await render_slides(
                source, deck.workdir, slide_count=deck.slide_count, visible=deck.visible_numbers(),
                soffice=self.settings.presentation_soffice_bin, pdftoppm=self.settings.presentation_pdftoppm_bin,
                width=self.settings.presentation_render_width, timeout_s=self.settings.presentation_render_timeout_s,
                priority=self.plan or deck.visible_numbers(), on_page=on_page,
                parallel=self.settings.presentation_render_parallel,
            )
        except (DeckError, TimeoutError, OSError) as exc:
            log.warning("slide rendering failed: %s", exc, extra={"session_id": self.session.id})
            if self.deck is deck:
                self.images = m.SlideImages.UNAVAILABLE
                await self.emit_state()
            return
        self.service.metrics.observe("presentation_render_ms", (time.perf_counter() - started) * 1000)
        if self.deck is deck:
            deck.images = images
            self.images = m.SlideImages.READY
            await self.emit_state()

    def image_path(self, deck_id: str, number: int) -> Path | None:
        deck = self.deck
        if deck is None or deck.deck_id != deck_id:
            return None
        return deck.images.get(number)

    def _drop_deck(self) -> None:
        if self._render_task is not None:
            self._render_task.cancel()
            self._render_task = None
        if self.deck is not None:
            self.deck.cleanup()
        self.deck = None
        self.plan, self.cursor = [], 0
        self._last_narration = ""

    def _spawn(self, coro: Coroutine[Any, Any, None]) -> None:
        if self._closed:
            coro.close()
            return
        task = asyncio.create_task(coro)
        self._tasks.add(task)

        def done(t: asyncio.Task[None]) -> None:
            self._tasks.discard(t)
            if not t.cancelled() and t.exception() is not None:
                log.error("presenter task failed", exc_info=t.exception(), extra={"session_id": self.session.id})

        task.add_done_callback(done)

    async def close(self) -> None:
        self._closed = True
        self._bump()
        tasks = [*self._tasks, *([self._render_task] if self._render_task else [])]
        for task in tasks:
            task.cancel()
        for task in tasks:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        self._drop_deck()
        self.service.remove_session_dir(self.session.id)


_ACTION_TEXT = {
    m.PresentationAction.NEXT: "讲下一页",
    m.PresentationAction.PREVIOUS: "回到上一页",
    m.PresentationAction.GOTO: "跳页",
    m.PresentationAction.PAUSE: "暂停",
    m.PresentationAction.RESUME: "继续讲解",
    m.PresentationAction.STOP: "结束讲解",
}


def _int_or_none(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return None


def _file_error_text(exc: FileRequestError) -> str:
    texts = {
        m.PresentationFileStatus.DENIED: "客户端拒绝读取这个文件（路径不在用户的技能文档里）。",
        m.PresentationFileStatus.NOT_FOUND: "用户电脑上找不到这个文件，请确认技能文档里的路径。",
        m.PresentationFileStatus.TOO_LARGE: "文件太大，超过了上传限制。",
        m.PresentationFileStatus.UNSUPPORTED: "当前客户端不能读取本地文件（需要桌面版）。",
    }
    text = texts.get(exc.status, "客户端读取或上传文件失败。")
    return f"{text}{('（' + exc.message + '）') if exc.message else ''}"
