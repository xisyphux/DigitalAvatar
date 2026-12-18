"""Preset avatar motions (whole-photo Realita sessions): client requests and commands recognised in speech."""

from __future__ import annotations

import logging
import re
import time
from typing import Literal

from da_avatar_adapter import AvatarEngineError
from da_avatar_adapter.signaling import AvatarMotion, OacSignalingClient
from da_protocol import models as m

from da_orchestrator.metrics import Metrics
from da_orchestrator.session import Session

log = logging.getLogger(__name__)

# A cue holds for a few seconds; faster requests would only replace each other before they are visible.
MIN_INTERVAL_S = 1.5
_NEGATIONS = ("不要", "不用", "别", "不许", "停止", "不想")
_SPACES = re.compile(r"\s+")


def match_motion(text: str, motions: list[AvatarMotion]) -> AvatarMotion | None:
    """The motion whose keyword appears last in ``text``, ignoring negated mentions such as "别眨眼"."""
    normalized = _SPACES.sub("", text)
    best: tuple[int, int, AvatarMotion] | None = None
    for motion in motions:
        for keyword in motion.keywords:
            position = normalized.rfind(keyword)
            if position < 0 or any(word in normalized[max(0, position - 3):position] for word in _NEGATIONS):
                continue
            candidate = (position, len(keyword), motion)
            if best is None or candidate[:2] > best[:2]:
                best = candidate
    return best[2] if best is not None else None


class MotionRouter:
    def __init__(self, signaling: OacSignalingClient, metrics: Metrics, *, min_interval_s: float = MIN_INTERVAL_S):
        self.signaling = signaling
        self.metrics = metrics
        self.min_interval_s = min_interval_s

    def match(self, session: Session, text: str) -> AvatarMotion | None:
        return match_motion(text, list(session.avatar_motions.values())) if session.avatar_motions else None

    async def apply(self, session: Session, motion_id: str, origin: Literal["client", "voice"],
                    ref_event_id: str | None = None) -> bool:
        """Forward a motion to the avatar engine and report the outcome to the client."""
        reason = ""
        motion = session.avatar_motions.get(motion_id)
        now = time.monotonic()
        if motion is None:
            reason = "this avatar has no such motion"
        elif session.avatar_webrtc_id is None:
            reason = "avatar is not connected"
        elif now - session.last_motion_mono < self.min_interval_s:
            reason = "previous motion just started"
        else:
            try:
                accepted = await self.signaling.request_motion(session.avatar_webrtc_id, motion_id)
            except AvatarEngineError as exc:
                log.warning("motion request failed", extra={"session_id": session.id, "error": str(exc)})
                accepted, reason = False, "avatar engine unreachable"
            else:
                reason = "" if accepted else "avatar session does not accept motions"
            if accepted:
                session.last_motion_mono = now
        accepted = not reason
        self.metrics.inc("avatar_motions_total", origin=origin, accepted=str(accepted).lower())
        await session.emit(m.AvatarMotionState, m.AvatarMotionStatePayload(
            motion=motion_id, accepted=accepted, origin=origin, reason=reason, ref_event_id=ref_event_id,
        ))
        return accepted
