"""Model backends. Each is imported lazily so the image only needs the packages of the configured engines.

ASR engines take 16 kHz mono float32 and return text. TTS engines clone a voice from a reference sample
(``add_voice``) and stream float32 mono audio at ``sample_rate`` for a text in that voice.
"""

from __future__ import annotations

import logging
import os
import re
import sys
import tempfile
import time
from collections.abc import Generator, Iterator
from typing import Any, ClassVar, Protocol

import numpy as np

from .audio import ASR_RATE, wav_bytes

logger = logging.getLogger("da_speech")
WARM_UP_VOICE = "warm-up"  # a synthetic tone used once at start-up; whatever it says is thrown away
_CJK = re.compile(r"[\u3400-\u9fff]")


def text_language(text: str) -> str:
    return "zh" if _CJK.search(text) else "en"


def speech_budget_s(text: str) -> float:
    """Generous upper bound on how long ``text`` takes to say; sampled TTS occasionally rambles past the text."""
    cjk = len(_CJK.findall(text))
    return 2.0 + 0.35 * cjk + 0.1 * (len(text) - cjk)


class AsrEngine(Protocol):
    name: str

    def transcribe(self, audio: np.ndarray) -> str: ...


class TtsEngine(Protocol):
    name: str
    sample_rate: int

    def add_voice(self, voice_id: str, audio: np.ndarray, rate: int, text: str) -> None: ...

    def drop_voice(self, voice_id: str) -> None: ...

    def stream(self, voice_id: str, text: str, language: str | None) -> Iterator[np.ndarray]: ...


class Qwen3Asr:
    """Qwen3-ASR (0.6B / 1.7B) through the qwen-asr package, language detected per utterance.

    ``context`` is free text the model is primed with: names and product words it should spell right ("Webex, 席海东").
    """

    name = "qwen3-asr"

    def __init__(self, model: str, device: str, context: str = "") -> None:
        self.context = context
        import torch
        from qwen_asr import Qwen3ASRModel

        self.model = Qwen3ASRModel.from_pretrained(model, dtype=torch.bfloat16, device_map=device,
                                                   max_inference_batch_size=1, max_new_tokens=256)

    def transcribe(self, audio: np.ndarray) -> str:
        result = self.model.transcribe(audio=(audio, ASR_RATE), context=self.context, language=None)
        return str(result[0].text).strip()


def _soundfile_load_wav(wav, target_sr, min_sr=16000):
    """cosyvoice.utils.file_utils.load_wav without torchaudio.load, which needs torchcodec + FFmpeg since 2.9."""
    import soundfile
    import torch
    import torchaudio

    audio, rate = soundfile.read(wav, dtype="float32", always_2d=True)
    speech = torch.from_numpy(audio.mean(axis=1)).unsqueeze(0)
    if rate != target_sr:
        assert rate >= min_sr, f"wav sample rate {rate} must be at least {min_sr}"
        speech = torchaudio.functional.resample(speech, rate, target_sr)
    return speech


def _forward_one_step(self: Any, xs: Any, masks: Any, cache: Any = None) -> tuple[Any, Any]:
    """cosyvoice.llm.llm.Qwen2Encoder.forward_one_step without its attention mask.

    CosyVoice decodes one unpadded sequence, so the mask is redundant, but it passes a one-token mask on every decode
    step: transformers < 4.53 ignored it, newer releases apply it literally and the new token no longer sees the
    prompt (the model then babbles for 16 s or stops at once). Without the mask the output matches 4.51 exactly.
    """
    outs = self.model(inputs_embeds=xs, output_hidden_states=True, return_dict=True, use_cache=True,
                      past_key_values=cache)
    return outs.hidden_states[-1], outs.past_key_values


# Requests (CosyVoice uuids) whose speech-token decoding should stop: the caller stopped listening.
_CANCELLED: set[str] = set()
_UPSTREAM_LLM_JOB: Any = None


def _llm_job(self: Any, text: Any, prompt_text: Any, llm_prompt_speech_token: Any, llm_embedding: Any,
             uuid: str) -> None:
    """CosyVoice2Model.llm_job at the pinned commit (non-streamed text), but it stops once ``uuid`` is cancelled.

    Upstream cannot stop: a sentence nobody listens to any more kept decoding on the GPU in a background thread,
    up to 20x its text length, next to the following request.
    """
    import torch

    if isinstance(text, Generator):
        _UPSTREAM_LLM_JOB(self, text, prompt_text, llm_prompt_speech_token, llm_embedding, uuid)
        return
    silent, max_silent = 0, 5
    try:
        with self.llm_context, torch.autocast("cuda", enabled=self.fp16 is True and not hasattr(self.llm, "vllm")):
            tokens = self.llm.inference(
                text=text.to(self.device), text_len=torch.tensor([text.shape[1]], dtype=torch.int32).to(self.device),
                prompt_text=prompt_text.to(self.device),
                prompt_text_len=torch.tensor([prompt_text.shape[1]], dtype=torch.int32).to(self.device),
                prompt_speech_token=llm_prompt_speech_token.to(self.device),
                prompt_speech_token_len=torch.tensor([llm_prompt_speech_token.shape[1]], dtype=torch.int32).to(
                    self.device),
                embedding=llm_embedding.to(self.device), uuid=uuid)
            for token in tokens:
                if uuid in _CANCELLED:
                    break
                if token in self.silent_tokens:
                    silent += 1
                    if silent > max_silent:
                        continue
                else:
                    silent = 0
                self.tts_speech_token_dict[uuid].append(token)
    finally:
        self.llm_end_dict[uuid] = True


def _abandon(model: Any, uuids: set[str], timeout_s: float = 5.0) -> None:
    """Stops the decoding threads of requests left unfinished and drops their per-request state.

    Upstream frees that state only after the last chunk, so every cut or interrupted sentence leaked it.
    """
    if not uuids:
        return
    _CANCELLED.update(uuids)
    deadline = time.monotonic() + timeout_s
    while any(model.llm_end_dict.get(u) is False for u in uuids) and time.monotonic() < deadline:
        time.sleep(0.005)
    with model.lock:
        for name in ("tts_speech_token_dict", "llm_end_dict", "hift_cache_dict", "mel_overlap_dict", "flow_cache_dict"):
            for u in uuids:
                getattr(model, name, {}).pop(u, None)
    _CANCELLED.difference_update(uuids)


class CosyVoice3:
    """Fun-CosyVoice3-0.5B: zero-shot cloning with streamed output.

    The CosyVoice source tree (third_party/CosyVoice, pinned in LOCK.json) is at DA_SPEECH_COSYVOICE_SRC.
    ``hop`` is the number of speech tokens (25 per second) in each streamed chunk: 15 starts speaking ~0.45 s after
    the request, upstream's 25 after ~0.6 s, with no measured loss in intelligibility or similarity.
    """

    name = "cosyvoice3"
    _PROMPT = "You are a helpful assistant.<|endofprompt|>"

    def __init__(self, model: str, device: str, hop: int = 15) -> None:
        source = os.environ.get("DA_SPEECH_COSYVOICE_SRC", "/opt/cosyvoice")
        self.hop = hop
        for path in (source, os.path.join(source, "third_party", "Matcha-TTS")):
            if path not in sys.path:
                sys.path.insert(0, path)
        import cosyvoice.cli.frontend
        import cosyvoice.cli.model
        import cosyvoice.llm.llm
        from cosyvoice.cli.cosyvoice import AutoModel

        global _UPSTREAM_LLM_JOB
        cosyvoice.cli.frontend.load_wav = _soundfile_load_wav
        cosyvoice.llm.llm.Qwen2Encoder.forward_one_step = _forward_one_step
        if _UPSTREAM_LLM_JOB is None:
            _UPSTREAM_LLM_JOB = cosyvoice.cli.model.CosyVoice3Model.llm_job
            cosyvoice.cli.model.CosyVoice3Model.llm_job = _llm_job
        self.tts: Any = AutoModel(model_dir=model)
        self.sample_rate = int(self.tts.sample_rate)

    def add_voice(self, voice_id: str, audio: np.ndarray, rate: int, text: str) -> None:
        # The frontend reads the prompt from a path several times, at 16 and 24 kHz.
        with tempfile.NamedTemporaryFile(suffix=".wav") as f:
            f.write(wav_bytes(audio, rate))
            f.flush()
            self.tts.add_zero_shot_spk(self._PROMPT + text, f.name, voice_id)

    def drop_voice(self, voice_id: str) -> None:
        self.tts.frontend.spk2info.pop(voice_id, None)

    def stream(self, voice_id: str, text: str, language: str | None) -> Iterator[np.ndarray]:
        # Upstream grows token_hop_len on the shared model after every chunk and never resets it: after a few
        # requests every sentence came back as a single chunk, i.e. no streaming. Requests are serialized.
        model = self.tts.model
        model.token_hop_len = self.hop
        budget = int(speech_budget_s(text) * self.sample_rate)
        produced, finished = 0, False
        before = set(model.tts_speech_token_dict)
        outputs = self.tts.inference_zero_shot(text, "", "", zero_shot_spk_id=voice_id, stream=True)
        try:
            for out in outputs:
                chunk = out["tts_speech"].squeeze(0).float().cpu().numpy()
                if produced + len(chunk) > budget:
                    logger.log(logging.DEBUG if voice_id == WARM_UP_VOICE else logging.WARNING,
                               f"tts: cut a {len(text)}-char sentence at {budget / self.sample_rate:.1f} s: {text!r}")
                    yield chunk[: max(0, budget - produced)]
                    break
                produced += len(chunk)
                yield chunk
            else:
                finished = True
        finally:
            outputs.close()
            if not finished:  # cut, interrupted (the caller closed us) or failed
                _abandon(model, set(model.tts_speech_token_dict) - before)


class Qwen3Tts:
    """Qwen3-TTS-12Hz Base voice cloning; qwen-tts returns whole utterances, so each call yields one piece."""

    name = "qwen3-tts"
    sample_rate = 24000
    _LANGUAGES: ClassVar[dict[str, str]] = {"zh": "Chinese", "en": "English"}

    def __init__(self, model: str, device: str) -> None:
        import torch
        from qwen_tts import Qwen3TTSModel

        self.tts = Qwen3TTSModel.from_pretrained(model, device_map=device, dtype=torch.bfloat16,
                                                 attn_implementation="sdpa")
        self.voices: dict[str, Any] = {}

    def add_voice(self, voice_id: str, audio: np.ndarray, rate: int, text: str) -> None:
        self.voices[voice_id] = self.tts.create_voice_clone_prompt(ref_audio=(audio, rate), ref_text=text)

    def drop_voice(self, voice_id: str) -> None:
        self.voices.pop(voice_id, None)

    def stream(self, voice_id: str, text: str, language: str | None) -> Iterator[np.ndarray]:
        lang = self._LANGUAGES[language or text_language(text)]
        wavs, rate = self.tts.generate_voice_clone(text=text, language=lang, voice_clone_prompt=self.voices[voice_id])
        self.sample_rate = int(rate)
        yield np.asarray(wavs[0], np.float32)


ASR_ENGINES: dict[str, type] = {"qwen3-asr": Qwen3Asr}
TTS_ENGINES: dict[str, type] = {"cosyvoice3": CosyVoice3, "qwen3-tts": Qwen3Tts}
