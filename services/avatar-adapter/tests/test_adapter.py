from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
import yaml
from da_avatar_adapter import AvatarEngineError, OacSignalingClient, SignalingRequest
from da_avatar_adapter.cli import main as cli_main
from da_avatar_adapter.config_render import (
    BRIDGE_HANDLER,
    ConfigRenderError,
    RenderOptions,
    load_template,
    parse_turn_config,
    render,
)

UPSTREAM_TEMPLATE = Path(__file__).resolve().parents[3] / "third_party/OpenAvatarChat/config" / \
    "chat_with_openai_compatible_edge_tts.yaml"


def test_render_wires_bridge_and_disables_other_llms() -> None:
    template = load_template()
    template["default"]["chat_engine"]["handler_configs"]["LLMOpenAICompatible"] = {
        "module": "llm/openai_compatible/llm_handler_openai_compatible", "api_key": "sk-should-not-matter",
    }
    cfg = render(template, RenderOptions(orchestrator_llm_url="http://orch:8100/llm/v1", concurrent_limit=2, fps=20))
    engine = cfg["default"]["chat_engine"]
    handlers = engine["handler_configs"]
    assert handlers["LLMOpenAICompatible"]["enabled"] is False
    bridge = handlers[BRIDGE_HANDLER]
    assert bridge["enabled"] is True and bridge["api_url"] == "http://orch:8100/llm/v1"
    assert "api_key" not in bridge
    assert engine["concurrent_limit"] == 2
    assert Path(engine["handler_search_path"][-1], "da_bridge/llm_handler_orchestrator_bridge.py").is_file()
    assert handlers["RtcClient"]["output_video_fps"] == handlers["LiteAvatar"]["fps"] == 20
    assert "FlashHead" not in handlers
    assert handlers["RtcClient"]["server_ice_servers"] == []  # no default (unreachable) Google STUN
    assert handlers["Edge_TTS"]["voice"] == "zh-CN-XiaoxiaoNeural"
    assert handlers["Edge_TTS"]["rate"] == "+0%"
    assert handlers["Edge_TTS"]["pitch"] == "+0Hz"
    assert handlers["Edge_TTS"]["split_on_commas"] is True


def test_render_mirrors_turn_config_to_server_side_ice() -> None:
    turn = parse_turn_config('{"urls": ["turn:turn.example.com:3478"], "username": "da", "credential": "x"}')
    rtc = render(load_template(), RenderOptions(turn_config=turn))["default"]["chat_engine"]["handler_configs"][
        "RtcClient"]
    assert rtc["turn_config"] == turn and rtc["server_ice_servers"] == [turn]


def test_cli_render_selects_photo_avatar(tmp_path: Path) -> None:
    out = tmp_path / "oac.yaml"
    photo = "/opt/da/portrait/condition.png"
    assert cli_main([
        "render-config", "-o", str(out), "--avatar-engine", "flashhead-lite", "--avatar-image", photo,
    ]) == 0
    handlers = yaml.safe_load(out.read_text(encoding="utf-8"))["default"]["chat_engine"]["handler_configs"]
    assert "LiteAvatar" not in handlers
    assert handlers["FlashHead"] == {
        "module": "da_bridge/avatar_handler_flashhead",
        "model_type": "lite",
        "cond_image_path": photo,
        "fps": 25,
        "use_face_crop": False,
        "session_portraits": True,
    }
    assert handlers["RtcClient"]["output_video_fps"] == 25
    assert handlers["RtcClient"]["session_portraits"] is True
    assert handlers["Edge_TTS"]["enabled"] and handlers[BRIDGE_HANDLER]["enabled"]


def test_cli_render_selects_ditto_whole_scene_renderer(tmp_path: Path) -> None:
    out = tmp_path / "oac.yaml"
    assert cli_main([
        "render-config", "-o", str(out), "--avatar-engine", "flashhead-lite",
        "--avatar-image", "/opt/da/portrait/condition.png", "--whole-scene-renderer", "ditto",
    ]) == 0
    handlers = yaml.safe_load(out.read_text(encoding="utf-8"))["default"]["chat_engine"]["handler_configs"]
    assert handlers["FlashHead"]["whole_scene_renderer"] == "ditto"
    assert handlers["FlashHead"]["session_portraits"] is True
    with pytest.raises(ConfigRenderError, match="FlashHead Lite engine"):
        render(load_template(), RenderOptions(whole_scene_renderer="ditto"))
    with pytest.raises(ConfigRenderError, match="whole_scene_renderer"):
        render(load_template(), RenderOptions(avatar_engine="flashhead-lite", avatar_image="p.png",
                                              whole_scene_renderer="echomimic"))


def test_cli_render_points_realita_sessions_at_the_live_service(tmp_path: Path) -> None:
    out = tmp_path / "oac.yaml"
    assert cli_main([
        "render-config", "-o", str(out), "--avatar-engine", "flashhead-lite",
        "--avatar-image", "/opt/da/portrait/condition.png", "--whole-scene-renderer", "realita",
        "--realita-port", "8391", "--realita-pixels", "180224",
    ]) == 0
    handlers = yaml.safe_load(out.read_text(encoding="utf-8"))["default"]["chat_engine"]["handler_configs"]
    flashhead = handlers["FlashHead"]
    assert (flashhead["whole_scene_renderer"], flashhead["realita_port"], flashhead["realita_pixels"]) == (
        "realita", 8391, 180224)
    with pytest.raises(ConfigRenderError, match="realita_pixels"):
        render(load_template(), RenderOptions(avatar_engine="flashhead-lite", avatar_image="p.png",
                                              whole_scene_renderer="realita", realita_pixels=1024))


@pytest.mark.parametrize("options", [
    RenderOptions(avatar_engine="flashhead-lite"),
    RenderOptions(avatar_engine="flashhead-lite", avatar_image="photo.png", use_gpu=False),
    RenderOptions(avatar_engine="flashhead-lite", avatar_image="photo.png", fps=30),
    RenderOptions(avatar_engine="flashhead-lite", avatar_image="photo.png", concurrent_limit=2),
])
def test_render_rejects_unsupported_photo_avatar_options(options: RenderOptions) -> None:
    with pytest.raises(ConfigRenderError, match="FlashHead Lite requires"):
        render(load_template(), options)


def test_render_rejects_bad_options() -> None:
    with pytest.raises(ConfigRenderError):
        render(load_template(), RenderOptions(concurrent_limit=0))
    with pytest.raises(ConfigRenderError):
        render(load_template(), RenderOptions(orchestrator_llm_url="ftp://x"))
    with pytest.raises(ConfigRenderError):
        parse_turn_config('{"urls": ["turn:x"]}')


@pytest.mark.skipif(not UPSTREAM_TEMPLATE.is_file(), reason="OpenAvatarChat not fetched")
def test_template_tracks_upstream_handlers() -> None:
    """Our template must keep every upstream handler except the replaced LLM (catches upstream drift)."""
    upstream = yaml.safe_load(UPSTREAM_TEMPLATE.read_text(encoding="utf-8"))["default"]["chat_engine"]
    ours = load_template()["default"]["chat_engine"]
    missing = set(upstream["handler_configs"]) - set(ours["handler_configs"]) - {"LLMOpenAICompatible"}
    assert not missing
    wrapped = {
        "RtcClient": ("client/rtc_client/client_handler_rtc", "da_bridge/client_handler_rtc_server_ice"),
        "Edge_TTS": ("tts/edgetts/tts_handler_edgetts", "da_bridge/tts_handler_edgetts_interruptible"),
        "SenseVoice": ("asr/sensevoice/asr_handler_sensevoice", "da_bridge/asr_handler_sensevoice_empty_signal"),
        "SileroVad": ("vad/silerovad/vad_handler_silero", "da_bridge/vad_handler_silero_asr_recovery"),
        "LiteAvatar": ("avatar/liteavatar/avatar_handler_liteavatar",
                       "da_bridge/avatar_handler_liteavatar_interruptible"),
    }
    for name, conf in upstream["handler_configs"].items():
        if name in wrapped:
            assert conf["module"] == wrapped[name][0]
            assert ours["handler_configs"][name]["module"] == wrapped[name][1]
        elif name in ours["handler_configs"]:
            assert ours["handler_configs"][name]["module"] == conf["module"]


def test_cli_render_writes_private_file(tmp_path: Path) -> None:
    out = tmp_path / "oac.yaml"
    assert cli_main(["render-config", "-o", str(out), "--llm-url", "http://127.0.0.1:9/llm/v1"]) == 0
    assert oct(out.stat().st_mode & 0o777) == "0o600"
    assert "GENERATED" in out.read_text(encoding="utf-8")


def test_cli_render_container_handlers_dir(tmp_path: Path) -> None:
    out = tmp_path / "oac.yaml"
    assert cli_main(["render-config", "-o", str(out), "--handlers-dir", "/opt/da/oac_handlers"]) == 0
    engine = yaml.safe_load(out.read_text(encoding="utf-8"))["default"]["chat_engine"]
    assert engine["handler_search_path"] == ["src/handlers", "/opt/da/oac_handlers"]


def test_cli_renders_tts_env_and_overrides(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DA_TTS_VOICE", "zh-CN-XiaoyiNeural")
    monkeypatch.setenv("DA_TTS_RATE", "+15%")
    monkeypatch.setenv("DA_TTS_PITCH", "+10Hz")
    monkeypatch.setenv("DA_TTS_SPLIT_ON_COMMAS", "false")
    out = tmp_path / "oac.yaml"
    args = ["render-config", "-o", str(out)]

    assert cli_main(args) == 0
    tts = yaml.safe_load(out.read_text(encoding="utf-8"))["default"]["chat_engine"]["handler_configs"]["Edge_TTS"]
    assert tts["voice"] == "zh-CN-XiaoyiNeural"
    assert tts["rate"] == "+15%"
    assert tts["pitch"] == "+10Hz"
    assert tts["split_on_commas"] is False

    assert cli_main([*args, "--voice", "zh-CN-XiaoxiaoNeural", "--rate=-10%", "--pitch=-5Hz", "--split-on-commas"]) == 0
    tts = yaml.safe_load(out.read_text(encoding="utf-8"))["default"]["chat_engine"]["handler_configs"]["Edge_TTS"]
    assert tts["voice"] == "zh-CN-XiaoxiaoNeural"
    assert tts["rate"] == "-10%"
    assert tts["pitch"] == "-5Hz"
    assert tts["split_on_commas"] is True


def test_cli_renders_the_filler_from_env_and_allows_turning_it_off(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    out = tmp_path / "oac.yaml"
    args = ["render-config", "-o", str(out)]

    def bridge() -> dict[str, object]:
        handlers = yaml.safe_load(out.read_text(encoding="utf-8"))["default"]["chat_engine"]["handler_configs"]
        return handlers["LLMOrchestratorBridge"]

    monkeypatch.delenv("DA_LLM_FILLER_TEXT", raising=False)
    assert cli_main(args) == 0 and bridge()["filler_text"] == ""
    monkeypatch.setenv("DA_LLM_FILLER_TEXT", "嗯，")
    assert cli_main(args) == 0 and bridge()["filler_text"] == "嗯，"
    assert cli_main([*args, "--filler-text", "好的，"]) == 0 and bridge()["filler_text"] == "好的，"
    assert cli_main([*args, "--filler-text", "这是一个太长的口头语"]) == 2
    assert "DA_LLM_FILLER_TEXT" in capsys.readouterr().err


@pytest.mark.parametrize(("env", "value"), [
    ("DA_TTS_RATE", "15%"), ("DA_TTS_PITCH", "+10%"), ("DA_TTS_SPLIT_ON_COMMAS", "maybe"),
])
def test_cli_rejects_invalid_tts_env(
    env: str, value: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv(env, value)
    out = tmp_path / "oac.yaml"
    assert cli_main(["render-config", "-o", str(out)]) == 2
    assert env in capsys.readouterr().err
    assert not out.exists()


def test_signaling_request_validation() -> None:
    assert SignalingRequest.parse({"type": "offer", "sdp": "v=0 something", "webrtc_id": "x"}).body == {
        "type": "offer", "sdp": "v=0 something"}
    for bad in (None, [], {"type": "answer", "sdp": "v=0 something"}, {"type": "offer", "sdp": ""},
                {"type": "ice-candidate", "candidate": "nope"}):
        with pytest.raises(AvatarEngineError):
            SignalingRequest.parse(bad)


@pytest.mark.asyncio
async def test_signaling_forward_and_failure_mapping() -> None:
    seen: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        seen.append(body)
        if body["webrtc_id"] == "busy":
            return httpx.Response(200, json={"status": "failed", "meta": {"error": "concurrency_limit_reached"}})
        return httpx.Response(200, json={"type": "answer", "sdp": "v=0 a"})

    client = OacSignalingClient("https://oac", transport=httpx.MockTransport(handler))
    offer = SignalingRequest.parse({"type": "offer", "sdp": "v=0 offer-sdp"})
    assert (await client.forward("s1", offer))["type"] == "answer"
    assert seen[-1]["webrtc_id"] == "s1"
    with pytest.raises(AvatarEngineError) as exc:
        await client.forward("busy", offer)
    assert exc.value.status_code == 409
    await client.aclose()

    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    client = OacSignalingClient("https://oac", transport=httpx.MockTransport(down))
    with pytest.raises(AvatarEngineError) as exc:
        await client.forward("s1", offer)
    assert exc.value.status_code == 502
    assert (await client.health())["ok"] is False
    await client.aclose()


def test_speech_url_enables_the_second_asr_pass_and_cloned_voices() -> None:
    handlers = render(load_template(), RenderOptions(speech_url="http://127.0.0.1:8291"))["default"]["chat_engine"][
        "handler_configs"]
    assert handlers["SenseVoice"]["speech_url"] == handlers["Edge_TTS"]["speech_url"] == "http://127.0.0.1:8291"
    plain = render(load_template(), RenderOptions())["default"]["chat_engine"]["handler_configs"]
    assert "speech_url" not in plain["SenseVoice"] and "speech_url" not in plain["Edge_TTS"]
    with pytest.raises(ConfigRenderError):
        render(load_template(), RenderOptions(speech_url="127.0.0.1:8291"))


def test_the_judges_follow_the_orchestrator_url() -> None:
    cfg = render(load_template(), RenderOptions(orchestrator_llm_url="http://10.0.0.5:8100/llm/v1/"))
    asr = cfg["default"]["chat_engine"]["handler_configs"]["SenseVoice"]
    assert asr["turn_judge_url"] == "http://10.0.0.5:8100/llm/v1/turn-complete"
    assert asr["transcript_judge_url"] == "http://10.0.0.5:8100/llm/v1/pick-transcript"
