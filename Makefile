# One-command setup and the everyday checks.
# Needs uv, pnpm 10 (`corepack enable`, or `npm i -g pnpm@10.34.9`), Node 24 (.nvmrc) and Docker
# (the local Postgres containers from docker-compose.yml). Python 3.11 comes from uv itself.
.PHONY: setup test test-backend test-frontend lint db db-test dev dev-backend dev-frontend e2e

# Backend venv (backend/.venv, with the dev tools) + frontend and e2e node_modules.
setup:
	cd backend && uv sync
	cd frontend && pnpm install
	cd e2e && pnpm install

# Backend (tasks-agent unittest + pytest against the test DB on :5433) and frontend unit tests.
test: test-backend test-frontend

test-backend: db-test
	python3 -m unittest discover -s tests/scripts
	cd backend && uv run pytest

test-frontend:
	cd frontend && pnpm test

lint:
	cd backend && uv run ruff check . && uv run black --check .
	cd frontend && pnpm lint

# Dev DB on :5434 (cycle_todo) and the throwaway test DB on :5433.
db:
	docker compose up -d --wait db db-test

db-test:
	docker compose up -d --wait db-test

# Backend on :8001 with reload + Vite on :5173 (proxies /api to :8001). Reads the root .env.
dev:
	$(MAKE) -j2 dev-backend dev-frontend

dev-backend:
	docker compose up -d --wait db
	cd backend && uv run alembic upgrade head && uv run uvicorn app.main:app --reload --port 8001

dev-frontend:
	cd frontend && pnpm dev

# Standing Playwright suite against BASE_URL (default http://localhost:8000); browsers once with
# `cd e2e && pnpm install:browsers`.
e2e:
	cd e2e && pnpm test
