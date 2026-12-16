"""__Host- cookie names when cookies are Secure (app/core/cookies.py).

A browser keeps a "__Host-" cookie only if it is Secure, has Path=/ and no Domain (RFC 6265bis
4.1.3.2, 5.7 step 21), and that applies to the Set-Cookie that deletes it too.
"""

from __future__ import annotations

from app.core.security import session_token_for
from tests.api.conftest import set_cookie_headers


def _assert_host_cookie(header: str) -> None:
    assert "; secure" in header
    assert "; path=/" in header and "; path=/;" in header + ";"
    assert "domain=" not in header
    assert "httponly" in header and "samesite=lax" in header


async def test_login_sets_host_prefixed_session_cookie(secure_cookies, test_user):
    resp = await secure_cookies.post(
        "/api/auth/login", json={"email": test_user.email, "password": "secret"}
    )
    assert resp.status_code == 200
    [session] = set_cookie_headers(resp, "__Host-session")
    _assert_host_cookie(session)
    assert "max-age=0" not in session
    # A pre-prefix "session" cookie in the browser is dropped (host-only, Path=/, as it was set).
    [legacy] = set_cookie_headers(resp, "session")
    assert "max-age=0" in legacy and "; path=/" in legacy and "domain=" not in legacy
    # The browser sends it back and it signs the user in.
    me = await secure_cookies.get("/api/auth/me")
    assert me.status_code == 200 and me.json()["email"] == test_user.email


async def test_plain_named_session_cookie_is_not_accepted_when_prefixed(secure_cookies, test_user):
    """A cookie planted under the plain name (e.g. by a sibling subdomain) must not count."""
    secure_cookies.cookies.set("session", session_token_for(test_user))
    assert (await secure_cookies.get("/api/auth/me")).status_code == 401
    assert (await secure_cookies.get("/api/tasks")).status_code == 401


async def test_logout_deletes_the_prefixed_cookie_with_secure_and_path(secure_cookies, test_user):
    await secure_cookies.post(
        "/api/auth/login", json={"email": test_user.email, "password": "secret"}
    )
    copied = secure_cookies.cookies.get("__Host-session")
    resp = await secure_cookies.post("/api/auth/logout")
    assert resp.status_code == 204
    [deleted] = set_cookie_headers(resp, "__Host-session")
    _assert_host_cookie(deleted)
    assert "max-age=0" in deleted
    # Sign-out still revokes server-side: the copied cookie is dead.
    secure_cookies.cookies.set("__Host-session", copied)
    assert (await secure_cookies.get("/api/auth/me")).status_code == 401


async def test_cookie_domain_keeps_the_plain_name(client, test_user, monkeypatch):
    """With TASKS_COOKIE_DOMAIN set the prefix is impossible (it forbids Domain): plain name."""
    from app.config import settings

    monkeypatch.setattr(settings, "COOKIE_SECURE", True)
    monkeypatch.setattr(settings, "COOKIE_DOMAIN", "example.com")
    client.base_url = "https://test"
    resp = await client.post(
        "/api/auth/login", json={"email": test_user.email, "password": "secret"}
    )
    assert resp.status_code == 200
    [session] = set_cookie_headers(resp, "session")
    assert "domain=example.com" in session and "; secure" in session
    assert not set_cookie_headers(resp, "__Host-session")


async def test_http_without_secure_keeps_the_plain_name(client, test_user):
    resp = await client.post(
        "/api/auth/login", json={"email": test_user.email, "password": "secret"}
    )
    [session] = set_cookie_headers(resp, "session")
    assert "; secure" not in session
    assert not set_cookie_headers(resp, "__Host-session")
