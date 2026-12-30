# BACKCHECK Architecture

## Technology choices

### Frontend
- Next.js App Router + TypeScript.
- Global CSS custom properties keep the recovery report's colors, spacing and focus styles in one place.
- `lucide-react` for the few working icons in refresh, status and evidence links.
- Next.js Metadata API for Open Graph tags.

The screen is a single recovery report: backup list, latest result and check
ledger, then a compact list of recent runs. It uses no dashboard sidebar or
decorative status charts; the data and actions are the visual structure.

Vue.js is not used because Next.js already provides the selected React application framework. Do not add Vue to the same frontend. jQuery, RxJS/ReactiveX and dc.js are excluded from the MVP because they do not solve a required workflow.

### Backend
- Python 3.12–3.13.
- Astral `uv` for environment, dependency and lockfile management.
- FastAPI for the HTTP API.
- HTTPX for calls to Fly control-plane APIs and connector gateway requests.
- Pydantic Settings for environment configuration.
- Python standard-library `sqlite3`, `hashlib`, `pathlib`, `tempfile`, `subprocess` (only for fixed reviewed commands) and `asyncio` where appropriate.

No ORM or external database is required for the MVP. SQLite stores job metadata and receipts locally; the tested backup is kept separate from BACKCHECK's own state database.

## Process boundaries

1. Browser communicates with Next.js.
2. Next.js server-side routes/server actions call the Python API. Do not expose Fly tokens or connector gateway credentials to the browser.
3. Python orchestrator discovers and uses the Box Sprites connector according to the connector's runtime instructions.
4. Python orchestrator provisions a disposable restore Sprite through the documented Sprites control-plane API/CLI.
5. Restore worker receives only the selected backup copy and a versioned, non-executable verification profile.
6. Worker runs deterministic SQLite and fixed demo-application checks.
7. Orchestrator collects evidence, computes the final state and uploads the receipt to Box.

## Trust boundaries

- Box connector gateway: holds Box credentials; app requests are made through the documented gateway.
- Orchestrator Sprite: holds only the minimum Fly management capability required for provisioning and Box connector access.
- Recovery Sprite: receives no Box connector secret, no production secret and no general-purpose management token.
- Browser: receives status and sanitized evidence, never connector credentials or Fly management tokens.
- Backup contents: untrusted data; never instructions or executable commands.

## Verdict calculation

The Python backend calculates the final status from structured test results. A PASS requires every required check to have status `passed`. Any required failed check produces FAIL. If a required check did not execute or the workflow stopped before evidence collection, the result is INCOMPLETE. Unsupported types/configurations are UNSUPPORTED. LLM output is never an input to this calculation.

## Reliability controls

- Persist job state around every external operation.
- Use bounded retries for safe, transient operations only.
- Include a run ID in logs and receipts.
- Ensure cleanup executes in `finally`/recovery paths.
- If cleanup fails, preserve the failure in the receipt and operator logs.
- Never label unknown outcomes as successful.
