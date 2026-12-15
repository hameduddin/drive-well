"""Optional settings file: ~/.config/drivewell/env holds KEY=VALUE lines (API keys etc.)."""

from __future__ import annotations

import os
import re
import sys
import threading
from pathlib import Path
from urllib.parse import urlparse


def _config_root() -> Path:
    if sys.platform == "win32":
        return Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming")
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")


def config_dir() -> Path:
    return _config_root() / "drivewell"


def env(name: str, default: str | None = None) -> str | None:
    """Read DRIVEWELL_<name>, falling back to legacy TRIPFUEL_<name> when unset or empty."""
    return os.environ.get(f"DRIVEWELL_{name}") or os.environ.get(f"TRIPFUEL_{name}") or default


def ors_key() -> str | None:
    """OpenRouteService API key from DRIVEWELL_ORS_KEY (environment or ~/.config/drivewell/env)."""
    val = (env("ORS_KEY") or "").strip()
    return val or None


def is_public() -> bool:
    """True when running in public hosted mode (DRIVEWELL_PUBLIC is 1, true, or yes)."""
    return (env("PUBLIC") or "").strip().lower() in ("1", "true", "yes")


def allowed_hosts() -> list[str]:
    """Extra Host/Origin hostnames allowed by the web server (comma-separated DRIVEWELL_ALLOWED_HOSTS)."""
    raw = env("ALLOWED_HOSTS") or ""
    out: list[str] = []
    for item in raw.split(","):
        host = item.strip()
        if not host:
            continue
        if "://" in host:
            host = host.split("://", 1)[1]
        host = host.split("/", 1)[0].strip()
        if host.startswith("[") and "]" in host:
            host = host[1:host.index("]")].lower()
        else:
            host = host.split(":", 1)[0].strip().lower()
        if host and host not in out:
            out.append(host)
    return out


def turnstile_secret() -> str | None:
    """Cloudflare Turnstile secret key from TURNSTILE_SECRET."""
    val = (os.environ.get("TURNSTILE_SECRET") or "").strip()
    return val or None


def turnstile_sitekey() -> str | None:
    """Cloudflare Turnstile public sitekey from TURNSTILE_SITEKEY."""
    val = (os.environ.get("TURNSTILE_SITEKEY") or "").strip()
    return val or None


def turnstile_hostnames() -> set[str]:
    """Allowed Turnstile hostnames from comma-separated TURNSTILE_HOSTNAMES."""
    raw = os.environ.get("TURNSTILE_HOSTNAMES") or ""
    return {h.strip().lower() for h in raw.split(",") if h.strip()}


def proxy_secret() -> str:
    """Optional shared secret header value from DRIVEWELL_PROXY_SECRET for origin protection."""
    return (os.environ.get("DRIVEWELL_PROXY_SECRET") or "").strip()


def theme() -> str:
    """Optional theme adapter name from DRIVEWELL_THEME (lowercase [a-z0-9-]+, else empty)."""
    val = (env("THEME") or "").strip().lower()
    return val if re.fullmatch(r"[a-z0-9-]+", val) else ""


def parent_site() -> tuple[str, str]:
    """Validated (url, display_name) for optional host site back-link from DRIVEWELL_PARENT_URL/NAME."""
    raw_url = (env("PARENT_URL") or "").strip()
    if not raw_url or any(c.isspace() or ord(c) < 32 for c in raw_url):
        return ("", "")
    try:
        parsed = urlparse(raw_url)
    except ValueError:
        return ("", "")
    if parsed.scheme.lower() not in ("http", "https") or not parsed.hostname:
        return ("", "")
    name = (env("PARENT_NAME") or "").strip() or parsed.hostname
    return (raw_url, name)


_FRAME_ORIGIN_RE = re.compile(r"^https?://([a-zA-Z0-9.-]+)(?::(\d+|\*))?$")


def frame_ancestors() -> list[str]:
    """Validated CSP frame-ancestors tokens from DRIVEWELL_FRAME_ANCESTORS (comma/space separated)."""
    raw = (env("FRAME_ANCESTORS") or "").strip()
    if not raw:
        return []
    out: list[str] = []
    for tok in re.split(r"[\s,]+", raw):
        if not tok:
            continue
        if tok in ("'self'", "'none'"):
            if tok not in out:
                out.append(tok)
            continue
        m = _FRAME_ORIGIN_RE.fullmatch(tok)
        if not m:
            continue
        host, port = m[1], m[2]
        if host.startswith((".", "-")) or host.endswith((".", "-")) or ".." in host:
            continue
        if port is not None and port != "*":
            p = int(port)
            if not 1 <= p <= 65535:
                continue
        if tok not in out:
            out.append(tok)
    return out


KEYCHAIN_WAIT_S = 60  # macOS may be showing an "allow access" dialog
KEYCHAIN_NOT_FOUND = "no keychain item has that name"
_keychain_lock = threading.Lock()
_keychain_item_locks: dict[str, threading.Lock] = {}
keychain_problems: dict[str, str] = {}  # item -> why it couldn't be read (never holds a key)
_keychain_transient: set[str] = set()   # items whose last failure was transient (don't cache permanently)


def _item_lock(item: str) -> threading.Lock:
    with _keychain_lock:
        lock = _keychain_item_locks.get(item)
        if lock is None:
            lock = threading.Lock()
            _keychain_item_locks[item] = lock
        return lock


def keychain_problem(item: str) -> str | None:
    with _keychain_lock:
        return keychain_problems.get(item)


def keychain_transient_failure(item: str) -> bool:
    with _keychain_lock:
        return item in _keychain_transient


def keychain(item: str) -> str | None:
    """A password from the macOS login keychain, looked up by service name, then label, then account.
    Returns None off macOS, when the item doesn't exist, or when access is refused."""
    if sys.platform != "darwin":
        return None
    import subprocess
    with _item_lock(item):
        problem, transient = KEYCHAIN_NOT_FOUND, False
        for flag in ("-s", "-l", "-a"):
            try:
                out = subprocess.run(["security", "find-generic-password", flag, item, "-w"],
                                     capture_output=True, text=True, timeout=KEYCHAIN_WAIT_S)
            except subprocess.TimeoutExpired:
                problem, transient = f"macOS didn't grant access within {KEYCHAIN_WAIT_S} s", True
                break
            except OSError:
                problem, transient = "the macOS 'security' tool couldn't be run", True
                break
            if out.returncode == 0 and out.stdout.strip():
                with _keychain_lock:
                    keychain_problems.pop(item, None)
                    _keychain_transient.discard(item)
                return out.stdout.strip()
            if out.returncode == 0:
                problem, transient = "the item exists but its password is empty", False
                break
            if out.returncode != 44:  # 44 = not found; anything else means macOS refused
                problem, transient = f"macOS refused access (security exit code {out.returncode})", True
                break
        with _keychain_lock:
            keychain_problems[item] = problem
            if transient:
                _keychain_transient.add(item)
            else:
                _keychain_transient.discard(item)
        return None


def secret(env_name: str, keychain_item: str | None = None) -> str | None:
    """An API key from the environment (or the env file), else from the macOS keychain."""
    value = os.environ.get(env_name)
    if value:
        return value
    item = os.environ.get(f"{env_name}_KEYCHAIN_ITEM", keychain_item)
    return keychain(item) if item else None


def _load_env_from(path: Path) -> None:
    try:
        lines = path.read_text().splitlines()
    except OSError:
        return
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip().removeprefix("export ").strip(), value.strip().strip("'\""))


def load_env_file(path: Path | None = None) -> None:
    """Set variables from the env file without overriding ones already set.
    When no path is given, reads drivewell/env first, then falls back to legacy tripfuel/env."""
    if path is not None:
        _load_env_from(path)
        return
    _load_env_from(config_dir() / "env")
    _load_env_from(_config_root() / "tripfuel" / "env")
