"""Behavior tests for simple_run.py using fakes instead of real services."""

from __future__ import annotations

import importlib.util
import json
import os
import sys
import time
from collections.abc import Callable
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest
import yaml

REPO = Path(__file__).resolve().parents[1]

READY: dict[str, Any] = {"status": "ok", "avatar_engine": {"ok": True}, "sessions": 0, "max_sessions": 1}
GPU_LINE = "0, NVIDIA GeForce RTX 5090, 1024, 32768, 5\n"


def compose(*args: str) -> list[str]:
    return ["docker", "compose", "-p", "digital-avatar", *args]


def compose_up(*flags: str) -> list[str]:
    return ["bash", "scripts/compose_up.sh", *flags]


@pytest.fixture(scope="module")
def sr() -> ModuleType:
    spec = importlib.util.spec_from_file_location("simple_run", REPO / "simple_run.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["simple_run"] = module  # Required for dataclass string-annotation resolution.
    spec.loader.exec_module(module)
    return module


class FakeHost:
    """Fakes for Docker, nvidia-smi, and /readyz; sleep advances a fake clock and invokes on_tick."""

    def __init__(self, sr: ModuleType, root: Path) -> None:
        self.sr = sr
        self.root = root
        self.now = 0.0
        healthy = ("running", "healthy")
        self.states: dict[str, tuple[str, str]] = {"oac": healthy, "orchestrator": healthy}
        self.readyz: dict[str, Any] | None = dict(READY)
        self.has_nvidia_smi = True
        self.stream_rc = 0
        self.streamed: list[tuple[list[str], Path | None]] = []
        self.ps_calls = 0
        self.ps_failure: str | None = None
        self.ports: list[int] = []
        self.on_tick: Callable[[float], None] | None = None
        self.node_version = "v22.12.0\n"

    @property
    def env_file(self) -> Path:
        return self.root / "deploy" / ".env"

    def commands(self) -> list[list[str]]:
        return [cmd for cmd, _ in self.streamed]

    def ps_output(self) -> str:
        rows = [
            {
                "Service": name,
                "State": state,
                "Health": health,
                "Status": f"{state} ({health})" if health else state,
                "Image": f"da-{name}:dev",
                "Name": f"digital-avatar-{name}-1",
            }
            for name, (state, health) in self.states.items()
        ]
        return "\n".join(json.dumps(row) for row in rows)  # Compose v2 emits newline-delimited JSON.

    def run_streaming(self, cmd: list[str], *, cwd: Path | None = None) -> int:
        self.streamed.append((list(cmd), cwd))
        return self.stream_rc

    def capture(self, cmd: list[str], *, timeout: float = 30.0) -> tuple[int, str, str]:
        if cmd[0] == "nvidia-smi":
            if not self.has_nvidia_smi:
                raise self.sr.SimpleRunError("找不到命令: nvidia-smi")
            return 0, GPU_LINE, ""
        if cmd[1:] == ["--version"]:
            return 0, self.node_version, ""
        assert cmd == compose("ps", "-a", "--format", "json")
        self.ps_calls += 1
        if self.ps_failure:
            return 1, "", self.ps_failure
        return 0, self.ps_output(), ""

    def fetch_readyz(self, port: int, timeout: float = 3.0) -> dict[str, Any] | None:
        self.ports.append(port)
        return self.readyz

    def sleep(self, seconds: float) -> None:
        self.now += seconds
        if self.on_tick:
            self.on_tick(self.now)


@pytest.fixture
def host(sr: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FakeHost:
    fake = FakeHost(sr, tmp_path)
    fake.env_file.parent.mkdir()
    fake.env_file.write_text(
        "DA_LLM_PROVIDER=codex\nDA_PORT=9123\nDA_PUBLIC_BASE_URL=https://avatar.example.test\nDA_API_KEY=do-not-print\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(sr, "run_streaming", fake.run_streaming)
    monkeypatch.setattr(sr, "capture", fake.capture)
    monkeypatch.setattr(sr, "fetch_readyz", fake.fetch_readyz)
    monkeypatch.setattr(sr, "time", SimpleNamespace(monotonic=lambda: fake.now, sleep=fake.sleep))
    return fake


def run(sr: ModuleType, host: FakeHost, *argv: str) -> int:
    code: int = sr.main(list(argv), root=host.root)
    return code


# --------------------------------------------------------------------------- Parsing


def test_parse_env_file(sr: ModuleType) -> None:
    text = "\n".join(
        ["# comment", "", "A=1", "export B='two words'", 'C="x # kept"', "D=plain # dropped", "E=", "not a pair"]
    )
    assert sr.parse_env_file(text) == {"A": "1", "B": "two words", "C": "x # kept", "D": "plain", "E": ""}


def test_parse_ps_json_accepts_array_and_one_object_per_line(sr: ModuleType) -> None:
    rows = [{"Service": "oac"}, {"Service": "orchestrator"}]
    assert sr.parse_ps_json(json.dumps(rows)) == rows
    assert sr.parse_ps_json("\n".join(json.dumps(r) for r in rows) + "\n") == rows
    assert sr.parse_ps_json(" \n") == []
    with pytest.raises(sr.SimpleRunError):
        sr.parse_ps_json("{not json")


def test_list_services_prefers_running_container_and_reports_missing(
    sr: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    old = {"Service": "oac", "State": "exited", "Health": "", "Name": "old"}
    new = {"Service": "oac", "State": "running", "Health": "healthy", "Name": "new"}
    other = {"Service": "coturn", "State": "running", "Health": "", "Name": "turn"}
    for rows in ([old, new, other], [new, old, other]):
        monkeypatch.setattr(sr, "capture", lambda cmd, *, timeout=30.0, rows=rows: (0, json.dumps(rows), ""))
        oac, orchestrator = sr.list_services()
        assert (oac.container, oac.ok) == ("new", True)
        assert (orchestrator.state, orchestrator.ok) == ("missing", False)


# --------------------------------------------------------------------------- Status


def test_status_without_command_prints_overview_and_hides_secrets(
    sr: ModuleType, host: FakeHost, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run(sr, host) == 0
    out = capsys.readouterr().out
    assert "全部正常" in out
    assert "LLM=codex" in out
    assert "https://avatar.example.test" in out
    assert "RTX 5090" in out
    assert "do-not-print" not in out
    assert host.ports == [9123]  # Port comes from DA_PORT in deploy/.env.
    assert host.commands() == []


def test_status_json(sr: ModuleType, host: FakeHost, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(sr, host, "status", "--json") == 0
    data = json.loads(capsys.readouterr().out)
    assert data["ok"] is True
    assert [s["service"] for s in data["services"]] == ["oac", "orchestrator"]
    assert data["readyz"]["sessions"] == 0
    assert [(g["index"], g["memory_used_mib"], g["memory_total_mib"]) for g in data["gpus"]] == [(0, 1024, 32768)]


BREAKERS: dict[str, Callable[[FakeHost], object]] = {
    "unhealthy": lambda h: h.states.update(oac=("running", "unhealthy")),
    "exited": lambda h: h.states.update(orchestrator=("exited", "")),
    "missing": lambda h: h.states.pop("orchestrator"),
    "degraded": lambda h: setattr(h, "readyz", {**READY, "status": "degraded"}),
    "unreachable": lambda h: setattr(h, "readyz", None),
}


@pytest.mark.parametrize("breaker", BREAKERS)
def test_status_exit_code_is_1_when_anything_is_wrong(
    sr: ModuleType, host: FakeHost, capsys: pytest.CaptureFixture[str], breaker: str
) -> None:
    BREAKERS[breaker](host)
    assert run(sr, host, "status", "--json") == 1
    assert json.loads(capsys.readouterr().out)["ok"] is False


def test_status_still_works_without_nvidia_smi(
    sr: ModuleType, host: FakeHost, capsys: pytest.CaptureFixture[str]
) -> None:
    host.has_nvidia_smi = False
    assert run(sr, host, "status", "--json") == 0
    assert json.loads(capsys.readouterr().out)["gpus"] == []


def test_status_reports_docker_failure_as_error(
    sr: ModuleType, host: FakeHost, capsys: pytest.CaptureFixture[str]
) -> None:
    host.ps_failure = "Cannot connect to the Docker daemon"
    assert run(sr, host, "status") == 1
    assert "Docker daemon" in capsys.readouterr().err


def test_status_watch_refreshes_until_interrupted(sr: ModuleType, host: FakeHost) -> None:
    def interrupt(now: float) -> None:
        if now >= 6:
            raise KeyboardInterrupt

    host.on_tick = interrupt
    assert run(sr, host, "status", "--watch", "--interval", "3") == 0
    assert host.ps_calls == 2


# --------------------------------------------------------------------------- Start / restart


def test_restart_service_delegates_to_compose_up_without_touching_others(sr: ModuleType, host: FakeHost) -> None:
    assert run(sr, host, "restart", "oac") == 0
    assert host.streamed == [(compose_up("--force-recreate", "--no-deps", "oac"), host.root)]


def test_restart_all_passes_build_through(sr: ModuleType, host: FakeHost) -> None:
    assert run(sr, host, "restart", "--build") == 0
    assert host.commands() == [compose_up("--build", "--force-recreate")]


def test_plain_start_is_idempotent_and_not_blocked_by_sessions(sr: ModuleType, host: FakeHost) -> None:
    host.readyz = {**READY, "sessions": 1}
    assert run(sr, host, "start") == 0
    assert host.commands() == [compose_up()]


def test_compose_up_failure_is_propagated_without_waiting(
    sr: ModuleType, host: FakeHost, capsys: pytest.CaptureFixture[str]
) -> None:
    host.stream_rc = 7
    assert run(sr, host, "restart") == 7
    assert host.ps_calls == 0
    assert "compose_up.sh" in capsys.readouterr().err


def test_start_and_restart_need_env_file_but_monitoring_does_not(
    sr: ModuleType, host: FakeHost, capsys: pytest.CaptureFixture[str]
) -> None:
    host.env_file.unlink()
    assert run(sr, host, "start") == 1
    assert run(sr, host, "restart", "oac") == 1
    assert "deploy/.env" in capsys.readouterr().err
    assert host.commands() == []
    assert run(sr, host, "status") == 0


# --------------------------------------------------------------------------- Readiness


def test_restart_waits_for_healthy_containers_and_readyz(sr: ModuleType, host: FakeHost) -> None:
    host.states["oac"] = ("running", "starting")
    host.readyz = {**READY, "status": "degraded"}

    def tick(now: float) -> None:
        if now >= 6:
            host.states["oac"] = ("running", "healthy")
        if now >= 10:
            host.readyz = dict(READY)

    host.on_tick = tick
    assert run(sr, host, "restart") == 0
    assert host.now >= 10  # The container is healthy at 6s, but /readyz recovers at 10s.


def test_restart_fails_fast_and_shows_logs_when_container_crashes(sr: ModuleType, host: FakeHost) -> None:
    host.states["oac"] = ("running", "starting")
    host.on_tick = lambda now: host.states.update(oac=("exited", ""))
    assert run(sr, host, "restart", "--timeout", "60") == 1
    assert host.now < 60
    assert compose("logs", "--tail", "30", "oac") in host.commands()


@pytest.mark.parametrize(
    ("breaker", "message"),
    [("starting", "未就绪: orchestrator"), ("degraded", "/readyz")],
)
def test_restart_times_out_with_diagnostics(
    sr: ModuleType, host: FakeHost, capsys: pytest.CaptureFixture[str], breaker: str, message: str
) -> None:
    if breaker == "starting":
        host.states["orchestrator"] = ("running", "starting")
    else:
        host.readyz = {**READY, "status": "degraded"}
    assert run(sr, host, "restart", "--timeout", "5") == 1
    err = capsys.readouterr().err
    assert "超时" in err
    assert message in err
    assert host.now >= 5
    assert compose("logs", "--tail", "30", "orchestrator") in host.commands()


# --------------------------------------------------------------------------- Session guards and lifecycle commands

GUARDED = [
    (["restart"], compose_up("--force-recreate")),
    (["restart", "oac"], compose_up("--force-recreate", "--no-deps", "oac")),
    (["start", "--build"], compose_up("--build")),
    (["stop"], compose("stop")),
    (["stop", "orchestrator"], compose("stop", "orchestrator")),
    (["down"], compose("down")),
]


@pytest.mark.parametrize(("argv", "expected"), GUARDED)
def test_active_sessions_block_disruptive_commands_unless_forced(
    sr: ModuleType, host: FakeHost, capsys: pytest.CaptureFixture[str], argv: list[str], expected: list[str]
) -> None:
    host.readyz = {**READY, "sessions": 2}
    assert run(sr, host, *argv) == 1
    assert host.commands() == []
    assert "--force" in capsys.readouterr().err
    assert run(sr, host, *argv, "--force") == 0
    assert host.commands()[0] == expected


@pytest.mark.parametrize("readyz", [None, {**READY, "sessions": 0}], ids=["orchestrator-down", "idle"])
def test_stop_runs_when_there_is_no_active_session(
    sr: ModuleType, host: FakeHost, readyz: dict[str, Any] | None
) -> None:
    host.readyz = readyz
    assert run(sr, host, "stop", "oac") == 0
    assert host.commands() == [compose("stop", "oac")]


def test_dry_run_prints_commands_without_executing_or_waiting(
    sr: ModuleType, host: FakeHost, capsys: pytest.CaptureFixture[str]
) -> None:
    host.readyz = {**READY, "sessions": 1}  # Dry-run warns about active sessions but does not block.
    for argv in (["restart", "oac"], ["start", "--build"], ["stop"], ["down"]):
        assert run(sr, host, *argv, "--dry-run") == 0
    assert host.commands() == []
    assert host.ps_calls == 0
    out = capsys.readouterr().out
    assert "[dry-run] $ bash scripts/compose_up.sh --force-recreate --no-deps oac" in out
    assert "[dry-run] $ bash scripts/compose_up.sh --build" in out
    assert "[dry-run] $ docker compose -p digital-avatar stop" in out
    assert "[dry-run] $ docker compose -p digital-avatar down" in out


def test_logs_forwards_options(sr: ModuleType, host: FakeHost) -> None:
    assert run(sr, host, "logs") == 0
    assert run(sr, host, "logs", "-f", "-n", "50", "--since", "10m", "-t", "oac") == 0
    assert host.commands() == [
        compose("logs", "--tail", "100"),
        compose("logs", "--tail", "50", "--follow", "--since", "10m", "--timestamps", "oac"),
    ]


@pytest.mark.parametrize(
    "argv",
    [["restart", "redis"], ["logs", "-n", "-5"], ["status", "--interval", "0"], ["restart", "--timeout", "abc"]],
)
def test_invalid_arguments_exit_with_2_and_run_nothing(sr: ModuleType, host: FakeHost, argv: list[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        run(sr, host, *argv)
    assert exc.value.code == 2
    assert host.commands() == []


# --------------------------------------------------------------------------- Whole-photo model switching

LOCAL_VLLM = (
    "DA_AVATAR_ENGINE=flashhead-lite\nDA_LLM_PROVIDER=openai\nDA_LLM_BASE_URL=http://127.0.0.1:8000/v1\n"
    "COMPOSE_PROFILES=local-llm\nDA_LLM_GPU=0\nDA_REALITA_ROOT=/srv/realita\nDA_PORT=9123\n"
)


@pytest.mark.parametrize(("extra", "expected"), [
    ("", ("ditto", "openai", ("vllm",), False)),
    ("DA_WHOLE_SCENE_RENDERER=realita\n", ("realita", "codex", ("realita",), True)),
    ("DA_WHOLE_SCENE_RENDERER=realita\nDA_REALITA_LLM_PROVIDER=mock\n", ("realita", "mock", ("realita",), True)),
    # vLLM on the other GPU keeps running and stays the LLM.
    ("DA_WHOLE_SCENE_RENDERER=realita\nDA_REALITA_GPU=1\n", ("realita", "openai", ("realita", "vllm"), False)),
    # A cloud OpenAI-compatible LLM is unaffected by Realita.
    ("DA_WHOLE_SCENE_RENDERER=realita\nCOMPOSE_PROFILES=\nDA_LLM_BASE_URL=https://api.example.test/v1\n",
     ("realita", "openai", ("realita",), False)),
    ("DA_AVATAR_ENGINE=liteavatar\n", (None, "openai", ("vllm",), False)),
    # The speech service runs whenever OAC and the orchestrator are pointed at it.
    ("DA_SPEECH_URL=http://127.0.0.1:8291\n", ("ditto", "openai", ("vllm", "speech"), False)),
])
def test_effective_stack_matches_compose_up_rules(sr: ModuleType, extra: str, expected: tuple[Any, ...]) -> None:
    stack = sr.effective_stack(sr.parse_env_file(LOCAL_VLLM + extra))
    assert (stack.renderer, stack.llm, stack.gpu_services, stack.vllm_paused) == expected


def test_model_switch_edits_env_recreates_and_waits_for_the_gpu_service(
    sr: ModuleType, host: FakeHost, capsys: pytest.CaptureFixture[str]
) -> None:
    host.env_file.write_text(LOCAL_VLLM + "# keep me\nDA_WHOLE_SCENE_RENDERER=ditto\n", encoding="utf-8")
    host.states["vllm"] = ("exited", "")
    host.states["realita"] = ("running", "starting")
    host.on_tick = lambda now: host.states.update(realita=("running", "healthy")) if now >= 30 else None
    assert run(sr, host, "model", "realita") == 0
    assert host.commands() == [compose_up("--force-recreate")]
    env = host.env_file.read_text(encoding="utf-8")
    assert "DA_WHOLE_SCENE_RENDERER=realita\n" in env and "# keep me" in env and "DA_LLM_PROVIDER=openai" in env
    assert host.now >= 30  # waited for the realita container, not for the stopped vLLM
    assert "LLM codex" in capsys.readouterr().out

    host.streamed.clear()
    host.states["vllm"] = ("running", "healthy")
    assert run(sr, host, "model", "ditto") == 0
    assert host.commands() == [compose_up("--force-recreate")]
    assert "DA_WHOLE_SCENE_RENDERER=ditto\n" in host.env_file.read_text(encoding="utf-8")


def test_model_without_argument_or_unchanged_only_ensures_services(
    sr: ModuleType, host: FakeHost, capsys: pytest.CaptureFixture[str]
) -> None:
    host.env_file.write_text(LOCAL_VLLM, encoding="utf-8")
    host.states["vllm"] = ("running", "healthy")
    assert run(sr, host, "model") == 0
    assert "整图渲染器 ditto，LLM openai" in capsys.readouterr().out
    assert host.commands() == []
    host.readyz = {**READY, "sessions": 1}  # an unchanged model does not interrupt calls
    assert run(sr, host, "model", "ditto") == 0
    assert host.commands() == [compose_up()]


@pytest.mark.parametrize(("env", "message"), [
    ("DA_AVATAR_ENGINE=liteavatar\n", "FlashHead Lite"),
    ("DA_AVATAR_ENGINE=flashhead-lite\n", "DA_REALITA_ROOT"),
])
def test_model_switch_refuses_unusable_configurations(
    sr: ModuleType, host: FakeHost, capsys: pytest.CaptureFixture[str], env: str, message: str
) -> None:
    host.env_file.write_text(env, encoding="utf-8")
    assert run(sr, host, "model", "realita") == 1
    assert message in capsys.readouterr().err
    assert host.commands() == []
    assert "DA_WHOLE_SCENE_RENDERER" not in host.env_file.read_text(encoding="utf-8")


def test_model_switch_is_blocked_by_active_sessions_and_dry_run_changes_nothing(
    sr: ModuleType, host: FakeHost, capsys: pytest.CaptureFixture[str]
) -> None:
    host.env_file.write_text(LOCAL_VLLM, encoding="utf-8")
    host.readyz = {**READY, "sessions": 1}
    assert run(sr, host, "model", "realita") == 1
    assert run(sr, host, "model", "realita", "--dry-run") == 0
    assert host.commands() == []
    assert host.env_file.read_text(encoding="utf-8") == LOCAL_VLLM
    assert "[dry-run] $ bash scripts/compose_up.sh --force-recreate" in capsys.readouterr().out


# --------------------------------------------------------------------------- Desktop client

NPM, NODE = "/opt/node/bin/npm", "/opt/node/bin/node"


@pytest.fixture
def desktop(sr: ModuleType, host: FakeHost, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    (host.root / "apps" / "desktop").mkdir(parents=True)
    (host.root / "apps" / "desktop" / "package.json").write_text("{}", encoding="utf-8")
    (host.root / "package-lock.json").write_text("{}", encoding="utf-8")
    state: dict[str, Any] = {"probe": sr.ServerProbe(dict(READY), True), "probed": []}
    monkeypatch.setattr(sr.shutil, "which", lambda name: {"npm": NPM, "node": NODE}.get(name))
    monkeypatch.setattr(sr, "has_display", lambda: True)

    def probe(url: str, timeout: float = 3.0) -> Any:
        state["probed"].append(url)
        return state["probe"]

    monkeypatch.setattr(sr, "probe_server", probe)
    return state


def test_client_remembers_the_server_installs_once_and_starts_dev_mode(
    sr: ModuleType, host: FakeHost, desktop: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    assert run(sr, host, "client", "--server", "http://10.0.0.5:8100/") == 0
    assert host.commands() == [[NPM, "ci"], [NPM, "run", "electron:dev", "-w", "apps/desktop"]]
    env_local = (host.root / "apps" / "desktop" / ".env.local").read_text(encoding="utf-8")
    assert "VITE_ORCHESTRATOR_URL=http://10.0.0.5:8100\n" in env_local
    assert desktop["probed"] == ["http://10.0.0.5:8100"]
    assert "ok · 数字人引擎 ok" in capsys.readouterr().out

    # Dependencies installed after the lock file: no reinstall; the saved server is reused; Electron args pass through.
    installed = host.root / "node_modules" / ".package-lock.json"
    installed.parent.mkdir()
    installed.write_text("{}", encoding="utf-8")
    os.utime(installed, (time.time() + 10, time.time() + 10))
    host.streamed.clear()
    assert run(sr, host, "client", "--app", "--", "--no-sandbox") == 0
    assert host.commands() == [[NPM, "run", "build", "-w", "apps/desktop"],
                               [NPM, "start", "-w", "apps/desktop", "--", "--no-sandbox"]]
    assert desktop["probed"][-1] == "http://10.0.0.5:8100"


@pytest.mark.parametrize(("setup", "message"), [
    # No --server, nothing saved, and no deploy/.env (a laptop checkout).
    (lambda sr, host, mp: host.env_file.unlink(), "--server"),
    (lambda sr, host, mp: mp.setattr(sr, "has_display", lambda: False), "图形界面"),
    (lambda sr, host, mp: mp.setattr(sr.shutil, "which", lambda name: None), "Node.js"),
    (lambda sr, host, mp: setattr(host, "node_version", "v20.11.1\n"), "过旧"),
])
def test_client_explains_what_is_missing(
    sr: ModuleType, host: FakeHost, desktop: dict[str, Any], monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str], setup: Callable[..., None], message: str,
) -> None:
    setup(sr, host, monkeypatch)
    argv = ["client"] if message == "--server" else ["client", "--server", "http://10.0.0.5:8100"]
    assert run(sr, host, *argv) == 1
    assert message in capsys.readouterr().err
    assert host.commands() == []


def test_client_warns_when_the_server_rejects_the_dev_origin(
    sr: ModuleType, host: FakeHost, desktop: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    desktop["probe"] = sr.ServerProbe(dict(READY), False)
    assert run(sr, host, "client", "--server", "http://10.0.0.5:8100") == 0
    assert "DA_CORS_ORIGINS" in capsys.readouterr().err
    desktop["probe"] = sr.ServerProbe(None, None)
    assert run(sr, host, "client") == 0  # an unreachable server only warns; the app can still be configured
    assert "连不上服务器" in capsys.readouterr().err


# --------------------------------------------------------------------------- Match the deployment files


def test_project_and_services_match_compose_file(sr: ModuleType) -> None:
    spec = yaml.safe_load((REPO / "deploy" / "docker-compose.yml").read_text(encoding="utf-8"))
    assert spec["name"] == sr.PROJECT
    always_on = [name for name, service in spec["services"].items() if "profiles" not in service]
    assert sorted(always_on) == sorted(sr.SERVICES)
    assert (REPO / "scripts" / "compose_up.sh").is_file()
