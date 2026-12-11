"""The d4e5f6a7b8c9 migration: existing users get session_version 0, existing connector tokens
keep working with no family, login_failures exists; downgrade is clean.

Runs Alembic for real against the test database, like test_migration_agent_lists.py.
"""

from __future__ import annotations

import pytest
from sqlalchemy import text

from alembic import command
from app.db.base import Base
from tests.unit.test_migration_agent_lists import _alembic, _run

USER = "11111111-1111-1111-1111-111111111111"


@pytest.mark.usefixtures("engine")
async def test_migration_keeps_users_and_connector_tokens(engine):
    cfg = _alembic()
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.execute(text("DROP TABLE IF EXISTS alembic_version"))

    await _run(lambda: command.upgrade(cfg, "c3d4e5f6a7b8"))
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO users (id, email, created_at, updated_at) VALUES "
                f"('{USER}', 'old@example.com', now(), now())"
            )
        )
        await conn.execute(
            text(
                "INSERT INTO mcp_oauth_tokens (token_hash, kind, pair_id, client_id, user_id) "
                f"VALUES ('h1', 'refresh', gen_random_uuid(), 'c1', '{USER}')"
            )
        )

    await _run(lambda: command.upgrade(cfg, "head"))
    async with engine.begin() as conn:
        version = (await conn.execute(text("SELECT version_num FROM alembic_version"))).scalar()
        assert version == "d4e5f6a7b8c9"
        sv = (await conn.execute(text("SELECT session_version FROM users"))).scalar()
        assert sv == 0
        token = (
            await conn.execute(text("SELECT family_id, revoked_at FROM mcp_oauth_tokens"))
        ).one()
        assert token == (None, None)
        await conn.execute(text("INSERT INTO login_failures (email_key, ip_key) VALUES ('e', 'i')"))
        n = (await conn.execute(text("SELECT count(*) FROM login_failures"))).scalar()
        assert n == 1

    await _run(lambda: command.downgrade(cfg, "c3d4e5f6a7b8"))
    async with engine.begin() as conn:
        cols = {
            r[0]
            for r in await conn.execute(
                text("SELECT column_name FROM information_schema.columns WHERE table_name='users'")
            )
        }
        assert "session_version" not in cols
        await conn.execute(text("DROP TABLE IF EXISTS alembic_version"))
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)
