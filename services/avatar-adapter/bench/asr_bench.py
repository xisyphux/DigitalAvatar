"""Transcribe a speech corpus with candidate ASR models, for comparing them on the same clips.

The corpus is made on a Mac by the Webex bridge (webex-apps tools/digital-avatar-bridge):
    python -m da_webex_bridge.asr_corpus make DIR          # manifest.jsonl + 16 kHz WAVs
Copy it here, run one engine per process (each needs its own packages, see ENGINES), then score on the Mac:
    python asr_bench.py --corpus DIR --engine qwen3-asr-0.6b [--model LOCAL_DIR] --out DIR/results-qwen3-asr-0.6b.jsonl
    python -m da_webex_bridge.asr_corpus score DIR DIR/results-*.jsonl

Writes one JSON line per clip: {"id", "engine", "text", "ms"}. "ms" is the warm transcription time of that clip
(after one warm-up clip), measured with CUDA synchronized, i.e. what a non-streaming ASR adds after the VAD
declares the end of speech.
"""

from __future__ import annotations

import argparse
import json
import re
import time
import wave
from pathlib import Path
from typing import Any

import numpy as np

SAMPLE_RATE = 16000


def load_wav(path: Path) -> np.ndarray:
    with wave.open(str(path)) as w:
        if w.getframerate() != SAMPLE_RATE or w.getnchannels() != 1 or w.getsampwidth() != 2:
            raise ValueError(f"{path}: expected 16 kHz mono 16-bit")
        return np.frombuffer(w.readframes(w.getnframes()), "<i2").astype(np.float32) / 32768.0


class Engine:
    name = ""
    default_model = ""  # hub id; --model overrides it, e.g. with a ModelScope download

    def __init__(self, model: str | None = None, context: str = "") -> None:
        self.source = model or self.default_model
        self.context = context  # hotwords / domain text, for engines that take a prompt

    def load(self, device: str) -> None:
        raise NotImplementedError

    def transcribe(self, audio: np.ndarray) -> str:
        raise NotImplementedError


class SenseVoice(Engine):
    """Baseline: FunASR SenseVoice-Small as deployed (language auto, ITN)."""

    name = "sensevoice-small"
    default_model = "iic/SenseVoiceSmall"  # the deployed copy: third_party/OpenAvatarChat/models/iic/SenseVoiceSmall
    pad_s = 0.0

    def load(self, device: str) -> None:
        from funasr import AutoModel

        self.model = AutoModel(model=self.source, device=device, disable_update=True, log_level="ERROR")

    def transcribe(self, audio: np.ndarray) -> str:
        if self.pad_s:
            audio = np.concatenate([audio, np.zeros(int(self.pad_s * SAMPLE_RATE), np.float32)])
        result = self.model.generate(input=audio, language="auto", use_itn=True, disable_pbar=True)
        return re.sub(r"<\|[^|>]*\|>", "", result[0]["text"]) if result else ""


class SenseVoicePadded(SenseVoice):
    """Checks whether trailing silence makes SenseVoice keep the last words."""

    name = "sensevoice-small-pad1s"
    pad_s = 1.0


class FunAsrNano(Engine):
    name = "fun-asr-nano-2512"
    default_model = "FunAudioLLM/Fun-ASR-Nano-2512"

    def load(self, device: str) -> None:
        import os

        from funasr import AutoModel

        # FUNASR_NANO_CODE: model.py of a github.com/FunAudioLLM/Fun-ASR checkout (funasr's built-in class differs)
        self.model = AutoModel(model=self.source, trust_remote_code=True, device=device, disable_update=True,
                               remote_code=os.environ.get("FUNASR_NANO_CODE", "./model.py"), log_level="ERROR")

    def transcribe(self, audio: np.ndarray) -> str:
        import torch

        # its model.py takes a path or a tensor; a numpy array silently becomes None
        result = self.model.generate(input=[torch.from_numpy(audio)], cache={}, batch_size=1, itn=True,
                                     disable_pbar=True,
                                     llm_kwargs={"do_sample": False})
        return result[0]["text"] if result else ""


class Qwen3Asr(Engine):
    def load(self, device: str) -> None:
        import torch
        from qwen_asr import Qwen3ASRModel

        self.model = Qwen3ASRModel.from_pretrained(self.source, dtype=torch.bfloat16, device_map=device,
                                                   max_inference_batch_size=1, max_new_tokens=256)

    def transcribe(self, audio: np.ndarray) -> str:
        return self.model.transcribe(audio=(audio, SAMPLE_RATE), context=self.context, language=None)[0].text


class Qwen3Asr06(Qwen3Asr):
    name = "qwen3-asr-0.6b"
    default_model = "Qwen/Qwen3-ASR-0.6B"


class Qwen3Asr17(Qwen3Asr):
    name = "qwen3-asr-1.7b"
    default_model = "Qwen/Qwen3-ASR-1.7B"


class FireRedAed(Engine):
    """FireRedASR2-AED; --model is the downloaded model directory, FireRedASR2S on PYTHONPATH."""

    name = "fireredasr2-aed"

    def load(self, device: str) -> None:
        import tempfile

        from fireredasr2s.fireredasr2 import FireRedAsr2, FireRedAsr2Config

        config = FireRedAsr2Config(use_gpu=device.startswith("cuda"), use_half=False, beam_size=3, nbest=1,
                                   decode_max_len=0, softmax_smoothing=1.25, aed_length_penalty=0.6,
                                   eos_penalty=1.0, return_timestamp=False)
        self.model = FireRedAsr2.from_pretrained("aed", self.source, config)
        self.tmp = Path(tempfile.mkdtemp())

    def transcribe(self, audio: np.ndarray) -> str:
        path = self.tmp / "clip.wav"  # its API takes file paths
        with wave.open(str(path), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(SAMPLE_RATE)
            w.writeframes((np.clip(audio, -1, 1) * 32767).astype("<i2").tobytes())
        result = self.model.transcribe(["clip"], [str(path)])
        return result[0]["text"] if result else ""


class WhisperTurbo(Engine):
    name = "whisper-large-v3-turbo"
    default_model = "openai/whisper-large-v3-turbo"

    def load(self, device: str) -> None:
        import torch
        from transformers import pipeline

        self.pipe = pipeline("automatic-speech-recognition", model=self.source, torch_dtype=torch.float16,
                             device=device)

    def transcribe(self, audio: np.ndarray) -> str:
        result = self.pipe({"raw": audio, "sampling_rate": SAMPLE_RATE}, generate_kwargs={"task": "transcribe"})
        return str(result["text"])


ENGINES: dict[str, type[Engine]] = {e.name: e for e in (SenseVoice, SenseVoicePadded, FunAsrNano, Qwen3Asr06,
                                                         Qwen3Asr17, FireRedAed, WhisperTurbo)}


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--corpus", type=Path, required=True)
    p.add_argument("--engine", choices=sorted(ENGINES), required=True)
    p.add_argument("--model", help="model directory or hub id instead of the engine's default")
    p.add_argument("--context", default="", help="domain words for engines that take a prompt (Qwen3-ASR)")
    p.add_argument("--name", help="engine name in the results (default: --engine)")
    p.add_argument("--device", default="cuda:0")
    p.add_argument("--out", type=Path, required=True)
    args = p.parse_args()
    manifest = (args.corpus / "manifest.jsonl").read_text().splitlines()
    items: list[dict[str, Any]] = [json.loads(line) for line in manifest]
    engine = ENGINES[args.engine](args.model, args.context)
    engine.name = args.name or engine.name
    started = time.perf_counter()
    engine.load(args.device)
    print(f"{engine.name}: loaded in {time.perf_counter() - started:.1f} s", flush=True)

    import torch

    def timed(audio: np.ndarray) -> tuple[str, float]:
        torch.cuda.synchronize()
        t = time.perf_counter()
        text = engine.transcribe(audio)
        torch.cuda.synchronize()
        return text, (time.perf_counter() - t) * 1000

    timed(load_wav(args.corpus / items[0]["wav"]))  # warm-up
    with args.out.open("w", encoding="utf-8") as out:
        for item in items:
            text, ms = timed(load_wav(args.corpus / item["wav"]))
            out.write(json.dumps({"id": item["id"], "engine": engine.name, "text": text.strip(), "ms": round(ms, 1)},
                                 ensure_ascii=False) + "\n")
    print(f"{engine.name}: {len(items)} clips -> {args.out}; peak GPU memory "
          f"{torch.cuda.max_memory_allocated() / 2**30:.1f} GiB", flush=True)


if __name__ == "__main__":
    main()
