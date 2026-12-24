"""Holds a transcript until the VAD knows that its utterance is complete.

Upstream VAD ends an utterance after ``end_delay`` of silence so ASR can start early, then keeps listening for
``post_end_monitor_samples``. Speech in that window means the pause was mid-sentence: the VAD cancels the utterance
and resends its audio merged with what follows. Submitting the early transcript right away made the avatar answer
half a sentence (its first words already played) and then answer again for every merge. ASR now waits here for the
VAD's verdict on the utterance's HUMAN_AUDIO stream and only submits confirmed transcripts.
"""

from __future__ import annotations

import threading
from typing import Any

CONFIRMED = "confirmed"  # the monitoring window ended without speech, or new speech started a separate turn
MERGED = "merged"  # speech resumed within the window; the audio is being resent as a longer utterance
TIMEOUT = "timeout"  # no verdict in time (e.g. the microphone stopped): submit rather than lose the turn

_STATE_ATTR = "da_turn_gate"
_MAX_VERDICTS = 64
_create_lock = threading.Lock()


class TurnGate:
    """Per-session verdicts keyed by HUMAN_AUDIO stream key; VAD resolves them, ASR waits for them."""

    def __init__(self) -> None:
        self._changed = threading.Condition()
        self._verdicts: dict[str, str] = {}

    def resolve(self, stream_key: str | None, verdict: str) -> None:
        if not stream_key:
            return
        with self._changed:
            self._verdicts[stream_key] = verdict
            while len(self._verdicts) > _MAX_VERDICTS:
                self._verdicts.pop(next(iter(self._verdicts)))
            self._changed.notify_all()

    def wait(self, stream_key: str | None, timeout_s: float) -> str:
        if not stream_key:
            return TIMEOUT
        with self._changed:
            self._changed.wait_for(lambda: stream_key in self._verdicts, timeout=timeout_s)
            return self._verdicts.get(stream_key, TIMEOUT)


def turn_gate(shared_states: Any) -> TurnGate | None:
    """The session's gate, created on first use (OAC SessionContext.shared_states is shared by its handlers)."""
    if shared_states is None:
        return None
    with _create_lock:
        gate = getattr(shared_states, _STATE_ATTR, None)
        if gate is None:
            gate = TurnGate()
            setattr(shared_states, _STATE_ATTR, gate)
        return gate
