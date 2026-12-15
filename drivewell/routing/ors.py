"""OpenRouteService v2 GeoJSON routing with 3D elevation, waycategory, and tollways."""

from __future__ import annotations

import hashlib
import json
from typing import Any

from .. import cache, config, http, progress
from ..geo import GeoError, Place, region_of
from ..stations import cumulative_km, haversine_km
from .base import Route, Segment, TruckSpec

PUBLIC = "https://api.heigit.org/openrouteservice"
MAX_DISTANCE_KM = 6000.0
TIMEOUT_S = 30.0

# OpenRouteService waycategory bitmask values
WAYCAT_HIGHWAY = 1
WAYCAT_STEPS = 2
WAYCAT_FERRY = 4
WAYCAT_UNPAVED = 8
WAYCAT_TRACK = 16
WAYCAT_TUNNEL = 32
WAYCAT_PAVED = 64
WAYCAT_FORD = 128


def _base() -> str:
    return config.env("ORS_URL", PUBLIC).rstrip("/")


def _profile(bicycle: bool) -> str:
    return "cycling-regular" if bicycle else "driving-car"


def _interval_values(extra: dict | None, n_edges: int) -> list[int]:
    """Expand ORS extras [[from_idx, to_idx, value], ...] into a per-edge list."""
    out = [0] * n_edges
    if not isinstance(extra, dict):
        return out
    for row in extra.get("values") or []:
        if not isinstance(row, (list, tuple)) or len(row) < 3:
            continue
        lo = max(0, min(int(row[0]), n_edges))
        hi = max(lo, min(int(row[1]), n_edges))
        if hi > lo:
            val = int(row[2])
            out[lo:hi] = [val] * (hi - lo)
    return out


def _post(profile: str, body: dict[str, Any], key: str) -> dict:
    url = f"{_base()}/v2/directions/{profile}/geojson"

    def ask():
        cache.prune("route-", cache.DAY)
        return http.post_json(
            url,
            body,
            timeout=TIMEOUT_S,
            headers={"Authorization": key, "Accept": "application/json, application/geo+json"},
        )

    cache_key = "route-ors-" + hashlib.sha1(json.dumps([url, body], sort_keys=True).encode()).hexdigest()[:20]
    data = cache.cached(cache_key, cache.DAY, ask)
    if not isinstance(data, dict):
        raise GeoError("OpenRouteService returned an empty route")
    if data.get("error"):
        err = data["error"]
        msg = err.get("message") if isinstance(err, dict) else str(err)
        raise http.FetchError(f"api.heigit.org error: {msg}")
    return data


def _leg_segments(
    leg_i: int,
    wp_start: int,
    wp_end: int,
    leg_km: float,
    leg_s: float,
    cum_km: list[float],
    waycats: list[int],
    tolls: list[int],
    country: str | None,
    region: str | None,
    bicycle: bool,
) -> tuple[list[Segment], bool]:
    """Build Segment list and toll flag for one leg from ORS waycategory and tollways."""
    leg_h = leg_s / 3600.0 if leg_s > 0 else 0.0
    avg_kmh = leg_km / leg_h if leg_h > 0 and leg_km > 0 else None
    has_toll = False

    runs: list[list[Any]] = []
    for idx in range(wp_start, wp_end):
        d_km = cum_km[idx + 1] - cum_km[idx]
        if tolls[idx]:
            has_toll = True
        if d_km <= 0:
            continue
        wc = waycats[idx]
        state = (bool(wc & WAYCAT_HIGHWAY), bool(wc & WAYCAT_FERRY), bool(wc & WAYCAT_TUNNEL))
        if runs and runs[-1][1] == state:
            runs[-1][0] += d_km
        else:
            runs.append([d_km, state])

    if not runs:
        if leg_km > 0:
            return [Segment(leg_km, avg_kmh, leg=leg_i, country=country, region=region)], has_toll
        return [], has_toll

    raw_km = sum(r[0] for r in runs)
    dist_scale = leg_km / raw_km if leg_km > 0 and raw_km > 0 else 1.0

    # Derive speeds consistent with leg duration while separating highways, local roads, and ferries.
    speeds: list[float | None] = []
    if bicycle or avg_kmh is None:
        speeds = [avg_kmh] * len(runs)
    else:
        refs = [30.0 if is_ferry else (105.0 if is_hwy else 55.0) for _, (is_hwy, is_ferry, _) in runs]
        raw_h = sum((km * dist_scale) / v for (km, _), v in zip(runs, refs))
        speed_scale = raw_h / leg_h if raw_h > 0 and leg_h > 0 else 1.0
        for (_, (is_hwy, is_ferry, _)), ref_v in zip(runs, refs):
            lo, hi = (10.0, 50.0) if is_ferry else (15.0, 140.0)
            speeds.append(min(max(ref_v * speed_scale, lo), hi))

    out: list[Segment] = []
    for (km, (is_hwy, is_ferry, is_tunnel)), kmh in zip(runs, speeds):
        seg_km = km * dist_scale
        if seg_km <= 0:
            continue
        road_class = "ferry" if is_ferry else ("motorway" if is_hwy else "primary")
        urban = (not is_hwy and not is_ferry and not bicycle and kmh is not None and kmh < 55.0)
        out.append(Segment(
            length_km=seg_km,
            speed_kmh=kmh,
            road_class=road_class,
            urban=urban,
            country=country,
            region=region,
            leg=leg_i,
            ferry=is_ferry,
            structure=is_tunnel,
        ))
    return out, has_toll


def route(
    places: list[Place],
    truck: TruckSpec | None = None,
    with_geometry: bool = False,
    ferries: bool = True,
    bicycle: bool = False,
    motorcycle: str | None = None,
) -> Route:
    """Route via OpenRouteService v2 GeoJSON, extracting 3D elevation, waycategory, and tolls."""
    if len(places) < 2:
        raise GeoError("need at least two stops to find a route")
    key = config.ors_key()
    if not key:
        raise http.FetchError("OpenRouteService API key (DRIVEWELL_ORS_KEY) is not set")

    straight_km = sum(haversine_km(a.lat, a.lon, b.lat, b.lon) for a, b in zip(places, places[1:]))
    if straight_km > MAX_DISTANCE_KM:
        raise http.FetchError(
            f"OpenRouteService cannot route trips over {MAX_DISTANCE_KM:,.0f} km "
            f"(straight-line distance is {straight_km:,.0f} km)"
        )

    profile = _profile(bicycle)
    body: dict[str, Any] = {
        "coordinates": [[round(p.lon, 6), round(p.lat, 6)] for p in places],
        "elevation": True,
        "instructions": False,
        "extra_info": ["waycategory", "tollways"],
    }
    avoid: list[str] = []
    if not ferries:
        avoid.append("ferries")
    if motorcycle == "motor_scooter":
        avoid.append("highways")
    if avoid:
        body["options"] = {"avoid_features": avoid}

    progress.step("Finding the route")
    try:
        data = _post(profile, body, key)
    except http.FetchError as e:
        low = str(e).lower()
        if "radiuses" not in body and ("routable point" in low or "2010" in low):
            data = _post(profile, {**body, "radiuses": [-1] * len(places)}, key)
        else:
            raise

    features = data.get("features") or []
    if not features or not isinstance(features[0], dict):
        raise GeoError("OpenRouteService found no route")
    feat = features[0]
    props = feat.get("properties") or {}
    geom = feat.get("geometry") or {}
    raw_coords = geom.get("coordinates") or []
    if len(raw_coords) < 2:
        raise GeoError("OpenRouteService found no route")

    coords_2d = [[float(c[0]), float(c[1])] for c in raw_coords]
    cum_km = cumulative_km(coords_2d)
    total_cum_km = cum_km[-1] if cum_km else 0.0

    summary = props.get("summary") or {}
    summary_dist_m = float(summary.get("distance") or 0.0)
    summary_dur_s = float(summary.get("duration") or 0.0)
    ors_legs = [s for s in (props.get("segments") or []) if isinstance(s, dict)]
    if not ors_legs and summary_dist_m <= 0 and total_cum_km <= 0:
        raise GeoError("OpenRouteService found no route")

    raw_heights = [
        (cum_km[i], float(c[2]))
        for i, c in enumerate(raw_coords)
        if len(c) >= 3 and c[2] is not None
    ]
    heights = raw_heights if len(raw_heights) >= 2 and raw_heights[-1][0] > 0 else None

    n_edges = len(coords_2d) - 1
    extras = props.get("extras") or {}
    waycats = _interval_values(extras.get("waycategory"), n_edges)
    toll_edges = _interval_values(extras.get("tollways"), n_edges)

    n_legs = len(ors_legs) if ors_legs else max(1, len(places) - 1)
    raw_wps = props.get("way_points")
    if isinstance(raw_wps, list) and len(raw_wps) == n_legs + 1:
        way_points = [max(0, min(int(w), n_edges)) for w in raw_wps]
    else:
        way_points = [round(n_edges * i / n_legs) for i in range(n_legs + 1)]

    if not ors_legs:
        synth_dist_m = summary_dist_m if summary_dist_m > 0 else total_cum_km * 1000.0
        if n_legs == 1:
            ors_legs = [{"distance": synth_dist_m, "duration": summary_dur_s}]
        else:
            leg_geom_km = [
                max(0.0, cum_km[way_points[i + 1]] - cum_km[way_points[i]])
                for i in range(n_legs)
            ]
            sum_geom_km = sum(leg_geom_km)
            if sum_geom_km > 0:
                shares = [d / sum_geom_km for d in leg_geom_km]
            else:
                shares = [1.0 / n_legs] * n_legs
            ors_legs = [
                {"distance": synth_dist_m * share, "duration": summary_dur_s * share}
                for share in shares
            ]

    legs: list[tuple[float, float]] = []
    leg_shapes: list[list[list[float]]] = []
    segments: list[Segment] = []
    leg_tolls: list[bool] = []

    for i, leg_info in enumerate(ors_legs):
        wp_start, wp_end = way_points[i], way_points[i + 1]
        leg_dist_m = float(leg_info.get("distance") or 0.0)
        leg_dur_s = float(leg_info.get("duration") or 0.0)
        legs.append((leg_dist_m, leg_dur_s))
        leg_shapes.append(coords_2d[wp_start : wp_end + 1])

        place = places[min(i, len(places) - 1)]
        country = (place.country_code or "").upper() or None
        region = region_of(place)
        leg_segs, has_toll = _leg_segments(
            i, wp_start, wp_end, leg_dist_m / 1000.0, leg_dur_s,
            cum_km, waycats, toll_edges, country, region, bicycle,
        )
        segments.extend(leg_segs)
        leg_tolls.append(has_toll)

    total_dist_m = float(summary.get("distance") or sum(d for d, _ in legs))
    total_dur_s = float(summary.get("duration") or sum(t for _, t in legs))
    geometry = coords_2d if with_geometry and len(coords_2d) >= 2 and total_cum_km > 0 else None

    notes: list[str] = []
    if truck:
        notes.append("OpenRouteService uses standard car routing here, without truck height or weight limits")

    return Route(
        distance_m=total_dist_m,
        duration_s=total_dur_s,
        legs=legs,
        segments=segments,
        geometry=geometry,
        router="ors",
        notes=notes,
        leg_shapes=leg_shapes,
        detailed=False,
        tolls=leg_tolls,
        heights=heights,
    )
