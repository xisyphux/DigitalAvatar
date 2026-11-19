from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

import pytest
from fastapi.testclient import TestClient
from orch_helpers import EventFactory, create_session, recv_until
from starlette.websockets import WebSocketDisconnect


def open_ws(client: TestClient, session: dict[str, Any]) -> Any:
    return client.websocket_connect(f"/v1/ws?token={session['session_token']}")


def test_ws_rejects_bad_token(client: TestClient) -> None:
    with pytest.raises(WebSocketDisconnect) as exc, client.websocket_connect("/v1/ws?token=garbage") as ws:
        ws.receive_json()
    assert exc.value.code == 4401


def test_first_event_must_be_hello(client: TestClient) -> None:
    s = create_session(client)
    f = EventFactory(s["session_id"])
    with open_ws(client, s) as ws:
        ws.send_json(f.gesture())
        err = ws.receive_json()
        assert err["type"] == "error"
        with pytest.raises(WebSocketDisconnect) as exc:
            ws.receive_json()
        assert exc.value.code == 4400


def test_hello_welcome_ack_and_dedup(client: TestClient) -> None:
    s = create_session(client)
    f = EventFactory(s["session_id"])
    with open_ws(client, s) as ws:
        ws.send_json(f.hello())
        welcome = ws.receive_json()
        assert welcome["type"] == "session.welcome"
        assert welcome["payload"]["resumed"] is False
        assert welcome["payload"]["consent"]["camera_upload"] is False

        presence = f.make("perception.presence", {"present": True, "people_count": 1})
        ws.send_json(presence)
        assert recv_until(ws, "fusion.state")["payload"]["present"] is True
        ack = recv_until(ws, "session.ack")
        assert ack["ack"] == 2

        ws.send_json(presence)  # duplicate event_id: acked, not re-processed
        dup_ack = ws.receive_json()
        assert dup_ack["type"] == "session.ack" and dup_ack["ack"] == 2


def test_out_of_order_seq_contiguous_ack(client: TestClient) -> None:
    s = create_session(client)
    f = EventFactory(s["session_id"])
    with open_ws(client, s) as ws:
        ws.send_json(f.hello(seq=1))
        ws.receive_json()
        ws.send_json(f.make("perception.presence", {"present": True, "people_count": 1}, seq=3))
        assert recv_until(ws, "session.ack")["ack"] == 1
        ws.send_json(f.make("perception.presence", {"present": True, "people_count": 1}, seq=2))
        assert recv_until(ws, "session.ack")["ack"] == 3


def test_stale_consent_cannot_reenable_camera(client: TestClient) -> None:
    s = create_session(client)
    f = EventFactory(s["session_id"])
    with open_ws(client, s) as ws:
        ws.send_json(f.hello(seq=1))
        ws.receive_json()
        ws.send_json(f.consent(False, seq=5))
        assert recv_until(ws, "consent.state")["payload"]["camera_upload"] is False
        ws.send_json(f.consent(True, seq=4))  # delivered late; must be ignored
        assert recv_until(ws, "consent.state")["payload"]["camera_upload"] is False
        ws.send_json(f.consent(True, seq=6))
        assert recv_until(ws, "consent.state")["payload"]["camera_upload"] is True


def test_frame_rejected_without_consent_and_size_checked(client: TestClient) -> None:
    s = create_session(client)
    f = EventFactory(s["session_id"])
    with open_ws(client, s) as ws:
        ws.send_json(f.hello())
        ws.receive_json()
        ws.send_json(f.frame())
        assert recv_until(ws, "error")["payload"]["code"] == "CONSENT_REQUIRED"
        ws.send_json(f.consent(True))
        recv_until(ws, "consent.state")
        ws.send_json(f.frame(width=1280))
        assert recv_until(ws, "error")["payload"]["code"] == "PAYLOAD_TOO_LARGE"
        ws.send_json(f.frame())
        assert recv_until(ws, "session.ack")


def test_invalid_events_get_typed_errors(client: TestClient) -> None:
    s = create_session(client)
    f = EventFactory(s["session_id"])
    with open_ws(client, s) as ws:
        ws.send_json(f.hello())
        ws.receive_json()
        ws.send_text("{nope")
        assert recv_until(ws, "error")["payload"]["code"] == "SCHEMA_INVALID"
        ws.send_json({**f.gesture(), "schema_version": "2.0"})
        assert recv_until(ws, "error")["payload"]["code"] == "UNSUPPORTED_VERSION"
        ws.send_json(f.make("perception.teleport", {}))
        assert recv_until(ws, "error")["payload"]["code"] == "UNSUPPORTED_EVENT"
        ws.send_json({**f.gesture(), "session_id": "other-session"})
        assert recv_until(ws, "error")["payload"]["code"] == "SESSION_MISMATCH"
        bad = f.gesture()
        bad["payload"]["confidence"] = 7
        ws.send_json(bad)
        assert recv_until(ws, "error")["payload"]["code"] == "SCHEMA_INVALID"


def test_rate_limit(app_factory: Callable[..., TestClient]) -> None:
    client = app_factory(max_events_per_second=0.001, event_burst=3)
    s = create_session(client)
    f = EventFactory(s["session_id"])
    with open_ws(client, s) as ws:
        ws.send_json(f.hello())
        ws.receive_json()
        codes = []
        for _ in range(5):
            ws.send_json(f.make("perception.presence", {"present": True, "people_count": 1}))
        for _ in range(30):
            msg = ws.receive_json()
            if msg["type"] == "error":
                codes.append(msg["payload"]["code"])
            if len(codes) == 2:
                break
        assert codes == ["RATE_LIMITED", "RATE_LIMITED"]


def test_gesture_emits_trigger_with_cooldown(client: TestClient) -> None:
    s = create_session(client)
    f = EventFactory(s["session_id"])
    with open_ws(client, s) as ws:
        ws.send_json(f.hello())
        ws.receive_json()
        ws.send_json(f.gesture("wave_hand"))
        trigger = recv_until(ws, "avatar.trigger")
        assert trigger["payload"]["token"].startswith("DATRIGGER")
        assert "挥手" in recv_until(ws, "fusion.state")["payload"]["summary"]
        ws.send_json(f.gesture("wave_hand"))
        types = [ws.receive_json()["type"] for _ in range(2)]
        assert "avatar.trigger" not in types  # cooldown


def test_stale_perception_dropped(client: TestClient) -> None:
    s = create_session(client)
    f = EventFactory(s["session_id"])
    with open_ws(client, s) as ws:
        ws.send_json(f.hello())
        ws.receive_json()
        ws.send_json(f.gesture("wave_hand", timestamp_ms=int(time.time() * 1000) - 60_000))
        assert ws.receive_json()["type"] == "session.ack"  # no trigger, no fusion.state


def test_resume_replays_missed_events(client: TestClient) -> None:
    s = create_session(client)
    f = EventFactory(s["session_id"])
    with open_ws(client, s) as ws:
        ws.send_json(f.hello())
        welcome = ws.receive_json()
        ws.send_json(f.consent(True))
        consent_seq = recv_until(ws, "consent.state")["seq"]
        assert consent_seq == welcome["seq"] + 1
    with open_ws(client, s) as ws:
        ws.send_json(f.hello(resume=welcome["seq"]))
        welcome2 = ws.receive_json()
        assert welcome2["payload"]["resumed"] is True
        replayed = ws.receive_json()
        assert replayed["type"] == "consent.state" and replayed["seq"] == consent_seq


def test_interrupt_ack(client: TestClient) -> None:
    s = create_session(client)
    f = EventFactory(s["session_id"])
    with open_ws(client, s) as ws:
        ws.send_json(f.hello())
        ws.receive_json()
        ws.send_json(f.interrupt())
        ack = recv_until(ws, "control.interrupt_ack")
        assert ack["payload"] == {"cancelled_turns": 0, "epoch": 1}


def test_new_connection_replaces_old(client: TestClient) -> None:
    s = create_session(client)
    f = EventFactory(s["session_id"])
    with open_ws(client, s) as ws1:
        ws1.send_json(f.hello())
        ws1.receive_json()
        with open_ws(client, s) as ws2:
            ws2.send_json(f.hello())
            assert ws2.receive_json()["type"] == "session.welcome"
            closing = ws1.receive_json()
            assert closing["type"] == "session.closing" and closing["payload"]["reason"] == "replaced"
