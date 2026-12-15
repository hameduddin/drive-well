"""Fuel (or charging) stations near a route, from OpenStreetMap via the Overpass API."""

from __future__ import annotations

import hashlib
import math
import os
import re
import threading
import time
import urllib.parse
from dataclasses import dataclass

from . import cache, config, http
from .charging import FAST_KW, TYPICAL_FAST_KW
from .fuels import Requirement

_DC_SOCKET_RE = re.compile(r"socket:(type2_combo|type1_combo|ccs\w*|chademo|tesla_supercharger\w*|nacs|tesla_standard)")


def _kilowatts(text: str) -> list[float]:
    """'150 kW;50 kW' or '150000' -> kW figures."""
    out = []
    for number, unit in re.findall(r"(\d+(?:[.,]\d+)?)\s*(kW|kVA|W)?", str(text), re.I):
        value = float(number.replace(",", "."))
        value = value / 1000 if (unit or "").lower() == "w" or (not unit and value > 1000) else value
        if 1 <= value <= 2000:
            out.append(value)
    return out


@dataclass(frozen=True)
class Station:
    id: str
    name: str
    lat: float
    lon: float
    km: float          # distance along the route
    offset_m: float    # distance from the route
    tags: dict

    @property
    def dc_kw(self) -> float | None:
        """Charging station: its highest fast-charging power; 0 = slow only, None = the map doesn't say."""
        t = self.tags
        fast = [k for k in t if _DC_SOCKET_RE.fullmatch(k) and t[k] not in ("no", "0")]
        all_said = [kw for k, v in t.items() if k.endswith(":output") or k in ("maxpower", "charging_station:output") for kw in _kilowatts(v)]
        best = max(all_said, default=None)
        if best is not None and best >= FAST_KW:
            return best
        station_said = [kw for k in ("maxpower", "charging_station:output") if k in t for kw in _kilowatts(t[k])]
        if station_said:
            return 0.0
        dc_said = [kw for k, v in t.items() if k.endswith(":output") and _DC_SOCKET_RE.fullmatch(k[:-7]) for kw in _kilowatts(v)]
        unrated_dc = any(not _kilowatts(t.get(f"{k}:output", "")) for k in fast)
        is_supercharger = "supercharger" in (t.get("name", "") + t.get("brand", "")).lower()
        if unrated_dc or (is_supercharger and not dc_said):
            return TYPICAL_FAST_KW
        if best is not None:
            return 0.0
        return 0.0 if any(k.startswith("socket:") and ":" not in k[7:] for k in t) else None

    @property
    def tesla(self) -> bool:
        return "tesla" in " ".join(self.tags.get(k, "") for k in ("name", "brand", "operator", "network")).lower()

    def sells(self, req: Requirement) -> bool:
        t = self.tags
        if t.get("access") in ("private", "no", "permit"):
            return False
        if req.kind == "diesel":
            return t.get("fuel:diesel") != "no"
        if req.kind in ("lpg", "cng", "e85"):
            return t.get(f"fuel:{req.kind}") == "yes"
        if req.kind == "gasoline":
            octanes = {k: v for k, v in t.items() if k.startswith("fuel:octane_")}
            if octanes and all(v == "no" for v in octanes.values()):
                return False
            if req.min_ron and req.min_ron >= 95 and octanes:
                return any(v == "yes" and int(k.rsplit("_", 1)[1]) >= req.min_ron
                           for k, v in octanes.items() if k.rsplit("_", 1)[1].isdigit())
            return True
        return True


# A public Overpass server whose terms allow any project (https://overpass.private.coffee/). The main one, overpass-api.de,
# is "for use by the OSM community only", so Drive Well doesn't use it.
DEFAULT_SERVERS = ("https://overpass.private.coffee/api/interpreter",)


QUERY_TIMEOUT_S = 60
RETRY_AFTER_S = 5 * 60      # after a failed look-up, don't make every new estimate on this route wait for it again
NEXTGIS_KEYCHAIN_ITEM = "api-key.nextGISoverpass"  # macOS keychain item tried when NEXTGIS_OVERPASS_KEY isn't set
_nextgis_key_lock = threading.Lock()
_nextgis_key: list[str | None] = []


def nextgis_key() -> str | None:
    with _nextgis_key_lock:
        if not _nextgis_key:
            found = config.secret("DRIVEWELL_NEXTGIS_KEY") or config.secret("NEXTGIS_OVERPASS_KEY", NEXTGIS_KEYCHAIN_ITEM)
            item = os.environ.get("NEXTGIS_OVERPASS_KEY_KEYCHAIN_ITEM", NEXTGIS_KEYCHAIN_ITEM)
            if found is None and item and config.keychain_transient_failure(item):
                return None
            _nextgis_key.append(found)
        return _nextgis_key[0]


def _servers() -> list[str]:
    env = config.env("OVERPASS_URL")
    if env:
        return [u.strip() for u in env.split(",") if u.strip()]
    key = nextgis_key()  # NextGIS takes the key in the path, so this URL must never be printed
    own = [f"https://overpass.nextgis.com/{urllib.parse.quote(key, safe='')}/api/interpreter"] if key else []
    return own + list(DEFAULT_SERVERS)


def _hide_key(text: str) -> str:
    with _nextgis_key_lock:
        cached = _nextgis_key[0] if _nextgis_key else None
    keys = {k for k in (cached, os.environ.get("NEXTGIS_OVERPASS_KEY"), os.environ.get("DRIVEWELL_NEXTGIS_KEY")) if k}
    forms = {form for k in keys for form in (k, urllib.parse.quote(k, safe=""))}
    for form in sorted(forms, key=len, reverse=True):
        text = text.replace(form, "<key>")
    return text


def simplify(points: list[list[float]], tolerance_m: float = 150.0) -> list[list[float]]:
    """Drop points that lie within tolerance of the line through their neighbours (Douglas-Peucker).
    Overpass treats an "around" list as a line, so fewer points mean the same corridor and a much lighter query."""
    if len(points) < 3:
        return list(points)
    keep, todo = {0, len(points) - 1}, [(0, len(points) - 1)]
    while todo:
        lo, hi = todo.pop()
        if hi - lo < 2:
            continue
        line = [points[lo], points[hi]]
        far, off = max(((i, _closest(line, [0.0, 1.0], points[i][1], points[i][0], (0,))[1]) for i in range(lo + 1, hi)),
                       key=lambda x: x[1])
        if off > tolerance_m:
            keep.add(far)
            todo += [(lo, far), (far, hi)]
    return [points[i] for i in sorted(keep)]


def _query(query: str) -> dict:
    errors = []
    for url in _servers():
        try:
            data = http.post_form(url, {"data": query}, timeout=QUERY_TIMEOUT_S + 15, retries=1)
        except http.FetchError as e:
            errors.append(_hide_key(str(e)))
            continue
        if isinstance(data, dict) and "elements" in data:
            return data
        detail = (data.get("error") or data.get("remark")) if isinstance(data, dict) else None
        detail = detail or "no elements in the answer"
        errors.append(_hide_key(f"{urllib.parse.urlsplit(url).netloc}: {str(detail)[:120]}"))
    raise http.FetchError("no Overpass server answered (" + "; ".join(errors) + ")")


def _xy(lon: float, lat: float, lat0: float) -> tuple[float, float]:
    """Local equirectangular metres (good enough within a few km)."""
    return lon * 111_320 * math.cos(math.radians(lat0)), lat * 110_540


def cumulative_km(geometry: list[list[float]]) -> list[float]:
    out, total = [0.0], 0.0
    for (lon1, lat1), (lon2, lat2) in zip(geometry, geometry[1:]):
        total += haversine_km(lat1, lon1, lat2, lon2)
        out.append(total)
    return out


def haversine_km(lat1, lon1, lat2, lon2) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * 6371.0088 * math.asin(math.sqrt(min(1.0, max(0.0, a))))


def sample(geometry: list[list[float]], cum: list[float], max_points: int = 1200) -> list[list[float]]:
    step = max(1.0, cum[-1] / max_points)
    out, next_km = [], 0.0
    for pt, km in zip(geometry, cum):
        if km >= next_km:
            out.append(pt)
            next_km = km + step
    if out[-1] is not geometry[-1]:
        out.append(geometry[-1])
    return out


def project(geometry: list[list[float]], cum: list[float], lat: float, lon: float) -> tuple[float, float]:
    """(km along the route, metres off it): the closest point on any route segment, found via a grid index."""
    index = _grid(geometry)
    cy, cx = int(math.floor(lat / CELL)), int(math.floor(lon / CELL))
    near = {i for dy in (-1, 0, 1) for dx in (-1, 0, 1) for i in index.get((cy + dy, cx + dx), ())}
    best = _closest(geometry, cum, lat, lon, near)
    if best[1] == float("inf"):  # nothing within a few km: check every segment
        best = _closest(geometry, cum, lat, lon, range(len(geometry) - 1))
    return best


def _closest(geometry, cum, lat, lon, indices) -> tuple[float, float]:
    best_d, best_km = float("inf"), 0.0
    px, py = _xy(lon, lat, lat)
    for i in indices:
        (lon1, lat1), (lon2, lat2) = geometry[i], geometry[i + 1]
        ax, ay = _xy(lon1, lat1, lat)
        bx, by = _xy(lon2, lat2, lat)
        vx, vy = bx - ax, by - ay
        seg2 = vx * vx + vy * vy
        t = 0.0 if seg2 == 0 else max(0.0, min(1.0, ((px - ax) * vx + (py - ay) * vy) / seg2))
        d = math.hypot(ax + t * vx - px, ay + t * vy - py)
        if d < best_d:
            best_d, best_km = d, cum[i] + t * (cum[i + 1] - cum[i])
    return best_km, best_d


CELL = 0.02  # degrees (~2 km)
_grids_lock = threading.Lock()
_grids: dict[int, tuple[list, dict]] = {}


def _grid(geometry: list[list[float]]) -> dict:
    """cell -> indices of the route segments passing through or near it."""
    with _grids_lock:
        hit = _grids.get(id(geometry))
        if hit and hit[0] is geometry:
            return hit[1]
    g: dict = {}
    for i, ((lon1, lat1), (lon2, lat2)) in enumerate(zip(geometry, geometry[1:])):
        steps = max(1, int(max(abs(lat2 - lat1), abs(lon2 - lon1)) / (CELL / 2)) + 1)
        for k in range(steps + 1):
            lat, lon = lat1 + (lat2 - lat1) * k / steps, lon1 + (lon2 - lon1) * k / steps
            g.setdefault((int(math.floor(lat / CELL)), int(math.floor(lon / CELL))), set()).add(i)
    with _grids_lock:
        _grids.clear()
        _grids[id(geometry)] = (geometry, g)
    return g


_latest_lock = threading.Lock()
_latest: tuple | None = None      # planning an electric car's trip asks for the same stations several times


def along_route(geometry: list[list[float]], electric: bool = False, radius_m: int = 800) -> list[Station]:
    global _latest
    with _latest_lock:
        hit = _latest
        if hit and hit[0] is geometry and hit[1:3] == (electric, radius_m):
            return list(hit[3])
    found = _along_route(geometry, electric, radius_m)
    with _latest_lock:
        _latest = (geometry, electric, radius_m, found)
    return list(found)


def _along_route(geometry: list[list[float]], electric: bool, radius_m: int) -> list[Station]:
    if len(geometry) < 2:
        return []
    cum = cumulative_km(geometry)
    pts = simplify(sample(geometry, cum))
    amenity = "charging_station" if electric else "fuel"
    coords = ",".join(f"{lat:.5f},{lon:.5f}" for lon, lat in pts)
    query = f'[out:json][timeout:{QUERY_TIMEOUT_S}];nwr["amenity"="{amenity}"](around:{radius_m},{coords});out center tags;'
    name = hashlib.sha1(query.encode()).hexdigest()[:16]

    def ask():
        failed = cache.read(f"nostations-{name}")
        if failed and time.time() - failed[0] < RETRY_AFTER_S:
            raise http.FetchError(failed[1])
        cache.prune("nostations-", RETRY_AFTER_S)
        cache.maybe_prune("stations-", 7 * cache.DAY)
        try:
            return _query(query)
        except http.FetchError as e:
            cache.write(f"nostations-{name}", str(e))
            raise
    data = cache.cached(f"stations-{name}", 7 * cache.DAY, ask)
    out = []
    for el in (data or {}).get("elements", []):
        center = el.get("center") or {}
        lat = el["lat"] if el.get("lat") is not None else center.get("lat")
        lon = el["lon"] if el.get("lon") is not None else center.get("lon")
        if lat is None or lon is None:
            continue
        km, off = project(geometry, cum, float(lat), float(lon))
        if off > radius_m * 1.5:
            continue
        tags = el.get("tags") or {}
        name = tags.get("name") or tags.get("brand") or tags.get("operator") or ("charging station" if electric else "fuel station")
        if tags.get("brand") and tags.get("name") and tags["brand"] not in tags["name"]:
            name = f"{tags['brand']} {tags['name']}"
        out.append(Station(f"{el.get('type', 'n')}/{el.get('id')}", name, float(lat), float(lon), km, off, tags))
    return sorted(out, key=lambda s: s.km)
