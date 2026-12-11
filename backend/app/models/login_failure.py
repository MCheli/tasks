"""Failed password sign-ins, one row per failure (see app/core/rate_limit.py).

Kept in Postgres so every uvicorn worker and every pod shares one budget. Emails and client
addresses are stored as keyed hashes, not in the clear; rows older than the window are
deleted as new failures come in.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import BigInteger, DateTime, Index, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class LoginFailure(Base):
    __tablename__ = "login_failures"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    email_key: Mapped[str] = mapped_column(String(64), nullable=False)
    ip_key: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        Index("ix_login_failures_email", "email_key", "created_at"),
        Index("ix_login_failures_ip", "ip_key", "created_at"),
        Index("ix_login_failures_created", "created_at"),
    )
