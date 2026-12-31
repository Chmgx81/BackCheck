<p align="center">
  <img src="docs/assets/backcheck-mark.svg" width="64" height="64" alt="BackCheck restore loop mark" />
</p>

<h1 align="center">BackCheck</h1>

<p align="center"><strong>Prove the restore, not the promise.</strong></p>

<p align="center">A backup can finish successfully while the app still cannot use the data. BackCheck restores a copy, checks the database and the app's read path, then saves the evidence.</p>

> **Project state:** private Hack-mas prototype. The live Sprite + Box workflow is verified with synthetic data. The Sprite API requires a service-only token that the anonymous proxy never forwards. A separate, bounded local-only public demo mode is implemented and tested, but no public demo is deployed yet.

## At a glance

| | |
| --- | --- |
| **For** | A small-team engineer who needs to know whether a SQLite backup can restore the app |
| **Input** | One SQLite backup from Box, up to 16 MiB |
| **Checks** | SQLite integrity, required records, and a repository-owned demo app read path |
| **Output** | A deterministic `PASS`, `FAIL`, `INCOMPLETE`, or `UNSUPPORTED` report and receipt |
| **Built with** | Next.js 16, TypeScript, FastAPI, Python, SQLite, Fly.io Sprites, and the Box connector |

## The product

1. Choose a backup in the Box workspace.
2. BackCheck fetches and hashes a copy through the Sprites Box connector.
3. A fresh, disposable Fly.io Sprite restores the copy and runs fixed checks.
4. BackCheck checks the source hash again, destroys the recovery Sprite, and uploads a receipt and report to Box.

The verdict is calculated from structured checks. No model decides whether the backup passes.

```mermaid
flowchart LR
  A[Box backup] -->|Sprites connector| B[BackCheck on Fly Sprite]
  B --> C[Disposable recovery Sprite]
  C --> D[SQLite and app checks]
  D --> E[Verify source and clean up]
  E --> F[Receipt and report in Box]
```

## Dashboard

These captures show the current interface in local preview with synthetic backup fixtures. They demonstrate the desktop workspace and mobile navigation; they are separate from the private Box and Sprite evidence below.

![Desktop dashboard with backup selection, verification steps, recent recovery runs, and a report](docs/assets/dashboard-demo.png)

![Mobile dashboard with bottom navigation and the backup test form](docs/assets/dashboard-mobile.png)

## Verified private demo

The private workflow selected a healthy backup from the live Box workspace, ran it in a disposable Sprite, then selected a corrupted backup and showed its specific failure. Dashboard outcome counts are scoped to the latest 30 recovery runs returned by the API.

| Fixture | Live result | Evidence |
| --- | --- | --- |
| Healthy SQLite backup | `PASS`, 13/13 checks, 6.1 seconds | Source hash unchanged; disposable Sprite destroyed; receipt and report found in Box |
| Corrupted SQLite backup | `FAIL`, 1/13 checks, 5.5 seconds | SQLite reported a malformed database image; source hash unchanged; disposable Sprite destroyed; receipt and report found in Box |

The UI in this private run was a production-built Next.js app on the builder's workstation. It called the authenticated, org-only Sprite service through a loopback relay. The recovery work itself ran in fresh Fly.io Sprites and used the Box Sprites connector. This is real platform evidence, but it is not a public demo URL and it uses synthetic data with one repository-owned Demo Orders profile.

The 99-second, silent full-workflow recording and its transcript are in the hackathon workspace, outside this source repository at `../evidence/2026-12-31-production-demo/`. They are local evidence files, not a public demo link.

## Run the local demo

Local mode is for development and rehearsal. It uses a local fixture folder and a subprocess; it does not prove Sprite isolation or Box delivery.

### Requirements

- Python 3.13 and [uv](https://docs.astral.sh/uv/)
- Node.js 22 or newer and npm

### 1. Start the API

From `backend/`:

```bash
uv python install 3.13
uv sync --frozen --group dev
BACKCHECK_MODE=local uv run uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

The API creates three synthetic fixtures under `backend/data/local_box/BackCheck/backups/` when started from `backend/`. Its health check is `http://127.0.0.1:8000/health`.

### 2. Start the dashboard

In another terminal, from `frontend/`:

```bash
npm ci
BACKCHECK_API_URL=http://127.0.0.1:8000 npm run dev
```

Open `http://localhost:3000`, select a backup, and choose **Start recovery test**. The report shows each check, the source verification, cleanup, and local receipt links.

### 3. Reproduce the outcomes

| Fixture | Expected result | Demonstrates |
| --- | --- | --- |
| `demo_orders_healthy.sqlite` | `PASS` | The database and app order summary agree |
| `demo_orders_corrupted.sqlite` | `FAIL` | SQLite rejects the damaged database |
| `demo_orders_incomplete.sqlite` | `FAIL` | SQLite is valid, but an app-level assertion finds missing data |

These fixtures are generated by `backend/app/fixtures.py`. They contain no customer data and are not production backups.

`PASS` means every required check passed. `FAIL` means the checks completed and found a problem; the structurally valid incomplete fixture fails an application assertion. `INCOMPLETE` means BackCheck could not verify the final result, delivery, or cleanup. `UNSUPPORTED` means the input or profile was rejected before verification.

## Check the code

From `backend/`:

```bash
uv run ruff check app tests
uv run ruff format --check app tests
uv run mypy app
uv run pytest -q --cov --cov-report=term-missing
```

From `frontend/`:

```bash
npm run lint
npm run typecheck
npm run build
```

GitHub Actions runs the Python and frontend checks for pushes and pull requests. The backend coverage gate is 75%. The frontend type check generates Next.js route types first, so it works from a clean checkout.

## Project map

```text
backend/app/api/       HTTP routes and request validation
backend/app/box/       Box connector gateway and local fixture adapter
backend/app/runtime/   Fly Sprite and local recovery environments
backend/app/worker/    Fixed database and demo-app checks
backend/tests/         Backend unit and API tests
frontend/src/app/      Dashboard, styles, metadata, and app icon
docs/assets/           README logo and desktop/mobile synthetic-data dashboard captures
```

More detail: [Architecture](docs/ARCHITECTURE.md) · [Product brief](docs/PRD.md) · [Security](docs/SECURITY.md).

## Limits and release status

- Only SQLite backups and the repository's Demo Orders verification profile are supported.
- The 16 MiB file limit matches the current Sprite file-write limit.
- A passing check proves only the selected checks. It does not prove backup freshness, scheduling, redundancy, or recovery of every production application.
- Box cannot atomically update the separate JSON receipt and HTML report. If one upload succeeds, the other fails, and replacing the uploaded artifact also fails, the existing file can retain its earlier verdict text. The run is marked `INCOMPLETE` and stores the delivery error, but the files can disagree until repaired.
- The live Sprite API requires a service token. The anonymous Next.js proxy does not forward it. A separate public-demo token is accepted only in local-only public demo mode, which restricts reads and recovery runs to seeded synthetic fixtures; it applies per-IP request and run limits plus global daily and queue caps. Its in-memory limits require one API process and one instance. This mode is implemented and covered by tests, but it has not been deployed or tested through a public Fly ingress.
- The official Hack-mas form requires a public repository, a public demo URL, and a public social post tagging `@flydotio`. Those items have not been published or submitted.
- No license has been selected. The GitHub repository remains private.

## Attribution

The initial Next.js/FastAPI scaffold and product brief came from a user-supplied stack pack. The user also supplied the BackCheck brand UI kit; its mark and visual direction informed the interface, while its sample metrics and names were replaced with API data. AI coding assistance was used. Dependencies are pinned in `backend/uv.lock` and `frontend/package-lock.json`.
