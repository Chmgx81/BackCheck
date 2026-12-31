<p align="center">
  <img src="docs/assets/backcheck-mark.svg" width="64" height="64" alt="BackCheck restore loop mark" />
</p>

<h1 align="center">BackCheck</h1>

<p align="center"><strong>Prove the restore, not the promise.</strong></p>

<p align="center">
  <a href="https://backcheck-b63gb.sprites.app/"><strong>Live demo</strong></a>
  ·
  <a href="docs/ARCHITECTURE.md">Architecture</a>
  ·
  <a href="docs/SECURITY.md">Security</a>
  ·
  <a href="LICENSE">MIT License</a>
</p>

<p align="center">
  <a href="https://github.com/Chmgx81/BackCheck/actions/workflows/ci.yml"><img src="https://github.com/Chmgx81/BackCheck/actions/workflows/ci.yml/badge.svg" alt="CI status" /></a>
  <img src="https://img.shields.io/badge/Fly.io-Sprites-6f4cff" alt="Fly.io Sprites" />
  <img src="https://img.shields.io/badge/Sprites%20connector-Box-0061d5" alt="Box Sprites connector" />
  <img src="https://img.shields.io/badge/license-MIT-2f855a" alt="MIT license" />
</p>

A backup job can finish successfully while the app still cannot use the data.
BackCheck restores a copy in a disposable Fly.io Sprite, runs deterministic
database and application read checks, then saves an evidence-backed receipt and
report to Box.

Built for **Fly.io Hack-mas 2026** with Fly.io Sprites 2 and the Box Sprites
connector. The public demo runs on a Sprite and uses synthetic SQLite fixtures.

## Live demo

**https://backcheck-b63gb.sprites.app/**

Open it signed out; the sample backups are ready to try. Choose **Healthy**
and select **Start recovery test** to see a complete recovery pass. Then try
**Corrupted** and **Incomplete** to compare the two failure reasons.

### Watch the 37-second walkthrough

[![BackCheck dashboard showing the three synthetic backup choices](docs/assets/dashboard-demo.png)](docs/assets/backcheck-demo.mp4)

[Play the narrated walkthrough](docs/assets/backcheck-demo.mp4) ·
[Read the transcript](docs/assets/backcheck-demo-transcript.md) ·
[Captions (WebVTT)](docs/assets/backcheck-demo.vtt)

This pitch-first cut opens on the real dashboard and shows three local
synthetic outcomes: a healthy `PASS`, a corrupted SQLite `FAIL`, and an
application-data `FAIL`. The screenshots are real app result screens, and the
action segments show the test flow. It is a local preview, not proof of a live
Sprite or Box run; the live public demo and verified Sprite + Box results are
described below. The clip does not show the optional natural-language planner.

![BackCheck dashboard on the live public demo: three recent runs, healthy PASS report, receipt and report saved to Box](docs/assets/dashboard-demo.png)

<p align="center">
  <img src="docs/assets/dashboard-mobile.png" width="300" alt="BackCheck mobile dashboard with synthetic fixture notice and backup selector" />
</p>

### Verified on the live deployment

All three runs below executed on 2026-12-31 against the public URL, using real
disposable Fly.io Sprites and the Box connector. No run was mocked.

| Fixture | Run | Verdict | Checks | Duration | Source hash | Cleanup | Delivery |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `demo_orders_healthy.sqlite` | `rcv_d70df1696ffe` | **PASS** | 13/13 | 7.1 s | unchanged | Sprite destroyed | receipt + report in Box |
| `demo_orders_corrupted.sqlite` | `rcv_72da5a4896c9` | **FAIL** | 1/13 | 7.5 s | unchanged | Sprite destroyed | receipt + report in Box |
| `demo_orders_incomplete.sqlite` | `rcv_acca59790983` | **FAIL** | 12/13 | 5.5 s | unchanged | Sprite destroyed | receipt + report in Box |

The corrupted fixture fails SQLite's integrity check with
`database disk image is malformed`. The incomplete fixture is a valid SQLite
database that fails an application read assertion: the order summary expected
3 orders and 249700 cents, but read 2 orders and 179800 cents.

Also verified on the live deployment: the fourth run in an hour returned
`429` with `Retry-After`; rotating spoofed `Fly-Client-IP` and
`X-Forwarded-For` headers did not bypass the request cap; a 17 KiB request was
rejected with `413`; the server-only API token did not appear in HTML, browser
storage, cookies, resource URLs, client bundles, or API/receipt/report
responses; and axe reported 0 WCAG A/AA violations at 1440 px and 360 px.

## How it works

1. **Select** a SQLite backup from the Box workspace in the dashboard.
2. **Fetch** a copy through the Box Sprites connector and record its SHA-256.
3. **Run** the copy in a fresh disposable Fly.io Sprite with a repository-owned
   verification profile — never in the source workspace.
4. **Check** SQLite integrity, schema, row counts, data invariants, and the
   Demo Orders app's startup, health endpoint, and read path.
5. **Verify** the source hash again, destroy the recovery Sprite, and save a
   JSON receipt and HTML report to Box.

The verdict is computed from structured checks. No model decides whether a
backup passes.

### The recovery agent

The code includes an optional OpenRouter planner using the free
`z-ai/glm-5.3:free` model. It maps a short request to one of the three synthetic
samples and asks you to review the choice. You must still press **Start
recovery test**. The model cannot start a run, read a backup, change checks, or
decide the verdict. Only the request and fixed synthetic sample descriptions
are sent to OpenRouter; backup contents and private filenames are never sent.
The public Sprite currently has no OpenRouter key, and the planner changes
described here are local and not in that deployment. Free inference can be
rate-limited or return an unusable response; the app then keeps direct sample
selection available. The server caps planning at 10 requests per hour per IP
and 50 per day globally. Set `OPENROUTER_API_KEY` only in the backend
environment to enable it; do not put it in a `NEXT_PUBLIC_*` variable.

```mermaid
flowchart LR
  A[Box backup] -->|Sprites Box connector| B[BackCheck on Fly.io Sprite]
  B --> C[Disposable recovery Sprite]
  C --> D[SQLite + app checks]
  D --> E[Verify source hash and clean up]
  E --> F[Receipt and report in Box]
```

The verdicts are deliberately distinct. **PASS** means every required check
passed, the source stayed unchanged, cleanup succeeded, and both artifacts
were delivered. **FAIL** means a required check found a problem while the
source hash was confirmed (a later cleanup or delivery issue stays visible in
the receipt without hiding that failure). **INCOMPLETE** means a required
check did not execute, or source integrity, cleanup after otherwise passing
checks, or required artifact delivery could not be verified. **UNSUPPORTED**
means the input or profile was rejected before verification.

### Public demo architecture

- Next.js standalone server is the only public listener on the Sprite; FastAPI
  listens on loopback only.
- A single server-only bearer token protects the API. The Next.js route handler
  injects it server-side, strips browser-supplied authorization, caps request
  bodies at 16 KiB, and sets `Cache-Control: no-store` on API responses.
- Public demo mode limits reads and runs to the three seeded synthetic fixtures
  and the `demo_orders` profile.
- Deployed limits: 120 requests/minute per IP, 3 runs/hour per IP, 60 runs/day
  globally, and 1 active run. Request/run counters are in memory, so the public
  demo is intentionally a single Sprite/API instance.
- The pre-existing Box folder `BACKCHECK` was left untouched; public fixtures
  and artifacts live in `BackCheck Demo`.

## Run locally

Local mode is for development and rehearsal. It uses a local fixture folder and
a subprocess instead of Fly.io Sprites and Box.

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

The API creates three synthetic fixtures under
`backend/data/local_box/BackCheck/backups/` when started from `backend/`. Its
health check is `http://127.0.0.1:8000/health`.

### 2. Start the dashboard

In another terminal, from `frontend/`:

```bash
npm ci
BACKCHECK_API_URL=http://127.0.0.1:8000 npm run dev
```

Open `http://localhost:3000`, select a backup, and choose **Start recovery
test**. The report shows each check, the source verification, cleanup, and
receipt links.

### 3. Reproduce the three outcomes

| Fixture | Expected result | Demonstrates |
| --- | --- | --- |
| `demo_orders_healthy.sqlite` | `PASS` | Database and app order summary agree |
| `demo_orders_corrupted.sqlite` | `FAIL` | SQLite rejects the damaged database |
| `demo_orders_incomplete.sqlite` | `FAIL` | SQLite is valid, but an app-level assertion finds missing data |

Fixtures are generated by `backend/app/fixtures.py` and contain no customer
data.

## Check the code

From the repository root:

```bash
./scripts/verify.sh
```

That runs Ruff lint/format, mypy (app and tests), the backend tests with a 75%
coverage gate, frontend ESLint, TypeScript typecheck, and the production Next.js
build. The latest green GitHub Actions run for `b90fcab` passed 126 tests at
83.32% coverage. The cleanup-verdict change passes locally with 127 tests and
83.49% coverage; GitHub Actions will recheck it on push.

## Deploy on a Sprite

The public demo uses one server-side `.env` and one Sprite service:

```bash
./scripts/build-sprite-release.sh          # writes dist/backcheck-sprite-release.tar.gz
# upload and extract the archive on the Sprite, restore .venv
# configure .env from .env.example (Sprite mode, public demo, token, caps)
.venv/bin/python scripts/seed-public-box.py  # idempotent Box fixture seeding
sprite-env services create http --restart always --http-port 8080 \
  --cmd /home/sprite/backcheck-release/scripts/start-sprite-app.sh
```

`scripts/start-sprite-app.sh` starts FastAPI on `127.0.0.1:8000` and the Next.js
standalone server on `0.0.0.0:8080`. See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)
and [docs/SECURITY.md](docs/SECURITY.md) for topology, trust boundaries, and
deployment requirements.

## Project map

```text
backend/app/api/       HTTP routes and request validation
backend/app/box/       Box connector gateway and local fixture adapter
backend/app/runtime/   Fly.io Sprite and local recovery environments
backend/app/worker/    Fixed database and Demo Orders checks
backend/tests/         Backend unit and API tests
frontend/src/app/      Dashboard, proxy route, styles, metadata, and icon
scripts/               Release build, Sprite launcher, Box seeding, verify
docs/                  Architecture, product spec, security, screenshots
```

More detail: [Architecture](docs/ARCHITECTURE.md) · [Product spec](docs/PRD.md) ·
[Security](docs/SECURITY.md).

## Limits and honest notes

- Only SQLite backups and the repository-owned `demo_orders` verification
  profile are supported. The public demo accepts only its three synthetic
  fixtures.
- The 16 MiB file limit matches the current Sprite file-write limit.
- A passing check proves only the selected checks. It does not prove backup
  freshness, schedule, redundancy, or recovery of every production application.
- A recovery run uses a short-lived Fly.io Sprite and uploads a receipt and
  report to Box. The public demo is rate-limited and is not a production
  recovery service; the bearer token is service access, not user identity.
- Box cannot atomically update the separate JSON receipt and HTML report. If
  one upload succeeds, the other fails, and replacing the uploaded artifact
  also fails, the existing file can retain its earlier verdict text. The run is
  marked `INCOMPLETE` and records the delivery error, but stored files can
  disagree until repaired.
- AI coding assistance was used. An optional OpenRouter planner can suggest a
  synthetic sample, but deterministic checks alone decide verdicts. It is not
  configured on the current public Sprite.

## Attribution and license

The initial Next.js/FastAPI scaffold and product brief came from a user-supplied
stack pack. The BackCheck brand UI kit supplied the mark and visual direction;
its sample metrics and names were replaced with API data. Dependencies are
pinned in `backend/uv.lock` and `frontend/package-lock.json`. Inter is bundled
under the SIL Open Font License in `frontend/public/fonts/`.

Released under the [MIT License](LICENSE) © 2026 Chmgx81.
