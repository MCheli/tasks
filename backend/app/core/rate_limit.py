"""Limit on failed password sign-ins, shared by every worker through Postgres.

Each failure is one row (login_failures) holding keyed hashes of the email and of the client
address (app/core/client_ip.py). Sign-in is refused while, inside the window, any of these
budgets is spent:

- the email from this address (TASKS_LOGIN_MAX_FAILURES_PER_EMAIL_AND_IP): the normal case,
  and someone guessing at an account from one place cannot lock its owner out elsewhere;
- this address across emails (TASKS_LOGIN_MAX_FAILURES_PER_IP): spraying many accounts;
- the email from anywhere (TASKS_LOGIN_MAX_FAILURES_PER_EMAIL): guessing from many addresses,
  or with a forged address header. This one can lock the account for the window; it is set
  high enough that only an attack reaches it.

A successful sign-in clears the email's failures from that address. Rows older than the window
are deleted as new failures arrive. The public demo has no password sign-in, so nothing here
writes there.
"""

from __future__ import annotations

import hashlib
import hmac
from datetime import timedelta

from sqlalchemy import and_, delete, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.login_failure import LoginFailure


def _key(kind: str, value: str) -> str:
    return hmac.new(
        settings.API_KEY_PEPPER.encode("utf-8"),
        f"{kind}:{value.strip().lower()}".encode(),
        hashlib.sha256,
    ).hexdigest()


def _window_start():
    return func.now() - timedelta(seconds=settings.LOGIN_WINDOW_SECONDS)


class FailedLoginLimiter:
    async def is_blocked(self, db: AsyncSession, email: str, ip: str) -> bool:
        e, i = _key("email", email), _key("ip", ip)
        pair, by_ip, by_email = (
            await db.execute(
                select(
                    func.count().filter(
                        and_(LoginFailure.email_key == e, LoginFailure.ip_key == i)
                    ),
                    func.count().filter(LoginFailure.ip_key == i),
                    func.count().filter(LoginFailure.email_key == e),
                ).where(
                    or_(LoginFailure.email_key == e, LoginFailure.ip_key == i),
                    LoginFailure.created_at > _window_start(),
                )
            )
        ).one()
        return (
            pair >= settings.LOGIN_MAX_FAILURES_PER_EMAIL_AND_IP
            or by_ip >= settings.LOGIN_MAX_FAILURES_PER_IP
            or by_email >= settings.LOGIN_MAX_FAILURES_PER_EMAIL
        )

    async def record_failure(self, db: AsyncSession, email: str, ip: str) -> None:
        await db.execute(delete(LoginFailure).where(LoginFailure.created_at <= _window_start()))
        db.add(LoginFailure(email_key=_key("email", email), ip_key=_key("ip", ip)))
        await db.flush()

    async def clear(self, db: AsyncSession, email: str, ip: str) -> None:
        await db.execute(
            delete(LoginFailure).where(
                LoginFailure.email_key == _key("email", email),
                LoginFailure.ip_key == _key("ip", ip),
            )
        )


login_limiter = FailedLoginLimiter()
