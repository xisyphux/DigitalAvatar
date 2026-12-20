"""Metadata shared by the OAC adapters that produce and track playback."""

import re

AVATAR_TEXT_STREAM_HEADER = "X-DA-Avatar-Text-Stream"
AVATAR_TEXT_STREAM_KEY = "avatar_text_stream_key"
REPLY_AUDIO_COMPLETE = "da_reply_audio_complete"
WEBEX_DUPLEX_HEADER = "X-DA-Webex-Duplex"
WEBEX_DUPLEX_STATE = "da_webex_duplex"

_STREAM_KEY = re.compile(r"[A-Za-z0-9_-]{1,96}:stream_[0-9]+_[0-9]+", re.ASCII)


def scoped_text_stream_key(session_id: str, stream_key: str | None) -> str | None:
    if stream_key is None:
        return None
    value = f"{session_id}:{stream_key}"
    return value if len(value) <= 128 and _STREAM_KEY.fullmatch(value) else None
