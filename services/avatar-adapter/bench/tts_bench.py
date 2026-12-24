"""Compare zero-shot voice-cloning TTS models: clone a ~10 s reference and speak typical phone replies.

    python tts_bench.py synth --engine cosyvoice3 --model DIR --refs refs.json --out OUT
    python tts_bench.py similarity --campplus DIR/campplus.onnx --refs refs.json OUT/<engine> ...

refs.json: [{"name": "en", "wav": "clone_en.wav", "text": "<its transcript>"}, ...] (paths relative to the file).

``synth`` writes OUT/<engine>/: <ref>-<sentence>.wav at the model rate, timing.jsonl ({"id", "first_ms", "total_ms",
"audio_s"}), and a 16 kHz copy with manifest.jsonl in the ASR corpus format, so intelligibility is measured like ASR:
    python asr_bench.py --corpus OUT/<engine>/asr --engine qwen3-asr-1.7b --out OUT/<engine>/asr/results.jsonl
    python -m da_webex_bridge.asr_corpus score OUT/<engine>/asr OUT/<engine>/asr/results.jsonl   (webex-apps bridge)
"first_ms" is the time to the first audio the avatar could play: the first streamed chunk, or for models without
streaming output the first clause synthesized on its own (how the TTS handler feeds them).

``similarity`` prints the mean cosine similarity of CAM++ speaker embeddings between each reference and its clones.
CosyVoice conditions on this same encoder, so the score flatters it; listen to the files as well.
"""

from __future__ import annotations

import argparse
import json
import re
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import numpy as np

SENTENCES = [
    ("en-1", "en", "Hello, I'm Haidong's digital assistant."),
    ("en-2", "en", "He can't take your call right now, but I'm happy to help."),
    ("en-3", "en", "Sure, I'll let him know you called and ask him to call you back this afternoon."),
    ("en-4", "en", "The project review is on Friday at ten in the morning, in the main conference room."),
    ("zh-1", "zh", "您好，我是席海东的数字人助理。"),
    ("zh-2", "zh", "他现在不方便接电话，有什么可以帮您的吗？"),
    ("zh-3", "zh", "好的，我会转告他，请他今天下午给您回电话。"),
    ("zh-4", "zh", "项目评审会定在周五上午十点，在三楼的大会议室。"),
]
_CLAUSE = re.compile(r"(?<=[,.!?;，。！？；])\s*")


def clauses(text: str) -> list[str]:
    return [c for c in _CLAUSE.split(text) if c.strip()]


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


def _forward_one_step(self, xs, masks, cache=None) -> tuple:
    """cosyvoice.llm.llm.Qwen2Encoder.forward_one_step without its attention mask.

    CosyVoice decodes one unpadded sequence, so the mask is redundant, but it passes a one-token mask on every decode
    step: transformers < 4.53 ignored it, newer releases apply it literally and the new token no longer sees the
    prompt (the model then babbles for 16 s or stops at once). Without the mask the output matches 4.51 exactly.
    """
    outs = self.model(inputs_embeds=xs, output_hidden_states=True, return_dict=True, use_cache=True,
                      past_key_values=cache)
    return outs.hidden_states[-1], outs.past_key_values


class Engine:
    sample_rate = 24000

    def __init__(self, model: str, device: str) -> None:
        self.model_dir, self.device = model, device

    def add_voice(self, name: str, wav: Path, text: str) -> None:
        raise NotImplementedError

    def stream(self, voice: str, text: str, lang: str) -> Iterator[np.ndarray]:
        raise NotImplementedError


class CosyVoice3(Engine):
    """Fun-CosyVoice3-0.5B-2512 from a CosyVoice checkout on PYTHONPATH (with third_party/Matcha-TTS)."""

    fp16 = False

    def __init__(self, model: str, device: str) -> None:
        super().__init__(model, device)
        import cosyvoice.cli.frontend
        import cosyvoice.llm.llm
        from cosyvoice.cli.cosyvoice import AutoModel

        cosyvoice.cli.frontend.load_wav = _soundfile_load_wav
        cosyvoice.llm.llm.Qwen2Encoder.forward_one_step = _forward_one_step
        self.tts = AutoModel(model_dir=model, fp16=self.fp16)
        self.sample_rate = self.tts.sample_rate

    def add_voice(self, name: str, wav: Path, text: str) -> None:
        self.tts.add_zero_shot_spk("You are a helpful assistant.<|endofprompt|>" + text, str(wav), name)

    def stream(self, voice: str, text: str, lang: str) -> Iterator[np.ndarray]:
        # Upstream grows token_hop_len on the model with every chunk and never resets it, so after a few calls
        # every sentence came back as one chunk. COSY_HOP: tokens (25 Hz) in the first chunk; upstream uses 25.
        import os

        self.tts.model.token_hop_len = int(os.environ.get("COSY_HOP", "25"))
        for out in self.tts.inference_zero_shot(text, "", "", zero_shot_spk_id=voice, stream=True):
            yield out["tts_speech"].squeeze(0).float().cpu().numpy()


class CosyVoice3Fp16(CosyVoice3):
    fp16 = True


class Qwen3Tts(Engine):
    """Qwen3-TTS-12Hz Base (voice clone); qwen-tts has no streaming output, so it is fed clause by clause."""

    def __init__(self, model: str, device: str) -> None:
        super().__init__(model, device)
        import torch
        from qwen_tts import Qwen3TTSModel

        self.tts = Qwen3TTSModel.from_pretrained(model, device_map=device, dtype=torch.bfloat16,
                                                 attn_implementation="sdpa")
        self.voices: dict[str, Any] = {}

    def add_voice(self, name: str, wav: Path, text: str) -> None:
        self.voices[name] = self.tts.create_voice_clone_prompt(ref_audio=str(wav), ref_text=text)

    def stream(self, voice: str, text: str, lang: str) -> Iterator[np.ndarray]:
        for clause in clauses(text):
            wavs, rate = self.tts.generate_voice_clone(text=clause, language="Chinese" if lang == "zh" else "English",
                                                       voice_clone_prompt=self.voices[voice])
            self.sample_rate = rate
            yield np.asarray(wavs[0], np.float32)


ENGINES: dict[str, type[Engine]] = {"cosyvoice3": CosyVoice3, "cosyvoice3-fp16": CosyVoice3Fp16,
                                    "qwen3-tts-base": Qwen3Tts}


def load_refs(path: Path) -> list[dict[str, Any]]:
    refs = json.loads(path.read_text(encoding="utf-8"))
    for ref in refs:
        ref["wav"] = path.parent / ref["wav"]
    return refs


def resample(audio: np.ndarray, rate: int, target: int) -> np.ndarray:
    import torch
    import torchaudio

    return torchaudio.functional.resample(torch.from_numpy(audio), rate, target).numpy()


def synth(args: argparse.Namespace) -> None:
    import soundfile as sf
    import torch

    started = time.perf_counter()
    engine = ENGINES[args.engine](args.model, args.device)
    refs = load_refs(args.refs)
    for ref in refs:
        engine.add_voice(ref["name"], ref["wav"], ref["text"])
    print(f"{args.engine}: loaded in {time.perf_counter() - started:.1f} s", flush=True)
    out = args.out / (args.name or args.engine)
    (out / "asr").mkdir(parents=True, exist_ok=True)
    for _ in engine.stream(refs[0]["name"], "Warming up the voice.", "en"):  # warm-up
        pass
    with (out / "timing.jsonl").open("w") as timing, (out / "asr" / "manifest.jsonl").open("w") as manifest:
        for ref in refs:
            for sid, lang, text in SENTENCES:
                torch.cuda.synchronize()
                t = time.perf_counter()
                first_ms, chunks = None, []
                for chunk in engine.stream(ref["name"], text, lang):
                    if first_ms is None:
                        torch.cuda.synchronize()
                        first_ms = (time.perf_counter() - t) * 1000
                    chunks.append(chunk)
                torch.cuda.synchronize()
                total_ms = (time.perf_counter() - t) * 1000
                audio = np.concatenate(chunks) if chunks else np.zeros(0, np.float32)
                cid = f"{ref['name']}-{sid}"
                sf.write(out / f"{cid}.wav", audio, engine.sample_rate)
                sf.write(out / "asr" / f"{cid}.wav", resample(audio, engine.sample_rate, 16000), 16000,
                         subtype="PCM_16")
                row = {"id": cid, "first_ms": round(first_ms or total_ms, 1), "total_ms": round(total_ms, 1),
                       "audio_s": round(len(audio) / engine.sample_rate, 2)}
                timing.write(json.dumps(row) + "\n")
                manifest.write(json.dumps({"id": cid, "lang": lang, "text": text, "voice": ref["name"],
                                           "wav": f"{cid}.wav"}, ensure_ascii=False) + "\n")
                print(f"  {cid}: first {row['first_ms']:.0f} ms, {row['total_ms']:.0f} ms for {row['audio_s']} s",
                      flush=True)
    rows = [json.loads(line) for line in (out / "timing.jsonl").read_text().splitlines()]
    first = sorted(r["first_ms"] for r in rows)
    rtf = sum(r["total_ms"] for r in rows) / 1000 / sum(r["audio_s"] for r in rows)
    print(f"{args.engine}: first audio p50 {first[len(first) // 2]:.0f} ms, max {first[-1]:.0f} ms; RTF {rtf:.2f}; "
          f"peak GPU memory {torch.cuda.max_memory_allocated() / 2**30:.1f} GiB", flush=True)


def speaker_embedding(session: Any, wav: Path) -> np.ndarray:
    import soundfile as sf
    import torch
    import torchaudio.compliance.kaldi as kaldi

    audio, rate = sf.read(str(wav), dtype="float32", always_2d=True)
    audio = resample(audio.mean(axis=1), rate, 16000)
    feat = kaldi.fbank(torch.from_numpy(audio).unsqueeze(0), num_mel_bins=80, dither=0, sample_frequency=16000)
    feat = feat - feat.mean(dim=0, keepdim=True)
    name = session.get_inputs()[0].name
    emb = session.run(None, {name: feat.unsqueeze(0).numpy()})[0].flatten()
    return emb / np.linalg.norm(emb)


def similarity(args: argparse.Namespace) -> None:
    import onnxruntime

    session = onnxruntime.InferenceSession(str(args.campplus), providers=["CPUExecutionProvider"])
    refs = {ref["name"]: speaker_embedding(session, ref["wav"]) for ref in load_refs(args.refs)}
    for run in args.runs:
        scores: dict[str, list[float]] = {}
        for wav in sorted(run.glob("*.wav")):
            ref = wav.stem.split("-")[0]
            if ref in refs:
                scores.setdefault(ref, []).append(float(refs[ref] @ speaker_embedding(session, wav)))
        summary = ", ".join(f"{ref} {np.mean(v):.3f} (min {np.min(v):.3f})" for ref, v in scores.items())
        print(f"{run.name}: speaker similarity {summary}")


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="command", required=True)
    s = sub.add_parser("synth")
    s.add_argument("--engine", choices=sorted(ENGINES), required=True)
    s.add_argument("--model", required=True)
    s.add_argument("--refs", type=Path, required=True)
    s.add_argument("--out", type=Path, required=True)
    s.add_argument("--name", help="output folder name (default: the engine)")
    s.add_argument("--device", default="cuda:0")
    m = sub.add_parser("similarity")
    m.add_argument("--campplus", type=Path, required=True)
    m.add_argument("--refs", type=Path, required=True)
    m.add_argument("runs", type=Path, nargs="+")
    args = p.parse_args()
    synth(args) if args.command == "synth" else similarity(args)


if __name__ == "__main__":
    main()
