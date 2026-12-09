"""FastAPI application entry point."""

from __future__ import annotations

import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.sessions import SessionMiddleware

from app.config import check_production_settings, settings
from app.core.headers import SecurityHeadersMiddleware
from app.db.session import engine
from app.demo import DemoReadOnlyMiddleware
from app.routers import health

logger = logging.getLogger("tasks")
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s :: %(message)s",
)


async def _check_demo() -> None:
    """Demo mode fails closed: wrong settings or a database with real users stop startup."""
    from app.db.session import AsyncSessionLocal
    from app.demo import check_demo_database, check_demo_settings

    check_demo_settings()
    async with AsyncSessionLocal() as db:
        await check_demo_database(db)
    logger.info("Demo mode: read-only, signed-in visitors see %s.", settings.DEMO_USER_EMAIL)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    errors, warnings = check_production_settings(settings)
    for warning in warnings:
        logger.warning("Insecure production setting: %s", warning)
    if errors:  # fail closed: refuse to serve with public secrets
        for error in errors:
            logger.error("INSECURE PRODUCTION SETTING: %s", error)
        raise RuntimeError("FATAL: insecure production settings: " + " ".join(errors))
    if settings.DEMO_MODE:
        await _check_demo()  # raises → the server refuses to start

    # Startup: seed test user (only does work if TASKS_TEST_USER_EMAIL/PASSWORD set
    # AND the User model exists yet). Imported lazily so Phase 0 boots without models.
    try:
        from app.services.seed import ensure_test_user  # noqa: WPS433

        await ensure_test_user()
    except Exception as exc:  # noqa: BLE001
        logger.warning("Seed step skipped: %s", exc)
    # The MCP transport's session manager lives as long as the app does.
    from app.mcp import mount as _mcp_mount  # noqa: WPS433

    async with _mcp_mount.lifespan():
        yield
    await engine.dispose()


app = FastAPI(
    title="Tasks",
    version="0.1.0",
    lifespan=lifespan,
    docs_url="/api/docs" if settings.docs_enabled else None,
    openapi_url="/api/openapi.json" if settings.docs_enabled else None,
    redoc_url=None,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.allowed_origins_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Authlib stores OAuth state across the Google round-trip in this signed
# cookie. Use a name distinct from our JWT session cookie ('session') so
# Starlette doesn't overwrite the JWT when it serializes the (empty)
# OAuth-state session at end-of-request.
app.add_middleware(
    SessionMiddleware,
    secret_key=settings.JWT_SECRET,
    session_cookie="tasks_oauth_state",
    https_only=settings.COOKIE_SECURE,
    same_site="lax",
)


# Public demo: refuse writes. A no-op unless TASKS_DEMO_MODE is set (see app/demo.py).
app.add_middleware(DemoReadOnlyMiddleware)
# Security headers, plus X-Robots-Tag noindex on every response (app and demo alike).
app.add_middleware(SecurityHeadersMiddleware)


@app.exception_handler(Exception)
async def _unhandled(_request: Request, exc: Exception):
    logger.exception("Unhandled error: %s", exc)
    return JSONResponse(status_code=500, content={"detail": "Internal server error"})


# API routes — mounted under /api
app.include_router(health.router, prefix="/api", tags=["health"])

# Auth, cycles, tasks routers loaded lazily when their modules exist.
try:
    from app.routers import auth as _auth_router  # noqa: WPS433

    app.include_router(_auth_router.router, prefix="/api/auth", tags=["auth"])
except Exception as _exc:  # noqa: BLE001  -- catch ImportError AND submodule errors
    logger.warning("Auth router not loaded: %s", _exc)

try:
    from app.routers import cycles as _cycles_router  # noqa: WPS433

    app.include_router(_cycles_router.router, prefix="/api/cycles", tags=["cycles"])
except Exception as _exc:  # noqa: BLE001  -- catch ImportError AND submodule errors
    logger.info("Cycles router not loaded: %s", _exc)

try:
    from app.routers import tasks as _tasks_router  # noqa: WPS433

    app.include_router(_tasks_router.router, prefix="/api/tasks", tags=["tasks"])
except Exception as _exc:  # noqa: BLE001  -- catch ImportError AND submodule errors
    logger.info("Tasks router not loaded: %s", _exc)

try:
    from app.routers import history as _history_router  # noqa: WPS433

    app.include_router(_history_router.router, prefix="/api/history", tags=["history"])
except Exception as _exc:  # noqa: BLE001  -- catch ImportError AND submodule errors
    logger.info("History router not loaded: %s", _exc)

try:
    from app.routers import api_keys as _api_keys_router  # noqa: WPS433

    app.include_router(_api_keys_router.router, prefix="/api/api-keys", tags=["api-keys"])
except Exception as _exc:  # noqa: BLE001  -- catch ImportError AND submodule errors
    logger.info("API keys router not loaded: %s", _exc)

# MCP connector (/mcp + OAuth endpoints + .well-known), ahead of the SPA catch-all. Only when
# TASKS_PUBLIC_URL is set and this isn't the demo (see app/mcp/mount.py).
from app.mcp import mount as _mcp_mount  # noqa: E402

_mcp_mount.install(app)


# Static frontend (production build copied to /app/static by Dockerfile).
# Path is configurable via TASKS_STATIC_DIR for dev experimentation.
STATIC_DIR = Path(os.environ.get("TASKS_STATIC_DIR", "/app/static"))


def static_index(static_dir: Path) -> dict[str, Path]:
    """Map each file under static_dir (as a URL path like "icons/a.png") to its real location.

    Built once at startup: the request path is then only ever a lookup key, never part of a
    filesystem path, so no percent-decoded "..", absolute path or NUL byte can reach the disk.
    A symlink that leads outside static_dir is left out; the image has none, a dev checkout may.
    """
    root = static_dir.resolve()
    files: dict[str, Path] = {}
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        target = path.resolve()
        if not target.is_relative_to(root):
            continue
        files[path.relative_to(root).as_posix()] = target
    return files


def static_file(static_dir: Path, full_path: str) -> Path | None:
    """Return the file under static_dir that full_path names, or None (test seam)."""
    return static_index(static_dir).get(full_path)


# The page and the manifest revalidate on every load, so a Home Screen app picks up a new deploy;
# the content-hashed /assets files they point to never change, so they can be cached for good.
NO_CACHE = {"Cache-Control": "no-cache"}
IMMUTABLE = "public, max-age=31536000, immutable"


def static_headers(full_path: str) -> dict[str, str]:
    """Cache-Control for a top-level static file: none for icons and the like."""
    if full_path.endswith(".html") or full_path == "manifest.webmanifest":
        return NO_CACHE
    return {}


class HashedAssets(StaticFiles):
    """Vite's /assets output: every file name carries a content hash."""

    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        if response.status_code in (200, 304):
            response.headers["Cache-Control"] = IMMUTABLE
        return response


if STATIC_DIR.exists() and (STATIC_DIR / "index.html").exists():
    assets_dir = STATIC_DIR / "assets"
    if assets_dir.exists():
        app.mount("/assets", HashedAssets(directory=assets_dir), name="assets")

    STATIC_FILES = static_index(STATIC_DIR)

    @app.get("/{full_path:path}", include_in_schema=False)
    async def spa_fallback(full_path: str):
        # Don't intercept API paths (FastAPI handles those before this catch-all).
        # No sitemap: the app is kept out of search indexes, so don't answer with the SPA shell.
        if full_path.startswith("api/") or full_path == "sitemap.xml":
            return JSONResponse(status_code=404, content={"detail": "Not found"})
        # Serve a file directly if it is one of the files that existed in static at startup
        # (favicon, manifest, icons), else index.html.
        candidate = STATIC_FILES.get(full_path)
        if candidate is not None:
            return FileResponse(candidate, headers=static_headers(full_path))
        return FileResponse(STATIC_DIR / "index.html", headers=NO_CACHE)

else:
    logger.info("Static dir %s missing or empty; SPA not mounted (dev mode).", STATIC_DIR)
