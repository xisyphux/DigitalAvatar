from __future__ import annotations

import itertools
import json
import time
from collections import deque
from collections.abc import Callable
from typing import Any

import httpx
import pytest
from da_avatar_adapter import OacSignalingClient
from da_orchestrator.app import create_app
from da_orchestrator.config import Settings
from da_orchestrator.providers.llm import MockLLM
from da_orchestrator.providers.vlm import MockVLM
from fastapi.testclient import TestClient

CLIENT_TOKEN = "client-token-for-tests-0123456789"
INTERNAL_KEY = "internal-key-for-tests-0123456789"


def make_settings(**overrides: Any) -> Settings:
    base: dict[str, Any] = dict(
        _env_file=None,
        jwt_secret="j" * 40,
        client_access_tokens=CLIENT_TOKEN,
        internal_llm_key=INTERNAL_KEY,
        max_sessions=2,
        mock_llm_chunk_delay_ms=0,
        vision_frame_timeout_ms=1000,
    )
    base.update(overrides)
    return Settings(**base)


class FakeOac:
    """Records signaling requests that reach the (mocked) OpenAvatarChat endpoint."""

    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []
        self.fail_with: int | None = None
        self.portraits: list[httpx.Request] = []
        self.reject_portrait: int | None = None
        self.portrait_responses: deque[httpx.Response] = deque()
        self.previews: list[httpx.Request] = []
        self.preview_responses: deque[httpx.Response] = deque()
        self.motions: list[httpx.Request] = []
        self.motion_status = 202

    def handler(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/openavatarchat/initconfig":
            return httpx.Response(200, json={})
        if request.url.path == "/internal/v1/tts/preview":
            self.previews.append(request)
            if self.preview_responses:
                return self.preview_responses.popleft()
            return httpx.Response(200, content=b"ID3mp3", headers={"Content-Type": "audio/mpeg"})
        if request.url.path.startswith("/internal/v1/sessions/") and request.url.path.endswith("/motion"):
            self.motions.append(request)
            return httpx.Response(self.motion_status)
        if request.url.path.startswith("/internal/v1/portraits/"):
            self.portraits.append(request)
            if request.method == "PUT":
                if self.portrait_responses:
                    return self.portrait_responses.popleft()
                if self.reject_portrait is not None:
                    return httpx.Response(self.reject_portrait)
            return httpx.Response(204)
        body = json.loads(request.content)
        self.requests.append(body)
        if self.fail_with:
            return httpx.Response(self.fail_with, json={"detail": "nope"})
        if body.get("type") == "offer":
            return httpx.Response(200, json={"type": "answer", "sdp": "v=0 answer"})
        return httpx.Response(200, json={"status": "success"})


@pytest.fixture
def fake_oac() -> FakeOac:
    return FakeOac()


@pytest.fixture
def app_factory(fake_oac: FakeOac) -> Callable[..., TestClient]:
    clients: list[TestClient] = []

    def factory(llm: Any = None, vlm: Any = None, **overrides: Any) -> TestClient:
        settings = make_settings(**overrides)
        signaling = OacSignalingClient("https://oac.test", internal_key=INTERNAL_KEY,
                                       transport=httpx.MockTransport(fake_oac.handler))
        app = create_app(settings, llm=llm or MockLLM(0), vlm=vlm or MockVLM(), signaling=signaling)
        client = TestClient(app)
        client.__enter__()
        clients.append(client)
        return client

    yield factory  # type: ignore[misc]
    for c in clients:
        c.__exit__(None, None, None)


@pytest.fixture
def client(app_factory: Callable[..., TestClient]) -> TestClient:
    return app_factory()


def create_session(client: TestClient, camera: bool = False,
                   history: list[dict[str, str]] | None = None, *,
                   presentation_auto_resume: bool = False) -> dict[str, Any]:
    body: dict[str, Any] = {"client": {"platform": "test", "app_version": "0.0.1"},
                            "consent": {"camera_upload": camera, "microphone": True}}
    if history is not None:
        body["history"] = history
    if presentation_auto_resume:
        body["presentation_auto_resume"] = True
    resp = client.post("/v1/sessions", headers={"Authorization": f"Bearer {CLIENT_TOKEN}"}, json=body)
    assert resp.status_code == 201, resp.text
    return resp.json()


class EventFactory:
    def __init__(self, session_id: str) -> None:
        self.session_id = session_id
        self._seq = itertools.count(1)

    def make(self, type_: str, payload: dict[str, Any], *, seq: int | None = None,
             event_id: str | None = None, timestamp_ms: int | None = None) -> dict[str, Any]:
        seq = seq if seq is not None else next(self._seq)
        return {
            "schema_version": "1.0", "type": type_, "event_id": event_id or f"e{seq}-{time.monotonic_ns()}",
            "session_id": self.session_id, "seq": seq,
            "timestamp_ms": timestamp_ms or int(time.time() * 1000), "source": "desktop-client",
            "payload": payload,
        }

    def hello(self, resume: int | None = None, **kw: Any) -> dict[str, Any]:
        payload: dict[str, Any] = {"client": {"platform": "test", "app_version": "0.0.1"}}
        if resume is not None:
            payload["resume_from_server_seq"] = resume
        return self.make("session.hello", payload, **kw)

    def gesture(self, gesture: str = "wave_hand", **kw: Any) -> dict[str, Any]:
        now = int(time.time() * 1000)
        return self.make("perception.gesture", {
            "gesture": gesture, "confidence": 0.9, "started_at_ms": now - 500, "duration_ms": 500,
            "detector": "test-v1",
        }, **kw)

    def consent(self, camera: bool, **kw: Any) -> dict[str, Any]:
        return self.make("consent.update", {"camera_upload": camera, "microphone": True}, **kw)

    def frame(self, request_id: str | None = None, data_b64: str = "/9j/4AAQSkZJRg==", width: int = 320,
              **kw: Any) -> dict[str, Any]:
        payload: dict[str, Any] = {"mime": "image/jpeg", "width": width, "height": 240,
                                   "captured_at_ms": int(time.time() * 1000), "data_b64": data_b64}
        if request_id:
            payload["request_id"] = request_id
        return self.make("vision.frame", payload, **kw)

    def interrupt(self, **kw: Any) -> dict[str, Any]:
        return self.make("control.interrupt", {"reason": "user_button"}, **kw)


def recv_until(ws: Any, type_: str, limit: int = 20) -> dict[str, Any]:
    for _ in range(limit):
        msg = ws.receive_json()
        if msg["type"] == type_:
            return msg
    raise AssertionError(f"did not receive {type_}")
