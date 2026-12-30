from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import httpx
from chat_engine.data_models.chat_data_type import ChatDataType
from chat_engine.data_models.runtime_data.data_bundle import DataBundleDefinition, DataBundleEntry
from da_bridge import llm_handler_orchestrator_bridge as bridge
from da_bridge.playback_correlation import AVATAR_TEXT_STREAM_HEADER, WEBEX_DUPLEX_HEADER, WEBEX_DUPLEX_STATE


class _Streamer:
    def __init__(self, events: list[tuple[str, Any]]) -> None:
        self.events = events
        self.current_stream: Any = None
        self.next_stream = 1

    def new_stream(self, sources, name, config) -> SimpleNamespace:
        key = f"stream_1_{self.next_stream}"
        self.next_stream += 1
        self.current_stream = SimpleNamespace(identity=SimpleNamespace(stream_key_str=key), stream_key_str=key)
        self.events.append(("new_stream", sources))
        return self.current_stream

    def stream_data(self, data, name=None, config=None, finish_stream=False) -> None:
        self.events.append(("text", (data.get_main_data(), data.get_meta(bridge.FILLER_META, False), finish_stream)))


def _human(text: str, last: bool) -> SimpleNamespace:
    return SimpleNamespace(type=ChatDataType.HUMAN_TEXT, is_last_data=last, stream_id="human-1",
                           data=SimpleNamespace(get_main_data=lambda: text))


def _bridge(filler: str, events: list[tuple[str, Any]], replies: list[list[str]] | None, shared_states=None):
    handler = bridge.HandlerLLMOrchestratorBridge()
    config = bridge.OrchestratorBridgeLLMConfig(api_key="k", filler_text=filler)
    context = handler.create_context(SimpleNamespace(session_info=SimpleNamespace(session_id="s1"),
                                                     shared_states=shared_states), config)
    streamer = _Streamer(events)
    context.data_submitter = SimpleNamespace(get_streamer=lambda _type: streamer)

    def create(**request: Any):
        events.append(("llm", [m["content"] for m in request["messages"]]))
        return iter([SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content=piece))])
                     for piece in replies.pop(0)])

    if replies is not None:
        context.client.close()
        context.client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)),
                                         close=lambda: None)
    definition = DataBundleDefinition()
    definition.add_entry(DataBundleEntry.create_text_entry("avatar_text"))
    outputs = {ChatDataType.AVATAR_TEXT: SimpleNamespace(definition=definition)}
    return handler, context, streamer, outputs


def test_filler_streams_before_the_llm_request_and_stays_out_of_the_history() -> None:
    events: list[tuple[str, Any]] = []
    handler, context, streamer, outputs = _bridge("嗯，", events, [["你好呀！"], ["今天周一。"]])
    handler.handle(context, _human("你好", last=False), outputs)
    handler.handle(context, _human("", last=True), outputs)
    assert events[:3] == [("new_stream", ["human-1"]), ("text", ("嗯，", True, False)),
                          ("llm", [config_prompt(context), "你好"])]
    assert ("text", ("你好呀！", False, False)) in events

    streamer.current_stream = None
    events.clear()
    handler.handle(context, _human("今天星期几", last=True), outputs)
    assert events[1] == ("text", ("嗯，", True, False))
    # The second request carries the real previous reply, without the filler.
    assert events[2] == ("llm", [config_prompt(context), "你好", "你好呀！", "今天星期几"])


def test_no_filler_when_disabled_or_for_an_empty_turn() -> None:
    events: list[tuple[str, Any]] = []
    handler, context, _, outputs = _bridge("", events, [["好。"]])
    handler.handle(context, _human("你好", last=True), outputs)
    assert not any(kind == "text" and payload[1] for kind, payload in events)

    events.clear()
    handler, context, _, outputs = _bridge("嗯，", events, [])
    handler.handle(context, _human("<|zh|><|NEUTRAL|>", last=True), outputs)
    assert [payload for kind, payload in events if kind == "text"] == [("", False, True)]


def test_completion_request_identifies_the_same_reply_stream_with_or_without_filler(monkeypatch) -> None:
    keys: list[tuple[str, str]] = []

    def complete(request: httpx.Request) -> httpx.Response:
        keys.append((request.headers[bridge.SESSION_HEADER], request.headers[AVATAR_TEXT_STREAM_HEADER]))
        headers = {"Content-Type": "text/event-stream"}
        if request.headers[AVATAR_TEXT_STREAM_HEADER].endswith("_1"):
            headers[WEBEX_DUPLEX_HEADER] = "1"
        return httpx.Response(200, headers=headers, content=(
            b'data: {"id":"a","created":0,"object":"chat.completion.chunk","model":"x",'
            b'"choices":[{"index":0,"delta":{"content":"OK"}}]}\n\ndata: [DONE]\n\n'
        ))

    monkeypatch.setattr(bridge, "DefaultHttpxClient", lambda **kwargs: httpx.Client(
        transport=httpx.MockTransport(complete), **kwargs))
    for filler in ("", "嗯，"):
        events: list[tuple[str, Any]] = []
        mode = SimpleNamespace()
        handler, context, streamer, outputs = _bridge(filler, events, None, mode)
        try:
            handler.handle(context, _human("你好", last=True), outputs)
            assert streamer.current_stream.stream_key_str == "stream_1_1"
            assert getattr(mode, WEBEX_DUPLEX_STATE) is True
            streamer.current_stream = None
            handler.handle(context, _human("第二个问题", last=True), outputs)
            assert streamer.current_stream.stream_key_str == "stream_1_2"
            assert getattr(mode, WEBEX_DUPLEX_STATE) is False
            assert ("text", ("OK", False, False)) in events
        finally:
            handler.destroy_context(context)
    assert keys == [("s1", "s1:stream_1_1"), ("s1", "s1:stream_1_2")] * 2


def config_prompt(context: Any) -> str:
    return context.system_prompt["content"]


def test_the_history_keeps_clock_times() -> None:
    events: list[tuple[str, Any]] = []
    handler, context, _, outputs = _bridge("", events, [["今天 16:00 之后有空。"], ["好的。"]])
    handler.handle(context, _human("明天 9:30 呢？", True), outputs)
    handler.handle(context, _human("那就 9:30。", True), outputs)
    prompt = [value for name, value in events if name == "llm"][-1]
    assert prompt[1:] == ["明天 9:30 呢？", "今天 16:00 之后有空。", "那就 9:30。"]
