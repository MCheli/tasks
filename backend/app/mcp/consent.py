"""The connector's consent page: /authorize/consent.

/authorize (the SDK handler + TasksOAuthProvider.authorize) validates the client and sends the
browser here with the pending request, signed. This page names the client and the host its
code will be sent to, and asks Approve or Deny.

- GET shows the page and sets the binding cookie (a random nonce, HttpOnly, SameSite=Lax) that
  ties the rest of the flow to this browser. The form carries a token derived from the nonce.
- POST checks the form token against the cookie (a cross-site POST carries no Lax cookie, so
  this is also the CSRF check). Deny sends the client access_denied. Approve sends the browser
  to Google with a state that holds the hash of the nonce; the Google callback (routers/auth.py
  -> oauth.complete_google_sign_in) only issues a code if the same cookie comes back with it.

The page is plain server-rendered HTML with no script; every value shown is escaped.
"""

from __future__ import annotations

import hmac
import logging
import secrets
from html import escape
from urllib.parse import urlsplit

from starlette.requests import Request
from starlette.responses import HTMLResponse, RedirectResponse, Response

from app.config import settings
from app.dependencies import SESSION_COOKIE, user_from_session_cookie
from app.mcp import db as mcp_db
from app.mcp.oauth import (
    BINDING_COOKIE,
    STATE_TTL_SECONDS,
    _redirect_with,
    binding_hash,
    csrf_token,
    decode_request,
    encode_state,
    google_authorize_url,
    redirect_allowed,
)
from app.models.mcp_oauth import OAuthClient

logger = logging.getLogger("tasks.mcp.consent")

NO_STORE = {"Cache-Control": "no-store"}

_PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Connect to Tasks</title>
<style>
  :root {{ color-scheme: light dark; }}
  body {{ font-family: -apple-system, system-ui, sans-serif; margin: 0; padding: 24px 16px;
         background: Canvas; color: CanvasText; }}
  main {{ max-width: 420px; margin: 8vh auto 0; }}
  h1 {{ font-size: 1.4rem; margin: 0 0 16px; }}
  p {{ line-height: 1.5; }}
  .who {{ font-weight: 600; word-break: break-word; }}
  .host {{ font-family: ui-monospace, monospace; word-break: break-all; }}
  .actions {{ display: flex; gap: 12px; margin-top: 24px; }}
  button {{ flex: 1; font-size: 1rem; padding: 12px; border-radius: 8px; cursor: pointer;
           border: 1px solid GrayText; background: transparent; color: inherit; }}
  button[value=approve] {{ background: #2563eb; border-color: #2563eb; color: #fff; }}
  .muted {{ opacity: .7; font-size: .9rem; }}
</style>
</head>
<body>
<main>
  <h1>Connect to Tasks?</h1>
  <p><span class="who">{client_name}</span> wants access to your Tasks lists: it will be able
  to read, create and change tasks.</p>
  <p>After you approve, the sign-in is sent to <span class="host">{redirect_host}</span>.</p>
  {signed_in}
  <form method="post" action="{action}">
    <input type="hidden" name="request" value="{request}">
    <input type="hidden" name="csrf" value="{csrf}">
    <div class="actions">
      <button type="submit" name="decision" value="deny">Deny</button>
      <button type="submit" name="decision" value="approve">Approve</button>
    </div>
  </form>
  <p class="muted">Approve continues to Google to confirm your account. Only allowed
  accounts can connect.</p>
</main>
</body>
</html>
"""


def _error(message: str, status: int = 400) -> HTMLResponse:
    body = (
        "<!doctype html><meta charset='utf-8'><title>Tasks</title>"
        f"<p style='font-family:system-ui;padding:24px'>{escape(message)}</p>"
    )
    return HTMLResponse(body, status_code=status, headers=NO_STORE)


async def _client_name(client_id: str) -> str | None:
    async with mcp_db.session() as db:
        row = await db.get(OAuthClient, client_id)
    if row is None:
        return None
    return (row.client_name or "An unnamed app").strip()


async def consent_page(request: Request) -> Response:
    if request.method == "POST":
        return await _decide(request)
    raw = request.query_params.get("request")
    pending = decode_request(raw)
    if pending is None or not redirect_allowed(str(pending.get("redirect_uri"))):
        return _error("This sign-in link has expired or is not valid. Start again from the app.")
    name = await _client_name(pending["client_id"])
    if name is None:
        return _error("This app is not registered. Start again from the app.")

    signed_in = ""
    cookie = request.cookies.get(SESSION_COOKIE)
    if cookie:
        async with mcp_db.session() as db:
            user = await user_from_session_cookie(db, cookie)
        if user is not None:
            signed_in = f'<p class="muted">Signed in to Tasks as {escape(user.email)}.</p>'

    nonce = secrets.token_urlsafe(32)
    html = _PAGE.format(
        client_name=escape(name),
        redirect_host=escape(urlsplit(pending["redirect_uri"]).netloc),
        signed_in=signed_in,
        action=escape(request.url.path),
        request=escape(raw or ""),
        csrf=escape(csrf_token(nonce)),
    )
    response = HTMLResponse(html, headers=NO_STORE)
    response.set_cookie(
        BINDING_COOKIE,
        nonce,
        max_age=STATE_TTL_SECONDS,
        path="/",
        httponly=True,
        secure=settings.COOKIE_SECURE,
        samesite="lax",
    )
    return response


async def _decide(request: Request) -> Response:
    form = await request.form()
    pending = decode_request(str(form.get("request") or ""))
    if pending is None or not redirect_allowed(str(pending.get("redirect_uri"))):
        return _error("This sign-in link has expired or is not valid. Start again from the app.")
    nonce = request.cookies.get(BINDING_COOKIE)
    sent = str(form.get("csrf") or "")
    if not nonce or not hmac.compare_digest(sent, csrf_token(nonce)):
        logger.warning("MCP consent refused: form not from this browser's consent page")
        return _error("This request did not come from the consent page. Start again.", 403)
    if form.get("decision") != "approve":
        logger.info("MCP consent denied for client %s", pending["client_id"])
        target = _redirect_with(
            pending["redirect_uri"], error="access_denied", state=pending.get("state")
        )
        return RedirectResponse(target, status_code=303, headers=NO_STORE)
    logger.info("MCP consent approved for client %s", pending["client_id"])
    state = encode_state(pending, binding_hash(nonce))
    return RedirectResponse(google_authorize_url(state), status_code=303, headers=NO_STORE)
