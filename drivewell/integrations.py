"""Maps & navigation integrations: 1-click deep links, GPX/KML/ICS/summary exports, and map URL import.

Everything runs with the Python standard library only. Long map URLs are parsed 100% locally.
Short map links (maps.app.goo.gl, goo.gl/maps, maps.apple) optionally inspect HTTP 3xx Location
headers without downloading or scraping HTML, and fail gracefully if offline or blocked.
"""

from __future__ import annotations

from http import client as http_client
import ipaddress
import json
import math
import re
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta, timezone
from typing import Any

from . import charging, http, units

GOOGLE_MAX_WAYPOINTS = 9
GOOGLE_MAX_URL_LEN = 2048
APPLE_MAX_WAYPOINTS = 14
APPLE_MAX_URL_LEN = 4096
SHORT_LINK_TIMEOUT_S = 6.0
SHORT_LINK_MAX_HOPS = 5
MAX_STOPS = 50

_GOOGLE_HOST_RE = re.compile(r"^(?:(?:www|maps|m)\.)?google\.[a-z]{2,3}(?:\.[a-z]{2})?$")
_APPLE_HOST_RE = re.compile(r"^(?:beta\.)?maps\.apple\.com$")
_COORD_RE = re.compile(r"^\s*([+-]?\d+(?:\.\d+)?)\s*,\s*([+-]?\d+(?:\.\d+)?)\s*$")
_AT_VIEW_RE = re.compile(r"^@([+-]?\d+(?:\.\d+)?),([+-]?\d+(?:\.\d+)?)(?:,|$)")
_DATA_DIR_COORD_RE = re.compile(r"!1d([+-]?\d+(?:\.\d+)?)!2d([+-]?\d+(?:\.\d+)?)")
_DATA_PLACE_COORD_RE = re.compile(r"!3d([+-]?\d+(?:\.\d+)?)!4d([+-]?\d+(?:\.\d+)?)")


class ShortLinkError(ValueError):
    """A shortened map link could not be expanded automatically."""


def _short_link_error(reason: str) -> ShortLinkError:
    return ShortLinkError(
        f"Couldn't expand that short map link ({reason}). "
        "Open the link in your browser, then copy and paste the full address bar URL instead."
    )


# ---- shared result helpers

def _finite(x: Any) -> float | None:
    if isinstance(x, bool):
        return None
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def _valid_coords(lat: Any, lon: Any) -> tuple[float, float] | None:
    la, lo = _finite(lat), _finite(lon)
    if la is None or lo is None or not (-90.0 <= la <= 90.0 and -180.0 <= lo <= 180.0):
        return None
    return la, lo


def _require_result(result: Any) -> dict:
    """Validate the top-level and nested container types of an export result."""
    if not isinstance(result, dict):
        raise ValueError("'result' must be a JSON object")
    for key in ("cost", "energy", "fuel", "plug_in", "time", "consumption", "emissions", "bike", "ferries", "stop_times"):
        val = result.get(key)
        if val is not None and not isinstance(val, dict):
            raise ValueError(f"'{key}' must be a JSON object")
    for key in ("stops", "stop_points", "fills", "legs", "weather", "cars", "geometry"):
        val = result.get(key)
        if val is not None and not isinstance(val, list):
            raise ValueError(f"'{key}' must be a list")
    for key in ("legs", "fills"):
        for item in result.get(key) or []:
            if not isinstance(item, dict):
                raise ValueError(f"each item in '{key}' must be a JSON object")
    cost = result.get("cost")
    if isinstance(cost, dict) and cost.get("currency") is not None and not isinstance(cost["currency"], str):
        raise ValueError("'cost.currency' must be a string")
    return result


def _req_finite(value: Any, name: str) -> float:
    num = _finite(value)
    if num is None:
        raise ValueError(f"'{name}' must be a finite number")
    return num


def _parse_coord_text(text: str) -> tuple[float, float] | None:
    m = _COORD_RE.match(text or "")
    if not m:
        return None
    return _valid_coords(m.group(1), m.group(2))


def _coord_str(lat: float, lon: float) -> str:
    return f"{lat:.6f},{lon:.6f}"


def _stops_of(result: dict) -> list[dict]:
    """Extract normalized stop dicts from either an estimate or compare result."""
    raw = result.get("stops") or []
    if raw and isinstance(raw[0], dict):
        stops = raw
    else:
        stops = result.get("stop_points") or []
    out: list[dict] = []
    for s in stops:
        if not isinstance(s, dict):
            continue
        coords = _valid_coords(s.get("lat"), s.get("lon"))
        label = str(s.get("name") or s.get("address") or s.get("query") or "").strip()
        if not label and coords:
            label = _coord_str(*coords)
        entry: dict[str, Any] = {
            "label": label,
            "address": str(s.get("address") or label).strip(),
            "query": str(s.get("query") or label).strip(),
            "lat": coords[0] if coords else None,
            "lon": coords[1] if coords else None,
            "kind": "stop",
        }
        if entry["label"] or coords:
            out.append(entry)
    return out


def _geo_fills_of(result: dict) -> list[dict]:
    """Planned fuel or charging fills that have valid coordinates."""
    out: list[dict] = []
    for f in result.get("fills") or []:
        if not isinstance(f, dict):
            continue
        coords = _valid_coords(f.get("lat"), f.get("lon"))
        if not coords:
            continue
        label = str(f.get("at") or f.get("where") or _coord_str(*coords)).strip()
        out.append({
            "label": label,
            "address": label,
            "lat": coords[0],
            "lon": coords[1],
            "distance": _finite(f.get("distance")),
            "kind": "charging" if _is_charging_fill(result, f) else "fuel",
            "fill": f,
        })
    return out


def _is_charging_fill(result: dict, fill: dict) -> bool:
    if fill.get("charger_kw") is not None or fill.get("minutes") is not None:
        return True
    return _is_electric(result)


def _is_bicycle(result: dict) -> bool:
    if result.get("vehicle_kind") == "bicycle" or result.get("bike"):
        return True
    fuel = result.get("fuel")
    if isinstance(fuel, dict) and fuel.get("kind") == "carbs":
        return True
    energy = result.get("energy")
    return isinstance(energy, dict) and energy.get("unit") == "kcal"


def _is_electric(result: dict) -> bool:
    fuel = result.get("fuel")
    if isinstance(fuel, dict) and fuel.get("kind") == "electricity":
        return True
    energy = result.get("energy")
    if isinstance(energy, dict) and energy.get("unit") == "kWh":
        return True
    return bool(result.get("charging"))


def _is_electric_or_phev(result: dict) -> bool:
    if _is_electric(result) or result.get("plug_in"):
        return True
    for car in result.get("cars") or []:
        if not isinstance(car, dict):
            continue
        if car.get("charging") or car.get("battery_kwh"):
            return True
        energy = car.get("energy")
        if isinstance(energy, dict) and energy.get("unit") == "kWh":
            return True
    return False


def _same_point(a: dict, b: dict) -> bool:
    if a.get("lat") is None or b.get("lat") is None:
        return False
    return abs(a["lat"] - b["lat"]) < 0.0005 and abs(a["lon"] - b["lon"]) < 0.0005


def _route_points(result: dict, include_fills: bool = False) -> list[dict]:
    """Ordered points along the trip, including round-trip return and optional fills in route order."""
    stops = _stops_of(result)
    if len(stops) < 2:
        return stops
    path = list(stops)
    if result.get("round_trip") and not _same_point(path[0], path[-1]):
        path.append(dict(path[0]))
    if not include_fills:
        return path

    fills = _geo_fills_of(result)
    if not fills:
        return path

    legs = result.get("legs") or []
    if isinstance(legs, list) and len(legs) == len(path) - 1 and all(isinstance(lg, dict) and _finite(lg.get("distance")) is not None for lg in legs):
        stop_dist = [0.0]
        for lg in legs:
            stop_dist.append(stop_dist[-1] + float(lg["distance"]))
        total_dist = stop_dist[-1]
        ordered: list[tuple[float, int, dict]] = [(d, 0, pt) for d, pt in zip(stop_dist, path)]
        for idx, fill in enumerate(fills):
            fd = fill["distance"]
            if fd is None:
                continue
            if (fd <= 0.0 or (total_dist > 0 and fd >= total_dist)) and any(_same_point(fill, p) for p in path):
                continue
            if any(_same_point(fill, p) for d, _, p in ordered if abs(d - fd) < 1.0):
                continue
            ordered.append((max(0.001, min(fd, max(total_dist - 0.001, 0.001))), 1 + idx, fill))
        ordered.sort(key=lambda item: (item[0], item[1]))
        return [pt for _, _, pt in ordered]

    # Fallback when leg distances aren't available: insert non-duplicate fills before final destination.
    mid_fills = [
        f for f in sorted(fills, key=lambda x: x["distance"] if x["distance"] is not None else math.inf)
        if not _same_point(f, path[0]) and not _same_point(f, path[-1])
    ]
    return [*path[:-1], *mid_fills, path[-1]]


def _point_param(pt: dict) -> str:
    if pt.get("lat") is not None and pt.get("lon") is not None:
        return _coord_str(pt["lat"], pt["lon"])
    return pt.get("address") or pt.get("label") or pt.get("query") or ""


def _avoid_ferries(result: dict) -> bool:
    ferries = result.get("ferries")
    if isinstance(ferries, dict) and ferries.get("allowed") is False:
        return True
    return bool(result.get("no_ferries"))


def _trip_title(result: dict) -> str:
    stops = _stops_of(result)
    if len(stops) >= 2:
        suffix = " (round trip)" if result.get("round_trip") else ""
        return f"{stops[0]['label']} to {stops[-1]['label']}{suffix}"
    if stops:
        return stops[0]["label"]
    return "Drive Well Trip"


def _fmt_duration(seconds: float | None) -> str:
    secs = max(0, round(float(seconds or 0)))
    hours, rem = divmod(secs, 3600)
    minutes = round(rem / 60)
    if minutes == 60:
        hours += 1
        minutes = 0
    if hours and minutes:
        return f"{hours}h {minutes}m"
    if hours:
        return f"{hours}h"
    return f"{minutes}m"


# ---- 1-click export URLs

def google_maps_url(result: dict, include_fills: bool = False) -> dict:
    """Official Google Maps Directions URL (`api=1`), enforcing the 9-waypoint and 2048-char limits."""
    pts = _route_points(result, include_fills=include_fills)
    if len(pts) < 2:
        return {"url": None, "waypoints": 0, "truncated": False, "note": "Needs at least a start and destination to build a map link."}

    origin = _point_param(pts[0])
    destination = _point_param(pts[-1])
    all_wpts = [_point_param(p) for p in pts[1:-1]]
    avoid = ["ferries"] if _avoid_ferries(result) else []

    def _build(wpts: list[str]) -> str:
        params: list[tuple[str, str]] = [
            ("api", "1"),
            ("origin", origin),
            ("destination", destination),
        ]
        if wpts:
            params.append(("waypoints", "|".join(wpts)))
        params.append(("travelmode", "bicycling" if _is_bicycle(result) else "driving"))
        if avoid:
            params.append(("avoid", ",".join(avoid)))
        return "https://www.google.com/maps/dir/?" + urllib.parse.urlencode(params)

    kept = list(all_wpts[:GOOGLE_MAX_WAYPOINTS])
    count_trimmed = len(all_wpts) > GOOGLE_MAX_WAYPOINTS
    len_trimmed = False
    url = _build(kept)
    while kept and len(url) > GOOGLE_MAX_URL_LEN:
        kept.pop()
        len_trimmed = True
        url = _build(kept)

    truncated = count_trimmed or len_trimmed
    note: str | None = None
    if len_trimmed:
        note = (
            f"Trimmed to {len(kept)} of {len(all_wpts)} intermediate stops to fit Google Maps' "
            f"{GOOGLE_MAX_URL_LEN:,}-character URL limit; export GPX or KML for the full route."
        )
    elif count_trimmed:
        note = (
            f"Google Maps links support up to {GOOGLE_MAX_WAYPOINTS} intermediate stops "
            f"({len(kept)} of {len(all_wpts)} included); export GPX or KML for the full route."
        )
    return {"url": url, "waypoints": len(kept), "truncated": truncated, "note": note}


def apple_maps_url(result: dict, include_fills: bool = False) -> dict:
    """Modern Apple Maps unified directions URL (`/directions` with repeated `waypoint` params)."""
    pts = _route_points(result, include_fills=include_fills)
    if len(pts) < 2:
        return {"url": None, "waypoints": 0, "truncated": False, "note": "Needs at least a start and destination to build a map link."}

    source = _point_param(pts[0])
    destination = _point_param(pts[-1])
    all_wpts = [_point_param(p) for p in pts[1:-1]]

    def _build(wpts: list[str]) -> str:
        params: list[tuple[str, str]] = [("source", source), ("destination", destination)]
        params.extend(("waypoint", wp) for wp in wpts)
        params.append(("mode", "cycling" if _is_bicycle(result) else "driving"))
        return "https://maps.apple.com/directions?" + urllib.parse.urlencode(params)

    kept = list(all_wpts[:APPLE_MAX_WAYPOINTS])
    count_trimmed = len(all_wpts) > APPLE_MAX_WAYPOINTS
    len_trimmed = False
    url = _build(kept)
    while kept and len(url) > APPLE_MAX_URL_LEN:
        kept.pop()
        len_trimmed = True
        url = _build(kept)

    truncated = count_trimmed or len_trimmed
    note: str | None = None
    if truncated:
        note = (
            f"Trimmed to {len(kept)} of {len(all_wpts)} intermediate stops for Apple Maps; "
            "export GPX or KML for the full route."
        )
    return {"url": url, "waypoints": len(kept), "truncated": truncated, "note": note}


def waze_url(lat: float, lon: float, label: str = "") -> str:
    """Waze Universal Link to navigate to a single coordinate pin."""
    coords = _valid_coords(lat, lon)
    if not coords:
        raise ValueError(f"invalid coordinates for Waze link: ({lat}, {lon})")
    la, lo = coords
    parts = [f"ll={la:.6f},{lo:.6f}"]
    clean = (label or "").strip()
    if clean:
        parts.append(f"q={urllib.parse.quote(clean, safe='')}")
    parts.append("navigate=yes")
    return "https://waze.com/ul?" + "&".join(parts)


def abrp_url(result: dict) -> str | None:
    """A Better Routeplanner multi-stop deep link (`destinations=[...]`)."""
    pts = [p for p in _route_points(result, include_fills=False) if p.get("lat") is not None and p.get("lon") is not None]
    if len(pts) < 2:
        return None
    dests = [
        {"lat": round(p["lat"], 6), "lon": round(p["lon"], 6), **({"name": p["label"]} if p.get("label") else {})}
        for p in pts
    ]
    encoded = urllib.parse.quote(json.dumps(dests, ensure_ascii=False, separators=(",", ":")), safe="")
    return f"https://abetterrouteplanner.com/?destinations={encoded}"


def plugshare_url(lat: float, lon: float) -> str:
    """PlugShare map link centered on a charging stop."""
    coords = _valid_coords(lat, lon)
    if not coords:
        raise ValueError(f"invalid coordinates for PlugShare link: ({lat}, {lon})")
    la, lo = coords
    return f"https://www.plugshare.com/view/map?latitude={la:.6f}&longitude={lo:.6f}&spanLat=0.1&spanLng=0.1"


def osm_url(result: dict) -> str | None:
    """2-point OpenStreetMap directions link between the trip's start and final stop."""
    stops = [s for s in _stops_of(result) if s.get("lat") is not None and s.get("lon") is not None]
    if len(stops) < 2:
        return None
    start, end = stops[0], stops[-1]
    return (
        f"https://www.openstreetmap.org/directions?"
        f"from={start['lat']:.6f},{start['lon']:.6f}&to={end['lat']:.6f},{end['lon']:.6f}"
    )


def export_links(result: dict) -> dict:
    """Structured bundle of all applicable navigation and charger deep links for a trip result."""
    _require_result(result)
    fills = _geo_fills_of(result)
    has_fills = bool(fills)
    full_pts = _route_points(result, include_fills=True)
    waze_stops = [
        {
            "label": p["label"],
            "kind": p["kind"],
            "lat": p["lat"],
            "lon": p["lon"],
            "url": waze_url(p["lat"], p["lon"], p["label"]),
        }
        for p in full_pts[1:]
        if p.get("lat") is not None and p.get("lon") is not None
    ]
    single_waze = waze_stops[0]["url"] if len(waze_stops) == 1 else None
    plugshare = [
        {
            "label": f["label"],
            "where": f["fill"].get("where"),
            "lat": f["lat"],
            "lon": f["lon"],
            "url": plugshare_url(f["lat"], f["lon"]),
        }
        for f in fills
        if f["kind"] == "charging"
    ]
    return {
        "google_maps": google_maps_url(result, include_fills=False),
        "google_maps_with_stops": google_maps_url(result, include_fills=True) if has_fills else None,
        "apple_maps": apple_maps_url(result, include_fills=False),
        "apple_maps_with_stops": apple_maps_url(result, include_fills=True) if has_fills else None,
        "waze": {"url": single_waze, "stops": waze_stops},
        "abrp": abrp_url(result) if _is_electric_or_phev(result) else None,
        "osm": osm_url(result),
        "plugshare": plugshare,
    }


# ---- file exports (GPX 1.1, KML 2.2, ICS RFC 5545, shareable summary)

def _fill_desc(result: dict, fill: dict) -> str:
    energy = result.get("energy") or {}
    cost_info = result.get("cost") or {}
    unit = str(energy.get("unit") or "") if isinstance(energy, dict) else ""
    currency = cost_info.get("currency") if isinstance(cost_info, dict) else None
    parts: list[str] = []
    if fill.get("where"):
        parts.append(f"At {fill['where']}")
    if fill.get("bought") is not None:
        bought = _req_finite(fill["bought"], "fill.bought")
        parts.append(f"Add {bought:g} {unit}".strip())
    if fill.get("charger_kw"):
        charger_kw = _req_finite(fill["charger_kw"], "fill.charger_kw")
        parts.append(f"{charger_kw:g} kW")
    if fill.get("minutes") is not None:
        mins = _req_finite(fill["minutes"], "fill.minutes")
        parts.append(f"~{mins:g} min charging")
    if fill.get("cost") is not None:
        fill_cost = _req_finite(fill["cost"], "fill.cost")
        parts.append(units.money(fill_cost, currency))
    return " · ".join(parts)


def to_gpx(result: dict) -> str:
    """Export a trip result as valid GPX 1.1 XML (`<wpt>`, `<rte>/<rtept>`, and `<trk>/<trkseg>/<trkpt>`)."""
    _require_result(result)
    title = _trip_title(result)
    gpx = ET.Element(
        "gpx",
        {
            "version": "1.1",
            "creator": "Drive Well",
            "xmlns": "http://www.topografix.com/GPX/1/1",
            "xmlns:xsi": "http://www.w3.org/2001/XMLSchema-instance",
            "xsi:schemaLocation": "http://www.topografix.com/GPX/1/1 http://www.topografix.com/GPX/1/1/gpx.xsd",
        },
    )
    meta = ET.SubElement(gpx, "metadata")
    ET.SubElement(meta, "name").text = title
    ET.SubElement(meta, "desc").text = _short_meta_desc(result)

    stops = [s for s in _stops_of(result) if s.get("lat") is not None and s.get("lon") is not None]
    fills = _geo_fills_of(result)

    for s in stops:
        wpt = ET.SubElement(gpx, "wpt", {"lat": f"{s['lat']:.6f}", "lon": f"{s['lon']:.6f}"})
        ET.SubElement(wpt, "name").text = s["label"]
        if s.get("address") and s["address"] != s["label"]:
            ET.SubElement(wpt, "desc").text = s["address"]
        ET.SubElement(wpt, "type").text = "stop"

    for f in fills:
        wpt = ET.SubElement(gpx, "wpt", {"lat": f"{f['lat']:.6f}", "lon": f"{f['lon']:.6f}"})
        ET.SubElement(wpt, "name").text = f["label"]
        desc = _fill_desc(result, f["fill"])
        if desc:
            ET.SubElement(wpt, "desc").text = desc
        ET.SubElement(wpt, "type").text = f["kind"]

    route_pts = [p for p in _route_points(result, include_fills=True) if p.get("lat") is not None and p.get("lon") is not None]
    if route_pts:
        rte = ET.SubElement(gpx, "rte")
        ET.SubElement(rte, "name").text = title
        for p in route_pts:
            rtept = ET.SubElement(rte, "rtept", {"lat": f"{p['lat']:.6f}", "lon": f"{p['lon']:.6f}"})
            ET.SubElement(rtept, "name").text = p["label"]

    geom = result.get("geometry")
    if isinstance(geom, list) and len(geom) >= 2:
        trk = ET.SubElement(gpx, "trk")
        ET.SubElement(trk, "name").text = title
        seg = ET.SubElement(trk, "trkseg")
        for pt in geom:
            if isinstance(pt, (list, tuple)) and len(pt) >= 2:
                coords = _valid_coords(pt[1], pt[0])  # geometry is [lon, lat]
                if coords:
                    ET.SubElement(seg, "trkpt", {"lat": f"{coords[0]:.6f}", "lon": f"{coords[1]:.6f}"})

    ET.indent(gpx, space="  ")
    return '<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(gpx, encoding="unicode") + "\n"


def to_kml(result: dict) -> str:
    """Export a trip result as valid KML 2.2 XML (`<Placemark><Point>` and `<Placemark><LineString>`)."""
    _require_result(result)
    title = _trip_title(result)
    kml = ET.Element("kml", {"xmlns": "http://www.opengis.net/kml/2.2"})
    doc = ET.SubElement(kml, "Document")
    ET.SubElement(doc, "name").text = title
    ET.SubElement(doc, "description").text = _short_meta_desc(result)

    style = ET.SubElement(doc, "Style", {"id": "routeLine"})
    ls_style = ET.SubElement(style, "LineStyle")
    ET.SubElement(ls_style, "color").text = "ffd97706"
    ET.SubElement(ls_style, "width").text = "4"

    for s in _stops_of(result):
        if s.get("lat") is None or s.get("lon") is None:
            continue
        pm = ET.SubElement(doc, "Placemark")
        ET.SubElement(pm, "name").text = s["label"]
        if s.get("address") and s["address"] != s["label"]:
            ET.SubElement(pm, "description").text = s["address"]
        pt = ET.SubElement(pm, "Point")
        ET.SubElement(pt, "coordinates").text = f"{s['lon']:.6f},{s['lat']:.6f},0"

    for f in _geo_fills_of(result):
        pm = ET.SubElement(doc, "Placemark")
        ET.SubElement(pm, "name").text = f["label"]
        desc = _fill_desc(result, f["fill"])
        if desc:
            ET.SubElement(pm, "description").text = desc
        pt = ET.SubElement(pm, "Point")
        ET.SubElement(pt, "coordinates").text = f"{f['lon']:.6f},{f['lat']:.6f},0"

    geom = result.get("geometry")
    if isinstance(geom, list) and len(geom) >= 2:
        coord_parts = []
        for pt in geom:
            if isinstance(pt, (list, tuple)) and len(pt) >= 2:
                coords = _valid_coords(pt[1], pt[0])  # geometry is [lon, lat]
                if coords:
                    coord_parts.append(f"{coords[1]:.6f},{coords[0]:.6f},0")
        if len(coord_parts) >= 2:
            pm = ET.SubElement(doc, "Placemark")
            ET.SubElement(pm, "name").text = f"{title} - Route"
            ET.SubElement(pm, "styleUrl").text = "#routeLine"
            ls = ET.SubElement(pm, "LineString")
            ET.SubElement(ls, "tessellate").text = "1"
            ET.SubElement(ls, "coordinates").text = " ".join(coord_parts)

    ET.indent(kml, space="  ")
    return '<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(kml, encoding="unicode") + "\n"


def _short_meta_desc(result: dict) -> str:
    bits: list[str] = []
    if result.get("vehicle"):
        bits.append(str(result["vehicle"]))
    if result.get("distance") is not None and result.get("distance_unit"):
        dist = _req_finite(result["distance"], "distance")
        bits.append(f"{dist:g} {result['distance_unit']}")
    cost = result.get("total_cost")
    cost_info = result.get("cost") or {}
    currency = cost_info.get("currency") if isinstance(cost_info, dict) else None
    if cost is not None:
        bits.append(units.money(_req_finite(cost, "total_cost"), currency))
    return " · ".join(bits) or "Planned with Drive Well"


def _parse_depart(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value
    if not isinstance(value, str) or not value.strip():
        return None
    s = value.strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        return datetime.fromisoformat(s)
    except ValueError:
        return None


def _result_depart(result: dict, depart: str | datetime | None = None) -> datetime | None:
    for candidate in (depart, result.get("depart")):
        dt = _parse_depart(candidate)
        if dt is not None:
            return dt
    for row in result.get("weather") or []:
        if isinstance(row, dict) and row.get("time"):
            dt = _parse_depart(row["time"])
            if dt is not None:
                return dt
    return None


def _ics_escape(text: str) -> str:
    return (
        str(text)
        .replace("\\", "\\\\")
        .replace("\r\n", "\n")
        .replace("\r", "\n")
        .replace("\n", "\\n")
        .replace(",", "\\,")
        .replace(";", "\\;")
    )


def _ics_fold(line: str) -> str:
    """RFC 5545 Section 3.1 line folding at 75 octets."""
    raw = line.encode("utf-8")
    if len(raw) <= 75:
        return line
    chunks: list[str] = []
    cur = bytearray()
    limit = 75
    for ch in line:
        b = ch.encode("utf-8")
        if cur and len(cur) + len(b) > limit:
            chunks.append(cur.decode("utf-8"))
            cur = bytearray(b" " + b)
            limit = 75
        else:
            cur.extend(b)
    if cur:
        chunks.append(cur.decode("utf-8"))
    return "\r\n".join(chunks)


def _ics_dt(dt: datetime) -> str:
    if dt.tzinfo is not None:
        return dt.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return dt.strftime("%Y%m%dT%H%M%S")


def to_ics(result: dict, *, depart: str | datetime | None = None) -> str:
    """Export a trip result as a valid RFC 5545 `.ics` calendar."""
    _require_result(result)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    start_dt = _result_depart(result, depart=depart)
    title = _trip_title(result)
    stops = _stops_of(result)
    legs = result.get("legs") or []
    fills = result.get("fills") or []
    time_info = result.get("time") or {}
    summary_text = to_summary(result, markdown=False)

    events: list[dict[str, Any]] = []

    is_bike = _is_bicycle(result)
    leg_verb = "Ride" if is_bike else "Drive"
    if start_dt is None:
        today = date.today()
        fallback_note = f"No departure time was set; add a departure time to schedule individual {'cycling' if is_bike else 'driving'} legs and stops."
        events.append({
            "uid": "trip-unscheduled@drivewell.local",
            "all_day": today,
            "summary": f"{'Bike ride' if is_bike else 'Road trip'}: {title}",
            "location": stops[0]["address"] if stops else "",
            "description": f"{fallback_note}\n\n{summary_text}",
            "geo": (stops[0]["lat"], stops[0]["lon"]) if stops and stops[0].get("lat") is not None else None,
        })
    else:
        cursor = start_dt
        if stops:
            events.append({
                "uid": f"depart-{_ics_dt(cursor)}@drivewell.local",
                "start": cursor,
                "end": cursor,
                "summary": f"Depart: {stops[0]['label']}",
                "location": stops[0]["address"],
                "description": summary_text,
                "geo": (stops[0]["lat"], stops[0]["lon"]) if stops[0].get("lat") is not None else None,
            })

        if legs:
            # Determine timed stop durations for intermediate stops (between leg i and leg i+1).
            intermediate_count = max(0, len(legs) - 1)
            stop_secs_by_idx: dict[int, float] = {}
            explicit_stop_times = result.get("stop_times")
            if isinstance(explicit_stop_times, dict):
                for k, v in explicit_stop_times.items():
                    fv = _finite(v)
                    if fv and fv > 0:
                        stop_secs_by_idx[int(k)] = fv
            elif intermediate_count and _finite(time_info.get("stops_s")):
                total_stop_s = float(time_info["stops_s"])
                if total_stop_s > 0:
                    each = total_stop_s / intermediate_count
                    for idx in range(1, intermediate_count + 1):
                        stop_secs_by_idx[idx] = each

            cum_dist = 0.0
            used_fills: set[int] = set()
            for leg_i, leg in enumerate(legs):
                leg_dist = float(_finite(leg.get("distance")) or 0.0)
                leg_dur = float(_finite(leg.get("duration_s")) or 0.0)
                leg_end_dist = cum_dist + leg_dist
                leg_from = str(leg.get("from") or (stops[leg_i]["label"] if leg_i < len(stops) else "Start"))
                leg_to = str(leg.get("to") or (stops[leg_i + 1]["label"] if leg_i + 1 < len(stops) else "Destination"))

                # Match planned fills occurring on this leg.
                leg_fills: list[tuple[float, int, dict]] = []
                for fi, f in enumerate(fills):
                    if fi in used_fills or not isinstance(f, dict):
                        continue
                    fd = _finite(f.get("distance"))
                    if fd is None:
                        continue
                    in_leg = (cum_dist <= fd <= leg_end_dist) if leg_i == len(legs) - 1 else (cum_dist <= fd < leg_end_dist)
                    if in_leg:
                        used_fills.add(fi)
                        leg_fills.append((fd, fi, f))
                leg_fills.sort(key=lambda item: item[0])

                if not leg_fills:
                    end_dt = cursor + timedelta(seconds=leg_dur)
                    unit = result.get("distance_unit") or "km"
                    events.append({
                        "uid": f"leg-{leg_i + 1}-{_ics_dt(cursor)}@drivewell.local",
                        "start": cursor,
                        "end": end_dt,
                        "summary": f"{leg_verb}: {leg_from} to {leg_to}",
                        "location": leg_to,
                        "description": f"{leg_dist:g} {unit} · {_fmt_duration(leg_dur)}",
                        "geo": None,
                    })
                    cursor = end_dt
                else:
                    sub_dist = cum_dist
                    sub_from = leg_from
                    unit = result.get("distance_unit") or "km"
                    for fd, fi, f in leg_fills:
                        part_dist = max(0.0, fd - sub_dist)
                        frac = (part_dist / leg_dist) if leg_dist > 0 else 0.0
                        part_dur = leg_dur * frac
                        if part_dur > 0:
                            end_dt = cursor + timedelta(seconds=part_dur)
                            events.append({
                                "uid": f"leg-{leg_i + 1}-to-fill-{fi + 1}-{_ics_dt(cursor)}@drivewell.local",
                                "start": cursor,
                                "end": end_dt,
                                "summary": f"{leg_verb}: {sub_from} to {f.get('at') or 'stop'}",
                                "location": str(f.get("at") or ""),
                                "description": f"{part_dist:.1f} {unit} · {_fmt_duration(part_dur)}",
                                "geo": None,
                            })
                            cursor = end_dt

                        is_charge = _is_charging_fill(result, f)
                        mins = _finite(f.get("minutes"))
                        stop_mins = (mins + charging.STOP_MINUTES) if (is_charge and mins is not None) else (10.0 if not is_charge else 20.0)
                        fill_end = cursor + timedelta(seconds=stop_mins * 60)
                        kind_label = "Snack stop" if is_bike else ("Charge" if is_charge else "Refuel")
                        coords = _valid_coords(f.get("lat"), f.get("lon"))
                        events.append({
                            "uid": f"fill-{fi + 1}-{_ics_dt(cursor)}@drivewell.local",
                            "start": cursor,
                            "end": fill_end,
                            "summary": f"{kind_label}: {f.get('at') or f.get('where') or 'Planned stop'}",
                            "location": str(f.get("at") or ""),
                            "description": _fill_desc(result, f) or f"Planned {kind_label.lower()} stop",
                            "geo": coords,
                        })
                        cursor = fill_end
                        sub_dist = fd
                        sub_from = str(f.get("at") or "stop")

                    rem_dist = max(0.0, leg_end_dist - sub_dist)
                    rem_frac = (rem_dist / leg_dist) if leg_dist > 0 else 0.0
                    rem_dur = leg_dur * rem_frac
                    if rem_dur > 0:
                        end_dt = cursor + timedelta(seconds=rem_dur)
                        events.append({
                            "uid": f"leg-{leg_i + 1}-end-{_ics_dt(cursor)}@drivewell.local",
                            "start": cursor,
                            "end": end_dt,
                            "summary": f"{leg_verb}: {sub_from} to {leg_to}",
                            "location": leg_to,
                            "description": f"{rem_dist:.1f} {unit} · {_fmt_duration(rem_dur)}",
                            "geo": None,
                        })
                        cursor = end_dt

                # Timed intermediate stop after this leg
                stop_s = stop_secs_by_idx.get(leg_i + 1, 0.0)
                if stop_s > 0:
                    stop_end = cursor + timedelta(seconds=stop_s)
                    stop_obj = stops[leg_i + 1] if leg_i + 1 < len(stops) else None
                    events.append({
                        "uid": f"stop-{leg_i + 1}-{_ics_dt(cursor)}@drivewell.local",
                        "start": cursor,
                        "end": stop_end,
                        "summary": f"Stop: {leg_to}",
                        "location": stop_obj["address"] if stop_obj else leg_to,
                        "description": f"Planned stop ({_fmt_duration(stop_s)})",
                        "geo": (stop_obj["lat"], stop_obj["lon"]) if stop_obj and stop_obj.get("lat") is not None else None,
                    })
                    cursor = stop_end

                cum_dist = leg_end_dist
        else:
            total_s = float(_finite(time_info.get("total_s")) or _finite(result.get("duration_s")) or 3600)
            events.append({
                "uid": f"trip-{_ics_dt(cursor)}@drivewell.local",
                "start": cursor,
                "end": cursor + timedelta(seconds=total_s),
                "summary": f"{leg_verb}: {title}",
                "location": stops[-1]["address"] if stops else "",
                "description": summary_text,
                "geo": (stops[-1]["lat"], stops[-1]["lon"]) if stops and stops[-1].get("lat") is not None else None,
            })

    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//Drive Well//Road Trip Planner//EN",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
    ]
    for ev in events:
        lines.append("BEGIN:VEVENT")
        lines.append(f"UID:{ev['uid']}")
        lines.append(f"DTSTAMP:{stamp}")
        if "all_day" in ev:
            d0 = ev["all_day"]
            d1 = d0 + timedelta(days=1)
            lines.append(f"DTSTART;VALUE=DATE:{d0:%Y%m%d}")
            lines.append(f"DTEND;VALUE=DATE:{d1:%Y%m%d}")
        else:
            lines.append(f"DTSTART:{_ics_dt(ev['start'])}")
            lines.append(f"DTEND:{_ics_dt(ev['end'])}")
        lines.append(f"SUMMARY:{_ics_escape(ev['summary'])}")
        if ev.get("location"):
            lines.append(f"LOCATION:{_ics_escape(ev['location'])}")
        if ev.get("description"):
            lines.append(f"DESCRIPTION:{_ics_escape(ev['description'])}")
        if ev.get("geo"):
            la, lo = ev["geo"]
            lines.append(f"GEO:{la:.6f};{lo:.6f}")
        lines.append("END:VEVENT")
    lines.append("END:VCALENDAR")
    return "\r\n".join(_ics_fold(line) for line in lines) + "\r\n"


def to_summary(result: dict, markdown: bool = True) -> str:
    """Crisp shareable trip summary in Markdown or plain text."""
    _require_result(result)
    stops = _stops_of(result)
    round_trip = bool(result.get("round_trip"))
    if len(stops) >= 2:
        route_str = " → ".join(s["label"] for s in stops)
        if round_trip:
            route_str += f" → {stops[0]['label']} (round trip)"
    elif stops:
        route_str = stops[0]["label"]
    else:
        route_str = "Road trip"

    def item(label: str, value: str) -> str:
        return f"- **{label}:** {value}" if markdown else f"{label}: {value}"

    lines: list[str] = [f"# {route_str}" if markdown else route_str]
    if markdown:
        lines.append("")

    vehicle = result.get("vehicle")
    if vehicle:
        lines.append(item("Vehicle", str(vehicle)))

    dist = result.get("distance")
    dist_unit = result.get("distance_unit") or "km"
    time_info = result.get("time") or {}
    raw_driving_s = time_info.get("driving_s", result.get("duration_s"))
    raw_total_s = time_info.get("total_s", raw_driving_s)
    driving_s = _req_finite(raw_driving_s, "time.driving_s") if raw_driving_s is not None else None
    total_s = _req_finite(raw_total_s, "time.total_s") if raw_total_s is not None else None
    dist_bits = []
    if dist is not None:
        dist_bits.append(f"{_req_finite(dist, 'distance'):,.1f} {dist_unit}")
    if driving_s:
        t_str = f"{_fmt_duration(driving_s)} {'cycling' if _is_bicycle(result) else 'driving'}"
        if total_s and total_s > driving_s:
            t_str += f" ({_fmt_duration(total_s)} total)"
        dist_bits.append(t_str)
    if dist_bits:
        lines.append(item("Distance & time", " · ".join(dist_bits)))

    cost_info = result.get("cost") or {}
    currency = cost_info.get("currency")
    total_cost = result.get("total_cost", cost_info.get("estimate"))
    if total_cost is not None:
        cost_str = units.money(_req_finite(total_cost, "total_cost"), currency)
        lo_raw, hi_raw = cost_info.get("low"), cost_info.get("high")
        if lo_raw is not None and hi_raw is not None:
            lo = _req_finite(lo_raw, "cost.low")
            hi = _req_finite(hi_raw, "cost.high")
            if abs(hi - lo) >= 0.01:
                cost_str += f" (range {units.money(lo, currency)}–{units.money(hi, currency)})"
        lines.append(item("Estimated cost", cost_str))

    energy = result.get("energy") or {}
    fuel_info = result.get("fuel") or {}
    plug = result.get("plug_in") or {}
    energy_parts = []
    if energy.get("amount") is not None and energy.get("unit"):
        e_str = f"{_req_finite(energy['amount'], 'energy.amount'):g} {energy['unit']}"
        if fuel_info.get("needs"):
            e_str += f" ({fuel_info['needs']})"
        energy_parts.append(e_str)
    if plug and plug.get("kwh") is not None:
        plug_kwh = _req_finite(plug["kwh"], "plug_in.kwh")
        if plug_kwh:
            energy_parts.append(f"{plug_kwh:g} kWh battery")
    if energy_parts:
        lines.append(item("Energy", " + ".join(energy_parts)))

    bike = result.get("bike")
    if isinstance(bike, dict) and bike.get("kcal") is not None:
        _req_finite(bike["kcal"], "bike.kcal")
        snack_keys = ("bananas", "gels", "croissants", "burritos", "carbs_g")
        snack_vals = {
            k: _req_finite(bike[k], f"bike.{k}")
            for k in snack_keys
            if bike.get(k) is not None
        }
        if len(snack_vals) == len(snack_keys):
            carbs = int(snack_vals["carbs_g"]) if snack_vals["carbs_g"].is_integer() else round(snack_vals["carbs_g"])
            snacks = (
                f"~{snack_vals['bananas']:g} bananas · ~{snack_vals['gels']:g} gels · "
                f"~{snack_vals['croissants']:g} croissants · ~{snack_vals['burritos']:g} burritos "
                f"(~{carbs:,} g carbs)"
            )
            lines.append(item("Snacks", snacks))
        if bike.get("quip"):
            lines.append(item("Note", str(bike["quip"])))

    cons = result.get("consumption") or {}
    if cons.get("used"):
        rating_str = str(cons["used"])
        if cons.get("figures"):
            rating_str += f" [rated: {cons['figures']}]"
        if cons.get("source"):
            rating_str += f" ({cons['source']})"
        lines.append(item("Fuel economy", rating_str))

    em = result.get("emissions") or {}
    if em.get("total"):
        em_str = f"{em['total']} CO₂e"
        if em.get("total_per_distance") is not None and em.get("per"):
            em_str += f" ({em['total_per_distance']} {em['per']})"
        if em.get("exhaust") and em.get("exhaust_kg") and em.get("exhaust_kg") != em.get("total_kg"):
            em_str += f"; {em['exhaust']} tailpipe CO₂"
        if (em.get("passengers") or 1) > 1 and em.get("per_passenger"):
            em_str += f"; {em['per_passenger']}/person ({em['passengers']} people)"
        if em.get("lifecycle"):
            em_str += f"; {em['lifecycle']} cradle-to-grave"
        lines.append(item("Emissions", em_str))
        pol, ne = em.get("pollutants") or {}, em.get("non_exhaust") or {}
        if pol or ne:
            aq = []
            if pol.get("nox_g") or pol.get("co_g") or pol.get("voc_g"):
                aq.append(f"tailpipe {pol['nox_g']:g} g NOx, {pol['co_g']:g} g CO, {pol['voc_g']:g} g VOC")
            elif pol:
                aq.append("0 g tailpipe")
            if ne.get("pm10_g"):
                aq.append(f"non-exhaust {ne['pm25_g']:g} g PM2.5, {ne['pm10_g']:g} g PM10")
            if aq:
                lines.append(item("Air quality", " · ".join(aq)))

    fills = result.get("fills") or []
    if fills:
        lines.append("")
        lines.append("## Planned stops" if markdown else "Planned stops:")
        for i, f in enumerate(fills, 1):
            label = str(f.get("at") or f.get("where") or f"Stop {i}")
            detail = _fill_desc(result, f)
            prefix = f"{i}. **{label}**" if markdown else f"  {i}. {label}"
            lines.append(f"{prefix}: {detail}" if detail else prefix)

    return "\n".join(lines) + "\n"


# ---- map URL detection & import (100% local + safe short-link redirect check)

def _has_unsafe_url_chars(text: str) -> bool:
    return any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in text)


def _safe_url_parts(url: str, *, https_only: bool = False) -> urllib.parse.SplitResult | None:
    s = (url or "").strip()
    if not s or _has_unsafe_url_chars(s):
        return None
    try:
        parts = urllib.parse.urlsplit(s)
        port = parts.port
    except ValueError:
        return None
    scheme = parts.scheme.lower()
    if https_only:
        if scheme != "https" or port not in (None, 443):
            return None
    else:
        if scheme not in ("http", "https"):
            return None
        if (scheme == "http" and port not in (None, 80)) or (scheme == "https" and port not in (None, 443)):
            return None
    if parts.username is not None or parts.password is not None:
        return None
    if not parts.hostname:
        return None
    return parts


def _host(url: str) -> str:
    return (urllib.parse.urlsplit(url).hostname or "").rstrip(".").lower()


def _is_google_host(host: str) -> bool:
    return bool(_GOOGLE_HOST_RE.match(host))


def _is_apple_host(host: str) -> bool:
    return bool(_APPLE_HOST_RE.match(host))


def _is_short_map_url(url: str) -> bool:
    parts = _safe_url_parts(url, https_only=True)
    if parts is None:
        return False
    host = (parts.hostname or "").rstrip(".").lower()
    if host == "maps.app.goo.gl":
        return True
    if host == "goo.gl" and (parts.path == "/maps" or parts.path.startswith("/maps/")):
        return True
    return host == "maps.apple"


def _is_expanded_map_url(url: str) -> bool:
    parts = _safe_url_parts(url, https_only=False)
    if parts is None:
        return False
    host = (parts.hostname or "").rstrip(".").lower()
    if _is_apple_host(host):
        return True
    if _is_google_host(host):
        if host.startswith("maps."):
            return True
        if parts.path == "/maps" or parts.path.startswith("/maps/"):
            return True
    return False


def is_map_url(text: str) -> bool:
    """True when `text` is a single-line Google Maps or Apple Maps URL (long or shortened)."""
    s = (text or "").strip()
    if not s or _has_unsafe_url_chars(s):
        return False
    if not s.lower().startswith(("http://", "https://")):
        return False
    return _is_expanded_map_url(s) or _is_short_map_url(s)


class _CaptureRedirect(urllib.request.HTTPRedirectHandler):
    """Capture 3xx Location headers without following redirects or downloading HTML."""

    def __init__(self) -> None:
        self.location: str | None = None

    def http_error_302(self, req, fp, code, msg, headers):
        self.location = headers.get("Location")
        if fp is not None:
            fp.close()
        return fp

    http_error_301 = http_error_303 = http_error_307 = http_error_308 = http_error_302


def _unwrap_consent(url: str) -> str | None:
    parts = _safe_url_parts(url, https_only=True)
    if parts is None:
        return None
    host = (parts.hostname or "").rstrip(".").lower()
    if host != "consent.google.com":
        return None
    qs = urllib.parse.parse_qs(parts.query)
    cont = (qs.get("continue") or [None])[0]
    if cont and not _has_unsafe_url_chars(cont) and (_is_expanded_map_url(cont) or _is_short_map_url(cont)):
        return cont
    return None


def _check_public_host(host: str, port: int) -> None:
    """Resolve `host` and verify every returned IP is globally routable (SSRF guard)."""
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError:
        raise _short_link_error("couldn't resolve the redirect service") from None
    if not infos:
        raise _short_link_error("couldn't resolve the redirect service")
    for info in infos:
        ip_str = info[4][0]
        try:
            ip = ipaddress.ip_address(ip_str)
        except ValueError:
            raise _short_link_error("redirect service resolved to an invalid address") from None
        if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
            ip = ip.ipv4_mapped
        if not ip.is_global or ip.is_multicast:
            raise _short_link_error("redirect service resolved to a non-public address")


def _resolve_short_url(url: str, *, timeout: float = SHORT_LINK_TIMEOUT_S, max_hops: int = SHORT_LINK_MAX_HOPS) -> str:
    """Follow up to `max_hops` HTTP 3xx Location headers on map shorteners without reading HTML bodies."""
    current = (url or "").strip()
    headers = {"User-Agent": http.USER_AGENT}
    seen: set[str] = set()
    deadline = time.monotonic() + max(0.1, float(timeout))

    for _ in range(max_hops):
        if _has_unsafe_url_chars(current):
            raise _short_link_error("invalid characters in link")
        if current in seen:
            raise _short_link_error("redirect loop")
        seen.add(current)

        parts = _safe_url_parts(current, https_only=True)
        if parts is None:
            raise _short_link_error("unsupported link scheme, credentials, or port")
        if not (_is_short_map_url(current) or _is_expanded_map_url(current)):
            raise _short_link_error("redirected to a non-map site")

        host = (parts.hostname or "").rstrip(".").lower()
        port = parts.port or 443
        _check_public_host(host, port)

        if deadline - time.monotonic() <= 0:
            raise _short_link_error("the request timed out")

        handler = _CaptureRedirect()
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), handler)

        def _probe(method: str, target_url: str = current, url_opener: urllib.request.OpenerDirector = opener) -> None:
            hop_timeout = deadline - time.monotonic()
            if hop_timeout <= 0:
                raise TimeoutError("timed out")
            req = urllib.request.Request(target_url, method=method, headers=headers)
            resp = url_opener.open(req, timeout=min(timeout, hop_timeout))
            if resp is not None:
                resp.close()

        try:
            try:
                _probe("HEAD")
            except urllib.error.HTTPError as e:
                e.close()
                if e.code == 405:
                    handler.location = None
                    _probe("GET")
                else:
                    raise
        except urllib.error.HTTPError as e:
            e.close()
            raise _short_link_error(f"server answered HTTP {e.code}") from None
        except urllib.error.URLError as e:
            if isinstance(e.reason, TimeoutError):
                raise _short_link_error("the request timed out") from None
            raise _short_link_error("couldn't reach the redirect service") from None
        except http_client.HTTPException:
            raise _short_link_error("invalid HTTP redirect or link") from None
        except TimeoutError:
            raise _short_link_error("the request timed out") from None
        except OSError:
            raise _short_link_error("network error while expanding link") from None

        if not handler.location:
            if _is_expanded_map_url(current):
                return current
            raise _short_link_error("the link did not redirect to an expanded map URL")

        loc = handler.location.strip()
        if not loc or _has_unsafe_url_chars(loc):
            raise _short_link_error("invalid redirect target")
        next_url = urllib.parse.urljoin(current, loc)
        if _has_unsafe_url_chars(next_url):
            raise _short_link_error("invalid redirect target")
        unwrapped = _unwrap_consent(next_url)
        if unwrapped:
            next_url = unwrapped

        if _is_expanded_map_url(next_url):
            return next_url
        if _is_short_map_url(next_url):
            current = next_url
            continue
        raise _short_link_error("the link did not point to Google Maps or Apple Maps")

    raise _short_link_error("too many redirects")


def _make_stop(raw: str, coords: tuple[float, float] | None = None) -> dict | None:
    text = urllib.parse.unquote_plus(raw or "").strip()
    if not text and not coords:
        return None
    parsed = _parse_coord_text(text)
    if parsed:
        at = _coord_str(*parsed)
        return {"place": at, "at": at}
    out: dict[str, str] = {"place": text or _coord_str(*coords)}
    if coords:
        out["at"] = _coord_str(*coords)
    return out


def _split_to_daddr(value: str) -> list[str]:
    """Split legacy Google/Apple Maps `daddr` values chained with ` to:`."""
    return [part.strip() for part in re.split(r"\s+to:\s*", value) if part.strip()]


def _parse_google_url(parts: urllib.parse.SplitResult) -> tuple[list[dict], list[str]]:
    qs = urllib.parse.parse_qs(parts.query, keep_blank_values=False)
    path = parts.path or ""
    stops: list[dict] = []
    notes: list[str] = []

    # 1. Official Directions API v1 (?api=1&origin=...&waypoints=...&destination=...)
    if any(k in qs for k in ("origin", "destination", "waypoints")):
        if "origin" in qs:
            s = _make_stop(qs["origin"][0])
            if s:
                stops.append(s)
        else:
            notes.append("No starting point was in the Google Maps link; add your origin.")
        for raw_wpts in qs.get("waypoints", []):
            for item in raw_wpts.split("|"):
                s = _make_stop(item)
                if s:
                    stops.append(s)
        if "destination" in qs:
            s = _make_stop(qs["destination"][0])
            if s:
                stops.append(s)
        return stops, notes

    # 2. Path-based Directions (/maps/dir/A/B/C/@lat,lon,z/data=...)
    m_dir = re.match(r"^/maps/dir/(.*)$", path)
    if m_dir:
        raw_segs = m_dir.group(1).split("/")
        data_blob = ""
        name_segs: list[str] = []
        omitted_origin = bool(raw_segs and raw_segs[0] == "")
        for idx, seg in enumerate(raw_segs):
            if seg.startswith("data="):
                data_blob = seg
                break
            if seg.startswith(("@", "am=")):
                for tail in raw_segs[idx + 1:]:
                    if tail.startswith("data="):
                        data_blob = tail
                        break
                break
            if seg:
                name_segs.append(seg)

        if omitted_origin and name_segs:
            notes.append("Current location was omitted from the Google Maps link; add your starting point.")

        data_coords: list[tuple[float, float]] = []
        for lon_s, lat_s in _DATA_DIR_COORD_RE.findall(data_blob):
            c = _valid_coords(lat_s, lon_s)
            if c:
                data_coords.append(c)

        if name_segs:
            attach = len(data_coords) == len(name_segs)
            for i, seg in enumerate(name_segs):
                c = data_coords[i] if attach else None
                s = _make_stop(seg, coords=c)
                if s:
                    stops.append(s)
            return stops, notes
        if data_coords:
            for c in data_coords:
                stops.append({"place": _coord_str(*c), "at": _coord_str(*c)})
            return stops, notes

    # 3. Legacy directions (?saddr=...&daddr=...)
    if "saddr" in qs or "daddr" in qs:
        if "saddr" in qs:
            s = _make_stop(qs["saddr"][0])
            if s:
                stops.append(s)
        else:
            notes.append("No starting point was in the Google Maps link; add your origin.")
        for d in qs.get("daddr", []):
            for item in _split_to_daddr(d):
                s = _make_stop(item)
                if s:
                    stops.append(s)
        return stops, notes

    # 4. Place link (/maps/place/<name>/@lat,lon,z/data=...!3d<lat>!4d<lon>)
    m_place = re.match(r"^/maps/place/([^/]+)(?:/(.*))?$", path)
    if m_place:
        place_name = m_place.group(1)
        rest = m_place.group(2) or ""
        pin_coords: tuple[float, float] | None = None
        m_pin = _DATA_PLACE_COORD_RE.search(rest) or _DATA_PLACE_COORD_RE.search(parts.query)
        if m_pin:
            pin_coords = _valid_coords(m_pin.group(1), m_pin.group(2))
        if not pin_coords:
            for seg in rest.split("/"):
                m_at = _AT_VIEW_RE.match(seg)
                if m_at:
                    pin_coords = _valid_coords(m_at.group(1), m_at.group(2))
                    break
        s = _make_stop(place_name, coords=pin_coords)
        if s:
            stops.append(s)
        return stops, notes

    # 5. Search API v1 (?api=1&query=...) or legacy (?q=... / ?ll=...)
    if "query" in qs:
        s = _make_stop(qs["query"][0])
        if s:
            stops.append(s)
        return stops, notes
    if "q" in qs:
        ll = _parse_coord_text(qs["ll"][0]) if "ll" in qs else None
        s = _make_stop(qs["q"][0], coords=ll)
        if s:
            stops.append(s)
        return stops, notes
    if "ll" in qs:
        ll = _parse_coord_text(qs["ll"][0])
        if ll:
            at = _coord_str(*ll)
            stops.append({"place": at, "at": at})
        return stops, notes

    # 6. Viewport / coordinate link (/maps/@lat,lon,zoom or !1d...!2d... or !3d...!4d...)
    for seg in path.split("/"):
        m_at = _AT_VIEW_RE.match(seg)
        if m_at:
            c = _valid_coords(m_at.group(1), m_at.group(2))
            if c:
                at = _coord_str(*c)
                stops.append({"place": at, "at": at})
                return stops, notes
    for regex, swap in ((_DATA_PLACE_COORD_RE, False), (_DATA_DIR_COORD_RE, True)):
        for a, b in regex.findall(path + "?" + parts.query):
            c = _valid_coords(b, a) if swap else _valid_coords(a, b)
            if c:
                at = _coord_str(*c)
                stops.append({"place": at, "at": at})
        if stops:
            return stops, notes

    return stops, notes


def _parse_apple_url(parts: urllib.parse.SplitResult) -> tuple[list[dict], list[str]]:
    qs = urllib.parse.parse_qs(parts.query, keep_blank_values=False)
    stops: list[dict] = []
    notes: list[str] = []

    # 1. Modern unified /directions (?source=...&waypoint=...&destination=...)
    if any(k in qs for k in ("source", "destination", "waypoint")):
        if "source" in qs:
            s = _make_stop(qs["source"][0])
            if s:
                stops.append(s)
        else:
            notes.append("No starting point was in the Apple Maps link; add your origin.")
        for wp in qs.get("waypoint", []):
            s = _make_stop(wp)
            if s:
                stops.append(s)
        if "destination" in qs:
            s = _make_stop(qs["destination"][0])
            if s:
                stops.append(s)
        return stops, notes

    # 2. Legacy directions (?saddr=...&daddr=...)
    if "saddr" in qs or "daddr" in qs:
        if "saddr" in qs:
            s = _make_stop(qs["saddr"][0])
            if s:
                stops.append(s)
        else:
            notes.append("No starting point was in the Apple Maps link; add your origin.")
        for d in qs.get("daddr", []):
            for item in _split_to_daddr(d):
                s = _make_stop(item)
                if s:
                    stops.append(s)
        return stops, notes

    # 3. Single place / coordinate / search (/place?coordinate=...&name=... or ?ll=...&q=...)
    coords = _parse_coord_text((qs.get("coordinate") or qs.get("ll") or [""])[0])
    label = (qs.get("name") or qs.get("address") or qs.get("q") or [""])[0]
    if label or coords:
        s = _make_stop(label, coords=coords)
        if s:
            stops.append(s)
    return stops, notes


def parse_map_url(url: str, *, resolve_short: bool = True) -> dict:
    """Parse a Google Maps or Apple Maps URL into Drive Well's stops format.

    Returns `{"kind": "stops", "trip": {"stops": [...]}, "notes": [...]}`.
    """
    raw = (url or "").strip()
    if not raw or _has_unsafe_url_chars(raw) or not raw.lower().startswith(("http://", "https://")):
        raise ValueError("paste a full http:// or https:// Google Maps or Apple Maps link")

    notes: list[str] = []
    if _is_short_map_url(raw):
        if not resolve_short:
            raise _short_link_error("automatic short-link expansion is turned off")
        raw = _resolve_short_url(raw)

    if not _is_expanded_map_url(raw):
        raise ValueError("that doesn't look like a Google Maps or Apple Maps link")

    parts = urllib.parse.urlsplit(raw)
    host = (parts.hostname or "").rstrip(".").lower()
    if _is_google_host(host):
        stops, parsed_notes = _parse_google_url(parts)
    elif _is_apple_host(host):
        stops, parsed_notes = _parse_apple_url(parts)
    else:
        raise ValueError("that doesn't look like a Google Maps or Apple Maps link")

    notes.extend(parsed_notes)
    if not stops:
        raise ValueError("no stops or coordinates were found in that map link")
    if len(stops) > MAX_STOPS:
        raise ValueError(
            f"{len(stops)} stops are too many: at most {MAX_STOPS}, as each is looked up on OpenStreetMap's shared servers"
        )
    return {"kind": "stops", "trip": {"stops": stops}, "notes": notes}
