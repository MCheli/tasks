"""session revocation, shared login limits, refresh-token families

Revision ID: d4e5f6a7b8c9
Revises: c3d4e5f6a7b8
Create Date: 2026-12-11 12:00:00.000000

- users.session_version (0 for everyone): session cookies carry it; sign-out and password
  changes bump it. Cookies issued before this have no version and keep working while it is 0.
- login_failures: failed password sign-ins, shared by every worker (replaces the per-process
  in-memory counter).
- mcp_oauth_tokens.family_id: pairs chained by refresh rotation. Existing rows stay NULL and
  count as their own family (their pair_id), so connectors signed in today keep their tokens.
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "d4e5f6a7b8c9"
down_revision: Union[str, None] = "c3d4e5f6a7b8"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column("session_version", sa.Integer(), server_default="0", nullable=False),
    )

    op.create_table(
        "login_failures",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("email_key", sa.String(length=64), nullable=False),
        sa.Column("ip_key", sa.String(length=64), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_login_failures_email", "login_failures", ["email_key", "created_at"])
    op.create_index("ix_login_failures_ip", "login_failures", ["ip_key", "created_at"])
    op.create_index("ix_login_failures_created", "login_failures", ["created_at"])

    op.add_column("mcp_oauth_tokens", sa.Column("family_id", sa.UUID(), nullable=True))
    op.create_index("ix_mcp_oauth_tokens_family", "mcp_oauth_tokens", ["family_id"])


def downgrade() -> None:
    op.drop_index("ix_mcp_oauth_tokens_family", table_name="mcp_oauth_tokens")
    op.drop_column("mcp_oauth_tokens", "family_id")
    op.drop_index("ix_login_failures_created", table_name="login_failures")
    op.drop_index("ix_login_failures_ip", table_name="login_failures")
    op.drop_index("ix_login_failures_email", table_name="login_failures")
    op.drop_table("login_failures")
    op.drop_column("users", "session_version")
