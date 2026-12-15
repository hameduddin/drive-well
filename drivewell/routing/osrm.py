"""OSRM public demo server: car routes only, typical speeds per node pair, no speed limits or countries."""

from __future__ import annotations

import hashlib
import json
from .. import cache, config, http
from ..geo import GeoError, Place, region_of
from .base import Route, Segment, TruckSpec


def _base() -> str:
    return config.env("OSRM_URL", "https://router.project-osrm.org").rstrip("/")


def table(places: list[Place]) -> tuple[list[list[float | None]], list[list[float | None]]]:
    """Driving hours and km from every place to every other, in one request. None where there's no way."""
    coords = ";".join(f"{p.lon:.6f},{p.lat:.6f}" for p in places)
    url, params = f"{_base()}/table/v1/driving/{coords}", {"annotations": "duration,distance"}

    def ask():
        cache.prune("route-", cache.DAY)
        return http.get_json(url, params)
    data = cache.cached("route-" + hashlib.sha1(json.dumps([url, params]).encode()).hexdigest()[:20], cache.DAY, ask) or {}
    if data.get("code") != "Ok" or not data.get("durations") or not data.get("distances"):
        raise GeoError(f"no table of driving times ({data.get('message') or data.get('code') or 'empty answer'})")
    scale = lambda rows, by: [[None if x is None else x / by for x in row] for row in rows]
    return scale(data["durations"], 3600), scale(data["distances"], 1000)


def line(a: Place, b: Place) -> list[list[float]]:
    """Every point of the road from a to b, as [lon, lat]."""
    url = f"{_base()}/route/v1/driving/{a.lon:.6f},{a.lat:.6f};{b.lon:.6f},{b.lat:.6f}"
    params = {"overview": "full", "geometries": "geojson"}

    def ask():
        cache.prune("route-", cache.DAY)
        return http.get_json(url, params)
    data = cache.cached("route-" + hashlib.sha1(json.dumps([url, params]).encode()).hexdigest()[:20], cache.DAY, ask) or {}
    points = ((data.get("routes") or [{}])[0].get("geometry") or {}).get("coordinates") or []
    if data.get("code") != "Ok" or len(points) < 2:
        raise GeoError(f"no driving route found ({data.get('message') or data.get('code') or 'empty answer'})")
    return points


def route(places: list[Place], truck: TruckSpec | None = None, with_geometry: bool = False, ferries: bool = True) -> Route:
    """`ferries` can't be honoured: the public server refuses to leave them out, and doesn't say where it uses one."""
    coords = ";".join(f"{p.lon:.6f},{p.lat:.6f}" for p in places)
    params = {"overview": "simplified" if with_geometry else "false", "geometries": "geojson",
              "annotations": "distance,speed"}
    url = f"{_base()}/route/v1/driving/{coords}"

    def ask():
        cache.prune("route-", cache.DAY)
        return http.get_json(url, params)
    data = cache.cached("route-" + hashlib.sha1(json.dumps([url, params]).encode()).hexdigest()[:20], cache.DAY, ask)
    if not data or data.get("code") != "Ok" or not data.get("routes"):
        raise GeoError(f"no driving route found ({(data or {}).get('message') or (data or {}).get('code') or 'empty answer'})")
    r = data["routes"][0]
    segments = []
    for i, leg in enumerate(r.get("legs", [])):
        country, region = (places[i].country_code or "").upper() or None, region_of(places[i])
        ann = leg.get("annotation") or {}
        dists, speeds = ann.get("distance") or [], ann.get("speed") or []
        if not dists:
            d, t = float(leg["distance"]), float(leg["duration"])
            segments.append(Segment(d / 1000, d / t * 3.6 if t else None, leg=i, country=country, region=region))
            continue
        run_km, run_speed = 0.0, None
        for d, s in zip(dists, speeds):  # merge runs of similar speed into one segment
            kmh = round(float(s) * 3.6 / 5) * 5
            if run_speed is not None and kmh != run_speed and run_km > 0:
                segments.append(_seg(run_km, run_speed, i, country, region))
                run_km = 0.0
            run_speed = kmh
            run_km += float(d) / 1000
        if run_km > 0:
            segments.append(_seg(run_km, run_speed, i, country, region))
    notes = ([] if ferries else ["the fallback router can't avoid ferries, so this route may use one"]) + ["OSRM gives no speed limits or borders; prices use the region each leg starts in"]
    return Route(distance_m=float(r["distance"]), duration_s=float(r["duration"]),
                 legs=[(float(l["distance"]), float(l["duration"])) for l in r.get("legs", [])],
                 segments=segments, geometry=(r.get("geometry") or {}).get("coordinates") if with_geometry else None,
                 router="osrm", notes=notes)


def _seg(km: float, kmh: float, leg: int, country, region) -> Segment:
    # No road classes from OSRM: guess motorway from speed, urban from slow speeds.
    return Segment(km, kmh or None, road_class="motorway" if kmh >= 90 else "unknown", urban=kmh < 55,
                   country=country, region=region, leg=leg)
