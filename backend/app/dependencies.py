"""FastAPI dependencies — get_db, get_current_user."""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi import Cookie, Depends, Header, HTTPException, Response, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.core.security import decode_session_token, refreshed_access_token, session_is_current
from app.db.session import get_db
from app.models.api_key import ApiKey
from app.models.user import User

SESSION_COOKIE = "session"
API_KEY_HEADER = "X-API-Key"


def set_session_cookie(response: Response, token: str) -> None:
    response.set_cookie(
        key=SESSION_COOKIE,
        value=token,
        httponly=True,
        secure=settings.COOKIE_SECURE,
        samesite="lax",
        max_age=settings.JWT_EXPIRE_DAYS * 24 * 60 * 60,
        domain=settings.COOKIE_DOMAIN,
        path="/",
    )


def clear_session_cookie(response: Response) -> None:
    response.delete_cookie(
        key=SESSION_COOKIE,
        domain=settings.COOKIE_DOMAIN,
        path="/",
    )


async def get_current_user(
    response: Response,
    session: str | None = Cookie(default=None, alias=SESSION_COOKIE),
    x_api_key: str | None = Header(default=None, alias=API_KEY_HEADER),
    db: AsyncSession = Depends(get_db),
) -> User:
    """Resolve the current user from an X-API-Key header or session cookie.

    The header is checked first so programmatic clients aren't forced to also
    clear cookies. Either path returns the owning User; both raise 401 on
    failure with no information about which method failed. A session cookie
    that is due for renewal is re-issued on the response (see core.security).
    """
    if x_api_key:
        return await _user_from_api_key(db, x_api_key)

    if not session:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Not authenticated")
    if not session:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Not authenticated")
    user = await user_from_session_cookie(db, session, response)
    if user is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid session")
    return user


async def user_from_session_cookie(
    db: AsyncSession, session: str | None, response: Response | None = None
) -> User | None:
    """The user a session cookie belongs to, if it is valid and not revoked, else None.

    Revocation: the cookie's "sv" claim must match users.session_version (see
    core.security.session_is_current). With `response`, a cookie that is due for renewal, or
    that predates the claim, is re-issued on it.
    """
    if not session:
        return None
    token = decode_session_token(session)
    if not token:
        return None
    user = await db.scalar(select(User).where(User.id == token.user_id))
    if user is None or not session_is_current(token, user.session_version):
        return None
    if response is not None:
        renewed = refreshed_access_token(
            token, user.session_version or 0, force=token.session_version is None
        )
        if renewed:
            set_session_cookie(response, renewed)
    return user


async def _user_from_api_key(db: AsyncSession, raw: str) -> User:
    if not raw.startswith(ApiKey.KEY_PREFIX):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid API key")
    key_hash = ApiKey.hash_key(raw)
    result = await db.execute(
        select(ApiKey).where(ApiKey.key_hash == key_hash, ApiKey.is_active.is_(True))
    )
    record = result.scalar_one_or_none()
    if not record:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid API key")

    user_result = await db.execute(select(User).where(User.id == record.user_id))
    user = user_result.scalar_one_or_none()
    if not user:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid API key")

    if not settings.DEMO_MODE:  # the demo's sessions are read-only
        record.last_used_at = datetime.now(UTC)
    return user
