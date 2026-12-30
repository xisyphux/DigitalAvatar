"""SenseVoice ASR with empty-result signalling, noise filtering, a VAD turn gate and an optional second pass.

With ``speech_url`` set, utterances SenseVoice hears as speech are transcribed again by the speech service
(services/speech, e.g. Qwen3-ASR), whose text replaces SenseVoice's: SenseVoice-Small drops the last words of short
English questions and mistakes short Chinese ones for English. SenseVoice still decides what is noise, and its
own text is used whenever the service fails, or when the two differ and the orchestrator's transcript judge finds
SenseVoice's the more likely one (the second pass once turned "今天周几？" into "今天周记。").
"""

import os
import re
import time
import unicodedata
from typing import Dict, Optional, cast

import numpy as np
from chat_engine.common.handler_base import HandlerDataInfo
from chat_engine.contexts.handler_context import HandlerContext
from chat_engine.data_models.chat_data.chat_data_model import ChatData
from chat_engine.data_models.chat_data_type import ChatDataType
from chat_engine.data_models.chat_signal import ChatSignal
from chat_engine.data_models.chat_signal_type import ChatSignalSourceType, ChatSignalType
from chat_engine.data_models.runtime_data.data_bundle import DataBundle
from engine_utils.general_slicer import slice_data
from handlers.asr.sensevoice import asr_handler_sensevoice as _upstream_asr
from loguru import logger
from pydantic import Field

from da_bridge.speech_client import SpeechClient, SpeechServiceError
from da_bridge.turn_commit import MERGED, TIMEOUT, turn_gate
from da_bridge.turn_judge import TranscriptJudgeClient, TurnJudgeClient

_EMPTY_ASR_EVENT = "asr_empty_result"
_TAG = re.compile(r"<\|(.*?)\|>")
# SenseVoice tags each result <|language|><|emotion|><|event|><|itn|>; events other than Speech are noise.
_SPEECH_EVENT = "Speech"
_INTERJECTIONS = frozenset("嗯啊呃哦额唉诶喔噢哈呀嘿哼")
# A lone English filler or article: SenseVoice turns a click or breath into "The." while tagging it as Speech.
_EN_FILLERS = frozenset({"the", "a", "an", "uh", "um", "umm", "hmm", "mm", "ah", "oh", "eh", "er"})
_PUNCTUATION = re.compile(r"[\s，。！？、,.!?…~]+")
_NOT_COMPARED = re.compile(r"[\W_]+")


class ASREmptySignalConfig(_upstream_asr.ASRConfig):
    language: str = Field(default="auto", description="SenseVoice language: auto, or zh, yue, en, ja, ko.")
    use_itn: bool = Field(default=True, description="Punctuation and digits in the transcript.")
    drop_non_speech: bool = Field(
        default=True, description="Treat no-speech, non-Speech events and lone interjections as empty results.")
    turn_commit_timeout_s: float = Field(
        default=0.0, ge=0.0,
        description="Submit a transcript only after VAD confirms its utterance ended (it may still merge it with "
                    "speech that follows); waits at most this long. 0 = submit at once like upstream.")
    speech_url: str = Field(default="", description="Speech service for a second ASR pass; empty = SenseVoice only.")
    speech_token_env: str = Field(default="DA_INTERNAL_LLM_KEY", description="Env var holding the service token.")
    speech_timeout_s: float = Field(default=3.0, gt=0, description="Second pass timeout; SenseVoice text after it.")
    transcript_judge_url: str = Field(
        default="", description="Orchestrator transcript judge (POST /llm/v1/pick-transcript), asked when the two "
                                "passes differ. Empty: the second pass always wins.")
    transcript_judge_threshold: float = Field(
        default=0.6, gt=0, le=1, description="Probability from which SenseVoice's text replaces the second pass.")
    turn_judge_url: str = Field(
        default="", description="Orchestrator turn judge (POST /llm/v1/turn-complete); a transcript it rates complete "
                                "is submitted without waiting for the VAD's monitoring window. Empty disables it.")
    turn_judge_threshold: float = Field(default=0.85, gt=0, le=1, description="Probability that counts as complete.")
    turn_judge_timeout_s: float = Field(default=0.5, gt=0, description="Judges' answers after this are ignored.")


def is_noise(raw: str, text: str) -> bool:
    """A transcript that should not reach the LLM: coughs, clicks or a lone filler sound."""
    tags = _TAG.findall(raw)
    if (tags and tags[0] == "nospeech") or (len(tags) >= 3 and tags[2] != _SPEECH_EVENT):
        return True
    words = _PUNCTUATION.sub("", text)
    if words.lower() in _EN_FILLERS:
        return True
    return len(words) <= 2 and all(char in _INTERJECTIONS for char in words)


def same_words(a: str, b: str) -> bool:
    return _comparable(a) == _comparable(b)


def _comparable(text: str) -> str:
    return _NOT_COMPARED.sub("", unicodedata.normalize("NFKC", text).lower())


class HandlerASREmptySignal(_upstream_asr.HandlerASR):
    def __init__(self) -> None:
        super().__init__()
        self.da_language = "auto"
        self.da_use_itn = True
        self.da_drop_non_speech = True
        self.da_turn_commit_timeout_s = 0.0
        self.da_speech: Optional[SpeechClient] = None
        self.da_judge: Optional[TurnJudgeClient] = None
        self.da_judge_threshold = 0.85
        self.da_transcript_judge: Optional[TranscriptJudgeClient] = None
        self.da_transcript_threshold = 0.6

    def get_handler_info(self):
        info = super().get_handler_info()
        info.config_model = ASREmptySignalConfig
        return info

    def load(self, engine_config, handler_config=None):
        super().load(engine_config, handler_config)
        self.da_language = getattr(handler_config, "language", self.da_language)
        self.da_use_itn = getattr(handler_config, "use_itn", self.da_use_itn)
        self.da_drop_non_speech = getattr(handler_config, "drop_non_speech", self.da_drop_non_speech)
        self.da_turn_commit_timeout_s = getattr(handler_config, "turn_commit_timeout_s", self.da_turn_commit_timeout_s)
        self.da_speech = SpeechClient.from_config(getattr(handler_config, "speech_url", ""),
                                                  getattr(handler_config, "speech_token_env", "DA_INTERNAL_LLM_KEY"),
                                                  getattr(handler_config, "speech_timeout_s", 3.0))
        if self.da_speech is not None:
            logger.info(f"ASR second pass: {self.da_speech.url}")
        self.da_judge = TurnJudgeClient.from_config(getattr(handler_config, "turn_judge_url", ""),
                                                    getattr(handler_config, "speech_token_env", "DA_INTERNAL_LLM_KEY"),
                                                    getattr(handler_config, "turn_judge_timeout_s", 0.5))
        self.da_judge_threshold = getattr(handler_config, "turn_judge_threshold", self.da_judge_threshold)
        if self.da_judge is not None:
            logger.info(f"ASR turn judge: {self.da_judge.url} (threshold {self.da_judge_threshold})")
        self.da_transcript_judge = TranscriptJudgeClient.from_config(
            getattr(handler_config, "transcript_judge_url", ""),
            getattr(handler_config, "speech_token_env", "DA_INTERNAL_LLM_KEY"),
            getattr(handler_config, "turn_judge_timeout_s", 0.5))
        self.da_transcript_threshold = getattr(handler_config, "transcript_judge_threshold",
                                               self.da_transcript_threshold)
        if self.da_transcript_judge is not None:
            logger.info(f"ASR transcript judge: {self.da_transcript_judge.url} "
                        f"(threshold {self.da_transcript_threshold})")

    def create_context(self, session_context, handler_config=None):
        context = cast(_upstream_asr.ASRContext, super().create_context(session_context, handler_config))
        context.da_turn_gate = turn_gate(getattr(session_context, "shared_states", None))
        # Upstream records every utterance to dump_talk_audio.pcm; user audio must not be kept on disk.
        dump = context.audio_dump_file
        if dump is not None:
            context.audio_dump_file = None
            dump.close()
            try:
                os.remove(dump.name)
            except OSError:
                pass
        return context

    def handle(
        self,
        context: HandlerContext,
        inputs: ChatData,
        output_definitions: Dict[ChatDataType, HandlerDataInfo],
    ) -> None:
        if inputs.type != ChatDataType.HUMAN_AUDIO:
            return

        output_definition = output_definitions.get(ChatDataType.HUMAN_TEXT).definition
        asr_context = cast(_upstream_asr.ASRContext, context)
        audio = inputs.data.get_main_data()
        if audio is not None:
            audio = audio.squeeze()
            logger.info("audio in")
            for audio_segment in slice_data(asr_context.audio_slice_context, audio):
                if audio_segment is None or audio_segment.shape[0] == 0:
                    continue
                asr_context.output_audios.append(audio_segment)

        if not inputs.is_last_data:
            return

        remainder_audio = asr_context.audio_slice_context.flush()
        if remainder_audio is not None and remainder_audio.shape[0] < asr_context.audio_slice_context.slice_size:
            remainder_audio = np.concatenate(
                [
                    remainder_audio,
                    np.zeros(
                        shape=(asr_context.audio_slice_context.slice_size - remainder_audio.shape[0],)
                    ),
                ]
            )
            asr_context.output_audios.append(remainder_audio)
        output_audio = np.concatenate(asr_context.output_audios)
        if asr_context.audio_dump_file is not None:
            logger.info("dump audio")
            asr_context.audio_dump_file.write(output_audio.tobytes())

        result = self.model.generate(input=output_audio, batch_size_s=10, language=self.da_language,
                                     use_itn=self.da_use_itn)
        logger.info(result)
        asr_context.output_audios.clear()
        raw = result[0]["text"]
        output_text = _TAG.sub("", raw).strip()
        if output_text and self.da_drop_non_speech and is_noise(raw, output_text):
            logger.info(f"SenseVoice result treated as noise: {raw}")
            output_text = ""
        if output_text and self.da_speech is not None:
            output_text = self._second_pass(output_audio, raw, output_text)
        if not output_text:
            logger.info("SenseVoice returned no text; notifying VAD")
            if inputs.stream_id is not None:
                asr_context.emit_signal(
                    ChatSignal(
                        type=ChatSignalType.ENVIRONMENT_EVENT,
                        source_type=ChatSignalSourceType.HANDLER,
                        related_stream=inputs.stream_id,
                        signal_data={"event": _EMPTY_ASR_EVENT},
                    )
                )
            return

        if not self._turn_is_final(asr_context, inputs, output_text):
            return
        output = DataBundle(output_definition)
        output.set_main_data(output_text)
        asr_context.submit_data(output, finish_stream=True)

    def _second_pass(self, audio: np.ndarray, raw: str, sensevoice_text: str) -> str:
        started = time.monotonic()
        try:
            text = self.da_speech.transcribe(audio)
        except (SpeechServiceError, KeyError, ValueError) as exc:
            logger.warning(f"ASR second pass failed ({exc}); using SenseVoice: {sensevoice_text}")
            return sensevoice_text
        logger.info(f"ASR second pass in {(time.monotonic() - started) * 1000:.0f} ms: {text!r} "
                    f"(SenseVoice: {sensevoice_text!r})")
        if text and self.da_drop_non_speech and is_noise(raw, text):
            logger.info(f"ASR second pass result treated as noise: {text}")
            return ""
        return self._likelier(sensevoice_text, text)

    def _likelier(self, sensevoice_text: str, text: str) -> str:
        if self.da_transcript_judge is None or not text or same_words(sensevoice_text, text):
            return text
        probability = self.da_transcript_judge.first_probability(sensevoice_text, text)
        if probability is None or probability < self.da_transcript_threshold:
            return text
        logger.info(f"ASR: keeping SenseVoice's transcript {sensevoice_text!r}")
        return sensevoice_text

    def _turn_is_final(self, context, inputs: ChatData, text: str) -> bool:
        """Waits for VAD's verdict on this utterance; False when it is being resent merged with what followed."""
        gate = getattr(context, "da_turn_gate", None)
        if self.da_turn_commit_timeout_s <= 0 or gate is None or inputs.stream_id is None:
            return True
        key = inputs.stream_id.stream_key_str
        if self.da_judge is not None:
            probability = self.da_judge.complete_probability(text)
            if probability is not None and probability >= self.da_judge_threshold and gate.confirm_early(key):
                logger.info(f"Turn complete ({probability:.2f}), not waiting for the pause to pass: {text}")
        verdict = gate.wait(key, self.da_turn_commit_timeout_s)
        if verdict == MERGED:
            logger.info(f"ASR result superseded by the continuing utterance, not submitted: {text}")
            return False
        if verdict == TIMEOUT:
            logger.warning(f"No VAD verdict within {self.da_turn_commit_timeout_s:.1f}s; submitting: {text}")
        return True
