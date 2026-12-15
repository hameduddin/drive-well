# Self-Hosting and Public Deployment

Drive Well runs with zero API keys on your own computer, and can also be deployed publicly using Google Cloud Run (always-free tier) + a free Cloudflare Worker, Cloudflare Containers, or Docker.

## 1. Running locally (zero API keys required)

Drive Well uses Python 3.10+ with only the Python standard library (Python 3.11+ is needed to read TOML trip files). No packages need to be installed.

**Web app** (run from the repository root):

```sh
python3 -m drivewell serve
```

This opens `http://127.0.0.1:8000`. Use `--port 8001 --no-open` to pick another port or skip opening a browser tab. Because `serve` reads `index.html` once at startup, stop and restart `serve` after editing the page.

**Command line:**

```sh
python3 -m drivewell "Boston, MA" "New York, NY" --car "2020 Honda Civic 4Dr"
python3 -m drivewell compare Berlin Paris --car "2018 Skoda Octavia" --car "2024 Tesla Model 3"
python3 -m drivewell trips --region europe --theme mountain
python3 -m drivewell demo us-ev --snapshot
python3 -m drivewell explore speed --vehicle ev --speed 120
python3 -m drivewell check
```

**MCP server (stdio):**

```sh
python3 -m drivewell mcp
```

To configure it in any MCP-compatible client using standard JSON stdio configuration:

```json
{
  "mcpServers": {
    "drivewell": {
      "command": "python3",
      "args": ["-m", "drivewell", "mcp"]
    }
  }
}
```

By default, local runs use shared community OpenStreetMap services (Nominatim, Photon, Valhalla on FOSSGIS, OSRM, Overpass via `private.coffee`), Open-Meteo for weather, and Frankfurter for exchange rates. Those shared OSM servers are intended for personal use on your own computer. For a public website or multi-user deployment, configure `DRIVEWELL_ORS_KEY` or run your own map servers.

## 2. Optional API keys and regional data

Drive Well reads keys from environment variables, `~/.config/drivewell/env` (`KEY=value` lines), or the macOS Keychain. Keys are never written to trip files, logs, cache keys, or URLs. Run `python3 -m drivewell check` to verify active services and keys without printing any secret values.

### Recommended keys for self-hosting and public deployments

| Variable | Purpose | Free tier and signup |
|---|---|---|
| `DRIVEWELL_ORS_KEY` | Routing, elevation, and Pelias geocoding/autocomplete via OpenRouteService (HeiGIT) | Free account at [account.heigit.org](https://account.heigit.org/): 2,000 directions/day, 3,000 geocodes/day, 2,000 elevations/day. Commercial use is allowed, and Drive Well shows OpenRouteService + OpenStreetMap attribution automatically. Elevation is fetched inside the GeoJSON directions response, avoiding extra elevation calls. |
| `DRIVEWELL_EIA_KEY` (or `EIA_API_KEY`) | Live weekly US gasoline, diesel, and residential electricity prices via US EIA API v2 | Free key at [eia.gov/opendata/register.php](https://www.eia.gov/opendata/register.php). Replaces EIA's rate-limited `DEMO_KEY`. Local macOS Keychain item: `api-key.EIA`. |
| `DRIVEWELL_NEXTGIS_KEY` (or `NEXTGIS_OVERPASS_KEY`) | Fuel and charging station lookup along routes via NextGIS Overpass | Optional. Reduces timeouts from overloaded public Overpass servers. Local macOS Keychain item: `api-key.nextGISoverpass`. |

When `DRIVEWELL_ORS_KEY` is set, Drive Well automatically routes, fetches elevation, and geocodes through OpenRouteService instead of the shared volunteer OSM servers (you can also select it explicitly with `--router ors`).

If you run your own OpenStreetMap services instead of OpenRouteService, point Drive Well at them with `DRIVEWELL_VALHALLA_URL`, `DRIVEWELL_OSRM_URL`, `DRIVEWELL_NOMINATIM_URL`, `DRIVEWELL_PHOTON_URL` (or `off`), `DRIVEWELL_OVERPASS_URL`, `DRIVEWELL_TILE_URL`, and `DRIVEWELL_TILE_CREDIT`.

### Data omitted in public mode (`DRIVEWELL_PUBLIC=1`) and filling regional gaps

Setting `DRIVEWELL_PUBLIC=1` enables public-deployment compliance and hardening:

- **Australian fuel prices outside Western Australia:** Built-in static fuel averages for NSW, VIC, QLD, SA, TAS, NT, and ACT in `drivewell/data/default_prices.json` come from Australian Institute of Petroleum (AIP) weekly reports, which carry no reuse licence. In `DRIVEWELL_PUBLIC=1` mode, Drive Well omits those static AIP figures automatically while keeping live official Western Australia FuelWatch prices active.
- **How to fill regional price gaps:**
  - **In the web UI or CLI:** When a trip crosses a state or country without an automatic feed, the web page highlights and scrolls straight to the price field so visitors can enter a local figure. On the CLI, pass `--price` or `--price-for` (for example, `--price-for "AU-NSW=1.89 AUD/L"` or `--price-for "MA=13.5 MAD/L"`).
  - **Regional Australian APIs for self-hosters:** Operators running an Australian-focused deployment can sign up for free official state fuel feeds, including NSW and Tasmania FuelCheck (`api.nsw.gov.au`), Queensland Fuel Price Reporting (`data.qld.gov.au`), and Victoria's fuel price reporting data, or supply updated local prices via config/overrides.
- **Open-Meteo commercial note:** Live route weather forecasts and ERA5 historical climate lookups use Open-Meteo (CC BY 4.0). Open-Meteo's free tier is for **non-commercial use only**. If you operate a commercial hosted deployment, review Open-Meteo's commercial API plans or turn off live weather lookups where required.

### Public-mode and server hardening settings

Setting `DRIVEWELL_PUBLIC=1` turns on:

- **Per-IP rate limiting:** Sliding-window limits protect `/api/estimate`, `/api/compare`, `/api/optimize`, `/api/import`, `/api/commute`, `/api/suggest`, `/api/search`, and `/api/reverse`, honoring `CF-Connecting-IP` behind Cloudflare.
- **ORS-only routing when keyed:** When `DRIVEWELL_ORS_KEY` is set, public mode routes exclusively through OpenRouteService without falling back to volunteer Valhalla/OSRM servers.
- **Larger Explore cache & public status:** Increases the in-memory Explore trip-basis cache from 16 to 128 entries and reports `"public": true` on `/api/money` and `/healthz`.

Independently of `DRIVEWELL_PUBLIC`, `drivewell serve` always provides:

- **Host and Origin protection:** Set `DRIVEWELL_ALLOWED_HOSTS` to a comma-separated list of public hostnames (for example, `drivewell.example.com`). Requests with foreign `Host` or `Origin` headers are rejected with `403`.
- **Optional Cloudflare Turnstile:** Set `TURNSTILE_SECRET`, `TURNSTILE_SITEKEY`, and `TURNSTILE_HOSTNAMES` (for example, `drivewell.example.com`) to enable fail-closed Turnstile verification on estimation, comparison, optimization, and import requests. Leave them unset for local or private deployments.
- **Optional origin-protection secret:** Set `DRIVEWELL_PROXY_SECRET` on the backend when running behind a reverse proxy or Cloudflare Worker so every request except `/healthz` must present a matching `X-DriveWell-Proxy-Secret` header. Leave it unset for local or direct access.
- **Container endpoints:** `GET /healthz` returns JSON health status (`200`), and `GET /favicon.ico` returns `204 No Content`. Bind address and port can be configured with `DRIVEWELL_HOST` (default `127.0.0.1`) and `DRIVEWELL_PORT` (or `PORT`, default `8000`).

## 3. Option 1 ($0/month): Google Cloud Run (`us-west1`) + Cloudflare Workers Free

The `deploy/cloudrun/` directory pairs **Google Cloud Run** (always-free Tier 1 region `us-west1`, Oregon) with a **Cloudflare Workers Free** edge proxy (no Containers or Durable Objects required) at $0/month within always-free quotas. By default it targets the live demo domain `drivewell.benchwork.ca`; override `PUBLIC_HOST` (and `THEME=""` for default standalone styling) to deploy under your own domain. See [deploy/cloudrun/README.md](../deploy/cloudrun/README.md) for the full guide.

1. **Deploy the backend to Cloud Run (`us-west1`):**

   Enable `run.googleapis.com`, `cloudbuild.googleapis.com`, and `artifactregistry.googleapis.com` in your GCP project, then run from the repository root:

   ```sh
   ./deploy/cloudrun/deploy.sh
   ```

   To customize for your own domain and default styling, pass overrides such as `PUBLIC_HOST=drivewell.example.com THEME="" PARENT_URL="" PARENT_NAME="" FRAME_ANCESTORS="" ./deploy/cloudrun/deploy.sh`.

   This builds the root `Dockerfile` with `--min-instances 0 --max-instances 3 --concurrency 40 --memory 512Mi --cpu 1 --timeout 60`, sets the non-secret runtime defaults (`DRIVEWELL_PUBLIC=1`, theme, parent links, and `DRIVEWELL_FRAME_ANCESTORS`), reads the assigned `*.run.app` URL plus any project-number `*.run.app` hosts from `metadata.annotations`, and updates `DRIVEWELL_ALLOWED_HOSTS` accordingly.

2. **Attach optional secrets on Cloud Run (never commit keys):**

   ```sh
   gcloud run services update drivewell \
     --region us-west1 \
     --update-env-vars "DRIVEWELL_ORS_KEY=...,DRIVEWELL_EIA_KEY=...,DRIVEWELL_PROXY_SECRET=..."
   ```

   You can also bind secrets from Google Secret Manager via `--update-secrets` (supports `DRIVEWELL_ORS_KEY`, `DRIVEWELL_EIA_KEY`, `DRIVEWELL_NEXTGIS_KEY`, `DRIVEWELL_PROXY_SECRET`, `TURNSTILE_SECRET`, `TURNSTILE_SITEKEY`, and `TURNSTILE_HOSTNAMES`).

3. **Deploy the free Cloudflare Worker edge proxy:**

   Update `worker.name` and `worker.domains` in `deploy/cloudrun/worker/cloudflare.config.ts` if deploying to your own domain, then run:

   ```sh
   cd deploy/cloudrun/worker
   npm install
   npm run typecheck
   npx cf build
   npx wrangler secret put CLOUDRUN_ORIGIN --name drivewell-benchwork
   npx wrangler secret put DRIVEWELL_PROXY_SECRET --name drivewell-benchwork
   npm run deploy
   ```

   *(Secrets can be uploaded via `npx wrangler secret put`, `cf`, or the Cloudflare Dashboard Secrets UI.)* Set `CLOUDRUN_ORIGIN` to the `https://<service-host>` URL printed by `deploy.sh`, and set `DRIVEWELL_PROXY_SECRET` to match Cloud Run. The Worker edge-caches read-only GET endpoints (`/api/roadtrips`, `/api/roadtrip`, `/api/demos`, `/api/demo`, `/api/explain`, `/api/presets`, `/favicon.ico`, and `/themes/<name>.css`) in `caches.default`, streams dynamic responses (including NDJSON on `/api/estimate`) without buffering, forwards `CF-Connecting-IP` for rate limiting, and binds the custom domain automatically via `worker.domains`.

4. **Verify end-to-end** (use `/api/money`, since Google Frontend intercepts `/healthz` on Cloud Run):

   ```sh
   curl -fsS "https://drivewell.benchwork.ca/api/money"
   ```

## 4. Option 2 ($5/month): Cloudflare Worker + Cloudflare Containers

The `deploy/cloudflare/` directory packages Drive Well as a Cloudflare Worker (configured for `drivewell-benchwork` by default; edit `worker.name` and `worker.domains` in `deploy/cloudflare/cloudflare.config.ts` for your own domain) backed by a Cloudflare Container built from the root `Dockerfile`.

- Read-only endpoints (`/api/roadtrips`, `/api/roadtrip`, `/api/demos`, `/api/demo`, `/api/explain`, `/api/presets`, `/favicon.ico`, and `/themes/<name>.css`) are cached at the Cloudflare edge (`caches.default`), so browsing the 1,100+ road trips, cycling rides, offline demos, and glossary serves straight from cache without waking the container.
- Dynamic requests (`/`, `/api/estimate`, `/api/compare`, `/api/explore`, `/api/commute`, `/api/optimize`, `/api/import`, `/api/export`, `/api/suggest`, `/api/search`, `/api/reverse`, `/api/cars`, `/api/years`, `/api/makes`, `/api/models`, `/api/options`, `/api/money`, `/api/countries`, `/api/fuels`, `/api/map`, `/api/sources`, `/healthz`) route to a warm container running Python 3.12 (stdlib only, non-root user) on port `8080`.

### Prerequisites

- **Node.js 22.18+**
- **Docker** (running locally to build and push the container image)
- **Cloudflare Workers Paid plan** ($5/month, required for Cloudflare Containers)
- **Cloudflare `cf` CLI:**

```sh
npm install -g cf
cf auth login
```

### Step-by-step deployment

1. **Install Worker dependencies and verify types:**

   ```sh
   cd deploy/cloudflare
   npm install
   npm run typecheck
   ```

2. **Set runtime secrets (never commit keys to git):**

   Check `deploy/cloudflare/.env.example` for the full list of supported variables. Upload secrets to your Worker via `npx wrangler secret put`, `cf`, or the Cloudflare Dashboard Secrets UI (substitute your Worker name if you changed `worker.name` in `cloudflare.config.ts`):

   ```sh
   npx wrangler secret put DRIVEWELL_ORS_KEY --name drivewell-benchwork
   npx wrangler secret put DRIVEWELL_EIA_KEY --name drivewell-benchwork
   ```

   Optional secrets:

   ```sh
   npx wrangler secret put DRIVEWELL_NEXTGIS_KEY --name drivewell-benchwork
   npx wrangler secret put TURNSTILE_SECRET --name drivewell-benchwork
   npx wrangler secret put TURNSTILE_SITEKEY --name drivewell-benchwork
   npx wrangler secret put TURNSTILE_HOSTNAMES --name drivewell-benchwork
   ```

   Set `TURNSTILE_HOSTNAMES` to your public hostname if you enable Turnstile. `DRIVEWELL_ALLOWED_HOSTS` defaults to `drivewell.benchwork.ca` in `deploy/cloudflare/src/index.ts` (override via Worker secret/variable for custom domains).

3. **Deploy the Worker and container:**

   ```sh
   cf deploy
   ```

   `deploy/cloudflare/cloudflare.config.ts` declares `worker.domains`, so `cf deploy` attaches the custom domain and TLS certificate automatically when the zone is in the same Cloudflare account (or you can attach a custom domain manually under **Workers & Pages** -> **Settings** -> **Domains & Routes**). Wait for the container image push and rollout to finish, then verify `GET /healthz` returns `{"ok": true, "provider": "ors", "public": true}`.

## 5. Alternative: Running anywhere with Docker

You can run the root `Dockerfile` directly on any Docker host, VPS, Fly.io, Railway, or Render without Cloudflare:

```sh
docker build -t drivewell .
docker run -d --name drivewell -p 8080:8080 \
  -e DRIVEWELL_PUBLIC=1 \
  -e DRIVEWELL_ALLOWED_HOSTS=drivewell.example.com \
  -e DRIVEWELL_ORS_KEY=your-ors-key \
  -e DRIVEWELL_EIA_KEY=your-eia-key \
  drivewell
```

Replace `drivewell.example.com` with your own domain (or a comma-separated list of allowed hosts), terminate HTTPS in your reverse proxy (Caddy, Nginx, Traefik, or Cloudflare Tunnel) while forwarding the original `Host` header, and point container health checks to `GET /healthz`.

## 6. Themes and host site integration

By default, standalone Drive Well renders its built-in light/dark stylesheet with zero external font links, no host back-link, and no theme toggle button. When hosting Drive Well as part of a larger website (such as `drivewell.benchwork.ca`), you can layer a theme stylesheet and optional header back-link without modifying `index.html`.

### Previewing a theme locally

Start the local server (`python3 -m drivewell serve`) and append `?theme=<name>` to the URL:

- `http://127.0.0.1:8000/?theme=benchwork` previews the Benchwork visual theme (`drivewell/static/themes/benchwork.css`) and enables the header light/dark toggle (`localStorage` key `drivewell-theme`).
- `http://127.0.0.1:8000/?theme=default` or `?theme=none` forces the unstyled standalone Drive Well look even when `DRIVEWELL_THEME` is configured in the environment.

### Environment variables

| Variable | Purpose |
|---|---|
| `DRIVEWELL_THEME` | Default theme adapter name (lowercase letters, digits, and hyphens matching `^[a-z0-9-]+$`). Must correspond to `drivewell/static/themes/<name>.css`. Leave empty for standalone Drive Well. |
| `DRIVEWELL_PARENT_URL` | Optional `http://` or `https://` URL for a subtle header back-link to the host site (for example, `https://benchwork.ca`). Non-HTTP(S) schemes are ignored. |
| `DRIVEWELL_PARENT_NAME` | Optional label for the back-link (defaults to the parsed hostname of `DRIVEWELL_PARENT_URL`, such as `benchwork.ca`). |
| `DRIVEWELL_FRAME_ANCESTORS` | Optional space- or comma-separated list of validated CSP `frame-ancestors` tokens (`'self'`, `'none'`, or `http(s)://host[:port|*]`) sent as `Content-Security-Policy: frame-ancestors ...` on `GET /`. Unset locally. |

The Cloudflare Worker in `deploy/cloudflare/src/index.ts` forwards these variables with defaults `benchwork`, `https://benchwork.ca`, `benchwork.ca`, and `'self' https://benchwork.ca https://www.benchwork.ca http://localhost:* http://127.0.0.1:*` (and mirrors the `Content-Security-Policy: frame-ancestors` header on HTML responses at the edge).

### Embedded banner-fit mode and Benchwork Astro drop-in

To embed Drive Well inside a parent page (such as `benchwork.ca/tools/drivewell`) under a site banner while letting visitors expand to full screen with one click, load the iframe with:

```text
/?theme=benchwork&embed=1&color=light
```

or `?color=dark`:

- `embed=1` sets `data-embed="1"` on `<html>` before first paint, hides the duplicate header back-link and theme toggle, removes the redundant 2px top accent bar in `benchwork.css`, and keeps the header **Full screen** toggle visible.
- `color=light` or `color=dark` sets `data-theme` before first paint (overriding `localStorage`) so light and dark modes match the host site with zero flash.
- An origin-checked `postMessage` bridge keeps the iframe and host page in sync (`drivewell:ready`, `drivewell:theme`, `drivewell:fullscreen`, `drivewell:fullscreen-toggle`, and `drivewell:fullscreen-set` on `Escape`).
- Ready-to-copy Astro integration files live in `deploy/benchwork/` (`drivewell.astro`, `drivewell.md`, and `README.md`).

### Adding a custom theme stylesheet

1. Create `drivewell/static/themes/<name>.css` using a lowercase `[a-z0-9-]+` filename (served at `GET /themes/<name>.css` with `Cache-Control: public, max-age=3600`).
2. Override Drive Well's CSS custom properties (`:root`, `@media (prefers-color-scheme: dark)` for `:root:not([data-theme="light"])`, and `:root[data-theme="light"]` / `:root[data-theme="dark"]`) and optional header hooks (`.parent-link`, `.theme-toggle`, `.theme-icon-sun`, `.theme-icon-moon`).
3. Set `DRIVEWELL_THEME=<name>` or preview with `/?theme=<name>`.
