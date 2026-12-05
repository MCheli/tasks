"""API tests for /api/auth/* endpoints."""

from __future__ import annotations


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
    assert "accounts.google.com" in resp.headers.get("location", "")


async def test_login_is_limited_after_repeated_failures(client, test_user):
    from app.core.rate_limit import login_limiter

    login_limiter.reset()
    try:
        for _ in range(login_limiter.max_failures):
            resp = await client.post(
                "/api/auth/login", json={"email": test_user.email, "password": "nope"}
            )
            assert resp.status_code == 401
        # Even the right password is refused until the window passes.
        resp = await client.post(
            "/api/auth/login", json={"email": test_user.email.upper(), "password": "secret"}
        )
        assert resp.status_code == 429
    finally:
        login_limiter.reset()


async def test_successful_login_clears_failures(client, test_user):
    from app.core.rate_limit import login_limiter

    login_limiter.reset()
    try:
        for _ in range(login_limiter.max_failures - 1):
            await client.post("/api/auth/login", json={"email": test_user.email, "password": "no"})
        ok = await client.post(
            "/api/auth/login", json={"email": test_user.email, "password": "secret"}
        )
        assert ok.status_code == 200
        bad = await client.post(
            "/api/auth/login", json={"email": test_user.email, "password": "no"}
        )
        assert bad.status_code == 401
    finally:
        login_limiter.reset()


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

    from app.core.security import create_access_token

    _fake_oauth(monkeypatch, error=OAuthError(error="invalid_grant"))
    client.cookies.set("session", create_access_token(test_user.id))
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
