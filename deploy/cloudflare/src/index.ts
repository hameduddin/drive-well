import { Container, getContainer } from "@cloudflare/containers";

export interface Env {
  DriveWellContainer: DurableObjectNamespace<DriveWellContainer>;
  DRIVEWELL_ALLOWED_HOSTS?: string;
  DRIVEWELL_THEME?: string;
  DRIVEWELL_PARENT_URL?: string;
  DRIVEWELL_PARENT_NAME?: string;
  DRIVEWELL_FRAME_ANCESTORS?: string;
  DRIVEWELL_ORS_KEY?: string;
  DRIVEWELL_EIA_KEY?: string;
  EIA_API_KEY?: string;
  DRIVEWELL_NEXTGIS_KEY?: string;
  NEXTGIS_OVERPASS_KEY?: string;
  TURNSTILE_SECRET?: string;
  TURNSTILE_SITEKEY?: string;
  TURNSTILE_HOSTNAMES?: string;
}

const DEFAULT_ALLOWED_HOSTS = "drivewell.benchwork.ca";
const DEFAULT_THEME = "benchwork";
const DEFAULT_PARENT_URL = "https://benchwork.ca";
const DEFAULT_PARENT_NAME = "benchwork.ca";
const DEFAULT_FRAME_ANCESTORS =
  "'self' https://benchwork.ca https://www.benchwork.ca http://localhost:* http://127.0.0.1:*";
const PRIMARY_CONTAINER_ID = "primary";
const CACHE_CONTROL_PUBLIC = "public, max-age=3600";
const THEME_CSS_RE = /^\/themes\/[a-z0-9-]+\.css$/;
const FRAME_ORIGIN_RE = /^https?:\/\/([a-zA-Z0-9.-]+)(?::(\d+|\*))?$/;

function sanitizeFrameAncestors(raw: string | undefined): string {
  const text = (raw ?? "").trim();
  if (!text) return "";
  const out: string[] = [];
  for (const tok of text.split(/[\s,]+/)) {
    if (!tok) continue;
    if (tok === "'self'" || tok === "'none'") {
      if (!out.includes(tok)) out.push(tok);
      continue;
    }
    const m = FRAME_ORIGIN_RE.exec(tok);
    if (!m) continue;
    const host = m[1];
    const port = m[2];
    if (host.startsWith(".") || host.startsWith("-") || host.endsWith(".") || host.endsWith("-") || host.includes("..")) {
      continue;
    }
    if (port && port !== "*") {
      const p = Number(port);
      if (!Number.isInteger(p) || p < 1 || p > 65535) continue;
    }
    if (!out.includes(tok)) out.push(tok);
  }
  return out.join(" ");
}

/**
 * Static and read-only GET endpoints served from Cloudflare's edge cache
 * so browsing road trips, demos, concept explanations, presets, and theme CSS
 * wakes 0 containers.
 */
const CACHEABLE_GET_PATHS = new Set<string>([
  "/api/roadtrips",
  "/api/roadtrip",
  "/api/demos",
  "/api/demo",
  "/api/explain",
  "/api/presets",
  "/favicon.ico",
]);

const SECURITY_HEADERS: ReadonlyArray<readonly [string, string]> = [
  ["X-Content-Type-Options", "nosniff"],
  ["Referrer-Policy", "strict-origin-when-cross-origin"],
  ["Permissions-Policy", "geolocation=(), camera=(), microphone=()"],
];

function buildContainerEnv(env: Env): Record<string, string> {
  const allowedHosts = env.DRIVEWELL_ALLOWED_HOSTS?.trim() || DEFAULT_ALLOWED_HOSTS;
  const vars: Record<string, string> = {
    DRIVEWELL_HOST: "0.0.0.0",
    DRIVEWELL_PORT: "8080",
    DRIVEWELL_PUBLIC: "1",
    DRIVEWELL_ALLOWED_HOSTS: allowedHosts,
    DRIVEWELL_THEME: env.DRIVEWELL_THEME ?? DEFAULT_THEME,
    DRIVEWELL_PARENT_URL: env.DRIVEWELL_PARENT_URL ?? DEFAULT_PARENT_URL,
    DRIVEWELL_PARENT_NAME: env.DRIVEWELL_PARENT_NAME ?? DEFAULT_PARENT_NAME,
  };

  const frameAncestors = sanitizeFrameAncestors(
    env.DRIVEWELL_FRAME_ANCESTORS ?? DEFAULT_FRAME_ANCESTORS,
  );
  if (frameAncestors) {
    vars.DRIVEWELL_FRAME_ANCESTORS = frameAncestors;
  }

  const setIfPresent = (key: string, value: string | undefined): void => {
    const trimmed = value?.trim();
    if (trimmed) {
      vars[key] = trimmed;
    }
  };

  setIfPresent("DRIVEWELL_ORS_KEY", env.DRIVEWELL_ORS_KEY);

  // Forward EIA and NextGIS keys under both DRIVEWELL_* and native env names.
  const eiaKey = env.DRIVEWELL_EIA_KEY?.trim() || env.EIA_API_KEY?.trim();
  setIfPresent("DRIVEWELL_EIA_KEY", eiaKey);
  setIfPresent("EIA_API_KEY", eiaKey);

  const nextgisKey = env.DRIVEWELL_NEXTGIS_KEY?.trim() || env.NEXTGIS_OVERPASS_KEY?.trim();
  setIfPresent("DRIVEWELL_NEXTGIS_KEY", nextgisKey);
  setIfPresent("NEXTGIS_OVERPASS_KEY", nextgisKey);

  setIfPresent("TURNSTILE_SECRET", env.TURNSTILE_SECRET);
  setIfPresent("TURNSTILE_SITEKEY", env.TURNSTILE_SITEKEY);
  setIfPresent("TURNSTILE_HOSTNAMES", env.TURNSTILE_HOSTNAMES);

  return vars;
}

function withSecurityHeaders(
  response: Response,
  cacheControl?: string,
  frameAncestors?: string,
): Response {
  const headers = new Headers(response.headers);
  for (const [name, value] of SECURITY_HEADERS) {
    headers.set(name, value);
  }
  const contentType = headers.get("Content-Type") || "";
  if (frameAncestors && contentType.toLowerCase().startsWith("text/html")) {
    headers.set("Content-Security-Policy", `frame-ancestors ${frameAncestors}`);
  }
  if (cacheControl) {
    headers.set("Cache-Control", cacheControl);
  }
  const body = response.status === 204 || response.status === 304 ? null : response.body;
  return new Response(body, {
    status: response.status,
    statusText: response.statusText,
    headers,
  });
}

export class DriveWellContainer extends Container<Env> {
  defaultPort = 8080;
  sleepAfter = "10m";
  enableInternet = true;

  constructor(ctx: ConstructorParameters<typeof Container<Env>>[0], env: Env) {
    super(ctx, env);
    this.envVars = buildContainerEnv(env);
  }
}

export default {
  async fetch(request: Request, env: Env, ctx: ExecutionContext): Promise<Response> {
    const url = new URL(request.url);
    const isCacheableGet =
      request.method === "GET" &&
      (CACHEABLE_GET_PATHS.has(url.pathname) || THEME_CSS_RE.test(url.pathname));

    if (isCacheableGet) {
      const cache = caches.default;
      const cacheKey = new Request(url.toString(), { method: "GET" });
      const cached = await cache.match(cacheKey);
      if (cached) {
        return withSecurityHeaders(cached);
      }

      const container = getContainer(env.DriveWellContainer, PRIMARY_CONTAINER_ID);
      const upstream = await container.fetch(request);
      if (upstream.status === 200 || upstream.status === 204) {
        const secured = withSecurityHeaders(upstream, CACHE_CONTROL_PUBLIC);
        ctx.waitUntil(cache.put(cacheKey, secured.clone()));
        return secured;
      }
      return withSecurityHeaders(upstream);
    }

    // Route dynamic requests (/, /api/estimate, /api/compare, /api/explore,
    // /api/optimize, /api/import, /api/export, /api/suggest, /api/search,
    // /api/reverse, /api/cars, /api/years, /api/makes, /api/models, /api/options,
    // /api/money, /api/countries, /api/fuels, /api/map, /api/sources, /healthz)
    // to a single sticky primary instance so in-memory Your Trip Basis tokens stay valid.
    const container = getContainer(env.DriveWellContainer, PRIMARY_CONTAINER_ID);
    const upstream = await container.fetch(request);
    const frameAncestors = sanitizeFrameAncestors(
      env.DRIVEWELL_FRAME_ANCESTORS ?? DEFAULT_FRAME_ANCESTORS,
    );
    return withSecurityHeaders(upstream, undefined, frameAncestors);
  },
};
