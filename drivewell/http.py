"""HTTP helpers (stdlib only) so every data source shares headers, timeouts and errors."""

from __future__ import annotations

import contextlib
import http.client
import json
import os
import re
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any

try:
    import fcntl
except ImportError:
    fcntl = None

USER_AGENT = "drivewell/0.2 (Drive Well road trip cost estimator)"


class _KeepAlive(http.client.HTTPSConnection):
    """urllib always sends "Connection: close"; some servers (Valhalla's) then cut the answer off half-way."""

    def request(self, method, url, body=None, headers={}, **kw):
        super().request(method, url, body, {**headers, "Connection": "keep-alive"}, **kw)


class _KeepAliveHandler(urllib.request.HTTPSHandler):
    def https_open(self, req):
        return self.do_open(_KeepAlive, req)


class _RateLimitedRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Route 3xx redirects through the same shared-host rate limit, budget, and header rules."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        new_req = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new_req is not None:
            host = _host(new_req.full_url)
            _wait_turn(host)
            if host == "valhalla1.openstreetmap.de":
                new_req.add_unredirected_header("X-Client-Id", "drivewell")
            elif new_req.has_header("X-client-id"):
                new_req.remove_header("X-client-id")
            if host != _host(req.full_url) and new_req.has_header("Authorization"):
                new_req.remove_header("Authorization")
        return new_req


urllib.request.install_opener(urllib.request.build_opener(_KeepAliveHandler, _RateLimitedRedirectHandler))


class FetchError(RuntimeError):
    """A data source could not be reached or answered with an error."""


class TimedOut(FetchError):
    """No answer in time: the server is slow or overloaded."""


# Volunteer-run OpenStreetMap services: at most one request per second, from the whole program, retries included.
# https://operations.osmfoundation.org/policies/nominatim/ and https://routing.openstreetmap.de/about.html
# (router.project-osrm.org follows the latter; Photon gives no number, only "be fair".) Your own servers aren't slowed.
SHARED_HOSTS = {"nominatim.openstreetmap.org", "valhalla1.openstreetmap.de", "router.project-osrm.org", "photon.komoot.io"}
SHARED_INTERVAL_S = 1.05
_turns: dict[str, threading.Lock] = {h: threading.Lock() for h in SHARED_HOSTS}


class BudgetSpent(FetchError):
    """Asking again would go over the limit set with shared_budget()."""


@dataclass
class Budget:
    limit: int
    used: int = 0


_now = threading.local()


@contextlib.contextmanager
def shared_budget(limit: int):
    """At most this many requests to the shared servers inside the block, retries included."""
    _now.budget = budget = Budget(limit)
    try:
        yield budget
    finally:
        _now.budget = None


def spend() -> None:
    """Count one request to a shared server, inside a shared_budget() block."""
    budget = getattr(_now, "budget", None)
    if budget:
        if budget.used >= budget.limit:
            raise BudgetSpent(f"stopped after {budget.limit} requests to the map servers")
        budget.used += 1


def _host(url: str) -> str:
    return (urllib.parse.urlsplit(url).hostname or "").rstrip(".").lower()


def _norm_host(host: str) -> str:
    if "://" in host:
        return _host(host)
    return (urllib.parse.urlsplit(f"//{host}").hostname or "").rstrip(".").lower()


def _wait_turn(host: str) -> None:
    host = _norm_host(host)
    if host not in SHARED_HOSTS:
        return
    spend()
    from . import cache
    stamp = cache.cache_dir() / f"last-{host}"      # shared with other running copies of Drive Well
    lock_file = cache.cache_dir() / f"last-{host}.lock"
    with _turns[host]:
        try:
            stamp.parent.mkdir(parents=True, exist_ok=True)
            with contextlib.ExitStack() as stack:
                if fcntl is not None:
                    lf = stack.enter_context(open(lock_file, "a+b"))
                    fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
                    stack.callback(fcntl.flock, lf.fileno(), fcntl.LOCK_UN)
                try:
                    wait = SHARED_INTERVAL_S - (time.time() - stamp.stat().st_mtime)
                except OSError:
                    wait = 0.0
                if wait > 0:
                    time.sleep(min(wait, SHARED_INTERVAL_S))
                stamp.touch()
        except OSError:
            time.sleep(SHARED_INTERVAL_S)      # can't keep track, so always wait


def _headers(url: str, **more: str) -> dict[str, str]:
    out = {"User-Agent": USER_AGENT, **more}
    if _host(url) == "valhalla1.openstreetmap.de":
        out["X-Client-Id"] = "drivewell"     # Valhalla's README asks apps to send this
    return out


RETRIES = 3          # attempts for connections that drop or cut a response short
RETRY_PAUSE_S = 1.0
RETRY_STATUS = {429, 502, 503, 504}


def _open(req: urllib.request.Request, timeout: float, retries: int | None = None,
          deadline: float | None = None) -> bytes:
    host = _host(req.full_url)  # never echo the full URL: it can carry an API key
    last = None
    for attempt in range(retries or RETRIES):
        if attempt:
            pause = RETRY_PAUSE_S * attempt
            if deadline is not None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimedOut(f"{host} did not answer within {timeout:.0f} s")
                pause = min(pause, remaining)
            time.sleep(pause)
        if deadline is not None and deadline - time.monotonic() <= 0:
            raise TimedOut(f"{host} did not answer within {timeout:.0f} s")
        _wait_turn(host)
        attempt_timeout = timeout
        if deadline is not None:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimedOut(f"{host} did not answer within {timeout:.0f} s")
            attempt_timeout = min(timeout, remaining)
        try:
            with urllib.request.urlopen(req, timeout=attempt_timeout) as resp:
                return resp.read()
        except urllib.error.HTTPError as e:
            err_url = getattr(e, "url", None) or ""
            err_host = _host(err_url) if err_url else host
            detail = _error_detail(e, req.full_url)
            last = FetchError(f"{err_host or host} answered HTTP {e.code}" + (f": {detail}" if detail else ""))
            last.__cause__ = e
            if e.code not in RETRY_STATUS or (e.code == 429 and (host in SHARED_HOSTS or err_host in SHARED_HOSTS)):      # told to slow down: stop asking
                raise last from e
        except (http.client.IncompleteRead, http.client.RemoteDisconnected, ConnectionError, ssl.SSLError) as e:
            last = FetchError(f"{host} dropped the connection ({type(e).__name__})")
            last.__cause__ = e
        except urllib.error.URLError as e:
            reason = e.reason
            if isinstance(reason, (ssl.SSLError, ConnectionError)):
                last = FetchError(f"could not connect securely to {host} ({type(reason).__name__})")
                last.__cause__ = e
                continue
            if isinstance(reason, TimeoutError):
                raise TimedOut(f"{host} did not answer within {attempt_timeout:.0f} s") from e
            raise FetchError(f"could not reach {host}: {reason}") from e
        except TimeoutError as e:
            raise TimedOut(f"{host} did not answer within {attempt_timeout:.0f} s") from e
    raise last


def _url(url: str, params: dict[str, Any] | None) -> str:
    return f"{url}?{urllib.parse.urlencode(params, doseq=True)}" if params else url


def _decode(body: bytes, url: str) -> Any:
    if not body.strip():
        return None
    try:
        return json.loads(body)
    except json.JSONDecodeError as e:
        raise FetchError(f"{_host(url)} sent a response that is not JSON") from e


def get_bytes(url: str, params: dict[str, Any] | None = None, *, timeout: float = 60,
              retries: int | None = None, deadline: float | None = None) -> bytes:
    req = urllib.request.Request(_url(url, params), headers=_headers(url))
    return _open(req, timeout, retries, deadline)


def get_json(url: str, params: dict[str, Any] | None = None, *, timeout: float = 20,
             retries: int | None = None, deadline: float | None = None,
             headers: dict[str, str] | None = None) -> Any:
    """GET `url` with query `params` and decode the JSON answer (None for an empty body)."""
    full = _url(url, params)
    req = urllib.request.Request(full, headers=_headers(url, **{"Accept": "application/json", **(headers or {})}))
    return _decode(_open(req, timeout, retries, deadline), full)


def post_json(url: str, payload: Any, *, timeout: float = 30,
              retries: int | None = None, deadline: float | None = None,
              headers: dict[str, str] | None = None) -> Any:
    req = urllib.request.Request(url, data=json.dumps(payload).encode(), method="POST",
                                 headers=_headers(url, **{"Accept": "application/json", "Content-Type": "application/json", **(headers or {})}))
    return _decode(_open(req, timeout, retries, deadline), url)


def post_form(url: str, fields: dict[str, str], *, timeout: float = 150,
              retries: int | None = None, deadline: float | None = None,
              headers: dict[str, str] | None = None) -> Any:
    req = urllib.request.Request(url, data=urllib.parse.urlencode(fields).encode(), method="POST",
                                 headers=_headers(url, **{"Accept": "application/json", "Content-Type": "application/x-www-form-urlencoded", **(headers or {})}))
    return _decode(_open(req, timeout, retries, deadline), url)


def _scrub_secrets(text: str, url: str = "") -> str:
    text = re.sub(r"(?i)(api[_-]?key=)[^&\s\"'<>]+", r"\1<key>", text)
    secrets: set[str] = set()
    for env_name in ("EIA_API_KEY", "DRIVEWELL_EIA_KEY", "NEXTGIS_OVERPASS_KEY", "DRIVEWELL_NEXTGIS_KEY",
                     "DRIVEWELL_ORS_KEY", "TRIPFUEL_ORS_KEY", "TURNSTILE_SECRET", "DRIVEWELL_PROXY_SECRET"):
        val = os.environ.get(env_name)
        if val:
            secrets.add(val)
    if url:
        parts = urllib.parse.urlsplit(url)
        for k, vals in urllib.parse.parse_qs(parts.query).items():
            if k.lower() in ("api_key", "apikey", "key"):
                for v in vals:
                    if v and v != "DEMO_KEY":
                        secrets.add(v)
        if _host(url) == "overpass.nextgis.com":
            segs = [s for s in parts.path.split("/") if s]
            if segs and segs[0] != "api":
                secrets.add(segs[0])
                secrets.add(urllib.parse.unquote(segs[0]))
    forms = {f for s in secrets for f in (s, urllib.parse.quote(s, safe="")) if f}
    for form in sorted(forms, key=len, reverse=True):
        text = text.replace(form, "<key>")
    return text


def _error_detail(e: urllib.error.HTTPError, url: str = "") -> str:
    try:
        data = json.loads(e.read() or b"null")
    except Exception:
        return ""
    raw = ""
    if isinstance(data, dict):
        for key in ("message", "error", "reason"):
            value = data.get(key)
            if isinstance(value, str):
                raw = value
                break
            if isinstance(value, dict) and isinstance(value.get("message"), str):
                raw = value["message"]
                break
    out = _scrub_secrets(raw, url) if raw else ""
    err_url = getattr(e, "url", "") or ""
    if out and err_url and err_url != url:
        out = _scrub_secrets(out, err_url)
    return out
