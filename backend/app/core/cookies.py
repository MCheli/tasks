"""Cookie names: the __Host- prefix when the deployment allows it.

A cookie named "__Host-..." is stored by the browser only if it is set with Secure, from a secure
origin, with Path=/ and without a Domain attribute (RFC 6265bis 4.1.3.2 and 5.7 step 21; MDN
Set-Cookie "Cookie prefixes"). Such a cookie can't be set or overwritten by another host under the
same domain, or from plain HTTP, so it can't be planted ("cookie tossing") into this app.

The prefix is used when TASKS_COOKIE_SECURE is true and TASKS_COOKIE_DOMAIN is unset; otherwise
(local HTTP, or a deployment sharing cookies across subdomains) the plain name is used. The old
plain-named cookie is not accepted once the prefix is on: accepting it would let a planted plain
cookie stand in for the protected one, which is what the prefix is for. Users sign in once more.

Every Set-Cookie for a prefixed name, deletions included, must carry Secure and Path=/, or the
browser ignores it. Use set_cookie / delete_cookie below rather than Response's methods directly.
"""

from __future__ import annotations

from starlette.responses import Response

from app.config import settings

HOST_PREFIX = "__Host-"


def host_prefix_allowed() -> bool:
    return bool(settings.COOKIE_SECURE) and not settings.COOKIE_DOMAIN


def cookie_name(base: str) -> str:
    """`base` with the __Host- prefix when the settings allow it, else `base`."""
    return f"{HOST_PREFIX}{base}" if host_prefix_allowed() else base


def set_cookie(response: Response, base: str, value: str, *, max_age: int) -> None:
    """Set the cookie `base` (named by cookie_name): HttpOnly, SameSite=Lax, Path=/."""
    response.set_cookie(
        key=cookie_name(base),
        value=value,
        max_age=max_age,
        path="/",
        domain=None if host_prefix_allowed() else settings.COOKIE_DOMAIN,
        secure=settings.COOKIE_SECURE,
        httponly=True,
        samesite="lax",
    )


def delete_cookie(response: Response, base: str) -> None:
    """Delete the cookie `base` (named by cookie_name), and a pre-prefix leftover of it."""
    response.delete_cookie(
        key=cookie_name(base),
        path="/",
        domain=None if host_prefix_allowed() else settings.COOKIE_DOMAIN,
        secure=settings.COOKIE_SECURE,
        httponly=True,
        samesite="lax",
    )
    drop_legacy_cookie(response, base)


def drop_legacy_cookie(response: Response, base: str) -> None:
    """With the prefix on, delete a leftover cookie under the plain name `base` from before the
    prefix (it was set host-only with Path=/). It is never read, so this only tidies the browser."""
    if host_prefix_allowed():
        response.delete_cookie(key=base, path="/", secure=True, httponly=True, samesite="lax")
