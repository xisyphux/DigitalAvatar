"""Isolation layer between the orchestrator and OpenAvatarChat (OAC).

Everything that depends on OAC's HTTP routes, config schema or handler API lives here, so an
upstream upgrade only touches this package (see third_party/LOCK.json for the pinned commit).
"""

from da_avatar_adapter.signaling import AvatarEngineError, OacSignalingClient, SignalingRequest

__all__ = ["AvatarEngineError", "OacSignalingClient", "SignalingRequest"]
