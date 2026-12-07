# garmin-strava-mcp

Self-hosted MCP server (Python/FastMCP) bridging Garmin Connect, Oura and Strava to
Claude, plus combined tools that join them by local calendar day. Single-user,
token-auth, deployed to Fly.io (exactly one machine). Plan in `docs/plan.md`.

## Layout

- `src/server.py` — FastMCP entry point, source-ownership instructions, `get_server_status`.
- `src/auth.py` — `?token=` middleware.
- `src/storage.py` — SQLite + Fernet token storage; `token_transaction` for atomic
  read-modify-write (Oura refresh).
- `src/cache.py` — Per-bucket TTL cache; `store=False` bypasses it.
- `src/http.py` — Shared retry helper (429/5xx, backoff, Retry-After). Oura, Strava and
  the Garmin Personal API all use it.
- `src/localtime.py` — Local calendar-day rules (`LOCAL_TIMEZONE`).
- `src/rules.py` — The training-call rule (pure functions).
- `src/combined.py`, `src/combined_tools.py` — recovery_snapshot, weekly_review,
  vo2max_progress, activity_pairs.
- `src/garmin/personal.py` — Personal API transport (key → 24 h bearer per tool call).
- `src/garmin/official.py` — Garmin data on the Personal API; `latest()` stale flag.
- `src/garmin/client.py` — Unofficial `garminconnect` login, ONLY readiness, training
  status/load/focus, race predictor, recovery time.
- `src/garmin/tools.py` — garmin_* tools over both routes.
- `src/oura/{client,data,tools}.py` — Oura OAuth client, shaping, oura_* tools.
- `src/strava/{client,activities,tools}.py` — Strava client and tools.
- `scripts/` — setup scripts, `token_transfer.py`, smoke checks.

## Commands

```bash
uv sync
uv run python scripts/generate_token.py           # SERVER_TOKEN + FERNET_KEY
uv run python scripts/setup_strava_auth.py
uv run python scripts/setup_garmin_personal_api.py --days 365
uv run python scripts/setup_garmin_auth.py        # unofficial session (ticket paste)
uv run python scripts/setup_oura_auth.py
uv run python scripts/token_transfer.py export <key>   # push one credential to Fly
uv run python -m src.server                       # run locally on :8000
uv run ruff check src tests scripts && uv run pytest
```

## Conventions

- Every tool accepts `refresh: bool = False` to bypass cache.
- Cache TTLs live in `src/cache.py`. Never cache anything covering local today for
  Oura or combined tools; key "latest" lookups on today's date.
- Tokens, keys and bearers are never logged. Bearers are never stored.
- Dates are the user's local calendar day; sleep belongs to the wake day. Garmin
  `*_TimestampLocal`: read with a UTC conversion, never apply a time zone. Oura
  timestamps carry their own offset.
- Missing values are `None`, never 0. Ranged fetches follow pagination and report
  `complete`.
- Date-based Garmin tools: an explicit date returns that date only; no date walks
  back with `data_date` and `stale` set (never silently).
- If the Personal API key swap fails (e.g. Garmin's Cloudflare 500 to data-centre IPs,
  seen since 2026-12-04), `personal.session()` falls back to the unofficial session for
  the same paths and tags results `garmin_route: "unofficial_fallback"`. One swap
  attempt, then a 6-hour hold. Never try to get around Cloudflare.
- Unofficial Garmin failures must only affect its tools and must say
  "Garmin session expired — re-run scripts/setup_garmin_auth.py to reconnect."
- Oura refresh tokens are single-use: refresh only via `oura.client.access_token`
  (lock + `token_transaction`, save before use). Never upload a whole `mcp.db` to Fly
  once Oura is connected; push keys with `scripts/token_transfer.py`.
- Pushing to `main` deploys. Work on a branch and open a PR.

## Credentials

| Credential | Lifetime | Setup |
|---|---|---|
| Garmin Personal API key | 30/90/180/365 days (user's choice) | `setup_garmin_personal_api.py` |
| Unofficial Garmin session | ~90 days; warning from day 75 | `setup_garmin_auth.py` |
| Oura OAuth | self-refreshing; single-use refresh tokens | `setup_oura_auth.py` |
| Strava OAuth | self-refreshing | `setup_strava_auth.py` |
| Fly deploy token (Actions secret) | until 2027-10-20 | Fly dashboard |
