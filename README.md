# BACKCHECK

**Backups that look fine can still be unusable.** BACKCHECK fetches a SQLite
backup from Box, restores it in a disposable Fly.io Sprite, then runs real
database and application checks. It uploads a receipt and a report that show
exactly what was verified, what failed, and what it could not prove.

Built for [Fly.io Hack-mas 2026](https://fly.io/hackmas) — a personal agent on
Fly.io Sprites that uses the Box Sprites connector.

## Why

A backup job reporting success only proves a file was written. It does not prove
the file restores, that SQLite considers it intact, or that the application can
read the rows it needs. BACKCHECK tests the *recovery path* instead of trusting
the backup job's status.

## What one run does

```mermaid
flowchart LR
    A[Pick backup<br/>in dashboard] --> B[Fetch from Box<br/>through connector]
    B --> C[Hash source<br/>and stage copy]
    C --> D[Create disposable<br/>Sprite bc-recovery-*]
    D --> E[Restore copy and run<br/>worker inside Sprite]
    E --> F[Collect evidence.json]
    F --> G[Destroy Sprite]
    G --> H[Re-hash source<br/>to prove unchanged]
    H --> I[Compute verdict]
    I --> J[Upload receipt.json<br/>and report.html to Box]
```

Every run gets its own disposable Sprite named `bc-recovery-<recovery_id>`.
That Sprite receives the backup copy, the verification profile, and the worker
script — and **no** Box access, because the connector policy only permits
resources whose name starts with `backcheck`.

## Verdicts

| Verdict | Meaning |
| --- | --- |
| `PASS` | Every required check passed and the source backup hash was unchanged. |
| `FAIL` | A required check ran and failed. The receipt carries the real error. |
| `INCOMPLETE` | A required check was skipped or missing, the platform errored, or delivery failed after a would-be pass. |
| `UNSUPPORTED` | The file or profile is outside what BACKCHECK supports. |

The verdict is computed from structured check results only. No model influences
it.

## Demo fixtures

| Fixture | Expected | What it proves |
| --- | --- | --- |
| `demo_orders_healthy.sqlite` | `PASS` | Integrity, schema, row counts and app reads all agree. |
| `demo_orders_corrupted.sqlite` | `FAIL` | Bytes overwritten mid-file; SQLite raises `database disk image is malformed`. |
| `demo_orders_incomplete.sqlite` | `FAIL` | File is structurally valid but one order is missing; the app assertion names the exact mismatch. |

The third fixture matters most: a checksum or `PRAGMA integrity_check` alone
would call it healthy.

## Layout

```text
backend/   FastAPI orchestrator, SQLite run store, worker, fixtures, tests
frontend/  Next.js dashboard (App Router, TypeScript, CSS variables)
```

Key backend modules:

| Path | Role |
| --- | --- |
| `app/orchestrator.py` | End-to-end pipeline, verdict precedence, cleanup |
| `app/runtime/sprites.py` | Disposable Sprite lifecycle (create, write, exec, destroy) |
| `app/box/gateway.py` | Box connector gateway client |
| `app/worker/worker.py` | Self-contained verification worker that runs in isolation |
| `app/store.py` | Run and timeline persistence in SQLite |
| `app/receipt.py` | Deterministic receipt JSON and HTML report |
| `app/api/routes.py` | Dashboard API |

## Run it locally

Local mode runs the worker as a subprocess on your machine. It is a development
aid, **not** an isolation boundary, and every receipt says so in its limitations.

```bash
cd backend
uv python install 3.13
uv sync --frozen --group dev
cp .env.example .env          # then set BACKCHECK_MODE=local
uv run uvicorn app.main:app --reload --port 8000
```

Check it:

```bash
curl http://127.0.0.1:8000/health
curl http://127.0.0.1:8000/api/status
```

On startup in local mode the three fixtures are seeded into `data/local_box/`,
so you can select one and run it immediately.

Frontend:

```bash
cd frontend
npm ci
cp .env.example .env.local    # the API proxy points to 127.0.0.1:8000
npm run dev                   # http://localhost:3000
```

The dashboard proxies its `/api` requests through the Next.js server, so the
browser does not need a cross-origin API setting. Change `BACKCHECK_API_URL`
in `frontend/.env.local` only when the backend runs at a different origin.

The dashboard asks one question: **Will this backup restore?** Select a
supported file, then choose **Start recovery test**. The report shows each
check, the source hash and cleanup status, and the receipt links. In local mode
it names the local folder and process; that mode does not prove Sprite
isolation or Box delivery.

## Interface

The dashboard uses the supplied BACKCHECK brand kit: its restore-loop mark,
paper canvas, dark workspace rail, orange actions, and green only for verified
passes. Summary counts come from the latest API data; the kit's sample history
and numbers are not shown as real results. The sidebar links to sections in the
same workspace page, so none of its controls imply a separate settings or
reports feature.

## Run it on Sprites

Set `BACKCHECK_MODE=sprite` and provide `SPRITES_MANAGEMENT_TOKEN`. The
recommended token is a child token scoped to the `bc-recovery-` prefix, so a
leaked token cannot alter the orchestrator itself. See `backend/.env.example`
for every setting and `ARCHITECTURE.md` for the trust boundaries.

## Checks

```bash
cd backend
uv run ruff check app tests
uv run ruff format --check app tests
uv run mypy app
uv run pytest -q --cov --cov-report=term-missing
```

CI runs these on every push and pull request, plus frontend lint, type check and
build. The coverage gate fails below 75% branch coverage.

There is no automatic deployment workflow. No public hosting target has been
approved; CI checks changes without publishing the app.

Frontend checks:

```bash
cd frontend
npm run lint
npm run typecheck
npm run build
```

## Limits, stated plainly

- Backups larger than 16 MiB are rejected, because a file written into a
  recovery Sprite must fit the Sprites `fs/write` limit.
- BACKCHECK proves restorability, not freshness, schedule, or storage
  redundancy.
- Checks use a repository-owned verification profile and demo application; they
  do not reproduce the production host, network, or full application surface.
- The SQLite profile is the only supported backup type.
