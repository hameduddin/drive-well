"""Pre-bundled examples: road trips across major world regions.

Each demo bundles a verified `files.py`-compatible `trip` config, a web-ready
`page_trip` (with `found` and `kind` resolved offline for `stateFrom()`), and a
pre-computed `api.for_page()` snapshot (`PAGE = 2`) so the UI and CLI can open
any example instantaneously with zero network calls, while still letting the
user edit settings or click Estimate to verify live.
"""

from __future__ import annotations

import copy
import difflib
import json
from functools import lru_cache
from pathlib import Path

DATA = Path(__file__).with_name("data") / "demos.json"
META_KEYS = ("id", "title", "subtitle", "region", "featured", "mode", "saved_on", "cli")


@lru_cache(maxsize=1)
def _load() -> dict:
    raw = json.loads(DATA.read_text(encoding="utf-8"))
    demos = raw.get("demos") if isinstance(raw, dict) else raw
    if not isinstance(demos, list) or not demos:
        raise RuntimeError(f"invalid demos data in {DATA}")
    return {"version": raw.get("version") if isinstance(raw, dict) else None, "demos": demos, "by_id": {d["id"]: d for d in demos}}


def demo_ids() -> tuple[str, ...]:
    """Ordered tuple of all bundled demo IDs."""
    return tuple(d["id"] for d in _load()["demos"])


def list_demos(*, featured_only: bool = False) -> list[dict]:
    """Lightweight metadata for every bundled example (featured first, then by region)."""
    demos = _load()["demos"]
    if featured_only:
        demos = [d for d in demos if d.get("featured")]
    return [{k: copy.deepcopy(d[k]) for k in META_KEYS} for d in demos]


def get_demo(demo_id: str, *, for_page: bool = False) -> dict:
    """Full demo entry (`trip`, `page_trip`, `result`, and metadata).

    When `for_page=True`, `trip` is replaced with the pre-enriched `page_trip`
    (with offline-resolved `found` and `kind` on each car) so the web page's
    `stateFrom()` can populate all vehicle dropdowns with zero network calls.
    """
    key = str(demo_id or "").strip().lower()
    data = _load()
    entry = data["by_id"].get(key)
    if entry is None:
        known = list(data["by_id"])
        close = difflib.get_close_matches(key, known, n=3, cutoff=0.45)
        hint = f" Did you mean {', '.join(close)}?" if close else ""
        raise ValueError(f"unknown demo '{demo_id}'. Available demos: {', '.join(known)}.{hint}")
    out = copy.deepcopy(entry)
    res = out.get("result")
    if isinstance(res, dict):
        res.pop("trip_id", None)
    if for_page and "page_trip" in out:
        out["trip"] = copy.deepcopy(out["page_trip"])
    return out
