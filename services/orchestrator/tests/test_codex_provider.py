from __future__ import annotations

import asyncio
import base64
import json
import logging
import sys
from pathlib import Path
from typing import Any

import httpx
import pytest
from da_avatar_adapter import OacSignalingClient
from da_orchestrator.app import create_app
from da_orchestrator.auth import Authenticator
from da_orchestrator.fusion import CONTEXT_HEADER
from da_orchestrator.llm_proxy import LLMProxy
from da_orchestrator.metrics import Metrics
from da_orchestrator.providers import ProviderError, build_llm, build_vlm
from da_orchestrator.providers.codex import CodexAppServerLLM, CodexVLM, build_codex_prompt
from da_orchestrator.providers.vlm import MockVLM
from da_orchestrator.session import SessionManager
from da_protocol import models as m
from fastapi.testclient import TestClient
from orch_helpers import INTERNAL_KEY, make_settings

FAKE = str(Path(__file__).with_name("fake_codex_app_server.py"))


@pytest.fixture
def fake_log(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "codex.jsonl"
    monkeypatch.setenv("FAKE_CODEX_LOG", str(path))
    monkeypatch.setenv("DA_JWT_SECRET", "must-not-reach-codex")
    return path


def entries(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def exists(path: str) -> bool:
    return Path(path).exists()


def requests(path: Path, method: str) -> list[dict[str, Any]]:
    return [e for e in entries(path) if e.get("method") == method]


def make_llm(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str = "ok", **kwargs: Any) -> CodexAppServerLLM:
    monkeypatch.setenv("FAKE_CODEX_MODE", mode)
    params: dict[str, Any] = {"timeout_s": 2.0, "startup_timeout_s": 5.0, "workdir": str(tmp_path / "work")}
    params.update(kwargs)
    return CodexAppServerLLM(command=[sys.executable, FAKE], **params)


async def collect(llm: CodexAppServerLLM, text: str = "你好") -> str:
    return "".join([d async for d in llm.stream_chat([{"role": "user", "content": text}], max_tokens=64)])


async def wait_for_request(path: Path, method: str, timeout_s: float = 2.0,
                           thread_id: str | None = None) -> list[dict[str, Any]]:
    def matching() -> list[dict[str, Any]]:
        return [e for e in requests(path, method) if thread_id is None or e["params"]["threadId"] == thread_id]

    deadline = asyncio.get_running_loop().time() + timeout_s
    while not (found := matching()):
        if asyncio.get_running_loop().time() > deadline:
            break
        await asyncio.sleep(0.02)
    return found


CONTEXT = {"role": "system", "content": f"{CONTEXT_HEADER}\n[非语言信号] 用户竖起大拇指"}


def test_prompt_keeps_persona_in_developer_and_context_with_the_turn() -> None:
    developer, prompt = build_codex_prompt([
        {"role": "system", "content": "你是小助手"},
        CONTEXT,
        {"role": "user", "content": "你好"},
        {"role": "assistant", "content": "你好呀"},
        {"role": "user", "content": [{"type": "text", "text": "今天天气怎么样"}]},
    ])
    assert "实时语音数字人" in developer and developer.endswith("你是小助手")
    assert "竖起大拇指" not in developer  # per-turn context must not change the (reusable) thread instructions
    assert prompt.splitlines()[1:3] == ["用户：你好", "助手：你好呀"]
    assert "[非语言信号] 用户竖起大拇指" in prompt
    assert prompt.endswith("用户现在说：今天天气怎么样")
    assert build_codex_prompt([{"role": "user", "content": "嗨"}])[1] == "嗨"


async def test_streams_deltas_in_locked_down_ephemeral_thread(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_log: Path) -> None:
    llm = make_llm(tmp_path, monkeypatch, model="gpt-x", effort="low", codex_home=str(tmp_path / "home"))
    try:
        assert await collect(llm) == "你好，世界"
        assert await collect(llm) == "你好，世界"  # the app-server process is reused
    finally:
        await llm.aclose()
    starts = [e for e in entries(fake_log) if "argv" in e]
    assert len(starts) == 1
    argv = starts[0]["argv"]
    assert ["--disable", "shell_tool"] == argv[argv.index("shell_tool") - 1: argv.index("shell_tool") + 1]
    assert 'web_search="disabled"' in argv
    assert starts[0]["leaked_da_env"] == []
    assert starts[0]["codex_home"] == str(tmp_path / "home")
    thread = requests(fake_log, "thread/start")[0]["params"]
    assert thread["ephemeral"] is True and thread["sandbox"] == "read-only"
    assert thread["approvalPolicy"] == "never" and thread["model"] == "gpt-x"
    assert thread["config"] == {"model_reasoning_effort": "low"}
    assert thread["cwd"] == str(tmp_path / "work")
    turn = requests(fake_log, "turn/start")[0]["params"]
    assert turn["effort"] == "low" and turn["input"] == [{"type": "text", "text": "你好"}]
    assert len(await wait_for_request(fake_log, "thread/unsubscribe")) >= 1


async def test_warmup_prestarts_the_first_conversations_thread_for_the_expected_persona(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_log: Path) -> None:
    llm = make_llm(tmp_path, monkeypatch, warm_persona=["你是小助手"])
    try:
        await llm.warmup()
        await llm.warmup()  # idempotent: keeps the one spare
        started = await wait_for_request(fake_log, "thread/start")
        assert len(started) == 1 and started[0]["params"]["developerInstructions"].endswith("你是小助手")
        assert requests(fake_log, "turn/start") == []
        assert await chat_in(llm, [PERSONA, {"role": "user", "content": "你好"}]) == "你好，世界"
        assert len(requests(fake_log, "thread/start")) == 2  # the spare was used; the next one is pre-started
    finally:
        await llm.aclose()
    other = make_llm(tmp_path, monkeypatch, warm_persona=["另一个人设"])
    try:
        await other.warmup()
        assert await chat_in(other, [PERSONA, {"role": "user", "content": "你好"}]) == "你好，世界"
        developers = [r["params"]["developerInstructions"] for r in requests(fake_log, "thread/start")[2:]]
        assert developers[0].endswith("另一个人设") and developers[1].endswith("你是小助手")
    finally:
        await other.aclose()


async def test_not_logged_in_fails_fast_with_hint(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_log: Path) -> None:
    llm = make_llm(tmp_path, monkeypatch, mode="auth")
    try:
        with pytest.raises(ProviderError, match="codex login"):
            await collect(llm)
        with pytest.raises(ProviderError, match="codex login"):
            await collect(llm)
    finally:
        await llm.aclose()
    assert len([e for e in entries(fake_log) if "argv" in e]) == 2  # restarted to pick up a new login
    assert requests(fake_log, "thread/start") == []


async def test_auth_error_during_turn_does_not_wait_for_retries(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_log: Path) -> None:
    llm = make_llm(tmp_path, monkeypatch, mode="auth401", timeout_s=10.0)
    loop = asyncio.get_running_loop()
    started = loop.time()
    try:
        with pytest.raises(ProviderError, match="codex login"):
            await collect(llm)
        assert loop.time() - started < 3.0
        assert await wait_for_request(fake_log, "turn/interrupt")
    finally:
        await llm.aclose()


async def test_failed_turn_raises_provider_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                 fake_log: Path) -> None:
    llm = make_llm(tmp_path, monkeypatch, mode="fail")
    try:
        with pytest.raises(ProviderError, match="usage limit"):
            await collect(llm)
    finally:
        await llm.aclose()


async def test_crash_is_reported_and_process_restarts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                      fake_log: Path) -> None:
    llm = make_llm(tmp_path, monkeypatch, mode="crash")
    try:
        with pytest.raises(ProviderError, match="exited"):
            await collect(llm)
        monkeypatch.setenv("FAKE_CODEX_MODE", "ok")
        assert await collect(llm) == "你好，世界"
    finally:
        await llm.aclose()
    assert len([e for e in entries(fake_log) if "argv" in e]) == 2


async def test_idle_timeout_raises_timeout_and_interrupts(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_log: Path) -> None:
    llm = make_llm(tmp_path, monkeypatch, mode="hang", timeout_s=0.3)
    try:
        with pytest.raises(ProviderError) as info:
            await collect(llm)
        assert info.value.timeout
        assert await wait_for_request(fake_log, "turn/interrupt")
    finally:
        await llm.aclose()


async def test_approval_requests_are_declined_and_commentary_skipped(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_log: Path) -> None:
    llm = make_llm(tmp_path, monkeypatch, mode="approval")
    try:
        assert await collect(llm) == "你好，世界"
    finally:
        await llm.aclose()
    llm = make_llm(tmp_path, monkeypatch, mode="commentary")
    try:
        assert await collect(llm) == "你好，世界"  # preamble "我先查一下文件。" is not spoken
    finally:
        await llm.aclose()
    replies = [e for e in entries(fake_log) if e.get("id") == 900 and "method" not in e]
    assert replies and replies[0]["result"] == {"decision": "decline"}


async def test_interrupt_through_proxy_sends_turn_interrupt(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_log: Path) -> None:
    llm = make_llm(tmp_path, monkeypatch, mode="slow")
    settings = make_settings()
    metrics = Metrics()
    manager = SessionManager(settings, metrics)
    proxy = LLMProxy(settings, manager, Authenticator(settings), metrics, llm, MockVLM())
    session = await manager.create(m.ClientInfo(platform="t", app_version="1"),
                                   m.ConsentPayload(camera_upload=False))
    turn = session.begin_turn()
    prepared = await proxy.prepare(session, turn, [{"role": "user", "content": "讲个长故事"}])
    received: list[str] = []
    streaming = asyncio.Event()

    async def consume() -> None:
        async for delta in proxy.generate(session, turn, prepared):
            received.append(delta)
            if len(received) >= 3:
                streaming.set()

    try:
        task = asyncio.create_task(consume())
        await asyncio.wait_for(streaming.wait(), 2.0)
        loop = asyncio.get_running_loop()
        started = loop.time()
        assert session.interrupt() == 1
        await asyncio.wait_for(task, 1.0)
        assert loop.time() - started < 0.2
        interrupts = await wait_for_request(fake_log, "turn/interrupt")
        assert interrupts and interrupts[0]["params"]["threadId"].startswith("thr-")
        # An interrupted thread holds a reply the caller never stored, so it is not kept for reuse.
        assert await wait_for_request(fake_log, "thread/unsubscribe", thread_id=interrupts[0]["params"]["threadId"])
        assert 3 <= len(received) < 500
        assert metrics.counter("turns_total", outcome="cancelled") == 1
    finally:
        await llm.aclose()


async def chat_in(llm: CodexAppServerLLM, messages: list[dict[str, Any]], conversation_id: str = "s1") -> str:
    return "".join([d async for d in llm.stream_chat(messages, max_tokens=64, conversation_id=conversation_id)])


PERSONA = {"role": "system", "content": "你是小助手"}


async def test_conversation_reuses_its_thread_and_prestarts_a_spare(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_log: Path, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger="da_orchestrator.providers.codex")
    llm = make_llm(tmp_path, monkeypatch)
    try:
        assert await chat_in(llm, [PERSONA, {"role": "user", "content": "你好"}]) == "你好，世界"
        # OAC stores the reply through its punctuation filter and sends the whole history again.
        assert await chat_in(llm, [PERSONA, CONTEXT, {"role": "user", "content": "你好"},
                                   {"role": "assistant", "content": "你好世界"},
                                   {"role": "user", "content": "再见"}]) == "你好，世界"
        # History that no longer ends with this thread's reply (e.g. OAC dropped an interrupted turn).
        assert await chat_in(llm, [PERSONA, {"role": "user", "content": "你好"},
                                   {"role": "assistant", "content": "别的回答"},
                                   {"role": "user", "content": "在吗"}]) == "你好，世界"
        assert await chat_in(llm, [PERSONA, {"role": "user", "content": "嗨"}], conversation_id="s2")
    finally:
        await llm.aclose()
    started = [e["thread_started"] for e in entries(fake_log) if "thread_started" in e]
    turns = [e["params"] for e in requests(fake_log, "turn/start")]
    assert turns[0]["threadId"] == turns[1]["threadId"] == started[0]
    assert turns[1]["input"] == [{"type": "text", "text": f"{CONTEXT['content']}\n\n用户现在说：再见"}]
    assert turns[2]["threadId"] == started[1]  # the pre-started spare, not a thread started on demand
    assert "此前的对话记录" in turns[2]["input"][0]["text"]
    assert turns[3]["threadId"] == started[2] and turns[3]["threadId"] not in (turns[0]["threadId"], started[1])
    assert await wait_for_request(fake_log, "thread/unsubscribe", thread_id=started[0])
    timings = [r for r in caplog.records if r.getMessage() == "codex turn"]
    assert [(r.thread_source, r.status) for r in timings] == [  # type: ignore[attr-defined]
        ("fresh", "completed"), ("reused", "completed"), ("spare", "completed"), ("spare", "completed")]
    assert all(r.first_delta_ms is not None and "你好" not in str(r.__dict__) for r in timings)  # type: ignore[attr-defined]


async def test_thread_started_for_a_cancelled_turn_is_released(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_log: Path) -> None:
    monkeypatch.setenv("FAKE_CODEX_THREAD_START_DELAY_S", "0.3")
    llm = make_llm(tmp_path, monkeypatch, prestart_threads=False)
    try:
        turn = asyncio.ensure_future(chat_in(llm, [PERSONA, {"role": "user", "content": "你好"}]))
        assert await wait_for_request(fake_log, "thread/start")
        turn.cancel()  # barge-in while thread/start is still in flight
        with pytest.raises(asyncio.CancelledError):
            await turn
        assert await wait_for_request(fake_log, "thread/unsubscribe", thread_id="thr-1")
        assert not requests(fake_log, "turn/start")
    finally:
        await llm.aclose()


@pytest.mark.parametrize("options", [{"reuse_threads": False}, {"thread_idle_s": 0.0}])
async def test_thread_not_reused_when_disabled_or_idle_too_long(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_log: Path, options: dict[str, Any]) -> None:
    llm = make_llm(tmp_path, monkeypatch, **options)
    try:
        await chat_in(llm, [PERSONA, {"role": "user", "content": "你好"}])
        await chat_in(llm, [PERSONA, {"role": "user", "content": "你好"},
                            {"role": "assistant", "content": "你好，世界"}, {"role": "user", "content": "再见"}])
    finally:
        await llm.aclose()
    turns = [e["params"] for e in requests(fake_log, "turn/start")]
    assert turns[0]["threadId"] != turns[1]["threadId"]
    assert "此前的对话记录" in turns[1]["input"][0]["text"]


async def test_codex_vlm_passes_frame_as_local_image_and_deletes_it(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_log: Path) -> None:
    llm = make_llm(tmp_path, monkeypatch, mode="vision")
    vlm = CodexVLM(llm)
    jpeg = b"\xff\xd8\xff\xe0" + b"0" * 100
    try:
        text = await vlm.describe(image_b64=base64.b64encode(jpeg).decode(), mime="image/jpeg",
                                  question="我手里拿的是什么")
        with pytest.raises(ProviderError, match="encoding"):
            await vlm.describe(image_b64="***", mime="image/jpeg", question="?")
    finally:
        await vlm.aclose()
        await llm.aclose()
    assert text == "用户手里拿着一个红色杯子。"
    seen = next(e for e in entries(fake_log) if "vision_path" in e)
    assert seen["exists"] is True and seen["size"] == len(jpeg)
    assert seen["vision_path"].endswith(".jpg") and not exists(seen["vision_path"])


async def test_missing_binary_is_a_provider_error(tmp_path: Path) -> None:
    llm = CodexAppServerLLM(codex_bin=str(tmp_path / "no-such-codex"), workdir=str(tmp_path / "w"))
    with pytest.raises(ProviderError, match="cannot start"):
        await collect(llm)
    await llm.aclose()


async def test_build_shares_one_backend_for_llm_and_vlm(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = make_settings(llm_provider="codex", vlm_provider="codex")
    llm = build_llm(settings)
    vlm = build_vlm(settings, llm)
    assert isinstance(llm, CodexAppServerLLM) and isinstance(vlm, CodexVLM)
    assert vlm._backend is llm and not vlm._owns_backend
    standalone = build_vlm(make_settings(vlm_provider="codex"))
    assert isinstance(standalone, CodexVLM) and standalone._owns_backend
    await llm.aclose()
    await standalone.aclose()


def test_app_wires_codex_provider_end_to_end(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                            fake_log: Path) -> None:
    monkeypatch.setenv("FAKE_CODEX_MODE", "ok")
    settings = make_settings(llm_provider="codex", codex_bin=FAKE, codex_workdir=str(tmp_path / "w"))
    signaling = OacSignalingClient("https://oac.test", transport=httpx.MockTransport(lambda _: httpx.Response(404)))
    with TestClient(create_app(settings, signaling=signaling)) as client:
        resp = client.post("/llm/v1/chat/completions", headers={"Authorization": f"Bearer {INTERNAL_KEY}"},
                           json={"model": "x", "messages": [{"role": "user", "content": "hi"}], "stream": True})
    deltas = [json.loads(line[6:])["choices"][0]["delta"].get("content") or ""
              for line in resp.text.splitlines() if line.startswith("data: {")]
    assert "".join(deltas) == "你好，世界"
    starts = [e for e in entries(fake_log) if "argv" in e]
    assert len(starts) == 1 and starts[0]["argv"][0] == "app-server"  # warmup and request share one process
