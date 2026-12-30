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


SHOW = {"name": "show_settings_page", "description": "Show a settings page", "timeout_ms": 3000,
        "parameters": {"type": "object", "properties": {"section": {"type": "string"}}, "required": ["section"]}}


class ClaimLLM(ToolLLM):
    """Like Qwen3.6 now and then: says it is sharing the settings window without calling the tool."""

    def __init__(self) -> None:
        super().__init__()
        self.reminders: list[str] = []
        self.after_tool: list[str] = []

    async def stream_chat_tools(self, messages: Any, *, tools: Any, max_tokens: int,
                                tool_choice: str = "auto") -> AsyncIterator[str | ToolCall]:
        last = messages[-1]
        text = str(last.get("content", ""))
        if last.get("role") == "tool" or "工具已经执行" in text:
            self.after_tool.append(text)
            yield "这是常规页。"
        elif text.startswith("[系统提示]"):
            self.reminders.append(text)
            self.offered.append([tool_choice, *(str(t["function"]["name"]) for t in tools)])
            yield "好的，我现在调用工具。"  # must not be spoken
            yield ToolCall("call_s", "show_settings_page", '{"section": "general"}')
        elif "可以吗" in text:
            yield "我可以把设置窗口共享给您，需要吗？"
        else:
            yield "好的，我把设置窗口共享给您。"
            yield "请问您想先看哪一部分？"


def test_a_reply_that_claims_an_action_gets_one_silent_chance_to_act(app_factory: Callable[..., TestClient]) -> None:
    llm = ClaimLLM()
    client = app_factory(llm=llm)
    s = create_call_session(client, client_tools=[SHOW])
    f = EventFactory(s["session_id"])
    replies: list[str] = []
    with client.websocket_connect(f"/v1/ws?token={s['session_token']}") as ws:
        ws.send_json(hello(f, ["action.end_call"]))
        recv(ws, "session.welcome")
        asking = threading.Thread(target=lambda: replies.append(chat(client, s["session_id"], "给我看看你的设置")))
        asking.start()
        call = recv(ws, "client.tool_call")
        assert (call["name"], call["arguments"]) == ("show_settings_page", {"section": "general"})
        ws.send_json(f.make("client.tool_result", {"call_id": call["call_id"], "ok": True, "content": "常规页"}))
        asking.join(10)
        # An offer is not a claim: no reminder.
        assert chat(client, s["session_id"], "可以吗") == "我可以把设置窗口共享给您，需要吗？"
    # The page is on screen and the caller already heard about it: no second description.
    assert replies == ["好的，我把设置窗口共享给您。请问您想先看哪一部分？"] and llm.after_tool == []
    assert len(llm.reminders) == 1 and "我把设置窗口共享给您" in llm.reminders[0]
    assert llm.offered == [["required", "show_settings_page"]]  # only a tool that shares, and it must call one
    assert "claimed_actions_total 1" in client.get("/metrics").text


@pytest.mark.parametrize(("text", "claim"), [
    ("好的，我把设置窗口共享给您。请问您想先看哪一部分？", "好的，我把设置窗口共享给您。"),
    ("好的，请看屏幕。我先从常规页开始介绍。", "好的，请看屏幕。"),
    ("好的，我查一下。好的，找到了。桌面端 config 在 config.ts。", "好的，我查一下。"),
    ("已经通过 Webex 消息把整体架构发给您了，请查收。", "已经通过 Webex 消息把整体架构发给您了，请查收。"),
    ("Sure, I'll share my settings window with you now.", "Sure, I'll share my settings window with you now."),
    ("找到了，配置在 config.ts。我把路径发给你了。", "找到了，配置在 config.ts。"),
    ("好的，我可以把设置窗口共享给您，需要吗？", None),
    ("好的，那我再给您看看剩下的部分。接下来是技能页面，这里可以管理工具。", "接下来是技能页面，这里可以管理工具。"),
    ("我查了一下我们的数字人项目代码，没有这个人。", "我查了一下我们的数字人项目代码，没有这个人。"),
    ("好的，现在给您看到的是技能设置页。", "好的，现在给您看到的是技能设置页。"),
    ("那接下来我们看看“技能”页。", "那接下来我们看看“技能”页。"),
    ("好的，接下来是形象设置。您可以从历史照片中选择。", "好的，接下来是形象设置。"),
    ("是的！那我现在就把会议给您约上，马上发邀请。", "那我现在就把会议给您约上，马上发邀请。"),
    ("Would you like me to share the settings window?", None),
    ("我能帮您约会议，还能在 Webex 上留言。", None),
    ("这是常规页面，您还想看哪一页？", "这是常规页面，您还想看哪一页？"),  # shown only if a tool showed it
    ("如果您想看，我就把设置窗口共享给您。", None),
    ("那会议和留言都安排好了，还有其他事需要我帮忙吗？", "那会议和留言都安排好了，还有其他事需要我帮忙吗？"),
])
def test_claimed_actions_are_told_apart_from_offers(text: str, claim: str | None) -> None:
    from da_orchestrator.client_actions import claimed_action

    found = claimed_action(text)
    assert (found.clause if found else None) == claim


def test_a_claim_is_backed_only_by_a_tool_of_its_kind() -> None:
    from da_orchestrator.client_actions import claimed_action

    text = "好的，我查一下。找到了，配置在 config.ts。我把路径发给你了。"
    sent_nothing = ("我把路径发给你了。", ("send", "message"), False)
    assert claimed_action(text, ["workspace_search"]) == sent_nothing
    assert claimed_action(text, ["workspace_search", "send_message"]) is None
    assert claimed_action("好的，请看屏幕。", ["show_settings_page"]) is None


async def test_out_of_tool_rounds_the_model_answers_without_tools() -> None:
    from da_orchestrator.agent import FINAL_NOTE, run_tool_loop

    seen: list[tuple[int, str]] = []

    class SearchForever:
        async def stream_chat_tools(self, messages: Any, *, tools: Any, max_tokens: int,
                                    tool_choice: str = "auto") -> AsyncIterator[str | ToolCall]:
            seen.append((len(tools), str(messages[-1].get("content", ""))))
            if tools:
                yield ToolCall(f"c{len(seen)}", "workspace_search", "{}")
            else:
                yield "没查到具体的文件。"

    class Executor:
        def preamble(self, call: ToolCall) -> str | None:
            return "我查一下。"

        async def execute(self, call: ToolCall) -> str:
            return "no matches"

    tool = {"type": "function", "function": {"name": "workspace_search", "parameters": {"type": "object"}}}
    spoken = [piece async for piece in run_tool_loop(SearchForever(), [{"role": "user", "content": "config 在哪"}],  # type: ignore[arg-type]
                                                     [tool], Executor(), max_tokens=100, max_steps=2)]
    assert "".join(spoken) == "我查一下。没查到具体的文件。"
    assert seen[-1] == (0, FINAL_NOTE)


def test_booking_and_sending_claims_are_reminded_without_forcing_a_call() -> None:
    from da_orchestrator.client_actions import claimed_action

    booked = claimed_action("那会议和留言都安排好了，还有别的事吗？好的。", ["send_message"])
    assert booked is not None and "book" in booked.tool_words and not booked.force
    shown = claimed_action("接下来是技能页面。")
    assert shown is not None and shown.force


def test_a_tool_result_that_arrives_after_an_interruption_reaches_the_next_turn(
        app_factory: Callable[..., TestClient]) -> None:
    llm = ToolLLM()
    client = app_factory(llm=llm)
    s = create_call_session(client, client_tools=[SEND])
    f = EventFactory(s["session_id"])
    session = client.app.state.manager.get(s["session_id"])  # type: ignore[attr-defined]
    session.remember_abandoned_tool("tc-late", "show_settings_page")
    with client.websocket_connect(f"/v1/ws?token={s['session_token']}") as ws:
        ws.send_json(hello(f, []))
        recv(ws, "session.welcome")
        late = {"call_id": "tc-late", "ok": True, "content": "对方现在看到的是常规页"}
        ws.send_json(f.make("client.tool_result", late))
        recv(ws, "session.ack")
        chat(client, s["session_id"], "你继续")
        chat(client, s["session_id"], "然后呢")
    assert "[已生效的操作]" in llm.system_notes[0]
    assert "show_settings_page：对方现在看到的是常规页" in llm.system_notes[0]
    assert "[已生效的操作]" not in llm.system_notes[1]  # told once


async def test_after_a_tool_the_model_hears_what_was_said_or_stays_quiet() -> None:
    from da_orchestrator.agent import run_tool_loop

    seen: list[str] = []

    class SpeakThenAct:
        async def stream_chat_tools(self, messages: Any, *, tools: Any, max_tokens: int,
                                    tool_choice: str = "auto") -> AsyncIterator[str | ToolCall]:
            last = str(messages[-1].get("content", ""))
            seen.append(last)
            if last.startswith("[系统提示] 工具已经执行"):
                yield "已经发好了。"
                return
            yield "这是常规页，可以设置代接状态和来电白名单。"
            yield ToolCall("c1", tool_name, "{}")

    class Executor:
        def preamble(self, call: ToolCall) -> str | None:
            return None

        async def execute(self, call: ToolCall) -> str:
            return '{"ok": true, "result": "done"}'

        def quiet_after(self, call: ToolCall, result: str) -> bool:
            return call.name == "show_settings_page"

    tool_name = "show_settings_page"
    tools = [{"type": "function", "function": {"name": tool_name, "parameters": {"type": "object"}}}]
    spoken = [x async for x in run_tool_loop(SpeakThenAct(), [{"role": "user", "content": "看设置"}], tools,  # type: ignore[arg-type]
                                             Executor(), max_tokens=100, max_steps=3)]
    assert "".join(spoken) == "这是常规页，可以设置代接状态和来电白名单。" and len(seen) == 1  # no second model step
    tool_name, seen[:] = "send_message", []
    tools[0]["function"]["name"] = tool_name
    spoken = [x async for x in run_tool_loop(SpeakThenAct(), [{"role": "user", "content": "发给我"}], tools,  # type: ignore[arg-type]
                                             Executor(), max_tokens=100, max_steps=3)]
    assert "可以设置代接状态和来电白名单" in seen[1] and "".join(spoken).endswith("已经发好了。")


class ScriptedLLM:
    """Plays one scripted step per model call; ``asked`` keeps the last message of each."""

    def __init__(self, *steps: list[str | ToolCall]) -> None:
        self.steps, self.asked = list(steps), []

    async def stream_chat_tools(self, messages: Any, *, tools: Any, max_tokens: int,
                                tool_choice: str = "auto") -> AsyncIterator[str | ToolCall]:
        self.asked.append(str(messages[-1].get("content", "")))
        for item in self.steps.pop(0):
            yield item


async def speak(client: TestClient, llm: ScriptedLLM, result: str, *, user_text: str = "共享设置",
                tool: str = "show_settings_page") -> list[str]:
    """What the caller hears, with "<tool>" where the tool ran."""
    from da_orchestrator.agent import run_tool_loop
    from da_orchestrator.client_actions import ClientActionExecutor

    s = create_call_session(client, client_tools=[SHOW, SEND])
    session = client.app.state.manager.get(s["session_id"])  # type: ignore[attr-defined]
    heard: list[str] = []

    class Executor(ClientActionExecutor):
        async def _execute(self, call: ToolCall) -> str:
            heard.append(f"<{call.name}>")
            return result

    tools = [{"type": "function", "function": {"name": t["name"], "parameters": {}}} for t in (SHOW, SEND)]
    executor = Executor(session, client.app.state.metrics, user_text=user_text)  # type: ignore[attr-defined]
    async for piece in run_tool_loop(llm, [{"role": "user", "content": user_text}], tools, executor,  # type: ignore[arg-type]
                                     max_tokens=100, max_steps=4):
        heard.append(piece)
    client.delete(f"/v1/sessions/{s['session_id']}", headers={"Authorization": f"Bearer {s['session_token']}"})
    return heard


SHOW_CALL = ToolCall("c1", "show_settings_page", "{}")


async def test_a_claim_is_spoken_only_after_its_tool_succeeded(client: TestClient) -> None:
    claim = ["好的，我把设置", "窗口共享给您。请看", "屏幕。"]
    heard = await speak(client, ScriptedLLM([*claim, SHOW_CALL], ["这是常规页。"]), '{"ok": true}')
    shown = heard.index("<show_settings_page>")
    assert "".join(heard[:shown]) == "好的，"
    assert "".join(heard[shown + 1:]).startswith("我把设置窗口共享给您。请看屏幕。")

    llm = ScriptedLLM([*claim, SHOW_CALL], ["抱歉，没能共享成功。"])
    heard = await speak(client, llm, '{"ok": false, "error": "no permission"}')
    assert "".join(heard) == "好的，<show_settings_page>抱歉，没能共享成功。"
    assert "没有说给对方听" in llm.asked[1]


async def test_a_claim_no_tool_backs_is_never_spoken(client: TestClient) -> None:
    llm = ScriptedLLM(["我已经把纪要发给您了。"], ["不需要。"], ["我还没有发，", "请问发到哪里？"])
    assert "".join(await speak(client, llm, "", user_text="发纪要")) == "我还没有发，请问发到哪里？"
    assert "没有调用做这件事的工具" in llm.asked[1] and "我已经把纪要发给您了" in llm.asked[2]
    # It insists: the caller hears a fixed honest sentence instead.
    llm = ScriptedLLM(["I've sent you the notes."], [], ["I already sent the notes to you."])
    assert await speak(client, llm, "", user_text="send me the notes") == ["Sorry, I wasn't able to do that."]


async def test_ordinary_text_streams_without_waiting_for_the_sentence(client: TestClient) -> None:
    llm = ScriptedLLM(["他明天上午有空，", "下午", "要开会。", "我查一下他的日历。", SHOW_CALL], ["好的。"])
    heard = await speak(client, llm, '{"ok": true}')
    assert heard[:4] == ["他明天上午有空，", "下午要开会。", "我查一下他的日历。", "<show_settings_page>"]


def test_failures_questions_and_recent_actions_are_not_held() -> None:
    from da_orchestrator.agent import ClaimGate
    from da_orchestrator.client_actions import unproven_claim

    def passes(text: str, *done: str, earlier: tuple[str, ...] = ()) -> bool:
        gate = ClaimGate(lambda clause, sentence: unproven_claim(clause, sentence, done, earlier))
        return gate.feed(text) + gate.flush() == text

    for text in ("抱歉，我没能共享成功。", "请先开启权限，开启后我再把窗口共享给您。", "我把窗口共享给您，可以吗？",
                 "如果您想看，我把窗口共享给您。",
                 "可以，请您先在 Webex 里共享屏幕。", "您先共享，我就能看到您的屏幕了。",
                 "您可以直接把文件发给他。", "I'd need you to share your screen.",
                 "I couldn't share the window.", "我查一下。", "没问题，他明天有空。"):
        assert passes(text), text
    for text in ("没问题，我把窗口共享给您。", "找到了，在 config.ts。", "已经发给您了。",
                 "Done, I've sent it to you."):
        assert not passes(text), text
    assert not passes("我看到您共享的PPT了，这页讲销售。")
    assert passes("我看到您共享的PPT了，这页讲销售。", "view_shared_screen")
    assert passes("您共享的这一页讲的是销售。") and passes("What you're sharing is a sales chart.")
    assert passes("已经发给您了。", earlier=("send_message",))  # "你发了吗？" a turn later
    assert not passes("我现在发给您。", earlier=("send_message",))
