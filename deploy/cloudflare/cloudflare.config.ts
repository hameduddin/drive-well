/**
 * Cloudflare Worker + Cloudflare Containers configuration for drivewell.benchwork.ca.
 *
 * Custom domain:
 *   `drivewell.benchwork.ca` is declared in `worker.domains` below so `cf`
 *   attaches it automatically on deploy (requires the `benchwork.ca` zone in
 *   the target Cloudflare account).
 *
 * Runtime secrets (set once per deployment; never commit real keys):
 *   - DRIVEWELL_ORS_KEY      (recommended: OpenRouteService routing, elevation, geocoding)
 *   - DRIVEWELL_EIA_KEY      (recommended: live weekly US fuel prices)
 *   - DRIVEWELL_NEXTGIS_KEY  (optional: fuel and charging station lookup)
 *   - TURNSTILE_SECRET       (optional: Cloudflare Turnstile server-side secret)
 *   - TURNSTILE_SITEKEY      (optional: Cloudflare Turnstile public site key)
 *   - TURNSTILE_HOSTNAMES    (optional: comma-separated hostnames, e.g. drivewell.benchwork.ca)
 *   - DRIVEWELL_ALLOWED_HOSTS (optional override; defaults to drivewell.benchwork.ca)
 *
 * Upload secrets via the Cloudflare CLI (`cf` / dashboard Secrets UI), then run:
 *   npm run deploy
 */

import { defineConfig, defineContainer, exports } from "cf/config";
import * as entrypoint from "./src/index.ts" with { type: "cf-worker" };

const drivewellContainer = defineContainer({
  name: "drivewell-app",
  image: { dockerfile: "../../Dockerfile" },
  maxInstances: 4,
});

export default defineConfig({
  worker: {
    name: "drivewell-benchwork",
    entrypoint,
    compatibilityDate: "2026-12-11",
    domains: ["drivewell.benchwork.ca"],
    exports: {
      DriveWellContainer: exports.durableObject({
        storage: "sqlite",
        container: drivewellContainer,
      }),
    },
  },
  containers: [drivewellContainer],
});
