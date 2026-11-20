from __future__ import annotations

from typing import Any

import pytest
from da_avatar_adapter.signaling import MAX_PORTRAIT_BYTES
from fastapi.testclient import TestClient
from orch_helpers import CLIENT_TOKEN, INTERNAL_KEY, FakeOac, create_session

JPEG_SAMPLE = b"\xff\xd8\xffsample"


def auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_create_session_requires_client_token(client: TestClient) -> None:
    body = {"client": {"platform": "test", "app_version": "1"}}
    assert client.post("/v1/sessions", json=body).status_code == 401
    assert client.post("/v1/sessions", json=body, headers=auth("wrong")).status_code == 401
    assert client.post("/v1/sessions", json=body, headers=auth(CLIENT_TOKEN)).status_code == 201


def test_create_session_response_shape(client: TestClient) -> None:
    data = create_session(client)
    sid = data["session_id"]
    assert data["ws_url"].endswith("/v1/ws")
    assert data["avatar"]["webrtc_id"] == sid
    assert data["avatar"]["offer_url"].endswith(f"/v1/sessions/{sid}/avatar/offer")
    assert data["avatar"]["send_camera_video"] is False
    assert CLIENT_TOKEN not in str(data)


def test_session_limit_enforced(client: TestClient) -> None:
    create_session(client)
    create_session(client)
    resp = client.post("/v1/sessions", headers=auth(CLIENT_TOKEN),
                       json={"client": {"platform": "t", "app_version": "1"}})
    assert resp.status_code == 429


def test_session_token_scoped_to_its_session(client: TestClient) -> None:
    a = create_session(client)
    b = create_session(client)
    assert client.get(f"/v1/sessions/{a['session_id']}", headers=auth(a["session_token"])).status_code == 200
    assert client.get(f"/v1/sessions/{b['session_id']}", headers=auth(a["session_token"])).status_code == 403
    assert client.get(f"/v1/sessions/{a['session_id']}", headers=auth(CLIENT_TOKEN)).status_code == 401


def test_delete_session_frees_slot(client: TestClient) -> None:
    a = create_session(client)
    create_session(client)
    assert client.delete(f"/v1/sessions/{a['session_id']}", headers=auth(a["session_token"])).status_code == 204
    assert client.get(f"/v1/sessions/{a['session_id']}", headers=auth(a["session_token"])).status_code == 404
    create_session(client)


def test_signaling_proxy_scopes_webrtc_id(client: TestClient, fake_oac: FakeOac) -> None:
    a = create_session(client)
    b = create_session(client)
    sid, token = a["session_id"], a["session_token"]
    url = f"/v1/sessions/{sid}/avatar/offer"
    resp = client.post(url, headers=auth(token), json={"type": "offer", "sdp": "v=0 offer-sdp"})
    assert resp.status_code == 200
    assert resp.json()["type"] == "answer"
    assert fake_oac.requests[-1]["webrtc_id"] == sid

    for foreign in ("someone-else", b["session_id"], f"{sid}-has-dash", f"{sid}x", f"{sid}-r2\n"):
        resp = client.post(url, headers=auth(token), json={"type": "offer", "sdp": "v=0 offer-sdp",
                                                            "webrtc_id": foreign})
        assert resp.status_code == 403, foreign
    assert len(fake_oac.requests) == 1

    resp = client.post(url, headers=auth(token), json={"type": "offer", "sdp": "v=0 offer-sdp",
                                                        "webrtc_id": f"{sid}-r2"})
    assert resp.status_code == 200
    assert fake_oac.requests[-1]["webrtc_id"] == f"{sid}-r2"

    ice = {"candidate": "candidate:1 1 udp 1 1.2.3.4 5 typ host", "sdpMid": "0", "sdpMLineIndex": 0}
    cand: dict[str, Any] = {"type": "ice-candidate", "candidate": ice}
    assert client.post(f"/v1/sessions/{sid}/avatar/offer", headers=auth(token), json=cand).status_code == 200
    assert fake_oac.requests[-1] == {**cand, "webrtc_id": sid}


def test_signaling_proxy_validation_and_errors(client: TestClient, fake_oac: FakeOac) -> None:
    a = create_session(client)
    sid, token = a["session_id"], a["session_token"]
    url = f"/v1/sessions/{sid}/avatar/offer"
    assert client.post(url, json={"type": "offer", "sdp": "v=0 offer-sdp"}).status_code == 401
    assert client.post(url, headers=auth(token), json={"type": "bogus"}).status_code == 400
    assert client.post(url, headers=auth(token), content=b"{not json").status_code == 400
    fake_oac.fail_with = 500
    assert client.post(url, headers=auth(token), json={"type": "offer", "sdp": "v=0 offer-sdp"}).status_code == 502


@pytest.mark.parametrize("origin", ["app://desktop", "http://127.0.0.1:1420"])
def test_album_portrait_upload_allows_desktop_preflight(client: TestClient, origin: str) -> None:
    resp = client.options("/v1/sessions/test-session/avatar/portrait", headers={
        "Origin": origin,
        "Access-Control-Request-Method": "PUT",
        "Access-Control-Request-Headers": "authorization,content-type",
    })
    assert resp.status_code == 200
    assert resp.headers["access-control-allow-origin"] == origin
    assert "PUT" in resp.headers["access-control-allow-methods"].split(", ")


def test_portrait_upload_is_private_to_session_and_size_limited(client: TestClient, fake_oac: FakeOac) -> None:
    a = create_session(client)
    other = create_session(client)
    url = f"/v1/sessions/{a['session_id']}/avatar/portrait"
    headers = {**auth(a["session_token"]), "Content-Type": "image/jpeg"}
    assert client.put(url, content=JPEG_SAMPLE).status_code == 401
    assert client.put(url, content=JPEG_SAMPLE, headers=auth(other["session_token"])).status_code == 403
    assert client.put(url, content=JPEG_SAMPLE, headers=auth(a["session_token"])).status_code == 415
    assert client.put(url, content=b"wrong-format", headers=headers).status_code == 422
    assert client.put(url, content=b"x" * (MAX_PORTRAIT_BYTES + 1), headers=headers).status_code == 413
    assert client.put(url, content=JPEG_SAMPLE, headers=headers).status_code == 204
    assert fake_oac.portraits == []
    session = client.app.state.manager.get(a["session_id"])
    assert session.avatar_portrait.data == JPEG_SAMPLE
    assert client.delete(f"/v1/sessions/{a['session_id']}", headers=auth(a["session_token"])).status_code == 204
    assert session.avatar_portrait is None


def test_portrait_is_staged_for_each_authorized_offer(client: TestClient, fake_oac: FakeOac) -> None:
    a = create_session(client)
    sid, token = a["session_id"], a["session_token"]
    base = f"/v1/sessions/{sid}/avatar"
    headers = {**auth(token), "Content-Type": "image/jpeg"}
    assert client.put(f"{base}/portrait", content=JPEG_SAMPLE, headers=headers).status_code == 204

    for peer in (sid, f"{sid}-r2"):
        offer = {"type": "offer", "sdp": "v=0 offer-sdp", "webrtc_id": peer}
        assert client.post(f"{base}/offer", json=offer, headers=auth(token)).status_code == 200
        stage = fake_oac.portraits[-1]
        assert stage.method == "PUT" and stage.url.path == f"/internal/v1/portraits/{peer}"
        assert stage.content == JPEG_SAMPLE and stage.headers["Content-Type"] == "image/jpeg"
        assert stage.headers["Authorization"] == f"Bearer {INTERNAL_KEY}"
        assert fake_oac.requests[-1]["webrtc_id"] == peer

    assert client.put(f"{base}/portrait", content=JPEG_SAMPLE, headers=headers).status_code == 409


@pytest.mark.parametrize(("stage_status", "expected", "detail"), [
    (404, 409, "PORTRAIT_AVATAR_UNAVAILABLE"), (422, 422, "INVALID_AVATAR_PORTRAIT"),
    (409, 409, "AVATAR_PORTRAIT_BUSY"),
])
def test_portrait_registration_failure_does_not_silently_use_default(
    client: TestClient, fake_oac: FakeOac, stage_status: int, expected: int, detail: str,
) -> None:
    a = create_session(client)
    base = f"/v1/sessions/{a['session_id']}/avatar"
    headers = auth(a["session_token"])
    assert client.put(f"{base}/portrait", content=JPEG_SAMPLE,
                      headers={**headers, "Content-Type": "image/jpeg"}).status_code == 204
    fake_oac.reject_portrait = stage_status
    resp = client.post(f"{base}/offer", json={"type": "offer", "sdp": "v=0 offer-sdp"}, headers=headers)
    assert (resp.status_code, resp.json()["detail"]) == (expected, detail)
    assert fake_oac.requests == []
    assert [req.method for req in fake_oac.portraits] == ["PUT"]


def test_failed_offer_removes_its_accepted_portrait_stage(client: TestClient, fake_oac: FakeOac) -> None:
    a = create_session(client)
    base = f"/v1/sessions/{a['session_id']}/avatar"
    headers = auth(a["session_token"])
    assert client.put(f"{base}/portrait", content=JPEG_SAMPLE,
                      headers={**headers, "Content-Type": "image/jpeg"}).status_code == 204
    fake_oac.fail_with = 500
    resp = client.post(f"{base}/offer", json={"type": "offer", "sdp": "v=0 offer-sdp"}, headers=headers)
    assert resp.status_code == 502
    assert [req.method for req in fake_oac.portraits] == ["PUT", "DELETE"]


def test_health_and_metrics(client: TestClient) -> None:
    assert client.get("/healthz").json() == {"status": "ok"}
    ready = client.get("/readyz").json()
    assert ready["avatar_engine"]["ok"] is True
    create_session(client)
    assert "da_sessions_created_total 1" in client.get("/metrics").text
    assert "counters" in client.get("/metrics.json").json()


def test_cors_allows_desktop_origin(client: TestClient) -> None:
    resp = client.options("/v1/sessions", headers={
        "Origin": "app://desktop", "Access-Control-Request-Method": "POST",
        "Access-Control-Request-Headers": "authorization,content-type",
    })
    assert resp.headers.get("access-control-allow-origin") == "app://desktop"
    resp = client.options("/v1/sessions", headers={
        "Origin": "tauri://localhost", "Access-Control-Request-Method": "POST",
    })
    assert "access-control-allow-origin" not in resp.headers
    resp = client.options("/v1/sessions", headers={
        "Origin": "https://evil.example", "Access-Control-Request-Method": "POST",
    })
    assert "access-control-allow-origin" not in resp.headers
