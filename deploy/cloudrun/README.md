# Deploying Drive Well for $0/month (Google Cloud Run + Cloudflare Workers Free)

This directory deploys Drive Well to **Google Cloud Run** (always-free tier in `us-west1`, Oregon) behind a **Cloudflare Workers Free** edge proxy on `https://drivewell.benchwork.ca`.

Why this pairing works well at $0/month:
- **Cloud Run (`us-west1`)** includes 2 million requests, 180,000 vCPU-seconds, and 360,000 GiB-seconds per month on the always-free tier, scales to zero when idle (`--min-instances 0`), and caps concurrency/scale (`--max-instances 3 --concurrency 40`).
- **Cloudflare Workers Free** includes 100,000 requests/day with no Containers or Durable Objects required. It serves `drivewell.benchwork.ca` with TLS, edge-caches read-only endpoints (`/api/roadtrips`, `/api/roadtrip`, `/api/demos`, `/api/demo`, `/api/explain`, `/api/presets`, `/favicon.ico`, and `/themes/<name>.css`) in `caches.default` for 1 hour, streams NDJSON responses without buffering, forwards `CF-Connecting-IP` for per-IP rate limiting, and attaches an optional shared origin secret (`X-DriveWell-Proxy-Secret`).

## Prerequisites

1. **Google Cloud CLI (`gcloud`)** authenticated with a GCP project that has billing enabled (required to use Cloud Run; stays within always-free limits under normal traffic), plus **Docker with `docker buildx`** (recommended default for fast local `linux/amd64` builds pushed directly to Artifact Registry without Cloud Build default service-account IAM setup):

   ```sh
   gcloud auth login
   gcloud config set project YOUR_PROJECT_ID
   gcloud services enable run.googleapis.com artifactregistry.googleapis.com cloudbuild.googleapis.com
   ```

2. **Node.js 22.18+** and the **Cloudflare `cf` CLI** authenticated against the Cloudflare account that owns `benchwork.ca`:

   ```sh
   npm install -g cf
   cf auth login
   ```

## Step 1: Deploy the backend to Google Cloud Run (`us-west1`)

From the repository root, run:

```sh
./deploy/cloudrun/deploy.sh
```

To deploy under your own domain or standalone styling without editing the script, override `PUBLIC_HOST`, `THEME` (empty for default styling), `PARENT_URL`, `PARENT_NAME`, or `FRAME_ANCESTORS` in the environment.

The script:
1. Ensures the Artifact Registry Docker repository (`AR_REPO`, default `cloud-run-source-deploy`) exists in `REGION` (`us-west1`).
2. By default, uses local `docker buildx build --platform linux/amd64 --provenance=false --push` to push a timestamped image into Artifact Registry and deploys it with `gcloud run deploy --image` (`us-west1`, `512Mi`, `1` vCPU, `min-instances=0`, `max-instances=3`, `concurrency=40`, `timeout=60`). If `docker buildx` is unavailable or `USE_CLOUD_BUILD=1` is set, it falls back to `gcloud run deploy --source`.
3. Configures the non-secret runtime defaults (`DRIVEWELL_PUBLIC=1`, `DRIVEWELL_HOST=0.0.0.0`, `DRIVEWELL_THEME=benchwork`, `DRIVEWELL_PARENT_URL=https://benchwork.ca`, `DRIVEWELL_PARENT_NAME=benchwork.ca`, and `DRIVEWELL_FRAME_ANCESTORS`).
4. Reads the assigned `status.url` and any project-number `*.run.app` hosts listed in `metadata.annotations`, and sets `DRIVEWELL_ALLOWED_HOSTS` (starting with `drivewell.benchwork.ca`) so Drive Well's strict `Host` and `Origin` checks pass for both Cloud Run URLs and `https://drivewell.benchwork.ca`.

Verify the live service directly on Cloud Run (use `/api/money`, since Google Frontend reserves `/healthz` on Cloud Run):

```sh
curl -fsS "https://<your-service-host>/api/money"
```

## Step 2: Attach API keys and optional origin protection on Cloud Run

Generate a random shared secret if you want Cloud Run to reject direct traffic that bypasses the Cloudflare Worker:

```sh
openssl rand -hex 32
```

Attach your keys via `--update-env-vars` (or bind them from Google Secret Manager with `--update-secrets` so values never appear in shell history):

```sh
gcloud run services update drivewell \
  --region us-west1 \
  --update-env-vars "DRIVEWELL_ORS_KEY=...,DRIVEWELL_EIA_KEY=...,DRIVEWELL_PROXY_SECRET=..."
```

Supported optional secrets:
- `DRIVEWELL_ORS_KEY`: OpenRouteService routing, elevation, and geocoding (recommended for public hosting)
- `DRIVEWELL_EIA_KEY`: live weekly US gasoline, diesel, and electricity prices
- `DRIVEWELL_NEXTGIS_KEY`: fuel and charging station lookup along routes
- `DRIVEWELL_PROXY_SECRET`: shared secret checked against `X-DriveWell-Proxy-Secret` on every request except `/healthz`
- `TURNSTILE_SECRET`, `TURNSTILE_SITEKEY`, `TURNSTILE_HOSTNAMES`: optional Cloudflare Turnstile bot protection (set `TURNSTILE_HOSTNAMES=drivewell.benchwork.ca`)

Never commit real keys or paste them into tracked files.

## Step 3: Deploy the free Cloudflare Worker edge proxy

1. Install dependencies, typecheck, and verify the Workers Free bundle:

   ```sh
   cd deploy/cloudrun/worker
   npm install
   npm run typecheck
   npx cf build
   ```

2. Upload the Worker secrets (never commit real values; see `deploy/cloudrun/worker/.env.example`):

   ```sh
   npx wrangler secret put CLOUDRUN_ORIGIN --name drivewell-benchwork
   npx wrangler secret put DRIVEWELL_PROXY_SECRET --name drivewell-benchwork
   ```

   Set `CLOUDRUN_ORIGIN` to the exact `https://<your-service-host>` printed by `deploy.sh`. Set `DRIVEWELL_PROXY_SECRET` to the same secret configured on Cloud Run (omit if you did not set it on Cloud Run).

3. Deploy the Worker and bind `drivewell.benchwork.ca`:

   ```sh
   npm run deploy
   ```

   `cloudflare.config.ts` declares `domains: ["drivewell.benchwork.ca"]`, so `cf deploy` attaches the custom domain and TLS certificate automatically when `benchwork.ca` is in the same Cloudflare account.

4. Verify end-to-end (use `/api/money` rather than `/healthz`, since Google Frontend intercepts `/healthz` on Cloud Run):

   ```sh
   curl -fsS "https://drivewell.benchwork.ca/api/money"
   ```

   You should see a JSON payload listing supported currencies, countries, and app configuration.

## Notes on cost and billing alerts

- Cloud Run `us-west1` is a Tier 1 always-free region. Keep `--min-instances 0` and `--max-instances 3` so idle usage costs $0.
- Set a GCP budget alert (for example, $1 and $5/month) in Google Cloud Billing to catch unexpected traffic spikes early.
- Note that Cloud Build and Artifact Registry have separate free quotas; clean up old container images periodically if you deploy frequently.
