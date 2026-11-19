"""Export the protocol JSON Schema (source of truth: da_protocol.models).

Usage:
    uv run python packages/protocol/scripts/export_schema.py          # write
    uv run python packages/protocol/scripts/export_schema.py --check  # CI: fail if stale
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from da_protocol import models
from pydantic import TypeAdapter

OUT = Path(__file__).resolve().parents[1] / "schema" / "protocol.schema.json"

ROOTS: dict[str, Any] = {
    "ClientEvent": models.ClientEvent,
    "ServerEvent": models.ServerEvent,
    "CreateSessionRequest": models.CreateSessionRequest,
    "CreateSessionResponse": models.CreateSessionResponse,
    "SessionStatus": models.SessionStatus,
}


def build_schema() -> dict[str, Any]:
    all_defs: dict[str, Any] = {}
    roots: dict[str, Any] = {}
    for name, tp in ROOTS.items():
        schema = TypeAdapter(tp).json_schema(ref_template="#/$defs/{model}")
        all_defs.update(schema.pop("$defs", {}))
        all_defs[name] = schema
        roots[name] = {"$ref": f"#/$defs/{name}"}
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": "https://digital-avatar.local/schema/protocol.schema.json",
        "title": "DigitalAvatar control protocol",
        "x-schema-version": models.SCHEMA_VERSION,
        "x-trigger-token-prefix": models.TRIGGER_TOKEN_PREFIX,
        "x-roots": sorted(roots),
        "$defs": dict(sorted(all_defs.items())),
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    rendered = json.dumps(build_schema(), indent=2, ensure_ascii=False) + "\n"
    if args.check:
        current = OUT.read_text(encoding="utf-8") if OUT.exists() else ""
        if current != rendered:
            print(f"{OUT} is stale; run export_schema.py", file=sys.stderr)
            return 1
        print("schema up to date")
        return 0
    OUT.write_text(rendered, encoding="utf-8")
    print(f"wrote {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
