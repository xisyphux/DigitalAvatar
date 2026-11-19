"""Tests for the OAC-side handlers in ``oac_handlers/da_bridge``.

They import OpenAvatarChat modules, so run them with OAC's venv (not part of the default ``uv run pytest``):
    third_party/OpenAvatarChat/.venv/bin/python -m pytest services/avatar-adapter/oac_tests -q
"""

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
for path in (ROOT / "third_party/OpenAvatarChat", ROOT / "third_party/OpenAvatarChat/src",
             ROOT / "services/avatar-adapter/oac_handlers"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

pytest.importorskip("chat_engine", reason="OpenAvatarChat sources/venv not available")
