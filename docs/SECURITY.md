# Security status

BACKCHECK is a private hackathon prototype. The API does not currently authenticate callers or rate limit run creation. **Do not expose it to the public internet.** A caller who can reach `POST /api/runs` can ask the service to create recovery work with its configured Sprite management access.

## Current trust boundaries

- **Box access:** BACKCHECK uses the Sprites Box connector gateway. Box credentials stay in the connector and are not stored in BACKCHECK source code or the recovery Sprite.
- **Orchestrator access:** the persistent orchestration Sprite has a scoped Sprites management token for creating and destroying recovery Sprites. Token files and `.env` values stay outside Git.
- **Recovery environment:** each recovery run uses a disposable Sprite. It receives the selected backup copy and a fixed, versioned verification profile; it does not receive Box credentials or a general-purpose management token.
- **Backup contents:** input files are untrusted data. The worker opens SQLite read-only and runs repository-owned checks. Backup content is not interpreted as instructions.
- **Local mode:** local mode runs a subprocess and uses a local folder. It is a development convenience, not a security isolation boundary.

## Existing safeguards

- SQLite files are size-checked and run with bounded timeouts.
- API inputs and file identifiers are validated before use.
- A run hashes the source before and after testing and records the result.
- Temporary recovery Sprites are cleaned up after a run; cleanup state is part of the receipt.
- Reports and receipts contain sanitized evidence. Secrets are not intentionally copied into artifacts or logs.
- The frontend receives run status and evidence, not connector credentials or management tokens.

## Release gate

Before any public deployment:

1. Add server-side authentication and authorization for status, backup, run, and artifact routes.
2. Add per-user and global limits for run creation, concurrent recovery jobs, file size, request rate, and retained artifacts.
3. Test unauthorized requests, abuse limits, token handling, and cleanup after failures.
4. Review the configured Fly token scope and document the recovery Sprite policy.

Until those checks pass, keep the API and demo private. The current private Sprite URL requires Fly organization access; it is not the official public demo deliverable.

## Reporting

This repository has no published security contact or disclosure policy yet. Do not put credentials, private backups, or exploitable details in a public issue. The maintainer should add a private reporting channel before a public release.
