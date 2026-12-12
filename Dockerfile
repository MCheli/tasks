# syntax=docker/dockerfile:1.7

# ---- Stage 1: Build the Vue frontend ----
FROM node:24.24.0-alpine@sha256:0b019592717d952c939500c73f855a8441f7b6d0b9ad4b4cdcaf086c7de477c4 AS frontend-build
WORKDIR /app/frontend
# pnpm is installed in this build stage only (same version as package.json's packageManager);
# the runtime stage below has no Node, npm or pnpm at all.
RUN npm install -g pnpm@10.34.9 --no-audit --no-fund
COPY frontend/package.json frontend/pnpm-lock.yaml ./
RUN pnpm install --frozen-lockfile
COPY frontend/ ./
RUN pnpm build

# ---- Stage 2: Python deps (build toolchain lives here only) ----
FROM python:3.11.18-slim@sha256:7032841967d07aa3353905945dc186901c89b6b319c61425f4439f677a4a8a34 AS python-deps

RUN apt-get update && apt-get install -y --no-install-recommends build-essential libpq-dev \
    && rm -rf /var/lib/apt/lists/*

# uv.lock is the pinned lockfile, so a rebuild never pulls new library versions. uv is
# bind-mounted for this one step (pinned by version and digest), so it never lands in a layer.
# The venv is built on the base image's own Python, at the /opt/venv path the runtime uses,
# without the dev group (pytest, ruff, black) and without pip/setuptools inside the venv.
ENV UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_PYTHON=/usr/local/bin/python3.11 \
    UV_PYTHON_DOWNLOADS=never \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy
WORKDIR /build
COPY backend/pyproject.toml backend/uv.lock ./
RUN --mount=from=ghcr.io/astral-sh/uv:0.13.13@sha256:b22461f453ec935bce4a4c3f81f6a0b108868936a28d19ba268187a561bb27af,source=/uv,target=/bin/uv \
    --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-install-project

# ---- Stage 3: Backend runtime (no compiler, no curl) ----
# Same tag and digest as python-deps; bump them together.
FROM python:3.11.18-slim@sha256:7032841967d07aa3353905945dc186901c89b6b319c61425f4439f677a4a8a34 AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH=/opt/venv/bin:$PATH

# `upgrade` takes Debian security fixes newer than the base tag (libc6 and friends). libpq5 is
# the runtime half of libpq-dev. The app runs from /opt/venv, so the system pip, setuptools and
# wheel are removed rather than upgraded: nothing uses them at runtime, and pip vendors
# setuptools 70.3.0, which scanners flag and no pip release has replaced yet.
RUN apt-get update && apt-get upgrade -y && apt-get install -y --no-install-recommends \
      libpq5 ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && python -m pip uninstall -y pip setuptools wheel

COPY --from=python-deps /opt/venv /opt/venv

# Non-root user (uid 1000 — matches DEPLOYMENT_HANDOFF_TEMPLATE).
RUN useradd --uid 1000 --create-home --shell /bin/bash app

WORKDIR /app

# Backend code (the app, alembic config, alembic env)
COPY backend/ ./backend/

# Built frontend → /app/static (where main.py expects it)
COPY --from=frontend-build /app/frontend/dist ./static/

# Entrypoint
COPY docker/entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh && chown -R app:app /app

USER app
WORKDIR /app/backend

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --retries=3 --start-period=20s \
  CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=4).read()"]

ENTRYPOINT ["/entrypoint.sh"]
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "2"]
