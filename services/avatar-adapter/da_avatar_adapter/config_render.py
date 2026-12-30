"""Render an OpenAvatarChat YAML config from a DigitalAvatar template.

The template stays close to an upstream example; only deployment-specific values are overwritten
here, so upgrading OAC means diffing the template against the new upstream example.
"""

from __future__ import annotations

import copy
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

PACKAGE_ROOT = Path(__file__).resolve().parent.parent
TEMPLATES_DIR = PACKAGE_ROOT / "templates"
OAC_HANDLERS_DIR = PACKAGE_ROOT / "oac_handlers"
DEFAULT_TEMPLATE = "oac_liteavatar_edgetts.yaml"
BRIDGE_HANDLER = "LLMOrchestratorBridge"
RTC_SERVER_ICE_HANDLER = "da_bridge/client_handler_rtc_server_ice"
AVATAR_ENGINES = ("liteavatar", "flashhead-lite")
WHOLE_SCENE_RENDERERS = ("flashhead", "ditto", "realita")
DEFAULT_REALITA_PORT = 8390
# 384x576 for a 2:3 photo; one RTX 5090 renders that just within real time (docs/realita-live.md).
DEFAULT_REALITA_PIXELS = 384 * 576
DEFAULT_TTS_VOICE = "zh-CN-XiaoxiaoNeural"
DEFAULT_TTS_RATE = "+0%"
DEFAULT_TTS_PITCH = "+0Hz"
DEFAULT_TTS_SPLIT_ON_COMMAS = True
DEFAULT_FILLER_TEXT = ""


class ConfigRenderError(ValueError):
    pass


@dataclass
class RenderOptions:
    orchestrator_llm_url: str = "http://127.0.0.1:8100/llm/v1"
    host: str = "0.0.0.0"
    port: int = 8282
    cert_file: str = "ssl_certs/localhost.crt"
    cert_key: str = "ssl_certs/localhost.key"
    concurrent_limit: int = 1
    connection_ttl_s: int = 900
    avatar_name: str = "20250408/sample_data"
    fps: int = 25
    use_gpu: bool = True
    tts_voice: str = DEFAULT_TTS_VOICE
    system_prompt: str | None = None
    filler_text: str = DEFAULT_FILLER_TEXT
    turn_config: dict[str, Any] | None = None
    handlers_dir: Path = field(default_factory=lambda: OAC_HANDLERS_DIR)
    tts_rate: str = DEFAULT_TTS_RATE
    tts_split_on_commas: bool = DEFAULT_TTS_SPLIT_ON_COMMAS
    tts_pitch: str = DEFAULT_TTS_PITCH
    avatar_engine: str = "liteavatar"
    avatar_image: str | None = None
    whole_scene_renderer: str = "flashhead"
    realita_port: int = DEFAULT_REALITA_PORT
    realita_pixels: int = DEFAULT_REALITA_PIXELS
    # Speech service (services/speech): second ASR pass and cloned voices; empty keeps SenseVoice + Edge TTS only.
    speech_url: str = ""


def load_template(name: str = DEFAULT_TEMPLATE) -> dict[str, Any]:
    path = Path(name) if Path(name).is_absolute() else TEMPLATES_DIR / name
    if not path.is_file():
        raise ConfigRenderError(f"template not found: {path}")
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or "default" not in data:
        raise ConfigRenderError(f"template {path} must have a top-level 'default' mapping")
    return data


def render(template: dict[str, Any], options: RenderOptions) -> dict[str, Any]:
    if options.concurrent_limit < 1:
        raise ConfigRenderError("concurrent_limit must be >= 1")
    if not 1 <= options.fps <= 60:
        raise ConfigRenderError("fps must be between 1 and 60")
    if not options.orchestrator_llm_url.startswith(("http://", "https://")):
        raise ConfigRenderError("orchestrator_llm_url must be an http(s) URL")
    if re.fullmatch(r"[+-][0-9]+%", options.tts_rate) is None:
        raise ConfigRenderError("TTS rate (--rate or DA_TTS_RATE) must be a signed percentage such as +15%")
    if re.fullmatch(r"[+-][0-9]+Hz", options.tts_pitch) is None:
        raise ConfigRenderError("TTS pitch (--pitch or DA_TTS_PITCH) must be signed hertz such as +10Hz")
    if options.avatar_engine not in AVATAR_ENGINES:
        raise ConfigRenderError(f"avatar_engine must be one of {', '.join(AVATAR_ENGINES)}")
    if options.avatar_engine == "flashhead-lite":
        if options.avatar_image is None or not options.avatar_image.strip():
            raise ConfigRenderError("FlashHead Lite requires --avatar-image")
        if not options.use_gpu or options.concurrent_limit != 1 or options.fps != 25:
            raise ConfigRenderError("FlashHead Lite requires one GPU session at 25 fps")
    if options.whole_scene_renderer not in WHOLE_SCENE_RENDERERS:
        raise ConfigRenderError(f"whole_scene_renderer must be one of {', '.join(WHOLE_SCENE_RENDERERS)}")
    if options.whole_scene_renderer != "flashhead" and options.avatar_engine != "flashhead-lite":
        raise ConfigRenderError("whole-scene renderers other than FlashHead run inside the FlashHead Lite engine")
    if not 1 <= options.realita_port <= 65535:
        raise ConfigRenderError("realita_port must be a TCP port")
    if not 256 * 256 <= options.realita_pixels <= 1024 * 1024:
        raise ConfigRenderError("realita_pixels must be between 65536 and 1048576")
    if options.speech_url and not options.speech_url.startswith(("http://", "https://")):
        raise ConfigRenderError("speech_url (--speech-url or DA_SPEECH_URL) must be an http(s) URL")

    cfg = copy.deepcopy(template)
    root = cfg["default"]
    service = root.setdefault("service", {})
    service.update(host=options.host, port=options.port, cert_file=options.cert_file, cert_key=options.cert_key)

    engine = root.setdefault("chat_engine", {})
    engine["concurrent_limit"] = options.concurrent_limit
    search = [p for p in engine.get("handler_search_path", ["src/handlers"]) if p]
    handlers_dir = str(options.handlers_dir if options.handlers_dir.is_absolute() else options.handlers_dir.resolve())
    if handlers_dir not in search:
        search.append(handlers_dir)
    engine["handler_search_path"] = search

    handlers = engine.setdefault("handler_configs", {})
    for name, conf in handlers.items():
        # Exactly one LLM handler may be active, and it must be the bridge.
        if name != BRIDGE_HANDLER and isinstance(conf, dict) and str(conf.get("module", "")).startswith("llm/"):
            conf["enabled"] = False
    bridge = handlers.get(BRIDGE_HANDLER)
    if not isinstance(bridge, dict):
        raise ConfigRenderError(f"template has no {BRIDGE_HANDLER} handler")
    bridge["enabled"] = True
    bridge["api_url"] = options.orchestrator_llm_url
    bridge.pop("api_key", None)  # comes from DA_INTERNAL_LLM_KEY at runtime, never from the file
    if options.system_prompt:
        bridge["system_prompt"] = options.system_prompt
    bridge["filler_text"] = options.filler_text

    rtc = handlers.setdefault("RtcClient", {"module": "client/rtc_client/client_handler_rtc"})
    rtc["connection_ttl"] = options.connection_ttl_s
    rtc["output_video_fps"] = options.fps
    if options.turn_config:
        rtc["turn_config"] = options.turn_config
    else:
        rtc.pop("turn_config", None)
    if rtc.get("module") == RTC_SERVER_ICE_HANDLER:
        # Upstream only hands turn_config to the browser; the server-side aiortc peer needs it explicitly.
        rtc["server_ice_servers"] = [dict(options.turn_config)] if options.turn_config else []

    if options.avatar_engine == "flashhead-lite":
        rtc["session_portraits"] = True
        handlers.pop("LiteAvatar", None)
        handlers["FlashHead"] = {
            "module": "da_bridge/avatar_handler_flashhead",
            "model_type": "lite",
            "cond_image_path": options.avatar_image,
            "fps": options.fps,
            "use_face_crop": False,
            "session_portraits": True,
        }
        if options.whole_scene_renderer != "flashhead":
            handlers["FlashHead"]["whole_scene_renderer"] = options.whole_scene_renderer
        if options.whole_scene_renderer == "realita":
            handlers["FlashHead"].update(realita_port=options.realita_port, realita_pixels=options.realita_pixels)
    else:
        avatar = handlers.get("LiteAvatar")
        if isinstance(avatar, dict):
            avatar.update(avatar_name=options.avatar_name, fps=options.fps, use_gpu=options.use_gpu)
    tts = handlers.get("Edge_TTS")
    if isinstance(tts, dict):
        tts.update(voice=options.tts_voice, rate=options.tts_rate, pitch=options.tts_pitch,
                   split_on_commas=options.tts_split_on_commas)
    for name in ("SenseVoice", "Edge_TTS"):
        handler = handlers.get(name)
        if isinstance(handler, dict):
            if options.speech_url:
                handler["speech_url"] = options.speech_url  # its token comes from DA_INTERNAL_LLM_KEY at runtime
            else:
                handler.pop("speech_url", None)
    asr = handlers.get("SenseVoice")
    if isinstance(asr, dict) and asr.get("transcript_judge_url"):
        asr["transcript_judge_url"] = options.orchestrator_llm_url.rstrip("/") + "/pick-transcript"
    if isinstance(asr, dict) and asr.get("turn_judge_url"):
        # Same orchestrator as the LLM bridge (and the same DA_INTERNAL_LLM_KEY at runtime).
        asr["turn_judge_url"] = options.orchestrator_llm_url.rstrip("/") + "/turn-complete"
    return cfg


def dump(cfg: dict[str, Any]) -> str:
    header = (
        "# GENERATED by da-avatar-adapter render-config — do not edit; edit the template instead.\n"
        "# Secrets are not stored here: the bridge handler reads DA_INTERNAL_LLM_KEY from the environment.\n"
    )
    return header + str(yaml.safe_dump(cfg, allow_unicode=True, sort_keys=False))


def parse_turn_config(raw: str | None) -> dict[str, Any] | None:
    if not raw:
        return None
    data = json.loads(raw)
    if not isinstance(data, dict) or not {"urls", "username", "credential"} <= data.keys():
        raise ConfigRenderError("turn config JSON needs urls, username and credential")
    return data
