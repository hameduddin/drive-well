"""Driving and cycling routes with per-segment speeds. OpenRouteService when keyed, else Valhalla with OSRM fallback."""

from __future__ import annotations

import re
import sys

from .. import config, http
from ..geo import GeoError, Place
from ..trouble import fault

NO_ROAD = re.compile(
    r"no path|impossible route|no suitable edges|no ?route|no ?segment|matching segment|could not (?:be found|find (?:routable )?point)",
    re.I,
)
from . import ors, osrm, valhalla
from .base import Route, Segment, TruckSpec

ROUTERS = ("ors", "valhalla", "osrm")

__all__ = ["ROUTERS", "Route", "Segment", "TruckSpec", "route"]


def route(
    places: list[Place],
    truck: TruckSpec | None = None,
    with_geometry: bool = False,
    ferries: bool = True,
    bicycle: bool = False,
    router: str | None = None,
    motorcycle: str | None = None,
    top_speed_kmh: float | None = None,
) -> Route:
    if router:
        order = [router]
    else:
        configured = config.env("ROUTER")
        if configured:
            order = configured.split(",")
        elif config.ors_key():
            order = ["ors"] if config.is_public() else ["ors", "valhalla", "osrm"]
        else:
            order = ["valhalla", "osrm"]
    errors, no_road = [], False
    for name in order:
        key = name.strip().lower()
        mod = {"ors": ors, "valhalla": valhalla, "osrm": osrm}.get(key)
        if mod is None:
            continue
        if truck and mod is osrm:
            errors.append("osrm: no truck routing")  # still better than nothing: fall through with a note
        try:
            if mod is ors:
                r = mod.route(places, truck=truck, with_geometry=with_geometry, ferries=ferries,
                              bicycle=bicycle, motorcycle=motorcycle)
            elif mod is valhalla:
                r = mod.route(places, truck=truck, with_geometry=with_geometry, ferries=ferries,
                              motorcycle=motorcycle, top_speed_kmh=top_speed_kmh)
            else:
                r = mod.route(places, truck=truck, with_geometry=with_geometry, ferries=ferries)
                if motorcycle == "motor_scooter":
                    r.notes.append("OSRM fallback doesn't avoid motorways for low-speed scooters; verify motorway access")
        except (http.FetchError, GeoError) as e:
            errors.append(f"{key}: {e}")
            no_road = no_road or isinstance(e, GeoError) or bool(NO_ROAD.search(str(e)))
            continue
        if errors:
            r.notes.append("used the fallback router (" + "; ".join(errors) + ")")
        return r
    ends = f"between {places[0].name} and {places[-1].name}" if len(places) == 2 else "through all these stops"
    scrubbed = http._scrub_secrets("; ".join(errors))
    sys.stderr.write(f"route fail ({', '.join(order)}): {scrubbed}\n")
    sys.stderr.flush()
    raise fault(GeoError("no router could find a route (" + "; ".join(errors) + ")"), **(
        {"kind": "no_route", "field": "stops", "short": f"There's no road {ends}" + ("." if ferries else " without a ferry. Allow ferries, or change the stops.")} if no_road else
        {"kind": "retry", "short": "The route services aren't answering. What you entered is fine: try again in a minute."}))
