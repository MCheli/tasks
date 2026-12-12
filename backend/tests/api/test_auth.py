"""API tests for /api/auth/* endpoints."""

from __future__ import annotations

from urllib.parse import urlsplit


async def test_login_success_sets_cookie(client, test_user):
    resp = await client.post(
        "/api/auth/login",
        json={"email": test_user.email, "password": "secret"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["user"]["email"] == test_user.email
    assert "session" in resp.cookies


async def test_login_wrong_password(client, test_user):
    resp = await client.post(
        "/api/auth/login",
        json={"email": test_user.email, "password": "nope"},
    )
    assert resp.status_code == 401
    assert resp.json()["detail"] == "Invalid credentials"


async def test_login_unknown_email(client):
    resp = await client.post(
        "/api/auth/login",
        json={"email": "ghost@example.com", "password": "anything"},
    )
    assert resp.status_code == 401


async def test_login_validation_error(client):
    resp = await client.post("/api/auth/login", json={"email": "not-an-email", "password": ""})
    assert resp.status_code in (400, 422)


async def test_me_requires_auth(client):
    resp = await client.get("/api/auth/me")
    assert resp.status_code == 401


async def test_me_returns_current_user(authed_client, test_user):
    resp = await authed_client.get("/api/auth/me")
    assert resp.status_code == 200
    assert resp.json()["email"] == test_user.email


async def test_logout_clears_cookie(authed_client):
    resp = await authed_client.post("/api/auth/logout")
    assert resp.status_code == 204
    # Subsequent /me should be 401.
    me_resp = await authed_client.get("/api/auth/me")
    assert me_resp.status_code == 401


async def test_google_login_returns_503_when_unconfigured(client, monkeypatch):
    # Force the configured-check to fail, simulating an env without creds.
    from app.core import oauth as oauth_module

    monkeypatch.setattr(oauth_module, "is_google_configured", lambda: False)
    monkeypatch.setattr(oauth_module, "oauth_client", lambda: None)
    resp = await client.get("/api/auth/google/login")
    assert resp.status_code == 503


async def test_google_status_reports_unconfigured(client, monkeypatch):
    from app.core import oauth as oauth_module

    monkeypatch.setattr(oauth_module, "is_google_configured", lambda: False)
    # The auth router imports `is_google_configured` directly, so patch it
    # on the router module too.
    from app.routers import auth as auth_router

    monkeypatch.setattr(auth_router, "is_google_configured", lambda: False)
    resp = await client.get("/api/auth/google/status")
    assert resp.status_code == 200
    assert resp.json() == {"configured": False}


async def test_google_status_reports_configured_with_creds(client, monkeypatch):
    from app.routers import auth as auth_router

    monkeypatch.setattr(auth_router, "is_google_configured", lambda: True)
    resp = await client.get("/api/auth/google/status")
    assert resp.status_code == 200
    assert resp.json() == {"configured": True}


async def test_google_login_redirects_when_configured(client, monkeypatch):
    """Hitting /google/login with creds present should 302 to accounts.google.com."""
    from app.core import oauth as oauth_module
    from app.routers import auth as auth_router

    monkeypatch.setattr(oauth_module, "is_google_configured", lambda: True)
    monkeypatch.setattr(auth_router, "is_google_configured", lambda: True)
    # Don't actually hit Google — just confirm the router doesn't reject the
    # request before reaching the OAuth client. We rely on the configured
    # creds in .env (added during the Google OAuth setup step).
    resp = await client.get("/api/auth/google/login", follow_redirects=False)
    assert resp.status_code in (302, 307)
    location = urlsplit(resp.headers.get("location", ""))
    assert location.scheme == "https"
    assert location.hostname == "accounts.google.com"


def _from(ip: str) -> dict:
    """Headers NGINX/Cloudflare would add for a visitor at `ip` (the test client is trusted)."""
    return {"CF-Connecting-IP": ip}


async def _fail(client, email: str, ip: str, password: str = "nope"):
    return await client.post(
        "/api/auth/login", json={"email": email, "password": password}, headers=_from(ip)
    )


async def test_login_is_limited_after_repeated_failures(client, test_user):
    from app.config import settings

    for _ in range(settings.LOGIN_MAX_FAILURES_PER_EMAIL_AND_IP):
        assert (await _fail(client, test_user.email, "203.0.113.5")).status_code == 401
    # Even the right password is refused from that address until the window passes.
    resp = await _fail(client, test_user.email.upper(), "203.0.113.5", "secret")
    assert resp.status_code == 429
    # The owner signing in from somewhere else is not locked out by it.
    resp = await _fail(client, test_user.email, "198.51.100.7", "secret")
    assert resp.status_code == 200


async def test_login_failures_are_stored_in_the_database(client, test_user, db):
    """The budget lives in Postgres, so every worker and pod sees the same counts."""
    from sqlalchemy import func, select

    from app.models.login_failure import LoginFailure

    await _fail(client, test_user.email, "203.0.113.5")
    await _fail(client, "ghost@example.com", "203.0.113.5")
    rows = (await db.execute(select(LoginFailure))).scalars().all()
    assert len(rows) == 2
    assert {r.ip_key for r in rows} and len({r.ip_key for r in rows}) == 1
    # Stored hashed, never in the clear.
    assert all("203.0.113.5" not in r.ip_key and "@" not in r.email_key for r in rows)
    assert await db.scalar(select(func.count()).select_from(LoginFailure)) == 2


async def test_one_address_spraying_many_emails_is_limited(client, test_user, monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "LOGIN_MAX_FAILURES_PER_IP", 5)
    for n in range(5):
        assert (await _fail(client, f"user{n}@example.com", "203.0.113.9")).status_code == 401
    assert (await _fail(client, test_user.email, "203.0.113.9", "secret")).status_code == 429


async def test_one_email_from_many_addresses_is_limited(client, test_user, monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "LOGIN_MAX_FAILURES_PER_EMAIL", 6)
    for n in range(6):
        assert (await _fail(client, test_user.email, f"203.0.113.{n + 20}")).status_code == 401
    assert (await _fail(client, test_user.email, "198.51.100.1", "secret")).status_code == 429


async def test_successful_login_clears_failures(client, test_user):
    from app.config import settings

    for _ in range(settings.LOGIN_MAX_FAILURES_PER_EMAIL_AND_IP - 1):
        await _fail(client, test_user.email, "203.0.113.5")
    ok = await _fail(client, test_user.email, "203.0.113.5", "secret")
    assert ok.status_code == 200
    # The count starts again: one more failure is a 401, not a 429.
    assert (await _fail(client, test_user.email, "203.0.113.5")).status_code == 401


async def test_unknown_email_still_runs_a_password_check(client, test_user, monkeypatch):
    """Timing must not reveal which emails exist: an unknown email costs a bcrypt verify too."""
    from app.core import security

    calls = []
    real = security.pwd_ctx.verify

    def _counting(password, hashed):
        calls.append(hashed)
        return real(password, hashed)

    monkeypatch.setattr(security.pwd_ctx, "verify", _counting)
    assert (await _fail(client, "ghost@example.com", "203.0.113.5")).status_code == 401
    assert len(calls) == 1 and calls[0].startswith("$2")
    # A user without a password (Google only) costs the same.
    test_user.hashed_password = None
    assert (await _fail(client, test_user.email, "203.0.113.6")).status_code == 401
    assert len(calls) == 2


# ---------------------------------------------------------------------------
# Server-side session revocation (users.session_version)


async def test_logout_revokes_a_copied_cookie(authed_client, test_user):
    """Logout used to only delete the cookie; a copy of it must stop working too."""
    copied = authed_client.cookies.get("session")
    assert (await authed_client.post("/api/auth/logout")).status_code == 204
    authed_client.cookies.clear()
    authed_client.cookies.set("session", copied)
    resp = await authed_client.get("/api/auth/me")
    assert resp.status_code == 401
    assert test_user.session_version == 1


async def test_logout_ends_other_browsers_sessions(client, test_user):
    from app.core.security import session_token_for

    other_browser = session_token_for(test_user)
    login = await client.post(
        "/api/auth/login", json={"email": test_user.email, "password": "secret"}
    )
    assert login.status_code == 200
    await client.post("/api/auth/logout")
    client.cookies.clear()
    client.cookies.set("session", other_browser)
    assert (await client.get("/api/auth/me")).status_code == 401
    # Signing in again works and gets a cookie at the new version.
    login = await client.post(
        "/api/auth/login", json={"email": test_user.email, "password": "secret"}
    )
    assert login.status_code == 200
    assert (await client.get("/api/auth/me")).status_code == 200


async def test_password_change_revokes_sessions(client, test_user, db):
    from app.core.security import hash_password, session_token_for

    cookie = session_token_for(test_user)
    test_user.hashed_password = hash_password("new-secret")
    await db.flush()
    assert test_user.session_version == 1
    client.cookies.set("session", cookie)
    assert (await client.get("/api/auth/me")).status_code == 401


async def test_cookie_from_before_session_versions_is_accepted_once_and_reissued(client, test_user):
    """Cookies issued before the "sv" claim keep working (and get the claim) until the user's
    first sign-out or password change."""
    import jwt

    from app.config import settings
    from app.core.security import create_access_token, decode_session_token

    claims = jwt.decode(
        create_access_token(test_user.id), settings.JWT_SECRET, algorithms=["HS256"]
    )
    del claims["sv"]
    legacy = jwt.encode(claims, settings.JWT_SECRET, algorithm="HS256")
    client.cookies.set("session", legacy)
    resp = await client.get("/api/auth/me")
    assert resp.status_code == 200
    reissued = resp.cookies.get("session")
    assert reissued and decode_session_token(reissued).session_version == 0

    # After a sign-out elsewhere, a claimless cookie is refused.
    test_user.revoke_sessions()
    client.cookies.clear()
    client.cookies.set("session", legacy)
    assert (await client.get("/api/auth/me")).status_code == 401


async def test_demo_logout_does_not_revoke_the_shared_persona(client, test_user, monkeypatch):
    from app.config import settings
    from app.core.security import session_token_for

    monkeypatch.setattr(settings, "DEMO_MODE", True)
    client.cookies.set("session", session_token_for(test_user))
    assert (await client.post("/api/auth/logout")).status_code == 204
    assert test_user.session_version == 0


async def test_google_callback_refuses_unverified_email(client, test_user, monkeypatch):
    """An unverified Google address must not be linked to an existing account by email."""
    from types import SimpleNamespace

    from app.routers import auth as auth_router

    async def _token(_request):
        return {"userinfo": {"sub": "g-123", "email": test_user.email, "email_verified": False}}

    fake = SimpleNamespace(google=SimpleNamespace(authorize_access_token=_token))
    monkeypatch.setattr(auth_router, "oauth_client", lambda: fake)
    resp = await client.get("/api/auth/google/callback", follow_redirects=False)
    assert resp.status_code == 302
    assert resp.headers["location"] == "/login?error=unverified"
    assert "session" not in resp.cookies
    assert test_user.google_sub is None


async def test_google_callback_refuses_a_second_google_account_with_the_same_email(
    client, test_user, db, monkeypatch
):
    """Once a user is linked to a Google account, only that account signs in as them."""
    from types import SimpleNamespace

    from app.routers import auth as auth_router

    test_user.google_sub = "g-original"
    await db.flush()
    info = {"sub": "g-other", "email": test_user.email, "email_verified": True}

    async def _token(_request):
        return {"userinfo": info}

    fake = SimpleNamespace(google=SimpleNamespace(authorize_access_token=_token))
    monkeypatch.setattr(auth_router, "oauth_client", lambda: fake)
    resp = await client.get("/api/auth/google/callback", follow_redirects=False)
    assert resp.status_code == 302
    assert resp.headers["location"] == "/login?error=google"
    assert "session" not in resp.cookies
    await db.refresh(test_user)
    assert test_user.google_sub == "g-original"


async def test_google_callback_links_an_unlinked_user_by_verified_email(
    client, test_user, db, monkeypatch
):
    from types import SimpleNamespace

    from app.routers import auth as auth_router

    info = {"sub": "g-new", "email": test_user.email, "email_verified": True}

    async def _token(_request):
        return {"userinfo": info}

    fake = SimpleNamespace(google=SimpleNamespace(authorize_access_token=_token))
    monkeypatch.setattr(auth_router, "oauth_client", lambda: fake)
    resp = await client.get("/api/auth/google/callback", follow_redirects=False)
    assert resp.status_code == 302
    assert resp.headers["location"] == "/"
    assert "session" in resp.cookies
    await db.refresh(test_user)
    assert test_user.google_sub == "g-new"


# ---------------------------------------------------------------------------
# Google callback: never a JSON dead end (iPhone Home Screen web app has no back button).


class _FakeGoogle:
    def __init__(self, token=None, error=None):
        self._token, self._error = token, error

    async def authorize_access_token(self, _request):
        if self._error:
            raise self._error
        return self._token

    async def userinfo(self, token=None):
        return {}


def _fake_oauth(monkeypatch, **kwargs):
    from types import SimpleNamespace

    from app.routers import auth as auth_router

    monkeypatch.setattr(
        auth_router, "oauth_client", lambda: SimpleNamespace(google=_FakeGoogle(**kwargs))
    )


async def test_failed_google_callback_redirects_to_login(client, monkeypatch):
    from authlib.integrations.base_client.errors import MismatchingStateError

    _fake_oauth(monkeypatch, error=MismatchingStateError())
    resp = await client.get("/api/auth/google/callback", follow_redirects=False)
    assert resp.status_code == 302
    assert resp.headers["location"] == "/login?error=google"
    assert "session" not in resp.cookies


async def test_repeated_google_callback_with_a_session_opens_the_app(
    client, test_user, monkeypatch
):
    """iOS can deliver one sign-in's callback twice; the second copy fails but is already signed in."""
    from authlib.integrations.base_client.errors import OAuthError

    from app.core.security import session_token_for

    _fake_oauth(monkeypatch, error=OAuthError(error="invalid_grant"))
    client.cookies.set("session", session_token_for(test_user))
    try:
        resp = await client.get("/api/auth/google/callback", follow_redirects=False)
    finally:
        client.cookies.clear()
    assert resp.status_code == 302
    assert resp.headers["location"] == "/"

    client.cookies.set("session", "not-a-token")
    try:
        resp = await client.get("/api/auth/google/callback", follow_redirects=False)
    finally:
        client.cookies.clear()
    assert resp.headers["location"] == "/login?error=google"


async def test_google_callback_without_email_or_unverified_redirects(client, monkeypatch):
    _fake_oauth(monkeypatch, token={"userinfo": {"sub": "123"}})
    resp = await client.get("/api/auth/google/callback", follow_redirects=False)
    assert resp.headers["location"] == "/login?error=google"

    _fake_oauth(
        monkeypatch,
        token={"userinfo": {"sub": "123", "email": "x@example.com", "email_verified": False}},
    )
    resp = await client.get("/api/auth/google/callback", follow_redirects=False)
    assert resp.status_code == 302
    assert resp.headers["location"] == "/login?error=unverified"
    assert "session" not in resp.cookies
