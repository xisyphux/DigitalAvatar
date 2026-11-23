from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from chat_engine.data_models.chat_data_type import ChatDataType
from chat_engine.data_models.runtime_data.data_bundle import DataBundleDefinition, DataBundleEntry
from da_bridge import llm_handler_orchestrator_bridge as bridge


class _Streamer:
    def __init__(self, events: list[tuple[str, Any]]) -> None:
        self.events = events
        self.current_stream: Any = None

    def new_stream(self, sources, name, config) -> SimpleNamespace:
        self.current_stream = SimpleNamespace(identity=SimpleNamespace(stream_key_str="reply-1"),
                                              stream_key_str="reply-1")
        self.events.append(("new_stream", sources))
        return self.current_stream

    def stream_data(self, data, name=None, config=None, finish_stream=False) -> None:
        self.events.append(("text", (data.get_main_data(), data.get_meta(bridge.FILLER_META, False), finish_stream)))


def _human(text: str, last: bool) -> SimpleNamespace:
    return SimpleNamespace(type=ChatDataType.HUMAN_TEXT, is_last_data=last, stream_id="human-1",
                           data=SimpleNamespace(get_main_data=lambda: text))


def _bridge(filler: str, events: list[tuple[str, Any]], replies: list[list[str]]):
    handler = bridge.HandlerLLMOrchestratorBridge()
    config = bridge.OrchestratorBridgeLLMConfig(api_key="k", filler_text=filler)
    context = handler.create_context(SimpleNamespace(session_info=SimpleNamespace(session_id="s1")), config)
    streamer = _Streamer(events)
    context.data_submitter = SimpleNamespace(get_streamer=lambda _type: streamer)

    def create(**request: Any):
        events.append(("llm", [m["content"] for m in request["messages"]]))
        return iter([SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content=piece))])
                     for piece in replies.pop(0)])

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


def config_prompt(context: Any) -> str:
    return context.system_prompt["content"]
