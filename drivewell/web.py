"""Local web page + JSON API (stdlib http.server). Run with: drivewell serve"""

from __future__ import annotations

import hmac
import json
import math
import os
import re
import sys
import threading
import time
import traceback
import webbrowser
from collections import deque
from functools import lru_cache
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from . import api, config, demos, explain, explore, fuels, geo, http, integrations, optimize, presets, references, trip, vehicles
from .geo import GeoError
from .trouble import describe, plain
from .vehicles import VehicleLookupError

STATIC = Path(__file__).with_name("static")
INDEX = STATIC / "index.html"
THEMES_DIR = STATIC / "themes"
BENCHWORK_FONTS = (
    '<link rel="preconnect" href="https://fonts.googleapis.com">\n'
    '<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>\n'
    '<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=IBM+Plex+Mono:wght@400;500&family=IBM+Plex+Sans:wght@400;500;600&display=swap">\n'
)
OSM_TILES = "https://tile.openstreetmap.org/{z}/{x}/{y}.png"      # OSM asks apps to be able to switch without an update
MAX_BODY = 600 * 1024      # a trip file of files.MAX_TEXT, written as JSON
REQUEST_TIMEOUT_S = 30.0
STREAM_WRITE_TIMEOUT_S = 60.0
MAX_WORKERS = 32
LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
TURNSTILE_VERIFY_URL = "https://challenges.cloudflare.com/turnstile/v0/siteverify"
TURNSTILE_PATHS = frozenset({"/api/estimate", "/api/compare", "/api/optimize", "/api/import"})
RATE_LIMIT_WINDOW_S = 60.0
RATE_LIMITS: dict[str, tuple[str, int]] = {
    "/api/estimate": ("plan", 12),
    "/api/compare": ("plan", 12),
    "/api/optimize": ("plan", 12),
    "/api/import": ("plan", 12),
    "/api/commute": ("commute", 30),
    "/api/suggest": ("geo", 30),
    "/api/place": ("geo", 30),
    "/api/search": ("geo", 30),
    "/api/reverse": ("geo", 30),
}
MAX_RATE_KEYS = 10_000


class _RateLimiter:
    """Thread-safe per-IP sliding-window rate limiter for public deployments."""

    def __init__(self, window_s: float = RATE_LIMIT_WINDOW_S):
        self._window_s = window_s
        self._lock = threading.Lock()
        self._hits: dict[tuple[str, str], deque[float]] = {}

    def check(self, bucket: str, ip: str, limit: int, now: float | None = None) -> tuple[bool, int]:
        ts = time.monotonic() if now is None else now
        cutoff = ts - self._window_s
        key = (bucket, ip)
        with self._lock:
            dq = self._hits.get(key)
            if dq is None:
                if len(self._hits) >= MAX_RATE_KEYS:
                    self._prune(cutoff)
                dq = deque()
                self._hits[key] = dq
            while dq and dq[0] <= cutoff:
                dq.popleft()
            if len(dq) >= limit:
                retry_after = max(1, math.ceil(dq[0] + self._window_s - ts))
                return False, retry_after
            dq.append(ts)
            return True, 0

    def _prune(self, cutoff: float) -> None:
        stale = [k for k, dq in self._hits.items() if not dq or dq[-1] <= cutoff]
        for k in stale:
            del self._hits[k]
        while len(self._hits) >= MAX_RATE_KEYS:
            self._hits.pop(next(iter(self._hits)))


def _verify_turnstile(token: str | None, remote_ip: str | None = None) -> bool:
    """Server-side Cloudflare Turnstile Siteverify (fails closed on any error or mismatch)."""
    secret = config.turnstile_secret()
    expected_hosts = config.turnstile_hostnames()
    if not secret or not expected_hosts:
        print("drivewell turnstile: empty_config", file=sys.stderr, flush=True)
        return False
    if not isinstance(token, str) or not token.strip():
        print("drivewell turnstile: empty_token", file=sys.stderr, flush=True)
        return False
    payload: dict[str, str] = {"secret": secret, "response": token.strip()}
    if remote_ip and remote_ip != "unknown":
        payload["remoteip"] = remote_ip
    try:
        result = http.post_json(TURNSTILE_VERIFY_URL, payload, timeout=10, retries=1)
    except Exception as exc:
        print(f"drivewell turnstile: request_error {type(exc).__name__}", file=sys.stderr, flush=True)
        return False
    if not isinstance(result, dict):
        print("drivewell turnstile: bad_json", file=sys.stderr, flush=True)
        return False
    if result.get("success") is not True:
        codes = result.get("error-codes")
        print(f"drivewell turnstile: siteverify_rejected error-codes={codes!r}", file=sys.stderr, flush=True)
        return False
    hostname = str(result.get("hostname") or "").strip().lower()
    if hostname not in expected_hosts:
        print(
            f"drivewell turnstile: hostname_mismatch got={hostname!r} expected={sorted(expected_hosts)!r}",
            file=sys.stderr,
            flush=True,
        )
        return False
    return True


def _allowed_hosts(server_host: str) -> set[str]:
    allowed = set(LOCAL_HOSTS)
    bound = (server_host or "").strip().strip("[]").lower()
    if bound and bound not in ("0.0.0.0", "::"):
        allowed.add(bound)
    allowed.update(config.allowed_hosts())
    return allowed


def _valid_host(host: str | None, allowed: set[str], server_port: int | None = None,
                external: set[str] | None = None) -> bool:
    if not host:
        return False
    host = host.strip()
    m = re.fullmatch(r"\[([^\]]+)\](?::(\d+))?", host) if host.startswith("[") else re.fullmatch(r"([^:\s/@\\]+)(?::(\d+))?", host)
    if not m:
        return False
    name, port = m[1].lower(), m[2]
    if name not in allowed:
        return False
    ext = external if external is not None else set(config.allowed_hosts())
    is_external = name in ext and name not in LOCAL_HOSTS
    if port is not None:
        p = int(port)
        if not 1 <= p <= 65535:
            return False
        if is_external:
            if p not in {80, 443, *([server_port] if server_port is not None else [])}:
                return False
        elif server_port is not None and p != server_port:
            return False
    return True


def _valid_origin(origin: str, allowed: set[str], server_port: int | None = None,
                  external: set[str] | None = None) -> bool:
    try:
        u = urlsplit(origin)
        port = u.port or (443 if u.scheme == "https" else 80)
    except ValueError:
        return False
    if u.username is not None or u.password is not None:
        return False
    if u.path or u.query or u.fragment or not u.hostname:
        return False
    name = u.hostname.lower()
    if name not in allowed:
        return False
    ext = external if external is not None else set(config.allowed_hosts())
    is_external = name in ext and name not in LOCAL_HOSTS
    if is_external:
        if u.scheme not in ("https", "http"):
            return False
        return port in {80, 443, *([server_port] if server_port is not None else [])}
    if u.scheme != "http":
        return False
    if server_port is not None and port != server_port:
        return False
    return True


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, *args, **kw):
        self._slots = threading.Semaphore(MAX_WORKERS)
        self.rate_limiter = _RateLimiter()
        super().__init__(*args, **kw)

    def process_request(self, request, client_address):
        if not self._slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._slots.release()


class Handler(BaseHTTPRequestHandler):
    server_version = "drivewell"

    def setup(self):
        super().setup()
        self.connection.settimeout(REQUEST_TIMEOUT_S)

    def log_message(self, fmt, *args):  # keep the terminal quiet; errors are printed separately
        pass

    def _client_ip(self) -> str:
        cf_ip = (self.headers.get("CF-Connecting-IP") or "").strip()
        if cf_ip:
            return cf_ip
        addr = getattr(self, "client_address", None)
        return str(addr[0]) if addr else "unknown"

    def _check_rate_limit(self, path: str) -> bool:
        if not config.is_public():
            return True
        rule = RATE_LIMITS.get(path)
        if not rule:
            return True
        bucket, limit = rule
        ok, retry_after = self.server.rate_limiter.check(bucket, self._client_ip(), limit)
        if not ok:
            self._json(
                429,
                {"error": "Too many requests. Please wait a moment and try again."},
                extra_headers={"Retry-After": str(retry_after)},
            )
            return False
        return True

    def _check_request(self) -> bool:
        if secret := config.proxy_secret():
            vals = self.headers.get_all("X-DriveWell-Proxy-Secret") or []
            got = vals[0].strip() if len(vals) == 1 else ""
            if len(vals) != 1 or not hmac.compare_digest(got.encode("utf-8"), secret.encode("utf-8")):
                self._json(403, {"error": "forbidden"})
                return False
        allowed = _allowed_hosts(str(self.server.server_address[0]))
        external = set(config.allowed_hosts())
        port = self.server.server_port
        hosts = self.headers.get_all("Host") or []
        if len(hosts) != 1 or not _valid_host(hosts[0], allowed, port, external):
            self._json(403, {"error": "forbidden host"})
            return False
        origins = self.headers.get_all("Origin") or []
        if len(origins) > 1 or (origins and not _valid_origin(origins[0].strip(), allowed, port, external)):
            self._json(403, {"error": "forbidden origin"})
            return False
        return True

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        url = urlsplit(self.path)
        if url.path == "/healthz":
            return self._json(200, {
                "ok": True,
                "provider": "ors" if config.ors_key() else "osm",
                "public": config.is_public(),
            })
        if not self._check_request():
            return
        if url.path == "/favicon.ico":
            self.send_response(204)
            self.send_header("Content-Length", "0")
            self.send_header("Cache-Control", "public, max-age=86400")
            self.end_headers()
            return
        if not self._check_rate_limit(url.path):
            return
        q = Query((k, v[0]) for k, v in parse_qs(url.query).items())
        if url.path.startswith("/themes/"):
            leaf = url.path[len("/themes/"):]
            if leaf.endswith(".css"):
                theme_file = _resolve_theme_file(leaf[:-4])
                if theme_file is not None:
                    return self._send(
                        200,
                        theme_file.read_bytes(),
                        "text/css; charset=utf-8",
                        cache_control="public, max-age=3600",
                    )
            return self._json(404, {"error": "not found"})
        if url.path in ("/", "/index.html"):
            ancestors = config.frame_ancestors()
            extra = {"Content-Security-Policy": f"frame-ancestors {' '.join(ancestors)}"} if ancestors else None
            return self._send(
                200,
                _render_page(q.get("theme"), embed=_embed_flag(q.get("embed")), color=_color_param(q.get("color"))),
                "text/html; charset=utf-8",
                extra_headers=extra,
            )
        answers = {
            "/api/years": vehicles.menu,
            "/api/makes": lambda: vehicles.menu(q["year"]),
            "/api/models": lambda: vehicles.menu(q["year"], q["make"]),
            "/api/options": lambda: vehicles.menu(q["year"], q["make"], q["model"]),
            "/api/cars": lambda: vehicles.search(q["q"][:80], 20),
            "/api/suggest": lambda: [_place(p) for p in geo.suggest(q["q"][:200], _near(q.get("near")))],
            "/api/presets": lambda: [{"id": p.id, "label": p.label, "mpg": p.mpg, "fuel": p.fuel, "kind": p.kind,
                                      "tank_l": p.tank_l, "two_wheeler": p.two_wheeler, "motorway_ok": p.motorway_ok,
                                      **({"kwh_per_100km": p.kwh_per_100km, "charge_kw": p.charge_kw} if p.kind == "electric" else {}),
                                      **({"kcal_per_km": p.kcal_per_km, "cruise_kmh": p.cruise_kmh} if p.kind == "bicycle" else {})}
                                     for p in presets.PRESETS.values()],
            "/api/money": api.money,
            "/api/countries": lambda: sorted(fuels._table()),
            "/api/fuels": lambda: [{"id": g.id, "name": g.describe(), "kind": g.kind} for g in fuels.grades(q.get("country"))],
            "/api/search": lambda: [_place(p) for p in geo.search(q["q"], box=_box(q.get("box")))],
            "/api/reverse": lambda: _place(geo.reverse(float(q["lat"]), float(q["lon"]))),
            "/api/map": lambda: {"tiles": config.env("TILE_URL") or OSM_TILES, "credit": config.env("TILE_CREDIT", "")},
            "/api/sources": lambda: references.cite(references.REFERENCES),
            "/api/demos": demos.list_demos,
            "/api/demo": lambda: _demo(q["id"]),
            "/api/explain": explain.for_web,
            "/api/roadtrips": lambda: api.list_road_trips(
                query=q.get("q", "")[:200],
                region=q.get("region", ""),
                season=q.get("season", ""),
                theme=q.get("theme", ""),
                mode=q.get("mode", ""),
                days=q.get("days", ""),
                ev=q.get("ev", ""),
                country=q.get("country", ""),
                min_rating=q.get("min_rating"),
                sort=q.get("sort") or "rating",
                limit=q.get("limit"),
                offset=q.get("offset", 0),
            ),
            "/api/roadtrip": lambda: api.get_road_trip(q["id"], use_season_date=_flag(q.get("season_date"))),
        }.get(url.path)
        if answers is None:
            return self._json(404, {"error": "not found"})
        self._answer(answers)

    def do_POST(self):
        if not self._check_request():
            return
        path = urlsplit(self.path).path
        if path not in ("/api/estimate", "/api/optimize", "/api/compare", "/api/import", "/api/export", "/api/explore", "/api/commute"):
            return self._json(404, {"error": "not found"})
        if not self._check_rate_limit(path):
            return
        ctype = (self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
        if ctype != "application/json":
            return self._json(415, {"error": "Content-Type must be application/json"})
        cl_headers = self.headers.get_all("Content-Length") or []
        if len(cl_headers) > 1:
            return self._json(400, {"error": "invalid Content-Length"})
        if cl_headers:
            try:
                length = int(cl_headers[0].strip())
            except ValueError:
                return self._json(400, {"error": "invalid Content-Length"})
            if length < 0:
                return self._json(400, {"error": "invalid Content-Length"})
        else:
            length = 0
        if length > MAX_BODY:
            return self._json(413, {"error": "request too large"})
        try:
            raw = self.rfile.read(length) if length else b""
            body = json.loads(raw or b"{}")
        except (json.JSONDecodeError, UnicodeDecodeError, RecursionError):
            return self._json(400, {"error": "request body is not JSON"})
        if not isinstance(body, dict):
            return self._json(400, {"error": "the request body must be a JSON object"})
        body_token = body.pop("cf-turnstile-response", None)
        if path in TURNSTILE_PATHS and config.turnstile_secret():
            token = (
                body_token.strip()
                if isinstance(body_token, str) and body_token.strip()
                else (self.headers.get("cf-turnstile-response") or "").strip()
            )
            if not _verify_turnstile(token, self._client_ip()):
                return self._json(403, {"error": "Verification failed. Please retry."})
        if path == "/api/optimize":
            return self._optimize(body)
        if path == "/api/import":
            return self._answer(lambda: self._import(body))
        if path == "/api/export":
            return self._answer(lambda: self._export(body))
        if path == "/api/explore":
            return self._answer(lambda: self._explore(body))
        if path == "/api/commute":
            return self._answer(lambda: api.commute_cost(body))
        run = api.compare if path == "/api/compare" else api.estimate
        work = lambda *a: api.for_page(run(*a))
        if "application/x-ndjson" in (self.headers.get("Accept") or ""):      # the page: it shows the progress
            return self._stream(lambda say: work(body, lambda text: say({"progress": text})))
        self._answer(lambda: work(body))

    def _import(self, body: dict) -> dict:
        text = body.get("text")
        if text is not None and not isinstance(text, str):
            raise ValueError("'text' must be a string")
        name = body.get("name")
        if name is not None and not isinstance(name, str):
            raise ValueError("'name' must be a string")
        bytes_b64 = body.get("bytes_b64")
        if bytes_b64 is not None and not isinstance(bytes_b64, str):
            raise ValueError("'bytes_b64' must be a base64 string")
        return api.read_file(text, name or "", bytes_b64=bytes_b64)

    def _explore(self, body: dict) -> dict:
        lab = body.get("lab")
        if not isinstance(lab, str) or not lab.strip():
            raise ValueError("'lab' must be a string")
        raw_params = body.get("params")
        if raw_params is not None:
            if not isinstance(raw_params, dict):
                raise ValueError("'params' must be a JSON object")
            params = {k: v for k, v in body.items() if k not in ("lab", "params")} | raw_params
        else:
            params = {k: v for k, v in body.items() if k != "lab"}
        return explore.run(lab, params)

    def _export(self, body: dict) -> dict:
        fmt = body.get("format")
        if not isinstance(fmt, str):
            raise ValueError("'format' must be a string")
        if fmt.strip().lower() in api.EXPORT_FORMATS:
            depart = body.get("depart")
            if depart is not None and not isinstance(depart, str):
                raise ValueError("'depart' must be a string")
            return api.export_result(body.get("result"), fmt, depart=depart)
        trip_data = body.get("trip")
        if trip_data is not None and not isinstance(trip_data, dict):
            raise ValueError("'trip' must be a JSON object")
        names = body.get("names")
        if names is not None and (not isinstance(names, list) or not all(isinstance(x, str) for x in names)):
            raise ValueError("'names' must be a list of strings")
        cars = body.get("cars")
        if cars is not None and (not isinstance(cars, list) or not all(isinstance(c, dict) for c in cars)):
            raise ValueError("'cars' must be a list of objects")
        return {"text": api.write_file(trip_data or {}, fmt, names, cars)}

    def _optimize(self, body):
        if not api.optimizing.acquire(blocking=False):
            return self._json(409, {"error": "another stop order is being worked out; wait for it to finish, or cancel it"})
        try:
            goal = body.pop("optimize_stops", "cost")
            def run(say):
                if not isinstance(goal, str) or goal not in optimize.GOALS:
                    raise ValueError(f"'{goal}': optimize for one of {', '.join(optimize.GOALS)}")
                out = api.order(body, goal, lambda text, n: say({"progress": text, "requests": n, "limit": optimize.MAX_REQUESTS}))
                return {**out, "notes": [plain(n) for n in out.get("notes", [])]}
            self._stream(run)
        finally:
            api.optimizing.release()

    def _stream(self, work):
        """Answers with one JSON object per line: {"progress"} while it works, then {"result"} or {"error"}."""
        self.connection.settimeout(STREAM_WRITE_TIMEOUT_S)
        def say(row: dict) -> None:      # fails once the page has gone away or cancelled, which stops the work
            self.wfile.write(json.dumps(row, ensure_ascii=False).encode() + b"\n")
            self.wfile.flush()
        try:
            self.send_response(200)
            self.send_header("Content-Type", "application/x-ndjson")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            try:
                row = {"result": work(say)}
            except (ConnectionError, TimeoutError):
                raise
            except Exception as e:
                row = _problem(e)[1]
            say(row)
        except (ConnectionError, TimeoutError):
            pass

    def _answer(self, fn):
        try:
            status, data = 200, fn()
        except Exception as e:
            status, data = _problem(e)
        self._json(status, data)

    def _json(self, status, payload, *, extra_headers: dict[str, str] | None = None):
        self._send(status, json.dumps(payload, ensure_ascii=False).encode(), "application/json", extra_headers=extra_headers)

    def _send(self, status, data: bytes, ctype: str, *, extra_headers: dict[str, str] | None = None, cache_control: str = "no-store"):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", cache_control)
        for k, v in (extra_headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)


class Query(dict):
    def __missing__(self, key):
        raise ValueError(f"missing parameter '{key}'")


@lru_cache(maxsize=1)
def _page() -> bytes:
    """The page as it was when the server started: a newer one may need newer code than is running."""
    return INDEX.read_bytes()


def _resolve_theme_file(name: str) -> Path | None:
    """Return a validated theme CSS path under static/themes/, or None."""
    if not isinstance(name, str) or not re.fullmatch(r"[a-z0-9-]+", name):
        return None
    root = THEMES_DIR.resolve()
    candidate = (root / f"{name}.css").resolve()
    try:
        candidate.relative_to(root)
    except ValueError:
        return None
    return candidate if candidate.is_file() else None


def _active_theme(q_theme: str | None) -> str:
    """Choose active theme from ?theme= query param (with default/none opt-out), else DRIVEWELL_THEME."""
    if q_theme is not None:
        val = q_theme.strip().lower()
        if val in ("default", "none"):
            return ""
        if _resolve_theme_file(val) is not None:
            return val
    env_theme = config.theme()
    if env_theme and _resolve_theme_file(env_theme) is not None:
        return env_theme
    return ""


def _embed_flag(text: str | None) -> bool:
    return str(text or "").strip().lower() in ("1", "true")


def _color_param(text: str | None) -> str:
    val = str(text or "").strip().lower()
    return val if val in ("light", "dark") else ""


def _theme_head_snippet(theme: str, *, embed: bool = False, color: str = "") -> bytes:
    parts: list[str] = []
    if theme == "benchwork":
        parts.append(BENCHWORK_FONTS)
    if theme:
        parts.append(f'<link rel="stylesheet" href="/themes/{theme}.css">\n')
    script_bits: list[str] = []
    if theme:
        script_bits.append(f'document.documentElement.dataset.themeAdapter = "{theme}";')
    if embed:
        script_bits.append('document.documentElement.setAttribute("data-embed", "1");')
    if color in ("light", "dark"):
        script_bits.append(f'document.documentElement.setAttribute("data-theme", "{color}");')
    elif theme:
        script_bits.append(
            'try{var m=document.cookie&&document.cookie.match(/(?:^|;\\s*)bw-theme=(dark|light)(?:;|$)/);'
            'var t=(m&&m[1])||localStorage.getItem("drivewell-theme");'
            'if(t==="light"||t==="dark")document.documentElement.setAttribute("data-theme",t);'
            "}catch(e){}"
        )
    if script_bits:
        parts.append("<script>" + "".join(script_bits) + "</script>\n")
    return "".join(parts).encode("utf-8")


def _render_page(q_theme: str | None = None, *, embed: bool = False, color: str = "") -> bytes:
    """Serve base index.html unchanged when no theme/embed/color is active, else inject head tags before </head>."""
    base = _page()
    active = _active_theme(q_theme)
    valid_color = _color_param(color)
    if not active and not embed and not valid_color:
        return base
    marker = b"</head>"
    idx = base.find(marker)
    if idx < 0:
        return base
    return base[:idx] + _theme_head_snippet(active, embed=embed, color=valid_color) + base[idx:]


def _problem(e: Exception) -> tuple[int, dict]:
    """(HTTP status, what to tell the page)."""
    if isinstance(e, trip.NeedsPrice):
        return 400, {"error": e.short, "kind": "input", "needs_price": True, "retry": e.retry, "places": e.places}
    if isinstance(e, VehicleLookupError):
        return 400, {"field": "car", **describe(e), "choices": e.choices}
    if isinstance(e, (GeoError, ValueError, http.FetchError)):
        problem = describe(e)
        return 502 if problem["kind"] == "retry" else 400, problem
    traceback.print_exception(e)
    return 500, {"error": "Something went wrong inside Drive Well. The details are in the Terminal window it runs in.", "kind": "internal"}


def _flag(text: str | None) -> bool:
    return str(text or "").strip().lower() in ("1", "true", "yes")


def _demo(demo_id: str) -> dict:
    entry = demos.get_demo(demo_id, for_page=True)
    res = entry.get("result")
    if isinstance(res, dict):
        res.pop("trip_id", None)
        if "cars" not in res and "links" not in res:
            res["links"] = integrations.export_links(res)
    return entry


def _place(p: geo.Place) -> dict:
    return {"name": p.name, "address": p.address, "lat": p.lat, "lon": p.lon, "precision": p.precision, "note": p.note}


def _near(text: str | None) -> tuple[float, float] | None:
    if not text:
        return None
    lat, lon = (float(x) for x in text.split(","))
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise ValueError("near must be latitude,longitude")
    return lat, lon


def _box(text: str | None) -> tuple[float, float, float, float] | None:
    """The part of the map in view, "west,south,east,north"."""
    if not text:
        return None
    parts = [float(x) for x in text.split(",")]
    if len(parts) != 4 or not all(-360 <= x <= 360 for x in parts):      # also refuses nan
        raise ValueError("box must be west,south,east,north")
    return tuple(parts)


def _default_host(host: str | None) -> str:
    return (host if host is not None else (config.env("HOST") or "127.0.0.1")).strip() or "127.0.0.1"


def _default_port(port: int | None) -> int:
    if port is not None:
        return port
    env_name = "DRIVEWELL_PORT"
    raw = (config.env("PORT") or "").strip()
    if not raw:
        env_name = "PORT"
        raw = (os.environ.get("PORT") or "").strip()
    if not raw:
        return 8000
    try:
        val = int(raw)
    except ValueError as e:
        raise ValueError(f"{env_name} must be an integer, got '{raw}'") from e
    if not 1 <= val <= 65535:
        raise ValueError(f"{env_name} must be between 1 and 65535, got {val}")
    return val


def make_server(host: str | None = "127.0.0.1", port: int | None = 8000) -> ThreadingHTTPServer:
    _page()
    return _Server((_default_host(host), _default_port(port)), Handler)


def serve(host: str | None = None, port: int | None = None, open_page: bool = True) -> int:
    config.load_env_file()
    bind_host = _default_host(host)
    bind_port = _default_port(port)
    try:
        server = make_server(bind_host, bind_port)
    except OSError as e:
        print(f"drivewell: can't use port {bind_port} ({e.strerror}). If Drive Well is already running in another window, stop it there "
              f"with Ctrl-C, or use another port: python3 -m drivewell serve --port {bind_port + 1}", file=sys.stderr)
        return 1
    url = f"http://{'127.0.0.1' if bind_host in ('0.0.0.0', '') else bind_host}:{server.server_port}/"
    print(f"drivewell: the page is at {url}  Leave this window open; Ctrl-C stops it.", file=sys.stderr)
    if open_page:
        threading.Timer(0.5, webbrowser.open, (url,)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0
