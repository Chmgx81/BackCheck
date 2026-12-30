# BACKCHECK Stack Pack

This pack contains the revised BACKCHECK specification for the supplied frontend stack and Astral `uv` Python workflow.

## Selected stack

- Frontend: Next.js App Router + TypeScript
- UI primitives: Radix UI
- Styling: styled-components
- Icons: lucide-react
- Charts: D3 (optional recovery-history visualization only)
- Metadata: Next.js Metadata API / Open Graph
- Backend: Python + FastAPI + HTTPX
- Python tooling: Astral uv
- Runtime/infrastructure: Fly.io Sprites 2
- Connector: Box Sprites connector
- Recovery database: SQLite

Vue.js, jQuery, RxJS/ReactiveX and dc.js are deliberately not included. Next.js and Vue.js are alternative frontend frameworks; this project selects Next.js rather than maintaining two frontend stacks.

## Backend setup with uv

From `backend/`:

```bash
uv python install 3.13
uv python pin 3.13
uv sync --group dev
uv run uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

Health check:

```bash
curl http://127.0.0.1:8000/health
```

Run tests:

```bash
uv run pytest
uv run ruff check .
```

`pyproject.toml` defines dependencies. `uv.lock` locks resolved versions. `requirements.txt` is an export for tools/environments that still require pip-style requirements files; do not maintain it manually.

Regenerate the export after changing dependencies:

```bash
uv export --format requirements.txt --no-dev --output-file requirements.txt
```

Update dependency resolution:

```bash
uv lock
uv sync --group dev
```

## Frontend setup

Use Node.js 22 LTS or another version supported by the selected Next.js release. From `frontend/`:

```bash
npm install
npm run dev
```

Production checks:

```bash
npm run typecheck
npm run lint
npm run build
```

The initial page is only a visual scaffold. The real workflow must be wired to the Python API before it can be considered functional.

## Important implementation notes

- Do not invent Box connector gateway endpoints. Discover the connector and follow the `usage_snippet`/instructions returned by the active Sprite.
- Keep Fly management credentials server-side and outside the recovery Sprite.
- The initial demo is SQLite-only and uses three known fixtures: healthy, corrupted, and structurally valid but missing required application data.
- A checksum or SQLite integrity check alone is not a successful recovery. The demo app must start and pass application-level assertions.
