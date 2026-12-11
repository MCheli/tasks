"""Authentication routes — login, logout, me, Google OAuth."""

from __future__ import annotations

import logging

from fastapi import APIRouter, Cookie, Depends, HTTPException, Request, Response, status
from fastapi.responses import RedirectResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.core.client_ip import client_ip
from app.core.oauth import is_google_configured, oauth_client
from app.core.rate_limit import login_limiter
from app.core.security import burn_password_check, session_token_for, verify_password
from app.db.session import get_db
from app.dependencies import (
    SESSION_COOKIE,
    clear_session_cookie,
    get_current_user,
    set_session_cookie,
    user_from_session_cookie,
)
from app.models.user import User
from app.schemas.auth import LoginRequest, LoginResponse
from app.schemas.user import UserOut

logger = logging.getLogger("tasks.auth")

router = APIRouter()


@router.post("/login", response_model=LoginResponse)
async def login(
    payload: LoginRequest,
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db),
) -> LoginResponse:
    """Email/password login. Returns the user and sets a session cookie.

    Failures are limited per email and client address, in the database (core.rate_limit).
    Every failure costs one bcrypt check, also for unknown emails, so timing does not tell
    which emails have accounts.
    """
    ip = client_ip(request)
    if await login_limiter.is_blocked(db, payload.email, ip):
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS, "Too many failed sign-ins. Try again later."
        )
    user = await db.scalar(select(User).where(User.email == payload.email.lower()))
    # Email comparison is case-insensitive; store as-typed but match lower.
    if not user:
        # Fall back to as-typed match in case the DB has mixed case.
        user = await db.scalar(select(User).where(User.email == payload.email))

    if user is not None and user.hashed_password:
        ok = verify_password(payload.password, user.hashed_password)
    else:
        burn_password_check(payload.password)
        ok = False
    if not ok:
        await login_limiter.record_failure(db, payload.email, ip)
        await db.commit()  # get_db rolls back on the exception below; keep the failure
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid credentials")

    await login_limiter.clear(db, payload.email, ip)
    set_session_cookie(response, session_token_for(user))
    return LoginResponse(user=UserOut.model_validate(user))


@router.post("/demo", response_model=LoginResponse)
async def demo_login(response: Response, db: AsyncSession = Depends(get_db)) -> LoginResponse:
    """Public demo only: sign in as the demo persona, no password. 404 everywhere else."""
    if not settings.DEMO_MODE:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Not found")
    user = await db.scalar(select(User).where(User.email == settings.DEMO_USER_EMAIL))
    if not user:
        # The nightly restart reseeds before serving; this only shows mid-rebuild.
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "The demo is being rebuilt. Try again in a minute.",
        )
    set_session_cookie(response, session_token_for(user))
    return LoginResponse(user=UserOut.model_validate(user))


@router.get("/config")
async def auth_config() -> dict:
    """What the login page needs to know about this deployment."""
    return {
        "google_configured": is_google_configured(),
        "demo_mode": settings.DEMO_MODE,
        "demo_url": settings.DEMO_URL,
    }


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(
    response: Response,
    session: str | None = Cookie(default=None, alias=SESSION_COOKIE),
    db: AsyncSession = Depends(get_db),
) -> None:
    """Sign out: the cookie is deleted and, server-side, every session cookie of the user
    stops being accepted (users.session_version is bumped), so a copied cookie is dead too.

    The connector's OAuth tokens and API keys are separate credentials and stay valid. The
    public demo's persona is shared by every visitor, so there sign-out only drops the cookie.
    """
    if not settings.DEMO_MODE:
        user = await user_from_session_cookie(db, session)
        if user is not None:
            user.revoke_sessions()
    clear_session_cookie(response)


@router.get("/me", response_model=UserOut)
async def me(user: User = Depends(get_current_user)) -> UserOut:
    return UserOut.model_validate(user)


# ---------------------------------------------------------------------------
# Google OAuth scaffolds — return informative responses until wired.
# ---------------------------------------------------------------------------


@router.get("/google/login")
async def google_login(request: Request):
    """Redirect the browser to Google's OAuth consent screen."""
    oauth = oauth_client()
    if oauth is None:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "Google OAuth is not configured. Set TASKS_GOOGLE_CLIENT_ID and "
            "TASKS_GOOGLE_CLIENT_SECRET, then restart.",
        )
    # Prefer the explicit env-configured redirect URI. If unset, fall back
    # to deriving one from the current request — useful in dev when the
    # user hasn't filled in TASKS_GOOGLE_REDIRECT_URI.
    redirect_uri = settings.GOOGLE_REDIRECT_URI or str(request.url_for("google_callback"))
    return await oauth.google.authorize_redirect(request, redirect_uri)


def _sign_in_failed(reason: str) -> RedirectResponse:
    """Send a failed Google sign-in back to the login page, which explains it and offers a retry.

    A JSON error is a dead end in an iPhone Home Screen web app: there is no back button.
    """
    return RedirectResponse(url=f"/login?error={reason}", status_code=status.HTTP_302_FOUND)


@router.get("/google/callback", name="google_callback")
async def google_callback(
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db),
):
    """Exchange the authorization code, upsert the user, set session cookie.

    Every failure redirects to /login?error=<reason> (google, unverified) rather than returning
    JSON. A Home Screen web app on iOS can deliver the callback twice for one sign-in (once from
    the app, once from the in-app browser that showed Google's page); the second copy fails the
    state/code check. If that request already carries a valid session, it goes to the app.
    """
    # The MCP connector's sign-in uses this same registered redirect URI, with a state signed by
    # the app (app/mcp/oauth.py). Recognise it before Authlib looks for its own state cookie.
    from app.mcp.oauth import BINDING_COOKIE, complete_google_sign_in, decode_state

    pending = decode_state(request.query_params.get("state"))
    if pending is not None:
        target = await complete_google_sign_in(
            db,
            pending,
            request.query_params.get("code"),
            request.query_params.get("error"),
            binding_nonce=request.cookies.get(BINDING_COOKIE),
        )
        redirect = RedirectResponse(url=target, status_code=status.HTTP_302_FOUND)
        redirect.delete_cookie(BINDING_COOKIE, path="/")
        return redirect

    oauth = oauth_client()
    if oauth is None:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "Google OAuth is not configured.",
        )

    try:
        token = await oauth.google.authorize_access_token(request)
    except Exception as exc:  # noqa: BLE001 — Authlib raises various subclasses
        existing = request.cookies.get(SESSION_COOKIE)
        if existing and await user_from_session_cookie(db, existing) is not None:
            logger.info(
                "Google callback failed (%s) but the request is already signed in; opening the app",
                type(exc).__name__,
            )
            return RedirectResponse(url="/", status_code=status.HTTP_302_FOUND)
        logger.warning("Google OAuth code exchange failed: %s: %s", type(exc).__name__, exc)
        return _sign_in_failed("google")

    userinfo = token.get("userinfo")
    if not userinfo:
        # Older flows: hit the userinfo endpoint explicitly.
        userinfo = (await oauth.google.userinfo(token=token)) or {}

    sub = userinfo.get("sub")
    email = userinfo.get("email")
    if not sub or not email:
        logger.warning("Google userinfo missing sub or email (keys: %s)", sorted(userinfo))
        return _sign_in_failed("google")
    # An unverified address must not be able to claim an existing account by email.
    if userinfo.get("email_verified") not in (True, "true"):
        logger.warning("Google sign-in refused: email not verified for sub %s", sub)
        return _sign_in_failed("unverified")

    # Upsert: prefer match-by-google_sub; fall back to match-by-email
    # (covers the case where the user was first created via password and
    # is now linking Google for the first time).
    user = await db.scalar(select(User).where(User.google_sub == sub))
    if not user:
        user = await db.scalar(select(User).where(User.email == email))
        if user is not None and user.google_sub and user.google_sub != sub:
            # The account is already linked to a different Google identity. A second Google
            # account that ends up with the same address must not sign in as that user.
            logger.warning("Google sign-in refused: email already linked to another Google account")
            return _sign_in_failed("google")

    if user is None:
        user = User(
            email=email,
            google_sub=sub,
            display_name=userinfo.get("name"),
        )
        db.add(user)
    else:
        if not user.google_sub:
            user.google_sub = sub
        if not user.display_name and userinfo.get("name"):
            user.display_name = userinfo["name"]

    await db.flush()
    await db.refresh(user)

    # Issue a session cookie, then bounce to the SPA root.
    session_token = session_token_for(user)
    redirect = RedirectResponse(url="/", status_code=status.HTTP_302_FOUND)
    set_session_cookie(redirect, session_token)
    return redirect


@router.get("/google/status")
async def google_status() -> dict[str, bool]:
    """Surfaces whether Google login is currently usable. Used by the UI to
    enable/disable the SSO button without a network round-trip to Google."""
    return {"configured": is_google_configured()}
