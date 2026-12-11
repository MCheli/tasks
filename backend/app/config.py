"""Application configuration sourced from env (TASKS_ prefix) and .env file."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import make_url


def _find_env_file() -> tuple[str, ...]:
    """Look for .env in the project root regardless of CWD.

    Backend code lives at <root>/backend/app/config.py — walk up to find .env.
    Falls back to plain ".env" so a CWD-local file still wins.
    """
    here = Path(__file__).resolve()
    candidates: list[str] = [".env"]
    for parent in here.parents:
        env_path = parent / ".env"
        if env_path.is_file():
            candidates.append(str(env_path))
            break
    return tuple(candidates)


_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})

# Defaults that are public in this repo. Production must override them.
DEV_JWT_SECRET = "dev-only-not-secret-change-me"
DEV_API_KEY_PEPPER = "dev-only-api-key-pepper-change-me"
DEV_DB_PASSWORD = "changeme"
_PLACEHOLDER_SECRETS = {DEV_JWT_SECRET, "CHANGE_ME_GENERATE_WITH_OPENSSL_RAND_HEX_32", ""}


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=_find_env_file(),
        env_file_encoding="utf-8",
        env_prefix="TASKS_",
        extra="ignore",
        case_sensitive=False,
    )

    # Runtime
    ENV: str = "development"
    # Unset means on, except in production. Set true/false to force it either way.
    ENABLE_DOCS: bool | None = None

    # Database
    DATABASE_URL: str = "postgresql+asyncpg://cycle_todo:changeme@localhost:5432/cycle_todo"

    # Auth. A session token expires JWT_EXPIRE_DAYS after it was issued. Requests renew it once
    # it is older than JWT_REFRESH_AFTER_HOURS, but never past JWT_MAX_SESSION_DAYS after sign-in.
    # So: 30 days without opening the app signs you out, and every 90 days you sign in again. A
    # Home Screen web app on iPhone has its own cookies and signs in through Google, so a short
    # session there means a weekly round trip to Google.
    JWT_SECRET: str = Field(default=DEV_JWT_SECRET)
    JWT_ALGORITHM: str = "HS256"
    JWT_EXPIRE_DAYS: int = 30
    JWT_REFRESH_AFTER_HOURS: int = 12
    JWT_MAX_SESSION_DAYS: int = 90
    COOKIE_SECURE: bool = False
    COOKIE_DOMAIN: str | None = None

    # Failed password sign-ins (app/core/rate_limit.py), counted in Postgres over a sliding
    # window: per email from one address, per address across emails (spraying), and per email
    # from anywhere (a distributed guess; this one can lock the account for the window).
    LOGIN_WINDOW_SECONDS: int = 15 * 60
    LOGIN_MAX_FAILURES_PER_EMAIL_AND_IP: int = 10
    LOGIN_MAX_FAILURES_PER_IP: int = 30
    LOGIN_MAX_FAILURES_PER_EMAIL: int = 50
    # Networks whose CF-Connecting-IP / X-Real-IP headers are believed (app/core/client_ip.py).
    TRUSTED_PROXIES: str = "127.0.0.0/8,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16,::1/128"

    # API keys — pepper for HMAC hashing. Rotating this invalidates all keys.
    API_KEY_PEPPER: str = Field(default=DEV_API_KEY_PEPPER)

    # Test user (seeded on startup if both set)
    TEST_USER_EMAIL: str | None = None
    TEST_USER_PASSWORD: str | None = None

    # Google OAuth (scaffolded; not wired yet)
    GOOGLE_CLIENT_ID: str | None = None
    GOOGLE_CLIENT_SECRET: str | None = None
    GOOGLE_REDIRECT_URI: str | None = None

    # Public demo (see app/demo.py). DEMO_MODE turns a deployment into the read-only demo;
    # DEMO_URL on the real deployment makes its login page link to the demo.
    DEMO_MODE: bool = False
    DEMO_URL: str | None = None
    DEMO_USER_EMAIL: str = "claudius@tasks.dev"

    # CORS — comma-separated string in env, parsed via property below.
    # Stored as raw str so pydantic-settings doesn't try to JSON-decode it.
    ALLOWED_ORIGINS: str = "http://localhost:5173,http://localhost:8000"

    # MCP connector (app/mcp). PUBLIC_URL is the origin claude.ai reaches the app at; it is the
    # OAuth issuer and the resource identifier (<PUBLIC_URL>/mcp). Unset: the connector and its
    # OAuth endpoints aren't mounted. MCP_ALLOWED_EMAILS: the Google accounts (comma-separated)
    # allowed to sign in to the connector; they must also already be users of the app. Empty:
    # Google sign-in for the connector is refused (API-key bearer tokens still work).
    PUBLIC_URL: str | None = None
    MCP_ALLOWED_EMAILS: str = ""
    MCP_ACCESS_TOKEN_SECONDS: int = 60 * 60
    MCP_REFRESH_TOKEN_DAYS: int = 30
    # Hosts a connector's OAuth redirect_uri may point at (comma-separated): https only, except
    # loopback, which local clients (Claude Code) use over http. Codes go nowhere else.
    MCP_REDIRECT_HOSTS: str = "claude.ai,claude.com,localhost,127.0.0.1"

    @field_validator("COOKIE_DOMAIN", "DEMO_URL", "ENABLE_DOCS", "PUBLIC_URL", mode="before")
    @classmethod
    def _empty_to_none(cls, v):
        if v == "" or v is None:
            return None
        return v

    @property
    def allowed_origins_list(self) -> list[str]:
        return [s.strip() for s in self.ALLOWED_ORIGINS.split(",") if s.strip()]

    @property
    def trusted_proxy_networks(self) -> tuple:
        import ipaddress

        return tuple(
            ipaddress.ip_network(n.strip(), strict=False)
            for n in self.TRUSTED_PROXIES.split(",")
            if n.strip()
        )

    @property
    def mcp_allowed_emails(self) -> frozenset[str]:
        return frozenset(e.strip().lower() for e in self.MCP_ALLOWED_EMAILS.split(",") if e.strip())

    @property
    def mcp_redirect_hosts(self) -> frozenset[str]:
        return frozenset(h.strip().lower() for h in self.MCP_REDIRECT_HOSTS.split(",") if h.strip())

    @property
    def mcp_enabled(self) -> bool:
        """The connector is served when the app knows its public URL and isn't the demo."""
        return bool(self.PUBLIC_URL) and not self.DEMO_MODE

    @property
    def is_production(self) -> bool:
        return self.ENV.lower() == "production"

    @property
    def docs_enabled(self) -> bool:
        if self.ENABLE_DOCS is None:
            return not self.is_production
        return self.ENABLE_DOCS


def check_production_settings(s: Settings) -> tuple[list[str], list[str]]:
    """Return (errors, warnings) for insecure production settings.

    Errors stop startup (see main.lifespan). The defaults are public, and anyone who knows the
    JWT secret can mint a session for any user.
    """
    if not s.is_production:
        return [], []
    errors = []
    if s.JWT_SECRET in _PLACEHOLDER_SECRETS:
        errors.append(
            "TASKS_ENV=production with the default TASKS_JWT_SECRET: anyone can forge sessions. "
            "Set it to `openssl rand -hex 32`."
        )
    elif len(s.JWT_SECRET) < 32:
        errors.append("TASKS_JWT_SECRET is shorter than 32 characters.")
    if s.API_KEY_PEPPER in (DEV_API_KEY_PEPPER, ""):
        errors.append(
            "TASKS_API_KEY_PEPPER is the public default. Setting it invalidates existing API keys."
        )
    if make_url(s.DATABASE_URL).password == DEV_DB_PASSWORD:
        errors.append("TASKS_DATABASE_URL uses the default database password.")
    warnings = []
    if not s.COOKIE_SECURE:
        warnings.append("TASKS_COOKIE_SECURE is false; session cookies can travel over plain HTTP.")
    local = [o for o in s.allowed_origins_list if urlsplit(o).hostname in _LOOPBACK_HOSTS]
    if local:
        warnings.append(
            "TASKS_ALLOWED_ORIGINS allows localhost origins with credentials: "
            + ", ".join(local)
            + ". Production should list only the public URL."
        )
    return errors, warnings


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
