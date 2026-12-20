from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from aiortc.rtcicetransport import RTCIceGatherer
from chat_engine.data_models.chat_data_type import ChatDataType
from chat_engine.data_models.chat_signal import ChatSignal
from chat_engine.data_models.chat_signal_type import ChatSignalSourceType, ChatSignalType
from chat_engine.data_models.chat_stream import ChatStreamIdentity
from da_bridge import client_handler_rtc_server_ice as rtc
from da_bridge.playback_correlation import AVATAR_TEXT_STREAM_KEY, REPLY_AUDIO_COMPLETE
from fastrtc import Stream


def test_playback_signal_carries_the_exact_complete_answer_stream(monkeypatch) -> None:
    text = ChatStreamIdentity(ChatDataType.AVATAR_TEXT, 4, 17)
    audio = ChatStreamIdentity(ChatDataType.AVATAR_AUDIO, 5, 22)
    playback = ChatStreamIdentity(ChatDataType.CLIENT_PLAYBACK, 6, 23)
    audio_stream = SimpleNamespace(metadata={REPLY_AUDIO_COMPLETE: False})
    playback_stream = SimpleNamespace(ancestor_streams=[audio, text])
    streams = {audio.key: audio_stream, playback.key: playback_stream}
    context = SimpleNamespace(session_id="peer-reconnected", stream_manager=SimpleNamespace(
        find_stream=lambda stream: streams.get(stream.key)))
    messages = []
    handler = rtc.ClientHandlerRtcServerIce()
    monkeypatch.setattr(handler, "_send_message_to_chat_channel", lambda _, msg: messages.append(msg))
    begin = ChatSignal(type=ChatSignalType.STREAM_BEGIN, source_type=ChatSignalSourceType.HANDLER,
                       related_stream=playback, signal_data={"keep": 1})
    end = ChatSignal(type=ChatSignalType.STREAM_END, source_type=ChatSignalSourceType.HANDLER,
                     related_stream=playback)

    handler.on_signal(context, begin)
    handler.on_signal(context, end.model_copy(update={"signal_data": {
        AVATAR_TEXT_STREAM_KEY: "peer-reconnected:stream_4_999",
    }}))  # silence/filler-only/synthesis failure cannot qualify, even with an incoming correlation field
    audio_stream.metadata[REPLY_AUDIO_COMPLETE] = True
    handler.on_signal(context, end)
    playback_stream.ancestor_streams.append(ChatStreamIdentity(ChatDataType.AVATAR_TEXT, 7, 4))
    handler.on_signal(context, end)  # ambiguous ancestry cannot qualify

    key = "peer-reconnected:stream_4_17"
    assert [message.payload.signal_data for message in messages] == [
        {"keep": 1, AVATAR_TEXT_STREAM_KEY: key}, None, {AVATAR_TEXT_STREAM_KEY: key}, None,
    ]
    assert all(message.payload.stream_key == "stream_6_23" for message in messages)
    assert begin.signal_data == {"keep": 1}


def test_server_ice_servers_reach_the_server_side_peer(monkeypatch) -> None:
    created: list[dict[str, Any]] = []

    class FakeStream:
        def __init__(self, **kwargs: Any) -> None:
            created.append(kwargs)

        def mount(self, app: Any) -> None:
            return None

    monkeypatch.setattr(rtc._upstream_rtc, "Stream", FakeStream)
    monkeypatch.setattr(rtc._upstream_rtc, "register_frontend", lambda **_: None)
    handler = rtc.ClientHandlerRtcServerIce()
    assert handler.get_handler_info().config_model is rtc.ClientRtcServerIceConfigModel
    turn = {"urls": ["turn:turn.example.com:3478"], "username": "da", "credential": "x"}
    handler.engine_config = SimpleNamespace(turn_config=None)
    handler.handler_config = rtc.ClientRtcServerIceConfigModel(server_ice_servers=[turn])

    handler.setup_rtc_ui(None, None, SimpleNamespace(), {})

    assert created[0]["server_rtc_configuration"] == {"iceServers": [turn]}
    assert created[0]["rtc_configuration"] is None  # browser-side config is untouched
    assert rtc._upstream_rtc.Stream is FakeStream  # the override is scoped to setup_rtc_ui


def test_empty_server_ice_list_disables_aiortc_default_stun() -> None:
    config = Stream.convert_to_aiortc_format(rtc.ClientHandlerRtcServerIce.server_rtc_configuration(
        SimpleNamespace(handler_config=rtc.ClientRtcServerIceConfigModel())))
    assert config is not None and config.iceServers == []
    assert RTCIceGatherer(iceServers=config.iceServers)._connection.stun_server is None
    assert RTCIceGatherer()._connection.stun_server == ("stun.l.google.com", 19302)  # what upstream got


def test_bitrate_policy_reacts_to_drops_and_damps_increases() -> None:
    assert rtc.next_target_bitrate(1_000_000, 500_000, float("inf")) == 500_000  # first REMB: real drop
    assert rtc.next_target_bitrate(1_000_000, 920_000, 60.0) == 1_000_000  # jitter, keep the open codec
    assert rtc.next_target_bitrate(1_000_000, 600_000, 1.0) == 1_000_000  # drops at most every 2 s
    assert rtc.next_target_bitrate(1_000_000, 1_400_000, 60.0) == 1_000_000  # small increases are ignored
    assert rtc.next_target_bitrate(1_000_000, 3_000_000, 5.0) == 1_000_000  # increases need 8 s of stability
    assert rtc.next_target_bitrate(1_000_000, 3_000_000, 8.0) == 3_000_000


def test_bitrate_hysteresis_wraps_aiortc_encoder(monkeypatch) -> None:
    from aiortc.codecs import h264

    monkeypatch.setattr(h264.H264Encoder, "target_bitrate", h264.H264Encoder.__dict__["target_bitrate"])
    now = [100.0]
    monkeypatch.setattr(rtc.time, "monotonic", lambda: now[0])
    rtc.install_bitrate_hysteresis()
    rtc.install_bitrate_hysteresis()  # idempotent

    encoder = h264.H264Encoder()
    remb = [300_000, 650_000, 700_000, 2_000_000, 5_000_000]  # Chrome's start-up ramp, one REMB per second
    applied = []
    for value in remb:
        encoder.target_bitrate = value
        applied.append(encoder.target_bitrate)
        now[0] += 1.0
    assert applied == [h264.MIN_BITRATE] * 5  # clamped to 500 kbps, ramp-up held back
    now[0] += 8.0
    encoder.target_bitrate = 5_000_000
    assert encoder.target_bitrate == h264.MAX_BITRATE


def test_portrait_routes_receive_the_tts_voice_callbacks(monkeypatch) -> None:
    from da_bridge import session_voices
    from da_bridge.avatar_handler_flashhead import HandlerAvatarFlashHeadInterruptible
    from da_bridge.tts_handler_edgetts_interruptible import HandlerTTSInterruptible

    mounted: list[dict[str, Any]] = []
    monkeypatch.setattr(rtc, "mount_portrait_routes", lambda app, token, **kwargs: mounted.append(kwargs))
    monkeypatch.setattr(rtc._upstream_rtc.ClientHandlerRtc, "on_setup_app", lambda *args: None)
    avatar = HandlerAvatarFlashHeadInterruptible()
    avatar.infer_params = None
    speech = HandlerTTSInterruptible()
    speech.animal_voice = "zh-CN-YunxiaNeural"
    registries = [SimpleNamespace(handler=avatar, handler_config=SimpleNamespace(session_portraits=True)),
                  SimpleNamespace(handler=speech, handler_config=SimpleNamespace())]
    engine = SimpleNamespace(handler_manager=SimpleNamespace(get_enabled_handler_registries=lambda: registries))
    handler = rtc.ClientHandlerRtcServerIce()
    handler.engine = lambda: engine
    handler.handler_config = rtc.ClientRtcServerIceConfigModel(session_portraits=True)

    handler.on_setup_app(object(), None)

    kwargs = mounted[0]
    assert kwargs["parse_voice"] is session_voices.parse_voice
    assert kwargs["preview_voice"] == speech.preview
    kwargs["stage_voice"]("rtc-wired", session_voices.VoiceChoice(), SimpleNamespace(animal=True))
    assert session_voices.SESSION_VOICES.take("rtc-wired") == session_voices.VoiceChoice("zh-CN-YunxiaNeural")


def test_libx264_frames_are_constrained_high_and_tagged_bt709(monkeypatch) -> None:
    import fractions

    import av
    import numpy as np
    from aiortc.codecs import h264

    monkeypatch.setattr(h264.H264Encoder, "_encode_frame", h264.H264Encoder._encode_frame)
    monkeypatch.setattr(rtc._upstream_rtc, "_selected_h264_encoder", "libx264")
    rtc.install_encoder_quality()
    rtc.install_encoder_quality()  # idempotent
    encoder = h264.H264Encoder()
    rgb = np.zeros((96, 128, 3), np.uint8)
    rgb[:] = (214, 163, 140)
    units: list[bytes] = []
    for index in range(3):
        frame = av.VideoFrame.from_ndarray(np.ascontiguousarray(rgb[..., ::-1]), format="bgr24")
        frame.pts, frame.time_base = index * 3000, fractions.Fraction(1, 90000)
        units += list(encoder._encode_frame(frame, force_keyframe=index == 0))
    decoder = av.CodecContext.create("h264", "r")
    stream = b"".join(b"\x00\x00\x00\x01" + unit for unit in units)
    decoded = [f for packet in decoder.parse(stream) for f in decoder.decode(packet)]
    decoded += [f for packet in decoder.parse(None) for f in decoder.decode(packet)]
    assert decoded and decoded[0].colorspace == 1 and decoded[0].color_range == 1
    assert decoder.profile == "High"
    plane = decoded[0].planes[0]
    luma = np.frombuffer(bytes(plane), np.uint8).reshape(-1, plane.line_size)[:96, :128]
    assert abs(float(np.median(luma)) - 164) <= 2  # BT.709 limited-range luma of (214, 163, 140); BT.601 gives 167


def test_hardware_encoders_keep_the_upstream_path(monkeypatch) -> None:
    from aiortc.codecs import h264

    calls: list[str] = []

    def upstream(self, frame, force_keyframe):
        calls.append("upstream")
        yield b"nal"

    monkeypatch.setattr(h264.H264Encoder, "_encode_frame", upstream)
    rtc.install_encoder_quality()
    encoder = h264.H264Encoder()
    encoder._preferred_encoder = "h264_nvenc"
    assert list(encoder._encode_frame(object(), False)) == [b"nal"] and calls == ["upstream"]
