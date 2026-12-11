"""Password hashing and JWT helpers."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID

import jwt
from passlib.context import CryptContext

from app.config import settings

# bcrypt only — keep it simple, matches AGENT_INSTRUCTIONS direction.
pwd_ctx = CryptContext(schemes=["bcrypt"], deprecated="auto")


def hash_password(password: str) -> str:
    return pwd_ctx.hash(password)


def verify_password(password: str, hashed: str) -> bool:
    if not hashed:
        return False
    try:
        return pwd_ctx.verify(password, hashed)
    except ValueError:
        # Malformed hash, etc.
        return False


# A real bcrypt hash of a random string, made once per process. Verifying against it when the
# email is unknown (or has no password) makes every failed sign-in cost one bcrypt check, so
# the response time does not tell which emails have accounts.
_DUMMY_HASH: str | None = None


def burn_password_check(password: str) -> None:
    global _DUMMY_HASH
    if _DUMMY_HASH is None:
        import secrets

        _DUMMY_HASH = hash_password(secrets.token_urlsafe(16))
    verify_password(password, _DUMMY_HASH)


@dataclass(frozen=True)
class SessionToken:
    user_id: UUID
    issued_at: int
    expires_at: int
    auth_time: int  # when the user signed in; refreshes keep it
    # users.session_version when the token was issued; None for tokens from before it existed.
    session_version: int | None = None


def _expiry(now: int, auth_time: int) -> int:
    return min(
        now + int(timedelta(days=settings.JWT_EXPIRE_DAYS).total_seconds()),
        auth_time + int(timedelta(days=settings.JWT_MAX_SESSION_DAYS).total_seconds()),
    )


def create_access_token(
    user_id: UUID, auth_time: int | None = None, session_version: int = 0
) -> str:
    now = int(datetime.now(UTC).timestamp())
    auth_time = now if auth_time is None else auth_time
    payload = {
        "sub": str(user_id),
        "iat": now,
        "exp": _expiry(now, auth_time),
        "auth_time": auth_time,
        "sv": session_version,
    }
    return jwt.encode(payload, settings.JWT_SECRET, algorithm=settings.JWT_ALGORITHM)


def session_token_for(user) -> str:
    """A new session cookie value for `user` (a models.User), at their current version."""
    return create_access_token(user.id, session_version=user.session_version or 0)


def decode_session_token(token: str) -> SessionToken | None:
    """Return the token's claims, or None if invalid/expired."""
    try:
        payload = jwt.decode(token, settings.JWT_SECRET, algorithms=[settings.JWT_ALGORITHM])
        issued_at = int(payload["iat"])
        sv = payload.get("sv")
        return SessionToken(
            user_id=UUID(payload["sub"]),
            issued_at=issued_at,
            expires_at=int(payload["exp"]),
            # Tokens from before auth_time existed: treat the issue time as the sign-in time.
            auth_time=int(payload.get("auth_time", issued_at)),
            session_version=None if sv is None else int(sv),
        )
    except (jwt.PyJWTError, ValueError, KeyError, TypeError):
        return None


def decode_access_token(token: str) -> UUID | None:
    """Return the user_id encoded in the token, or None if invalid/expired."""
    session = decode_session_token(token)
    return session.user_id if session else None


def session_is_current(session: SessionToken, user_session_version: int) -> bool:
    """Whether a decoded cookie still stands against the user's current session version.

    A cookie from before the "sv" claim existed is accepted only while the user's version is
    still 0, i.e. they have not signed out or changed their password since this shipped; the
    caller then reissues it with the claim. So existing sign-ins keep working, and the first
    sign-out (or password change) ends them along with everything else.
    """
    current = user_session_version or 0
    if session.session_version is None:
        return current == 0
    return session.session_version == current


def refreshed_access_token(
    session: SessionToken, session_version: int = 0, force: bool = False
) -> str | None:
    """Return a renewed token for this session, or None if it isn't due or can't be extended.

    `force` reissues now (keeping the session's expiry rules), for a cookie without "sv".
    """
    now = int(datetime.now(UTC).timestamp())
    refresh_after = int(timedelta(hours=settings.JWT_REFRESH_AFTER_HOURS).total_seconds())
    if not force and now - session.issued_at < refresh_after:
        return None
    if not force and _expiry(now, session.auth_time) <= session.expires_at:
        return None  # already at the session's hard limit
    return create_access_token(
        session.user_id, auth_time=session.auth_time, session_version=session_version
    )
