from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from aiortc.rtcicetransport import RTCIceGatherer
from da_bridge import client_handler_rtc_server_ice as rtc
from fastrtc import Stream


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
