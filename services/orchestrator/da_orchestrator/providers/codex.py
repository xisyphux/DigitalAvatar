"""Codex CLI as a prototype-only LLM/VLM backend, driven through ``codex app-server``.

One long-lived ``codex app-server`` process (JSON-RPC over stdio JSONL) is shared by all
requests. Every chat request runs as a fresh *ephemeral* thread (nothing persisted to
``~/.codex/sessions``) with a read-only sandbox, ``approvalPolicy=never`` and the local tools
disabled, so the model can only answer with text. ``item/agentMessage/delta`` notifications are
streamed as deltas; cancelling the consumer sends ``turn/interrupt``.

Protocol shapes were taken from ``codex app-server generate-json-schema`` (codex-cli 0.171.0).
The app-server API is marked experimental upstream and may change between Codex releases.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import contextlib
import json
import logging
import os
import shutil
import tempfile
import uuid
from collections.abc import AsyncIterator, Coroutine, Mapping, Sequence
from pathlib import Path
from typing import Any

from da_orchestrator.providers.llm import ChatMessage, ProviderError
from da_orchestrator.providers.vlm import VLM_SYSTEM_PROMPT

log = logging.getLogger(__name__)

CLIENT_INFO = {"name": "da_orchestrator", "title": "DigitalAvatar Orchestrator", "version": "0.1.0"}

# Local tools the voice avatar must never use (shell/file access, sub-agents, connectors...).
DISABLED_FEATURES = (
    "shell_tool", "unified_exec", "view_image", "apps", "plugins", "multi_agent",
    "image_generation", "browser_use", "computer_use", "goals", "tool_suggest", "skill_search",
)
SAFETY_CONFIG = ('web_search="disabled"',)

VOICE_RULES = (
    "你现在是实时语音数字人的对话大脑，不是编程助手。你的文字会被直接转成语音播放给用户。\n"
    "- 用自然口语化的简体中文直接回答，通常一到三句话，除非用户明确要求详细说明。\n"
    "- 不要使用 Markdown、列表、标题、代码块、表情符号或链接。\n"
    "- 不要调用任何工具，不要读取、搜索或修改文件，不要执行命令，不要输出思考过程或进度说明。\n"
    "- 下面的系统说明（人设与感知上下文）优先于你作为编程助手的默认行为。"
)

# Server→client approval requests should not happen with approvalPolicy=never; decline if they do.
_DECLINE_RESPONSES: dict[str, dict[str, Any]] = {
    "item/commandExecution/requestApproval": {"decision": "decline"},
    "item/fileChange/requestApproval": {"decision": "decline"},
    "execCommandApproval": {"decision": "denied"},
    "applyPatchApproval": {"decision": "denied"},
}
_AUTH_HINT = "Codex CLI 未登录或凭据失效：请在服务器上执行 `codex login --device-auth`"
_STREAM_LIMIT = 16 * 1024 * 1024


def _text_of(message: ChatMessage) -> str:
    content = message.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return " ".join(str(p.get("text", "")) for p in content if isinstance(p, dict) and p.get("text"))
    return ""


def build_codex_prompt(messages: Sequence[ChatMessage]) -> tuple[str, str]:
    """Map OpenAI-style chat messages to (developer instructions, single user input text)."""
    system = [t for t in (_text_of(msg).strip() for msg in messages if msg.get("role") == "system") if t]
    developer = "\n\n".join([VOICE_RULES, *system])
    dialog = [msg for msg in messages if msg.get("role") in ("user", "assistant")]
    if dialog and dialog[-1].get("role") == "user":
        history, current = dialog[:-1], _text_of(dialog[-1]).strip()
    else:
        history, current = dialog, ""
    lines = [f"{'用户' if msg.get('role') == 'user' else '助手'}：{_text_of(msg).strip()}" for msg in history]
    lines = [line for line in lines if not line.endswith("：")]
    if not lines:
        return developer, current or "你好"
    parts = ["此前的对话记录（仅供参考）：", *lines, ""]
    parts.append(f"用户现在说：{current}" if current else "请接着上面的对话自然地回应。")
    return developer, "\n".join(parts)


def _is_auth_error(error: Mapping[str, Any]) -> bool:
    info = error.get("codexErrorInfo")
    if info == "unauthorized":
        return True
    if isinstance(info, dict):
        return any(isinstance(d, dict) and d.get("httpStatusCode") in (401, 403) for d in info.values())
    return False


def _require_str(result: Mapping[str, Any], outer: str, inner: str) -> str:
    value = (result.get(outer) or {}).get(inner) if isinstance(result.get(outer), dict) else None
    if not isinstance(value, str) or not value:
        raise ProviderError(f"codex app-server returned no {outer}.{inner}")
    return value


class CodexAppServer:
    """Minimal asyncio JSON-RPC client for one ``codex app-server`` child process."""

    def __init__(self, argv: Sequence[str], *, cwd: str, env: Mapping[str, str],
                 request_timeout_s: float = 10.0) -> None:
        self._argv = list(argv)
        self._cwd = cwd
        self._env = dict(env)
        self._request_timeout_s = request_timeout_s
        self._proc: asyncio.subprocess.Process | None = None
        self._pending: dict[int, asyncio.Future[dict[str, Any]]] = {}
        self._threads: dict[str, asyncio.Queue[dict[str, Any] | None]] = {}
        self._next_id = 0
        self._tasks: list[asyncio.Task[None]] = []
        self._closed = False

    @property
    def alive(self) -> bool:
        return not self._closed and self._proc is not None and self._proc.returncode is None

    @property
    def pid(self) -> int | None:
        return self._proc.pid if self._proc is not None else None

    async def start(self, timeout_s: float) -> None:
        try:
            self._proc = await asyncio.create_subprocess_exec(
                *self._argv, cwd=self._cwd, env=self._env, limit=_STREAM_LIMIT,
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            )
        except OSError as exc:
            self._closed = True
            raise ProviderError(f"cannot start codex app-server ({self._argv[0]}): {exc}") from exc
        self._tasks = [asyncio.create_task(self._read_stdout()), asyncio.create_task(self._drain_stderr())]
        await self.request("initialize", {"clientInfo": CLIENT_INFO}, timeout_s=timeout_s)
        await self._send({"method": "initialized"})

    async def request(self, method: str, params: Mapping[str, Any], *,
                      timeout_s: float | None = None) -> dict[str, Any]:
        if not self.alive:
            raise ProviderError("codex app-server is not running")
        self._next_id += 1
        request_id = self._next_id
        future: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        self._pending[request_id] = future
        try:
            await self._send({"id": request_id, "method": method, "params": dict(params)})
            return await asyncio.wait_for(future, timeout_s or self._request_timeout_s)
        except TimeoutError as exc:
            raise ProviderError(f"codex app-server {method} timed out", timeout=True) from exc
        finally:
            self._pending.pop(request_id, None)

    def subscribe(self, thread_id: str) -> asyncio.Queue[dict[str, Any] | None]:
        queue: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()
        if not self.alive:
            queue.put_nowait(None)
        self._threads[thread_id] = queue
        return queue

    def unsubscribe(self, thread_id: str) -> None:
        self._threads.pop(thread_id, None)

    async def _send(self, message: Mapping[str, Any]) -> None:
        proc = self._proc
        if proc is None or proc.stdin is None or proc.stdin.is_closing():
            raise ProviderError("codex app-server stdin is closed")
        proc.stdin.write((json.dumps(message, ensure_ascii=False) + "\n").encode())
        try:
            await proc.stdin.drain()
        except (BrokenPipeError, ConnectionResetError) as exc:
            raise ProviderError("codex app-server pipe closed") from exc

    async def _read_stdout(self) -> None:
        assert self._proc is not None and self._proc.stdout is not None
        stdout = self._proc.stdout
        try:
            while True:
                try:
                    line = await stdout.readline()
                except ValueError:  # a single line above _STREAM_LIMIT
                    log.warning("codex app-server: dropping oversized line")
                    continue
                if not line:
                    break
                try:
                    message = json.loads(line)
                except json.JSONDecodeError:
                    log.debug("codex app-server: non-JSON stdout line")
                    continue
                if isinstance(message, dict):
                    await self._dispatch(message)
        finally:
            self._closed = True
            for future in self._pending.values():
                if not future.done():
                    future.set_exception(ProviderError("codex app-server exited"))
            for queue in self._threads.values():
                queue.put_nowait(None)

    async def _dispatch(self, message: dict[str, Any]) -> None:
        method = message.get("method")
        if method is None:
            future = self._pending.get(message.get("id", -1))
            if future is None or future.done():
                return
            error = message.get("error")
            if error is not None:
                detail = error.get("message") if isinstance(error, dict) else error
                future.set_exception(ProviderError(f"codex app-server error: {detail}"))
            else:
                result = message.get("result")
                future.set_result(result if isinstance(result, dict) else {})
            return
        if "id" in message:  # server → client request (approvals, tool calls, auth refresh...)
            response = _DECLINE_RESPONSES.get(str(method))
            log.warning("codex app-server request declined", extra={"method": method})
            reply: dict[str, Any] = {"id": message["id"]}
            if response is not None:
                reply["result"] = response
            else:
                reply["error"] = {"code": -32601, "message": "not supported by DigitalAvatar"}
            with contextlib.suppress(ProviderError):
                await self._send(reply)
            return
        params = message.get("params")
        thread_id = params.get("threadId") if isinstance(params, dict) else None
        queue = self._threads.get(thread_id) if isinstance(thread_id, str) else None
        if queue is not None:
            queue.put_nowait(message)

    async def _drain_stderr(self) -> None:
        assert self._proc is not None and self._proc.stderr is not None
        while line := await self._proc.stderr.readline():
            log.debug("codex app-server stderr: %s", line.decode(errors="replace").rstrip()[:300])

    async def aclose(self) -> None:
        self._closed = True
        proc = self._proc
        if proc is not None and proc.returncode is None:
            if proc.stdin is not None:
                proc.stdin.close()
            proc.terminate()
            try:
                await asyncio.wait_for(proc.wait(), 3.0)
            except TimeoutError:
                proc.kill()
                await proc.wait()
        for task in self._tasks:
            task.cancel()
        for task in self._tasks:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task


class CodexAppServerLLM:
    """LLM provider backed by the local Codex CLI login (ChatGPT account or ``CODEX_API_KEY``)."""

    name = "codex"

    def __init__(self, *, codex_bin: str = "codex", model: str = "", effort: str = "low",
                 timeout_s: float = 30.0, startup_timeout_s: float = 20.0, codex_home: str = "",
                 workdir: str = "", extra_args: Sequence[str] = (),
                 command: Sequence[str] | None = None) -> None:
        self._command = list(command) if command else [codex_bin, "app-server"]
        if os.sep in self._command[0] and not os.path.isabs(self._command[0]):
            self._command[0] = os.path.abspath(self._command[0])  # the child runs in the workdir
        self._model = model.strip()
        self._effort = effort.strip()
        self._timeout_s = timeout_s
        self._startup_timeout_s = startup_timeout_s
        self._codex_home = codex_home.strip()
        self._workdir = workdir.strip()
        self._own_workdir = False
        self._extra_args = list(extra_args)
        self._server: CodexAppServer | None = None
        self._authenticated = False
        self._lock = asyncio.Lock()
        self._background: set[asyncio.Task[Any]] = set()
        self._closed = False

    def argv(self) -> list[str]:
        argv = list(self._command)
        for feature in DISABLED_FEATURES:
            argv += ["--disable", feature]
        for override in SAFETY_CONFIG:
            argv += ["-c", override]
        return argv + self._extra_args

    def _child_env(self) -> dict[str, str]:
        # Orchestrator secrets (DA_*) never reach the Codex process.
        env = {k: v for k, v in os.environ.items() if not k.startswith("DA_")}
        if self._codex_home:
            env["CODEX_HOME"] = self._codex_home
        return env

    def ensure_workdir(self) -> str:
        if not self._workdir:
            self._workdir = tempfile.mkdtemp(prefix="da-codex-")
            self._own_workdir = True
        Path(self._workdir).mkdir(parents=True, exist_ok=True)
        return self._workdir

    async def _ready(self) -> CodexAppServer:
        async with self._lock:
            if self._closed:
                raise ProviderError("codex provider is closed")
            if self._server is None or not self._server.alive:
                if self._server is not None:
                    await self._server.aclose()
                server = CodexAppServer(self.argv(), cwd=self.ensure_workdir(), env=self._child_env())
                try:
                    await server.start(self._startup_timeout_s)
                except BaseException:
                    await server.aclose()
                    raise
                self._server, self._authenticated = server, False
                log.info("codex app-server started", extra={"pid": server.pid})
            if not self._authenticated:
                account = await self._server.request("account/read", {})
                info = account.get("account")
                if info is None and account.get("requiresOpenaiAuth", True):
                    # Restart next time so a later `codex login` is picked up without restarting us.
                    await self._server.aclose()
                    self._server = None
                    raise ProviderError(_AUTH_HINT)
                self._authenticated = True
                log.info("codex account ready",
                         extra={"account_type": info.get("type") if isinstance(info, dict) else "none"})
            return self._server

    async def warmup(self) -> None:
        """Start the app-server and check the login, so the first user turn does not pay for it."""
        await self._ready()

    def _spawn(self, coro: Coroutine[Any, Any, Any]) -> None:
        task = asyncio.ensure_future(coro)
        self._background.add(task)
        task.add_done_callback(self._background.discard)
        task.add_done_callback(lambda t: t.cancelled() or t.exception())

    async def run_turn(self, developer: str, items: Sequence[Mapping[str, Any]]) -> AsyncIterator[str]:
        """Run one ephemeral Codex turn and yield the assistant text deltas."""
        server = await self._ready()
        thread_params: dict[str, Any] = {
            "ephemeral": True, "sandbox": "read-only", "approvalPolicy": "never",
            "cwd": self.ensure_workdir(), "developerInstructions": developer,
        }
        if self._model:
            thread_params["model"] = self._model
        thread_id = _require_str(await server.request("thread/start", thread_params), "thread", "id")
        queue = server.subscribe(thread_id)
        turn_id: str | None = None
        finished = False
        try:
            turn_params: dict[str, Any] = {"threadId": thread_id, "input": [dict(i) for i in items]}
            if self._effort:
                turn_params["effort"] = self._effort
            turn_id = _require_str(await server.request("turn/start", turn_params), "turn", "id")
            skipped_items: set[str] = set()
            while True:
                try:
                    message = await asyncio.wait_for(queue.get(), self._timeout_s)
                except TimeoutError as exc:
                    raise ProviderError("Codex turn timed out", timeout=True) from exc
                if message is None:
                    raise ProviderError("codex app-server exited during a turn")
                method = message.get("method")
                params = message.get("params") or {}
                if params.get("turnId", turn_id) != turn_id:
                    continue
                if method == "item/started":
                    item = params.get("item") or {}
                    if item.get("type") == "agentMessage" and item.get("phase") == "commentary":
                        skipped_items.add(str(item.get("id")))
                elif method == "item/agentMessage/delta":
                    delta = params.get("delta")
                    if isinstance(delta, str) and delta and params.get("itemId") not in skipped_items:
                        yield delta
                elif method == "error":
                    error = params.get("error") or {}
                    if _is_auth_error(error):
                        self._authenticated = False
                        raise ProviderError(_AUTH_HINT)
                    if not params.get("willRetry", False):
                        raise ProviderError(f"Codex error: {str(error.get('message', ''))[:200]}")
                elif method == "turn/completed":
                    turn = params.get("turn") or {}
                    if turn.get("id", turn_id) != turn_id:
                        continue
                    finished = True
                    if turn.get("status") == "failed":
                        detail = (turn.get("error") or {}).get("message", "")
                        raise ProviderError(f"Codex turn failed: {str(detail)[:200]}")
                    return
        finally:
            server.unsubscribe(thread_id)
            if server.alive:
                if turn_id is not None and not finished:
                    self._spawn(server.request("turn/interrupt", {"threadId": thread_id, "turnId": turn_id},
                                               timeout_s=5.0))
                self._spawn(server.request("thread/unsubscribe", {"threadId": thread_id}, timeout_s=5.0))

    async def stream_chat(self, messages: Sequence[ChatMessage], *, max_tokens: int) -> AsyncIterator[str]:
        # Codex exposes no per-turn output-token cap; brevity is requested via VOICE_RULES instead.
        developer, prompt = build_codex_prompt(messages)
        async for delta in self.run_turn(developer, [{"type": "text", "text": prompt}]):
            yield delta

    async def aclose(self) -> None:
        async with self._lock:
            self._closed = True
            if self._server is not None:
                await self._server.aclose()
                self._server = None
        for task in list(self._background):
            task.cancel()
        if self._own_workdir:
            shutil.rmtree(self._workdir, ignore_errors=True)


class CodexVLM:
    """Describe one consented frame via Codex image input (``localImage``), sharing the LLM process."""

    name = "codex"

    def __init__(self, backend: CodexAppServerLLM, *, owns_backend: bool = False) -> None:
        self._backend = backend
        self._owns_backend = owns_backend

    async def describe(self, *, image_b64: str, mime: str, question: str) -> str:
        try:
            data = base64.b64decode(image_b64, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise ProviderError("invalid frame encoding") from exc
        suffix = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp"}.get(mime, ".img")
        frames = Path(self._backend.ensure_workdir()) / "frames"
        frames.mkdir(mode=0o700, exist_ok=True)
        path = frames / f"{uuid.uuid4().hex}{suffix}"
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(data)
            items = [{"type": "localImage", "path": str(path)}, {"type": "text", "text": f"用户的问题：{question}"}]
            parts = [d async for d in self._backend.run_turn(VLM_SYSTEM_PROMPT, items)]
        finally:
            path.unlink(missing_ok=True)  # frames are never retained after the lookup
        text = "".join(parts).strip()
        if not text:
            raise ProviderError("Codex returned an empty description")
        return text

    async def aclose(self) -> None:
        if self._owns_backend:
            await self._backend.aclose()
