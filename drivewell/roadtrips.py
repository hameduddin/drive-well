"""Road Trips Library: searchable offline catalog of scenic drives worldwide.

Reads a pre-built, gzip-compressed catalog (`drivewell/data/roadtrips.json.gz`) with
pre-geocoded stops so browsing, filtering, and loading a trip into the web form, CLI,
or MCP server makes zero network calls. Designed to scale cleanly from 100 to 1,000+
routes with an in-memory search and facet index built once on first load.
"""

from __future__ import annotations

import copy
import difflib
import gzip
import json
import math
import re
import unicodedata
import urllib.parse
from datetime import date
from functools import lru_cache
from pathlib import Path

from . import references
from .units import KM_PER_MI

DATA = Path(__file__).with_name("data") / "roadtrips.json.gz"
CATALOG_VERSION = 1

REGIONS: dict[str, str] = {
    "north-america": "North America",
    "europe": "Europe",
    "middle-east": "Middle East & North Africa",
    "asia": "Asia",
    "oceania": "Oceania",
    "south-america": "South America",
    "africa": "Africa",
}

SEASONS: dict[str, str] = {
    "spring": "Spring",
    "summer": "Summer",
    "autumn": "Autumn",
    "winter": "Winter",
}

THEMES: dict[str, str] = {
    "coastal": "Coastal",
    "mountain": "Mountain",
    "desert": "Desert",
    "forest": "Forest",
    "historic": "Historic",
    "urban": "Urban",
}

MODES: dict[str, str] = {
    "driving": "Driving",
    "cycling": "Cycling",
}

EV_LEVELS: dict[str, str] = {
    "high": "High",
    "medium": "Medium",
    "sparse": "Sparse",
}

LENGTH_BUCKETS: dict[str, str] = {
    "day": "Day trip (1 day)",
    "weekend": "Weekend (2–3 days)",
    "week": "Week (4–7 days)",
    "epic": "8+ days",
}

_LENGTH_FILTER_VALUES = (*LENGTH_BUCKETS, "week+")
RATINGS: tuple[float, ...] = (4.0, 4.5, 5.0)
SORT_OPTIONS: tuple[str, ...] = ("rating", "distance", "distance_desc", "days", "title")
PRICE_UNITS: tuple[str, ...] = ("L", "gal", "kWh")

MONTH_NAMES: tuple[str, ...] = (
    "",
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
)

TRIP_REQUIRED_FIELDS: tuple[str, ...] = (
    "id",
    "title",
    "region",
    "countries",
    "stops",
    "round_trip",
    "distance_km",
    "days",
    "best_seasons",
    "suggested_month",
    "seasonal_notes",
    "themes",
    "ev_readiness",
    "rating",
    "designation",
    "summary",
    "source_ref",
    "default_prices",
    "photo_query",
)
_TRIP_OPTIONAL_FIELDS = frozenset(("mode", "special_links"))
_TRIP_FIELD_SET = frozenset(TRIP_REQUIRED_FIELDS) | _TRIP_OPTIONAL_FIELDS
_STOP_FIELD_SET = frozenset(("place", "at", "time"))
_PRICE_FIELD_SET = frozenset(("price", "unit", "currency"))
_SPECIAL_LINK_FIELD_SET = frozenset(("label", "url"))

_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{2,60}$")
_ISO2_RE = re.compile(r"^[A-Z]{2}$")
_ISO3_RE = re.compile(r"^[A-Z]{3}$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_COORD_RE = re.compile(r"^\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*$")

# Identity-keyed sidecar index for the cached catalog dict so load_catalog() keeps a
# clean canonical shape and load_catalog.cache_clear() never leaves stale index state.
_INDEX_CACHE: tuple[int, dict, dict[str, dict], dict[str, dict[str, int]], dict[str, str]] | None = None


def _fold(text: str) -> str:
    """Lowercase and strip combining diacritics for forgiving text search."""
    decomposed = unicodedata.normalize("NFKD", str(text))
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch)).lower()


def _search_blob(trip: dict) -> str:
    """Build one normalized searchable text string covering all searchable trip fields."""
    region_slug = str(trip.get("region") or "")
    mode_slug = str(trip.get("mode") or "driving")
    themes = trip.get("themes") or []
    stops = trip.get("stops") or []
    parts = [
        trip.get("id", ""),
        trip.get("title", ""),
        trip.get("summary", ""),
        trip.get("designation", ""),
        trip.get("seasonal_notes", ""),
        trip.get("photo_query", ""),
        mode_slug,
        MODES.get(mode_slug, ""),
        region_slug,
        REGIONS.get(region_slug, ""),
        " ".join(trip.get("countries") or ()),
        " ".join(themes),
        " ".join(THEMES.get(t, "") for t in themes),
        " ".join(str(s.get("place") or "") for s in stops if isinstance(s, dict)),
    ]
    return _fold(" ".join(str(p) for p in parts if p))


def _matches_days_bucket(days: list[int] | tuple[int, int], bucket: str) -> bool:
    min_d, max_d = int(days[0]), int(days[1])
    if bucket == "day":
        return max_d <= 1
    if bucket == "weekend":
        return min_d <= 3 and max_d >= 2
    if bucket == "week":
        return min_d <= 7 and max_d >= 4
    if bucket == "epic":
        return max_d >= 8
    if bucket == "week+":
        return max_d >= 4
    raise ValueError(f"unknown length filter '{bucket}' (use {', '.join(_LENGTH_FILTER_VALUES)})")


def _compute_facets(trips: list[dict]) -> dict[str, dict[str, int]]:
    regions = dict.fromkeys(REGIONS, 0)
    seasons = dict.fromkeys(SEASONS, 0)
    themes = dict.fromkeys(THEMES, 0)
    modes = dict.fromkeys(MODES, 0)
    ev = dict.fromkeys(EV_LEVELS, 0)
    days = dict.fromkeys(LENGTH_BUCKETS, 0)

    for trip in trips:
        reg = trip.get("region")
        if reg in regions:
            regions[reg] += 1
        mode = trip.get("mode") or "driving"
        if mode in modes:
            modes[mode] += 1
        for s in trip.get("best_seasons") or ():
            if s in seasons:
                seasons[s] += 1
        for th in trip.get("themes") or ():
            if th in themes:
                themes[th] += 1
        ev_lvl = trip.get("ev_readiness")
        if ev_lvl in ev:
            ev[ev_lvl] += 1
        d = trip.get("days")
        if isinstance(d, (list, tuple)) and len(d) == 2:
            for bucket in LENGTH_BUCKETS:
                if _matches_days_bucket(d, bucket):
                    days[bucket] += 1

    return {
        "regions": regions,
        "seasons": seasons,
        "themes": themes,
        "modes": modes,
        "ev": ev,
        "days": days,
    }


def _read_catalog(path: Path) -> dict:
    if not path.exists():
        raise FileNotFoundError(f"road trips catalog not found at {path}")
    with gzip.open(path, "rt", encoding="utf-8") as fh:
        raw = json.load(fh)
    trips = raw.get("trips") if isinstance(raw, dict) else None
    if type(trips) is not list:
        raise RuntimeError(f"invalid road trips catalog in {path}")
    for item in trips:
        if isinstance(item, dict) and not item.get("mode"):
            item["mode"] = "driving"
    return {
        "version": raw.get("version", CATALOG_VERSION),
        "updated": str(raw.get("updated") or ""),
        "trips": trips,
    }


@lru_cache(maxsize=1)
def load_catalog() -> dict:
    """Load and cache the bundled gzipped road trips catalog."""
    return _read_catalog(DATA)


def clear_cache() -> None:
    """Clear the in-memory catalog and search index caches."""
    global _INDEX_CACHE
    load_catalog.cache_clear()
    _INDEX_CACHE = None


def _get_index(catalog: dict) -> tuple[dict[str, dict], dict[str, dict[str, int]], dict[str, str]]:
    global _INDEX_CACHE
    if _INDEX_CACHE is not None and _INDEX_CACHE[0] == id(catalog) and _INDEX_CACHE[1] is catalog:
        return _INDEX_CACHE[2], _INDEX_CACHE[3], _INDEX_CACHE[4]
    trips = catalog["trips"]
    by_id = {t["id"]: t for t in trips}
    facets = _compute_facets(trips)
    blobs = {t["id"]: _search_blob(t) for t in trips}
    _INDEX_CACHE = (id(catalog), catalog, by_id, facets, blobs)
    return by_id, facets, blobs


# ---- validation

def parse_coords(at: str) -> tuple[float, float]:
    """Parse 'lat,lon' and check coordinate bounds."""
    m = _COORD_RE.match(at) if isinstance(at, str) else None
    if not m:
        raise ValueError(f"invalid coordinates '{at}' (expected 'lat,lon')")
    lat, lon = float(m.group(1)), float(m.group(2))
    if not (math.isfinite(lat) and math.isfinite(lon)):
        raise ValueError(f"non-finite coordinates '{at}'")
    if not (-90.0 <= lat <= 90.0):
        raise ValueError(f"latitude {lat} out of range [-90, 90]")
    if not (-180.0 <= lon <= 180.0):
        raise ValueError(f"longitude {lon} out of range [-180, 180]")
    return lat, lon


def _is_real_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_real_number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value))


def validate_trip(
    trip: object,
    *,
    known_refs: set[str] | frozenset[str] | dict[str, object] | None = None,
    check_refs: bool = True,
) -> list[str]:
    """Validate one road-trip dict against the canonical schema; return a list of errors."""
    if not isinstance(trip, dict):
        return ["trip entry must be a JSON object"]

    errors: list[str] = []
    label = str(trip.get("id") or "<missing-id>")

    def err(msg: str) -> None:
        errors.append(f"{label}: {msg}")

    missing = [k for k in TRIP_REQUIRED_FIELDS if k not in trip]
    if missing:
        err(f"missing required fields: {', '.join(missing)}")
    extra = sorted(set(trip) - _TRIP_FIELD_SET)
    if extra:
        err(f"unexpected fields: {', '.join(extra)}")

    tid = trip.get("id")
    if not isinstance(tid, str) or not _SLUG_RE.fullmatch(tid):
        err("id must match ^[a-z0-9][a-z0-9-]{2,60}$")

    title = trip.get("title")
    if not isinstance(title, str) or not title.strip():
        err("title must be a non-empty string")

    region = trip.get("region")
    if not isinstance(region, str) or region not in REGIONS:
        err(f"region '{region}' must be one of {', '.join(REGIONS)}")

    countries = trip.get("countries")
    if not isinstance(countries, list) or not countries:
        err("countries must be a non-empty list of 2-letter uppercase ISO codes")
    else:
        seen_cc: set[str] = set()
        for cc in countries:
            if not isinstance(cc, str) or not _ISO2_RE.fullmatch(cc):
                err(f"invalid country code '{cc}' (expected 2-letter uppercase ISO code)")
            elif cc in seen_cc:
                err(f"duplicate country code '{cc}'")
            else:
                seen_cc.add(cc)

    stops = trip.get("stops")
    if not isinstance(stops, list) or not (2 <= len(stops) <= 8):
        err("stops must be a list of 2 to 8 stop objects")
    else:
        for idx, stop in enumerate(stops, 1):
            if not isinstance(stop, dict):
                err(f"stop {idx} must be an object")
                continue
            extra_stop = sorted(set(stop) - _STOP_FIELD_SET)
            if extra_stop:
                err(f"stop {idx} has unexpected fields: {', '.join(extra_stop)}")
            place = stop.get("place")
            if not isinstance(place, str) or not place.strip():
                err(f"stop {idx} place must be a non-empty string")
            if "at" not in stop:
                err(f"stop {idx} missing 'at' coordinates")
            else:
                try:
                    parse_coords(stop["at"])
                except ValueError as exc:
                    err(f"stop {idx}: {exc}")
            if "time" in stop and stop["time"] is not None and (not isinstance(stop["time"], str) or not stop["time"].strip()):
                err(f"stop {idx} time must be a non-empty string when provided")

    if not isinstance(trip.get("round_trip"), bool):
        err("round_trip must be a boolean")

    dist = trip.get("distance_km")
    if not _is_real_number(dist) or float(dist) <= 0:
        err("distance_km must be a positive number")

    days = trip.get("days")
    if not isinstance(days, list) or len(days) != 2 or not all(_is_real_int(d) for d in days):
        err("days must be a 2-element list [min_days, max_days] of integers")
    elif days[0] < 1 or days[0] > days[1]:
        err(f"days {days} must satisfy 1 <= min_days <= max_days")

    seasons = trip.get("best_seasons")
    if not isinstance(seasons, list) or not seasons:
        err("best_seasons must be a non-empty list")
    else:
        seen_s: set[str] = set()
        for s in seasons:
            if not isinstance(s, str) or s not in SEASONS:
                err(f"invalid season '{s}' (must be one of {', '.join(SEASONS)})")
            elif s in seen_s:
                err(f"duplicate season '{s}'")
            else:
                seen_s.add(s)

    month = trip.get("suggested_month")
    if not _is_real_int(month) or not (1 <= month <= 12):
        err("suggested_month must be an integer from 1 to 12")

    if not isinstance(trip.get("seasonal_notes"), str):
        err("seasonal_notes must be a string")

    themes = trip.get("themes")
    if not isinstance(themes, list) or not themes:
        err("themes must be a non-empty list")
    else:
        seen_t: set[str] = set()
        for th in themes:
            if not isinstance(th, str) or th not in THEMES:
                err(f"invalid theme '{th}' (must be one of {', '.join(THEMES)})")
            elif th in seen_t:
                err(f"duplicate theme '{th}'")
            else:
                seen_t.add(th)

    ev = trip.get("ev_readiness")
    if not isinstance(ev, str) or ev not in EV_LEVELS:
        err(f"ev_readiness '{ev}' must be one of {', '.join(EV_LEVELS)}")

    rating = trip.get("rating")
    if not _is_real_number(rating) or float(rating) not in RATINGS:
        err(f"rating '{rating}' must be one of {', '.join(f'{r:.1f}' for r in RATINGS)}")

    designation = trip.get("designation")
    if not isinstance(designation, str) or not designation.strip():
        err("designation must be a non-empty string")

    summary = trip.get("summary")
    if not isinstance(summary, str) or not summary.strip():
        err("summary must be a non-empty string")

    refs_ok = references.REFERENCES if known_refs is None else known_refs
    source_ref = trip.get("source_ref")
    if not isinstance(source_ref, list) or not source_ref:
        err("source_ref must be a non-empty list of reference IDs")
    else:
        seen_r: set[str] = set()
        for ref_id in source_ref:
            if not isinstance(ref_id, str) or not ref_id.strip():
                err("source_ref entries must be non-empty strings")
                continue
            if ref_id in seen_r:
                err(f"duplicate source_ref '{ref_id}'")
                continue
            seen_r.add(ref_id)
            if check_refs and ref_id not in refs_ok:
                err(f"unknown source_ref '{ref_id}' (not in drivewell.references.REFERENCES)")

    dp = trip.get("default_prices")
    if dp is not None:
        if not isinstance(dp, dict):
            err("default_prices must be null or an object mapping country codes to price specs")
        else:
            for cc, spec in dp.items():
                if not isinstance(cc, str) or not _ISO2_RE.fullmatch(cc):
                    err(f"default_prices key '{cc}' must be a 2-letter uppercase ISO country code")
                if not isinstance(spec, dict):
                    err(f"default_prices['{cc}'] must be an object")
                    continue
                if set(spec) != _PRICE_FIELD_SET:
                    err(f"default_prices['{cc}'] must have exact keys price, unit, currency")
                    continue
                if not _is_real_number(spec["price"]) or float(spec["price"]) <= 0:
                    err(f"default_prices['{cc}'].price must be a positive number")
                if spec["unit"] not in PRICE_UNITS:
                    err(f"default_prices['{cc}'].unit must be one of {', '.join(PRICE_UNITS)}")
                if not isinstance(spec["currency"], str) or not _ISO3_RE.fullmatch(spec["currency"]):
                    err(f"default_prices['{cc}'].currency must be a 3-letter uppercase ISO code")

    if "mode" in trip and trip["mode"] is not None:
        mode = trip.get("mode")
        if not isinstance(mode, str) or mode not in MODES:
            err(f"mode '{mode}' must be one of {', '.join(MODES)}")

    photo_query = trip.get("photo_query")
    if not isinstance(photo_query, str) or not photo_query.strip():
        err("photo_query must be a non-empty string")

    special_links = trip.get("special_links")
    if special_links is not None:
        if not isinstance(special_links, list):
            err("special_links must be a list of {label, url} objects")
        else:
            for idx, item in enumerate(special_links, 1):
                if not isinstance(item, dict) or set(item) != _SPECIAL_LINK_FIELD_SET:
                    err(f"special_links[{idx}] must be an object with exact keys label, url")
                    continue
                if not isinstance(item["label"], str) or not item["label"].strip():
                    err(f"special_links[{idx}].label must be a non-empty string")
                if not isinstance(item["url"], str) or not item["url"].startswith(("https://", "http://")):
                    err(f"special_links[{idx}].url must be an http(s) URL")

    return errors


def validate_catalog(
    catalog: object,
    *,
    known_refs: set[str] | frozenset[str] | dict[str, object] | None = None,
    check_refs: bool = True,
) -> list[str]:
    """Validate a full catalog object (`version`, `updated`, `trips`) and unique IDs."""
    if not isinstance(catalog, dict):
        return ["catalog must be a JSON object"]

    errors: list[str] = []
    version = catalog.get("version")
    if not _is_real_int(version) or version != CATALOG_VERSION:
        errors.append(f"catalog version must be {CATALOG_VERSION}")

    updated = catalog.get("updated")
    if not isinstance(updated, str) or not _DATE_RE.fullmatch(updated):
        errors.append("catalog updated must be a YYYY-MM-DD date string")
    else:
        try:
            date.fromisoformat(updated)
        except ValueError:
            errors.append(f"catalog updated '{updated}' is not a valid calendar date")

    trips = catalog.get("trips")
    if not isinstance(trips, list) or not trips:
        errors.append("catalog trips must be a non-empty list")
        return errors

    seen_ids: set[str] = set()
    for idx, trip in enumerate(trips):
        trip_errs = validate_trip(trip, known_refs=known_refs, check_refs=check_refs)
        if trip_errs:
            errors.extend(trip_errs)
        if isinstance(trip, dict) and isinstance(trip.get("id"), str):
            tid = trip["id"]
            if tid in seen_ids:
                errors.append(f"duplicate trip id '{tid}' (entry #{idx + 1})")
            else:
                seen_ids.add(tid)

    return errors


# ---- querying & retrieval

def _sort_key(trip: dict, sort: str) -> tuple:
    title = str(trip.get("title") or "").lower()
    tid = str(trip.get("id") or "")
    if sort == "rating":
        return (-float(trip["rating"]), title, tid)
    if sort == "distance":
        return (float(trip["distance_km"]), title, tid)
    if sort == "distance_desc":
        return (-float(trip["distance_km"]), title, tid)
    if sort == "days":
        return (int(trip["days"][0]), int(trip["days"][1]), title, tid)
    if sort == "title":
        return (title, tid)
    raise ValueError(f"unknown sort '{sort}' (use {', '.join(SORT_OPTIONS)})")


def search_trips(
    *,
    query: str = "",
    region: str = "",
    season: str = "",
    theme: str = "",
    mode: str = "",
    days: str = "",
    ev: str = "",
    country: str = "",
    min_rating: float | None = None,
    sort: str = "rating",
    limit: int | None = None,
    offset: int = 0,
    trips: list[dict] | None = None,
) -> dict:
    """Filter, search, sort, and paginate road trips."""
    region_key = str(region or "").strip().lower()
    if region_key and region_key not in REGIONS:
        raise ValueError(f"unknown region '{region}' (use {', '.join(REGIONS)})")

    season_key = str(season or "").strip().lower()
    if season_key and season_key not in SEASONS:
        raise ValueError(f"unknown season '{season}' (use {', '.join(SEASONS)})")

    theme_key = str(theme or "").strip().lower()
    if theme_key and theme_key not in THEMES:
        raise ValueError(f"unknown theme '{theme}' (use {', '.join(THEMES)})")

    mode_key = str(mode or "").strip().lower()
    if mode_key and mode_key not in MODES:
        raise ValueError(f"unknown mode '{mode}' (use {', '.join(MODES)})")

    days_key = str(days or "").strip().lower()
    if days_key and days_key not in _LENGTH_FILTER_VALUES:
        raise ValueError(f"unknown length '{days}' (use {', '.join(_LENGTH_FILTER_VALUES)})")

    ev_key = str(ev or "").strip().lower()
    if ev_key and ev_key not in EV_LEVELS:
        raise ValueError(f"unknown EV readiness '{ev}' (use {', '.join(EV_LEVELS)})")

    sort_key = str(sort or "rating").strip().lower()
    if sort_key not in SORT_OPTIONS:
        raise ValueError(f"unknown sort '{sort}' (use {', '.join(SORT_OPTIONS)})")

    country_key = str(country or "").strip().upper()
    if country_key == "UK":
        country_key = "GB"

    min_r: float | None = None
    if min_rating is not None and min_rating != "":
        if isinstance(min_rating, bool):
            raise ValueError("min_rating must be a number between 0 and 5")
        try:
            min_r = float(min_rating)
        except (TypeError, ValueError):
            raise ValueError(f"invalid min_rating '{min_rating}'") from None
        if not math.isfinite(min_r) or not (0.0 <= min_r <= 5.0):
            raise ValueError("min_rating must be a number between 0 and 5")

    if not _is_real_int(offset) or offset < 0:
        raise ValueError("offset must be a non-negative integer")
    if limit is not None and (not _is_real_int(limit) or limit < 0):
        raise ValueError("limit must be a non-negative integer")

    if trips is None:
        catalog = load_catalog()
        all_trips = catalog["trips"]
        updated = catalog["updated"]
        _, facets, blobs = _get_index(catalog)
    else:
        all_trips = list(trips)
        updated = ""
        facets = _compute_facets(all_trips)
        blobs = {t["id"]: _search_blob(t) for t in all_trips}

    tokens = _fold(query or "").split()

    matched: list[dict] = []
    for trip in all_trips:
        if region_key and trip.get("region") != region_key:
            continue
        if season_key and season_key not in (trip.get("best_seasons") or ()):
            continue
        if theme_key and theme_key not in (trip.get("themes") or ()):
            continue
        if mode_key and (trip.get("mode") or "driving") != mode_key:
            continue
        if days_key and not _matches_days_bucket(trip["days"], days_key):
            continue
        if ev_key and trip.get("ev_readiness") != ev_key:
            continue
        if country_key and country_key not in (trip.get("countries") or ()):
            continue
        if min_r is not None and float(trip["rating"]) < min_r:
            continue
        if tokens:
            blob = blobs.get(trip["id"])
            if blob is None:
                blob = _search_blob(trip)
            if not all(tok in blob for tok in tokens):
                continue
        matched.append(trip)

    matched.sort(key=lambda t: _sort_key(t, sort_key))
    total = len(matched)
    page = matched[offset:] if limit is None else matched[offset : offset + limit]

    return {
        "total": total,
        "catalog_total": len(all_trips),
        "updated": updated,
        "facets": copy.deepcopy(facets),
        "trips": [copy.deepcopy(t) for t in page],
    }


def get_trip(trip_id: str, *, trips: list[dict] | None = None) -> dict:
    """Return a defensive copy of one road trip; raises ValueError with suggestions if unknown."""
    raw = str(trip_id or "").strip()
    key = raw.lower().replace("_", "-")

    if trips is None:
        catalog = load_catalog()
        by_id, _, _ = _get_index(catalog)
    else:
        by_id = {t["id"]: t for t in trips}

    entry = by_id.get(key)
    if entry is None:
        close = difflib.get_close_matches(key, by_id.keys(), n=3, cutoff=0.45)
        hint = f" Did you mean: {', '.join(close)}?" if close else ""
        raise ValueError(f"unknown road trip '{raw}'.{hint}")
    return copy.deepcopy(entry)


# ---- form state & seasonal departure dates

def next_season_date(suggested_month: int, *, today: date | None = None) -> str:
    """Return the next upcoming 'YYYY-MM-15T08:00' for `suggested_month`.

    If `today` is already on or past the 15th of `suggested_month` in the current year,
    returns the 15th of `suggested_month` next year; if `today` is in `suggested_month`
    before the 15th (or an earlier month), returns this year's 15th.
    """
    if not _is_real_int(suggested_month) or not (1 <= suggested_month <= 12):
        raise ValueError(f"suggested_month must be an integer from 1 to 12, got '{suggested_month}'")
    ref = today if today is not None else date.today()
    target = date(ref.year, suggested_month, 15)
    if target <= ref:
        target = date(ref.year + 1, suggested_month, 15)
    return f"{target.year:04d}-{target.month:02d}-15T08:00"


def _fmt_price_number(value: float) -> str:
    """Format a positive price without scientific notation or redundant trailing zeros."""
    text = f"{float(value):.6f}".rstrip("0").rstrip(".")
    return text or "0"


def _resolve_sources(ref_ids: list[str] | tuple[str, ...]) -> list[dict]:
    out: list[dict] = []
    for ref_id in ref_ids:
        ref = references.REFERENCES.get(ref_id)
        if ref is not None:
            out.append({
                "id": ref.id,
                "title": ref.title,
                "url": ref.url,
                "note": ref.used_for,
                "verified": ref.verified or (None if ref.url else "n/a"),
            })
        else:
            out.append({
                "id": ref_id,
                "title": ref_id,
                "url": None,
                "note": "",
                "verified": None,
            })
    return out


def _haversine_km(a: tuple[float, float], b: tuple[float, float]) -> float:
    lat1, lon1 = math.radians(a[0]), math.radians(a[1])
    lat2, lon2 = math.radians(b[0]), math.radians(b[1])
    dlat, dlon = lat2 - lat1, lon2 - lon1
    h = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2
    return 2.0 * 6371.0088 * math.asin(min(1.0, math.sqrt(h)))


def _trip_links(trip: dict) -> dict[str, str | None]:
    """Build external map and photo links for a road trip without network calls."""
    coords: list[tuple[float, float]] = []
    for stop in trip.get("stops") or ():
        if not isinstance(stop, dict):
            continue
        at = stop.get("at")
        if isinstance(at, str):
            try:
                coords.append(parse_coords(at))
            except ValueError:
                continue

    mode = str(trip.get("mode") or "driving").strip().lower()
    is_cycling = mode == "cycling"
    google_maps: str | None = None
    osm: str | None = None
    if len(coords) >= 2:
        pts = list(coords)
        if trip.get("round_trip"):
            la0, lo0 = pts[0]
            la1, lo1 = pts[-1]
            if abs(la0 - la1) >= 0.0005 or abs(lo0 - lo1) >= 0.0005:
                pts.append(pts[0])
        params: list[tuple[str, str]] = [
            ("api", "1"),
            ("origin", f"{pts[0][0]:.6f},{pts[0][1]:.6f}"),
            ("destination", f"{pts[-1][0]:.6f},{pts[-1][1]:.6f}"),
        ]
        wpts = [f"{la:.6f},{lo:.6f}" for la, lo in pts[1:-1][:9]]
        if wpts:
            params.append(("waypoints", "|".join(wpts)))
        params.append(("travelmode", "bicycling" if is_cycling else "driving"))
        google_maps = "https://www.google.com/maps/dir/?" + urllib.parse.urlencode(params)

        osm_start = coords[0]
        if trip.get("round_trip"):
            osm_end = max(coords[1:], key=lambda pt: _haversine_km(osm_start, pt))
        else:
            osm_end = coords[-1]
        engine = "fossgis_osrm_bike" if is_cycling else "fossgis_osrm_car"
        osm = (
            f"https://www.openstreetmap.org/directions?engine={engine}"
            f"&route={osm_start[0]:.5f},{osm_start[1]:.5f};{osm_end[0]:.5f},{osm_end[1]:.5f}"
        )

    query = str(trip.get("photo_query") or trip.get("title") or trip.get("id") or "").strip()
    photos = "https://commons.wikimedia.org/w/index.php?" + urllib.parse.urlencode([
        ("search", query),
        ("title", "Special:MediaSearch"),
        ("type", "image"),
    ])

    return {
        "google_maps": google_maps,
        "photos": photos,
        "osm": osm,
    }


def enrich_trip(trip: dict) -> dict:
    """Return a copy of a road trip enriched with resolved `sources`, `links`, and `special_links`."""
    out = copy.deepcopy(trip)
    out.setdefault("mode", "driving")
    out["sources"] = _resolve_sources(trip.get("source_ref") or ())
    out["links"] = _trip_links(trip)
    out["special_links"] = list(out.get("special_links") or [])
    return out


def to_trip_state(
    trip: dict,
    *,
    use_season_date: bool = False,
    today: date | None = None,
) -> dict:
    """Build a Drive Well web/API trip state dict plus resolved `trip_meta`."""
    stops = []
    for stop in trip["stops"]:
        item = {"place": str(stop["place"]), "at": str(stop["at"])}
        if stop.get("time"):
            item["time"] = str(stop["time"])
        stops.append(item)

    mode = str(trip.get("mode") or "driving").strip().lower()
    state: dict = {
        "stops": stops,
        "round_trip": bool(trip["round_trip"]),
    }
    if mode == "cycling":
        state["preset"] = "bicycle"

    if use_season_date:
        state["depart"] = next_season_date(int(trip["suggested_month"]), today=today)

    default_prices = trip.get("default_prices")
    if isinstance(default_prices, dict) and default_prices:
        state["price_for"] = [
            f"{cc}={_fmt_price_number(spec['price'])} {spec['currency']}/{spec['unit']}"
            for cc, spec in sorted(default_prices.items())
        ]

    state["trip_meta"] = {
        "id": trip["id"],
        "title": trip["title"],
        "mode": mode,
        "region": trip["region"],
        "region_label": REGIONS.get(trip["region"], trip["region"]),
        "countries": list(trip["countries"]),
        "distance_km": trip["distance_km"],
        "days": list(trip["days"]),
        "best_seasons": list(trip["best_seasons"]),
        "suggested_month": int(trip["suggested_month"]),
        "seasonal_notes": trip["seasonal_notes"],
        "themes": list(trip["themes"]),
        "ev_readiness": trip["ev_readiness"],
        "designation": trip["designation"],
        "rating": float(trip["rating"]),
        "summary": trip["summary"],
        "sources": _resolve_sources(trip.get("source_ref") or ()),
    }
    return state


# ---- CLI formatting

def _format_distance(distance_km: float, units: str) -> str:
    if units == "metric":
        return f"{distance_km:.1f} km" if distance_km < 10 else f"{round(distance_km):,} km"
    if units == "us":
        miles = float(distance_km) / KM_PER_MI
        return f"{miles:.1f} mi" if miles < 10 else f"{round(miles):,} mi"
    raise ValueError(f"unknown units '{units}' (use us or metric)")


def _format_days(days: list[int] | tuple[int, int]) -> str:
    lo, hi = int(days[0]), int(days[1])
    if lo == hi:
        return "1 day" if lo == 1 else f"{lo} days"
    return f"{lo}-{hi} days"


def _format_seasons(seasons: list[str] | tuple[str, ...]) -> str:
    return ", ".join(SEASONS.get(s, s) for s in seasons)


def _format_themes(themes: list[str] | tuple[str, ...]) -> str:
    return ", ".join(THEMES.get(t, t) for t in themes)


def format_cli(result: dict, *, units: str = "metric") -> str:
    """Format a `search_trips()` result as a crisp plain-text CLI listing."""
    if units not in ("us", "metric"):
        raise ValueError(f"unknown units '{units}' (use us or metric)")

    trips = result.get("trips") or []
    total = int(result.get("total", len(trips)))
    catalog_total = int(result.get("catalog_total", total))
    updated = str(result.get("updated") or "")

    if len(trips) == total == catalog_total:
        summary_count = f"{total} routes" if total != 1 else "1 route"
    else:
        summary_count = f"showing {len(trips)} of {total} matching; {catalog_total} in catalog"
    header = f"Road Trips ({summary_count})" + (f" [updated {updated}]" if updated else "")

    lines = [header, ""]
    if not trips:
        lines.append("No road trips matched those filters.")
        return "\n".join(lines) + "\n"

    for trip in trips:
        region_label = REGIONS.get(trip["region"], trip["region"])
        countries = ", ".join(trip["countries"])
        dist = _format_distance(float(trip["distance_km"]), units)
        days_str = _format_days(trip["days"])
        seasons_str = _format_seasons(trip["best_seasons"])
        ev_label = EV_LEVELS.get(trip["ev_readiness"], trip["ev_readiness"])
        lines.append(f"[{float(trip['rating']):.1f}] {trip['title']} ({trip['id']})")
        lines.append(
            f"      {region_label} ({countries}) | {dist} | {days_str}"
            f" | Best: {seasons_str} | EV: {ev_label} | {trip['designation']}"
        )
        if trip.get("seasonal_notes"):
            lines.append(f"      Seasonal: {trip['seasonal_notes']}")
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def format_trip_cli(trip: dict, *, units: str = "metric") -> str:
    """Format one road trip as a detailed plain-text CLI card."""
    if units not in ("us", "metric"):
        raise ValueError(f"unknown units '{units}' (use us or metric)")

    region_label = REGIONS.get(trip["region"], trip["region"])
    mode = str(trip.get("mode") or "driving")
    mode_label = MODES.get(mode, mode)
    countries = ", ".join(trip["countries"])
    dist = _format_distance(float(trip["distance_km"]), units)
    trip_kind = "round trip" if trip.get("round_trip") else "one-way"
    days_str = _format_days(trip["days"])
    seasons_str = _format_seasons(trip["best_seasons"])
    month_idx = int(trip["suggested_month"])
    month_name = MONTH_NAMES[month_idx] if 1 <= month_idx <= 12 else str(month_idx)
    themes_str = _format_themes(trip["themes"])
    ev_label = EV_LEVELS.get(trip["ev_readiness"], trip["ev_readiness"])

    lines = [
        f"{trip['title']} ({trip['id']})",
        f"Rating:       {float(trip['rating']):.1f}/5 - {trip['designation']}",
        f"Mode:         {mode_label}",
        f"Region:       {region_label} ({countries})",
        f"Distance:     {dist} ({trip_kind})",
        f"Days:         {days_str}",
        f"Best seasons: {seasons_str} (suggested month: {month_name})",
        f"Themes:       {themes_str}",
        f"EV readiness: {ev_label}",
    ]
    if trip.get("seasonal_notes"):
        lines.append(f"Seasonal:     {trip['seasonal_notes']}")

    lines.extend(["", "Summary:", f"  {trip['summary']}"])

    stops = trip.get("stops") or []
    lines.extend(["", f"Stops ({len(stops)}):"])
    for idx, stop in enumerate(stops, 1):
        time_note = f" [{stop['time']}]" if stop.get("time") else ""
        lines.append(f"  {idx}. {stop['place']} ({stop['at']}){time_note}")

    default_prices = trip.get("default_prices")
    if isinstance(default_prices, dict) and default_prices:
        lines.extend(["", "Default fuel prices (estimated):"])
        for cc, spec in sorted(default_prices.items()):
            lines.append(f"  {cc}: {_fmt_price_number(spec['price'])} {spec['currency']}/{spec['unit']}")

    sources = trip.get("sources") if isinstance(trip.get("sources"), list) else _resolve_sources(trip.get("source_ref") or ())
    if sources:
        lines.extend(["", "Sources:"])
        for src in sources:
            if src["url"]:
                note = "" if src.get("verified") else " [link not yet verified]"
                lines.append(f"  - {src['title']}: {src['url']}{note}")
            else:
                lines.append(f"  - {src['title']}")

    links = trip.get("links") if isinstance(trip.get("links"), dict) else _trip_links(trip)
    link_rows = [
        ("Google Maps", links.get("google_maps")),
        ("Photos (Wikimedia Commons)", links.get("photos")),
        ("OpenStreetMap", links.get("osm")),
    ]
    for sl in trip.get("special_links") or ():
        if isinstance(sl, dict) and sl.get("label") and sl.get("url"):
            link_rows.append((str(sl["label"]), str(sl["url"])))
    if any(url for _, url in link_rows):
        lines.extend(["", "Links:"])
        for label, url in link_rows:
            if url:
                lines.append(f"  - {label}: {url}")

    return "\n".join(lines).rstrip() + "\n"
