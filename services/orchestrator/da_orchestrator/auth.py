"""Client access-token check and short-lived session tokens (HS256 JWT)."""

from __future__ import annotations

import hmac
import time
import uuid
from dataclasses import dataclass

import jwt

from da_orchestrator.config import Settings

_ALG = "HS256"
_AUDIENCE = "da-session"


class AuthError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class SessionClaims:
    session_id: str
    expires_at_ms: int


class Authenticator:
    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._secret = settings.jwt_secret.get_secret_value()

    def verify_client_token(self, authorization: str | None) -> None:
        token = bearer_token(authorization)
        if token is None:
            raise AuthError("AUTH_INVALID", "missing bearer token")
        candidates = [t.get_secret_value() for t in self._settings.client_access_tokens]
        # Compare against every candidate to keep timing independent of position.
        matched = False
        for candidate in candidates:
            matched |= hmac.compare_digest(token.encode(), candidate.encode())
        if not matched:
            raise AuthError("AUTH_INVALID", "invalid access token")

    def verify_internal_key(self, authorization: str | None) -> None:
        token = bearer_token(authorization)
        expected = self._settings.internal_llm_key.get_secret_value()
        if token is None or not expected or not hmac.compare_digest(token.encode(), expected.encode()):
            raise AuthError("AUTH_INVALID", "invalid internal key")

    def issue_session_token(self, session_id: str, now_s: float | None = None) -> tuple[str, int]:
        now = int(now_s if now_s is not None else time.time())
        exp = now + self._settings.session_token_ttl_s
        token = jwt.encode(
            {"sub": session_id, "aud": _AUDIENCE, "iat": now, "exp": exp, "jti": uuid.uuid4().hex},
            self._secret,
            algorithm=_ALG,
        )
        return token, exp * 1000

    def verify_session_token(self, token: str | None) -> SessionClaims:
        if not token:
            raise AuthError("AUTH_INVALID", "missing session token")
        try:
            claims = jwt.decode(token, self._secret, algorithms=[_ALG], audience=_AUDIENCE)
        except jwt.ExpiredSignatureError as exc:
            raise AuthError("AUTH_EXPIRED", "session token expired") from exc
        except jwt.InvalidTokenError as exc:
            raise AuthError("AUTH_INVALID", "invalid session token") from exc
        return SessionClaims(session_id=str(claims["sub"]), expires_at_ms=int(claims["exp"]) * 1000)


def bearer_token(authorization: str | None) -> str | None:
    if not authorization:
        return None
    scheme, _, value = authorization.partition(" ")
    if scheme.lower() != "bearer" or not value.strip():
        return None
    return value.strip()
