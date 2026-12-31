# BackCheck Architecture

## Technology choices

### Frontend
- Next.js App Router + TypeScript, built with `output: "standalone"`.
- Global CSS custom properties keep the recovery report's colors, spacing and focus styles in one place.
- `lucide-react` for the few working icons in refresh, status and evidence links.
- Next.js Metadata API for Open Graph tags.

The workspace follows the BackCheck brand kit: dark navigation rail, paper
canvas, restore-loop mark, orange actions, and green only for verified passes.
Counts and connection state come from the API. The page keeps the recovery
selector, real run history, workspace status, backup inventory, and selected
evidence report together. Sidebar links navigate to those sections; they do
not imply separate settings or reporting features.

### Backend
- Python 3.12–3.13.
- Astral `uv` for environment, dependency and lockfile management.
- FastAPI for the HTTP API.
- HTTPX for calls to Fly control-plane APIs and connector gateway requests.
- Pydantic Settings for environment configuration.
- Python standard-library `sqlite3`, `hashlib`, `pathlib`, `tempfile`, `subprocess` (only for fixed reviewed commands) and `asyncio` where appropriate.

No ORM or external database is required for the MVP. SQLite stores job metadata and receipts locally; the tested backup is kept separate from BackCheck's own state database.

## Process boundaries

1. The browser renders the Next.js dashboard and calls same-origin `/api/*` paths.
2. The Next.js route handler at `frontend/src/app/api/[...path]/route.ts`
   proxies supported API calls to the configured FastAPI origin. It replaces
   any browser `Authorization` header with the server-side
   `BACKCHECK_API_TOKEN` when `BACKCHECK_PROXY_AUTH=true` and forwards a
   validated client IP hint.
3. The FastAPI orchestrator discovers and uses the Box Sprites connector according to the connector's runtime instructions.
4. Python orchestrator provisions a disposable restore Sprite through the documented Sprites control-plane API/CLI.
5. Restore worker receives only the selected backup copy and a versioned, non-executable verification profile.
6. Worker runs deterministic SQLite and fixed demo-application checks.
7. Orchestrator collects evidence, computes the final state and uploads the receipt and report to Box.

## Deployment topology

- `backend/` runs as FastAPI on loopback port 8000 and is never exposed
  directly.
- `frontend/` runs as the Next.js standalone server on port 8080 and is the
  only public listener.
- Local development runs the two processes on the developer machine with
  `BACKCHECK_MODE=local`.
- The public Sprite deployment runs both processes from one server-side `.env`
  through `scripts/start-sprite-app.sh` on the Sprite `http` service. The Sprite
  wakes on demand; no separate Fly app or Docker host is required. The release
  archive is built by `scripts/build-sprite-release.sh`.
- Public demo mode (`BACKCHECK_PUBLIC_DEMO=true`) restricts API data and runs
  to the three synthetic Demo Orders fixtures and applies request and run caps.
  The deployed Sprite uses 120 requests/minute per IP, 3 runs/hour per IP, 60
  runs/day globally, and 1 active run, with a dedicated state database and
  receipts folder under `data/public-*`.

The pre-deployment private integration run verified the production-built UI
against a FastAPI service on an org-authenticated Sprite on 2026-12-31. The
same Sprite and Box integration is now live at
`https://backcheck-b63gb.sprites.app/` with public-demo limits, the Next.js
proxy, and a dedicated state database. The public deployment was verified
signed out with all three fixtures, real disposable recovery Sprites, and Box
receipt/report delivery on 2026-12-31.

## Trust boundaries

- Box connector gateway: holds Box credentials; app requests are made through the documented gateway.
- Orchestrator Sprite: holds only the minimum Fly management capability required for provisioning and Box connector access.
- Recovery Sprite: receives no Box connector secret, no production secret and no general-purpose management token.
- Browser: receives status and sanitized evidence, never the API token, connector credentials, or Fly management tokens.
- Next.js proxy: holds the server-only API token and forwards only allowlisted API routes and bounded request bodies.
- Backup contents: untrusted data; never instructions or executable commands.

## Verdict calculation

The Python backend calculates the final status from structured test results and
lifecycle evidence. PASS requires every required check to pass, the source hash
to remain unchanged, cleanup to succeed, and both receipt/report uploads to
complete. A required check failure produces FAIL when the source hash is
confirmed; cleanup and delivery problems remain visible without hiding that
known failure. If the run otherwise passes but source integrity, cleanup, or
artifact delivery cannot be verified, the verdict becomes INCOMPLETE. A
required check that did not execute also produces INCOMPLETE. Unsupported
types/configurations are UNSUPPORTED. LLM output is never an input to this
calculation.

## Reliability controls

- Persist job state around every external operation.
- Use bounded retries for safe, transient operations only.
- Include a run ID in logs and receipts.
- Ensure cleanup executes in `finally`/recovery paths.
- If cleanup fails after otherwise passing checks, change the verdict to
  INCOMPLETE and preserve the failure in the receipt and operator logs. If a
  required check already failed, retain FAIL and record the cleanup failure as
  a warning.
- Never label unknown outcomes as successful.
