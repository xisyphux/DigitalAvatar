"""Run the speech service: ``python -m da_speech``.

Environment:
    DA_SPEECH_TOKEN     bearer token the callers send (required)
    DA_SPEECH_ASR       <engine>:<model dir>, e.g. qwen3-asr:/models/Qwen3-ASR-0.6B; empty disables ASR
    DA_SPEECH_ASR_CONTEXT  words the ASR should get right, e.g. "Webex, 席海东, Haidong" (names, products)
    DA_SPEECH_TTS       <engine>:<model dir>, e.g. cosyvoice3:/models/Fun-CosyVoice3-0.5B-2512; empty disables TTS
    DA_SPEECH_TTS_HOP   cosyvoice3: speech tokens per streamed chunk (15)
    DA_SPEECH_COSYVOICE_SRC  cosyvoice3: CosyVoice source tree (/opt/cosyvoice in the image)
    DA_SPEECH_DEVICE    torch device (cuda:0)
    DA_SPEECH_HOST / DA_SPEECH_PORT   listen address (127.0.0.1:8291)
    DA_SPEECH_VOICES    cloned voices kept in memory (16)
"""

from __future__ import annotations

import logging
import os
import time

import numpy as np
import uvicorn

from .app import create_app
from .audio import ASR_RATE
from .engines import ASR_ENGINES, TTS_ENGINES, WARM_UP_VOICE

logger = logging.getLogger("da_speech")


def _load(spec: str, engines: dict[str, type], device: str, **options: object) -> object | None:
    if not spec.strip():
        return None
    name, _, model = spec.partition(":")
    if name not in engines or not model:
        raise SystemExit(f"bad engine spec {spec!r}; engines: {', '.join(engines)}")
    started = time.perf_counter()
    engine = engines[name](model, device, **options)
    logger.info(f"{name}: loaded {model} in {time.perf_counter() - started:.1f} s")
    return engine


def warm_up(asr: object | None, tts: object | None) -> None:
    """The first CUDA call of each model costs seconds; pay it before the first caller does."""
    rng = np.random.default_rng(0)
    if asr is not None:
        asr.transcribe(np.zeros(ASR_RATE, np.float32))  # type: ignore[attr-defined]
    if tts is not None:
        t = np.arange(4 * 16000) / 16000
        tone = (0.2 * np.sin(2 * np.pi * 180 * t) * (1 + 0.3 * rng.standard_normal(t.size))).astype(np.float32)
        tts.add_voice(WARM_UP_VOICE, tone, 16000, "你好，这是一段预热用的声音。")  # type: ignore[attr-defined]
        for _ in tts.stream(WARM_UP_VOICE, "你好，很高兴认识你。", "zh"):  # type: ignore[attr-defined]
            pass
        tts.drop_voice(WARM_UP_VOICE)  # type: ignore[attr-defined]


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    token = os.environ.get("DA_SPEECH_TOKEN", "")
    if not token:
        raise SystemExit("set DA_SPEECH_TOKEN")
    device = os.environ.get("DA_SPEECH_DEVICE", "cuda:0")
    asr = _load(os.environ.get("DA_SPEECH_ASR", ""), ASR_ENGINES, device,
                context=os.environ.get("DA_SPEECH_ASR_CONTEXT", ""))
    tts_spec = os.environ.get("DA_SPEECH_TTS", "")
    hop = {"hop": int(os.environ.get("DA_SPEECH_TTS_HOP", "15"))} if tts_spec.startswith("cosyvoice3:") else {}
    tts = _load(tts_spec, TTS_ENGINES, device, **hop)
    started = time.perf_counter()
    warm_up(asr, tts)
    logger.info(f"warmed up in {time.perf_counter() - started:.1f} s")
    app = create_app(token, asr=asr, tts=tts,  # type: ignore[arg-type]
                     voice_capacity=int(os.environ.get("DA_SPEECH_VOICES", "16")))
    uvicorn.run(app, host=os.environ.get("DA_SPEECH_HOST", "127.0.0.1"),
                port=int(os.environ.get("DA_SPEECH_PORT", "8291")), log_level="warning")


if __name__ == "__main__":
    main()
