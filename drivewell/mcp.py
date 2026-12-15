"""Model Context Protocol (MCP) server over stdio: python3 -m drivewell mcp

JSON-RPC 2.0, one message per line on standard input and output. It speaks the current protocol (2026-07-28, where every
request carries its version) and the earlier ones that start with "initialize".
Spec: https://modelcontextprotocol.io/specification/2026-07-28
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import threading
import traceback
from typing import Any, Callable

from . import __version__, api, explain, files, fuels, http, optimize, presets, roadtrips, trip, vehicles
from .geo import GeoError

MODERN = ("2026-07-28",)
LEGACY = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
META = "io.modelcontextprotocol/"
PRICES = ("price", "charge_price")      # a number, or text with a currency and unit
FLEXIBLE = (*PRICES, "battery_health", "start_charge", "vehicle_weight")
MAX_LINE = 4 * 1024 * 1024
INSTRUCTIONS = ("Estimates what a car trip costs in fuel or electricity and its CO2, anywhere in the world. Find a car with find_cars "
                "(or list_presets for heavy trucks, vans and RVs), browse scenic drives with find_road_trips, check local fuel grades with list_fuel_grades, look up how inputs and "
                "models work with explain_concept, read or write trip files with read_trip_file and write_trip_file, and run estimate_trip, "
                "compare_cars or order_stops. Places can be names, addresses or \"lat,lon\". An estimate takes from a few seconds to a minute, "
                "as it uses shared public map servers: don't call it in bulk. Tell the user which rating was used and pass on the notes and sources.")


class Cancelled(Exception):
    pass


def _clean_text(text: str) -> str:
    """Strip CLI-only --flags and 'drivewell ...' commands for MCP callers."""
    t = str(text)
    t = t.replace("'drivewell vehicles NAME'", "find_cars").replace("'drivewell vehicles'", "find_cars")
    t = t.replace("'drivewell presets'", "list_presets").replace("'drivewell fuels COUNTRY'", "list_fuel_grades")
    t = t.replace("--stations all", "stations='all'")
    t = re.sub(r"^--([\w-]+)\s+'([^']*)':\s*", lambda m: f"{m[1].replace('-', '_')} '{m[2]}': ", t)
    t = re.sub(r"\s*\([^)]*'drivewell [^)]*\)", "", t)
    t = re.sub(r"'drivewell [^']*'", "", t)
    t = re.sub(r"\bin --currency\b", "in the display currency", t)
    t = re.sub(r"\bfor a --distance\b", "for a distance-only", t)
    t = re.sub(r"\bwith --(distance|depart)\b", r"with '\1'", t)
    t = re.sub(r"\bsee --basis\b", "see 'basis'", t)
    t = re.sub(r"\bown --fill\b", "own 'fill'", t)
    t = re.sub(r"--([a-z][\w-]*)", lambda m: m[1].replace("-", "_"), t)
    return re.sub(r"\s{2,}", " ", t).strip()


def _clean_result(data: dict) -> dict:
    """Clean CLI flag/station references from notes in tool results."""
    if isinstance(data.get("notes"), list):
        data = {**data, "notes": [_clean_text(n) for n in data["notes"]]}
    if isinstance(data.get("cars"), list):
        data = {**data, "cars": [{**c, **({"notes": [_clean_text(n) for n in c["notes"]]} if isinstance(c.get("notes"), list) else {}),
                                  **({"error": _clean_text(c["error"])} if isinstance(c.get("error"), str) else {})}
                                 for c in data["cars"]]}
    return data


def _options() -> dict[str, dict]:
    """A JSON schema for each estimate option, from the command line's own descriptions."""
    from . import cli
    out = {}
    for a in cli.estimate_actions():
        if isinstance(a, argparse._StoreFalseAction) or a.dest in (*api.CLOSED, *files.SECRET, "stations", "vehicle_id", "trip"):
            continue
        schema: dict[str, Any] = {"type": "number" if a.dest in api.NUMBERS else "integer" if a.dest in api.WHOLE else "boolean" if a.dest in api.SWITCHES else "string"}
        if a.dest in (*PRICES, "battery_health", "start_charge"):
            schema["type"] = ["string", "number"]
        if a.choices:
            schema["enum"] = list(a.choices)
        elif a.dest == "preset":
            schema["enum"] = list(presets.PRESETS)
        if a.dest in api.LISTS:
            schema = {"type": "array", "items": {"type": "string"}}
        text = _clean_text((a.help or a.dest.replace("_", " ")).replace("%%", "%"))
        metavar_note = f" (one of: {a.metavar})" if a.metavar and "|" in str(a.metavar) and str(a.metavar).islower() else ""
        out[a.dest] = schema | {"description": text + metavar_note}
    out["vehicle_id"] = {"type": "string", "description": "the car's id from find_cars, instead of car"}
    return out


CAR_DESCRIPTIONS = {
    "car": "year, make and model, e.g. '2020 Honda Civic 4Dr' or '2018 Skoda Octavia'",
    "id": "car id from find_cars, instead of car",
    "option": "variant number from find_cars, or part of its text",
    "name": "short label for this car in the comparison",
    "preset": "built-in vehicle preset id from list_presets",
    "mpg": "US miles per gallon (combined)",
    "mpg_imp": "imperial (UK) miles per gallon (combined)",
    "l100km": "litres per 100 km (combined)",
    "kwh100km": "kWh per 100 km (electric)",
    "adjust": "percentage difference from the rating, e.g. -8 for 8% worse fuel economy",
    "fuel": "fuel the car needs (default: from the vehicle)",
    "price": "fuel or electricity price for this car, e.g. '1.65 CAD/L' or a bare number",
    "tank": "tank or battery capacity with a unit, e.g. '55L', '14gal', or '75kWh'",
    "battery_health": "electric: capacity left in an older battery, e.g. '90%' or 90",
    "charge_kw": "vehicle's peak DC fast-charging power in kW",
    "charge_price": "public fast-charger or plug-in hybrid charging price per kWh, e.g. 0.59 or '0.59 EUR'",
    "start_charge": "plug-in hybrid: battery charge at the start, e.g. '100%' or 0",
    "vehicle_weight": "vehicle weight with a unit, e.g. '1600kg', '3500lb', or '250st' (or bare number in units)",
    "passengers": "total people in the vehicle including the driver (default: 1)",
    "passenger_weight": "average weight per person, e.g. '75kg', '165lb', or '12st' (default: 75kg)",
    "cargo": "luggage or cargo weight, e.g. '40kg', '90lb', or '6st' (default: 0)",
    "payload": "flat total load in addition to vehicle curb weight and fuel, e.g. '250kg' (replaces passengers and cargo)",
}


def _car_prop(k: str) -> dict[str, Any]:
    desc = CAR_DESCRIPTIONS[k]
    if k in FLEXIBLE:
        return {"type": ["string", "number"], "description": desc}
    if k in api.WHOLE:
        return {"type": "integer", "description": desc}
    if k in api.NUMBERS:
        return {"type": "number", "description": desc}
    if k == "fuel":
        return {"type": "string", "enum": list(fuels.FUEL_CHOICES), "description": desc}
    if k == "preset":
        return {"type": "string", "enum": list(presets.PRESETS), "description": desc}
    return {"type": "string", "description": desc}


CAR = {"type": "object", "description": "a car: \"car\" (year, make and model) or \"id\" (from find_cars), a \"preset\", or a figure; plus optional settings",
       "properties": {k: _car_prop(k) for k in files.CAR_FIELDS}, "additionalProperties": False}


def tools() -> list[dict]:
    options = _options()
    trip_schema = {"type": ["string", "object"],
                   "description": "a road trip id from find_road_trips, or a trip from read_trip_file (either its 'trip' object or the full wrapper), instead of or in addition to the other options, which go over it"}
    stations_opt = {"type": "string",
                    "description": "list numbered fuel stations or fast chargers along the route: 'all', a distance like '120mi' or '200km', or a place name (omitted by default so responses stay compact); then pass 'station N' in fill"}
    read_only = lambda title, online=True: {"title": title, "readOnlyHint": True, "openWorldHint": online}
    schema = lambda properties, *required: {"type": "object", "properties": properties, "required": list(required), "additionalProperties": False}
    shared = {k: v for k, v in options.items() if k not in ("car", "year", "make", "model", "option", "preset", *files.FIGURES, "adjust", "fuel", "vehicle_id", "fill", "no_suggest")}
    return [
        {"name": "estimate_trip", "title": "Estimate a trip", "annotations": read_only("Estimate a trip"),
         "description": "Fuel or electricity use, cost and CO2 of a trip with one car, with fill-ups or charging stops, and the factors that make it cost more or less than usual.",
         "inputSchema": schema({"trip": trip_schema, "stations": stations_opt, **options})},
        {"name": "compare_cars", "title": "Compare cars on a trip", "annotations": read_only("Compare cars on a trip"),
         "description": "The same trip with 2 to 8 cars side by side: cost, CO2, energy, time and stops. The stops stay in the order given.",
         "inputSchema": schema({"cars": {"type": "array", "items": CAR, "minItems": 2, "maxItems": files.MAX_CARS, "description": "2 to 8 cars to compare (yours first)"},
                                "trip": trip_schema, **shared})},
        {"name": "order_stops", "title": "Find a better stop order", "annotations": read_only("Find a better stop order"),
         "description": f"Looks for a better order for 2 to {optimize.MAX_STOPS} stops, keeping the start and the end. Takes one to four minutes: use it only when the user asks for it.",
         "inputSchema": schema({"goal": {"type": "string", "enum": list(optimize.GOALS), "description": "what to optimize for: cost, co2, driving-time, or total-time"},
                                "trip": trip_schema, **options}, "goal")},
        {"name": "find_cars", "title": "Find a car", "annotations": read_only("Find a car", False),
         "description": "Search cars with ratings by any part of their name (\"2018 octavia\", \"f-150\"), worldwide from 1978, "
                        "or browse by year (makes), year and make (models), or year, make and model (variants with their ids).",
         "inputSchema": schema({"query": {"type": "string", "description": "part of a car's name with or without a year, e.g. '2018 octavia' or 'f-150'"},
                                "year": {"type": ["string", "integer"], "description": "model year to browse makes, models or variants"},
                                "make": {"type": "string", "description": "vehicle make, used with year to list models or variants"},
                                "model": {"type": "string", "description": "vehicle model, used with year and make to list variants and their ids"}})},
        {"name": "find_road_trips", "title": "Find road trips", "annotations": read_only("Find road trips", False),
         "description": "Search and filter the offline catalog of scenic road trips worldwide (with pre-geocoded stops). Pass a returned trip id to estimate_trip or compare_cars via 'trip'.",
         "inputSchema": schema({"query": {"type": "string", "description": "search text across title, summary, stops, countries, themes and seasonal notes"},
                                "region": {"type": "string", "enum": list(roadtrips.REGIONS), "description": "region slug, e.g. 'north-america', 'europe', 'middle-east'"},
                                "season": {"type": "string", "enum": list(roadtrips.SEASONS), "description": "best season to drive"},
                                "theme": {"type": "string", "enum": list(roadtrips.THEMES), "description": "scenic theme"},
                                "mode": {"type": "string", "enum": list(roadtrips.MODES), "description": "travel mode: driving or cycling"},
                                "days": {"type": "string", "enum": [*roadtrips.LENGTH_BUCKETS, "week+"], "description": "trip length bucket: day, weekend, week, week+ or epic"},
                                "ev": {"type": "string", "enum": list(roadtrips.EV_LEVELS), "description": "EV fast-charging readiness along the route"},
                                "country": {"type": "string", "description": "2-letter ISO country code, e.g. US, NO, JP, OM"},
                                "min_rating": {"type": "number", "description": "minimum editorial designation rating (4.0, 4.5 or 5.0)"},
                                "sort": {"type": "string", "enum": list(roadtrips.SORT_OPTIONS), "description": "sort order (default: rating)"},
                                "limit": {"type": "integer", "description": "maximum number of road trips to return (default: 20)"},
                                "offset": {"type": "integer", "description": "number of matching road trips to skip for pagination (default: 0)"}})},
        {"name": "list_presets", "title": "List vehicle presets", "annotations": read_only("List vehicle presets", False),
         "description": "List built-in vehicle presets for heavy-duty pickups, vans, RVs, trucks and bicycles not in the car catalogues.",
         "inputSchema": schema({})},
        {"name": "list_fuel_grades", "title": "List fuel grades", "annotations": read_only("List fuel grades", False),
         "description": "List fuel grades sold in a country (with octane, blends and suitability), or list all countries with grade data.",
         "inputSchema": schema({"country": {"type": "string", "description": "ISO country code, e.g. US, DE, GB, JP (omit to list supported countries)"},
                                "fuel": {"type": "string", "enum": list(fuels.FUEL_CHOICES), "description": "what the car needs: shows which grades suit it"},
                                "home": {"type": "string", "description": "compare grades with this country's (ISO country code)"}})},
        {"name": "explain_concept", "title": "Explain a Drive Well concept", "annotations": read_only("Explain a Drive Well concept", False),
         "description": "Explain how a Drive Well input, physics model, or result metric works, with verified sources (omit topic to list all topics).",
         "inputSchema": schema({"topic": {"type": "string", "description": "glossary topic id, e.g. 'car-rating', 'charging-taper', 'factors' (omit to list all topics)"}})},
        {"name": "read_trip_file", "title": "Read a trip file", "annotations": read_only("Read a trip file", True),
         "description": "Reads the text of a trip file (TOML, YAML, JSON), a list of stops (CSV, TOML, YAML, JSON, GeoJSON, GPX, KML, plain text), or a Google/Apple Maps link into a trip for the other tools.",
         "inputSchema": schema({"text": {"type": "string", "description": "full contents of the trip file, list of stops, or map link"},
                                "filename": {"type": "string", "description": "its name, if known: the ending says which format it is"}}, "text")},
        {"name": "write_trip_file", "title": "Write a trip file", "annotations": read_only("Write a trip file", False),
         "description": "The text of a trip file with these settings, to save or share. It opens on Drive Well's web page and command line.",
         "inputSchema": schema({"format": {"type": "string", "enum": list(files.FORMATS), "description": "output format: toml, yaml, or json"},
                                "trip": trip_schema,
                                "cars": {"type": "array", "items": CAR, "maxItems": files.MAX_CARS, "description": "cars to include in the trip file"},
                                **options}, "format")},
    ]


def _trip(args: dict) -> tuple[dict, list[dict], list[str] | None]:
    """(the options without a car, the cars, preserved stop names): a road trip id or trip from read_trip_file with the other arguments over it."""
    args = {k: v for k, v in args.items() if v is not None}
    given = args.pop("trip", None)
    raw_season = args.pop("season_date", False)
    use_season = raw_season if isinstance(raw_season, bool) else str(raw_season).strip().lower() in ("true", "yes", "on", "1")
    if isinstance(given, str):
        if not given.strip():
            raise ValueError("give a road trip id")
        entry = roadtrips.get_trip(given)
        state = roadtrips.to_trip_state(entry, use_season_date=use_season)
        found: dict[str, Any] = {"stops": state["stops"], "round_trip": state["round_trip"]}
        if state.get("depart"):
            found["depart"] = state["depart"]
        if state.get("preset") == "bicycle" and not args.get("cars") and not any(
            args.get(k) not in (None, "")
            for k in ("car", "preset", "vehicle_id", "make", "mpg", "l100km", "kwh100km", "mpg_imp")
        ):
            args["preset"] = "bicycle"
        if state.get("price_for") and args.get("price") in (None, ""):
            user_pf = args.get("price_for")
            if user_pf is None:
                args["price_for"] = list(state["price_for"])
            elif isinstance(user_pf, list):
                fallbacks = api._uncovered_prices(state["price_for"], [str(x) for x in user_pf])
                if fallbacks:
                    args["price_for"] = [*fallbacks, *user_pf]
    elif given is None:
        found = {}
    elif isinstance(given, dict):
        if "trip" in given and isinstance(given["trip"], dict) and set(given) <= {"kind", "trip", "notes"}:
            given = given["trip"]
        found = files.check(given)[0] if given else {}
    else:
        raise ValueError("'trip' must be a road trip id or an object from read_trip_file")
    cars = args.pop("cars", None) or found.pop("cars", [])
    found.pop("cars", None)
    if not isinstance(cars, list):
        raise ValueError("'cars' must be a list")
    if args.get("stops"):
        found.pop("stops", None)
        found.pop("stop_time", None)
    stop_names = [s["place"] for s in found.get("stops") or []] if found.get("stops") else None
    rt_override = args.get("round_trip") if "round_trip" in args else None
    return files.to_body(found, round_trip=rt_override) | args, [files.car_entry(c) for c in cars], stop_names


def _one_car(body: dict, cars: list[dict]) -> dict:
    """With the trip's first car, unless the arguments name another."""
    return files.with_car(body, cars[0]) if cars else body


def _norm_cc(code: Any) -> str | None:
    c = str(code or "").strip().upper()
    return "GB" if c == "UK" else c or None


def call(name: str, args: dict, say: Callable[[str], None]) -> dict:
    if name == "find_cars":
        if isinstance(args.get("year"), bool):
            raise ValueError("'year' must be a year")
        year = None if args.get("year") in (None, "") else str(args["year"]).strip()
        make = None if args.get("make") in (None, "") else str(args["make"]).strip()
        model = None if args.get("model") in (None, "") else str(args["model"]).strip()
        if year and make and model:
            copy_by_id, world_by_id = vehicles._copy(), vehicles._world()

            def variant_fuel(v: dict) -> str:
                if v.get("fuel"):
                    return str(v["fuel"])
                vid = v["value"]
                if vid in copy_by_id:
                    return copy_by_id[vid].get("fuelType1") or ""
                if vid in world_by_id:
                    return world_by_id[vid].get("fuel") or ""
                return ""

            return {"variants": [{"id": v["value"], "variant": v["text"], "kind": v["kind"] or "petrol or diesel",
                                  "market": v["market"], **({"fuel": f} if (f := variant_fuel(v)) else {})}
                                 for v in vehicles.menu(year, make, model)]}
        if year and make:
            return {"models": vehicles.menu(year, make)}
        if year and not args.get("query"):
            return {"makes": vehicles.menu(year)}
        if not args.get("query"):
            raise ValueError("give a query, or a year (with optional make and model)")
        return {"cars": [{k: v for k, v in c.items() if k != "year_given"} for c in vehicles.search(str(args["query"])[:80], 20)]}
    if name == "find_road_trips":
        for field in ("query", "region", "season", "theme", "mode", "days", "ev", "country", "sort"):
            val = args.get(field)
            if val is not None and not isinstance(val, str):
                raise ValueError(f"'{field}' must be a string")
        limit = 20 if args.get("limit") is None else args["limit"]
        offset = 0 if args.get("offset") is None else args["offset"]
        return api.list_road_trips(
            query=args.get("query") or "",
            region=args.get("region") or "",
            season=args.get("season") or "",
            theme=args.get("theme") or "",
            mode=args.get("mode") or "",
            days=args.get("days") or "",
            ev=args.get("ev") or "",
            country=args.get("country") or "",
            min_rating=args.get("min_rating"),
            sort=args.get("sort") or "rating",
            limit=limit,
            offset=offset,
        )
    if name == "list_presets":
        return {"presets": [{"id": p.id, "label": p.label, "fuel": p.fuel, "mpg": p.mpg, "tank_l": p.tank_l,
                             "weight_kg": p.weight_kg, "heavy": p.heavy, "kind": p.kind,
                             **({"kcal_per_km": p.kcal_per_km, "cruise_kmh": p.cruise_kmh} if p.kind == "bicycle" else {})}
                            for p in presets.PRESETS.values()]}
    if name == "list_fuel_grades":
        country = _norm_cc(args.get("country"))
        if not country:
            return {"countries": sorted(fuels._table())}
        rows = fuels.grades(country)
        if not rows:
            raise ValueError(f"no grade data for {country}")
        home = _norm_cc(args.get("home"))
        if home and home.lower() == "start":
            home = None
        if home and not fuels.grades(home):
            raise ValueError(f"no grade data for {home}")
        fuel = args.get("fuel")
        if fuel:
            req = fuels.requirement(str(fuel))
            return {"country": country, "fuel": str(fuel), "grades": fuels.compare(country, req, home)}
        kinds = list(dict.fromkeys(g.kind for g in rows))
        return {"country": country, "grades": [row for kind in kinds for row in fuels.compare(country, fuels.Requirement(kind), home)]}
    if name == "explain_concept":
        raw_topic = args.get("topic")
        if raw_topic is not None and not isinstance(raw_topic, str):
            raise ValueError("'topic' must be a string")
        topic = (raw_topic or "").strip()
        if not topic:
            return {"topics": [{"id": t["id"], "title": t["title"], "group": t["group"]} for t in explain.list_topics()]}
        return explain.get_topic(topic)
    if name == "read_trip_file":
        return _clean_result(files.read(str(args.get("text") or ""), str(args.get("filename") or "")))
    body, cars, stop_names = _trip(args)
    if name == "write_trip_file":
        fmt = body.pop("format", "toml")
        from . import cli
        known = set(vars(cli._parser().parse_args(["estimate"]))) | {"vehicle_id", "variant"}
        for k in body:
            if k not in known or k in (*api.CLOSED, "stations"):
                raise ValueError(f"unknown field '{k}'")
        doc = files.from_body(body, names=stop_names, cars=cars)
        checked, _ = files.check(doc)
        settings = files.to_body({k: v for k, v in checked.items() if k != "cars"})
        doc_cars = checked.get("cars") or []
        if doc_cars:
            for i, car in enumerate(doc_cars):
                own = {k: v for k, v in settings.items() if i == 0 or k not in api.FIRST_ONLY}
                api.request(own | files.car_body(car))
        else:
            tank_s = str(settings.get("tank") or "").lower()
            if tank_s and "kwh" in tank_s:
                stand_in = {"kwh100km": 18}
            elif tank_s and re.search(r"(?<![a-z])k?cal\b", tank_s):
                stand_in = {"preset": "bicycle"}
            else:
                stand_in = {"l100km": 7}
            api.request(settings | stand_in)
        return {"format": fmt, "text": files.dump(doc, fmt)}
    if name == "compare_cars":
        result = api.compare({**body, "cars": cars}, say)
        result.pop("geometry", None)
        return _clean_result(result)
    body = _one_car(body, cars)
    if name == "order_stops":
        goal = body.pop("goal", "cost")
        if not isinstance(goal, str) or goal not in optimize.GOALS:
            raise ValueError(f"'goal' must be one of {', '.join(optimize.GOALS)}")
        return _clean_result(api.order(body, goal, lambda text, n: say(text)))
    stations_filter = str(body.pop("stations", None) or "").strip()
    if stations_filter:
        body["stations"] = stations_filter
    result = api.estimate(body, say)
    if stations_filter:
        if stations_filter.lower() != "all":
            from . import cli
            result["stations"] = cli._near(result, stations_filter)
    else:
        result.pop("stations", None)
    for k in ("geometry", "reorder", "trip_id"):      # long, or local-only web state, of no use in a conversation
        result.pop(k, None)
    return _clean_result(result)


class Server:
    def __init__(self, read, write):
        self.read, self.write = read, write
        self.lock = threading.Lock()
        self._cancel_lock = threading.Lock()
        self.cancelled: dict[Any, threading.Event] = {}
        self.known = {t["name"] for t in tools()}

    def send(self, message: dict) -> None:
        line = json.dumps({"jsonrpc": "2.0", **message}, ensure_ascii=False)
        with self.lock:
            self.write.write(line + "\n")
            self.write.flush()

    def fail(self, id_, code: int, message: str, data=None) -> None:
        self.send({"id": id_, "error": {"code": code, "message": message, **({"data": data} if data else {})}})

    def run(self) -> int:
        working: list[threading.Thread] = []
        while line := self.read.readline(MAX_LINE + 1):
            if len(line) > MAX_LINE:
                if not line.endswith("\n"):
                    while chunk := self.read.readline(MAX_LINE):
                        if chunk.endswith("\n"):
                            break
                self.fail(None, -32600, "request too large")
                continue
            if not line.strip():
                continue
            try:
                message = json.loads(line)
            except (ValueError, RecursionError):
                self.fail(None, -32700, "not valid JSON")
                continue
            if not isinstance(message, dict) or not isinstance(message.get("method"), str):
                if not isinstance(message, dict) or "method" in message:
                    self.fail(None, -32600, "not a JSON-RPC request")
                continue
            params = message.get("params") if isinstance(message.get("params"), dict) else {}
            if "id" not in message:
                which = params.get("requestId")
                if message["method"] == "notifications/cancelled" and not isinstance(which, bool) and isinstance(which, (str, int)):
                    with self._cancel_lock:
                        ev = self.cancelled.get(which)
                    if ev is not None:
                        ev.set()
                continue
            if isinstance(message["id"], bool) or not isinstance(message["id"], (str, int)):
                self.fail(None, -32600, "the request's id must be a string or a number")
                continue
            if message["method"] == "tools/call":      # the only slow one: the rest is answered meanwhile
                with self._cancel_lock:
                    self.cancelled[message["id"]] = threading.Event()
                working = [t for t in working if t.is_alive()] + [threading.Thread(target=self.answer, args=(message["id"], "tools/call", params), daemon=True)]
                working[-1].start()
            else:
                self.answer(message["id"], message["method"], params)
        for t in working:
            t.join(timeout=30)
        return 0

    def answer(self, id_, method: str, params: dict) -> None:
        meta = params.get("_meta") if isinstance(params.get("_meta"), dict) else {}
        version = meta.get(META + "protocolVersion")
        modern = version is not None
        if modern and version not in MODERN:
            return self.fail(id_, -32022, "Unsupported protocol version", {"supported": [*MODERN, *LEGACY], "requested": version})
        me = {"name": "drivewell", "title": "Drive Well", "version": __version__}
        extra: dict[str, Any] = {"resultType": "complete", "_meta": {META + "serverInfo": me}} if modern else {}
        keep = {"ttlMs": 3_600_000, "cacheScope": "public"} if modern else {}
        if method == "initialize":
            asked = params.get("protocolVersion")
            result = {"protocolVersion": asked if asked in LEGACY else LEGACY[0], "capabilities": {"tools": {}}, "serverInfo": me, "instructions": INSTRUCTIONS}
        elif method == "server/discover":
            result = {"supportedVersions": list(MODERN), "capabilities": {"tools": {}}, "instructions": INSTRUCTIONS, "resultType": "complete",
                      "ttlMs": 3_600_000, "cacheScope": "public", "_meta": {META + "serverInfo": me}}
        elif method == "ping":
            result = {}
        elif method == "tools/list":
            result = {"tools": tools(), **keep}
        elif method == "tools/call":
            if params.get("name") not in self.known:
                with self._cancel_lock:
                    self.cancelled.pop(id_, None)
                return self.fail(id_, -32602, f"Unknown tool: {params.get('name')}")
            raw_args = params.get("arguments")
            if raw_args is not None and not isinstance(raw_args, dict):
                with self._cancel_lock:
                    self.cancelled.pop(id_, None)
                return self.fail(id_, -32602, "'arguments' must be an object")
            result = self.work(id_, params, meta.get("progressToken"))
            if result is None:
                return None
        else:
            return self.fail(id_, -32601, f"Method not found: {method}")
        self.send({"id": id_, "result": {**extra, **result}})

    def work(self, id_, params: dict, token) -> dict | None:
        """One tool call's result; None when it was cancelled."""
        with self._cancel_lock:
            stop = self.cancelled.get(id_)
        if stop is None:
            return None
        steps = [0]

        def say(text: str) -> None:
            if stop.is_set():
                raise Cancelled
            if token is not None:
                steps[0] += 1
                self.send({"method": "notifications/progress", "params": {"progressToken": token, "progress": steps[0], "message": text}})
        try:
            data = call(params["name"], params.get("arguments") or {}, say)
            return None if stop.is_set() else {"content": [{"type": "text", "text": json.dumps(data, ensure_ascii=False)}], "structuredContent": data, "isError": False}
        except Cancelled:
            return None
        except trip.NeedsPrice as e:
            text = _clean_text(str(e))
            details = {"error": text, "kind": "price", "places": e.places, "retry": bool(e.retry)}
            return {"content": [{"type": "text", "text": text}], "structuredContent": details, "isError": True}
        except vehicles.VehicleLookupError as e:
            text = _clean_text(str(e) + (f". Choices: {'; '.join(e.choices[:40])}" if e.choices else ""))
        except (GeoError, http.FetchError, ValueError) as e:
            text = _clean_text(str(e))
        except Exception as e:
            traceback.print_exception(e, file=sys.stderr)
            text = "internal error (see the server's log)"
        finally:
            with self._cancel_lock:
                self.cancelled.pop(id_, None)
        return {"content": [{"type": "text", "text": text}], "isError": True}


def serve() -> int:
    read, write = sys.stdin, sys.stdout
    for stream in (read, write):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    sys.stdout = sys.stderr      # nothing but messages may go to standard output
    try:
        return Server(read, write).run()
    except (KeyboardInterrupt, BrokenPipeError):
        return 0
    finally:
        sys.stdout = write
