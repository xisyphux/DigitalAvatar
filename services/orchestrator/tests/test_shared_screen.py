"""Protocol 1.13: the avatar looks at what a caller shares, one frame per question, only with the owner's consent."""

from __future__ import annotations

import base64
import json
import threading
from collections.abc import AsyncIterator, Callable
from typing import Any

import httpx
import pytest
from da_orchestrator.config import Settings
from da_orchestrator.providers import ToolCall, build_vlm
from da_orchestrator.providers.llm import MockLLM
from da_orchestrator.providers.vlm import LlmVLM, MockVLM, blank_png
from fastapi.testclient import TestClient
from orch_helpers import CLIENT_TOKEN, EventFactory, make_settings
from test_client_actions import chat, recv

JPEG = base64.b64encode(b"\xff\xd8 a slide").decode()
CAPS = ["action.end_call", "vision.shared_screen"]


class LookingLLM(MockLLM):
    """Looks whenever it can, then repeats the tool result; ``systems`` keeps the system notes of each step."""

    def __init__(self) -> None:
        super().__init__(0)
        self.offered: list[list[str]] = []
        self.systems: list[str] = []

    async def stream_chat_tools(self, messages: Any, *, tools: Any, max_tokens: int,
                                tool_choice: str = "auto") -> AsyncIterator[str | ToolCall]:
        names = [str(t["function"]["name"]) for t in tools]
        result = next((m for m in reversed(messages) if m.get("role") == "tool"), None)
        if result is not None:
            body = json.loads(result["content"])
            yield "我看到您共享的画面了：" if body["ok"] else "抱歉："
            yield str(body.get("result") or body.get("error"))
            return
        self.offered.append(names)
        self.systems.append("\n".join(str(m["content"]) for m in messages if m.get("role") == "system"))
        if "view_shared_screen" in names:
            yield ToolCall("v1", "view_shared_screen", '{"question": "标题"}')
        else:
            yield "好的。"


class Reader(MockVLM):
    def __init__(self) -> None:
        self.asked: list[tuple[str, str]] = []
        self.before_answer: Callable[[], None] = lambda: None

    async def read_screen(self, *, image_b64: str, mime: str, question: str) -> str:
        self.asked.append((image_b64, question))
        self.before_answer()
        return "第三季度销售回顾，华东 1,537 万元"


def start(client: TestClient, *, allowed: bool = True, **fields: Any) -> dict[str, Any]:
    body = {"client": {"platform": "webex-bridge", "app_version": "0.1"},
            "consent": {"camera_upload": False, "microphone": True, "shared_screen": allowed}, **fields}
    resp = client.post("/v1/sessions", headers={"Authorization": f"Bearer {CLIENT_TOKEN}"}, json=body)
    assert resp.status_code == 201, resp.text
    return resp.json()  # type: ignore[no-any-return]


def greet(ws: Any, f: EventFactory, caps: list[str] = CAPS) -> dict[str, Any]:
    ws.send_json(f.make("session.hello", {"client": {"platform": "webex-bridge", "app_version": "0.1"},
                                          "capabilities": caps}))
    return recv(ws, "session.welcome")


def sharing(ws: Any, f: EventFactory, active: bool) -> None:
    ws.send_json(f.make("screen_share.state", {"active": active}))
    recv(ws, "session.ack")


def frame(request_id: str | None, width: int = 1600, source: str = "shared_screen") -> dict[str, Any]:
    return {"request_id": request_id, "mime": "image/jpeg", "width": width, "height": 900, "captured_at_ms": 1,
            "data_b64": JPEG, "source": source}


def ask(client: TestClient, session_id: str, text: str, during: Callable[[], None]) -> str:
    replies: list[str] = []
    asking = threading.Thread(target=lambda: replies.append(chat(client, session_id, text)))
    asking.start()
    during()
    asking.join(10)
    return replies[0]


def test_a_question_gets_one_fresh_frame_of_the_shared_screen(app_factory: Callable[..., TestClient]) -> None:
    llm, vlm = LookingLLM(), Reader()
    client = app_factory(llm=llm, vlm=vlm, vlm_provider="llm", llm_provider="openai", llm_api_key="k")
    s = start(client)
    session = client.app.state.manager.get(s["session_id"])  # type: ignore[attr-defined]
    f = EventFactory(s["session_id"])
    with client.websocket_connect(f"/v1/ws?token={s['session_token']}") as ws:
        assert greet(ws, f)["consent"]["shared_screen"] is True
        assert chat(client, s["session_id"], "你能识别PPT吗？") == "好的。"
        assert "请您先在 Webex 里共享屏幕" in llm.systems[0] and "view_shared_screen" not in llm.offered[0]
        sharing(ws, f, True)

        def answer() -> None:
            request = recv(ws, "vision.frame_request")
            assert (request["source"], request["max_width"]) == ("shared_screen", 1600)
            ws.send_json(f.make("vision.frame", frame(request["request_id"])))

        for _ in range(2):  # asked again, it looks again: the caller may have turned the page
            reply = ask(client, s["session_id"], "这页讲什么？", answer)
            assert reply.startswith("我看一下您共享的画面。我看到您共享的画面了：") and "1,537 万元" in reply
        assert [q for _, q in vlm.asked] == ["这页讲什么？"] * 2 and vlm.asked[0][0] == JPEG
        assert session.latest_frame is None  # nothing is kept
        sharing(ws, f, False)
        chat(client, s["session_id"], "现在呢？")
        assert "view_shared_screen" not in llm.offered[-1] and "没有共享" in llm.systems[-1]
    assert 'shared_screen_views_total{outcome="ok"} 2' in client.get("/metrics").text


def test_without_a_picture_the_avatar_says_so(app_factory: Callable[..., TestClient]) -> None:
    llm, vlm = LookingLLM(), Reader()
    client = app_factory(llm=llm, vlm=vlm, vlm_provider="llm", llm_provider="openai", llm_api_key="k",
                         shared_screen_timeout_ms=1000)
    s = start(client)
    session = client.app.state.manager.get(s["session_id"])  # type: ignore[attr-defined]
    f = EventFactory(s["session_id"])
    with client.websocket_connect(f"/v1/ws?token={s['session_token']}") as ws:
        greet(ws, f)
        sharing(ws, f, True)
        assert "没有收到共享的画面" in chat(client, s["session_id"], "这页讲什么？")
        recv(ws, "vision.frame_request")

        def stop_sharing() -> None:
            recv(ws, "vision.frame_request")
            ws.send_json(f.make("screen_share.state", {"active": False}))

        assert "对方已经停止共享" in ask(client, s["session_id"], "这页讲什么？", stop_sharing)
        # Stopped while the model was reading: what it read is not repeated.
        sharing(ws, f, True)
        vlm.before_answer = lambda: session.set_remote_share(False)

        def answer() -> None:
            ws.send_json(f.make("vision.frame", frame(recv(ws, "vision.frame_request")["request_id"])))

        reply = ask(client, s["session_id"], "这页讲什么？", answer)
        assert "对方已经停止共享" in reply and "1,537" not in reply


@pytest.mark.parametrize(("provider", "allowed", "caps", "meeting"), [
    ("mock", True, CAPS, False),  # the frames would go to another model than the conversation
    ("llm", False, CAPS, False),
    ("llm", True, ["action.end_call"], False),
    ("llm", True, CAPS, True),  # whoever shares in a meeting did not ask the avatar
])
def test_no_looking_without_consent_capability_or_the_local_model(
        app_factory: Callable[..., TestClient], provider: str, allowed: bool, caps: list[str], meeting: bool) -> None:
    llm = LookingLLM()
    client = app_factory(llm=llm, vlm=Reader(), vlm_provider=provider, llm_provider="openai", llm_api_key="k")
    fields = {"meeting": {"role": "participant", "address_names": ["海东"]}} if meeting else {}
    s = start(client, allowed=allowed, **fields)
    f = EventFactory(s["session_id"])
    with client.websocket_connect(f"/v1/ws?token={s['session_token']}") as ws:
        consent = greet(ws, f, caps)["consent"]
        assert consent["shared_screen"] is (allowed and provider == "llm")
        sharing(ws, f, True)
        assert chat(client, s["session_id"], "海东，这页讲什么？") == "好的。"
        assert "view_shared_screen" not in llm.offered[-1]
        ws.send_json(f.make("vision.frame", frame("frq-1")))
        if not consent["shared_screen"]:
            assert recv(ws, "error")["code"] == "CONSENT_REQUIRED"


def test_revoking_consent_ends_looking_and_unrequested_frames_are_dropped(
        app_factory: Callable[..., TestClient]) -> None:
    client = app_factory(llm=LookingLLM(), vlm=Reader(), vlm_provider="llm", llm_provider="openai", llm_api_key="k")
    s = start(client)
    session = client.app.state.manager.get(s["session_id"])  # type: ignore[attr-defined]
    f = EventFactory(s["session_id"])
    with client.websocket_connect(f"/v1/ws?token={s['session_token']}") as ws:
        greet(ws, f)
        sharing(ws, f, True)
        ws.send_json(f.make("vision.frame", frame(None)))
        recv(ws, "session.ack")
        assert session.latest_frame is None
        ws.send_json(f.make("consent.update", {"camera_upload": False, "microphone": True}))
        assert recv(ws, "consent.state")["shared_screen"] is False
        assert session.remote_share_active is False
    assert 'vision_frames_rejected_total{code="UNREQUESTED"} 1' in client.get("/metrics").text


def test_the_avatar_looks_before_it_answers_a_question_about_the_screen(
        app_factory: Callable[..., TestClient]) -> None:
    class Careless(LookingLLM):
        """Never looks by itself; judges like Qwen."""

        def __init__(self) -> None:
            super().__init__()
            self.judged: list[str] = []

        async def binary_probability(self, system: str, user: str, *, timeout_s: float) -> float:
            self.judged.append(user)
            return 0.9 if "华东" in user.split("来电方：")[1] else 0.1

        async def stream_chat_tools(self, messages: Any, *, tools: Any, max_tokens: int,
                                    tool_choice: str = "auto") -> AsyncIterator[str | ToolCall]:
            seen = [str(m["content"]) for m in messages if m.get("role") == "tool"]
            yield "1,537 万元。" if seen and "1,537" in seen[-1] else "增长了 32%。"

    llm, vlm = Careless(), Reader()
    client = app_factory(llm=llm, vlm=vlm, vlm_provider="llm", llm_provider="openai", llm_api_key="k")
    s = start(client)
    f = EventFactory(s["session_id"])
    history = [{"role": "user", "content": "这页讲什么？"},
               {"role": "assistant", "content": "我看一下您共享的画面。这页讲销售。"}]
    with client.websocket_connect(f"/v1/ws?token={s['session_token']}") as ws:
        greet(ws, f)
        chat(client, s["session_id"], "华东呢？", history=history)
        assert llm.judged == []  # nothing is shared: nothing to decide
        sharing(ws, f, True)

        def answer() -> None:
            ws.send_json(f.make("vision.frame", frame(recv(ws, "vision.frame_request")["request_id"])))

        replies: list[str] = []
        asking = threading.Thread(target=lambda: replies.append(chat(client, s["session_id"], "华东呢？", history)))
        asking.start()
        answer()
        asking.join(10)
        assert replies == ["我看一下您共享的画面。1,537 万元。"]
        assert vlm.asked[0][1] == "华东呢？（上一个问题：这页讲什么？）"
        chat(client, s["session_id"], "今天几号？")
        assert len(vlm.asked) == 1 and len(llm.judged) == 2


def test_a_question_about_an_unseen_screen_does_not_open_the_avatars_own_window(
        app_factory: Callable[..., TestClient]) -> None:
    class Judge(LookingLLM):
        async def binary_probability(self, system: str, user: str, *, timeout_s: float) -> float:
            return 0.1 if "你的" in user else 0.9

    llm = Judge()
    client = app_factory(llm=llm, vlm=Reader())
    show = {"name": "show_settings_page", "description": "Show it", "timeout_ms": 3000,
            "parameters": {"type": "object", "properties": {}}}
    s = start(client, client_tools=[show])
    session = client.app.state.manager.get(s["session_id"])  # type: ignore[attr-defined]
    f = EventFactory(s["session_id"])
    with client.websocket_connect(f"/v1/ws?token={s['session_token']}") as ws:
        greet(ws, f)
        for text in ("你能识别PPT内容吗？", "把你的设置页面共享给我看看", "今天星期几？"):
            chat(client, s["session_id"], text)
        session.succeeded_tools["show_settings_page"] = 0.0
        chat(client, s["session_id"], "这一页讲什么？")
    assert ["show_settings_page" in names for names in llm.offered] == [False, True, True, True]


async def test_the_screen_goes_to_the_chat_llm_without_thinking() -> None:
    sent: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        return httpx.Response(200, json={"choices": [{"message": {"content": " 第三季度 "}}]})

    settings = make_settings(vlm_provider="llm", llm_provider="openai", llm_base_url="http://llm.test/v1",
                             llm_api_key="k", llm_model="qwen")
    assert isinstance(build_vlm(settings), LlmVLM)
    vlm = LlmVLM("http://llm.test/v1", "k", "qwen", 5, transport=httpx.MockTransport(handler))
    assert await vlm.read_screen(image_b64=JPEG, mime="image/jpeg", question="这页讲什么？") == "第三季度"
    await vlm.warmup()
    assert sent[0]["model"] == "qwen" and sent[0]["chat_template_kwargs"] == {"enable_thinking": False}
    image, text = sent[0]["messages"][1]["content"]
    assert image["image_url"]["url"] == f"data:image/jpeg;base64,{JPEG}" and "这页讲什么？" in text["text"]
    assert sent[1]["max_tokens"] == 1 and base64.b64decode(blank_png()).startswith(b"\x89PNG")


def test_the_llm_vision_provider_needs_an_llm_endpoint() -> None:
    settings: Settings = make_settings(vlm_provider="llm")
    with pytest.raises(ValueError, match="DA_VLM_PROVIDER=llm"):
        settings.validate_secrets()
