#!/usr/bin/env python3
"""Smoke-test / measure the Codex CLI LLM provider without OAC or the GPU.

Usage (after `codex login --device-auth`):
    uv run python scripts/codex_llm_smoke.py --rounds 5 [--model M] [--effort low] [--out FILE]

Reports startup time (app-server spawn + login check) and per-round first-delta / total latency.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import shlex
import statistics
import sys
import time
from pathlib import Path
from typing import Any

from da_orchestrator.config import Settings
from da_orchestrator.providers import ProviderError
from da_orchestrator.providers.codex import CodexAppServerLLM

PROMPTS = [
    "你好，请用一句话介绍一下你自己。",
    "今天适合出去散步吗？简单说说。",
    "给我讲一个很短的冷笑话。",
    "用一句话解释什么是数字人。",
    "推荐一种适合晚上喝的饮品。",
]
PERSONA = "你是一位友好的中文语音助手，回答简短自然。"


def pct(values: list[float], q: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    return round(ordered[min(len(ordered) - 1, round(q * (len(ordered) - 1)))], 1)


async def measure(args: argparse.Namespace) -> dict[str, Any] | None:
    settings = Settings(_env_file=None)
    llm = CodexAppServerLLM(
        codex_bin=settings.codex_bin,
        model=settings.codex_model if args.model is None else args.model,
        effort=settings.codex_effort if args.effort is None else args.effort,
        timeout_s=args.timeout or settings.llm_timeout_s,
        startup_timeout_s=settings.codex_startup_timeout_s,
        codex_home=settings.codex_home, workdir=settings.codex_workdir, extra_args=settings.codex_extra_args,
        command=shlex.split(args.command) if args.command else None,
    )
    result: dict[str, Any] = {"provider": "codex", "model": args.model or settings.codex_model or "(codex default)",
                              "effort": settings.codex_effort if args.effort is None else args.effort, "rounds": []}
    try:
        started = time.perf_counter()
        try:
            await llm.warmup()
        except ProviderError as exc:
            print(f"warmup failed: {exc}", file=sys.stderr)
            return None
        result["startup_ms"] = round((time.perf_counter() - started) * 1000, 1)
        print(f"startup (spawn + initialize + account/read): {result['startup_ms']} ms")
        for i in range(args.rounds):
            prompt = PROMPTS[i % len(PROMPTS)]
            messages = [{"role": "system", "content": PERSONA}, {"role": "user", "content": prompt}]
            t0 = time.perf_counter()
            first: float | None = None
            parts: list[str] = []
            error = None
            try:
                async for delta in llm.stream_chat(messages, max_tokens=256):
                    if first is None:
                        first = (time.perf_counter() - t0) * 1000
                    parts.append(delta)
            except ProviderError as exc:
                error = str(exc)
            total = (time.perf_counter() - t0) * 1000
            row = {"prompt": prompt, "first_delta_ms": None if first is None else round(first, 1),
                   "total_ms": round(total, 1), "chars": len("".join(parts)), "error": error,
                   "reply": "".join(parts)}
            result["rounds"].append(row)
            print(f"[{i + 1}] first={row['first_delta_ms']} ms total={row['total_ms']} ms "
                  f"{'ERROR ' + error if error else row['reply']!r}")
    finally:
        await llm.aclose()
    firsts = [r["first_delta_ms"] for r in result["rounds"] if r["first_delta_ms"] is not None]
    totals = [r["total_ms"] for r in result["rounds"] if not r["error"]]
    result["summary"] = {
        "ok_rounds": len(totals), "first_delta_p50_ms": pct(firsts, 0.5), "first_delta_p95_ms": pct(firsts, 0.95),
        "first_delta_mean_ms": round(statistics.fmean(firsts), 1) if firsts else None,
        "total_p50_ms": pct(totals, 0.5), "total_p95_ms": pct(totals, 0.95),
    }
    print(json.dumps(result["summary"], ensure_ascii=False))
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--rounds", type=int, default=3)
    parser.add_argument("--model", default=None, help="override DA_CODEX_MODEL")
    parser.add_argument("--effort", default=None, help="override DA_CODEX_EFFORT")
    parser.add_argument("--timeout", type=float, default=None, help="override DA_LLM_TIMEOUT_S")
    parser.add_argument("--command", default=None, help=argparse.SUPPRESS)  # e.g. a fake app-server for self-tests
    parser.add_argument("--out", default=None, help="write JSON results to this file")
    args = parser.parse_args()
    result = asyncio.run(measure(args))
    if result is None:
        return 2
    if args.out:
        Path(args.out).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0 if result["summary"]["ok_rounds"] == args.rounds else 1


if __name__ == "__main__":
    sys.exit(main())
