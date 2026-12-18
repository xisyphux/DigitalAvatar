from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import httpx
import pytest
from da_avatar_adapter.signaling import AvatarMotion
from da_orchestrator.motions import match_motion
from fastapi.testclient import TestClient
from orch_helpers import EventFactory, FakeOac, create_session, recv_until
from test_llm_proxy import RecordingLLM, chat

JPEG_SAMPLE = b"\xff\xd8\xffsample"
FULL = {"x": 0, "y": 0, "width": 1, "height": 1}
MOTIONS = [
    {"id": "raise_hand", "label": "抬手", "keywords": ["抬手", "手抬起来"], "chunks": 6},
    {"id": "blink", "label": "眨眼", "keywords": ["眨眼", "眨眨眼"], "chunks": 4},
]


def start_realita_call(client: TestClient, fake_oac: FakeOac) -> dict[str, Any]:
    session = create_session(client)
    base = f"/v1/sessions/{session['session_id']}/avatar"
    headers = {"Authorization": f"Bearer {session['session_token']}", "Content-Type": "image/jpeg"}
    assert client.put(f"{base}/portrait?layout=whole_scene", content=JPEG_SAMPLE, headers=headers).status_code == 204
    fake_oac.portrait_responses.append(httpx.Response(200, json={
        "portrait_overlay": {"crop": FULL, "source": FULL}, "portrait_renderer": "whole_scene",
        "avatar_motions": MOTIONS,
    }))
    reply = client.post(f"{base}/offer", json={"type": "offer", "sdp": "v=0 offer-sdp"}, headers=headers)
    assert reply.status_code == 200, reply.text
    session["answer"] = reply.json()
    return session


def motions(*specs: tuple[str, list[str]]) -> list[AvatarMotion]:
    return [AvatarMotion(id=motion_id, label=motion_id, keywords=tuple(keywords)) for motion_id, keywords in specs]


@pytest.mark.parametrize(("text", "expected"), [
    ("请把手抬起来", "raise_hand"),
    ("先抬手，再眨眨眼", "blink"),  # the last request wins
    ("别眨眼，抬手", "raise_hand"),  # a negated mention is not a command
    ("不要眨眼", None),
    ("今天天气不错", None),
])
def test_match_motion_takes_the_last_non_negated_keyword(text: str, expected: str | None) -> None:
    found = match_motion(text, motions(("raise_hand", ["抬手", "手抬起来"]), ("blink", ["眨眼", "眨眨眼"])))
    assert (found.id if found else None) == expected


def test_client_motion_is_forwarded_to_the_answering_peer(client: TestClient, fake_oac: FakeOac) -> None:
    session = start_realita_call(client, fake_oac)
    # Keywords are only used server-side for speech commands.
    assert session["answer"]["avatar_motions"] == [{"id": "raise_hand", "label": "抬手"},
                                                   {"id": "blink", "label": "眨眼"}]
    f = EventFactory(session["session_id"])
    with client.websocket_connect(f"/v1/ws?token={session['session_token']}") as ws:
        ws.send_json(f.hello())
        ws.receive_json()
        request = f.make("avatar.motion", {"motion": "raise_hand"})
        ws.send_json(request)
        state = recv_until(ws, "avatar.motion_state")["payload"]
        assert state == {"motion": "raise_hand", "accepted": True, "origin": "client", "reason": "",
                         "ref_event_id": request["event_id"]}
        ws.send_json(f.make("avatar.motion", {"motion": "blink"}))
        too_soon = recv_until(ws, "avatar.motion_state")["payload"]
        ws.send_json(f.make("avatar.motion", {"motion": "dance"}))
        unknown = recv_until(ws, "avatar.motion_state")["payload"]
    assert (too_soon["accepted"], unknown["accepted"]) == (False, False)
    assert [r.url.path for r in fake_oac.motions] == [f"/internal/v1/sessions/{session['session_id']}/motion"]
    assert json.loads(fake_oac.motions[0].content) == {"motion": "raise_hand"}


def test_spoken_motion_request_plays_the_motion_and_tells_the_llm(app_factory: Callable[..., TestClient],
                                                                   fake_oac: FakeOac) -> None:
    llm = RecordingLLM()
    client = app_factory(llm=llm)
    session = start_realita_call(client, fake_oac)
    chat(client, [{"role": "user", "content": "你能把手抬起来吗"}], session_id=session["session_id"])
    assert json.loads(fake_oac.motions[0].content) == {"motion": "raise_hand"}
    prompt = json.dumps(llm.calls[-1], ensure_ascii=False)
    assert "[动作指令]" in prompt and "抬手" in prompt


def test_speech_without_motion_capable_avatar_is_unchanged(app_factory: Callable[..., TestClient],
                                                           fake_oac: FakeOac) -> None:
    llm = RecordingLLM()
    client = app_factory(llm=llm)
    session = create_session(client)
    chat(client, [{"role": "user", "content": "把手抬起来"}], session_id=session["session_id"])
    assert fake_oac.motions == []
    assert "[动作指令]" not in json.dumps(llm.calls[-1], ensure_ascii=False)


def test_engine_without_live_session_rejects_the_motion(app_factory: Callable[..., TestClient],
                                                        fake_oac: FakeOac) -> None:
    llm = RecordingLLM()
    client = app_factory(llm=llm)
    session = start_realita_call(client, fake_oac)
    fake_oac.motion_status = 404
    chat(client, [{"role": "user", "content": "眨眨眼"}], session_id=session["session_id"])
    assert len(fake_oac.motions) == 1
    assert "[动作指令]" not in json.dumps(llm.calls[-1], ensure_ascii=False)
