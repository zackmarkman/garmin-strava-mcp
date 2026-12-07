# Garmin + Oura + Strava MCP

A self-hosted [MCP](https://modelcontextprotocol.io) server that exposes your
Garmin Connect, Oura and Strava data to Claude, plus combined tools that join
them by local calendar day. Ask things like:

- "Should I run hard today?" (`recovery_snapshot`: go, modify or easy, with reasons)
- "Review my week." (`weekly_review`)
- "Is my VO2 max actually improving?" (`vo2max_progress`)

Single user, self-deployed to [Fly.io](https://fly.io) (free tier is plenty).
Takes ~15 minutes end-to-end. You run your own instance — your tokens and
data never touch anyone else's server.

---

## Contents

1. [Prerequisites](#1-prerequisites)
2. [Clone and install](#2-clone-and-install)
3. [Generate keys and register a Strava app](#3-generate-keys-and-register-a-strava-app)
4. [Authorize Strava](#4-authorize-strava)
5. [Authorize Garmin](#5-authorize-garmin) (Personal API key, plus a ticket paste)
6. [Authorize Oura](#6-authorize-oura)
7. [Smoke test locally](#7-smoke-test-locally)
8. [Deploy to Fly.io](#8-deploy-to-flyio)
9. [Connect to Claude](#9-connect-to-claude)
10. [Which source owns which metric](#which-source-owns-which-metric)
11. [Maintenance](#maintenance)
12. [Troubleshooting](#troubleshooting)

---

## 1. Prerequisites

- macOS or Linux
- A Garmin Connect account with a synced device
- An Oura Ring with an **active Oura membership** (the API returns 403 without one)
- A Strava account
- A [Fly.io](https://fly.io) account (free; card required for verification)
- [Claude](https://claude.ai) (any plan that supports custom connectors)

Install tools:

```bash
# uv (Python package manager)
curl -LsSf https://astral.sh/uv/install.sh | sh

# flyctl (Fly.io CLI)
brew install flyctl          # macOS
# or: curl -L https://fly.io/install.sh | sh

fly auth login
```

---

## 2. Clone and install

```bash
git clone https://github.com/zackmarkman/garmin-strava-mcp.git
cd garmin-strava-mcp
uv sync
```

---

## 3. Generate keys and register a Strava app

**Generate a server token and encryption key:**

```bash
cp .env.example .env
uv run python scripts/generate_token.py >> .env
```

That appends `SERVER_TOKEN` and `FERNET_KEY` to `.env`.

- `SERVER_TOKEN` gates every request to your server — treat it like a password.
- `FERNET_KEY` encrypts OAuth tokens on disk. If you lose it, re-run the
  setup scripts. **The trailing `=` is part of the key; keep it.**

**Register a Strava API app:**

1. Go to <https://www.strava.com/settings/api>.
2. Create an application. **Authorization Callback Domain must be `localhost`**
   (not a URL, just `localhost`).
3. Copy the **Client ID** and **Client Secret** into `.env`:

    ```
    STRAVA_CLIENT_ID=12345
    STRAVA_CLIENT_SECRET=abc123...
    ```

---

## 4. Authorize Strava

```bash
uv run python scripts/setup_strava_auth.py
```

A browser tab opens → click **Authorize**. The script captures the redirect,
exchanges the code for tokens, and writes them to `data/mcp.db` encrypted.
Should finish in <10 seconds. If the browser doesn't open, copy the URL the
script prints.

---

## 5. Authorize Garmin

Garmin uses two routes behind one set of `garmin_*` tools:

| Route | Used for |
|---|---|
| **Official Personal API** (a key you generate) | daily summary, sleep, HRV, Body Battery, stress, heart rate, VO2 max, activities, activity details, FIT files |
| **Unofficial session** (ticket paste) | Training Readiness, Training Status, acute/chronic load, load focus, race predictor, recovery time |

If the unofficial session breaks, only its tools fail; everything else keeps working.

### 5a. Personal API key (official)

1. Garmin Connect **web** → Settings → **Personal API** → create a key. Pick a
   validity: 30, 90, 180 or 365 days (Garmin emails you a week before expiry).
   The key is shown once.
2. Store and test it (input is hidden):

    ```bash
    uv run python scripts/setup_garmin_personal_api.py --days 365
    ```

   The script swaps the key for a bearer token once to prove it works, then saves
   the key and its expiry date encrypted. Bearer tokens last 24 hours and are never
   stored; the server swaps the key at the start of every request.
3. Optional, once: `uv run python scripts/smoke_garmin_personal.py` prints the
   response structure (keys only) of every endpoint the server uses.

### 5b. Unofficial session (readiness and load only)

Garmin's Personal API doesn't cover readiness or load, so for those we borrow a
single-use SSO ticket from a browser session where you're already logged in.
This is the **highest-friction step** — plan 2–3 minutes for your first try.

### Method A: Chrome DevTools (recommended)

1. In your **normal Chrome** (the one where you're logged in to Garmin every
   day), confirm you're signed in at <https://connect.garmin.com>.
2. Open DevTools: **Cmd+Opt+I** (macOS) or **Ctrl+Shift+I** (Linux).
   Click the **Network** tab and tick **Preserve log** (top-left of the panel).
3. In a separate terminal, start the setup script — it waits for a ticket:

    ```bash
    uv run python scripts/setup_garmin_auth.py
    ```

4. Back in Chrome, paste this URL into the address bar and press Enter:

    ```
    https://sso.garmin.com/sso/signin?clientId=GCM_ANDROID_DARK&service=https%3A%2F%2Fmobile.integration.garmin.com%2Fgcm%2Fandroid
    ```

5. The page will show a **"can't reach this site"** error. That's expected —
   the redirect target isn't a real web page.
6. In the DevTools **Network** log, find a row whose URL contains
   `ticket=ST-…`. It's the last successful (302) request before the error.
   Right-click → **Copy** → **Copy link address**.
7. Paste into the terminal prompt. **You have ~10 seconds before the ticket
   expires** — if it expires, just reload the URL in step 4 for a fresh one.

The script exchanges the ticket for a long-lived token set and saves them
encrypted. Expected output: `Saved Garmin tokens for <Your Name>.`

### Method B: Address bar only (no DevTools)

Same as Method A, but in step 6 just copy the full URL from Chrome's address
bar **before the error page finishes loading**. The URL briefly shows
`…&ticket=ST-…` while the redirect is in flight. Faster but less reliable —
DevTools lets you look at past requests instead of racing the browser.

### If Garmin auth fails

See [Troubleshooting → Garmin auth](#garmin-auth).

---

## 6. Authorize Oura

Oura API v2 uses OAuth (personal access tokens were retired in December 2025).

1. Register an app at <https://cloud.ouraring.com/oauth/applications>. Give it an
   accurate name and description of what it does (for example: "Personal MCP
   server that lets my own Claude assistant read my Oura data"), and add the
   redirect URI `http://localhost:8722/callback`.
2. Put the client ID and secret in `.env` as `OURA_CLIENT_ID` and
   `OURA_CLIENT_SECRET`.
3. Run:

    ```bash
    uv run python scripts/setup_oura_auth.py
    ```

**Policy note.** Oura's API and MCP Agreement restricts using API data with AI
models outside Oura's own MCP server. This project sends your Oura data to Claude
by design. Read the agreement and decide for yourself; the app registration should
describe this use honestly.

Oura refresh tokens are single-use. The server saves each new token pair in the
same SQLite transaction as the refresh, under a lock, before using it. That is
also why credentials are pushed to Fly one key at a time instead of uploading the
whole database (section 8).

---

## 7. Smoke test locally

```bash
uv run python -m src.server
```

In another terminal:

```bash
curl http://localhost:8000/health
# → {"ok":true}

# Verify a tool works (replace <TOKEN> with your SERVER_TOKEN from .env):
uv run python scripts/smoke_test.py
```

If the smoke test prints activity counts and sleep data, you're ready to
deploy. Ctrl+C the server.

---

## 8. Deploy to Fly.io

**Create the app.** Pick a unique name — the default `garmin-strava-mcp` is
taken by this project.

```bash
fly launch --copy-config --no-deploy --name <your-app-name>
```

If you accept the defaults in the interactive prompts, edit `fly.toml`
afterward to set `app = '<your-app-name>'` and `primary_region = '<your-region>'`
(e.g. `'ewr'`, `'sjc'`).

**Create the persistent volume** (token DB lives here):

```bash
fly volumes create mcp_data --region <your-region> --size 1 --yes
```

**Push secrets.** Use `cut -d= -f2-` (with the trailing `-`) — the `FERNET_KEY`
ends in `=` and gets silently truncated otherwise:

```bash
fly secrets set \
  SERVER_TOKEN="$(grep ^SERVER_TOKEN .env | cut -d= -f2-)" \
  FERNET_KEY="$(grep ^FERNET_KEY .env | cut -d= -f2-)" \
  STRAVA_CLIENT_ID="$(grep ^STRAVA_CLIENT_ID .env | cut -d= -f2-)" \
  STRAVA_CLIENT_SECRET="$(grep ^STRAVA_CLIENT_SECRET .env | cut -d= -f2-)" \
  OURA_CLIENT_ID="$(grep ^OURA_CLIENT_ID .env | cut -d= -f2-)" \
  OURA_CLIENT_SECRET="$(grep ^OURA_CLIENT_SECRET .env | cut -d= -f2-)" \
  LOCAL_TIMEZONE="America/New_York"
```

`LOCAL_TIMEZONE` sets which calendar day "today" is; the server itself runs in UTC.
Run exactly **one** machine (the deploy workflow checks this).

**Deploy:**

```bash
fly deploy
```

**Push your credentials**, one key at a time (never upload the whole database
once Oura is connected; see [DEPLOY.md](DEPLOY.md#5-push-credentials-to-the-server)):

```bash
fly machine start
for key in strava garmin_personal garmin oura; do
  blob=$(uv run python scripts/token_transfer.py export $key)
  fly ssh console -C "python scripts/token_transfer.py import $key $blob"
done
fly machine restart
```

**Verify:**

```bash
curl https://<your-app-name>.fly.dev/health
# → {"ok":true}
```

---

## 9. Connect to Claude

1. Open Claude → **Settings → Connectors → Add custom**.
2. URL: `https://<your-app-name>.fly.dev/mcp?token=<your SERVER_TOKEN>`
3. Name: **Garmin_MCP** (or anything you like)
4. Tool permissions → **Always allow**.
5. Try: *"What did I do on Strava this week?"* or *"How's my recovery?"*

---

## Which source owns which metric

The server sends this map to Claude in its instructions, so it picks the right
source without being told.

| Metric | Source |
|---|---|
| Sleep duration, stages, score | Oura |
| Overnight HRV and resting HR trends | Oura. Garmin HRV Status is kept because it feeds Garmin readiness. Never compare raw HRV across devices; compare each with its own baseline. |
| Training call | Garmin Training Readiness: below 50 means easy running only. Oura overrides it: raised temperature, HRV well below baseline or raised resting HR means easy. |
| Workout recording, training load, load focus, training effect, VO2 max, race predictor, recovery time, running dynamics | Garmin |
| History, splits, streams, segments, best efforts, shoe mileage | Strava |
| Steps, daytime movement, daytime HR, lifestyle tags | Oura |
| Oura workouts | Ignored unless no Garmin or Strava record exists |
| Oura VO2 max, cardiovascular age | Cross-checks only |

Readiness rule thresholds live in [src/rules.py](src/rules.py): Oura temperature
+0.5 °C or more, HRV 15% or more below its 28-night mean, or resting HR 5 bpm or
more above its mean (each needs 14+ nights of baseline). Garmin 50–74 gives
"modify"; 75+ gives "go" unless Oura readiness is under 70.

---

## Maintenance

`get_server_status` lists every credential and warns before each one lapses:

- **Garmin Personal API key:** the 30–365 days you chose. Warning from 14 days out.
- **Unofficial Garmin session:** about 90 days, regardless of use. Warning from day 75.
- **Oura and Strava:** refresh themselves; re-run setup only if access is revoked.

To renew, re-run the relevant setup script and push just that key:

```bash
fly machine start
blob=$(uv run python scripts/token_transfer.py export garmin_personal)
fly ssh console -C "python scripts/token_transfer.py import garmin_personal $blob"
```

The full table is in [DEPLOY.md](DEPLOY.md#renewing-credentials).

---

## Troubleshooting

### Garmin auth

- **"Ticket exchange failed: 401"** — the ticket expired (10-second window) or
  was minted for the wrong audience. Reload the ticket URL in step 4 and
  paste the fresh ticket.
- **Can't find `ticket=ST-…` in DevTools** — make sure you ticked
  **Preserve log** *before* navigating. Without it, Chrome wipes the log on
  the redirect. Also check you're filtering on **All**, not **Fetch/XHR**.
- **Browser loads a normal Garmin login page instead of erroring** — you got
  signed out. Sign in at <https://connect.garmin.com>, then retry step 4.
- **Chrome auto-completes the wrong URL** — paste it into a fresh incognito
  tab where you've first logged in to Garmin, so there's no URL history noise.
- **Still stuck** — the ticket URL works in Firefox and Safari too; any
  browser where you're logged in to Garmin is fine.

### Garmin Personal API

- **"Personal API key is missing, expired or was rejected"** — create a new key in
  Garmin Connect web and re-run `setup_garmin_personal_api.py`, then push
  `garmin_personal`.

- **Personal API works from your laptop but not from Fly (empty HTTP 500 from
  Cloudflare)** — since December 3–4, 2026 Garmin's token endpoint rejects some
  data-centre addresses; home connections work, and data calls with a valid token
  still work from servers. The server then serves the same Garmin tools through the
  unofficial session automatically: results carry `garmin_route: "unofficial_fallback"`
  and `get_server_status` shows the fallback as active. It retries the Personal API
  after 6 hours, once, because Garmin reportedly caps token requests.

### Oura auth

- **403 "membership inactive or scope missing"** — the Oura API needs an active
  membership. Renew it, or re-run `setup_oura_auth.py` if scopes changed.
- **"refresh token already used"** — another copy of the token pair refreshed
  first (for example a local run after pushing to Fly). Re-run
  `setup_oura_auth.py` and push `oura`.
- **Sleep missing for today** — Oura syncs sleep only after you open the Oura app.

### Strava auth

- **"Authorization Callback Domain must be localhost"** — on the Strava app
  settings page, set the field to literally `localhost` (no `http://`, no port).
- **Browser shows "this site can't be reached" on redirect** — check the
  script is still running and listening on port 8721.

### Fly.io deploy

- **`Error: region sea not found`** — `sea` was retired. Pick another region
  like `ewr`, `sjc`, or `lhr` (see `fly platform regions`).
- **Claude connector returns auth errors immediately** — 99% of the time this
  is a truncated `FERNET_KEY`. Re-run the `fly secrets set …` block and make
  sure you used `cut -d= -f2-` (with the dash).
- **`fly ssh sftp shell` doesn't exit on typing `exit`** — use **Ctrl+D**.

---

## What's exposed

**Combined:** `recovery_snapshot` (go/modify/easy with reasons), `weekly_review`,
`vo2max_progress` (Garmin VO2 max history, zone 4–5 minutes per week, pace at a fixed
heart rate on easy runs, Oura resting HR), `activity_pairs` (each Garmin activity with
its Strava copy).

**Garmin:** daily summary, sleep, HRV Status, Body Battery, stress, heart rate,
VO2 max, activities, activity details, FIT download (Personal API); Training
Readiness, training load and focus, recovery time, race predictor (unofficial);
data freshness.

**Oura:** daily summary (readiness with contributors and temperature, sleep,
activity), sleep detail, HRV/resting HR trend, heart rate over a time range,
resilience, SpO2, VO2 max, cardiovascular age, tags.

**Strava:** athlete stats, weekly totals, starred segments, activity search,
activity details (metric splits, recorded laps, best efforts), aligned streams,
training summaries and activity comparisons.

Conventions:

- Dates are your local calendar day (`LOCAL_TIMEZONE`); sleep belongs to the day you
  woke up. Garmin `*_TimestampLocal` values are shown as local wall-clock time.
- Date-based Garmin tools called without a date report `data_date` and `stale`
  instead of silently returning an older day.
- Missing measurements stay null, never zero. Ranged tools follow pagination and
  report `complete`.
- Every tool accepts `refresh=True`. TTLs live in [src/cache.py](src/cache.py).
  Anything covering today is either not cached (Oura, combined) or keyed on today's
  date so it never outlives midnight.
- Oura, Strava and the Garmin Personal API share one retry helper: 429 and 5xx are
  retried with backoff and `Retry-After` is honoured; waits over 20 s return an
  actionable rate-limit error instead.

Run the checks with `uv run ruff check src tests scripts` and `uv run pytest`.
Tests are offline (fake HTTP responses) and cover the Oura token refresh
(concurrent and crash cases), Garmin key swap and expiry, the readiness rule,
date alignment, the stale flag and 429 handling.

---

## Security notes

- `SERVER_TOKEN` is the only thing gating access to your data — keep the
  Claude connector URL private.
- OAuth tokens and the Garmin Personal API key are Fernet-encrypted at rest.
  Losing `FERNET_KEY` means re-running the setup scripts. Bearer tokens are never
  stored or logged.
- Designed for **single-user** use. There's no multi-tenant auth.
- `.env` and `data/` are gitignored. Don't force-add them.

## License

MIT.
