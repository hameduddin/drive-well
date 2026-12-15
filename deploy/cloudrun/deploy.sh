#!/usr/bin/env bash
set -euo pipefail

# Deploy Drive Well to Google Cloud Run (always-free tier, us-west1 Oregon).
#
# Prerequisites:
#   - gcloud CLI installed and authenticated (`gcloud auth login`)
#   - Active GCP project set (`gcloud config set project YOUR_PROJECT_ID`) or
#     passed via GCP_PROJECT_ID / GOOGLE_CLOUD_PROJECT
#   - Docker with `docker buildx` (recommended default: fast local linux/amd64
#     builds pushed directly to Artifact Registry, avoiding Cloud Build default
#     service-account IAM setup; falls back to Cloud Build `--source` if
#     unavailable or if USE_CLOUD_BUILD=1)
#   - Cloud Run and Artifact Registry APIs enabled on the project (plus Cloud
#     Build if using USE_CLOUD_BUILD=1):
#       gcloud services enable run.googleapis.com artifactregistry.googleapis.com cloudbuild.googleapis.com
#
# Optional environment overrides (non-secret):
#   SERVICE_NAME    Cloud Run service name (default: drivewell)
#   REGION          Cloud Run region (default: us-west1, always-free tier)
#   PUBLIC_HOST     Public custom domain fronted by Cloudflare (default: drivewell.benchwork.ca)
#   THEME           Theme stylesheet name under drivewell/static/themes/ (default: benchwork; set "" for default styling)
#   PARENT_URL      Optional host-site back-link URL (default: https://benchwork.ca; set "" to omit)
#   PARENT_NAME     Optional host-site back-link label (default: benchwork.ca; set "" to omit)
#   FRAME_ANCESTORS Optional CSP frame-ancestors policy (default: benchwork.ca + localhost; set "" to omit)
#   AR_REPO         Artifact Registry Docker repository (default: cloud-run-source-deploy)
#   USE_CLOUD_BUILD Set to 1 to force Cloud Build (`--source`) instead of local `docker buildx`
#   GCP_PROJECT_ID  Target GCP project ID (default: active gcloud project)
#
# Optional secrets (attach AFTER deploy; never print or commit real keys):
#   Option A: update env vars directly in Cloud Run
#     gcloud run services update "${SERVICE_NAME}" \
#       --region "${REGION}" \
#       --update-env-vars "DRIVEWELL_ORS_KEY=...,DRIVEWELL_EIA_KEY=...,DRIVEWELL_PROXY_SECRET=..."
#
#   Option B: bind secrets from Google Secret Manager (recommended)
#     gcloud run services update "${SERVICE_NAME}" \
#       --region "${REGION}" \
#       --update-secrets "DRIVEWELL_ORS_KEY=drivewell-ors-key:latest,DRIVEWELL_EIA_KEY=drivewell-eia-key:latest,DRIVEWELL_NEXTGIS_KEY=drivewell-nextgis-key:latest,DRIVEWELL_PROXY_SECRET=drivewell-proxy-secret:latest,TURNSTILE_SECRET=drivewell-turnstile-secret:latest,TURNSTILE_SITEKEY=drivewell-turnstile-sitekey:latest,TURNSTILE_HOSTNAMES=drivewell-turnstile-hostnames:latest"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/../.." && pwd)"

SERVICE_NAME="${SERVICE_NAME:-drivewell}"
REGION="${REGION:-us-west1}"
PUBLIC_HOST="${PUBLIC_HOST:-drivewell.benchwork.ca}"
THEME="${THEME-benchwork}"
PARENT_URL="${PARENT_URL-https://benchwork.ca}"
PARENT_NAME="${PARENT_NAME-benchwork.ca}"
FRAME_ANCESTORS="${FRAME_ANCESTORS-'self' https://benchwork.ca https://www.benchwork.ca http://localhost:* http://127.0.0.1:*}"
AR_REPO="${AR_REPO:-cloud-run-source-deploy}"
USE_CLOUD_BUILD="${USE_CLOUD_BUILD:-0}"

if ! command -v gcloud >/dev/null 2>&1; then
  echo "Error: gcloud CLI is not installed. Install it from https://cloud.google.com/sdk/docs/install" >&2
  exit 1
fi

PROJECT_ID="${GCP_PROJECT_ID:-${GOOGLE_CLOUD_PROJECT:-$(gcloud config get-value project 2>/dev/null || true)}}"
if [[ -z "${PROJECT_ID}" || "${PROJECT_ID}" == "(unset)" ]]; then
  echo "Error: No GCP project configured. Run 'gcloud config set project YOUR_PROJECT_ID' or set GCP_PROJECT_ID." >&2
  exit 1
fi

if [[ ! -f "${REPO_ROOT}/Dockerfile" ]]; then
  echo "Error: Root Dockerfile not found at ${REPO_ROOT}/Dockerfile" >&2
  exit 1
fi

# Use '@' as the gcloud env-var delimiter so spaces and commas in values are preserved verbatim.
NON_SECRET_ENV_VARS="^@^DRIVEWELL_PUBLIC=1@DRIVEWELL_HOST=0.0.0.0@DRIVEWELL_THEME=${THEME}@DRIVEWELL_PARENT_URL=${PARENT_URL}@DRIVEWELL_PARENT_NAME=${PARENT_NAME}@DRIVEWELL_FRAME_ANCESTORS=${FRAME_ANCESTORS}"

echo "Ensuring Artifact Registry repository '${AR_REPO}' exists (${PROJECT_ID}, region ${REGION})..."
gcloud artifacts repositories describe "${AR_REPO}" \
  --project "${PROJECT_ID}" \
  --location "${REGION}" >/dev/null 2>&1 || \
  gcloud artifacts repositories create "${AR_REPO}" \
    --project "${PROJECT_ID}" \
    --repository-format=docker \
    --location="${REGION}"

DEPLOY_ARGS=()
IMAGE=""
if [[ "${USE_CLOUD_BUILD}" != "1" ]] && command -v docker >/dev/null 2>&1 && docker buildx version >/dev/null 2>&1; then
  TAG="$(date +%Y%m%d-%H%M%S)"
  IMAGE="${REGION}-docker.pkg.dev/${PROJECT_ID}/${AR_REPO}/${SERVICE_NAME}:${TAG}"

  echo "Configuring Docker authentication for ${REGION}-docker.pkg.dev..."
  gcloud auth configure-docker "${REGION}-docker.pkg.dev" --quiet

  echo "Building and pushing ${IMAGE} via local docker buildx..."
  docker buildx build \
    --platform linux/amd64 \
    --provenance=false \
    --push \
    -t "${IMAGE}" \
    "${REPO_ROOT}"

  DEPLOY_ARGS=(--image "${IMAGE}")
  echo "Deploying '${SERVICE_NAME}' from ${IMAGE} to Cloud Run (${PROJECT_ID}, region ${REGION})..."
else
  if [[ "${USE_CLOUD_BUILD}" == "1" ]]; then
    echo "USE_CLOUD_BUILD=1 set; falling back to Cloud Build (--source)..."
  else
    echo "docker buildx is unavailable; falling back to Cloud Build (--source)..."
  fi
  DEPLOY_ARGS=(--source "${REPO_ROOT}")
  echo "Deploying '${SERVICE_NAME}' from ${REPO_ROOT} to Cloud Run (${PROJECT_ID}, region ${REGION})..."
fi

gcloud run deploy "${SERVICE_NAME}" \
  --project "${PROJECT_ID}" \
  "${DEPLOY_ARGS[@]}" \
  --region "${REGION}" \
  --allow-unauthenticated \
  --port 8080 \
  --memory 512Mi \
  --cpu 1 \
  --min-instances 0 \
  --max-instances 3 \
  --concurrency 40 \
  --timeout 60 \
  --update-env-vars "${NON_SECRET_ENV_VARS}"

SERVICE_URL="$(gcloud run services describe "${SERVICE_NAME}" \
  --project "${PROJECT_ID}" \
  --region "${REGION}" \
  --format='value(status.url)')"

if [[ -z "${SERVICE_URL}" ]]; then
  echo "Error: Could not read Cloud Run service URL for '${SERVICE_NAME}'." >&2
  exit 1
fi

SERVICE_HOST="${SERVICE_URL#https://}"
SERVICE_HOST="${SERVICE_HOST#http://}"
SERVICE_HOST="${SERVICE_HOST%%/*}"

if [[ -z "${SERVICE_HOST}" ]]; then
  echo "Error: Could not parse hostname from service URL '${SERVICE_URL}'." >&2
  exit 1
fi

ALLOWED_HOSTS=""
add_allowed_host() {
  local host="$1"
  host="${host#https://}"
  host="${host#http://}"
  host="${host%%/*}"
  [[ -z "${host}" ]] && return 0
  if [[ ",${ALLOWED_HOSTS}," != *",${host},"* ]]; then
    ALLOWED_HOSTS="${ALLOWED_HOSTS:+${ALLOWED_HOSTS},}${host}"
  fi
}

add_allowed_host "${PUBLIC_HOST}"
add_allowed_host "${SERVICE_HOST}"

ANNOTATIONS_JSON="$(gcloud run services describe "${SERVICE_NAME}" \
  --project "${PROJECT_ID}" \
  --region "${REGION}" \
  --format='json(metadata.annotations)' 2>/dev/null || true)"

if [[ -n "${ANNOTATIONS_JSON}" ]]; then
  while IFS= read -r extra_url; do
    add_allowed_host "${extra_url}"
  done < <(printf '%s\n' "${ANNOTATIONS_JSON}" | grep -oE 'https?://[a-zA-Z0-9.-]+\.run\.app' || true)
fi

echo "Updating DRIVEWELL_ALLOWED_HOSTS=${ALLOWED_HOSTS}..."

gcloud run services update "${SERVICE_NAME}" \
  --project "${PROJECT_ID}" \
  --region "${REGION}" \
  --update-env-vars "^@^DRIVEWELL_ALLOWED_HOSTS=${ALLOWED_HOSTS}"

cat <<EOF

Cloud Run deploy complete.
  Service URL:             ${SERVICE_URL}
  Image:                   ${IMAGE:-Cloud Build (--source)}
  DRIVEWELL_ALLOWED_HOSTS: ${ALLOWED_HOSTS}

Next steps:
1. Verify the live service (use /api/money on Cloud Run, since Google Frontend reserves /healthz):
     curl -fsS "${SERVICE_URL}/api/money"
   (If DRIVEWELL_PROXY_SECRET is set on Cloud Run, pass -H "X-DriveWell-Proxy-Secret: ..." or verify via https://${PUBLIC_HOST}/api/money.)

2. Attach optional API keys and origin-protection secrets (never commit keys):
   Using --update-env-vars (or --update-secrets with Google Secret Manager):
     gcloud run services update "${SERVICE_NAME}" \\
       --project "${PROJECT_ID}" \\
       --region "${REGION}" \\
       --update-env-vars "DRIVEWELL_ORS_KEY=...,DRIVEWELL_EIA_KEY=...,DRIVEWELL_PROXY_SECRET=..."

   Supported optional secrets:
     - DRIVEWELL_ORS_KEY       (OpenRouteService routing, elevation, geocoding)
     - DRIVEWELL_EIA_KEY       (live weekly US fuel prices)
     - DRIVEWELL_NEXTGIS_KEY   (fuel and charging station lookup)
     - DRIVEWELL_PROXY_SECRET  (shared secret verified against X-DriveWell-Proxy-Secret)
     - TURNSTILE_SECRET        (Cloudflare Turnstile server-side secret)
     - TURNSTILE_SITEKEY       (Cloudflare Turnstile public site key)
     - TURNSTILE_HOSTNAMES     (e.g. ${PUBLIC_HOST})

3. Point the free Cloudflare Worker proxy (deploy/cloudrun/worker/) at this origin:
     CLOUDRUN_ORIGIN=${SERVICE_URL}
   If you set DRIVEWELL_PROXY_SECRET on Cloud Run, set the identical secret on the Worker.
EOF
