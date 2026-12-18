"""SenseNova-Realita (LightX2V ``minimax_h3_causal`` refa2v) driven one 17-frame chunk at a time.

Written against LightX2V commit 20701d4 (checked at start-up). The upstream request loop
(``MiniMaxH3CausalRunner.run_segment``) needs the whole driving audio up front and keeps every decoded frame; this
module reuses its scheduler, KV cache and streaming VAE decoder but feeds audio and motion cues per chunk:

* the DiT stays resident on the GPU (AdaLN cache drops ``adaln_proj``) with the KV-cache layout of the block-offload
  preset, which shares one attention workspace instead of one per block;
* motion cues are encoded once and memoised, so switching cues costs one prompt prefill instead of a text-encoder pass;
* decoded RGB is returned per chunk and not retained. The VAE decodes a chunk after the next chunk's first two latents
  exist, so frames trail the audio by one chunk.
"""

from __future__ import annotations

import hashlib
import io
import json
import logging
import os
import shutil
import subprocess
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

log = logging.getLogger("realita_live.engine")

LIGHTX2V_COMMIT = "20701d4ad68fcb884fe42f37deda70b8bdf33215"
FPS = 24
FRAMES_PER_CHUNK = 17
CLIENT_SAMPLE_RATE = 16000
# Left context when resampling one chunk of 16 kHz audio to the audio VAE rate.
_RESAMPLE_CONTEXT = 1600


@dataclass(frozen=True)
class EngineSettings:
    lightx2v_dir: Path = Path("/src")
    model_path: Path = Path("/base")
    fp8_dir: Path = Path("/fp8")
    compact_dir: Path = Path("/compact")
    adaln_cache: Path = Path("/adaln")
    cache_dir: Path = Path("/cache")
    preset: str = "configs/minimax_h3_causal/5090/refa2v_fp8_1gpu.json"
    compile: bool = True
    # Optional second GPU for the video VAE (e.g. "cuda:1"); decoding then overlaps the DiT's clean KV pass.
    vae_device: str | None = None

    @classmethod
    def from_env(cls) -> EngineSettings:
        env = os.environ
        return cls(
            lightx2v_dir=Path(env.get("REALITA_LIGHTX2V_DIR", "/src")),
            model_path=Path(env.get("REALITA_MODEL_PATH", "/base")),
            fp8_dir=Path(env.get("REALITA_FP8_DIR", "/fp8")),
            compact_dir=Path(env.get("REALITA_COMPACT_DIR", "/compact")),
            adaln_cache=Path(env.get("REALITA_ADALN_CACHE", "/adaln")),
            cache_dir=Path(env.get("REALITA_CACHE_DIR", "/cache")),
            compile=env.get("REALITA_COMPILE", "1") != "0",
            vae_device=env.get("REALITA_VAE_DEVICE") or None,
        )


def _check_commit(path: Path) -> None:
    head = (path / ".git").exists() and subprocess.run(
        ["git", "-C", str(path), "rev-parse", "HEAD"], capture_output=True, text=True, check=False).stdout.strip()
    marker = path / "LIGHTX2V_COMMIT"
    if not head and marker.is_file():
        head = marker.read_text().strip()
    if head != LIGHTX2V_COMMIT:
        raise RuntimeError(f"LightX2V checkout at {path} is {head or 'unknown'}, expected {LIGHTX2V_COMMIT}")


def _runtime_config(settings: EngineSettings) -> Path:
    config = json.loads((settings.lightx2v_dir / settings.preset).read_text())
    adaln = settings.cache_dir / "adaln"
    if not adaln.exists():
        # LightX2V writes lock files next to the cache entries, so it needs a writable copy.
        shutil.copytree(settings.adaln_cache, adaln)
    config.update({
        "dit_original_ckpt": str(settings.compact_dir),
        "dit_quantized_ckpt": str(settings.fp8_dir / "realita_dit_fp8.safetensors"),
        "text_encoder_quantized_ckpt": str(settings.fp8_dir / "realita_text_encoder_fp8.safetensors"),
        "video_vae_quantized_ckpt": str(settings.fp8_dir / "realita_video_vae_fp8.safetensors"),
        "adaln_cache_dir": str(adaln),
        # Host RAM (31 GB) cannot pin the 26 GB text encoder; it streams from pageable memory.
        "text_encoder_host_pinned": False,
        "text_encoder_release_block_offload_buffers": True,
        "use_compile": settings.compile,
        "vae_use_compile": settings.compile,
        "cpu_offload": False,
        "use_fused_qkv": True,
        "video_streaming_encode": False,
    })
    for key in ("offload_granularity", "dit_prepost_resident"):
        config.pop(key, None)
    path = settings.cache_dir / "refa2v_live.json"
    path.write_text(json.dumps(config, indent=2) + "\n")
    return path


def _patch_shared_kv_workspace() -> None:
    from lightx2v.models.schedulers.minimax_h3_causal import clean_scheduler

    base = clean_scheduler.MiniMaxH3CleanKVCache
    if getattr(base, "_da_shared_workspace", False):
        return

    class SharedWorkspaceKVCache(base):  # type: ignore[misc, valid-type]
        _da_shared_workspace = True

        def __init__(self, *, num_blocks: int, plan: Any, block_offload: bool = False) -> None:
            # Resident DiT: one attention workspace per block (50) does not fit next to ~21 GB of weights.
            super().__init__(num_blocks=num_blocks, plan=plan, block_offload=True)

    clean_scheduler.MiniMaxH3CleanKVCache = SharedWorkspaceKVCache


def _place_video_vae(device: str) -> None:
    """Load the video VAE on ``device`` and run its encode/decode there (component split across GPUs).

    Only latents (~0.3 MB per chunk) and decoded RGB cross the PCIe link; the two GPUs have no P2P.
    """
    import torch
    from lightx2v.models.video_encoders.hf.minimax_h3 import video_vae
    from lightx2v.models.video_encoders.hf.minimax_h3_causal import streaming

    vae_cls = video_vae.MiniMaxH3VideoVAE
    if getattr(vae_cls, "_da_device", None) == device:
        return
    # Dynamo's "called during FX tracing" check reads a process-wide flag. While one thread compiles (DiT or
    # VAE) the other thread's compiled calls would otherwise fail with "FX to symbolically trace a
    # dynamo-optimized function"; here that flag never refers to the calling thread.
    torch._dynamo.config.force_compile_during_fx_trace = True
    target = torch.device(device)
    original = vae_cls.from_pretrained.__func__

    def from_pretrained(klass: Any, *args: Any, **kwargs: Any) -> Any:
        kwargs["device"] = target
        with torch.cuda.device(target):
            return original(klass, *args, **kwargs)

    vae_cls.from_pretrained = classmethod(from_pretrained)

    def on_device(owner: Any, name: str) -> None:
        method = getattr(owner, name)

        def wrapper(*args: Any, **kwargs: Any) -> Any:
            with torch.cuda.device(target):
                return method(*args, **kwargs)

        setattr(owner, name, wrapper)

    for name in ("encode_condition", "decode", "decode_raw"):
        on_device(vae_cls, name)
    for name in ("_decode_window", "postprocess"):
        on_device(streaming.MiniMaxH3StreamingVideoDecoder, name)
    vae_cls._da_device = device


class _MotionCache:
    """Text-only encoder outputs keyed by prompt, in memory and on disk (``torch.save``)."""

    def __init__(self, encoder: Any, directory: Path) -> None:
        self._encoder = encoder
        self._infer = encoder.infer
        self._dir = directory
        self._memory: dict[str, Any] = {}
        self._lock = threading.Lock()
        directory.mkdir(parents=True, exist_ok=True)

    def _path(self, text: str) -> Path:
        return self._dir / (hashlib.sha256(f"{LIGHTX2V_COMMIT}\n{text}".encode()).hexdigest() + ".pt")

    def get(self, text: str) -> Any:
        import torch

        with self._lock:
            cached = self._memory.get(text)
            if cached is not None:
                return cached
            path = self._path(text)
            if path.is_file():
                try:
                    output = torch.load(path, map_location="cuda", weights_only=True)
                except Exception:
                    log.warning("discarding unreadable motion cache %s", path.name)
                    path.unlink(missing_ok=True)
                else:
                    self._memory[text] = output
                    return output
            start = time.perf_counter()
            output = self._infer(text)
            log.info("encoded motion cue in %.2f s", time.perf_counter() - start)
            cpu = {key: value.detach().cpu() if hasattr(value, "detach") else value for key, value in output.items()}
            tmp = path.with_suffix(".tmp")
            torch.save(cpu, tmp)
            tmp.replace(path)
            self._memory[text] = output
            return output

    def install(self) -> None:
        """Serve the runner's own text-only ``encoder.infer`` calls (first motion of a request) from this cache."""
        infer = self._infer

        def cached_infer(prompt: str, image_list: Any = None, references: Any = None, **kwargs: Any) -> Any:
            if image_list is None and references is None and not kwargs:
                return self.get(prompt)
            return infer(prompt, image_list=image_list, references=references, **kwargs)

        self._encoder.infer = cached_infer


class _LiveDrivingAudio:
    """``MiniMaxH3DrivingAudio`` whose waveform is written one chunk at a time (silence until written)."""

    def __new__(cls, vae: Any, *, num_frames: int, mono: bool) -> Any:
        import torch
        from lightx2v.models.audio_encoders.hf.minimax_h3.audio_vae import MiniMaxH3AudioEncoderCache
        from lightx2v.models.audio_encoders.hf.minimax_h3_causal.driving import MiniMaxH3DrivingAudio
        from lightx2v.models.networks.minimax_h3.packing import audio_latent_num_frames

        audio = MiniMaxH3DrivingAudio.__new__(MiniMaxH3DrivingAudio)
        audio.vae = vae
        audio.mono = mono
        audio.waveform = torch.zeros(2, audio_latent_num_frames(num_frames) * vae.hop_length)
        audio.encoder_cache = MiniMaxH3AudioEncoderCache(vae.encoder)
        return audio


class RealitaEngine:
    """Loaded model shared by consecutive sessions (one at a time)."""

    fps = FPS
    frames_per_chunk = FRAMES_PER_CHUNK

    def __init__(self, settings: EngineSettings, motion_texts: list[str]) -> None:
        self.profile = os.environ.get("REALITA_PROFILE") == "1"
        settings.cache_dir.mkdir(parents=True, exist_ok=True)
        _check_commit(settings.lightx2v_dir)
        config_path = _runtime_config(settings)
        _patch_shared_kv_workspace()
        self.vae_device = settings.vae_device
        if self.vae_device:
            _place_video_vae(self.vae_device)

        from lightx2v.models.runners.runner_factory import build_runner
        from lightx2v.utils.set_config import build_startup_config
        from lightx2v.utils.utils import validate_config_paths

        config = build_startup_config({
            "model_cls": "minimax_h3_causal", "task": "refa2v",
            "model_path": str(settings.model_path), "config_json": str(config_path),
        })
        validate_config_paths(config)
        start = time.perf_counter()
        self.runner = build_runner(config)
        log.info("Realita runner loaded in %.1f s", time.perf_counter() - start)
        self.motions = _MotionCache(self.runner.text_encoders[0], settings.cache_dir / "motions")
        self.motions.install()
        start = time.perf_counter()
        for text in motion_texts:
            self.motions.get(text)
        log.info("%d motion cues ready in %.1f s", len(motion_texts), time.perf_counter() - start)
        self.audio_rate = int(self.runner.audio_vae.sampling_rate)
        self.hop = int(self.runner.audio_vae.hop_length)
        if (self.hop * CLIENT_SAMPLE_RATE) % self.audio_rate:
            raise RuntimeError("audio latent hop is not a whole number of 16 kHz samples")
        self.client_hop = self.hop * CLIENT_SAMPLE_RATE // self.audio_rate

    def warm_up(self, width: int, height: int, *, global_prompt: str, motion: str, chunks: int = 12) -> float:
        """Render a short silent session so torch.compile traces this canvas before the first real call."""
        from PIL import Image

        start = time.perf_counter()
        gradient = np.linspace(40, 200, width * height * 3, dtype=np.float32).reshape(height, width, 3)
        output = io.BytesIO()
        Image.fromarray(gradient.astype(np.uint8)).save(output, format="PNG")
        session = self.open(output.getvalue(), width=width, height=height, seed=0, max_seconds=30,
                            global_prompt=global_prompt, motion=motion)
        try:
            for _ in range(min(chunks, session.num_chunks)):
                session.step(np.zeros(session.next_audio_samples(), np.float32), None)
        finally:
            session.close()
        return time.perf_counter() - start

    def open(self, image: bytes, *, width: int, height: int, seed: int, max_seconds: float, global_prompt: str,
             motion: str) -> LiveSession:
        return LiveSession(self, image, width=width, height=height, seed=seed, max_seconds=max_seconds,
                           global_prompt=global_prompt, motion=motion)


def _session_frames(max_seconds: float) -> int:
    chunks = max(2, int(np.ceil(max_seconds * FPS / FRAMES_PER_CHUNK)))
    # Causal H3 lengths have the form 17*n + 5; the trailing partial chunk is never generated live.
    return FRAMES_PER_CHUNK * chunks + 5


class LiveSession:
    def __init__(self, engine: RealitaEngine, image: bytes, *, width: int, height: int, seed: int,
                 max_seconds: float, global_prompt: str, motion: str) -> None:
        import torch
        from lightx2v.models.networks.minimax_h3_causal.clean.streaming import GLOBAL_KEY, REFERENCE_KEY
        from lightx2v.models.video_encoders.hf.minimax_h3_causal.streaming import MiniMaxH3StreamingVideoDecoder
        from lightx2v.utils.utils import seed_all
        from PIL import Image

        self.engine = engine
        runner = engine.runner
        self.runner = runner
        self.index = 0
        self.emitted_frames = 0
        self.motion = motion
        self._closed = False
        self._decoder = None
        self._pcm16 = np.empty(0, np.float32)
        self._decode_pool = None
        if engine.vae_device:
            self._decode_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="realita-vae")
            self._copy_stream = torch.cuda.Stream()
        num_frames = _session_frames(max_seconds)
        with Image.open(io.BytesIO(image)) as picture:
            picture.load()
            if picture.size != (width, height):
                raise ValueError(f"reference image is {picture.size}, expected {(width, height)}")
        self._image_dir = tempfile.mkdtemp(prefix="realita-", dir="/dev/shm" if Path("/dev/shm").is_dir() else None)
        start = time.perf_counter()
        try:
            image_path = Path(self._image_dir) / "reference.png"
            image_path.write_bytes(image)
            info = runner.prepare_request({
                "task": "refa2v", "image_path": [str(image_path)], "audio_path": "live", "prompt": global_prompt,
                "motions": [{"frame": 0, "text": motion}], "seed": int(seed), "num_frames": num_frames,
                "size": [height, width],
            })
            seed_all(int(seed))
            runner.input_info = info
            runner._prepare_audio = lambda: _LiveDrivingAudio(
                runner.audio_vae, num_frames=runner.request_num_frames, mono=runner.config.get("audio_mono", False))
            runner.inputs = runner.run_input_encoder()
            runner._prepare_resampling_source()
            runner.init_run()
            scheduler = runner.scheduler
            global_text = runner.inputs["text_encoder_output"]
            empty_text = {"prompt_embeds": global_text["prompt_embeds"][:0]}
            self._media = {"text_encoder_output": empty_text}
            runner.prefill_clean_condition(GLOBAL_KEY, global_text)
            runner.prefill_clean_condition(REFERENCE_KEY, empty_text)
            scheduler.cache.finalize_condition()
            self._decoder = MiniMaxH3StreamingVideoDecoder(
                runner.video_vae, runner.request_num_frames, output_uint8=True,
                decode_graph=runner.video_decode_graph, output_writer=None)
            # The last plan chunk is a 2-latent tail; live sessions stop before it.
            self.num_chunks = scheduler.plan.num_chunks - 1
            torch.cuda.synchronize()
        except BaseException:
            self.close()
            raise
        self.open_seconds = time.perf_counter() - start

    def next_audio_samples(self) -> int:
        """16 kHz samples the next ``step`` must receive."""
        audio = self.runner.scheduler.plan.chunk_slices(self.index)[1]
        return (audio.stop - audio.start) * self.engine.client_hop

    def _write_audio(self, samples: np.ndarray) -> None:
        import torch
        import torchaudio

        engine = self.engine
        audio = self.runner.scheduler.plan.chunk_slices(self.index)[1]
        # Keep a little of the previous chunk so the resampling filter has left context at the boundary.
        self._pcm16 = np.concatenate((self._pcm16, samples))[-(_RESAMPLE_CONTEXT + len(samples)):]
        context = len(self._pcm16) - len(samples)
        wave = torch.from_numpy(self._pcm16.copy())
        if engine.audio_rate != CLIENT_SAMPLE_RATE:
            wave = torchaudio.functional.resample(wave, CLIENT_SAMPLE_RATE, engine.audio_rate)
        skip = context * engine.audio_rate // CLIENT_SAMPLE_RATE
        start, stop = audio.start * engine.hop, audio.stop * engine.hop
        chunk = wave[skip:skip + stop - start]
        if len(chunk) < stop - start:
            chunk = torch.nn.functional.pad(chunk, (0, stop - start - len(chunk)))
        self.runner.driving_audio.waveform[:, start:stop] = chunk.unsqueeze(0)

    def _decode_aux(self, latents: Any, ready: Any) -> list[Any]:
        """Copy latents off the DiT GPU on a side stream (not behind the clean pass) and decode on the VAE GPU."""
        import torch

        ready.synchronize()
        with torch.cuda.stream(self._copy_stream):
            host = latents.to("cpu")
        with torch.cuda.device(self.engine.vae_device):
            outputs = list(self._decoder.push(host.to(self.engine.vae_device)))
            torch.cuda.synchronize()
        return outputs

    def _mark(self, timing: dict[str, float], name: str, since: float) -> float:
        """With REALITA_PROFILE=1, record the GPU time of one phase (synchronizes, so slightly pessimistic)."""
        if not self.engine.profile:
            return since
        import torch

        torch.cuda.synchronize()
        now = time.perf_counter()
        timing[name] = 1000 * (now - since)
        return now

    def step(self, samples: np.ndarray, motion: str | None) -> tuple[np.ndarray | None, dict[str, float]]:
        """Generate chunk ``index``; return RGB frames [F, H, W, 3] the VAE finished (the previous chunk's).

        The frames continue the session's 24 fps sequence; ``emitted_frames`` counts all frames returned so far.
        """
        import torch
        from lightx2v.models.networks.minimax_h3.packing import unpatchify_video_tokens
        from lightx2v.models.networks.minimax_h3_causal.clean.streaming import prompt_key

        if self._closed or self.index >= self.num_chunks:
            raise RuntimeError("session has ended")
        if samples.shape != (self.next_audio_samples(),):
            raise ValueError("wrong number of audio samples for this chunk")
        runner, scheduler, index = self.runner, self.runner.scheduler, self.index
        timing: dict[str, float] = {}
        start = time.perf_counter()
        self._write_audio(samples)
        motion_text = None
        if index == 0:
            motion_text = runner.inputs["motion_text_output"]
        elif motion is not None and motion != self.motion:
            switch = time.perf_counter()
            motion_text = self.engine.motions.get(motion)
            scheduler.append_motion(index, motion_text["text_token_tags"])
            self.motion = motion
            timing["motion_ms"] = 1000 * (time.perf_counter() - switch)
        scheduler.cache.retain_history_for(index)
        if motion_text is not None:
            runner.prefill_clean_condition(prompt_key(scheduler.plan.segment_index(index)), motion_text)
        mark = self._mark(timing, "prepare_ms", start)
        runner._denoise_chunk(index, self._media)
        mark = self._mark(timing, "denoise_ms", mark)
        num_latents = int(scheduler.plan.chunk_specs[index, 1] - scheduler.plan.chunk_specs[index, 0])
        latents = unpatchify_video_tokens(scheduler.video_latents, num_latents, scheduler.latent_height,
                                          scheduler.latent_width)
        if self._decode_pool is None:
            outputs = list(self._decoder.push(latents))
            mark = self._mark(timing, "decode_ms", mark)
        else:
            # Snapshot: the scheduler reuses its latent buffer for the clean pass below.
            snapshot, ready = latents.clone(), torch.cuda.Event()
            ready.record()
            decoding = self._decode_pool.submit(self._decode_aux, snapshot, ready)
        if index + 1 < scheduler.plan.num_chunks:
            scheduler.prepare_chunk(index, clean=True)
            runner.model.infer(self._media)
        mark = self._mark(timing, "commit_ms", mark)
        if self._decode_pool is not None:
            outputs = decoding.result()
            self._mark(timing, "decode_wait_ms", mark)
        flushed = self._decoder.flush()
        if flushed is not None:
            outputs.append(flushed)
        torch.cuda.synchronize()
        self.index += 1
        timing["step_ms"] = 1000 * (time.perf_counter() - start)
        if not outputs:
            return None, timing
        video = torch.cat(outputs, dim=2)[0]  # [3, F, H, W] uint8
        self.emitted_frames += int(video.shape[1])
        return video.permute(1, 2, 3, 0).contiguous().numpy(), timing

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        import torch

        runner = self.runner
        try:
            torch.cuda.synchronize()
            if self._decoder is not None:
                self._decoder.close()
        finally:
            self._decoder = None
            if self._decode_pool is not None:
                self._decode_pool.shutdown(wait=True)
            runner.__dict__.pop("_prepare_audio", None)
            try:
                if runner.input_info is not None:
                    runner.end_run()
            finally:
                runner.model.reset_autoregressive_state()
                shutil.rmtree(self._image_dir, ignore_errors=True)
                torch.cuda.empty_cache()
