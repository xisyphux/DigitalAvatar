import faulthandler
import os
import time
from dataclasses import dataclass
from typing import Optional, cast

import numpy as np
from chat_engine.common.handler_base import HandlerDetail
from chat_engine.contexts.handler_context import HandlerContext
from chat_engine.contexts.session_context import SessionContext
from chat_engine.data_models.chat_data.chat_data_model import ChatData
from chat_engine.data_models.chat_data_type import ChatDataType
from chat_engine.data_models.chat_signal import ChatSignal, SignalFilterRule
from chat_engine.data_models.chat_signal_type import ChatSignalSourceType, ChatSignalType
from chat_engine.data_models.chat_stream import ChatStreamIdentity
from handlers.vad.silerovad import vad_handler_silero as _upstream_vad
from loguru import logger

from da_bridge.playback_correlation import WEBEX_DUPLEX_STATE
from da_bridge.turn_commit import CONFIRMED, MERGED, turn_gate

_EMPTY_ASR_EVENT = "asr_empty_result"
_UPSTREAM_ROOT = os.path.dirname(os.path.abspath(_upstream_vad.__file__))
_QUIET_MARGIN_DB = 10.0
_QUIET_LOG_INTERVAL_S = 1.0
_MIC_LOG_INTERVAL_S = 5.0
_STALL_DUMP_S = float(os.environ.get("DA_VAD_STALL_DUMP_S") or 0)
# Speech after the end of an utterance (samples) that rules out confirming it early: a single loud clip may be a
# breath or a click, upstream merges at start_delay (2048).
_RESUMED_SAMPLES = 1024
_stall_file = None


def _webex_duplex(context: _upstream_vad.HumanAudioVADContext) -> bool:
    return getattr(getattr(context, "shared_states", None), WEBEX_DUPLEX_STATE, False) is True


def _resolve_turn(context: _upstream_vad.HumanAudioVADContext, verdict: str) -> None:
    """Tells ASR whether the utterance that entered POST_END was complete (see da_bridge.turn_commit)."""
    key = getattr(context, "da_turn_key", None)
    gate = getattr(context, "da_turn_gate", None)
    context.da_turn_key = None
    if gate is not None and key is not None:
        gate.resolve(key, verdict)
        logger.info(f"VAD turn {key}: {verdict}")


def _arm_stall_dump() -> None:
    """faulthandler's watchdog runs without the GIL, so it can show what holds the VAD thread or the GIL."""
    global _stall_file
    if not _STALL_DUMP_S:
        return
    if _stall_file is None:
        _stall_file = open(f"/tmp/da-vad-stall-{os.getpid()}.log", "a", buffering=1)
    faulthandler.dump_traceback_later(_STALL_DUMP_S, repeat=False, file=_stall_file)


@dataclass
class _MicStats:
    """Microphone input reaching VAD in one log interval: tells "nothing sent" from "silence" from "not speech"."""

    since: float
    samples: int = 0
    heard_samples: int = 0
    peak: float = 0.0
    max_prob: float = 0.0


class HandlerAudioVADASRRecovery(_upstream_vad.HandlerAudioVAD):
    # OAC sets handler_root to the directory of the module defining the handler class; upstream load()
    # resolves silero_vad.onnx from it, so keep pointing at the upstream handler directory.
    @property
    def handler_root(self) -> str:
        return _UPSTREAM_ROOT

    @handler_root.setter
    def handler_root(self, _value: Optional[str]) -> None:
        pass

    def load(self, engine_config, handler_config=None) -> None:
        super().load(engine_config, handler_config)
        # Each session's VAD thread runs the AGC warm-up before reading any microphone audio. Its first librosa
        # mel-spectrogram call JIT-compiles numba code; during the first session after a restart (Ditto, encoder
        # and TTS threads starting at once) that held the microphone for ~8 s. Compile it while loading instead.
        started = time.monotonic()
        agc = _upstream_vad.create_mel_agc(sample_rate=16000, n_mels=80, n_fft=1024, hop_length=256)
        agc.warmup()
        agc.update_gain(np.zeros(1024, np.float32))
        logger.info(f"VAD: AGC warmed up in {(time.monotonic() - started) * 1000:.0f} ms")

    def warmup_context(self, session_context: SessionContext, handler_context: HandlerContext) -> None:
        started = time.monotonic()
        super().warmup_context(session_context, handler_context)
        logger.info(f"VAD: session warm-up took {(time.monotonic() - started) * 1000:.0f} ms before reading audio")

    def create_context(self, session_context: SessionContext, handler_config=None) -> HandlerContext:
        context = cast(_upstream_vad.HumanAudioVADContext, super().create_context(session_context, handler_config))
        context.da_active_playback_streams: dict[str, ChatStreamIdentity] = {}
        context.da_quiet_logged_at = 0.0
        context.da_mic = _MicStats(time.monotonic())
        context.da_turn_gate = turn_gate(getattr(session_context, "shared_states", None))
        context.da_turn_key = None
        start = context._update_status_on_pre_start
        speaking = context._update_status_on_start
        resume = context._update_status_on_post_end

        def update_status_on_pre_start(clip: np.ndarray, timestamp: Optional[int] = None):
            audio, extra = start(clip, timestamp)
            if extra.get("human_speech_start") and _webex_duplex(context):
                # Send the same interrupt handled by OAC's normal stream-cancellation path. This transition
                # only fires once, after VAD confirms a new utterance and before its HUMAN_AUDIO stream opens.
                for stream in tuple(context.da_active_playback_streams.values()):
                    context.emit_signal(ChatSignal(type=ChatSignalType.INTERRUPT,
                                                   source_type=ChatSignalSourceType.HANDLER, related_stream=stream,
                                                   signal_data={"reason": "webex_speech_start"}))
            return audio, extra

        def update_status_on_start(clip: np.ndarray, timestamp: Optional[int] = None):
            audio, extra = speaking(clip, timestamp)
            if extra.get("entering_post_end"):
                # Upstream records the same stream as previous_stream_id right after this returns, but clears it
                # before reporting the verdict; keep the key that ASR will wait on.
                streamer = context.data_submitter.get_streamer(ChatDataType.HUMAN_AUDIO) \
                    if context.data_submitter is not None else None
                stream = streamer.current_stream if streamer is not None else None
                context.da_turn_key = stream.identity.stream_key_str if stream is not None else None
            return audio, extra

        def update_status_on_post_end(clip: np.ndarray, timestamp: Optional[int] = None):
            gate, key = context.da_turn_gate, context.da_turn_key
            if gate is not None and gate.take_early(key):
                # ASR already submitted this utterance as complete: end the window on this clip (upstream's timeout
                # path), so speech that follows starts a new turn instead of merging into an answered one.
                context.post_end_counter = max(context.post_end_counter,
                                               context.config.post_end_monitor_samples - context.clip_size)
                context.post_end_speech_counter = 0
                logger.info(f"VAD turn {key}: complete, monitoring window ended early")
            audio, extra = resume(clip, timestamp)
            if gate is not None and context.post_end_speech_counter >= _RESUMED_SAMPLES:
                gate.note_resumed(key)
            if extra.get("reconnect_triggered"):
                # Upstream resumes the turn with the silence counter still past end_delay when the resumed speech was
                # caught by the energy check rather than the model, ending it again on the next clip.
                context.silence_length = 0
                _resolve_turn(context, MERGED)
            elif extra.get("post_end_timeout") or extra.get("new_speech_no_reconnect"):
                _resolve_turn(context, CONFIRMED)
            return audio, extra

        context._update_status_on_pre_start = update_status_on_pre_start
        context._update_status_on_start = update_status_on_start
        context._update_status_on_post_end = update_status_on_post_end
        return context

    def handle(self, context: HandlerContext, inputs: ChatData, output_definitions) -> None:
        if inputs.type == ChatDataType.MIC_AUDIO:
            _arm_stall_dump()
            vad_context = cast(_upstream_vad.HumanAudioVADContext, context)
            if _webex_duplex(vad_context):
                # Upstream also closes the input gate at the end of every utterance.
                vad_context.input_enabled = True
            self._count_mic(vad_context, inputs)
        super().handle(context, inputs, output_definitions)

    def destroy_context(self, context: HandlerContext) -> None:
        if _STALL_DUMP_S:
            faulthandler.cancel_dump_traceback_later()
        # Release an ASR result still waiting for this session's last utterance.
        _resolve_turn(cast(_upstream_vad.HumanAudioVADContext, context), CONFIRMED)
        super().destroy_context(context)

    @staticmethod
    def _count_mic(context: _upstream_vad.HumanAudioVADContext, inputs: ChatData) -> None:
        stats: _MicStats = context.da_mic
        audio = inputs.data.get_main_data()
        if audio is not None and audio.size:
            samples = np.asarray(audio, dtype=np.float32).reshape(-1)
            if audio.dtype != np.float32:
                samples = samples / 32767
            stats.samples += samples.size
            if context.input_enabled or context.speaking_status == _upstream_vad.SpeakingStatus.POST_END:
                stats.heard_samples += samples.size
            stats.peak = max(stats.peak, float(np.abs(samples).max()))
        now = time.monotonic()
        if now - stats.since >= _MIC_LOG_INTERVAL_S:
            peak_db = 20 * np.log10(stats.peak) if stats.peak > 0 else -120.0
            logger.info(f"VAD mic: {stats.samples} samples in {now - stats.since:.1f}s "
                        f"({stats.heard_samples} while listening), peak {peak_db:.1f} dBFS, "
                        f"max speech prob {stats.max_prob:.2f}")
            context.da_mic = _MicStats(now)

    def _inference(self, context: _upstream_vad.HumanAudioVADContext, clip: np.ndarray, sr: int = 16000):
        prob = super()._inference(context, clip, sr)
        stats: _MicStats | None = getattr(context, "da_mic", None)
        if stats is not None:
            stats.max_prob = max(stats.max_prob, float(prob))
        # Upstream zeroes the probability of clips under volume_threshold while idle; log voice-like clips near or
        # under that gate (upstream stores the clip's level in current_db first) to diagnose missed turns.
        if (context.speaking_status == _upstream_vad.SpeakingStatus.END
                and prob > context.config.speaking_threshold
                and context.current_db < context.config.volume_threshold + _QUIET_MARGIN_DB):
            now = time.monotonic()
            if now - context.da_quiet_logged_at >= _QUIET_LOG_INTERVAL_S:
                context.da_quiet_logged_at = now
                gated = context.current_db < context.config.volume_threshold
                logger.info(f"VAD quiet voice-like audio: {context.current_db:.1f} dB, prob {float(prob):.2f}, "
                            f"gate {context.config.volume_threshold:.0f} dB ({'ignored' if gated else 'accepted'})")
        return prob

    def get_handler_detail(self, session_context: SessionContext, context: HandlerContext) -> HandlerDetail:
        detail = super().get_handler_detail(session_context, context)
        detail.signal_filters = [
            *(detail.signal_filters or []),
            SignalFilterRule(
                ChatSignalType.ENVIRONMENT_EVENT,
                ChatSignalSourceType.HANDLER,
                ChatDataType.HUMAN_AUDIO,
            ),
        ]
        return detail

    def on_signal(self, context: HandlerContext, signal: ChatSignal) -> None:
        vad_context = cast(_upstream_vad.HumanAudioVADContext, context)
        stream = signal.related_stream

        if stream is not None and stream.data_type == ChatDataType.CLIENT_PLAYBACK:
            active_streams: dict[str, ChatStreamIdentity] = vad_context.da_active_playback_streams
            stream_key = stream.stream_key_str
            if stream_key is not None:
                if signal.type == ChatSignalType.STREAM_BEGIN:
                    active_streams[stream_key] = stream
                elif signal.type in (ChatSignalType.STREAM_END, ChatSignalType.STREAM_CANCEL):
                    active_streams.pop(stream_key, None)
            if _webex_duplex(vad_context):
                vad_context.input_enabled = True
                return  # Skip the upstream playback-driven input gate for an isolated Webex route.

        if (
            signal.type == ChatSignalType.ENVIRONMENT_EVENT
            and signal.source_type == ChatSignalSourceType.HANDLER
            and stream is not None
            and stream.data_type == ChatDataType.HUMAN_AUDIO
            and signal.signal_data is not None
            and signal.signal_data.get("event") == _EMPTY_ASR_EVENT
        ):
            current_stream: ChatStreamIdentity | None = vad_context.current_stream_id
            is_current_stream = (
                current_stream is not None
                and current_stream.key is not None
                and current_stream.key == stream.key
            )
            can_reenable = (
                is_current_stream
                and not vad_context.da_active_playback_streams
            )
            if can_reenable and not vad_context.input_enabled:
                vad_context.input_enabled = True
                logger.info(f"VAD input re-enabled after empty ASR result for {stream.stream_key_str}")

        super().on_signal(context, signal)
