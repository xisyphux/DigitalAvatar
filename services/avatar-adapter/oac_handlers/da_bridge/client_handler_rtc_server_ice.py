"""RtcClient handler with an explicit server-side ICE configuration (DigitalAvatar adapter).

Upstream ``ClientHandlerRtc`` creates its fastrtc ``Stream`` without ``server_rtc_configuration``, so
aiortc on the server falls back to its default ICE server ``stun:stun.l.google.com:19302``. Where that
server is unreachable (our deployment, see docs/benchmarks/latency-analysis.md), every
``/webrtc/offer`` waits for aioice's 5 s candidate-gathering timeout before it is answered.

This subclass passes ``server_ice_servers`` as fastrtc's ``server_rtc_configuration``. The default
(empty list) gathers host candidates only, which is enough with ``network_mode: host`` on a LAN; add
a reachable STUN/TURN entry (``{"urls": [...], "username": ..., "credential": ...}``) for clients
behind NAT. The browser-side configuration (``turn_config``) is unchanged.

It also damps H.264 bitrate adaptation. aiortc copies every receiver REMB estimate into
``H264Encoder.target_bitrate`` and OAC's patched encoder re-creates the codec (new IDR keyframe) whenever
that target differs from the open codec by more than 10 %. Measured on a LAN Mac session: 27 encoder
re-creations in ~100 s. Each keyframe burst inflates the browser's video jitter buffer. With
``video_bitrate_hysteresis`` a decrease only takes effect when it is a real drop (<= 70 %, at most every
2 s) and an increase only when it is large (>= 150 %) and the rate has been stable for 8 s.

Upstream is imported as a module alias because OAC's ``import_class`` picks the first ``HandlerBase``
subclass in the module.
"""

from __future__ import annotations

import fractions
import functools
import math
import os
import time
from collections.abc import Iterator
from typing import Any, Dict, List

import av
import handlers.client.rtc_client.client_handler_rtc as _upstream_rtc
from aiortc.codecs import h264
from av.video.reformatter import ColorRange, Colorspace
from chat_engine.contexts.handler_context import HandlerContext
from chat_engine.data_models.chat_data_type import ChatDataType
from chat_engine.data_models.chat_signal import ChatSignal
from chat_engine.data_models.chat_signal_type import ChatSignalType
from loguru import logger
from pydantic import Field

from da_bridge.playback_correlation import AVATAR_TEXT_STREAM_KEY, REPLY_AUDIO_COMPLETE, scoped_text_stream_key
from da_bridge.session_portraits import mount_portrait_routes

BITRATE_DOWN_RATIO = 0.7
BITRATE_DOWN_HOLD_S = 2.0
BITRATE_UP_RATIO = 1.5
BITRATE_UP_HOLD_S = 8.0


def next_target_bitrate(current: int, requested: int, since_change_s: float) -> int:
    """Bitrate the encoder should use after a REMB estimate of ``requested`` bps (hysteresis policy)."""
    if requested <= current * BITRATE_DOWN_RATIO and since_change_s >= BITRATE_DOWN_HOLD_S:
        return requested
    if requested >= current * BITRATE_UP_RATIO and since_change_s >= BITRATE_UP_HOLD_S:
        return requested
    return current


class _HysteresisBitrate(property):
    pass


def install_bitrate_hysteresis() -> None:
    """Wrap ``H264Encoder.target_bitrate`` (process-wide, idempotent) with :func:`next_target_bitrate`."""
    original = h264.H264Encoder.__dict__["target_bitrate"]
    if isinstance(original, _HysteresisBitrate):
        return

    def set_target(encoder: Any, bitrate: int) -> None:
        requested = max(h264.MIN_BITRATE, min(int(bitrate), h264.MAX_BITRATE))
        current = original.fget(encoder)
        now = time.monotonic()
        changed_at = getattr(encoder, "_da_bitrate_changed_at", None)
        target = next_target_bitrate(current, requested, math.inf if changed_at is None else now - changed_at)
        if target != current:
            original.fset(encoder, target)
            encoder._da_bitrate_changed_at = now
            logger.info(f"DigitalAvatar RTC: video target bitrate {current} -> {target} bps")

    h264.H264Encoder.target_bitrate = _HysteresisBitrate(original.fget, set_target, doc=original.__doc__)


_X264_OPTIONS = {"tune": "zerolatency", "preset": "veryfast"}
_BT709 = 1  # H.264 VUI code for BT.709 matrix and primaries (same primaries as sRGB)
_SRGB_TRANSFER = 13  # IEC 61966-2-1: frames carry photo pixels, so browsers should apply the image tone curve
_LIMITED_RANGE = 1


def _bt709_frame(frame: av.VideoFrame) -> av.VideoFrame:
    if frame.format.name == "yuv420p":
        return frame
    return frame.reformat(format="yuv420p", dst_colorspace=Colorspace.ITU709, dst_color_range=ColorRange.MPEG)


def _encode_frame_libx264(encoder: Any, frame: av.VideoFrame, force_keyframe: bool) -> Iterator[bytes]:
    """aiortc's libx264 path with Constrained High (veryfast, no B-frames) and tagged BT.709 colour.

    OAC pins ``ultrafast``/Baseline and lets libswscale convert RGB with untagged BT.601, which browsers
    decode as BT.709 (skin shifts towards yellow). At equal bitrate this measured ~2.2–3 dB PSNR better for
    ~0.6 ms more per frame (docs/benchmarks/container-stack.md).
    """
    codec = encoder.codec
    if codec and (frame.width != codec.width or frame.height != codec.height
                  or abs(encoder.target_bitrate - codec.bit_rate) / codec.bit_rate > 0.1):
        encoder.buffer_data = b""
        encoder.buffer_pts = None
        encoder.codec = None
    frame = _bt709_frame(frame)
    frame.pict_type = av.video.frame.PictureType.I if force_keyframe else av.video.frame.PictureType.NONE
    if encoder.codec is None:
        codec = av.CodecContext.create("libx264", "w")
        codec.width, codec.height = frame.width, frame.height
        codec.bit_rate = encoder.target_bitrate
        codec.pix_fmt = "yuv420p"
        codec.framerate = fractions.Fraction(h264.MAX_FRAME_RATE, 1)
        codec.time_base = fractions.Fraction(1, h264.MAX_FRAME_RATE)
        codec.options = dict(_X264_OPTIONS)
        codec.profile = "high"
        codec.colorspace = codec.color_primaries = _BT709
        codec.color_trc = _SRGB_TRANSFER
        codec.color_range = _LIMITED_RANGE
        encoder.codec = codec
        logger.info(f"DigitalAvatar RTC: libx264 {frame.width}x{frame.height} veryfast/High, BT.709 tagged")
    data = b"".join(bytes(packet) for packet in encoder.codec.encode(frame))
    if data:
        yield from encoder._split_bitstream(data)


def install_encoder_quality() -> None:
    """Replace OAC's libx264 settings (process-wide, idempotent); hardware encoders keep OAC's path."""
    upstream = h264.H264Encoder._encode_frame
    if getattr(upstream, "_da_quality", False):
        return

    def encode_frame(self: Any, frame: av.VideoFrame, force_keyframe: bool) -> Iterator[bytes]:
        if getattr(self, "_preferred_encoder", _upstream_rtc._selected_h264_encoder) != "libx264":
            return upstream(self, frame, force_keyframe)
        return _encode_frame_libx264(self, frame, force_keyframe)

    encode_frame._da_quality = True  # type: ignore[attr-defined]
    h264.H264Encoder._encode_frame = encode_frame


class ClientRtcServerIceConfigModel(_upstream_rtc.ClientRtcConfigModel):
    server_ice_servers: List[Dict[str, Any]] = Field(
        default_factory=list,
        description="ICE servers for the server-side aiortc peer; empty = host candidates only (no STUN wait).",
    )
    video_bitrate_hysteresis: bool = Field(
        default=True,
        description="Damp REMB-driven H.264 bitrate changes that re-create the encoder (keyframe bursts).",
    )
    video_encoder_quality: bool = Field(
        default=True, description="libx264 veryfast/Constrained High with tagged BT.709 instead of OAC's ultrafast.",
    )
    session_portraits: bool = Field(
        default=False, description="Expose the private session portrait registration routes for FlashHead.",
    )


class ClientHandlerRtcServerIce(_upstream_rtc.ClientHandlerRtc):
    def get_handler_info(self):
        info = super().get_handler_info()
        info.config_model = ClientRtcServerIceConfigModel
        return info

    def load(self, engine_config, handler_config=None):
        super().load(engine_config, handler_config)
        if getattr(handler_config, "video_bitrate_hysteresis", True):
            install_bitrate_hysteresis()
        if getattr(handler_config, "video_encoder_quality", True):
            install_encoder_quality()

    def server_rtc_configuration(self) -> Dict[str, Any]:
        servers = getattr(self.handler_config, "server_ice_servers", None) or []
        return {"iceServers": [dict(server) for server in servers]}

    def on_signal(self, context: HandlerContext, signal: ChatSignal) -> None:
        source = signal.related_stream
        if source is not None and source.data_type == ChatDataType.CLIENT_PLAYBACK:
            key = None
            playback = context.stream_manager.find_stream(source)
            if playback is not None:
                ancestors = playback.ancestor_streams
                texts = [item for item in ancestors if item.data_type == ChatDataType.AVATAR_TEXT]
                key = (scoped_text_stream_key(context.session_id, texts[0].stream_key_str)
                       if len(texts) == 1 else None)
                if signal.type == ChatSignalType.STREAM_END:
                    audios = [item for item in ancestors if item.data_type == ChatDataType.AVATAR_AUDIO]
                    audio = context.stream_manager.find_stream(audios[0]) if len(audios) == 1 else None
                    if audio is None or audio.metadata.get(REPLY_AUDIO_COMPLETE) is not True:
                        key = None
            existing = signal.signal_data or {}
            if key is not None or AVATAR_TEXT_STREAM_KEY in existing:
                data = dict(existing)
                data.pop(AVATAR_TEXT_STREAM_KEY, None)
                if key is not None:
                    data[AVATAR_TEXT_STREAM_KEY] = key
                signal = signal.model_copy(update={"signal_data": data or None})
        super().on_signal(context, signal)

    def on_setup_app(self, app, ui, parent_block=None):
        if app is not None and getattr(self.handler_config, "session_portraits", False):
            from da_bridge.avatar_handler_flashhead import HandlerAvatarFlashHeadInterruptible
            from da_bridge.flashhead_portrait_framing import (
                frame_session_portrait,
                frame_session_portrait_overlay,
                frame_session_portrait_scene,
                frame_session_whole_scene,
            )
            from da_bridge.painting_portrait import prepare_painting_portrait
            from da_bridge.session_voices import parse_voice, voice_stager
            from da_bridge.tts_handler_edgetts_interruptible import HandlerTTSInterruptible

            engine = self.engine()
            registries = engine.handler_manager.get_enabled_handler_registries()
            avatar = next((entry.handler for entry in registries
                           if isinstance(entry.handler, HandlerAvatarFlashHeadInterruptible)
                           and entry.handler_config.session_portraits), None)
            speech = next((entry.handler for entry in registries
                           if isinstance(entry.handler, HandlerTTSInterruptible)), None)
            voices: Dict[str, Any] = {} if speech is None else {
                "parse_voice": parse_voice, "stage_voice": voice_stager(speech.animal_voice),
                "preview_voice": speech.preview,
            }
            if avatar is not None:
                layered_painting = functools.partial(prepare_painting_portrait, layered=True)
                parameters = avatar.infer_params
                whole_scene = None if parameters is None else functools.partial(
                    frame_session_whole_scene, canvas_size=(parameters["width"], parameters["height"]),
                )
                mount_portrait_routes(app, os.environ.get("DA_INTERNAL_LLM_KEY", ""),
                                     store=avatar.pending_portraits, prepare=avatar.prepare_session_portrait,
                                     frame_image=frame_session_portrait, frame_overlay=frame_session_portrait_overlay,
                                     frame_scene=frame_session_portrait_scene,
                                     frame_whole_scene=whole_scene,
                                     prepare_painting=prepare_painting_portrait,
                                     prepare_layered_painting=layered_painting,
                                     prepare_whole_scene=(avatar.prepare_realita_whole_scene
                                                          if avatar.realita is not None
                                                          else avatar.prepare_ditto_whole_scene
                                                          if avatar.ditto is not None else None),
                                     whole_scene_motions=(avatar.realita_motions
                                                          if avatar.realita is not None else None),
                                     request_motion=(avatar.request_realita_motion
                                                     if avatar.realita is not None else None),
                                     **voices)
        return super().on_setup_app(app, ui, parent_block)

    def setup_rtc_ui(self, ui, parent_block, fastapi, avatar_config):
        # Upstream builds the Stream inside setup_rtc_ui; inject the server-side configuration only for
        # that call (runs once at startup, single-threaded) instead of copying the upstream method.
        upstream_stream = _upstream_rtc.Stream
        _upstream_rtc.Stream = functools.partial(
            upstream_stream, server_rtc_configuration=self.server_rtc_configuration())
        try:
            return super().setup_rtc_ui(ui, parent_block, fastapi, avatar_config)
        finally:
            _upstream_rtc.Stream = upstream_stream
