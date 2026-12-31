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
- The optional public-demo planner sends the user's short request and fixed
  synthetic fixture labels to OpenRouter's `z-ai/glm-5.3:free` model. It is
  disabled unless `OPENROUTER_API_KEY` is set on the server, limited to 10
  requests per client IP per hour and 50 requests per day globally, and cannot
  access backup bytes or private Box file names. Its structured output is
  checked against the three fixture choices. The user confirms the selected
  sample before a recovery starts; deterministic checks alone compute the
  verdict. The model's `:free` variant is rate limited by OpenRouter. Requests
  ask OpenRouter to route only to providers that deny data collection.
- Public demo limits default to 120 requests per minute and 5 recovery
  submissions per hour per client IP, 50 runs per UTC day globally, and 2
  active runs globally. The live Sprite overrides these to 3 runs per hour per
  IP, 60 runs per UTC day globally, and 1 active run. Each limit can be lowered
  or raised with documented environment variables. Request/run counters are in
  memory; run totals and active work also use the SQLite state store. This
  requires one API process and one instance. Use a shared rate-limit store
  before scaling horizontally.
- Public demo runs use a dedicated state database. Startup marks an empty
  database as public-demo-only and refuses to reuse a database with other run
  history or a different mode marker.
- At the edge, the Next.js proxy forwards the client IP in an internal header
  (`X-Backcheck-Client-IP`) only together with its server-added bearer token.
  The backend trusts that header only when the bearer token is valid. The proxy
  prefers `Fly-Client-IP` and falls back to the first `X-Forwarded-For` entry on
  other hosts. At the live public ingress on 2026-12-31, rotating spoofed
  `Fly-Client-IP` values and rotating spoofed `X-Forwarded-For` values each
  still returned 120 `200` responses followed by `429` on request 121, so the
  spoofed headers did not create separate per-IP buckets. Global daily and
  active-run caps remain in force as a second bound on abuse.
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

## Live deployment verification

The public demo at `https://backcheck-b63gb.sprites.app/` was verified signed
out on 2026-12-31:

- Only Next.js listens publicly (`0.0.0.0:8080`); FastAPI listens on
  `127.0.0.1:8000`. `GET /health` on the public host returns the Next.js 404,
  not the backend health endpoint.
- Page and API responses carry the security headers above; API responses carry
  `Cache-Control: no-store`; `X-Powered-By` is absent. A 17 KiB request through
  the proxy returned `413`.
- The first three live runs (healthy PASS 13/13, corrupted FAIL 1/13,
  incomplete FAIL 12/13) preserved source hashes, destroyed all recovery
  Sprites, and uploaded receipts/reports to Box. The fourth run in the hour
  returned `429` with `Retry-After`, and the UI displayed the limit message.
- The real API token was checked in memory against HTML, browser storage,
  cookies, resource URLs, inline/external client bundles, and API/receipt/report
  responses; it appeared nowhere.
- Both spoofed-header tests described above were blocked at request 121.
- Automated axe checks reported 0 WCAG A/AA violations and 0 incomplete results
  at 1440 px and 360 px; browser console and page errors were empty.

Residual limits: the rate limiter is in-process, so restarting the Sprite
resets per-IP and per-minute counters (SQLite retains run totals and active
work). The spoof tests used one client network; they show spoofed headers did
not evade the bucket, not behavior across independent client networks. The demo
is synthetic-only and has no Web Application Firewall or DDoS guarantee beyond
the platform defaults.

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
   names. The live Box folder is `BackCheck Demo` because Box treats folder
   names case-insensitively and a pre-existing legacy `BACKCHECK` folder was
   left untouched.
4. Verify the public URL signed out: request limits, run limits, dashboard
   states, receipt/report links, source-hash verification, cleanup, and Box
   delivery. Also confirm the browser never receives the API token.
5. Keep the public demo synthetic and single-instance. It is not a production
   recovery service and the token is not user identity or per-user
   authorization.
