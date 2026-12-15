"""Valhalla (public FOSSGIS server by default): routes, then per-edge speeds/limits via trace_attributes."""

from __future__ import annotations

import hashlib
import json
import math
import threading
import time
from bisect import bisect_left

from .. import cache, config, http, progress
from ..geo import GeoError, Place
from ..stations import cumulative_km, haversine_km
from . import osrm, polyline
from .base import Route, Segment, TruckSpec

CHUNK_KM = 195.0  # trace_attributes refuses paths over 200 km on the public server
LIMIT_KM = 1490.0     # the public server refuses routes over 1500 km, measured in straight lines from place to place
STRAIGHT_KM = 1450.0  # so longer ones are asked for in parts of at most this
ANSWER_S = 25.0       # longest wait for one answer
SLOW_PAUSE_S = 300.0  # after giving up on a slow server, don't make every new estimate wait for it again
URBAN_DENSITY = 8  # Valhalla edge density 0-15; at or above this we treat a road as urban (tunable)
ATTRIBUTES = ["edge.length", "edge.speed", "edge.speed_limit", "edge.road_class", "edge.density", "edge.use",
              "edge.truck_speed", "edge.bridge", "edge.tunnel", "node.admin_index", "admin.country_code", "admin.state_code"]


PUBLIC = "https://valhalla1.openstreetmap.de"
_slow_lock = threading.Lock()
_slow_until: dict[str, float] = {}      # by kind of request (monotonic clock)


class TooSlow(http.FetchError):
    """We've stopped waiting for this server."""


class Refused(http.FetchError):
    """It won't answer this question, however often it's asked."""


class _Patience:
    """How long a series of requests may take. Normally each takes about a second."""
    def __init__(self, requests: int):
        self.until = time.monotonic() + 40 + 2.5 * requests
        self.timeouts = 0       # in a row


def _base() -> str:
    return config.env("VALHALLA_URL", PUBLIC).rstrip("/")


def _ask(path: str, body: dict, patience: _Patience | None):
    now = time.monotonic()
    with _slow_lock:
        paused_until = _slow_until.get(path, 0.0)
    if now < paused_until:
        raise TooSlow("the map server was too slow a few minutes ago")
    left = patience.until - now if patience else ANSWER_S
    try:
        if left <= 0:
            raise http.TimedOut("the map server is very slow right now")
        answer = http.post_json(
            f"{_base()}/{path}", body,
            timeout=max(5.0, min(ANSWER_S, left)),
            retries=1 if patience and left < 10.0 else None,
            deadline=patience.until if patience else None,
        )
    except http.TimedOut as e:
        if patience:
            patience.timeouts += 1
        if not patience or left <= 0 or patience.timeouts > 1:
            with _slow_lock:
                _slow_until[path] = time.monotonic() + SLOW_PAUSE_S
            raise TooSlow(str(e)) from e
        raise
    if patience:
        patience.timeouts = 0
    return answer


def _post(path: str, body: dict, patience: _Patience | None = None):
    """Answers (and refusals, such as "route too long") are kept for a day, so trying other stops or cars on the same
    route doesn't ask the shared server again."""
    url = f"{_base()}/{path}"

    def ask():
        cache.prune("route-", cache.DAY)
        try:
            return _ask(path, body, patience)
        except http.FetchError as e:
            if getattr(e.__cause__, "code", None) == 400:      # it would refuse the same question again
                return {"refused": str(e)}
            raise
    data = cache.cached("route-" + hashlib.sha1(json.dumps([url, body], sort_keys=True).encode()).hexdigest()[:20], cache.DAY, ask)
    if isinstance(data, dict) and "refused" in data:
        raise Refused(data["refused"])
    return data


def heights(shape: list[list[float]], step_m: float) -> list[tuple[float, float]]:
    """Ground height every step_m metres along the shape: [(km, metres)]."""
    data = _post("height", {"encoded_polyline": polyline.encode(shape), "range": True, "resample_distance": step_m,
                            "height_precision": 1})
    rows = (data or {}).get("range_height") or []
    out = [(float(d) / 1000, float(h)) for d, h in rows if h is not None]
    if len(out) < 2:
        raise http.FetchError("the elevation service has no heights for this route")
    return out


def _costing(
    truck: TruckSpec | None,
    motorcycle: str | None = None,
    top_speed_kmh: float | None = None,
) -> tuple[str, dict]:
    if truck:
        opts = {"height": truck.height_m, "width": truck.width_m, "length": truck.length_m,
                "weight": truck.weight_t, "axle_count": truck.axles}
        return "truck", {"truck": {k: v for k, v in opts.items() if v}}
    if motorcycle == "motor_scooter":
        opts: dict = {"use_highways": 0.0}
        if top_speed_kmh:
            opts["top_speed"] = max(20, min(120, round(top_speed_kmh)))
        return "motor_scooter", {"motor_scooter": opts}
    if motorcycle == "motorcycle":
        opts = {}
        if top_speed_kmh:
            opts["top_speed"] = max(20, min(140, round(top_speed_kmh)))
        return "motorcycle", ({"motorcycle": opts} if opts else {})
    return "auto", {}


def _trip(body: dict, patience: _Patience) -> dict:
    try:
        answer = _post("route", body, patience)
    except TooSlow:
        raise
    except http.TimedOut:
        answer = _post("route", body, patience)      # once more: the slow spells are often short
    trip = (answer or {}).get("trip") or {}
    if trip.get("status", 0) != 0 or not trip.get("legs"):
        raise GeoError(f"Valhalla found no route ({trip.get('status_message') or 'empty answer'})")
    return trip


def route(places: list[Place], truck: TruckSpec | None = None, with_geometry: bool = False, ferries: bool = True,
          trace: set[int] | None = None, motorcycle: str | None = None, top_speed_kmh: float | None = None) -> Route:
    """`trace`: look up road details only for these legs (default: all)."""
    costing, options = _costing(truck, motorcycle=motorcycle, top_speed_kmh=top_speed_kmh)
    if not ferries:      # avoided wherever there is another way
        options = {costing: {**options.get(costing, {}), "use_ferry": 0}}
    body = {"costing": costing, "units": "kilometers", "directions_type": "none"}
    if options:
        body["costing_options"] = options
    def ask(parts: list[list[Place]]) -> dict:
        patience, found = _Patience(len(parts)), []
        for i, part in enumerate(parts, 1):
            progress.step("Finding the route" + (f", part {i} of {len(parts)}" if len(parts) > 1 else ""))
            found.append(_trip({**body, "locations": [_location(p) for p in part]}, patience))
        return found[0] if len(found) == 1 else {"legs": [leg for trip in found for leg in trip["legs"]]}

    def in_parts(one_by_one: bool = False, pre_split: tuple[list[Place], set[int]] | None = None) -> dict:
        way, joins = pre_split if pre_split is not None else _with_joins(places)
        trip = ask([list(pair) for pair in zip(way, way[1:])] if one_by_one else _parts(way))
        return {"legs": _joined(trip["legs"], joins)} if joins else trip

    is_public = http._host(_base()) == http._host(PUBLIC)
    split: tuple[list[Place], set[int]] | None = None
    try:
        if is_public:
            split = _with_joins(places)
            trip = in_parts(pre_split=split)
        else:
            trip = ask([places])
    except http.FetchError as e:
        if "path distance" not in str(e).lower():
            raise
        if not is_public and len(places) >= 3:
            try:
                trip = ask([list(pair) for pair in zip(places, places[1:])])
            except http.FetchError as e2:
                if "path distance" not in str(e2).lower() or not _needs_joins(places):
                    raise
                trip = in_parts(one_by_one=True)
        else:
            if split is None:
                if len(places) < 3 and not _needs_joins(places):
                    raise
                split = _with_joins(places)
            if len(split[0]) < 3:
                raise
            trip = in_parts(one_by_one=True, pre_split=split)      # too long together, but the legs may not be
    legs = [((leg.get("summary") or {}).get("length", 0) * 1000, (leg.get("summary") or {}).get("time", 0))
            for leg in trip["legs"]]
    shape: list[list[float]] = []
    leg_shapes = [polyline.decode(leg.get("shape") or "") for leg in trip["legs"]]
    for pts in leg_shapes:
        shape.extend(pts[1:] if shape and pts and pts[0] == shape[-1] else pts)
    summary = trip.get("summary") or {}
    geometry = shape if with_geometry and len(shape) >= 2 and cumulative_km(shape)[-1] > 0 else None
    r = Route(distance_m=summary.get("length", sum(d for d, _ in legs) / 1000) * 1000,
              duration_s=summary.get("time", sum(t for _, t in legs)), legs=legs, segments=[],
              geometry=geometry, router="valhalla", leg_shapes=leg_shapes,
              tolls=[bool((leg.get("summary") or {}).get("has_toll")) for leg in trip["legs"]])
    try:
        r.segments, missing, pieces = _segments(leg_shapes, costing, options, legs, trace)
        r.detailed = not missing
        if missing:
            r.notes.append(f"the map server gave no road details for {missing} of the {pieces} pieces of this route, so those use each leg's average speed; "
                           "estimate again in a few minutes to fill them in (the rest is kept)")
    except (http.FetchError, GeoError, KeyError, TypeError, ValueError) as e:
        r.segments = [Segment(d / 1000, (d / 1000) / (t / 3600) if t else None, leg=i) for i, (d, t) in enumerate(legs)]
        r.notes.append(f"no per-road speed data ({e}); used each leg's average speed")
    return r


class _Join(Place):
    """A point on the road where a leg too long for the server is cut. `note` is the direction of travel there, in degrees."""


def _location(p: Place) -> dict:
    spot = {"lat": p.lat, "lon": p.lon, "type": "break"}
    if isinstance(p, _Join) and p.note:      # so it's put on the right side of a divided road
        spot.update(heading=int(p.note), heading_tolerance=45)
    return spot


def _needs_joins(places: list[Place]) -> bool:
    return any(haversine_km(a.lat, a.lon, b.lat, b.lon) > LIMIT_KM for a, b in zip(places, places[1:]))


def _with_joins(places: list[Place]) -> tuple[list[Place], set[int]]:
    """The places, with points in between wherever one leg alone is too long, and which of them are such points.
    The points come from OSRM's route, which has no length limit."""
    way, joins = [places[0]], set()
    for a, b in zip(places, places[1:]):
        if haversine_km(a.lat, a.lon, b.lat, b.lon) > LIMIT_KM:
            progress.step("Splitting a long drive into parts")
            try:
                cuts = _cuts(osrm.line(a, b))
            except GeoError as e:
                raise http.FetchError(f"couldn't split a drive too long for the map server: {e}") from e
            for cut in cuts:
                joins.add(len(way))
                way.append(cut)
        way.append(b)
    return way, joins


def _cuts(line: list[list[float]]) -> list[_Join]:
    """Points that cut this road into equal parts, as few as the server's limit allows."""
    km = cumulative_km(line)
    for n in range(2, len(line)):
        at = [bisect_left(km, km[-1] * i / n) for i in range(1, n)]
        ends = [line[0], *(line[i] for i in at), line[-1]]
        if all(haversine_km(p[1], p[0], q[1], q[0]) <= STRAIGHT_KM for p, q in zip(ends, ends[1:])):
            break
    else:
        raise GeoError("the road between them isn't known in enough detail")
    out = []
    for i in at:
        lo = i - 1
        while lo > 0 and line[lo] == line[i]:
            lo -= 1
        hi = min(i + 1, len(line) - 1)
        while hi < len(line) - 1 and line[hi] == line[i]:
            hi += 1
        p, q = line[lo], line[hi]
        dlon, dlat = (q[0] - p[0]) * math.cos(math.radians(line[i][1])), q[1] - p[1]
        note = str(round(math.degrees(math.atan2(dlon, dlat)) % 360) % 360) if (dlon or dlat) else None
        spot = f"{line[i][1]:.6f},{line[i][0]:.6f}"
        out.append(_Join(query=spot, name=spot, address=spot, lat=line[i][1], lon=line[i][0], note=note))
    return out


def _joined(legs: list[dict], joins: set[int]) -> list[dict]:
    """The legs between the trip's own places. Leg i ends at point i + 1."""
    out: list[dict] = []
    for i, leg in enumerate(legs):
        if i not in joins:
            out.append(leg)
            continue
        a, b = out[-1].get("summary") or {}, leg.get("summary") or {}
        before, after = (polyline.decode(x.get("shape") or "") for x in (out[-1], leg))
        out[-1] = {"summary": {"length": a.get("length", 0) + b.get("length", 0), "time": a.get("time", 0) + b.get("time", 0),
                               "has_toll": bool(a.get("has_toll") or b.get("has_toll"))},
                   "shape": polyline.encode(before + (after[1:] if before and after and before[-1] == after[0] else after))}
    return out


def _parts(places: list[Place]) -> list[list[Place]]:
    """The trip in as few parts as the public server accepts, each starting where the one before ended."""
    parts, km = [[places[0]]], 0.0
    for a, b in zip(places, places[1:]):
        leg = haversine_km(a.lat, a.lon, b.lat, b.lon)
        if km and km + leg > STRAIGHT_KM:
            parts.append([a])
            km = 0.0
        parts[-1].append(b)
        km += leg
    return parts


def _chunks(shape: list[list[float]], max_km: float = CHUNK_KM) -> list[list[list[float]]]:
    """Split the route shape into consecutive pieces of at most max_km, sharing their end points."""
    if not shape:
        return []
    chunks, current, km = [], [shape[0]], 0.0
    for prev, pt in zip(shape, shape[1:]):
        step = haversine_km(prev[1], prev[0], pt[1], pt[0])
        if km + step > max_km and len(current) > 1:
            chunks.append(current)
            current, km = [prev], 0.0
        current.append(pt)
        km += step
    chunks.append(current)
    return chunks


def _trace(points: list[list[float]], costing: str, options: dict, patience: _Patience) -> dict:
    body = {"encoded_polyline": polyline.encode(points), "costing": costing, "units": "kilometers",
            "filters": {"attributes": ATTRIBUTES, "action": "include"}}
    if options:
        body["costing_options"] = options
    # Exact where possible; where it isn't (some ferries, for example) the server matches to the nearest roads itself.
    data = _post("trace_attributes", {**body, "shape_match": "walk_or_snap"}, patience)
    if not (data or {}).get("edges"):
        raise GeoError("trace_attributes returned no edges")
    return data


def _segments(leg_shapes: list[list[list[float]]], costing: str, options: dict, legs: list[tuple[float, float]],
              trace: set[int] | None = None) -> tuple[list[Segment], int, int]:
    """(the road pieces, how many requests went unanswered, how many there were).
    Each leg is matched on its own: the exact match (edge_walk) fails on a line that runs through a stop."""
    chunks = {i: [c for c in _chunks(shape) if len(c) > 1 and cumulative_km(c)[-1] > 0]
              for i, shape in enumerate(leg_shapes)
              if len(shape) > 1 and (trace is None or i in trace)}
    chunks = {i: parts for i, parts in chunks.items() if parts}
    total, done, missing, in_a_row, problem = sum(len(c) for c in chunks.values()), 0, 0, 0, None
    if total == 0:
        return [], 0, 0
    patience, segments = _Patience(total), []
    for i, parts in chunks.items():
        distance_m, seconds = legs[i]
        found = []
        for chunk in parts:
            done += 1
            try:
                if in_a_row > 1:
                    raise problem      # it isn't answering: leave it alone
                progress.step("Reading the roads' details" + (f", {done} of {total}" if total > 1 else ""))
                found += _edges(_trace(chunk, costing, options, patience), i)
                in_a_row = 0
            except (http.FetchError, GeoError) as e:
                refused = isinstance(e, (Refused, GeoError))      # just this piece
                in_a_row, problem = (0 if refused else 2 if isinstance(e, (TooSlow, http.BudgetSpent)) else in_a_row + 1), e
                missing += 1
                km = cumulative_km(chunk)[-1]
                if km > 0:
                    found.append(Segment(km, distance_m / seconds * 3.6 if seconds else None, leg=i))
        # Edges cut by chunk boundaries can be counted twice; the route's own distance is authoritative.
        length = sum(s.length_km for s in found)
        segments += [s.scaled(distance_m / 1000 / length) for s in found] if distance_m > 0 and length > 0 else found
    if missing == total:
        raise problem or GeoError("trace_attributes returned no edges")
    return segments, missing, total


def _edges(data: dict, leg: int) -> list[Segment]:
    segments, admins = [], data.get("admins") or []
    for e in data["edges"]:
        length = float(e.get("length") or 0)
        if length <= 0:
            continue
        admin = {}
        idx = (e.get("end_node") or {}).get("admin_index")
        if isinstance(idx, int) and 0 <= idx < len(admins):
            admin = admins[idx]
        limit = e.get("speed_limit")
        limit = float(limit) if isinstance(limit, (int, float)) and 0 < limit < 200 else None
        segments.append(Segment(
            length_km=length, speed_kmh=float(e["speed"]) if e.get("speed") else None, speed_limit_kmh=limit,
            road_class=str(e.get("road_class") or "unknown"),
            urban=(e.get("density") or 0) >= URBAN_DENSITY or e.get("road_class") in ("residential", "service_other"),
            country=(admin.get("country_code") or None), region=(admin.get("state_code") or None), leg=leg,
            ferry=e.get("use") == "ferry",
            truck_speed_kmh=float(e["truck_speed"]) if e.get("truck_speed") else None,
            structure=bool(e.get("bridge") or e.get("tunnel")),
        ))
    return segments
