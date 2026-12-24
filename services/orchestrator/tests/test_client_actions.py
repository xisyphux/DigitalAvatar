from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from typing import Any

import pytest
from da_orchestrator.client_actions import ClientActionExecutor, is_goodbye, reply_language
from da_orchestrator.providers import ToolCall
from da_orchestrator.providers.llm import MockLLM
from fastapi.testclient import TestClient
from orch_helpers import INTERNAL_KEY, EventFactory, create_session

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
