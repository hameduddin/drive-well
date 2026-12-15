/**
 * Cloudflare Workers Free edge proxy for drivewell.benchwork.ca backed by
 * Google Cloud Run (always-free tier, us-west1).
 *
 * Uses only standard Cloudflare Workers Free features (no Containers, no
 * Durable Objects). Set runtime secrets before deploying:
 *   - CLOUDRUN_ORIGIN           (required: https://<service>-<hash>-uw.a.run.app)
 *   - DRIVEWELL_PROXY_SECRET    (recommended: shared secret sent as X-DriveWell-Proxy-Secret)
 *   - DRIVEWELL_FRAME_ANCESTORS (optional override for CSP frame-ancestors on HTML responses)
 */

import { defineConfig } from "cf/config";
import * as entrypoint from "./src/index.ts" with { type: "cf-worker" };

export default defineConfig({
  worker: {
    name: "drivewell-benchwork",
    entrypoint,
    compatibilityDate: "2026-12-11",
    domains: ["drivewell.benchwork.ca"],
  },
});
