from __future__ import annotations

from typing import Any

from fastapi.testclient import TestClient
from orch_helpers import CLIENT_TOKEN, FakeOac, create_session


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

    for foreign in ("someone-else", b["session_id"], f"{sid}-has-dash", f"{sid}x"):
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
