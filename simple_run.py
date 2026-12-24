#!/usr/bin/env python3
"""Service entry point for starting, restarting, stopping, and monitoring the Docker Compose stack.

Uses only the Python standard library and runs with the system Python 3 (3.9+, no uv required), including on the
Mac/Windows machine that runs the desktop client (`client`).

    ./simple_run.py status                  # Container state, orchestrator /readyz, and GPU memory
    ./simple_run.py start [--build]         # Render configuration, start services, and wait for readiness
    ./simple_run.py restart [--build] [oac] # Recreate services; defaults to restarting all services
    ./simple_run.py logs -f oac             # Follow logs (-n lines, --since 10m)
    ./simple_run.py stop | down             # Stop services / stop and remove containers
    ./simple_run.py model [ditto|realita]   # Show or switch the album whole-photo renderer (one command)
    ./simple_run.py client [--server URL]   # Desktop client on this Mac/Windows/Linux desktop (npm ci + Electron)

start and restart reuse scripts/compose_up.sh to render OAC configuration, check weights and certificates,
and apply the Codex overlay when needed. With --build, the locked OAC source is fetched first. Restart
recreates containers and therefore rereads deploy/.env and renders configuration again. Other commands
operate on existing containers in the `digital-avatar` Compose project and do not require a valid .env.
Before disruptive operations, /readyz is checked; active sessions block the operation unless --force is
provided. The --dry-run option only prints the commands.
"""

from __future__ import annotations

import argparse
import http.client
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent
PROJECT = "digital-avatar"  # Top-level `name` in deploy/docker-compose.yml.
SERVICES = ("oac", "orchestrator")  # The orchestrator depends on OAC.
# Album whole-photo renderers of the FlashHead Lite engine (DA_WHOLE_SCENE_RENDERER).
WHOLE_SCENE_MODELS = ("ditto", "flashhead", "realita")
_LOCAL_VLLM_URL = re.compile(r"^https?://(127\.0\.0\.1|localhost):8000(/|$)")
DEFAULT_PORT = 8100
POLL_INTERVAL_S = 2.0
# A crashed or missing container will not recover by waiting; fail immediately and show its logs.
FAILED_STATES = frozenset({"exited", "dead", "restarting", "missing"})


class SimpleRunError(Exception):
    """Expected failure that should be shown without a traceback."""


# --------------------------------------------------------------------------- Configuration


def parse_env_file(text: str) -> dict[str, str]:
    """Parse KEY=VALUE lines, including quotes and export prefixes, without executing the file."""
    values: dict[str, str] = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        value = value.strip()
        if value[:1] in ("'", '"'):
            end = value.find(value[0], 1)
            value = value[1:end] if end > 0 else value[1:]
        else:
            value = value.split(" #", 1)[0].rstrip()
        values[key.strip().removeprefix("export ").strip()] = value
    return values


@dataclass(frozen=True)
class Context:
    root: Path
    env: Mapping[str, str]  # Values are used for the port and non-sensitive display only.
    dry_run: bool = False

    @property
    def env_file(self) -> Path:
        return self.root / "deploy" / ".env"

    @property
    def port(self) -> int:
        try:
            return int(self.env.get("DA_PORT") or DEFAULT_PORT)
        except ValueError:
            return DEFAULT_PORT


@dataclass(frozen=True)
class Stack:
    """What scripts/compose_up.sh runs for a deploy/.env (keep in sync with its Realita block)."""

    renderer: str | None  # whole-photo renderer; None for the LiteAvatar engine
    llm: str  # effective DA_LLM_PROVIDER
    gpu_services: tuple[str, ...]  # optional GPU services that should be running (realita, vllm, speech)
    vllm_paused: bool  # local vLLM shares DA_REALITA_GPU and is left out while Realita runs


def effective_stack(env: Mapping[str, str]) -> Stack:
    flashhead = (env.get("DA_AVATAR_ENGINE") or "liteavatar") == "flashhead-lite"
    renderer = (env.get("DA_WHOLE_SCENE_RENDERER") or "ditto") if flashhead else None
    llm = env.get("DA_LLM_PROVIDER") or "mock"
    local_llm = "local-llm" in [p.strip() for p in (env.get("COMPOSE_PROFILES") or "").split(",")]
    services: list[str] = []
    paused = False
    if renderer == "realita":
        services.append("realita")
        if local_llm and (env.get("DA_LLM_GPU") or "1") == (env.get("DA_REALITA_GPU") or "0"):
            local_llm, paused = False, True
            if llm == "openai" and _LOCAL_VLLM_URL.match(env.get("DA_LLM_BASE_URL") or ""):
                llm = env.get("DA_REALITA_LLM_PROVIDER") or "codex"
    if local_llm:
        services.append("vllm")
    if env.get("DA_SPEECH_URL"):  # services/speech; scripts/compose_up.sh adds its profile
        services.append("speech")
    return Stack(renderer, llm, tuple(services), paused)


def set_env_value(path: Path, key: str, value: str) -> None:
    """Replace the last ``KEY=`` assignment in deploy/.env (or append one), keeping every other line."""
    lines = path.read_text(encoding="utf-8").splitlines()
    pattern = re.compile(rf"^\s*(export\s+)?{re.escape(key)}\s*=")
    matches = [i for i, line in enumerate(lines) if pattern.match(line)]
    if matches:
        lines[matches[-1]] = f"{key}={value}"
    else:
        lines.append(f"{key}={value}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def load_env(root: Path) -> dict[str, str]:
    try:
        return parse_env_file((root / "deploy" / ".env").read_text(encoding="utf-8"))
    except OSError:
        return {}


# --------------------------------------------------------------------------- External commands


def say(message: str = "") -> None:
    print(message, flush=True)


def warn(message: str) -> None:
    print(f"⚠ {message}", file=sys.stderr, flush=True)


def fail(message: str) -> None:
    print(f"✘ {message}", file=sys.stderr, flush=True)


def compose(*args: str) -> list[str]:
    """Operate on existing containers by project name without reading Compose files."""
    return ["docker", "compose", "-p", PROJECT, *args]


def run_streaming(cmd: Sequence[str], *, cwd: Path | None = None) -> int:
    try:
        return subprocess.run(list(cmd), cwd=cwd, check=False).returncode
    except FileNotFoundError as exc:
        raise SimpleRunError(f"找不到命令: {cmd[0]}") from exc


def capture(cmd: Sequence[str], *, timeout: float = 30.0) -> tuple[int, str, str]:
    try:
        done = subprocess.run(list(cmd), capture_output=True, text=True, timeout=timeout, check=False)
    except FileNotFoundError as exc:
        raise SimpleRunError(f"找不到命令: {cmd[0]}") from exc
    except subprocess.TimeoutExpired as exc:
        raise SimpleRunError(f"命令超时（{timeout:g}s）: {shlex.join(cmd[:4])}") from exc
    return done.returncode, done.stdout, done.stderr


def step(ctx: Context, cmd: Sequence[str]) -> int:
    """Print and execute a state-changing command, or only print it in dry-run mode."""
    say(f"{'[dry-run] ' if ctx.dry_run else ''}$ {shlex.join(cmd)}")
    return 0 if ctx.dry_run else run_streaming(cmd, cwd=ctx.root)


_NO_PROXY_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def fetch_readyz(port: int, timeout: float = 3.0) -> dict[str, Any] | None:
    """Read orchestrator /readyz directly from localhost, bypassing http_proxy."""
    try:
        with _NO_PROXY_OPENER.open(f"http://127.0.0.1:{port}/readyz", timeout=timeout) as resp:
            data = json.load(resp)
    except (OSError, ValueError, http.client.HTTPException):
        return None
    return data if isinstance(data, dict) else None


@dataclass(frozen=True)
class ServerProbe:
    readyz: dict[str, Any] | None
    dev_origin_allowed: bool | None  # CORS for the Vite dev origin; None when unknown


DEV_ORIGIN = "http://127.0.0.1:1420"  # apps/desktop Vite dev server (npm run electron:dev)


def probe_server(base_url: str, timeout: float = 3.0) -> ServerProbe:
    """/readyz of a (remote) orchestrator and whether it accepts the desktop dev-mode origin, bypassing proxies."""
    readyz = None
    try:
        with _NO_PROXY_OPENER.open(f"{base_url}/readyz", timeout=timeout) as resp:
            data = json.load(resp)
        readyz = data if isinstance(data, dict) else None
    except (OSError, ValueError, http.client.HTTPException):
        pass
    allowed = None
    if readyz is not None:
        request = urllib.request.Request(f"{base_url}/v1/sessions", method="OPTIONS", headers={
            "Origin": DEV_ORIGIN, "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "authorization,content-type"})
        try:
            with _NO_PROXY_OPENER.open(request, timeout=timeout) as resp:
                allowed = resp.headers.get("Access-Control-Allow-Origin") in (DEV_ORIGIN, "*")
        except urllib.error.HTTPError:
            allowed = False
        except (OSError, http.client.HTTPException):
            allowed = None
    return ServerProbe(readyz, allowed)


# --------------------------------------------------------------------------- State collection


@dataclass(frozen=True)
class ServiceStatus:
    service: str
    state: str  # running / exited / restarting / missing ...
    health: str  # healthy / unhealthy / starting; empty when no health check is configured
    status: str  # Human-readable Docker status, e.g. "Up 5 minutes (healthy)"
    image: str
    container: str

    @classmethod
    def missing(cls, service: str) -> ServiceStatus:
        return cls(service, "missing", "", "未创建", "", "")

    @property
    def ok(self) -> bool:
        return self.state == "running" and self.health in ("", "healthy")

    @property
    def label(self) -> str:
        return f"{self.state}/{self.health}" if self.health else self.state


@dataclass(frozen=True)
class GpuInfo:
    index: int
    name: str
    memory_used_mib: int
    memory_total_mib: int
    utilization_pct: int


@dataclass(frozen=True)
class Snapshot:
    services: list[ServiceStatus]
    readyz: dict[str, Any] | None
    gpus: list[GpuInfo]

    @property
    def ready(self) -> bool:
        return self.readyz is not None and self.readyz.get("status") == "ok"

    @property
    def ok(self) -> bool:
        return all(s.ok for s in self.services) and self.ready

    def by_name(self) -> dict[str, ServiceStatus]:
        return {s.service: s for s in self.services}

    def to_json(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "services": [{**asdict(s), "ok": s.ok} for s in self.services],
            "readyz": self.readyz,
            "gpus": [asdict(g) for g in self.gpus],
        }


def parse_ps_json(text: str) -> list[dict[str, Any]]:
    """Accept both JSON arrays and newline-delimited JSON from docker compose ps."""
    text = text.strip()
    if not text:
        return []
    try:
        if text.startswith("["):
            rows = json.loads(text)
        else:
            rows = [json.loads(line) for line in text.splitlines() if line.strip()]
    except json.JSONDecodeError as exc:
        raise SimpleRunError(f"无法解析 docker compose ps 的输出: {exc}") from exc
    return [row for row in rows if isinstance(row, dict)]


def list_services(names: Sequence[str] = SERVICES) -> list[ServiceStatus]:
    rc, out, err = capture(compose("ps", "-a", "--format", "json"))
    if rc != 0:
        raise SimpleRunError(f"docker compose ps 失败: {(err or out).strip()}")
    found: dict[str, ServiceStatus] = {}
    for row in parse_ps_json(out):
        name = str(row.get("Service") or "")
        if name not in names:
            continue
        item = ServiceStatus(
            name,
            str(row.get("State") or ""),
            str(row.get("Health") or ""),
            str(row.get("Status") or ""),
            str(row.get("Image") or ""),
            str(row.get("Name") or ""),
        )
        # During recreation, an old container may briefly remain; prefer the running one.
        if name not in found or item.state == "running":
            found[name] = item
    return [found.get(name) or ServiceStatus.missing(name) for name in names]


def query_gpus() -> list[GpuInfo]:
    """Read memory and utilization for each GPU; return an empty list if nvidia-smi is unavailable."""
    query = "--query-gpu=index,name,memory.used,memory.total,utilization.gpu"
    try:
        rc, out, _ = capture(["nvidia-smi", query, "--format=csv,noheader,nounits"], timeout=5.0)
    except SimpleRunError:
        return []
    if rc != 0:
        return []
    gpus: list[GpuInfo] = []
    for line in out.splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) != 5:
            continue
        try:
            gpus.append(GpuInfo(int(parts[0]), parts[1], int(parts[2]), int(parts[3]), int(parts[4])))
        except ValueError:
            continue
    return gpus


def expected_services(ctx: Context) -> tuple[str, ...]:
    """Core services plus the GPU services this configuration runs (realita / vllm)."""
    return (*SERVICES, *effective_stack(ctx.env).gpu_services)


def take_snapshot(ctx: Context, *, gpus: bool = True, names: Sequence[str] | None = None) -> Snapshot:
    services = list_services(tuple(dict.fromkeys((*expected_services(ctx), *(names or ())))))
    return Snapshot(services, fetch_readyz(ctx.port), query_gpus() if gpus else [])


# --------------------------------------------------------------------------- Display


class Painter:
    def __init__(self, enabled: bool) -> None:
        self.enabled = enabled

    def __call__(self, text: str, code: str) -> str:
        return f"\033[{code}m{text}\033[0m" if self.enabled else text


GREEN, YELLOW, RED, BOLD, DIM = "32", "33", "31", "1", "2"


def describe_readyz(ready: dict[str, Any] | None, port: int) -> str:
    if ready is None:
        return f"不可达（http://127.0.0.1:{port}/readyz 无响应）"
    engine = ready.get("avatar_engine")
    engine_ok = isinstance(engine, dict) and bool(engine.get("ok"))
    return (
        f"{ready.get('status', '?')} · 数字人引擎 {'ok' if engine_ok else '不可达'}"
        f" · 会话 {ready.get('sessions', '?')}/{ready.get('max_sessions', '?')}"
    )


def short_image(image: str) -> str:
    """Abbreviate pinned digests (``repo@sha256:<64 hex>``) for the status table."""
    return re.sub(r"@sha256:([0-9a-f]{12})[0-9a-f]{52}", r"@sha256:\1…", image)


def format_status(ctx: Context, snap: Snapshot, *, color: bool) -> str:
    paint = Painter(color)
    lines = [paint(f"DigitalAvatar 服务状态  {datetime.now():%Y-%m-%d %H:%M:%S}", BOLD)]
    stack = effective_stack(ctx.env)
    info = [f"整图={stack.renderer}"] if stack.renderer else []
    if ctx.env.get("DA_LLM_PROVIDER") or stack.llm != "mock":
        info.append(f"LLM={stack.llm}" + ("（本地 vLLM 让出 GPU 给 Realita）" if stack.vllm_paused else ""))
    if ctx.env.get("DA_VLM_PROVIDER"):
        info.append(f"VLM={ctx.env['DA_VLM_PROVIDER']}")
    if ctx.env.get("DA_PUBLIC_BASE_URL"):
        info.append(f"客户端入口 {ctx.env['DA_PUBLIC_BASE_URL']}")
    if info:
        lines.append("配置  " + "  ".join(info))
    lines.append("")

    header = ("SERVICE", "STATE", "HEALTH", "STATUS", "IMAGE")
    rows = [(s.service, s.state, s.health or "-", s.status or "-", short_image(s.image) or "-") for s in snap.services]
    widths = [max(len(row[i]) for row in (header, *rows)) for i in range(len(header))]
    # No zip(strict=): this script also runs on macOS's system Python 3.9 (`client`); lengths match by construction.
    lines.append(("  " + paint("  ".join(h.ljust(w) for h, w in zip(header, widths)), DIM)).rstrip())  # noqa: B905
    health_colors = {"healthy": GREEN, "starting": YELLOW, "unhealthy": RED, "-": DIM}
    for svc, row in zip(snap.services, rows):  # noqa: B905
        cells = [cell.ljust(w) for cell, w in zip(row, widths)]  # noqa: B905
        cells[1] = paint(cells[1], GREEN if svc.state == "running" else RED)
        cells[2] = paint(cells[2], health_colors.get(row[2], RED))
        lines.append(("  " + "  ".join(cells)).rstrip())
    lines.append("")

    lines.append("就绪  " + paint(describe_readyz(snap.readyz, ctx.port), GREEN if snap.ready else YELLOW))
    for gpu in snap.gpus:
        name = gpu.name.removeprefix("NVIDIA ").removeprefix("GeForce ")
        used, total = gpu.memory_used_mib / 1024, gpu.memory_total_mib / 1024
        lines.append(f"GPU{gpu.index}  {name}  显存 {used:.1f}/{total:.1f} GiB  利用率 {gpu.utilization_pct}%")
    lines.append("")

    if snap.ok:
        lines.append(paint("✔ 全部正常", GREEN))
    else:
        problems = [f"{s.service}({s.label})" for s in snap.services if not s.ok]
        if not snap.ready:
            problems.append("readyz")
        lines.append(paint("✘ 存在异常: " + ", ".join(problems), RED))
        if all(s.state in ("missing", "exited") for s in snap.services):
            lines.append("  服务未运行？执行 ./simple_run.py start")
    return "\n".join(lines)


def use_color() -> bool:
    return sys.stdout.isatty() and "NO_COLOR" not in os.environ


# --------------------------------------------------------------------------- Readiness and session protection


def show_logs_tail(ctx: Context, service: str, lines: int = 30) -> None:
    say(f"--- {service} 最近 {lines} 行日志 ---")
    run_streaming(compose("logs", "--tail", str(lines), service), cwd=ctx.root)


def wait_ready(ctx: Context, targets: Sequence[str], timeout: float) -> bool:
    """Wait for healthy target containers and, when running, an OK orchestrator /readyz."""
    started = time.monotonic()
    seen: dict[str, str] = {}
    say(f"→ 等待服务就绪（最长 {timeout:g}s）…")
    while True:
        snap = take_snapshot(ctx, gpus=False, names=targets)
        elapsed = time.monotonic() - started
        by_name = snap.by_name()
        readyz_text = describe_readyz(snap.readyz, ctx.port)
        observed = {name: by_name[name].label for name in targets}
        observed["readyz"] = readyz_text
        for name, text in observed.items():
            if seen.get(name) != text:
                seen[name] = text
                say(f"  [{elapsed:5.1f}s] {name}: {text}")

        crashed = [name for name in targets if by_name[name].state in FAILED_STATES]
        if crashed:
            fail(f"服务异常退出或未创建: {', '.join(crashed)}")
            for name in crashed:
                show_logs_tail(ctx, name)
            return False
        containers_ok = all(by_name[name].ok for name in targets)
        if containers_ok and (snap.ready or not by_name["orchestrator"].ok):
            say(f"✔ 就绪（用时 {elapsed:.0f}s）")
            return True
        if elapsed >= timeout:
            waiting = [name for name in targets if not by_name[name].ok]
            if waiting:
                fail(f"等待超时（{timeout:g}s），未就绪: {', '.join(waiting)}")
            else:
                fail(f"等待超时（{timeout:g}s）：容器已运行，但 /readyz 仍为 {readyz_text}")
                waiting = ["orchestrator"]
            for name in waiting:
                show_logs_tail(ctx, name)
            return False
        time.sleep(POLL_INTERVAL_S)


def guard_active_sessions(ctx: Context, action: str, force: bool) -> bool:
    """Block disruptive operations during active sessions unless --force is given."""
    sessions = (fetch_readyz(ctx.port) or {}).get("sessions")
    if not isinstance(sessions, int) or sessions <= 0:
        return True
    message = f"检测到 {sessions} 个活动会话（来自 /readyz），{action}会中断当前通话。"
    if force:
        warn(f"{message}已指定 --force，继续。")
    elif ctx.dry_run:
        warn(f"{message}真实执行需要加 --force。")
    else:
        fail(f"{message}确认后加 --force 重试。")
        return False
    return True


# --------------------------------------------------------------------------- Subcommands


def cmd_up(ctx: Context, args: argparse.Namespace, *, recreate: bool) -> int:
    if not ctx.env_file.is_file():
        raise SimpleRunError(
            "缺少 deploy/.env：先执行 `cp deploy/.env.example deploy/.env` 并填写密钥（见 docs/deployment.md）"
        )
    if recreate or args.build:
        action = "重启服务" if recreate else "重建镜像并更新容器"
        if not guard_active_sessions(ctx, action, args.force):
            return 1
    flags = ["--build"] if args.build else []
    if recreate:
        # --force-recreate also recreates dependencies; --no-deps limits this when a service is specified.
        flags += ["--force-recreate", *(["--no-deps"] if args.services else [])]
    rc = step(ctx, ["bash", "scripts/compose_up.sh", *flags, *args.services])
    if rc != 0:
        fail(f"scripts/compose_up.sh 失败（退出码 {rc}）")
        return rc
    if ctx.dry_run or args.no_wait:
        return 0
    return 0 if wait_ready(ctx, args.services or expected_services(ctx), args.timeout) else 1


def cmd_start(ctx: Context, args: argparse.Namespace) -> int:
    return cmd_up(ctx, args, recreate=False)


def cmd_restart(ctx: Context, args: argparse.Namespace) -> int:
    return cmd_up(ctx, args, recreate=True)


def cmd_stop(ctx: Context, args: argparse.Namespace) -> int:
    if not guard_active_sessions(ctx, "停止服务", args.force):
        return 1
    return step(ctx, compose("stop", *args.services))


def cmd_down(ctx: Context, args: argparse.Namespace) -> int:
    if not guard_active_sessions(ctx, "停止并删除容器", args.force):
        return 1
    return step(ctx, compose("down"))


def describe_stack(stack: Stack) -> str:
    gpu = "、".join(stack.gpu_services) or "无"
    paused = "，本地 vLLM 暂停" if stack.vllm_paused else ""
    return f"整图渲染器 {stack.renderer}，LLM {stack.llm}{paused}，GPU 服务 {gpu}"


def cmd_model(ctx: Context, args: argparse.Namespace) -> int:
    """Show or switch the album whole-photo renderer with everything it implies (GPU services, LLM fallback)."""
    current = effective_stack(ctx.env)
    if args.model is None:
        if current.renderer is None:
            say("当前引擎为 LiteAvatar（DA_AVATAR_ENGINE），没有相册整图渲染器。")
        else:
            say(f"当前：{describe_stack(current)}")
        say(f"切换：./simple_run.py model {{{'|'.join(WHOLE_SCENE_MODELS)}}}")
        return 0
    if not ctx.env_file.is_file():
        raise SimpleRunError("缺少 deploy/.env：先执行 `cp deploy/.env.example deploy/.env` 并填写密钥")
    if current.renderer is None:
        raise SimpleRunError(
            "整图渲染器只用于 FlashHead Lite 引擎：先在 deploy/.env 设置 DA_AVATAR_ENGINE=flashhead-lite")
    if args.model == "realita" and not ctx.env.get("DA_REALITA_ROOT"):
        raise SimpleRunError("realita 需要在 deploy/.env 设置 DA_REALITA_ROOT（准备步骤见 docs/realita-live.md）")
    target_env = {**ctx.env, "DA_WHOLE_SCENE_RENDERER": args.model}
    target = effective_stack(target_env)
    if current.renderer == args.model:
        say(f"已是 {args.model}：{describe_stack(target)}。确保服务在运行…")
        flags: list[str] = []
    else:
        if not guard_active_sessions(ctx, f"切换到 {args.model}", args.force):
            return 1
        say(f"切换：{describe_stack(current)}")
        say(f"  →  {describe_stack(target)}")
        if ctx.dry_run:
            say(f"[dry-run] 将在 deploy/.env 设置 DA_WHOLE_SCENE_RENDERER={args.model}")
        else:
            set_env_value(ctx.env_file, "DA_WHOLE_SCENE_RENDERER", args.model)
        # Recreate everything: OAC rereads its rendered config, the orchestrator its LLM provider.
        flags = ["--force-recreate"]
    rc = step(ctx, ["bash", "scripts/compose_up.sh", *flags])
    if rc != 0:
        fail(f"scripts/compose_up.sh 失败（退出码 {rc}）")
        return rc
    if ctx.dry_run or args.no_wait:
        return 0
    switched = Context(root=ctx.root, env=target_env, dry_run=ctx.dry_run)
    return 0 if wait_ready(switched, expected_services(switched), args.timeout) else 1


MIN_NODE = (22, 12)
_NODE_VERSION = re.compile(r"^v?(\d+)\.(\d+)")


def has_display() -> bool:
    """Electron needs a desktop session; headless Linux servers have none (macOS and Windows always do)."""
    if not sys.platform.startswith("linux"):
        return True
    return bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))


def cmd_client(ctx: Context, args: argparse.Namespace) -> int:
    """Install dependencies when needed and start the Electron desktop client against an orchestrator."""
    desktop = ctx.root / "apps" / "desktop"
    env_local = desktop / ".env.local"
    if not (desktop / "package.json").is_file():
        raise SimpleRunError(f"找不到桌面端工程 {desktop}")
    saved = parse_env_file(env_local.read_text(encoding="utf-8")) if env_local.is_file() else {}
    server = (args.server or saved.get("VITE_ORCHESTRATOR_URL") or ctx.env.get("DA_PUBLIC_BASE_URL") or "").rstrip("/")
    if not re.fullmatch(r"https?://[^/\s?#]+(/[^\s?#]*)?", server):
        raise SimpleRunError("不知道服务器地址：加 --server http://<服务器 IP>:8100（会记在 apps/desktop/.env.local）")
    if not has_display():
        raise SimpleRunError(
            "这台机器没有图形界面（DISPLAY / WAYLAND_DISPLAY 为空）。在 Mac / Windows 的仓库副本里运行："
            f"./simple_run.py client --server {server}")
    npm, node = shutil.which("npm"), shutil.which("node")
    if npm is None or node is None:
        raise SimpleRunError(f"需要 Node.js ≥ {MIN_NODE[0]}.{MIN_NODE[1]}（含 npm）：https://nodejs.org/")
    rc, out, _ = capture([node, "--version"], timeout=10.0)
    match = _NODE_VERSION.match(out.strip())
    if rc != 0 or match is None or (int(match.group(1)), int(match.group(2))) < MIN_NODE:
        raise SimpleRunError(f"Node.js 版本 {out.strip() or '未知'} 过旧，需要 ≥ {MIN_NODE[0]}.{MIN_NODE[1]}")

    if args.pull:
        rc = step(ctx, ["git", "pull", "--ff-only"])
        if rc != 0:
            fail("git pull 失败（本地有未提交或分叉的提交？）")
            return rc
    if args.server and saved.get("VITE_ORCHESTRATOR_URL") != server:
        if ctx.dry_run:
            say(f"[dry-run] 将在 apps/desktop/.env.local 设置 VITE_ORCHESTRATOR_URL={server}")
        else:
            if not env_local.is_file():
                header = "# Written by ./simple_run.py client --server; no tokens here.\n"
                env_local.write_text(header, encoding="utf-8")
            set_env_value(env_local, "VITE_ORCHESTRATOR_URL", server)
        say("提示：客户端「设置」里保存过的服务器地址优先于这里的默认值；"
            "访问令牌在「设置」中填写（服务器 deploy/.env 的 DA_CLIENT_ACCESS_TOKENS 之一）。")

    probe = probe_server(server)
    if probe.readyz is None:
        warn(f"连不上服务器 {server}/readyz：先在服务器上执行 ./simple_run.py status；客户端仍会启动")
    else:
        say(f"服务器 {server}：{describe_readyz(probe.readyz, 0)}")
        if not args.app and probe.dev_origin_allowed is False:
            warn(f"服务器的 DA_CORS_ORIGINS 未包含开发模式来源 {DEV_ORIGIN}，会话会被拒绝。"
                 "在服务器追加后重启编排器，或改用 --app")

    lock, installed = ctx.root / "package-lock.json", ctx.root / "node_modules" / ".package-lock.json"
    if args.pull or not installed.is_file() or (lock.is_file() and lock.stat().st_mtime > installed.stat().st_mtime):
        rc = step(ctx, [npm, "ci"])
        if rc != 0:
            fail("npm ci 失败")
            return rc
    extra = [arg for arg in args.electron_args if arg != "--"]
    if args.app:
        # Packaged layout (app://desktop origin), the same code an installer would ship.
        rc = step(ctx, [npm, "run", "build", "-w", "apps/desktop"])
        if rc != 0:
            fail("桌面端构建失败")
            return rc
        return step(ctx, [npm, "start", "-w", "apps/desktop", *(["--", *extra] if extra else [])])
    return step(ctx, [npm, "run", "electron:dev", "-w", "apps/desktop", *(["--", *extra] if extra else [])])


def cmd_status(ctx: Context, args: argparse.Namespace) -> int:
    if not args.watch:
        snap = take_snapshot(ctx)
        if args.json:
            say(json.dumps(snap.to_json(), ensure_ascii=False, indent=2))
        else:
            say(format_status(ctx, snap, color=use_color()))
        return 0 if snap.ok else 1
    try:
        while True:
            snap = take_snapshot(ctx)
            if sys.stdout.isatty():
                print("\033[H\033[2J", end="")
            say(format_status(ctx, snap, color=use_color()))
            say(f"\n每 {args.interval:g}s 刷新，Ctrl-C 退出")
            time.sleep(args.interval)
    except KeyboardInterrupt:
        return 0


def cmd_logs(ctx: Context, args: argparse.Namespace) -> int:
    cmd = compose("logs", "--tail", args.tail)
    if args.follow:
        cmd.append("--follow")
    if args.since:
        cmd += ["--since", args.since]
    if args.timestamps:
        cmd.append("--timestamps")
    try:
        return run_streaming([*cmd, *args.services], cwd=ctx.root)
    except KeyboardInterrupt:
        return 0 if args.follow else 130


# --------------------------------------------------------------------------- Command line


def service_name(value: str) -> str:
    if value not in SERVICES:
        raise argparse.ArgumentTypeError(f"未知服务 {value!r}，可选: {', '.join(SERVICES)}")
    return value


def positive_float(value: str) -> float:
    try:
        number = float(value)
    except ValueError:
        number = 0.0
    if number <= 0:
        raise argparse.ArgumentTypeError("应为大于 0 的数字")
    return number


def tail_lines(value: str) -> str:
    if value != "all" and not value.isdigit():
        raise argparse.ArgumentTypeError("应为非负整数或 all")
    return value


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="simple_run.py",
        description="DigitalAvatar 服务入口：启动 / 重启 / 停止 / 监控 Docker Compose 服务栈。不带命令等同于 status。",
        epilog=(
            f"服务名: {', '.join(SERVICES)}。vLLM / Realita 按 deploy/.env 一并启动和检查；"
            "coturn 档位未纳入，仍用 scripts/compose_up.sh --profile turn。"
        ),
    )
    sub = parser.add_subparsers(dest="command", metavar="<命令>")

    mutating = argparse.ArgumentParser(add_help=False)
    mutating.add_argument("--dry-run", action="store_true", help="只打印将执行的命令，不执行")
    mutating.add_argument("--force", action="store_true", help="存在活动会话时仍然继续（会中断通话）")
    waiting = argparse.ArgumentParser(add_help=False)
    waiting.add_argument("--no-wait", action="store_true", help="不等待服务就绪")
    waiting.add_argument(
        "--timeout", type=positive_float, default=300.0, metavar="秒", help="等待就绪的最长时间（默认 300）"
    )
    services = argparse.ArgumentParser(add_help=False)
    services.add_argument("services", nargs="*", type=service_name, default=[], metavar="服务", help="默认全部")

    for name, handler, text in (
        ("start", cmd_start, "渲染配置并启动服务（已在运行且配置未变的容器不受影响）"),
        ("restart", cmd_restart, "重新创建并重启服务，使 deploy/.env、配置模板和新镜像生效"),
    ):
        p = sub.add_parser(name, parents=[mutating, waiting, services], help=text, description=text)
        p.add_argument("--build", action="store_true", help="先构建镜像（修改 oac_handlers / 编排器代码后使用）")
        p.set_defaults(handler=handler)

    p = sub.add_parser("stop", parents=[mutating, services], help="停止服务（保留容器）")
    p.set_defaults(handler=cmd_stop)
    p = sub.add_parser("down", parents=[mutating], help="停止并删除容器（镜像与挂载数据保留）")
    p.set_defaults(handler=cmd_down)

    text = "查看或切换相册整图的后台模型：ditto / flashhead / realita（Realita 占用 GPU0 时本地 vLLM 自动暂停）"
    p = sub.add_parser("model", parents=[mutating], help=text, description=text + "。切换会重建服务并等待就绪。")
    p.add_argument("model", nargs="?", choices=WHOLE_SCENE_MODELS, help="不填则显示当前模型")
    p.add_argument("--no-wait", action="store_true", help="不等待服务就绪")
    # Realita loads and warms up in ~2 min; a first start also encodes its prompts (~4 min).
    p.add_argument("--timeout", type=positive_float, default=900.0, metavar="秒", help="等待就绪的最长时间（默认 900）")
    p.set_defaults(handler=cmd_model)

    text = "在本机（Mac / Windows / 有桌面的 Linux）启动桌面客户端：按需 npm ci，然后打开 Electron 窗口"
    p = sub.add_parser("client", help=text, description=text + "。-- 之后的参数传给 Electron。")
    p.add_argument("--server", metavar="URL",
                   help="编排器地址，如 http://10.224.170.199:8100；记在 apps/desktop/.env.local")
    p.add_argument("--app", action="store_true", help="先构建再以打包方式运行（app://desktop），不用 Vite 开发服务器")
    p.add_argument("--pull", action="store_true", help="先 git pull --ff-only 并重新安装依赖")
    p.add_argument("--dry-run", action="store_true", help="只打印将执行的命令，不执行")
    p.add_argument("electron_args", nargs=argparse.REMAINDER, metavar="-- 参数",
                   help="传给 Electron，如 -- --no-sandbox")
    p.set_defaults(handler=cmd_client)

    p = sub.add_parser("status", help="容器状态、/readyz、GPU 显存；有异常时退出码为 1")
    p.add_argument("--json", action="store_true", help="输出 JSON")
    p.add_argument("--watch", action="store_true", help="持续刷新，Ctrl-C 退出")
    p.add_argument("--interval", type=positive_float, default=3.0, metavar="秒", help="--watch 的刷新间隔（默认 3）")
    p.set_defaults(handler=cmd_status)

    p = sub.add_parser("logs", parents=[services], help="查看日志（-f 跟随，--since 10m 限定时间）")
    p.add_argument("-f", "--follow", action="store_true", help="持续跟随")
    p.add_argument("-n", "--tail", type=tail_lines, default="100", metavar="行数", help="最近行数（默认 100）")
    p.add_argument("--since", metavar="时间", help="只显示此时间之后的日志，如 10m、2h 或 2026-01-01T08:00:00")
    p.add_argument("-t", "--timestamps", action="store_true", help="显示时间戳")
    p.set_defaults(handler=cmd_logs)
    return parser


def main(argv: Sequence[str] | None = None, *, root: Path = ROOT) -> int:
    args = build_parser().parse_args(list(sys.argv[1:] if argv is None else argv) or ["status"])
    ctx = Context(root=root, env=load_env(root), dry_run=getattr(args, "dry_run", False))
    handler: Callable[[Context, argparse.Namespace], int] = args.handler
    try:
        return handler(ctx, args)
    except SimpleRunError as exc:
        fail(str(exc))
        return 1
    except KeyboardInterrupt:
        fail("已中断")
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
