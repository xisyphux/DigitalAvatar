from __future__ import annotations

import io
import re
from pathlib import Path
from types import SimpleNamespace

import httpx
import numpy as np
import pytest
from chat_engine.data_models.chat_data_type import ChatDataType
from chat_engine.data_models.runtime_data.data_bundle import DataBundleDefinition, DataBundleEntry
from da_bridge import session_voices
from da_bridge import tts_handler_edgetts_interruptible as tts
from da_bridge.session_portraits import PendingPortraits, VoicePreviewBusy, mount_portrait_routes
from da_bridge.session_voices import SESSION_VOICES, VoiceChoice, parse_voice, stage_voice, voice_stager
from fastapi import FastAPI
from PIL import Image

_AUTH = {"Authorization": "Bearer test-key"}


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture(autouse=True)
def _clear_staged_voices():
    yield
    for webrtc_id in ("rtc-a", "rtc-b", "s-voice", "s-plain"):
        SESSION_VOICES.take(webrtc_id)


def _client(app: FastAPI, host: str = "127.0.0.1") -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app, client=(host, 10001)), base_url="http://local")


def _png() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (64, 64), "orange").save(buf, format="PNG")
    return buf.getvalue()


@pytest.mark.parametrize(("voice", "rate", "pitch"), [
    ("en-US-JennyNeural", None, None),
    (None, "+101%", None),
    (None, "-51%", None),
    (None, "10%", None),
    (None, None, "+51Hz"),
    (None, None, "+5hz"),
    ("zh-CN-XiaoxiaoNeural'><x", None, None),
])
def test_parse_voice_rejects_values_outside_the_offered_range(voice, rate, pitch) -> None:
    with pytest.raises(ValueError):
        parse_voice(voice, rate, pitch)


def test_parse_voice_accepts_the_offered_range() -> None:
    assert parse_voice(None, None, None) == VoiceChoice()
    assert parse_voice("zh-CN-YunxiNeural", "-50%", "+50Hz") == VoiceChoice("zh-CN-YunxiNeural", "-50%", "+50Hz")
    assert parse_voice(None, "+100%", "-0Hz").rate == "+100%"


def test_stager_gives_animals_their_own_automatic_voice_but_keeps_explicit_choices() -> None:
    stage = voice_stager("zh-CN-XiaoyiNeural")
    stage("rtc-a", VoiceChoice(rate="+10%"), SimpleNamespace(animal=True))
    assert SESSION_VOICES.take("rtc-a") == VoiceChoice("zh-CN-XiaoyiNeural", "+10%", None)
    stage("rtc-a", VoiceChoice("zh-CN-YunjianNeural"), SimpleNamespace(animal=True))
    assert SESSION_VOICES.take("rtc-a") == VoiceChoice("zh-CN-YunjianNeural")
    stage("rtc-a", VoiceChoice(), SimpleNamespace(animal=False))
    stage("rtc-b", VoiceChoice(), None)
    assert SESSION_VOICES.take("rtc-a") is None and SESSION_VOICES.take("rtc-b") is None


@pytest.mark.anyio
async def test_portrait_upload_stages_its_voice_only_after_the_photo_is_accepted() -> None:
    app = FastAPI()
    store = PendingPortraits(capacity=1)
    staged: list[tuple[str, VoiceChoice, object]] = []
    mount_portrait_routes(app, "test-key", store=store, prepare=lambda content: "prepared",
                          parse_voice=parse_voice, stage_voice=lambda *args: staged.append(args))
    headers = {**_AUTH, "Content-Type": "image/png"}
    async with _client(app) as client:
        bad = await client.put("/internal/v1/portraits/rtc-a", headers=headers, content=_png(),
                               params={"voice": "en-US-JennyNeural"})
        assert bad.status_code == 422 and store.take("rtc-a") is None
        ok = await client.put("/internal/v1/portraits/rtc-a", headers=headers, content=_png(),
                              params={"voice": "zh-CN-YunxiNeural", "rate": "+20%"})
        assert ok.status_code == 204
        busy = await client.put("/internal/v1/portraits/rtc-b", headers=headers, content=_png(),
                                params={"voice": "zh-CN-YunyangNeural"})
        assert busy.status_code == 409
    assert staged == [("rtc-a", VoiceChoice("zh-CN-YunxiNeural", "+20%", None), "prepared")]


@pytest.mark.anyio
async def test_voice_preview_is_internal_validated_and_rate_limited() -> None:
    app = FastAPI()
    calls: list[VoiceChoice] = []
    outcomes: list[object] = [b"mp3", VoicePreviewBusy(), RuntimeError("edge down")]

    def preview(choice: VoiceChoice) -> bytes:
        calls.append(choice)
        outcome = outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    mount_portrait_routes(app, "test-key", store=PendingPortraits(), prepare=lambda content: content,
                          parse_voice=parse_voice, stage_voice=lambda *args: None, preview_voice=preview)
    route = "/internal/v1/tts/preview"
    async with _client(app, "192.0.2.10") as remote:
        assert (await remote.post(route, headers=_AUTH)).status_code == 404
    async with _client(app) as client:
        assert (await client.post(route)).status_code == 401
        assert (await client.post(route, headers=_AUTH, params={"pitch": "+90Hz"})).status_code == 422
        ok = await client.post(route, headers=_AUTH, params={"voice": "zh-HK-HiuMaanNeural"})
        assert ok.status_code == 200 and ok.content == b"mp3" and ok.headers["content-type"] == "audio/mpeg"
        assert (await client.post(route, headers=_AUTH)).status_code == 429
        assert (await client.post(route, headers=_AUTH)).status_code == 502
    assert calls[0] == VoiceChoice("zh-HK-HiuMaanNeural")


@pytest.fixture
def speech(monkeypatch):
    handler = tts.HandlerTTSInterruptible()
    handler.voice = "zh-CN-XiaoxiaoNeural"
    voices: list[tuple[str, object]] = []

    def fake_synthesize(text: str, voice=None) -> np.ndarray:
        voices.append((text, voice))
        return np.ones((1, 10 * len(text)), dtype=np.float32)

    monkeypatch.setattr(handler, "_synthesize", fake_synthesize)
    definition = DataBundleDefinition()
    definition.add_entry(DataBundleEntry.create_audio_entry("avatar_audio", 1, 24000))
    outputs = {ChatDataType.AVATAR_AUDIO: SimpleNamespace(definition=definition)}
    contexts = []

    def say(session_id: str, text: str) -> None:
        context = handler.create_context(SimpleNamespace(session_info=SimpleNamespace(session_id=session_id)))
        context.submit_data = lambda bundle, finish_stream=False: None
        contexts.append(context)
        data = SimpleNamespace(get_main_data=lambda: text, get_meta=lambda name, default=None: default)
        handler.handle(context, SimpleNamespace(type=ChatDataType.AVATAR_TEXT, is_last_data=True, data=data,
                                                stream_id=SimpleNamespace(stream_key_str=session_id)), outputs)
        assert context.da_pipeline.wait_idle(2.0)

    yield SimpleNamespace(handler=handler, voices=voices, say=say)
    for context in contexts:
        handler.destroy_context(context)


def test_each_session_speaks_with_the_voice_staged_for_its_rtc_id(speech) -> None:
    stage_voice("s-voice", VoiceChoice("zh-CN-YunxiNeural", pitch="-5Hz"))
    speech.say("s-voice", "你好。")
    speech.say("s-plain", "再见。")
    speech.say("s-voice", "又见面了。")  # a choice is claimed once, by the session it was staged for
    assert speech.voices == [("你好。", ("zh-CN-YunxiNeural", "+0%", "-5Hz")), ("再见。", None),
                             ("又见面了。", None)]


def test_preview_is_cached_per_voice_and_rate_limited(monkeypatch) -> None:
    handler = tts.HandlerTTSInterruptible()
    handler.voice = "zh-CN-XiaoxiaoNeural"
    requests: list[tuple[str, dict]] = []

    class Pool:
        def synthesize(self, text: str, **kwargs) -> bytes:
            requests.append((text, kwargs))
            return kwargs["voice"].encode()

    handler.da_pool = Pool()
    clock = [100.0]
    monkeypatch.setattr(tts.time, "monotonic", lambda: clock[0])
    assert handler.preview(VoiceChoice("zh-CN-YunxiNeural")) == b"zh-CN-YunxiNeural"
    assert handler.preview(VoiceChoice("zh-CN-YunxiNeural")) == b"zh-CN-YunxiNeural"  # cached, not limited
    with pytest.raises(VoicePreviewBusy):
        handler.preview(VoiceChoice("zh-CN-YunjianNeural"))
    clock[0] += 1
    assert handler.preview(VoiceChoice(rate="+20%")) == b"zh-CN-XiaoxiaoNeural"
    assert [kwargs for _, kwargs in requests] == [
        {"voice": "zh-CN-YunxiNeural", "rate": "+0%", "pitch": "+0Hz"},
        {"voice": "zh-CN-XiaoxiaoNeural", "rate": "+20%", "pitch": "+0Hz"},
    ]
    assert {text for text, _ in requests} == {tts._PREVIEW_TEXT}


def test_desktop_offers_exactly_the_voices_the_engine_accepts() -> None:
    source = Path(__file__).resolve().parents[3] / "apps/desktop/src/lib/voices.ts"
    offered = set(re.findall(r'id: "(zh-[^"]+)"', source.read_text(encoding="utf-8")))
    assert offered == session_voices.VOICES
