# Security boundaries

BackCheck is a Hack-mas prototype verified with synthetic backups. The Sprite
workflow uses disposable Fly.io Sprites and the Box connector. A public demo
mode can run the same workflow with strict fixture allowlists and usage caps.

## Trust boundaries

- Every Sprite, production, and public-demo API requires a server-only bearer
  token, `BACKCHECK_API_TOKEN`, compared in constant time. The Next.js route
  handler adds it on the server when `BACKCHECK_PROXY_AUTH=true`. Browser
  requests through the proxy never carry the token, and the proxy strips any
  browser-supplied `Authorization` header. The token is never in a
  `NEXT_PUBLIC_*` variable, response, or log.
- The Next.js server is the only public listener. The FastAPI service listens
  on loopback (`127.0.0.1:8000`) behind it.
- Public demo mode is explicit (`BACKCHECK_PUBLIC_DEMO=true`). It works with
  either local development mode (no Sprite credentials allowed) or Sprite mode
  (real disposable recovery Sprites and the Box connector).
- Public demo reads and runs are restricted to the three synthetic Demo Orders
  fixtures. Local mode generates the fixtures at startup, verifies their
  contents, and refuses altered files. Sprite mode filters Box listings, run
  creation, history, receipts, reports, and idempotent replays to those three
  fixture names and `demo_orders` profile; the Box workspace is controlled by
  the project owner and contains only the seeded demo backups.
- Public demo limits default to 120 requests per minute and 5 recovery
  submissions per hour per client IP, 50 runs per UTC day globally, and 2
  active runs globally. Each limit can be lowered or raised with documented
  environment variables. Request/run counters are in memory; run totals and
  active work also use the SQLite state store. This requires one API process
  and one instance. Use a shared rate-limit store before scaling horizontally.
- Public demo runs use a dedicated state database. Startup marks an empty
  database as public-demo-only and refuses to reuse a database with other run
  history or a different mode marker.
- At the edge, the Next.js proxy forwards the client IP in an internal header
  (`X-Backcheck-Client-IP`) only together with its server-added bearer token.
  The backend trusts that header only when the bearer token is valid. The proxy
  prefers `Fly-Client-IP` and falls back to the first `X-Forwarded-For` entry on
  other hosts. The public deployment must verify at the real ingress that these
  headers cannot be spoofed to evade per-IP limits; global caps still bound
  abuse if they can.
- Box credentials stay in the Sprites connector. The orchestration Sprite's
  scoped management token stays in its server environment, and the launcher
  sources one server-side `.env` for both processes. Recovery Sprites receive
  only the selected backup copy and fixed verification profile.
- Backup contents are untrusted input. The worker opens SQLite read-only and
  runs repository-owned checks; it does not interpret backup contents as
  instructions.

## Failure and integrity controls

- Backup size, identifiers, profiles, and run request fields are validated.
  The Next.js proxy limits request bodies to 16 KiB.
- Each run hashes its source before and after verification.
- Recovery environments are disposable, and cleanup state is recorded.
- Receipts and reports use sanitized evidence. Secrets are not intentionally
  copied into artifacts or logs.
- Box cannot atomically replace the JSON receipt and HTML report as a pair. If
  a partial upload and its repair both fail, one artifact can retain its prior
  verdict text. The run is marked `INCOMPLETE` with a delivery error; the
  behavior is covered by regression tests.

## Deployment requirements

1. Keep the service token server-side and use a strong random value. Never
   publish `SPRITES_MANAGEMENT_TOKEN` or `BACKCHECK_API_TOKEN` to a browser or
   repository.
2. For the public Sprite demo, run the Next.js server and FastAPI API on one
   Sprite, expose only the Next.js `http` service, and keep the API on
   loopback. Use a dedicated public-demo state database and do not expose the
   private `/api` directly.
3. Seed the three canonical synthetic fixtures into the Box backups folder
   before opening the demo. The public list and run creation reject other
   names.
4. Verify the public URL signed out: request limits, run limits, dashboard
   states, receipt/report links, source-hash verification, cleanup, and Box
   delivery. Also confirm the browser never receives the API token.
5. Keep the public demo synthetic and single-instance. It is not a production
   recovery service and the token is not user identity or per-user
   authorization.
