"""`da-avatar-adapter` command line: render OAC configs and probe the avatar engine."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

from da_avatar_adapter.config_render import (
    DEFAULT_TEMPLATE,
    OAC_HANDLERS_DIR,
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
        options = RenderOptions(
            orchestrator_llm_url=args.llm_url,
            host=args.host,
            port=args.port,
            concurrent_limit=args.concurrent_limit,
            connection_ttl_s=args.connection_ttl,
            avatar_name=args.avatar_name,
            fps=args.fps,
            use_gpu=not args.cpu,
            tts_voice=args.voice,
            system_prompt=args.system_prompt,
            turn_config=parse_turn_config(os.environ.get("DA_OAC_TURN_CONFIG_JSON")),
            handlers_dir=Path(args.handlers_dir) if args.handlers_dir else OAC_HANDLERS_DIR,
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
    r.add_argument("--fps", type=int, default=25)
    r.add_argument("--voice", default="zh-CN-XiaoxiaoNeural")
    r.add_argument("--system-prompt", default=None)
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
