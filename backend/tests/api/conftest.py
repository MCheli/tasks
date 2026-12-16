"""Fixtures specific to API-level tests."""

from __future__ import annotations

import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from app.db.session import get_db
from app.dependencies import get_current_user  # noqa: F401  (for type clarity)
from app.main import app
from app.mcp import db as mcp_db
from app.mcp import mount


class _Shared:
    """`async with mcp_db.session() as db` handing out the test transaction's session."""

    def __init__(self, db):
        self._db = db

    async def __aenter__(self):
        return self._db

    async def __aexit__(self, *_exc):
        return False


@pytest_asyncio.fixture(scope="session", loop_scope="session")
async def mcp_transport():
    """The streamable HTTP session manager runs once for the whole test session (it can't be
    restarted), as the app lifespan would do in production.

    anyio task groups must be entered and exited in the same task, and pytest-asyncio runs
    fixture setup and teardown in different ones, so the lifespan lives in its own task.
    """
    import asyncio

    started, stop = asyncio.Event(), asyncio.Event()

    async def _run():
        async with mount.lifespan():
            started.set()
            await stop.wait()

    runner = asyncio.create_task(_run())
    await started.wait()
    yield
    stop.set()
    await runner


@pytest_asyncio.fixture(loop_scope="session")
async def mcp_client(client, db, mcp_transport, monkeypatch):
    monkeypatch.setattr(mcp_db, "session", lambda: _Shared(db))
    return client


@pytest_asyncio.fixture(loop_scope="session")
async def client(db):
    """An httpx AsyncClient bound to the FastAPI app, sharing the test DB session.

    Override `get_db` so every request inside a test sees the same transaction
    that the test fixtures already populated.
    """

    async def _override_db():
        # IMPORTANT: do NOT commit inside this override; the outer fixture
        # rolls back the transaction at end-of-test. We yield the session
        # without commit/rollback semantics here.
        yield db

    app.dependency_overrides[get_db] = _override_db
    transport = ASGITransport(app=app)
    async with AsyncClient(
        transport=transport,
        base_url="http://test",
    ) as c:
        yield c
    app.dependency_overrides.clear()


@pytest_asyncio.fixture(loop_scope="session")
async def authed_client(client, test_user):
    """Client with a session cookie set for `test_user` (password: 'secret')."""
    resp = await client.post(
        "/api/auth/login",
        json={"email": test_user.email, "password": "secret"},
    )
    assert resp.status_code == 200, resp.text
    return client


@pytest_asyncio.fixture(loop_scope="session")
async def secure_cookies(client, monkeypatch):
    """Production cookie settings (Secure, no Domain), so cookies get the __Host- prefix. The
    client talks https, or its cookie jar would not send Secure cookies back."""
    from app.config import settings

    monkeypatch.setattr(settings, "COOKIE_SECURE", True)
    monkeypatch.setattr(settings, "COOKIE_DOMAIN", None)
    client.base_url = "https://test"
    return client


def set_cookie_headers(resp, name: str) -> list[str]:
    """The response's Set-Cookie headers for cookie `name` (exact name), lowercased."""
    return [h.lower() for h in resp.headers.get_list("set-cookie") if h.split("=", 1)[0] == name]
