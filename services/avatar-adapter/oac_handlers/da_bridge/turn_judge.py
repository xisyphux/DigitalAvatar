"""Client for the orchestrator's turn judge (POST /llm/v1/turn-complete): is this transcript a complete utterance?"""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from typing import Optional

from loguru import logger


class TurnJudgeClient:
    def __init__(self, url: str, token: str, timeout_s: float = 0.5) -> None:
        self.url = url
        self.timeout_s = timeout_s
        self._headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}

    @classmethod
    def from_config(cls, url: str, token_env: str, timeout_s: float) -> Optional["TurnJudgeClient"]:
        token = os.environ.get(token_env, "")
        if not url or not token:
            return None
        return cls(url, token, timeout_s)

    def complete_probability(self, text: str) -> Optional[float]:
        """None when the judge is unreachable, slow or undecided: the caller then waits out the pause as before."""
        started = time.monotonic()
        request = urllib.request.Request(self.url, data=json.dumps({"text": text}).encode(), method="POST",
                                         headers=self._headers)
        try:
            with urllib.request.urlopen(request, timeout=self.timeout_s) as resp:
                value = json.loads(resp.read()).get("complete_probability")
        except (urllib.error.URLError, OSError, ValueError, AttributeError) as exc:
            logger.warning(f"Turn judge unavailable ({exc.__class__.__name__}: {exc})")
            return None
        if not isinstance(value, (int, float)):
            return None
        logger.info(f"Turn judge: {float(value):.2f} in {(time.monotonic() - started) * 1000:.0f} ms for {text!r}")
        return float(value)
