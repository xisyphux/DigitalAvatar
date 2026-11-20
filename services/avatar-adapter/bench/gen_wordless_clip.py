"""Generate a wordless synthetic vowel that exercises the "VAD opens, SenseVoice returns no text" path.

A real empty ASR result (tags only, e.g. ``<|en|><|EMO_UNKNOWN|><|Speech|><|woitn|>``) used to make the upstream
VAD stop listening for good. Cut-up real speech is a knife-edge trigger: its ASR result flips with gain, noise or
the Opus round trip. A glottal-pulse vowel is not: Silero scores it as speech while SenseVoice has no words to
decode, and the result held through an emulated aiortc Opus + PyAV resample path and a live session.

Play the clip between two normal utterances with ``rtc_bench.py --voice-rounds`` and look in the OAC log for
``SenseVoice returned no text`` followed by ``VAD input re-enabled after empty ASR result``. The empty-text round
is reported by the bench as "no avatar audio within timeout"; that is expected. Only the default parameters were
verified, and the ASR outcome depends on the SenseVoice/Silero versions, so re-check the log after upgrades.

Run with OAC's venv (needs numpy and scipy):
    third_party/OpenAvatarChat/.venv/bin/python services/avatar-adapter/bench/gen_wordless_clip.py clip.wav
"""

from __future__ import annotations

import argparse
import wave

import numpy as np
from scipy import signal

SYNTH_RATE = 16000
OUT_RATE = 48000  # rtc_bench's microphone track rate
# vowel -> (formant centres in Hz, bandwidths in Hz)
FORMANTS = {
    "a": ((800, 1200, 2500, 3500), (90, 100, 130, 180)),
    "e": ((530, 1850, 2500, 3500), (80, 100, 130, 180)),
    "i": ((300, 2300, 3000, 3700), (60, 100, 150, 200)),
    "o": ((500, 900, 2400, 3500), (70, 90, 130, 180)),
    "u": ((320, 800, 2400, 3500), (60, 80, 130, 180)),
}


def synth_vowel(vowel: str, f0: float, duration: float, peak: float) -> np.ndarray:
    """Deterministic voiced vowel: vibrato + drifting pitch, Rosenberg-style pulses, formant resonators."""
    rng = np.random.default_rng(int(f0 * 7 + duration * 13))
    n = int(duration * SYNTH_RATE)
    t = np.arange(n) / SYNTH_RATE
    inst_f0 = f0 * (1 + 0.015 * np.sin(2 * np.pi * 5.2 * t + rng.uniform(0, 6.28)))
    inst_f0 *= 1 + 0.004 * rng.standard_normal(n).cumsum() / np.sqrt(np.arange(1, n + 1))
    phase = np.cumsum(inst_f0 / SYNTH_RATE) % 1.0
    open_quotient = 0.6
    pulse = np.where(phase < open_quotient, 0.5 * (1 - np.cos(np.pi * phase / open_quotient)), 0.0)
    source = np.diff(pulse, prepend=0.0)  # glottal flow derivative
    source = source + 0.04 * rng.standard_normal(n) * np.max(np.abs(source))  # aspiration noise
    centres, bandwidths = FORMANTS[vowel]
    out = np.zeros(n)
    for centre, bandwidth in zip(centres, bandwidths, strict=True):
        radius = np.exp(-np.pi * bandwidth / SYNTH_RATE)
        theta = 2 * np.pi * centre / SYNTH_RATE
        resonator = signal.lfilter([1 - radius], [1, -2 * radius * np.cos(theta), radius * radius], source)
        out += resonator * (1.0 if centre < 1500 else 0.7)
    envelope = np.minimum(1, np.minimum(t / 0.04, (duration - t) / 0.08)).clip(0)
    out = out * envelope
    return (out / (np.max(np.abs(out)) + 1e-9) * peak).astype(np.float32)


def write_wav(path: str, samples: np.ndarray) -> None:
    pcm = (np.clip(signal.resample_poly(samples, OUT_RATE // SYNTH_RATE, 1), -1, 1) * 32767).astype(np.int16)
    with wave.open(path, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(OUT_RATE)
        wav.writeframes(pcm.tobytes())


def main() -> None:
    parser = argparse.ArgumentParser(description="Write a wordless vowel WAV (48 kHz mono 16-bit PCM).")
    parser.add_argument("out", help="output WAV path")
    parser.add_argument("--vowel", choices=sorted(FORMANTS), default="i")
    parser.add_argument("--f0", type=float, default=200.0, help="fundamental frequency, Hz")
    parser.add_argument("--duration", type=float, default=1.6, help="seconds (at least 0.2)")
    parser.add_argument("--peak", type=float, default=0.5, help="peak amplitude, 0 < peak <= 1")
    args = parser.parse_args()
    if args.duration < 0.2:
        parser.error("--duration must be at least 0.2")
    if not 0 < args.peak <= 1:
        parser.error("--peak must be in (0, 1]")
    write_wav(args.out, synth_vowel(args.vowel, args.f0, args.duration, args.peak))
    print(f"wrote {args.out}: /{args.vowel}/ f0={args.f0:g} Hz, {args.duration:g} s, peak {args.peak:g}")


if __name__ == "__main__":
    main()
