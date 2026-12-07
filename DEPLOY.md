# Deploying to Fly.io

Run the setup scripts locally first (see README): Strava, the Garmin Personal API
key, the unofficial Garmin session, and Oura. Credentials are stored Fernet-encrypted
in `data/mcp.db`, then moved to the server **one key at a time** with
`scripts/token_transfer.py` (section 5). The same `FERNET_KEY` must be set locally and
on Fly.

## 1. Create the app

```bash
cd ~/code/garmin-strava-mcp
fly launch --copy-config --no-deploy --name garmin-strava-mcp
```

If the name is taken, pick something unique (e.g. `zm-garmin-mcp`) and update
`app = "..."` in `fly.toml` to match.

## 2. Create the persistent volume

```bash
fly volumes create mcp_data --region ewr --size 1 --yes
```

## 3. Set server secrets

Values from your local `.env`:

```bash
# Use `cut -d= -f2-` (NOT -f2) so base64 values with trailing '=' survive.
# FERNET_KEY in particular ends in '=' and will be silently truncated otherwise.
fly secrets set \
  SERVER_TOKEN="$(grep ^SERVER_TOKEN .env | cut -d= -f2-)" \
  FERNET_KEY="$(grep ^FERNET_KEY .env | cut -d= -f2-)" \
  STRAVA_CLIENT_ID="$(grep ^STRAVA_CLIENT_ID .env | cut -d= -f2-)" \
  STRAVA_CLIENT_SECRET="$(grep ^STRAVA_CLIENT_SECRET .env | cut -d= -f2-)" \
  OURA_CLIENT_ID="$(grep ^OURA_CLIENT_ID .env | cut -d= -f2-)" \
  OURA_CLIENT_SECRET="$(grep ^OURA_CLIENT_SECRET .env | cut -d= -f2-)" \
  LOCAL_TIMEZONE="America/New_York"
```

`LOCAL_TIMEZONE` decides which calendar day "today" is (Fly runs in UTC). No Garmin
password or key goes into Fly secrets: the Personal API key and the session tokens
live encrypted in the database on the volume.

**Run exactly one machine.** Oura refresh tokens are single-use; a second machine
would hold its own copy and one copy would be invalidated on the next refresh. The
deploy workflow fails if `flyctl machines list` shows anything other than one.

## 4. Deploy from GitHub

The existing production app deploys from this repository's `main` branch through
[GitHub Actions](https://github.com/zackmarkman/garmin-strava-mcp/actions/workflows/deploy.yml).
Every push runs lint and regression tests using Python 3.12 and the frozen dependency
lockfile. Deployment proceeds only after those checks pass. The deployed image is
labelled with the GitHub commit SHA. The workflow then checks public health and
verifies that unauthenticated MCP requests are rejected.

The workflow uses the repository's `FLY_API_TOKEN` Actions secret, scoped to this
Fly app. Its initial one-year expiry is October 20, 2027; renew the token and update
the secret before then. No Garmin/Strava tokens or database are stored in GitHub.
Fly's existing secrets and `/data` volume survive code deployments.

For a new deployment, configure the app and volume above, then create an app-scoped
Fly deploy token and save it as `FLY_API_TOKEN` in the repository's Actions secrets.
Keep its value out of terminal output and chat. Push to `main`, or choose **Run
workflow** on `main` in GitHub Actions. Deployments are serialized.

Manual `fly deploy` remains an emergency fallback; normal production releases come
from GitHub. Do not upload or replace the database during routine code releases.

## 5. Push credentials to the server

Move each credential individually. Never upload the whole `mcp.db` once Oura is
connected: the server rotates Oura's single-use refresh token itself, and an
uploaded copy would replace the live token with a dead one.

```bash
fly machine start                                  # it auto-stops when idle
for key in strava garmin_personal garmin oura; do
  blob=$(uv run python scripts/token_transfer.py export $key)
  fly ssh console -C "python scripts/token_transfer.py import $key $blob"
done
fly machine restart                                # reloads the unofficial Garmin session
```

The blob is Fernet ciphertext (useless without `FERNET_KEY`), but keep it out of
chat and screenshots anyway. After pushing Oura, don't run the server locally with
Oura tools: whichever side refreshes first invalidates the other's copy.

## 6. Verify

```bash
# Public health check — no token required
curl https://garmin-strava-mcp.fly.dev/health

# Token-gated — should 401 without, 406 (Not Acceptable, correct for MCP) with
curl -i https://garmin-strava-mcp.fly.dev/mcp
curl -i "https://garmin-strava-mcp.fly.dev/mcp?token=$(grep ^SERVER_TOKEN .env | cut -d= -f2-)"
```

## 7. Add to Claude

1. Open Claude (app, web, or desktop) → Settings → Connectors → Add custom.
2. URL: `https://garmin-strava-mcp.fly.dev/mcp?token=YOUR_SERVER_TOKEN`
3. Name it "Garmin_MCP".
4. Tool permissions → "Always allow".
5. Try: *"How's my training load this week?"*

## Renewing credentials

`get_server_status` reports each credential and adds a `warning` before trouble.

| Credential | Lifetime | Renew |
|---|---|---|
| Garmin Personal API key | 30, 90, 180 or 365 days (your choice). Garmin emails a week before; the server warns from 14 days out. | Garmin Connect web → Settings → Personal API → create a new key. Then `uv run python scripts/setup_garmin_personal_api.py --days 365` and push `garmin_personal`. |
| Unofficial Garmin session (readiness, training status/load, race predictor, recovery time only) | ~90 days hard expiry; warning from day 75. | `uv run python scripts/setup_garmin_auth.py` (ticket paste), push `garmin`, then `fly machine restart`. |
| Oura OAuth | Refreshes itself; a used refresh token dies. Breaks only if access is revoked or the membership lapses (403). | `uv run python scripts/setup_oura_auth.py`, push `oura`. |
| Strava OAuth | Refreshes itself indefinitely. | `uv run python scripts/setup_strava_auth.py`, push `strava`. |
| Fly deploy token (GitHub secret `FLY_API_TOKEN`) | Expires October 20, 2027. | Create a new app-scoped deploy token and update the Actions secret. |

Pushing a key (section 5) is the whole procedure; no database swap is needed:

```bash
fly machine start
blob=$(uv run python scripts/token_transfer.py export garmin_personal)
fly ssh console -C "python scripts/token_transfer.py import garmin_personal $blob"
```

If the unofficial Garmin login breaks, only its four tools fail (and the Garmin half of recovery_snapshot) (each with
"Garmin session expired"); everything on the Personal API, Oura and Strava keeps
working.
