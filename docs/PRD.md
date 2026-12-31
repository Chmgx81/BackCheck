# BackCheck — Product Requirements & Technical Specification

**Version:** 1.1  
**Status:** Shipped Hack-mas 2026 MVP  
**Product:** BackCheck  
**Tagline:** Prove the restore, not the promise.  
**Competition runtime:** Fly.io Sprites 2  
**Required partner integration:** Box Sprites connector  
**Initial recovery format:** SQLite  

## 1. Executive summary

BackCheck is a backup recovery verification agent for solo developers and small software teams. It retrieves a database backup from Box, restores a copy in an isolated Fly.io Sprite, executes deterministic integrity and application-level checks, and produces a recovery receipt containing the evidence and limitations of that run.

BackCheck does not treat a successful backup upload or a valid file hash as proof of recoverability. A backup is considered recovered only when the configured restore procedure completes and all required verification checks pass.

## 2. Problem

A backup job can report success while the resulting artifact is corrupted, incomplete, missing required records, or unusable by the application. Many small teams do not regularly test restoration in a clean environment. BackCheck tests the recovery path rather than trusting the backup job's status.

## 3. Target users

Primary users:
- Solo developers who maintain SQLite-backed applications.
- Indie founders and small engineering teams.
- Developers who store database backups in Box.

The MVP is not an enterprise disaster-recovery suite and does not connect to production databases.

## 4. Product principles

1. **Restore, don't just inspect.** Test the actual recovery operation.
2. **Deterministic verdicts.** Code decides PASS/FAIL; an LLM cannot override test results.
3. **Isolation by default.** Recovery runs against disposable copies in separate Sprites.
4. **Evidence over claims.** Preserve command outcomes, test results, hashes and timestamps.
5. **Least privilege.** Use the Box Sprites connector; never place its token in application code.
6. **Honest states.** A test that did not run is INCOMPLETE, not PASS.
7. **Small scope.** SQLite and one demo app before adding other database engines.

## 5. User journey

1. User opens the BackCheck dashboard.
2. BackCheck checks whether the Box connector is available in the current Sprite.
3. User selects a supported SQLite backup from an approved Box folder.
4. User selects a verification profile for the demo application.
5. BackCheck retrieves the selected artifact through the connector gateway.
6. BackCheck records the downloaded artifact's SHA-256 and size.
7. The orchestration service creates a disposable recovery Sprite from a known clean template/checkpoint.
8. The backup copy is transferred to the recovery Sprite.
9. The restore worker opens the database and executes the configured checks.
10. For the demo app, the worker starts the application using a fixed, trusted command and checks its health endpoint.
11. BackCheck collects evidence and computes the final status deterministically.
12. BackCheck generates a JSON receipt and a readable report, then uploads them to Box.
13. Temporary recovery resources and staged artifacts are cleaned up according to retention policy.

## 6. Functional requirements

### FR-01 — Box connector
- Discover the Box connector using the Sprites connector discovery mechanism available in the current Sprite.
- Read and follow the connector's advertised gateway instructions; do not guess gateway paths or payload formats.
- List or retrieve only the file/folder selected by the user and permitted by the connector.
- Upload the JSON receipt and human-readable report to the selected output folder.
- Never ask the user to paste a Box token into BackCheck.
- Never log Authorization headers, connector credentials or raw secret values.

### FR-02 — Backup selection and staging
- Support `.sqlite`, `.sqlite3` and `.db` files for the MVP, subject to content validation.
- Record source file ID, filename, reported size and available modification metadata.
- Enforce a configurable maximum file size before staging.
- Stream downloads where practical; do not load the entire artifact into application memory.
- Calculate SHA-256 on the downloaded artifact.
- Treat the source artifact as immutable; all restore operations use a copy.
- Reject unsupported formats and malformed inputs with a clear reason.

### FR-03 — Disposable restore environment
- Keep a known-good recovery Sprite template.
- Create a distinct recovery Sprite or independent fork for each run.
- Give each run a unique recovery ID and record the Sprite identifier.
- Copy the staged backup into the test environment.
- Do not attach production credentials, production network access or unrelated Box files to the recovery worker.
- Apply CPU, memory, storage and execution-time limits supported by the platform.
- Collect evidence before destroying the temporary environment.
- Cleanup must run on both success and failure paths; cleanup failures must be visible in the receipt.

### FR-04 — SQLite validation
Execute applicable checks and record raw outcomes:
1. Database opens in read-only mode for inspection where possible.
2. `PRAGMA integrity_check` returns `ok`.
3. `PRAGMA foreign_key_check` returns no violations.
4. Required tables exist.
5. Required columns exist.
6. Configured required records or minimum row counts are present.
7. Configured data invariants pass.
8. Queries used by the demo application succeed.

The SQLite checks are necessary but not sufficient to establish application recovery.

### FR-05 — Application recovery validation
- Use one repository-owned demo application and a fixed, reviewed launch command.
- Start the demo app against the restored database in the disposable Sprite.
- Execute a predefined health check and at least one application-level read assertion.
- Record startup exit code, health response status, duration and relevant sanitized error output.
- Never execute commands embedded in the backup, database rows, filenames or Box documents.
- Do not support arbitrary user-supplied shell commands in the competition MVP.

### FR-06 — Evidence and receipt
Each recovery run must record:
- Recovery ID and test profile version.
- Box source file ID and filename (no access tokens or signed URLs).
- Source artifact size and SHA-256.
- Recovery Sprite identifier and template/checkpoint identifier.
- Start/end timestamps and measured durations.
- Restore operation outcome and exit code.
- Each validation check, expected result, observed result and status.
- Application startup and health-check outcomes where executed.
- Cleanup outcome.
- Final result and explicit limitations.

Generate:
- `receipt.json` — machine-readable source of truth.
- `report.html` — human-readable report generated from the receipt data.

The report must not imply a successful restore if the application-level checks were skipped.

### FR-07 — Result states
- **PASS:** Restore completed; every required check passed; the source stayed unchanged; cleanup succeeded; and both receipt and report were delivered.
- **FAIL:** At least one required check executed and failed while source integrity was confirmed. A later cleanup or delivery issue remains visible but does not hide a known check failure.
- **INCOMPLETE:** A required check did not execute, source integrity could not be confirmed, or cleanup/artifact delivery could not be verified after otherwise passing checks.
- **UNSUPPORTED:** The supplied format or verification profile is not supported.

A timeout, unavailable connector or missing evidence must never be marked PASS.

### FR-08 — Dashboard
The Next.js dashboard displays:
- Box connector readiness.
- Available/selected backup metadata.
- Selected verification profile.
- Active recovery stage and progress.
- Final PASS/FAIL/INCOMPLETE/UNSUPPORTED state.
- Individual test results and evidence.
- Recovery history and receipt links.

### FR-09 — Agent orchestration
The Python service coordinates explicit tools and a finite-state workflow. In the public synthetic demo, an optional LLM may map a natural-language request to one allowlisted fixture and prepare a plan for user confirmation. It cannot read backup contents, start a recovery without user confirmation, execute arbitrary commands, alter the test configuration, change deterministic results, or generate evidence. Without the model key, direct fixture selection remains available.

## 7. Non-functional requirements

### Security
- Use Fly-managed connector credentials; do not persist connector tokens.
- Keep Fly management credentials in protected runtime secrets, never browser code or Git.
- Never mount production credentials in a recovery Sprite.
- Deny outbound network access from recovery workers by default, allowing only destinations needed for the controlled health test if the test requires them.
- Do not execute content from backup files.
- Protect against path traversal, oversized files, decompression bombs if archive support is added, symlink escapes and malicious filenames.
- Avoid logging database contents or personal information.
- Apply timeouts, file-size limits and cleanup on all paths.

### Reliability
- Persist job state before and after external operations.
- Use idempotency keys for recovery requests and report uploads where supported.
- Retry only transient failures; do not blindly retry destructive operations.
- Preserve partial evidence when a run fails.
- Mark unknown outcomes INCOMPLETE.

### Performance
- Stream artifact transfer where supported.
- Run one recovery per disposable Sprite.
- Keep the demo dataset small enough for predictable execution.
- Report measured durations rather than promising a fixed recovery time.

## 8. State machine

`PENDING -> FETCHING -> STAGING -> PROVISIONING -> RESTORING -> VERIFYING -> COLLECTING_EVIDENCE -> GENERATING_RECEIPT -> UPLOADING -> COMPLETED`

Any stage may transition to `FAILED` or `INCOMPLETE`. Unsupported file/profile combinations transition to `UNSUPPORTED`. The final receipt records the terminal state and the stage at which execution stopped.

## 9. Verification profiles

A profile is versioned JSON/YAML configuration, not executable code. It may declare:
- Required table names.
- Required columns.
- Expected minimum row counts.
- Read-only SQL assertions with named parameters where possible.
- Demo application health endpoint.
- Fixed, repository-owned startup command identifier.

The profile must not contain arbitrary shell commands or unreviewed SQL that mutates the database.

## 10. MVP scope

IN SCOPE:
- Box connector.
- SQLite backups only.
- One demo application.
- One clean recovery template.
- Disposable recovery Sprite per run.
- SQLite integrity/foreign-key validation.
- Required table/column/record assertions.
- Fixed application startup and health check.
- JSON receipt and HTML report.
- Next.js dashboard.

OUT OF SCOPE:
- PostgreSQL, MySQL and other engines.
- Production restore or automatic remediation.
- Multi-cloud backup discovery.
- Arbitrary user shell commands.
- Enterprise identity and multi-tenant billing.
- Full scheduling platform.
- AI deciding whether a test passes.

## 11. Acceptance tests

The release demo must include three deliberately prepared fixtures:

A. Healthy backup: integrity check passes, required data assertions pass, demo app starts, health and application-level read checks pass. Expected result: PASS.

B. Corrupted backup: a reproducibly corrupted SQLite fixture fails to open or fails `integrity_check`. Expected result: FAIL, with the actual database error captured.

C. Structurally valid but incomplete backup: SQLite integrity passes, but an application-specific required record/assertion fails. Expected result: FAIL, with the exact failed assertion shown.

Additional acceptance conditions:
- The Box connector fetches the input artifact and receives the generated receipt.
- Every fixture is tested in a separate disposable recovery environment.
- The source backup hash before and after testing is unchanged.
- No Box or Fly token appears in logs, receipts, browser payloads or repository history.
- A failed or interrupted test cannot be represented as PASS.

## 12. Differentiation

BackCheck tests application recoverability, not merely file existence, backup-job status or SQLite structural integrity. Its core output is a reproducible receipt showing what was restored, where the test ran, which checks executed and what evidence supports the verdict.

## 13. Competition description

BackCheck is a personal backup recovery-verification agent running on Fly.io Sprites. It retrieves SQLite backups through the Box connector, restores each backup in an isolated environment, tests database integrity and application-level recovery, and returns an evidence-backed recovery receipt.

## 14. Definition of done

- Agent runs on Fly.io Sprites.
- Box Sprites connector is operational.
- Three fixtures produce the expected PASS/FAIL/FAIL outcomes.
- Each test runs in a separate disposable Sprite.
- Recovery receipt includes reproducible evidence and limitations.
- Receipt is uploaded to Box.
- Next.js dashboard shows the workflow and outcomes.
- Tests and setup instructions are committed.
- Demo can be replayed from a clean setup.
