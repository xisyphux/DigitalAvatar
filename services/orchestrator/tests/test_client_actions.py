from __future__ import annotations

import json
import threading
from collections.abc import AsyncIterator, Callable
from typing import Any

import pytest
from da_orchestrator.client_actions import ClientActionExecutor, is_goodbye, reply_language
from da_orchestrator.providers import ToolCall
from da_orchestrator.providers.llm import MockLLM
from fastapi.testclient import TestClient
from orch_helpers import CLIENT_TOKEN, INTERNAL_KEY, EventFactory, create_session

LLM_HEADERS = {"Authorization": f"Bearer {INTERNAL_KEY}"}
CAPS = ["action.end_call"]


class CallerLLM(MockLLM):
    """Calls end_call for goodbyes and, like Qwen sometimes does, for "what can you do"; records offered tools."""

    def __init__(self) -> None:
        super().__init__(0)
        self.offered: list[list[str]] = []
        self.tool_results: list[str] = []
        self.system_notes: list[str] = []
        self.plain_turns = 0

    async def stream_chat(self, messages: Any, *, max_tokens: int,
                          conversation_id: str | None = None) -> AsyncIterator[str]:
        self.plain_turns += 1
        async for piece in super().stream_chat(messages, max_tokens=max_tokens, conversation_id=conversation_id):
            yield piece

    async def stream_chat_tools(self, messages: Any, *, tools: Any, max_tokens: int,
                                tool_choice: str = "auto") -> AsyncIterator[str | ToolCall]:
        names = [str(t["function"]["name"]) for t in tools]
        self.offered.append(names)
        self.system_notes.append("\n".join(str(m["content"]) for m in messages if m.get("role") == "system"))
        last = messages[-1]
        if last.get("role") == "tool":
            self.tool_results.append(str(last.get("content")))
            yield "Goodbye, have a nice day." if '"ok": true' in str(last.get("content")) else "I can take messages."
            return
        text = str(last.get("content", ""))
        if ("bye" in text or "what can you do" in text) and "end_call" in names and tool_choice != "none":
            yield ToolCall("call_1", "end_call", '{"reason": "caller said bye"}')
            return
        yield "Sure."


def chat(client: TestClient, session_id: str, text: str, history: list[dict[str, str]] | None = None) -> str:
    resp = client.post("/llm/v1/chat/completions", headers={**LLM_HEADERS, "X-DA-Session-Id": session_id},
                       json={"model": "x", "messages": [{"role": "system", "content": "persona"}, *(history or []),
                                                        {"role": "user", "content": text}]})
    assert resp.status_code == 200, resp.text
    return str(resp.json()["choices"][0]["message"]["content"])


def hello(f: EventFactory, capabilities: list[str]) -> dict[str, Any]:
    return f.make("session.hello", {"client": {"platform": "webex-bridge", "app_version": "0.1"},
                                    "capabilities": capabilities})


def recv(ws: Any, type_: str, limit: int = 20) -> dict[str, Any]:
    for _ in range(limit):
        msg = ws.receive_json()
        if msg["type"] == type_:
            return msg["payload"]  # type: ignore[no-any-return]
    raise AssertionError(f"did not receive {type_}")


def test_caller_goodbye_requests_end_call_once(app_factory: Callable[..., TestClient]) -> None:
    llm = CallerLLM()
    client = app_factory(llm=llm)
    s = create_session(client)
    f = EventFactory(s["session_id"])
    with client.websocket_connect(f"/v1/ws?token={s['session_token']}") as ws:
        ws.send_json(hello(f, CAPS))
        recv(ws, "session.welcome")
        assert chat(client, s["session_id"], "what time is it") == "Sure."
        assert chat(client, s["session_id"], "what can you do") == "I can take messages."  # no goodbye: ignored
        assert chat(client, s["session_id"], "ok bye") == "Goodbye, have a nice day."
        request = recv(ws, "client.action_request")
        assert request["action"] == "end_call" and request["after_speech"] is True
        assert request["reason"] == "caller said bye"
        ws.send_json(f.make("client.action_result", {"request_id": request["request_id"], "status": "done"}))
        recv(ws, "session.ack")
        assert chat(client, s["session_id"], "bye again") == "Goodbye, have a nice day."
        ws.send_json(f.make("session.ping", {"nonce": "n"}))
        assert recv(ws, "session.pong")["nonce"] == "n"  # no second action request was queued before it
    assert llm.offered[0] == ["end_call"] and llm.plain_turns == 0
    assert "只用英文说一句简短的告别语" in llm.tool_results[1]
    metrics = client.get("/metrics").text
    assert 'client_actions_total{action="end_call",outcome="requested"} 1' in metrics
    assert 'client_actions_total{action="end_call",outcome="done"} 1' in metrics
    assert 'client_actions_total{action="end_call",outcome="blocked"} 1' in metrics


@pytest.mark.parametrize(("text", "expected"), [
    ("好的，没别的事了，再见", True), ("挂了吧", True), ("好的谢谢，拜拜", True), ("Thanks, that's all. Bye!", True),
    ("I have to go now, talk to you later.", True), ("OK, please hang up now.", True),
    ("What can you do?", False), ("Hi, who am I talking to?", False), ("没事，我就是想问问他在不在", False),
    ("Maybe tomorrow", False), ("你能帮我查一下明天的会议安排吗", False),
])
def test_goodbye_check(text: str, expected: bool) -> None:
    assert is_goodbye(text) is expected


@pytest.mark.parametrize(("text", "language"), [
    ("Thanks, that\u2019s all I needed, goodbye.", "英文"), ("好的谢谢，拜拜", "中文"), ("OK 拜拜", "中文"),
    ("Merci, au revoir à bientôt", "来电方刚才使用的语言"), ("", "来电方刚才使用的语言"),
])
def test_goodbye_language_follows_the_caller(text: str, language: str) -> None:
    assert reply_language(text) == language


def test_call_note_stops_greeting_repeats_and_names_the_reply_language(
        app_factory: Callable[..., TestClient]) -> None:
    llm = CallerLLM()
    client = app_factory(llm=llm)
    s = create_session(client)
    f = EventFactory(s["session_id"])
    greeting = [{"role": "user", "content": "[Greet them by saying exactly: \"Hello\"]"},
                {"role": "assistant", "content": "Hello"}]
    with client.websocket_connect(f"/v1/ws?token={s['session_token']}") as ws:
        ws.send_json(hello(f, CAPS))
        recv(ws, "session.welcome")
        chat(client, s["session_id"], greeting[0]["content"])
        chat(client, s["session_id"], "Phs.", history=greeting)
        chat(client, s["session_id"], "你是谁？", history=greeting)
    first, english, chinese = llm.system_notes
    assert "开场白已经说过了" not in first and "来电方这句话是英文" in first
    assert "开场白已经说过了" in english and "来电方这句话是英文，请用英文回答" in english
    assert "来电方这句话是中文，请用中文回答" in chinese


def test_a_call_without_pictures_says_so_instead_of_asking_for_camera_consent(
        app_factory: Callable[..., TestClient]) -> None:
    llm = CallerLLM()
    client = app_factory(llm=llm)
    for camera in (False, True):
        s = create_session(client, camera=camera)
        f = EventFactory(s["session_id"])
        with client.websocket_connect(f"/v1/ws?token={s['session_token']}") as ws:
            ws.send_json(hello(f, CAPS))
            recv(ws, "session.welcome")
            chat(client, s["session_id"], "你能看到我的PPT吗？" if not camera else "你好")
    assert "[看不到画面]" in llm.system_notes[0] and "[视觉不可用]" not in llm.system_notes[0]
    assert "[看不到画面]" not in llm.system_notes[1]


def test_clients_without_the_capability_get_no_call_tools(app_factory: Callable[..., TestClient]) -> None:
    llm = CallerLLM()
    client = app_factory(llm=llm)
    s = create_session(client)
    f = EventFactory(s["session_id"])
    with client.websocket_connect(f"/v1/ws?token={s['session_token']}") as ws:
        ws.send_json(hello(f, ["presentation"]))
        recv(ws, "session.welcome")
        assert "bye" in chat(client, s["session_id"], "ok bye")
    assert llm.offered == [] and llm.plain_turns == 1


async def test_executor_passes_other_tools_to_the_presenter(app_factory: Callable[..., TestClient]) -> None:
    client = app_factory()
    s = create_session(client)
    session = client.app.state.manager.get(s["session_id"])
    session.capabilities = frozenset(CAPS)

    class Presenter:
        def preamble(self, call: ToolCall) -> str | None:
            return "opening"

        async def execute(self, call: ToolCall) -> str:
            return f"presenter ran {call.name}"

    executor = ClientActionExecutor(session, client.app.state.metrics, Presenter(), user_text="bye")
    assert await executor.execute(ToolCall("1", "read_slides", "{}")) == "presenter ran read_slides"
    assert executor.preamble(ToolCall("1", "open_presentation", "{}")) == "opening"
    assert executor.preamble(ToolCall("2", "end_call", "{}")) is None
    offline = await executor.execute(ToolCall("2", "end_call", "{}"))  # no WS connection: nothing to send to
    assert '"ok": false' in offline and not session.requested_actions


class SharerLLM(CallerLLM):
    """Shares whatever the caller asks to "show", stops on "done"; records the tool calls it was offered."""

    def __init__(self) -> None:
        super().__init__()
        self.share_enums: list[list[str]] = []

    async def stream_chat_tools(self, messages: Any, *, tools: Any, max_tokens: int,
                                tool_choice: str = "auto") -> AsyncIterator[str | ToolCall]:
        share = next((t for t in tools if t["function"]["name"] == "share_screen"), None)
        if share is not None:
            self.share_enums.append(share["function"]["parameters"]["properties"]["target"]["enum"])
        last = messages[-1]
        text = str(last.get("content", ""))
        if last.get("role") != "tool" and text.startswith("show ") and share is not None:
            self.offered.append([str(t["function"]["name"]) for t in tools])
            self.system_notes.append("\n".join(str(m["content"]) for m in messages if m.get("role") == "system"))
            yield ToolCall("call_s", "share_screen", json.dumps({"target": text[5:]}))
            return
        if last.get("role") != "tool" and text == "done":
            self.offered.append([str(t["function"]["name"]) for t in tools])
            yield ToolCall("call_x", "stop_share", "{}")
            return
        async for piece in super().stream_chat_tools(messages, tools=tools, max_tokens=max_tokens,
                                                     tool_choice=tool_choice):
            yield piece


def create_call_session(client: TestClient, **fields: Any) -> dict[str, Any]:
    body = {"client": {"platform": "webex-bridge", "app_version": "0.1"},
            "consent": {"camera_upload": False, "microphone": True}, **fields}
    resp = client.post("/v1/sessions", headers={"Authorization": f"Bearer {CLIENT_TOKEN}"}, json=body)
    assert resp.status_code == 201, resp.text
    return resp.json()  # type: ignore[no-any-return]


TARGETS = [{"name": "Webex 官网", "description": "来电方想了解 Webex"}, {"name": "周报"}]


def test_share_targets_become_a_share_tool_and_requests(app_factory: Callable[..., TestClient]) -> None:
    llm = SharerLLM()
    client = app_factory(llm=llm)
    s = create_call_session(client, share_targets=TARGETS)
    f = EventFactory(s["session_id"])
    with client.websocket_connect(f"/v1/ws?token={s['session_token']}") as ws:
        ws.send_json(hello(f, [*CAPS, "action.share", "action.stop_share"]))
        recv(ws, "session.welcome")

        def act(text: str, status: str = "done") -> tuple[dict[str, Any], str]:
            """The avatar answers only after the client reported how the action went."""
            replies: list[str] = []
            asking = threading.Thread(target=lambda: replies.append(chat(client, s["session_id"], text)))
            asking.start()
            request = recv(ws, "client.action_request")
            assert replies == []
            ws.send_json(f.make("client.action_result", {"request_id": request["request_id"], "status": status,
                                                         "message": "Screen Recording is off"}))
            asking.join(10)
            return request, replies[0]

        first, reply = act("show Webex 官网")
        assert (first["action"], first["target"], first["after_speech"]) == ("share", "Webex 官网", False)
        assert reply == "Goodbye, have a nice day."
        second, reply = act("show 周报", status="failed")
        assert second["target"] == "周报" and reply == "I can take messages."
        assert chat(client, s["session_id"], "show 网银密码") == "I can take messages."
        stop, _ = act("done")
        assert stop["action"] == "stop_share" and stop.get("target") is None
    assert llm.offered[0] == ["end_call", "share_screen", "stop_share"]
    assert llm.share_enums[0] == ["Webex 官网", "周报"]
    assert "- Webex 官网：来电方想了解 Webex" in llm.system_notes[0] and "- 周报：" in llm.system_notes[0]
    assert "Screen Recording is off" in llm.tool_results[1] and '"ok": false' in llm.tool_results[1]
    assert "只能选：Webex 官网、周报" in llm.tool_results[2]
    metrics = client.get("/metrics").text
    assert 'client_actions_total{action="share",outcome="requested"} 2' in metrics
    assert 'client_actions_total{action="share",outcome="done"} 1' in metrics
    assert 'client_actions_total{action="share",outcome="unknown_target"} 1' in metrics


def test_no_share_tool_without_targets_or_capability(app_factory: Callable[..., TestClient]) -> None:
    llm = SharerLLM()
    client = app_factory(llm=llm)
    for fields, caps in (({}, ["action.share", "action.stop_share"]), ({"share_targets": TARGETS}, CAPS)):
        s = create_call_session(client, **fields)
        f = EventFactory(s["session_id"])
        with client.websocket_connect(f"/v1/ws?token={s['session_token']}") as ws:
            ws.send_json(hello(f, caps))
            recv(ws, "session.welcome")
            chat(client, s["session_id"], "show 周报")
    assert llm.share_enums == []


def test_profile_is_a_system_note_in_every_request(app_factory: Callable[..., TestClient]) -> None:
    llm = CallerLLM()
    client = app_factory(llm=llm)
    s = create_call_session(client, profile="姓名：席海东\n职位：工程师")
    f = EventFactory(s["session_id"])
    with client.websocket_connect(f"/v1/ws?token={s['session_token']}") as ws:
        ws.send_json(hello(f, CAPS))
        recv(ws, "session.welcome")
        chat(client, s["session_id"], "你是谁？")
        chat(client, s["session_id"], "他在做什么项目？")
    assert all("[用户档案]" in note and "姓名：席海东\n职位：工程师" in note for note in llm.system_notes)
    assert len(llm.system_notes) == 2


@pytest.mark.parametrize("targets", [[{"name": "a"}, {"name": "a "}], [{"name": "  "}]])
def test_duplicate_or_blank_share_target_names_are_rejected(app_factory: Callable[..., TestClient],
                                                            targets: list[dict[str, str]]) -> None:
    client = app_factory()
    resp = client.post("/v1/sessions", headers={"Authorization": f"Bearer {CLIENT_TOKEN}"},
                       json={"client": {"platform": "t", "app_version": "1"}, "share_targets": targets})
    assert resp.status_code == 422


def test_share_target_names_are_trimmed_so_the_llm_can_pick_them(app_factory: Callable[..., TestClient]) -> None:
    llm = SharerLLM()
    client = app_factory(llm=llm)
    s = create_call_session(client, share_targets=[{"name": " 周报 "}])
    f = EventFactory(s["session_id"])
    with client.websocket_connect(f"/v1/ws?token={s['session_token']}") as ws:
        ws.send_json(hello(f, ["action.share", "action.stop_share"]))
        recv(ws, "session.welcome")
        chat(client, s["session_id"], "show 周报")
        assert recv(ws, "client.action_request")["target"] == "周报"
    assert llm.share_enums and all(enum == ["周报"] for enum in llm.share_enums)
