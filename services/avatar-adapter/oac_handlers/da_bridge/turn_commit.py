"""Holds a transcript until the VAD knows that its utterance is complete.

Upstream VAD ends an utterance after ``end_delay`` of silence so ASR can start early, then keeps listening for
``post_end_monitor_samples``. Speech in that window means the pause was mid-sentence: the VAD cancels the utterance
and resends its audio merged with what follows. Submitting the early transcript right away made the avatar answer
half a sentence (its first words already played) and then answer again for every merge. ASR now waits here for the
VAD's verdict on the utterance's HUMAN_AUDIO stream and only submits confirmed transcripts.

The wait costs every reply ``post_end_monitor_samples``. When the transcript is clearly a complete utterance (asked of
the orchestrator's turn judge), ASR confirms it early unless the VAD already heard the caller resume; the VAD then
ends its monitoring window at once, so what the caller says next is a new turn rather than a merge.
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
        self._early: set[str] = set()  # confirmed early by ASR; the VAD has not yet stopped monitoring
        self._resumed: set[str] = set()  # the VAD heard speech after the utterance ended

    def resolve(self, stream_key: str | None, verdict: str) -> None:
        if not stream_key:
            return
        with self._changed:
            self._verdicts[stream_key] = verdict
            while len(self._verdicts) > _MAX_VERDICTS:
                self._verdicts.pop(next(iter(self._verdicts)))
            self._changed.notify_all()

    def note_resumed(self, stream_key: str | None) -> None:
        """VAD: the caller seems to be speaking again; this utterance must not be confirmed early."""
        if not stream_key:
            return
        with self._changed:
            self._resumed.add(stream_key)
            _trim(self._resumed)

    def confirm_early(self, stream_key: str | None) -> bool:
        """ASR: the utterance is complete. False if a verdict exists or the caller resumed (then wait as usual)."""
        if not stream_key:
            return False
        with self._changed:
            if stream_key in self._verdicts or stream_key in self._resumed:
                return False
            self._verdicts[stream_key] = CONFIRMED
            self._early.add(stream_key)
            _trim(self._early)
            self._changed.notify_all()
            return True

    def take_early(self, stream_key: str | None) -> bool:
        """VAD: whether ASR confirmed this utterance early (once); the VAD should stop monitoring it."""
        if not stream_key:
            return False
        with self._changed:
            if stream_key not in self._early:
                return False
            self._early.discard(stream_key)
            return True

    def wait(self, stream_key: str | None, timeout_s: float) -> str:
        if not stream_key:
            return TIMEOUT
        with self._changed:
            self._changed.wait_for(lambda: stream_key in self._verdicts, timeout=timeout_s)
            return self._verdicts.get(stream_key, TIMEOUT)


def _trim(keys: set[str]) -> None:
    while len(keys) > _MAX_VERDICTS:
        keys.pop()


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
