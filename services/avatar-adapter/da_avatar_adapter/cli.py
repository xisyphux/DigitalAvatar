"""`da-avatar-adapter` command line: render OAC configs and probe the avatar engine."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

from da_avatar_adapter.config_render import (
    AVATAR_ENGINES,
    DEFAULT_FILLER_TEXT,
    DEFAULT_REALITA_PIXELS,
    DEFAULT_REALITA_PORT,
    DEFAULT_TEMPLATE,
    DEFAULT_TTS_PITCH,
    DEFAULT_TTS_RATE,
    DEFAULT_TTS_SPLIT_ON_COMMAS,
    DEFAULT_TTS_VOICE,
    OAC_HANDLERS_DIR,
    WHOLE_SCENE_RENDERERS,
    ConfigRenderError,
    RenderOptions,
    dump,
    load_template,
    parse_turn_config,
    render,
)
from da_avatar_adapter.signaling import OacSignalingClient


def _render(args: argparse.Namespace) -> int:
    try:
        split_on_commas = args.split_on_commas
        if split_on_commas is None:
            env_value = os.environ.get("DA_TTS_SPLIT_ON_COMMAS", str(DEFAULT_TTS_SPLIT_ON_COMMAS)).strip().lower()
            if env_value not in ("true", "false"):
                raise ConfigRenderError("DA_TTS_SPLIT_ON_COMMAS must be true or false")
            split_on_commas = env_value == "true"
        if len(args.filler_text) > 8:
            raise ConfigRenderError("DA_LLM_FILLER_TEXT must be at most 8 characters")
        options = RenderOptions(
            orchestrator_llm_url=args.llm_url,
            host=args.host,
            port=args.port,
            concurrent_limit=args.concurrent_limit,
            connection_ttl_s=args.connection_ttl,
            avatar_name=args.avatar_name,
            avatar_engine=args.avatar_engine,
            avatar_image=args.avatar_image,
            whole_scene_renderer=args.whole_scene_renderer,
            realita_port=args.realita_port,
            realita_pixels=args.realita_pixels,
            fps=args.fps,
            use_gpu=not args.cpu,
            tts_voice=args.voice,
            tts_rate=args.rate,
            tts_pitch=args.pitch,
            tts_split_on_commas=split_on_commas,
            system_prompt=args.system_prompt,
            filler_text=args.filler_text,
            turn_config=parse_turn_config(os.environ.get("DA_OAC_TURN_CONFIG_JSON")),
            handlers_dir=Path(args.handlers_dir) if args.handlers_dir else OAC_HANDLERS_DIR,
            speech_url=args.speech_url,
        )
        text = dump(render(load_template(args.template), options))
    except (ConfigRenderError, json.JSONDecodeError) as exc:
        print(f"render-config failed: {exc}", file=sys.stderr)
        return 2
    if args.output == "-":
        sys.stdout.write(text)
        return 0
    out = Path(args.output)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text, encoding="utf-8")
    out.chmod(0o600)  # may contain TURN credentials
    print(f"wrote {out}")
    return 0


async def _health(args: argparse.Namespace) -> int:
    client = OacSignalingClient(args.base_url, verify_tls=not args.insecure, timeout_s=args.timeout)
    try:
        result = await client.health()
    finally:
        await client.aclose()
    print(json.dumps(result))
    return 0 if result.get("ok") else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="da-avatar-adapter")
    sub = parser.add_subparsers(dest="command", required=True)

    r = sub.add_parser("render-config", help="render an OpenAvatarChat YAML config")
    r.add_argument("--template", default=DEFAULT_TEMPLATE)
    r.add_argument("--output", "-o", default="-")
    r.add_argument("--llm-url", default=os.environ.get("DA_ORCHESTRATOR_LLM_URL", "http://127.0.0.1:8100/llm/v1"))
    r.add_argument("--host", default="0.0.0.0")
    r.add_argument("--port", type=int, default=8282)
    r.add_argument("--concurrent-limit", type=int, default=1)
    r.add_argument("--connection-ttl", type=int, default=900)
    r.add_argument("--avatar-name", default="20250408/sample_data")
    r.add_argument("--avatar-engine", choices=AVATAR_ENGINES, default="liteavatar")
    r.add_argument("--avatar-image", help="conditioning photo path as seen by the FlashHead Lite process")
    r.add_argument("--whole-scene-renderer", choices=WHOLE_SCENE_RENDERERS, default="flashhead",
                   help="renderer for whole-photo album sessions (FlashHead Lite engine only)")
    r.add_argument("--realita-port", type=int, default=int(os.environ.get("DA_REALITA_PORT", DEFAULT_REALITA_PORT)),
                   help="loopback port of the Realita live service (DA_REALITA_PORT)")
    r.add_argument("--realita-pixels", type=int,
                   default=int(os.environ.get("DA_REALITA_PIXELS", DEFAULT_REALITA_PIXELS)),
                   help="Realita canvas pixel budget per frame (DA_REALITA_PIXELS)")
    r.add_argument("--fps", type=int, default=25)
    r.add_argument("--voice", default=os.environ.get("DA_TTS_VOICE", DEFAULT_TTS_VOICE),
                   help="Edge TTS voice (DA_TTS_VOICE)")
    r.add_argument("--rate", default=os.environ.get("DA_TTS_RATE", DEFAULT_TTS_RATE),
                   help="Edge TTS speaking rate as a signed percentage (DA_TTS_RATE)")
    r.add_argument("--pitch", default=os.environ.get("DA_TTS_PITCH", DEFAULT_TTS_PITCH),
                   help="Edge TTS pitch shift in signed hertz (DA_TTS_PITCH)")
    r.add_argument("--split-on-commas", action=argparse.BooleanOptionalAction,
                   help="synthesize each comma-separated clause separately (DA_TTS_SPLIT_ON_COMMAS)")
    r.add_argument("--system-prompt", default=None)
    r.add_argument("--filler-text", default=os.environ.get("DA_LLM_FILLER_TEXT", DEFAULT_FILLER_TEXT),
                   help='spoken right after the user finishes, before the reply; "" disables (DA_LLM_FILLER_TEXT)')
    r.add_argument("--speech-url", default=os.environ.get("DA_SPEECH_URL", ""),
                   help="speech service for the second ASR pass and cloned voices; empty disables (DA_SPEECH_URL)")
    r.add_argument("--cpu", action="store_true", help="run LiteAvatar on CPU")
    r.add_argument("--handlers-dir", default=None,
                   help="bridge handler directory as seen by OAC (e.g. a container mount path)")

    h = sub.add_parser("health", help="probe the OpenAvatarChat HTTP service")
    h.add_argument("--base-url", default=os.environ.get("DA_OAC_BASE_URL", "https://127.0.0.1:8282"))
    h.add_argument("--insecure", action="store_true", help="accept OAC's self-signed certificate")
    h.add_argument("--timeout", type=float, default=5.0)

    args = parser.parse_args(argv)
    if args.command == "render-config":
        return _render(args)
    return asyncio.run(_health(args))


if __name__ == "__main__":
    sys.exit(main())
