"""User model."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import DateTime, Integer, String, event, func
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.orm.base import NEVER_SET, NO_VALUE

from app.db.base import Base


class User(Base):
    __tablename__ = "users"

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    email: Mapped[str] = mapped_column(String(255), unique=True, nullable=False, index=True)
    hashed_password: Mapped[str | None] = mapped_column(String(255), nullable=True)
    google_sub: Mapped[str | None] = mapped_column(String(255), unique=True, nullable=True)
    display_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # Every session cookie carries the version it was issued under ("sv"); a cookie with an
    # older version is refused. Signing out and changing the password bump it, which ends
    # every browser session of the user at once (see app/core/security.py).
    session_version: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )

    def revoke_sessions(self) -> None:
        """End every browser session of this user (their cookies stop being accepted)."""
        self.session_version = (self.session_version or 0) + 1

    def __repr__(self) -> str:  # pragma: no cover
        return f"<User id={self.id} email={self.email}>"


@event.listens_for(User.hashed_password, "set", active_history=True)
def _password_changed(target: User, value, oldvalue, _initiator) -> None:
    """A changed password signs the user out everywhere, whichever code path changes it."""
    if oldvalue in (NO_VALUE, NEVER_SET) or oldvalue == value:
        return  # a new user, or no change
    target.revoke_sessions()
