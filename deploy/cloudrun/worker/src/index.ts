export interface Env {
  CLOUDRUN_ORIGIN: string;
  DRIVEWELL_PROXY_SECRET?: string;
  DRIVEWELL_FRAME_ANCESTORS?: string;
}

const DEFAULT_FRAME_ANCESTORS =
  "'self' https://benchwork.ca https://www.benchwork.ca http://localhost:* http://127.0.0.1:*";
const CACHE_CONTROL_PUBLIC = "public, max-age=3600";
const THEME_CSS_RE = /^\/themes\/[a-z0-9-]+\.css$/;
const FRAME_ORIGIN_RE = /^https?:\/\/([a-zA-Z0-9.-]+)(?::(\d+|\*))?$/;

/**
 * Static and read-only GET endpoints served from Cloudflare's edge cache
 * so browsing road trips, demos, concept explanations, presets, and theme CSS
 * wakes zero Cloud Run instances.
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

const FORWARDED_REQUEST_HEADERS = [
  "Content-Type",
  "Accept",
  "Origin",
  "Referer",
  "CF-Connecting-IP",
  "cf-turnstile-response",
] as const;

const PRESERVED_RESPONSE_HEADERS = [
  "Content-Type",
  "Cache-Control",
  "Retry-After",
  "Content-Disposition",
  "Location",
  "ETag",
  "Last-Modified",
  "Vary",
] as const;

const SECURITY_HEADERS: ReadonlyArray<readonly [string, string]> = [
  ["X-Content-Type-Options", "nosniff"],
  ["Referrer-Policy", "strict-origin-when-cross-origin"],
  ["Permissions-Policy", "geolocation=(), microphone=(), camera=()"],
];

function parseCloudRunOrigin(raw: string | undefined): URL | null {
  const trimmed = (raw ?? "").trim();
  if (!trimmed) return null;
  try {
    const parsed = new URL(trimmed);
    if (parsed.protocol !== "https:") return null;
    if (!parsed.hostname) return null;
    if (parsed.username || parsed.password) return null;
    return new URL(parsed.origin);
  } catch {
    return null;
  }
}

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
    if (
      host.startsWith(".") ||
      host.startsWith("-") ||
      host.endsWith(".") ||
      host.endsWith("-") ||
      host.includes("..")
    ) {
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

function jsonError(status: number, error: string): Response {
  const headers = new Headers({
    "Content-Type": "application/json; charset=utf-8",
    "Cache-Control": "no-store",
  });
  for (const [name, value] of SECURITY_HEADERS) {
    headers.set(name, value);
  }
  return new Response(JSON.stringify({ error }), { status, headers });
}

function buildClientResponse(
  upstream: Response,
  cacheControl?: string,
  frameAncestors?: string,
): Response {
  const headers = new Headers();
  for (const name of PRESERVED_RESPONSE_HEADERS) {
    const value = upstream.headers.get(name);
    if (value !== null) {
      headers.set(name, value);
    }
  }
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
  // Pass upstream.body through directly without buffering so NDJSON and SSE
  // streaming responses on /api/estimate flush chunks immediately.
  const body = upstream.status === 204 || upstream.status === 304 ? null : upstream.body;
  return new Response(body, {
    status: upstream.status,
    statusText: upstream.statusText,
    headers,
  });
}

async function proxyToCloudRun(
  request: Request,
  url: URL,
  origin: URL,
  env: Env,
): Promise<Response> {
  const upstreamUrl = new URL(url.pathname + url.search, origin);
  const method = request.method.toUpperCase();
  const hasBody = method !== "GET" && method !== "HEAD";

  // Build a clean header set and never forward the browser Host header so
  // fetch() sets Host to the Cloud Run *.run.app hostname automatically.
  const upstreamHeaders = new Headers();
  for (const name of FORWARDED_REQUEST_HEADERS) {
    const value = request.headers.get(name);
    if (value !== null) {
      upstreamHeaders.set(name, value);
    }
  }
  if (hasBody) {
    const contentLength = request.headers.get("Content-Length");
    if (contentLength !== null) {
      upstreamHeaders.set("Content-Length", contentLength);
    }
  }

  const proxySecret = env.DRIVEWELL_PROXY_SECRET?.trim();
  if (proxySecret) {
    upstreamHeaders.set("X-DriveWell-Proxy-Secret", proxySecret);
  }

  return fetch(upstreamUrl.toString(), {
    method,
    headers: upstreamHeaders,
    body: hasBody ? request.body : undefined,
    redirect: "manual",
  });
}

export default {
  async fetch(request: Request, env: Env, ctx: ExecutionContext): Promise<Response> {
    const origin = parseCloudRunOrigin(env.CLOUDRUN_ORIGIN);
    if (!origin) {
      return jsonError(503, "Service unavailable: CLOUDRUN_ORIGIN is not configured.");
    }

    const url = new URL(request.url);
    const isCacheableGet =
      request.method === "GET" &&
      (CACHEABLE_GET_PATHS.has(url.pathname) || THEME_CSS_RE.test(url.pathname));

    if (isCacheableGet) {
      const cache = caches.default;
      const cacheKey = new Request(url.toString(), { method: "GET" });
      const cached = await cache.match(cacheKey);
      if (cached) {
        return buildClientResponse(cached);
      }

      let upstream: Response;
      try {
        upstream = await proxyToCloudRun(request, url, origin, env);
      } catch {
        return jsonError(502, "Upstream service temporarily unavailable.");
      }

      if (upstream.status === 200 || upstream.status === 204) {
        const secured = buildClientResponse(upstream, CACHE_CONTROL_PUBLIC);
        ctx.waitUntil(cache.put(cacheKey, secured.clone()));
        return secured;
      }
      return buildClientResponse(upstream);
    }

    let upstream: Response;
    try {
      upstream = await proxyToCloudRun(request, url, origin, env);
    } catch {
      return jsonError(502, "Upstream service temporarily unavailable.");
    }

    const frameAncestors = sanitizeFrameAncestors(
      env.DRIVEWELL_FRAME_ANCESTORS ?? DEFAULT_FRAME_ANCESTORS,
    );
    return buildClientResponse(upstream, undefined, frameAncestors);
  },
};
