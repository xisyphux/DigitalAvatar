"""Clients for the orchestrator's judges: is this transcript a complete utterance (POST /llm/v1/turn-complete), and
which of two transcripts is what the caller said (POST /llm/v1/pick-transcript)?"""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from typing import Optional, Self

from loguru import logger


class _JudgeClient:
    label = "Judge"
    field = ""

    def __init__(self, url: str, token: str, timeout_s: float = 0.5) -> None:
        self.url = url
        self.timeout_s = timeout_s
        self._headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}

    @classmethod
    def from_config(cls, url: str, token_env: str, timeout_s: float) -> Optional[Self]:
        token = os.environ.get(token_env, "")
        if not url or not token:
            return None
        return cls(url, token, timeout_s)

    def _ask(self, payload: dict[str, str]) -> Optional[float]:
        """None when the judge is unreachable, slow or undecided."""
        started = time.monotonic()
        request = urllib.request.Request(self.url, data=json.dumps(payload).encode(), method="POST",
                                         headers=self._headers)
        try:
            with urllib.request.urlopen(request, timeout=self.timeout_s) as resp:
                value = json.loads(resp.read()).get(self.field)
        except (urllib.error.URLError, OSError, ValueError, AttributeError) as exc:
            logger.warning(f"{self.label} unavailable ({exc.__class__.__name__}: {exc})")
            return None
        if not isinstance(value, (int, float)):
            return None
        logger.info(f"{self.label}: {float(value):.2f} in {(time.monotonic() - started) * 1000:.0f} ms for "
                    f"{' / '.join(repr(text) for text in payload.values())}")
        return float(value)


class TurnJudgeClient(_JudgeClient):
    label = "Turn judge"
    field = "complete_probability"

    def complete_probability(self, text: str) -> Optional[float]:
        """None: the caller waits out the pause as before."""
        return self._ask({"text": text})


class TranscriptJudgeClient(_JudgeClient):
    label = "Transcript judge"
    field = "first_probability"

    def first_probability(self, first: str, second: str) -> Optional[float]:
        """None: the caller keeps its default choice."""
        return self._ask({"first": first, "second": second})
