from __future__ import annotations

import io
import struct
import wave
from collections.abc import Callable, Iterator

import httpx
import pytest
from da_avatar_adapter import OacSignalingClient
from da_orchestrator.app import create_app
from da_orchestrator.providers.llm import MockLLM
from da_orchestrator.providers.vlm import MockVLM
from da_orchestrator.speech import SpeechServiceClient
from fastapi.testclient import TestClient
from orch_helpers import CLIENT_TOKEN, INTERNAL_KEY, FakeOac, create_session, make_settings

JPEG_SAMPLE = b"\xff\xd8\xffsample"
WAV_SAMPLE = b"RIFF\x24\x00\x00\x00WAVEfmt sample"
VOICE_ID = "0123456789abcdef0123456789abcdef"
TRANSCRIPT = "你好，这是我的声音样本。"


class FakeSpeech:
    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.voice_status = 200

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.url.path == "/v1/voices":
            if self.voice_status != 200:
                return httpx.Response(self.voice_status, json={"detail": "nope"})
            return httpx.Response(200, json={"id": VOICE_ID})
        if request.url.path == "/v1/tts":
            pcm = struct.pack("<3f", 0.0, 0.5, -2.0)  # -2.0 is clipped
            return httpx.Response(200, content=pcm, headers={"X-Sample-Rate": "24000"})
        return httpx.Response(404)


@pytest.fixture
def speech() -> FakeSpeech:
    return FakeSpeech()


@pytest.fixture
def voice_client(fake_oac: FakeOac, speech: FakeSpeech) -> Iterator[Callable[[bool], TestClient]]:
    clients: list[TestClient] = []

    def factory(enabled: bool = True) -> TestClient:
        signaling = OacSignalingClient("https://oac.test", internal_key=INTERNAL_KEY,
                                       transport=httpx.MockTransport(fake_oac.handler))
        service = SpeechServiceClient("http://speech.test", token=INTERNAL_KEY,
                                      transport=httpx.MockTransport(speech.handler)) if enabled else None
        app = create_app(make_settings(), llm=MockLLM(0), vlm=MockVLM(), signaling=signaling, speech=service)
        client = TestClient(app)
        client.__enter__()
        clients.append(client)
        return client

    yield factory
    for c in clients:
        c.__exit__(None, None, None)


def auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def upload(client: TestClient, sid: str, token: str, text: str = TRANSCRIPT,
           content_type: str = "audio/wav", consent: str | None = "owner") -> httpx.Response:
    params = {"text": text} if consent is None else {"text": text, "consent": consent}
    return client.put(f"/v1/sessions/{sid}/avatar/voice-sample", params=params, content=WAV_SAMPLE,
                      headers={**auth(token), "Content-Type": content_type})


def test_cloned_voice_replaces_the_portrait_voice_for_every_offer(
    voice_client: Callable[[bool], TestClient], fake_oac: FakeOac, speech: FakeSpeech,
) -> None:
    client = voice_client(True)
    a = create_session(client)
    sid, token = a["session_id"], a["session_token"]
    portrait = client.put(f"/v1/sessions/{sid}/avatar/portrait?voice=zh-CN-YunxiNeural&rate=%2B10%25",
                          content=JPEG_SAMPLE, headers={**auth(token), "Content-Type": "image/jpeg"})
    assert portrait.status_code == 204
    assert upload(client, sid, token).status_code == 204

    registered = speech.requests[-1]
    assert registered.url.params["text"] == TRANSCRIPT and registered.content == WAV_SAMPLE
    assert registered.headers["Authorization"] == f"Bearer {INTERNAL_KEY}"
    for peer in (sid, f"{sid}-r2"):
        offer = {"type": "offer", "sdp": "v=0 offer-sdp", "webrtc_id": peer}
        assert client.post(f"/v1/sessions/{sid}/avatar/offer", json=offer, headers=auth(token)).status_code == 200
        stage = fake_oac.portraits[-1].url.params
        assert stage["voice"] == f"clone:{VOICE_ID}" and stage["rate"] == "+10%"
    assert upload(client, sid, token).status_code == 409


def test_voice_sample_is_validated_and_private_to_the_session(
    voice_client: Callable[[bool], TestClient], speech: FakeSpeech,
) -> None:
    client = voice_client(True)
    a, b = create_session(client), create_session(client)
    sid = a["session_id"]
    assert upload(client, sid, b["session_token"]).status_code == 403
    for consent in (None, "yes"):
        reply = upload(client, sid, a["session_token"], consent=consent)
        assert reply.status_code == 422 and reply.json()["detail"] == "VOICE_CONSENT_REQUIRED"
    assert upload(client, sid, a["session_token"], text=" ").status_code == 422
    assert upload(client, sid, a["session_token"], text="x" * 401).status_code == 422
    assert upload(client, sid, a["session_token"], content_type="audio/mpeg").status_code == 415
    speech.voice_status = 422
    assert upload(client, sid, a["session_token"]).json()["detail"] == "INVALID_VOICE_SAMPLE"
    assert client.app.state.manager.get(sid).voice_clone is None  # type: ignore[attr-defined]


def test_voice_cloning_is_unavailable_without_a_speech_service(voice_client: Callable[[bool], TestClient]) -> None:
    client = voice_client(False)
    a = create_session(client)
    reply = upload(client, a["session_id"], a["session_token"])
    assert reply.status_code == 404 and reply.json()["detail"] == "VOICE_CLONING_UNAVAILABLE"


def test_voice_preview_speaks_in_the_uploaded_voice(
    voice_client: Callable[[bool], TestClient], speech: FakeSpeech,
) -> None:
    client = voice_client(True)
    url = "/v1/voices/preview"
    headers = {"Content-Type": "audio/wav"}
    params = {"text": TRANSCRIPT, "consent": "owner"}
    assert client.post(url, params=params, content=WAV_SAMPLE, headers=headers).status_code == 401
    unconsented = client.post(url, params={"text": TRANSCRIPT}, content=WAV_SAMPLE,
                              headers={**auth(CLIENT_TOKEN), **headers})
    assert unconsented.status_code == 422
    reply = client.post(url, params=params, content=WAV_SAMPLE, headers={**auth(CLIENT_TOKEN), **headers})
    assert reply.status_code == 200 and reply.headers["content-type"] == "audio/wav"
    with wave.open(io.BytesIO(reply.content)) as w:
        assert w.getframerate() == 24000
        assert struct.unpack("<3h", w.readframes(3)) == (0, 16383, -32767)
    spoken = speech.requests[-1]
    assert spoken.url.path == "/v1/tts" and VOICE_ID.encode() in spoken.content
    again = client.post(url, params=params, content=WAV_SAMPLE, headers={**auth(CLIENT_TOKEN), **headers})
    assert again.status_code == 429  # one preview a second
