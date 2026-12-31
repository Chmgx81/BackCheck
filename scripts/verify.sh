#!/usr/bin/env bash
# Run every backend and frontend check from a clean checkout.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

cd "$ROOT/backend"
uv sync --frozen --group dev
uv run ruff check app tests
uv run ruff format --check app tests
uv run mypy app tests
uv run pytest -q --cov --cov-report=term-missing

cd "$ROOT/frontend"
npm ci
npm run lint
npm run typecheck
npm run build

echo "All BackCheck checks passed."
