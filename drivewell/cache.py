"""On-disk cache for downloaded data (prices, rates, catalogues), with per-source freshness."""

from __future__ import annotations

import contextlib
import json
import os
import sys
import tempfile
import threading
import time
from collections import OrderedDict
from pathlib import Path
from typing import Any, Callable

from . import config, http

HOUR = 3600
DAY = 24 * HOUR
MAX_MEMORY = 512
_PRUNE_PREFIXES = ("place-", "stations-")
_mem_lock = threading.Lock()
_memory: OrderedDict[str, tuple[float, Any]] = OrderedDict()  # also serves when the disk isn't writable
_key_locks_guard = threading.Lock()
_key_locks: dict[str, tuple[threading.RLock, int]] = {}
_prune_lock = threading.Lock()
_pruned_at: dict[tuple[Path, str], float] = {}


def cache_dir() -> Path:
    custom = config.env("CACHE_DIR")
    if custom:
        return Path(custom)
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    else:
        base = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
    return base / "drivewell"


def _path(name: str) -> Path:
    return cache_dir() / f"{name}.json"


def _remember(name: str, entry: tuple[float, Any]) -> None:
    with _mem_lock:
        _memory[name] = entry
        _memory.move_to_end(name)
        while len(_memory) > MAX_MEMORY:
            _memory.popitem(last=False)


@contextlib.contextmanager
def _key_lock(name: str):
    """Per-key reentrant lock so concurrent fetches for the same key run once without blocking other keys."""
    with _key_locks_guard:
        entry = _key_locks.get(name)
        if entry is None:
            lock, count = threading.RLock(), 1
        else:
            lock, count = entry[0], entry[1] + 1
        _key_locks[name] = (lock, count)
    lock.acquire()
    try:
        yield
    finally:
        lock.release()
        with _key_locks_guard:
            lock, count = _key_locks[name]
            if count <= 1:
                _key_locks.pop(name, None)
            else:
                _key_locks[name] = (lock, count - 1)


def read(name: str) -> tuple[float, Any] | None:
    """(saved_at, data) or None."""
    with _mem_lock:
        if name in _memory:
            _memory.move_to_end(name)
            return _memory[name]
    try:
        saved = json.loads(_path(name).read_text())
        entry = float(saved["saved_at"]), saved["data"]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    _remember(name, entry)
    return entry


def write(name: str, data: Any) -> bool:
    now = time.time()
    _remember(name, (now, data))
    tmp_path: str | None = None
    try:
        path = _path(name)
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False,
                                         prefix=path.stem + ".", suffix=".tmp") as f:
            tmp_path = f.name
            json.dump({"saved_at": now, "data": data}, f)
        os.replace(tmp_path, path)
        tmp_path = None
        return True
    except OSError:
        return False
    finally:
        if tmp_path is not None:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


def cached(name: str, max_age_s: float, fetch: Callable[[], Any], *, force: bool = False) -> Any:
    """Fresh cached data, else fetch() and store it. If fetching fails, stale data beats no data."""
    if not force:
        hit = read(name)
        if hit and time.time() - hit[0] < max_age_s:
            return hit[1]
    with _key_lock(name):
        hit = read(name)
        if hit and not force and time.time() - hit[0] < max_age_s:
            return hit[1]
        try:
            data = fetch()
        except http.FetchError:
            if hit:
                return hit[1]
            raise
        write(name, data)
    for prefix in _PRUNE_PREFIXES:
        if name.startswith(prefix):
            maybe_prune(prefix, max_age_s)
            break
    return data


def maybe_prune(prefix: str, max_age_s: float, every_s: float = HOUR) -> None:
    """Prune stale disk/memory entries for `prefix` at most once per `every_s` per cache directory."""
    now = time.monotonic()
    key = (cache_dir(), prefix)
    with _prune_lock:
        if now - _pruned_at.get(key, -every_s) < every_s:
            return
        _pruned_at[key] = now
    prune(prefix, max_age_s)


def prune(prefix: str, max_age_s: float) -> None:
    """Forget saved answers whose name starts with this once they're too old."""
    old = time.time() - max_age_s
    with _mem_lock:
        for name in [n for n, (saved, _) in list(_memory.items()) if n.startswith(prefix) and saved < old]:
            _memory.pop(name, None)
    try:
        for path in cache_dir().glob(f"{prefix}*.json"):
            try:
                if path.stat().st_mtime < old:
                    path.unlink()
            except OSError:
                pass
    except OSError:
        pass


def clear_memory() -> None:
    with _mem_lock:
        _memory.clear()
