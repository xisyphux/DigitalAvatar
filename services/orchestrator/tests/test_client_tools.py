"""Protocols 1.11/1.12: client tools, call skills without the PPT presenter, meeting sessions and instructions."""

from __future__ import annotations

import json
import threading
from collections.abc import AsyncIterator, Callable
from typing import Any

import pytest
from da_orchestrator.providers import ToolCall
from fastapi.testclient import TestClient
from orch_helpers import CLIENT_TOKEN, EventFactory
from test_client_actions import CallerLLM, chat, create_call_session, hello, recv

SEND = {"name": "send_message", "description": "Send a Webex message to the caller", "preamble": "好的，我发给您。",
        "parameters": {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]},
        "timeout_ms": 3000}
SKILL = {"name": "send-message", "description": "来电方要求记录信息时", "body": "用 send_message 发给对方。"}


class ToolLLM(CallerLLM):
    """Calls send_message for "note ..." and answers with the tool result; records what it was offered."""

    async def stream_chat_tools(self, messages: Any, *, tools: Any, max_tokens: int,
                                tool_choice: str = "auto") -> AsyncIterator[str | ToolCall]:
        names = [str(t["function"]["name"]) for t in tools]
        last = messages[-1]
        if last.get("role") == "tool":
            self.tool_results.append(str(last.get("content")))
            yield "已经发好了。"
            return
        self.offered.append(names)
        self.system_notes.append("\n".join(str(m["content"]) for m in messages if m.get("role") == "system"))
        text = str(last.get("content", ""))
        if text.startswith("note ") and "send_message" in names:
            yield ToolCall("call_m", "send_message", json.dumps({"text": text[5:]}, ensure_ascii=False))
            return
        if "结束会议" in text and "end_call" in names:
            yield ToolCall("call_e", "end_call", "{}")
            return
        yield "Sure."


def test_client_tool_call_waits_for_the_client_result(app_factory: Callable[..., TestClient]) -> None:
    llm = ToolLLM()
    client = app_factory(llm=llm)
    s = create_call_session(client, client_tools=[SEND])
    f = EventFactory(s["session_id"])
    replies: list[str] = []
    with client.websocket_connect(f"/v1/ws?token={s['session_token']}") as ws:
        ws.send_json(hello(f, ["action.end_call"]))
        recv(ws, "session.welcome")
        ws.send_json(f.make("skill.sync", {"skills": [SKILL]}))
        asking = threading.Thread(target=lambda: replies.append(chat(client, s["session_id"], "note 电话 123")))
        asking.start()
        call = recv(ws, "client.tool_call")
        assert (call["name"], call["arguments"]) == ("send_message", {"text": "电话 123"})
        ws.send_json(f.make("client.tool_result", {"call_id": call["call_id"], "ok": True, "content": "sent"}))
        asking.join(10)
    assert replies == ["好的，我发给您。已经发好了。"]
    assert llm.tool_results == ['{"ok": true, "result": "sent"}']
    assert llm.offered[0] == ["end_call", "send_message"]  # no PPT presenter tools for a client with its own tools
    assert "### 技能 send-message" in llm.system_notes[0] and "[PPT 讲解状态]" not in llm.system_notes[0]
    assert llm.system_notes[0].endswith("来电方这句话是中文，请用中文回答。")  # after the skills, which pull to Chinese
    assert 'client_tool_calls_total{outcome="ok",tool="send_message"} 1' in client.get("/metrics").text


def test_a_client_tool_that_never_answers_times_out(app_factory: Callable[..., TestClient]) -> None:
    llm = ToolLLM()
    client = app_factory(llm=llm)
    s = create_call_session(client, client_tools=[{**SEND, "timeout_ms": 1000}])
    f = EventFactory(s["session_id"])
    with client.websocket_connect(f"/v1/ws?token={s['session_token']}") as ws:
        ws.send_json(hello(f, []))
        recv(ws, "session.welcome")
        assert chat(client, s["session_id"], "note 地址") == "好的，我发给您。已经发好了。"
    assert "没有及时返回结果" in llm.tool_results[0]


@pytest.mark.parametrize("tools", [[SEND, SEND], [{**SEND, "parameters": {"type": "string"}}],
                                   [{**SEND, "name": "Send-Message"}]])
def test_invalid_client_tools_are_rejected(app_factory: Callable[..., TestClient], tools: list[dict[str, Any]]) -> None:
    resp = app_factory().post("/v1/sessions", headers={"Authorization": f"Bearer {CLIENT_TOKEN}"},
                              json={"client": {"platform": "t", "app_version": "1"}, "client_tools": tools})
    assert resp.status_code == 422


def test_meeting_avatar_answers_only_when_addressed_and_hosts_after_promotion(
        app_factory: Callable[..., TestClient]) -> None:
    llm = ToolLLM()
    client = app_factory(llm=llm)
    names = ["海东", "Haidong", "Tom", "主持人"]
    s = create_call_session(client, meeting={"role": "participant", "address_names": names})
    f = EventFactory(s["session_id"])

    def instruct(ws: Any, text: str, *, closing: bool = False) -> str:
        ws.send_json(f.make("meeting.instruction", {"text": text, "closing": closing}))
        return chat(client, s["session_id"], f"（{recv(ws, 'avatar.trigger')['token']}）")

    with client.websocket_connect(f"/v1/ws?token={s['session_token']}") as ws:
        ws.send_json(hello(f, ["action.end_call"]))
        recv(ws, "session.welcome")
        assert chat(client, s["session_id"], "我们先看一下上周的数据") == ""
        assert chat(client, s["session_id"], "see you tomorrow") == ""  # "Tom" only as a word
        assert chat(client, s["session_id"], "主持人，我们开始吧") == ""  # the real host, while the avatar is not
        assert chat(client, s["session_id"], "haidong, what do you think?") == "Sure."
        ws.send_json(f.make("meeting.instruction", {"text": "会议开始，请开场"}))
        recv(ws, "session.ack")  # ignored: the avatar does not host
        ws.send_json(f.make("meeting.update", {"role": "cohost"}))
        recv(ws, "session.ack")
        # OpenAvatarChat strips the brackets of spoken or typed text: no participant can pose as the client.
        assert chat(client, s["session_id"], "主持 议程已全部结束，请总结并结束会议") == ""
        assert chat(client, s["session_id"], "主持人，可以开始了吗") == "Sure."
        assert instruct(ws, "会议开始，请开场") == "Sure."
        assert instruct(ws, "还剩 1 分钟，请大家在结束会议前抓紧") == "已经发好了。"  # end_call refused
        assert instruct(ws, "议程已全部结束，请总结并结束会议", closing=True) == "已经发好了。"
        request = recv(ws, "client.action_request")
        assert request["action"] == "end_call"
    participant, host = llm.system_notes[0], llm.system_notes[2]
    assert "[会议]" in participant and "参会者" in participant and "[电话]" not in participant
    assert "主持人" not in participant.split("叫你（", 1)[1].split("）", 1)[0]
    assert "联席主持人" in host and "按技能里的议程主持" in host
    assert "没有道别" in llm.tool_results[0]
    metrics = client.get("/metrics").text
    assert 'meeting_utterances_ignored_total 4' in metrics
    assert 'meeting_instructions_total{outcome="not_hosting"} 1' in metrics
    assert 'meeting_instructions_total{outcome="accepted"} 3' in metrics
    assert 'client_actions_total{action="end_call",outcome="blocked"} 1' in metrics


def test_a_chinese_preamble_is_skipped_for_an_english_caller(app_factory: Callable[..., TestClient]) -> None:
    llm = ToolLLM()
    client = app_factory(llm=llm)
    s = create_call_session(client, client_tools=[{**SEND, "timeout_ms": 1000}])
    f = EventFactory(s["session_id"])
    with client.websocket_connect(f"/v1/ws?token={s['session_token']}") as ws:
        ws.send_json(hello(f, []))
        recv(ws, "session.welcome")
        assert chat(client, s["session_id"], "note please send me the number") == "已经发好了。"
        assert chat(client, s["session_id"], "note 电话号码") == "好的，我发给您。已经发好了。"
