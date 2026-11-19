from __future__ import annotations

import json
from pathlib import Path

import jsonschema
import pytest
from da_protocol import models
from pydantic import ValidationError

PKG = Path(__file__).resolve().parents[2]
FIXTURES = PKG / "fixtures"
SCHEMA = json.loads((PKG / "schema" / "protocol.schema.json").read_text(encoding="utf-8"))


def _load(kind: str) -> list[tuple[str, dict[str, object]]]:
    return [(p.stem, json.loads(p.read_text(encoding="utf-8"))) for p in sorted((FIXTURES / kind).glob("*.json"))]


def _adapter(name: str):  # type: ignore[no-untyped-def]
    return models.client_event_adapter if name.startswith("client.") else models.server_event_adapter


def _json_schema_validator(name: str) -> jsonschema.Draft202012Validator:
    root = "ClientEvent" if name.startswith("client.") else "ServerEvent"
    return jsonschema.Draft202012Validator({**SCHEMA, "$ref": f"#/$defs/{root}"})


@pytest.mark.parametrize(("name", "data"), _load("valid"), ids=lambda v: v if isinstance(v, str) else "")
def test_valid_fixtures_parse_and_roundtrip(name: str, data: dict[str, object]) -> None:
    event = _adapter(name).validate_python(data)
    assert event.type == data["type"]
    dumped = json.loads(event.model_dump_json())
    assert _adapter(name).validate_python(dumped) == event
    _json_schema_validator(name).validate(data)


@pytest.mark.parametrize(("name", "data"), _load("invalid"), ids=lambda v: v if isinstance(v, str) else "")
def test_invalid_fixtures_rejected_by_pydantic_and_json_schema(name: str, data: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        _adapter(name).validate_python(data)
    assert not _json_schema_validator(name).is_valid(data)


def test_unknown_fields_are_ignored_for_forward_compatibility() -> None:
    data = json.loads((FIXTURES / "valid" / "client.forward_compat_unknown_field.json").read_text())
    event = models.client_event_adapter.validate_python(data)
    assert "x_future" not in event.model_dump()


@pytest.mark.parametrize(("version", "ok"), [("1.0", True), ("1.7", True), ("2.0", False), ("0.9", False)])
def test_schema_version_support(version: str, ok: bool) -> None:
    assert models.is_supported_schema_version(version) is ok


def test_client_and_server_type_sets() -> None:
    assert "perception.gesture" in models.CLIENT_EVENT_TYPES
    assert "perception.gesture" not in models.SERVER_EVENT_TYPES
    assert models.CLIENT_EVENT_TYPES & models.SERVER_EVENT_TYPES == {"session.ack"}


def test_trigger_token_survives_openavatarchat_text_filter() -> None:
    # Mirrors OAC chat_history_manager.filter_text, which drops everything except these characters.
    import re

    token = f"{models.TRIGGER_TOKEN_PREFIX}0123456789ab"
    filtered = re.sub(r"[^a-zA-Z0-9\u4e00-\u9fff,.\~!?，。！？ ]", "", f"（{token}）")
    assert models.TRIGGER_TOKEN_RE.search(filtered)
