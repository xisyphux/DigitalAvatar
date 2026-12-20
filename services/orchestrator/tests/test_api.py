from __future__ import annotations

from typing import Any

import httpx
import pytest
from da_avatar_adapter.signaling import MAX_PORTRAIT_BYTES
from fastapi.testclient import TestClient
from orch_helpers import CLIENT_TOKEN, INTERNAL_KEY, FakeOac, create_session

JPEG_SAMPLE = b"\xff\xd8\xffsample"
OVERLAY_SAMPLE = {
    "crop": {"x": 0.25, "y": 0.125, "width": 0.5, "height": 0.75},
    "face": {"x": 0.25, "y": 0.2, "width": 0.5, "height": 0.48},
}
SCENE_SAMPLE = {
    "crop": {"x": 0, "y": 0, "width": 1, "height": 1},
    "face": {"x": 0.375, "y": 0.125, "width": 0.25, "height": 0.25},
    "source": {"x": 0.25, "y": 0, "width": 0.5, "height": 1},
}
MOUTH_REGION = {"x": 0.42, "y": 0.28, "width": 0.12, "height": 0.08}
PAINTING_SCENE_SAMPLE = {**SCENE_SAMPLE, "regions": [MOUTH_REGION]}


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


def test_presentation_auto_resume_is_an_explicit_session_opt_in(client: TestClient) -> None:
    default_session = create_session(client)
    manager = client.app.state.manager
    assert manager.get(default_session["session_id"]).presentation_auto_resume is False

    body = {"client": {"platform": "mac", "app_version": "1"}, "presentation_auto_resume": True}
    result = client.post("/v1/sessions", headers=auth(CLIENT_TOKEN), json=body)
    assert result.status_code == 201
    assert manager.get(result.json()["session_id"]).presentation_auto_resume is True
    malformed = {**body, "presentation_auto_resume": "true"}
    assert client.post("/v1/sessions", headers=auth(CLIENT_TOKEN), json=malformed).status_code == 422


@pytest.mark.parametrize("stream", [False, True])
def test_llm_enables_duplex_only_for_webex_session(client: TestClient, stream: bool) -> None:
    default = create_session(client)
    webex = create_session(client, presentation_auto_resume=True)
    body = {"messages": [{"role": "user", "content": "会议提问"}], "stream": stream}
    for session, expected in [(default, None), (webex, "1")]:
        headers = {**auth(INTERNAL_KEY), "X-DA-Session-Id": session["session_id"]}
        result = client.post("/llm/v1/chat/completions", headers=headers, json=body)
        assert result.status_code == 200
        assert result.headers.get("X-DA-Webex-Duplex") == expected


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
    session = client.app.state.manager.get(a["session_id"])
    assert client.put(f"{url}?framing=unknown", content=JPEG_SAMPLE, headers=headers).status_code == 422
    assert client.put(f"{url}?layout=unknown", content=JPEG_SAMPLE, headers=headers).status_code == 422
    assert session.avatar_portrait is None
    assert client.put(url, content=JPEG_SAMPLE, headers=headers).status_code == 204
    assert fake_oac.portraits == []
    assert session.avatar_portrait.data == JPEG_SAMPLE
    assert session.avatar_portrait.framing == "auto"
    assert session.avatar_portrait.layout == "full"
    assert session.avatar_portrait.renderer == "flashhead"
    assert client.put(f"{url}?layout=scene&renderer=unknown", content=JPEG_SAMPLE, headers=headers).status_code == 422
    assert client.delete(f"/v1/sessions/{a['session_id']}", headers=auth(a["session_token"])).status_code == 204
    assert session.avatar_portrait is None


@pytest.mark.parametrize(("external_query", "staging_query"), [
    ("", b""), ("?framing=auto&layout=full", b""), ("?framing=manual", b"framing=manual"),
])
def test_portrait_is_staged_for_each_authorized_offer(
    client: TestClient, fake_oac: FakeOac, external_query: str, staging_query: bytes,
) -> None:
    a = create_session(client)
    sid, token = a["session_id"], a["session_token"]
    base = f"/v1/sessions/{sid}/avatar"
    headers = {**auth(token), "Content-Type": "image/jpeg"}
    assert client.put(f"{base}/portrait{external_query}", content=JPEG_SAMPLE, headers=headers).status_code == 204

    for peer in (sid, f"{sid}-r2"):
        offer = {"type": "offer", "sdp": "v=0 offer-sdp", "webrtc_id": peer}
        reply = client.post(f"{base}/offer", json=offer, headers=auth(token))
        assert reply.status_code == 200
        assert "portrait_overlay" not in reply.json()
        stage = fake_oac.portraits[-1]
        assert stage.method == "PUT" and stage.url.path == f"/internal/v1/portraits/{peer}"
        assert stage.url.query == staging_query
        assert stage.content == JPEG_SAMPLE and stage.headers["Content-Type"] == "image/jpeg"
        assert stage.headers["Authorization"] == f"Bearer {INTERNAL_KEY}"
        assert fake_oac.requests[-1]["webrtc_id"] == peer

    assert client.put(f"{base}/portrait", content=JPEG_SAMPLE, headers=headers).status_code == 409


@pytest.mark.parametrize(("upload_query", "stage_params", "mapping"), [
    ("layout=overlay", {"layout": "overlay"}, OVERLAY_SAMPLE),
    ("layout=overlay&framing=manual", {"layout": "overlay", "framing": "manual"}, OVERLAY_SAMPLE),
    ("layout=scene", {"layout": "scene"}, SCENE_SAMPLE),
    ("layout=scene&renderer=flashhead", {"layout": "scene"}, SCENE_SAMPLE),
    ("layout=scene&face_region=.25,.125,.5,.75", {"layout": "scene", "face_region": "0.25,0.125,0.5,0.75"},
     SCENE_SAMPLE),
])
def test_portrait_overlay_is_scoped_to_the_exact_peer_offer(
    client: TestClient, fake_oac: FakeOac, upload_query: str, stage_params: dict[str, str],
    mapping: dict[str, dict[str, float]],
) -> None:
    session = create_session(client)
    sid, token = session["session_id"], session["session_token"]
    base = f"/v1/sessions/{sid}/avatar"
    headers = {**auth(token), "Content-Type": "image/jpeg"}
    upload = client.put(f"{base}/portrait?{upload_query}", content=JPEG_SAMPLE, headers=headers)
    assert upload.status_code == 204 and not upload.content

    updated = {**mapping, "face": {**mapping["face"], "x": 0.125}}
    for peer, overlay in ((sid, mapping), (f"{sid}-r2", updated)):
        fake_oac.portrait_responses.append(httpx.Response(200, json={"portrait_overlay": overlay}))
        reply = client.post(f"{base}/offer", json={"type": "offer", "sdp": "v=0 offer-sdp", "webrtc_id": peer},
                            headers=auth(token))
        assert reply.status_code == 200
        assert reply.json() == {"type": "answer", "sdp": "v=0 answer", "portrait_overlay": overlay}
        stage = fake_oac.portraits[-1]
        assert stage.url.path == f"/internal/v1/portraits/{peer}"
        assert dict(stage.url.params) == stage_params
        assert stage.content == JPEG_SAMPLE


@pytest.mark.parametrize(("query", "detail"), [
    ("layout=scene&framing=manual", "INVALID_AVATAR_PORTRAIT"),
    ("renderer=painting", "INVALID_PORTRAIT_RENDERER"),
    ("layout=overlay&renderer=painting", "INVALID_PORTRAIT_RENDERER"),
    ("layout=scene&renderer=painting&framing=manual", "INVALID_AVATAR_PORTRAIT"),
    ("face_region=0,0,1,1", "INVALID_PORTRAIT_FACE_REGION"),
    ("layout=overlay&face_region=0,0,1,1", "INVALID_PORTRAIT_FACE_REGION"),
    ("layout=scene&face_region=", "INVALID_PORTRAIT_FACE_REGION"),
    ("layout=scene&face_region=0,0,1", "INVALID_PORTRAIT_FACE_REGION"),
    ("layout=scene&face_region=0,0,1,1,1", "INVALID_PORTRAIT_FACE_REGION"),
    ("layout=scene&face_region=NaN,0,.5,.5", "INVALID_PORTRAIT_FACE_REGION"),
    ("layout=scene&face_region=0,0,Infinity,.5", "INVALID_PORTRAIT_FACE_REGION"),
    ("layout=scene&face_region=-.1,0,.5,.5", "INVALID_PORTRAIT_FACE_REGION"),
    ("layout=scene&face_region=0,0,1,0", "INVALID_PORTRAIT_FACE_REGION"),
    ("layout=scene&face_region=.6,0,.5,1", "INVALID_PORTRAIT_FACE_REGION"),
])
def test_incompatible_or_invalid_scene_upload_does_not_store_portrait(
    client: TestClient, fake_oac: FakeOac, query: str, detail: str,
) -> None:
    session = create_session(client)
    sid, token = session["session_id"], session["session_token"]
    reply = client.put(f"/v1/sessions/{sid}/avatar/portrait?{query}", content=JPEG_SAMPLE,
                       headers={**auth(token), "Content-Type": "image/jpeg"})
    assert (reply.status_code, reply.json()["detail"]) == (422, detail)
    assert client.app.state.manager.get(sid).avatar_portrait is None
    assert fake_oac.portraits == []


@pytest.mark.parametrize("layout", ["overlay", "scene"])
@pytest.mark.parametrize("stage_status", [200, 204])
def test_portrait_overlay_can_fall_back_without_compositing(
    client: TestClient, fake_oac: FakeOac, layout: str, stage_status: int,
) -> None:
    session = create_session(client)
    base = f"/v1/sessions/{session['session_id']}/avatar"
    headers = auth(session["session_token"])
    assert client.put(f"{base}/portrait?layout={layout}", content=JPEG_SAMPLE,
                      headers={**headers, "Content-Type": "image/jpeg"}).status_code == 204
    expected = {"portrait_overlay": None} if stage_status == 200 else {}
    fake_oac.portrait_responses.append(httpx.Response(stage_status, json=expected or None))
    reply = client.post(f"{base}/offer", json={"type": "offer", "sdp": "v=0 offer-sdp"}, headers=headers)
    assert reply.status_code == 200
    assert reply.json() == {"type": "answer", "sdp": "v=0 answer", **expected}


def test_painting_renderer_acknowledgment_applies_only_to_its_offer(client: TestClient, fake_oac: FakeOac) -> None:
    session = create_session(client)
    sid, token = session["session_id"], session["session_token"]
    base = f"/v1/sessions/{sid}/avatar"
    headers = auth(token)
    query = "layout=scene&renderer=painting&face_region=.25,.125,.5,.75"
    assert client.put(f"{base}/portrait?{query}", content=JPEG_SAMPLE,
                      headers={**headers, "Content-Type": "image/jpeg"}).status_code == 204

    accepted = {"portrait_overlay": PAINTING_SCENE_SAMPLE, "portrait_renderer": "painting"}
    updated_regions = [
        MOUTH_REGION,
        {"x": 0.415, "y": 0.17, "width": 0.05, "height": 0.05},
        {"x": 0.525, "y": 0.17, "width": 0.05, "height": 0.05},
    ]
    updated = {"portrait_overlay": {**SCENE_SAMPLE, "regions": updated_regions}, "portrait_renderer": "painting"}
    legacy = {"portrait_overlay": SCENE_SAMPLE, "portrait_renderer": "painting"}
    no_face = {"portrait_overlay": None, "portrait_renderer": "painting"}
    cases = [
        (httpx.Response(200, json=accepted), accepted),
        (httpx.Response(200, json=legacy), legacy),
        (httpx.Response(200, json={"portrait_overlay": SCENE_SAMPLE}), {"portrait_overlay": None}),
        (httpx.Response(204), {}),
        (httpx.Response(200, json=no_face), no_face),
        (httpx.Response(200, json=updated), updated),
    ]
    for index, (staged, expected) in enumerate(cases):
        peer = sid if index == 0 else f"{sid}-r{index}"
        fake_oac.portrait_responses.append(staged)
        reply = client.post(f"{base}/offer", json={"type": "offer", "sdp": "v=0 offer-sdp", "webrtc_id": peer},
                            headers=headers)
        assert reply.status_code == 200
        assert reply.json() == {"type": "answer", "sdp": "v=0 answer", **expected}
        stage = fake_oac.portraits[-1]
        assert stage.url.path == f"/internal/v1/portraits/{peer}"
        assert dict(stage.url.params) == {"layout": "scene", "renderer": "painting",
                                         "face_region": "0.25,0.125,0.5,0.75"}
        assert stage.content == JPEG_SAMPLE


def test_unrequested_renderer_acknowledgment_is_omitted(client: TestClient, fake_oac: FakeOac) -> None:
    session = create_session(client)
    base = f"/v1/sessions/{session['session_id']}/avatar"
    headers = auth(session["session_token"])
    assert client.put(f"{base}/portrait?layout=scene", content=JPEG_SAMPLE,
                      headers={**headers, "Content-Type": "image/jpeg"}).status_code == 204
    fake_oac.portrait_responses.append(httpx.Response(200, json={
        "portrait_overlay": SCENE_SAMPLE, "portrait_renderer": "painting",
    }))
    reply = client.post(f"{base}/offer", json={"type": "offer", "sdp": "v=0 offer-sdp"}, headers=headers)
    assert reply.status_code == 200
    assert reply.json() == {"type": "answer", "sdp": "v=0 answer", "portrait_overlay": SCENE_SAMPLE}


@pytest.mark.parametrize(("request_renderer", "answer_renderer", "atlas_width", "expected_status"), [
    ("painting_layers", "painting_layers", 32, 200),
    ("painting_layers", "painting", None, 200),
    ("painting_layers", "painting_layers", 33, 502),
    ("painting_layers", "painting", 32, 502),
    ("painting_layers", "painting_layers", None, 502),
    ("painting", "painting_layers", 32, 502),
])
def test_layered_painting_negotiates_bound_atlas_or_mouth_only(
    client: TestClient, fake_oac: FakeOac, request_renderer: str, answer_renderer: str,
    atlas_width: int | None, expected_status: int,
) -> None:
    session = create_session(client)
    base = f"/v1/sessions/{session['session_id']}/avatar"
    headers = auth(session["session_token"])
    query = f"layout=scene&renderer={request_renderer}"
    assert client.put(f"{base}/portrait?{query}", content=JPEG_SAMPLE,
                      headers={**headers, "Content-Type": "image/jpeg"}).status_code == 204
    overlay = dict(PAINTING_SCENE_SAMPLE)
    if atlas_width is not None:
        overlay["layers"] = {
            "atlas": ("iVBORw0KGgoAAAANSUhEUgAAAEAAAAAgCAIAAAAt/+nTAAAAHElEQVR4"
                      "nO3BAQEAAACCIP+vbkhAAQAAAAAAbwYYIAAB9mAlHQAAAABJRU5ErkJggg=="),
            "width": atlas_width, "height": 32, "pivot_x": 0.5, "pivot_y": 0.4, "shoulder_y": 0.5,
        }
    metadata = {"portrait_overlay": overlay, "portrait_renderer": answer_renderer}
    fake_oac.portrait_responses.append(httpx.Response(200, json=metadata))
    reply = client.post(f"{base}/offer", json={"type": "offer", "sdp": "v=0 offer-sdp"}, headers=headers)
    assert reply.status_code == expected_status
    assert dict(fake_oac.portraits[0].url.params) == {"layout": "scene", "renderer": request_renderer}
    if expected_status == 200:
        assert reply.json() == {"type": "answer", "sdp": "v=0 answer", **metadata}
    else:
        assert [request.method for request in fake_oac.portraits] == ["PUT", "DELETE"]


@pytest.mark.parametrize("case", ["ready", "legacy", "face_overlay", "partial", "unfitted", "missing_ack"])
def test_whole_scene_requires_an_explicit_full_image_mapping(client: TestClient, fake_oac: FakeOac, case: str) -> None:
    session = create_session(client)
    base = f"/v1/sessions/{session['session_id']}/avatar"
    headers = {**auth(session["session_token"]), "Content-Type": "image/jpeg"}
    url = f"{base}/portrait?layout=whole_scene"
    for query in ("&framing=manual", "&face_region=0,0,1,1", "&renderer=painting"):
        assert client.put(url + query, content=JPEG_SAMPLE, headers=headers).status_code == 422
    assert client.put(url, content=JPEG_SAMPLE, headers=headers).status_code == 204
    source = {"x": 0.165, "y": 0, "width": 0.67, "height": 1}
    crop = {"x": 0, "y": 0, "width": 1, "height": 1}
    overlay = {"crop": crop, "source": source}
    if case == "face_overlay":
        overlay["face"] = SCENE_SAMPLE["face"]
    elif case == "partial":
        overlay["crop"] = {**crop, "height": 0.9}
    elif case == "unfitted":
        overlay["source"] = {**source, "height": 0.9}
    metadata: dict[str, Any] = {"portrait_overlay": overlay}
    if case != "missing_ack":
        metadata["portrait_renderer"] = "whole_scene"
    stage = httpx.Response(204) if case == "legacy" else httpx.Response(200, json=metadata)
    fake_oac.portrait_responses.append(stage)
    reply = client.post(f"{base}/offer", json={"type": "offer", "sdp": "v=0 offer-sdp"}, headers=headers)
    assert dict(fake_oac.portraits[0].url.params) == {"layout": "whole_scene"}
    if case == "ready":
        assert reply.status_code == 200
        assert reply.json() == {"type": "answer", "sdp": "v=0 answer", **metadata}
    else:
        assert reply.status_code == (409 if case == "legacy" else 502)
        assert [request.method for request in fake_oac.portraits] == ["PUT", "DELETE"]


@pytest.mark.parametrize(("stage_status", "stage_body", "detail"), [
    (200, b"not JSON", "INVALID_PORTRAIT_OVERLAY_RESPONSE"),
    (200, b"{}", "INVALID_PORTRAIT_OVERLAY_RESPONSE"),
    (200, b'{"portrait_overlay":{"crop":{"x":NaN,"y":0,"width":1,"height":1},'
     b'"face":{"x":0,"y":0,"width":1,"height":1}}}', "INVALID_PORTRAIT_OVERLAY_RESPONSE"),
    (200, b'{"portrait_overlay":{"crop":{"x":0.4,"y":0,"width":0.7,"height":1},'
     b'"face":{"x":0,"y":0,"width":1,"height":1}}}', "INVALID_PORTRAIT_OVERLAY_RESPONSE"),
    (200, b'{"portrait_overlay":{"crop":{"x":0,"y":0,"width":1,"height":1},'
     b'"face":{"x":0,"y":-0.1,"width":1,"height":1}}}', "INVALID_PORTRAIT_OVERLAY_RESPONSE"),
    (201, b'{"portrait_overlay":null}', "PORTRAIT_ENGINE_UNREACHABLE"),
])
def test_invalid_portrait_overlay_is_not_forwarded_and_discards_staged_portrait(
    client: TestClient, fake_oac: FakeOac, stage_status: int, stage_body: bytes, detail: str,
) -> None:
    session = create_session(client)
    base = f"/v1/sessions/{session['session_id']}/avatar"
    headers = auth(session["session_token"])
    assert client.put(f"{base}/portrait?layout=overlay", content=JPEG_SAMPLE,
                      headers={**headers, "Content-Type": "image/jpeg"}).status_code == 204
    fake_oac.portrait_responses.append(httpx.Response(stage_status, content=stage_body))
    reply = client.post(f"{base}/offer", json={"type": "offer", "sdp": "v=0 offer-sdp"}, headers=headers)
    assert (reply.status_code, reply.json()["detail"]) == (502, detail)
    assert fake_oac.requests == []
    assert [req.method for req in fake_oac.portraits] == ["PUT", "DELETE"]
    assert [req.url.query for req in fake_oac.portraits] == [b"layout=overlay", b""]


@pytest.mark.parametrize(("layout", "mapping"), [
    ("scene", OVERLAY_SAMPLE),
    ("scene", {**SCENE_SAMPLE, "crop": OVERLAY_SAMPLE["crop"]}),
    ("scene", {**SCENE_SAMPLE, "source": {**SCENE_SAMPLE["source"], "width": 1}}),
    ("scene", {**SCENE_SAMPLE, "face": {**SCENE_SAMPLE["face"], "width": "0.25"}}),
    ("overlay", SCENE_SAMPLE),
])
def test_scene_and_overlay_require_layout_specific_metadata_and_discard_invalid_stages(
    client: TestClient, fake_oac: FakeOac, layout: str, mapping: Any,
) -> None:
    session = create_session(client)
    peer = f"{session['session_id']}-r2"
    base = f"/v1/sessions/{session['session_id']}/avatar"
    headers = auth(session["session_token"])
    assert client.put(f"{base}/portrait?layout={layout}", content=JPEG_SAMPLE,
                      headers={**headers, "Content-Type": "image/jpeg"}).status_code == 204
    fake_oac.portrait_responses.append(httpx.Response(200, json={"portrait_overlay": mapping}))
    reply = client.post(f"{base}/offer", json={"type": "offer", "sdp": "v=0 offer-sdp", "webrtc_id": peer},
                        headers=headers)
    assert (reply.status_code, reply.json()["detail"]) == (502, "INVALID_PORTRAIT_OVERLAY_RESPONSE")
    assert fake_oac.requests == []
    assert [(req.method, req.url.path) for req in fake_oac.portraits] == [
        ("PUT", f"/internal/v1/portraits/{peer}"), ("DELETE", f"/internal/v1/portraits/{peer}"),
    ]


@pytest.mark.parametrize("body", [
    {"portrait_overlay": SCENE_SAMPLE, "portrait_renderer": "unknown"},
    {"portrait_overlay": OVERLAY_SAMPLE, "portrait_renderer": "painting"},
])
def test_invalid_painting_engine_acknowledgment_releases_stage(
    client: TestClient, fake_oac: FakeOac, body: dict[str, Any],
) -> None:
    session = create_session(client)
    base = f"/v1/sessions/{session['session_id']}/avatar"
    headers = auth(session["session_token"])
    assert client.put(f"{base}/portrait?layout=scene&renderer=painting", content=JPEG_SAMPLE,
                      headers={**headers, "Content-Type": "image/jpeg"}).status_code == 204
    fake_oac.portrait_responses.append(httpx.Response(200, json=body))
    reply = client.post(f"{base}/offer", json={"type": "offer", "sdp": "v=0 offer-sdp"}, headers=headers)
    assert (reply.status_code, reply.json()["detail"]) == (502, "INVALID_PORTRAIT_OVERLAY_RESPONSE")
    assert fake_oac.requests == []
    assert [req.method for req in fake_oac.portraits] == ["PUT", "DELETE"]


@pytest.mark.parametrize(("query", "metadata"), [
    ("layout=scene", {"portrait_overlay": PAINTING_SCENE_SAMPLE, "portrait_renderer": "painting"}),
    ("layout=scene&renderer=painting", {"portrait_overlay": PAINTING_SCENE_SAMPLE}),
    *[("layout=scene&renderer=painting", {
        "portrait_overlay": {**SCENE_SAMPLE, "regions": regions}, "portrait_renderer": "painting",
    }) for regions in (
        [], [MOUTH_REGION] * 4, None, MOUTH_REGION,
        [{**MOUTH_REGION, "height": 0}], [{**MOUTH_REGION, "x": 0.95}],
        [{**MOUTH_REGION, "width": "0.12"}],
    )],
])
def test_invalid_painting_regions_are_not_forwarded_and_release_stage(
    client: TestClient, fake_oac: FakeOac, query: str, metadata: dict[str, Any],
) -> None:
    session = create_session(client)
    base = f"/v1/sessions/{session['session_id']}/avatar"
    headers = auth(session["session_token"])
    assert client.put(f"{base}/portrait?{query}", content=JPEG_SAMPLE,
                      headers={**headers, "Content-Type": "image/jpeg"}).status_code == 204
    fake_oac.portrait_responses.append(httpx.Response(200, json=metadata))
    reply = client.post(f"{base}/offer", json={"type": "offer", "sdp": "v=0 offer-sdp"}, headers=headers)
    assert (reply.status_code, reply.json()["detail"]) == (502, "INVALID_PORTRAIT_OVERLAY_RESPONSE")
    assert fake_oac.requests == []
    assert [req.method for req in fake_oac.portraits] == ["PUT", "DELETE"]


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


@pytest.mark.parametrize(("query", "mapping"), [
    ("framing=manual", None),
    ("framing=manual&layout=overlay", OVERLAY_SAMPLE),
    ("layout=scene", SCENE_SAMPLE),
    ("layout=scene&renderer=painting", SCENE_SAMPLE),
])
def test_failed_offer_removes_its_accepted_portrait_stage(
    client: TestClient, fake_oac: FakeOac, query: str, mapping: dict[str, dict[str, float]] | None,
) -> None:
    a = create_session(client)
    base = f"/v1/sessions/{a['session_id']}/avatar"
    headers = auth(a["session_token"])
    assert client.put(f"{base}/portrait?{query}", content=JPEG_SAMPLE,
                      headers={**headers, "Content-Type": "image/jpeg"}).status_code == 204
    if mapping is not None:
        fake_oac.portrait_responses.append(httpx.Response(200, json={"portrait_overlay": mapping}))
    fake_oac.fail_with = 500
    resp = client.post(f"{base}/offer", json={"type": "offer", "sdp": "v=0 offer-sdp"}, headers=headers)
    assert resp.status_code == 502
    assert [req.method for req in fake_oac.portraits] == ["PUT", "DELETE"]
    assert [req.url.query for req in fake_oac.portraits] == [query.encode(), b""]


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


def test_portrait_voice_is_validated_and_staged_with_every_offer(client: TestClient, fake_oac: FakeOac) -> None:
    session = create_session(client)
    sid, token = session["session_id"], session["session_token"]
    base = f"/v1/sessions/{sid}/avatar"
    headers = {**auth(token), "Content-Type": "image/jpeg"}
    for query in ("voice=en-US-JennyNeural", "voice=zh-CN-Xiao'><x", "rate=10%", "rate=+1000%", "pitch=+5hz"):
        reply = client.put(f"{base}/portrait?{query}", content=JPEG_SAMPLE, headers=headers)
        assert (reply.status_code, reply.json()["detail"]) == (422, "INVALID_VOICE")
    assert client.app.state.manager.get(sid).avatar_portrait is None

    query = "layout=whole_scene&voice=zh-CN-liaoning-XiaobeiNeural&rate=%2B20%25&pitch=-5Hz"
    assert client.put(f"{base}/portrait?{query}", content=JPEG_SAMPLE, headers=headers).status_code == 204
    scene = {"crop": {"x": 0, "y": 0, "width": 1, "height": 1},
             "source": {"x": 0, "y": 0.125, "width": 1, "height": 0.75}}
    fake_oac.portrait_responses.append(
        httpx.Response(200, json={"portrait_overlay": scene, "portrait_renderer": "whole_scene"}))
    reply = client.post(f"{base}/offer", json={"type": "offer", "sdp": "v=0 offer-sdp"}, headers=auth(token))
    assert reply.status_code == 200
    assert dict(fake_oac.portraits[-1].url.params) == {
        "layout": "whole_scene", "voice": "zh-CN-liaoning-XiaobeiNeural", "rate": "+20%", "pitch": "-5Hz"}


def test_voice_preview_requires_the_client_token_and_maps_engine_errors(
    client: TestClient, fake_oac: FakeOac,
) -> None:
    session = create_session(client)
    assert client.post("/v1/tts/preview").status_code == 401
    assert client.post("/v1/tts/preview", headers=auth(session["session_token"])).status_code == 401
    bad = client.post("/v1/tts/preview?voice=en-US-JennyNeural", headers=auth(CLIENT_TOKEN))
    assert (bad.status_code, bad.json()["detail"]) == (422, "INVALID_VOICE")
    assert fake_oac.previews == []

    ok = client.post("/v1/tts/preview?voice=zh-CN-YunxiNeural&pitch=%2B5Hz", headers=auth(CLIENT_TOKEN))
    assert ok.status_code == 200 and ok.content == b"ID3mp3" and ok.headers["content-type"] == "audio/mpeg"
    forwarded = fake_oac.previews[-1]
    assert dict(forwarded.url.params) == {"voice": "zh-CN-YunxiNeural", "pitch": "+5Hz"}
    assert forwarded.headers["Authorization"] == f"Bearer {INTERNAL_KEY}"

    for engine, expected in ((httpx.Response(429), (429, "VOICE_PREVIEW_BUSY")),
                             (httpx.Response(422), (422, "INVALID_VOICE")),
                             (httpx.Response(404), (409, "VOICE_PREVIEW_UNAVAILABLE")),
                             (httpx.Response(200, content=b"<html>", headers={"Content-Type": "text/html"}),
                              (502, "VOICE_PREVIEW_UNREACHABLE"))):
        fake_oac.preview_responses.append(engine)
        reply = client.post("/v1/tts/preview", headers=auth(CLIENT_TOKEN))
        assert (reply.status_code, reply.json()["detail"]) == expected
