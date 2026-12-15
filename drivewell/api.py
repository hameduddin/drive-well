"""What the web page and the MCP server both offer, on top of the command line's options: a request is a dict of the estimate
command's option names (dashes as underscores), plus vehicle_id."""

from __future__ import annotations

import base64
import binascii
import math
import re
import threading
from typing import Any, Callable

from . import commute as mod_commute, config, emissions, explore, files, fuels, fx, http, integrations, optimize, presets, prices, progress, references, roadtrips, trip, vehicles, world_prices
from .trouble import Note, about, describe, fault, plain
from .units import KM_PER_MI, currency_for

NUMBERS = ("mpg", "mpg_imp", "l100km", "kwh100km", "adjust", "charge_kw", "min_charger_kw", "tolls", "ferry_fare", "ferry_co2", "summer_price_adjust")
WHOLE = ("axles", "cold_starts", "year", "passengers", "commute_weekends", "commute_weeks")
SWITCHES = ("round_trip", "no_suggest", "no_stations", "no_ferries", "season_date", "commute_one_way")
LISTS = ("stops", "fill", "price_for", "charge_price_for", "grade", "stop_time", "grid_co2")
CLOSED = ("func", "command", "json", "optimize_stops", "config", "save_config", "stops_file", "eia_key", "from_url", "links", "export")      # not for requests
EXPORT_FORMATS = ("gpx", "kml", "ics", "summary")
FIRST_ONLY = ("tank", "battery_health", "charge_kw", "start_charge", "vehicle_weight",
              "truck_height", "truck_length", "truck_weight", "axles")
optimizing = threading.RLock()      # one at a time, as each asks the shared map servers up to optimize.MAX_REQUESTS times


def typed(body: dict) -> dict:
    """The options with the types the command line would give them."""
    out = {}
    for key, value in body.items():
        if value is None or value == "":
            continue
        if key in LISTS:
            if not isinstance(value, list):
                raise ValueError(f"'{key}' must be a list")
            out[key] = [str(v) for v in value]
        elif key in NUMBERS or key in WHOLE:
            try:
                if isinstance(value, bool):
                    raise ValueError
                if key in NUMBERS:
                    out[key] = float(value)
                    if not math.isfinite(out[key]):
                        raise ValueError
                elif isinstance(value, float):
                    if not math.isfinite(value) or not value.is_integer():
                        raise ValueError
                    out[key] = int(value)
                elif isinstance(value, int):
                    out[key] = value
                elif isinstance(value, str):
                    out[key] = int(value.strip())
                else:
                    raise ValueError
            except (TypeError, ValueError, OverflowError):
                whole = "" if key in NUMBERS else "whole "
                raise fault(ValueError(f"'{key}' must be a {whole}number"), field=key, short=f"'{value}' isn't a {whole}number.") from None
        elif key in SWITCHES:
            out[key] = value if isinstance(value, bool) else str(value).strip().lower() in ("true", "yes", "on", "1")
        elif isinstance(value, (dict, list)):
            raise ValueError(f"'{key}' takes a single value")
        else:
            out[key] = str(value)
    return out


def _price_place(item: str) -> str:
    key, sep, _ = str(item).partition("=")
    if not sep:
        return ""
    cc, dash, reg = key.strip().upper().partition("-")
    cc = "GB" if cc == "UK" else cc
    return f"{cc}-{reg}" if dash and reg else cc


def _uncovered_prices(fallbacks: list[str], existing: list[str]) -> list[str]:
    """Return road-trip fallback price_for entries for countries not already covered by `existing`."""
    covered = {_price_place(item) for item in existing}
    if "ALL" in covered:
        return []
    return [item for item in fallbacks if _price_place(item) not in covered]


def _with_road_trip(values: dict) -> dict:
    """Expand a road trip id (`trip` + optional `season_date`) without overriding explicit caller fields."""
    out = dict(values)
    trip_id = out.pop("trip", None)
    use_season = bool(out.pop("season_date", False))
    if not trip_id:
        return out
    with about("trip"):
        entry = roadtrips.get_trip(str(trip_id))
    state = roadtrips.to_trip_state(entry, use_season_date=use_season)
    if not out.get("stops"):
        out["stops"] = [s.get("at") or s["place"] for s in state["stops"]]
        if not out.get("stop_time"):
            rt = out["round_trip"] if "round_trip" in out else state["round_trip"]
            last = len(state["stops"]) if rt else len(state["stops"]) - 1
            times = [f"{i}={s['time']}" for i, s in enumerate(state["stops"], 1) if s.get("time") and 1 < i <= last]
            if times:
                out["stop_time"] = times
    if "round_trip" not in out:
        out["round_trip"] = state["round_trip"]
    if use_season and not out.get("depart") and state.get("depart"):
        out["depart"] = state["depart"]
    if state.get("price_for") and out.get("price") in (None, ""):
        existing = list(out.get("price_for") or [])
        fallbacks = _uncovered_prices(state["price_for"], existing)
        if fallbacks:
            out["price_for"] = [*fallbacks, *existing]
    if state.get("preset") == "bicycle" and not any(
        out.get(k) not in (None, "")
        for k in ("car", "preset", "vehicle_id", "make", "mpg", "l100km", "kwh100km", "mpg_imp")
    ):
        out["preset"] = "bicycle"
    return out


def request(body: dict) -> trip.TripRequest:
    from . import cli
    if not isinstance(body, dict):
        raise ValueError("the request must be a JSON object")
    args = cli._parser().parse_args(["estimate"])
    known = set(vars(args)) | {"vehicle_id", "variant"}
    for key in body:
        if key not in known or key in CLOSED:
            raise ValueError(f"unknown field '{key}'")
    for key, value in _with_road_trip(typed(body)).items():
        setattr(args, key, value)
    args.no_prompt = True      # nobody is at the terminal to choose
    for name, choices in cli.choices().items():
        if name in vars(args) and getattr(args, name) is not None and getattr(args, name) not in choices:
            raise fault(ValueError(f"'{name}' must be one of {', '.join(choices)}"), field=name)
    return cli.build_request(args)


def _quiet(text: str) -> None:
    pass


def estimate(body: dict, say: Callable[[str], None] = _quiet) -> dict:
    req = request(body)
    req.geometry = req.explain = True
    with progress.reporting(say):
        return {**trip.plan_trip(req), "reorder": optimize.availability(req)}


def order(body: dict, goal: str, say: Callable[[str, int], None]) -> dict:
    if not optimizing.acquire(blocking=False):
        raise Busy("another stop order is being worked out; wait for it to finish, or cancel it")
    try:
        return optimize.optimize(request(body), goal, say)
    finally:
        optimizing.release()


class Busy(ValueError):
    pass


# ---- for the web page

PAGE = 3      # raise it when the page needs a newer server; index.html has the same number


def commute_cost(body: dict) -> dict:
    """Compute a commuting cost schedule against an already-planned `trip_id` (zero extra routing calls)."""
    if not isinstance(body, dict):
        raise ValueError("the request must be a JSON object")
    trip_id = body.get("trip_id")
    if not isinstance(trip_id, str) or not trip_id.strip():
        raise fault(ValueError("estimate a trip first before calculating commuting cost"), field="commute")
    hit = explore.get_basis(trip_id.strip())
    if not hit:
        raise fault(ValueError("that trip estimate has expired; run Estimate again"), field="commute")
    basis, _summary = hit

    raw_mode = str(body.get("mode") or "").strip().lower()
    raw_sched = body.get("commute")
    trips_val = body.get("trips")
    if raw_sched and not raw_mode:
        raw_mode, trips_val = mod_commute.parse_schedule(str(raw_sched))
    if not raw_mode:
        raw_mode = "dates" if body.get("dates") else "weekly"
    if raw_mode not in mod_commute.MODES:
        raise fault(ValueError(f"commute mode must be one of {', '.join(mod_commute.MODES)}"), field="commute")

    def _opt_int(val, field: str) -> int | None:
        if val is None or val == "":
            return None
        if isinstance(val, bool):
            raise fault(ValueError(f"'{field}' must be a whole number"), field=field)
        try:
            f = float(val)
            if not math.isfinite(f) or not f.is_integer():
                raise ValueError
            return int(f)
        except (TypeError, ValueError):
            raise fault(ValueError(f"'{field}' must be a whole number"), field=field) from None

    def _opt_float(val, field: str, default: float = 0.0) -> float:
        if val is None or val == "":
            return default
        if isinstance(val, bool):
            raise fault(ValueError(f"'{field}' must be a number"), field=field)
        try:
            f = float(val)
            if not math.isfinite(f):
                raise ValueError
            return f
        except (TypeError, ValueError):
            raise fault(ValueError(f"'{field}' must be a number"), field=field) from None

    trips_int = _opt_int(trips_val, "commute") if raw_mode != "dates" else None
    if raw_mode != "dates" and trips_int is None:
        trips_int = {"weekly": 5, "monthly": 20, "annual": 240}[raw_mode]
    weekends_int = _opt_int(body.get("weekends"), "commute_weekends")
    weeks_raw = _opt_int(body.get("weeks_per_year"), "commute_weeks")
    weeks_int = mod_commute.DEFAULT_WEEKS_PER_YEAR if weeks_raw is None else weeks_raw
    depart_time = str(body.get("depart_time") or "").strip() or (
        f"{basis.req.conditions.depart:%H:%M}" if basis.req.conditions.depart else mod_commute.DEFAULT_DEPART_TIME
    )
    ret_raw = str(body.get("return_time") or "").strip()
    return_time = ret_raw or basis.req.return_depart or None
    rt_raw = body.get("round_trip")
    round_trip = True if rt_raw is None else (rt_raw if isinstance(rt_raw, bool) else str(rt_raw).strip().lower() in ("true", "yes", "on", "1"))
    seas_raw = body.get("seasonal")
    seasonal = True if seas_raw is None else (seas_raw if isinstance(seas_raw, bool) else str(seas_raw).strip().lower() in ("true", "yes", "on", "1"))
    month_raw = str(body.get("month") or "").strip() or None
    summer_adj = _opt_float(body.get("summer_price_adjust"), "summer_price_adjust", 0.0)
    dates_expr = str(body.get("dates") or "").strip()
    exclude_expr = str(body.get("exclude") or "").strip()
    parsed_dates = mod_commute.parse_dates(dates_expr, exclude_expr) if raw_mode == "dates" else ()

    spec = mod_commute.CommuteSpec(
        mode=raw_mode,
        trips=trips_int,
        weekends=weekends_int,
        depart_time=depart_time,
        return_time=return_time,
        round_trip=round_trip,
        seasonal=seasonal,
        weeks_per_year=weeks_int,
        month=month_raw,
        dates=parsed_dates,
        dates_expr=dates_expr,
        exclude_expr=exclude_expr,
        summer_price_adjust=summer_adj,
    )
    refs: set[str] = set()
    res = mod_commute.estimate_commute(basis, spec, refs)
    return {"commute": res, "references": references.cite(refs)}


def for_page(result: dict) -> dict:
    """The result with its notes in the page's words, and those that ask for something apart, with the field they're about."""
    def sentence(n: Note) -> str:
        text = re.sub(r"; enter (it|your own)\b.*$", "", plain(n)).rstrip()
        return text if text.endswith((".", "!", "?")) else text + "."

    def split(notes: list[str]) -> tuple[list[dict], list[str]]:
        act = [{"text": sentence(n), "field": n.field, "retry": n.retry, "place": n.place} for n in notes if isinstance(n, Note)]
        return act, [plain(n) for n in notes if not isinstance(n, Note)]
    act, notes = split(result["notes"])
    out = {**result, "attention": act, "notes": notes}
    if "cars" in result:
        out["cars"] = [{**c, "error": c["error"] and "No price yet.", "notes": [plain(n) for n in c.get("notes", [])]} for c in result["cars"]]
    else:
        out["links"] = integrations.export_links(result)
    return out


# ---- several cars on one trip

def compare(body: dict, say: Callable[[str], None] = _quiet, eia_key: str | None = None,
            on_ready: Callable[[], None] | None = None) -> dict:
    """The same trip with each of `body["cars"]`, the first being yours. Places, roads, hills and weather are looked up once."""
    if not isinstance(body, dict):
        raise ValueError("the request must be a JSON object")
    body = dict(body)
    cars = files.check({"cars": body.pop("cars", None) or []})[0].get("cars", []) if body.get("cars") else []
    if len(cars) < 2:
        raise ValueError("give at least two cars to compare")
    requests, notes, first, pump = [], [], None, None
    for i, car in enumerate(cars):
        own = {k: v for k, v in body.items() if i == 0 or k not in FIRST_ONLY}
        car_b = files.car_body(car)
        # If comparing a bicycle alongside motor vehicles, strip trip-level passenger args from the bicycle entry
        car_pid = str(car_b.get("preset") or "").strip().lower()
        car_txt = str(car_b.get("car") or "").strip()
        is_bike_c = car_pid == "bicycle" or (car_txt and presets.match_bicycle(car_txt))
        if is_bike_c:
            own = {k: v for k, v in own.items() if k not in ("passengers", "passenger_weight")}
        # If the car sets flat payload (or people load) explicitly, don't let the trip-level opposite mode collide
        if car_b.get("payload") is not None:
            own = {k: v for k, v in own.items() if k not in ("passengers", "passenger_weight", "cargo")}
        elif any(car_b.get(k) is not None for k in ("passengers", "passenger_weight", "cargo")):
            own = {k: v for k, v in own.items() if k != "payload"}
        try:
            with about(car=i):
                req = request(own | car_b)
        except vehicles.VehicleLookupError as e:
            raise fault(type(e)(f"{car.get('name') or car.get('car') or f'car {i + 1}'}: {e}", e.choices), **e.about) from None
        if eia_key:
            req.eia_key = eia_key
        req.fills, req.list_stations, req.geometry, req.suggest_stops = [], False, True, True
        kind = fuels.requirement(req.fuel or req.economy.fuel).kind
        req.find_stations = req.find_stations and kind == "electricity"      # where a car fills up doesn't change what it burns
        first = first or kind
        pump = pump or (kind if kind not in ("electricity", "carbs") else None)
        # A price per kWh is for the cars that charge. One per kcal/100kcal is for bicycles. One per litre or gallon,
        # and a grade, are for those on the same fuel as the first car that fills up. One without a unit is for cars like the first.
        def fits(p, kind=kind, first=first, pump=pump):
            if p.fuel:
                return kind == p.fuel
            if not p.unit:
                return kind == first
            if p.unit == "kWh":
                return kind == "electricity"
            if p.unit in ("kcal", "100kcal"):
                return kind == "carbs"
            return kind == pump
        fuel_prices = {k: v for k, v in req.region_prices.items() if fits(v)}
        price = req.price if req.price is None or car.get("price") or fits(req.price) else None
        left_out = [p for p in (req.price, *req.region_prices.values()) if p and not p.fuel and not fits(p) and not (p is req.price and car.get("price"))]
        if any(not p.unit or (kind not in ("electricity", "carbs") and p.unit not in ("kWh", "kcal", "100kcal")) for p in left_out) or (req.grade and kind not in ("electricity", "carbs", pump)):
            notes.append("a price or grade you entered is used only for the cars on that fuel; the others use automatic prices")
        req.price, req.region_prices, req.grade = price, fuel_prices, req.grade if kind == pump else None
        if kind != "electricity" and not req.economy.plug:
            req.power_prices = {}
        requests.append(req)
    if not any(len([s.strip() for s in r.stops if s and s.strip()]) >= 2 or r.distance_km for r in requests[:1]):
        raise fault(ValueError("give a start and a destination, or a distance"), field="stops")
    if on_ready is not None:
        on_ready()
    if body.get("fill"):
        notes.append("your own fill-up stops aren't used in a comparison: each car's stops are planned for it")
    shared: dict[Any, dict] = {}
    results: list[dict | None] = [None] * len(cars)
    problems: list[str | None] = [None] * len(cars)
    unpriced: dict[int, trip.NeedsPrice] = {}
    with progress.reporting(say):
        places = None
        # electric cars one after the other: the chargers along the route are then looked up once
        for i in sorted(range(len(cars)), key=lambda i: (i > 0, requests[i].find_stations)):
            name = _name(cars[i], requests[i])
            progress.step(f"Estimating {name}")
            e_i = requests[i].economy
            r_prof = ("bicycle" if e_i and e_i.kind == "bicycle"
                      else ("motor_scooter" if not e_i.motorway_ok else "motorcycle") if e_i and e_i.two_wheeler
                      else "auto")
            kept = shared.setdefault((repr(requests[i].truck), r_prof, e_i.top_speed_kmh if e_i else None), {"places": places})
            try:
                results[i] = trip.plan_trip(requests[i], kept=kept)
            except trip.NeedsPrice as e:
                problems[i], unpriced[i] = str(e), e
            places = kept.get("places") or places
    needs = _all_needs(unpriced)
    if not any(results):
        e = unpriced[min(unpriced)]
        raise trip.NeedsPrice(str(e), e.short, needs, e.retry)
    return {**_side_by_side(cars, requests, results, problems, notes), "needs": needs}


def _all_needs(unpriced: dict) -> list[dict]:
    """Every price the cars lack, each once."""
    out: list[dict] = []
    for i in sorted(unpriced):
        out += [p for p in unpriced[i].places if p not in out]
    return out


def _name(car: dict, req: trip.TripRequest) -> str:
    if car.get("name"):
        return str(car["name"])
    if req.vehicle_label:
        return req.vehicle_label
    return next(f"{car[k]:g} {unit}" if isinstance(car[k], (int, float)) else f"{car[k]} {unit}" for k, unit in
                (("mpg", "MPG"), ("mpg_imp", "MPG (imperial)"), ("l100km", "L/100 km"), ("kwh100km", "kWh/100 km")) if car.get(k))


def _side_by_side(cars: list, requests: list, results: list, problems: list, notes: list[str]) -> dict:
    base = next(r for r in results if r)
    common = [n for n in base["notes"] if all(n in r["notes"] for r in results if r)]
    rows = []
    for car, req, r, problem in zip(cars, requests, results, problems):
        row = {"name": _name(car, req), "vehicle": req.vehicle_label, "car": car, "error": problem}
        if r:
            c, plug = r["consumption"], r["plug_in"]
            all_electric = bool(plug and plug["kwh"] and not r["energy"]["amount"])
            if all_electric and (c["value"] is None or "kWh" not in c["unit"]):
                e_unit = "kWh/100 mi" if r["units"] == "us" else "kWh/100 km"
                e_rated = round(req.economy.plug.combined * (KM_PER_MI if r["units"] == "us" else 1.0), 1) if req.economy.plug else None
                e_val = round(plug["kwh"] / r["distance"] * 100, 1) if r["distance"] else e_rated
                eco = {"value": e_val, "unit": e_unit, "rated": e_rated if e_rated is not None else e_val, "source": c["details"], "battery_only": True}
            else:
                eco = {"value": c["value"], "unit": c["unit"], "rated": c["rated"], "source": c["details"],
                       **({"battery_only": True} if all_electric else {})}
            used_prices = [{"where": "-".join(x for x in (g["country"], g["region"]) if x), **g["price"], "grade": g["grade_name"]}
                           for g in r["regions"] if g["price"] and g["energy"]]
            if plug and plug["kwh"] and plug["price"] is not None:
                used_prices.append({"where": "", "amount": plug["price"], "currency": r["cost"]["currency"], "unit": "kWh",
                                    "source": plug["source"], "as_of": None, "grade": None})
            row |= {"cost": r["total_cost"], "energy_cost": r["cost"]["estimate"], "low": r["cost"]["low"], "high": r["cost"]["high"],
                    "distance": r["distance"], "distance_unit": r["distance_unit"],
                    "cost_per_distance": round(r["total_cost"] / r["distance"], 3) if r["distance"] else None,
                    "energy": r["energy"], "battery_kwh": plug["kwh"] if plug and plug["kwh"] else None, "fuel": r["fuel"]["needs"],
                    "vehicle_kind": r.get("vehicle_kind", req.economy.kind), "bike": r.get("bike"),
                    "economy": eco,
                    "co2_kg": r["emissions"]["total_kg"], "co2": r["emissions"]["total"], "exhaust_kg": r["emissions"]["exhaust_kg"], "exhaust": r["emissions"]["exhaust"],
                    "driving_s": r["time"]["driving_s"], "total_s": r["time"]["total_s"], "stops": len(r["fills"]), "charging": bool(r["charging"]),
                    "prices": used_prices,
                    **({"commute": r["commute"]} if r.get("commute") else {}),
                    "notes": [n for n in r["notes"] if n not in common]}
        rows.append(row)
    done = [i for i, r in enumerate(results) if r]
    refs = {x["id"]: x for r in results if r for x in r["references"]}
    return {"cars": rows, "cheapest": min(done, key=lambda i: rows[i]["cost"]), "lowest_co2": min(done, key=lambda i: rows[i]["co2_kg"]),
            "currency": base["cost"]["currency"], "distance": base["distance"], "distance_unit": base["distance_unit"], "units": base["units"], "round_trip": base["round_trip"],
            "stops": [s["name"] for s in base["stops"]],
            "stop_points": [{"name": s["name"], "address": s["address"], "lat": s["lat"], "lon": s["lon"]} for s in base["stops"]],
            **({"geometry": base["geometry"]} if base.get("geometry") else {}),
            "router": base["router"], "conditions": base["conditions"], "notes": list(dict.fromkeys(notes + common)),
            "references": [refs[k] for k in sorted(refs)]}


# ---- currencies and pump units

REGION_NAMES: dict[str, dict[str, str]] = {
    "US": {
        "AK": "Alaska", "AL": "Alabama", "AR": "Arkansas", "AZ": "Arizona", "CA": "California",
        "CO": "Colorado", "CT": "Connecticut", "DC": "District of Columbia", "DE": "Delaware",
        "FL": "Florida", "GA": "Georgia", "HI": "Hawaii", "IA": "Iowa", "ID": "Idaho",
        "IL": "Illinois", "IN": "Indiana", "KS": "Kansas", "KY": "Kentucky", "LA": "Louisiana",
        "MA": "Massachusetts", "MD": "Maryland", "ME": "Maine", "MI": "Michigan", "MN": "Minnesota",
        "MO": "Missouri", "MS": "Mississippi", "MT": "Montana", "NC": "North Carolina",
        "ND": "North Dakota", "NE": "Nebraska", "NH": "New Hampshire", "NJ": "New Jersey",
        "NM": "New Mexico", "NV": "Nevada", "NY": "New York", "OH": "Ohio", "OK": "Oklahoma",
        "OR": "Oregon", "PA": "Pennsylvania", "RI": "Rhode Island", "SC": "South Carolina",
        "SD": "South Dakota", "TN": "Tennessee", "TX": "Texas", "UT": "Utah", "VA": "Virginia",
        "VT": "Vermont", "WA": "Washington", "WI": "Wisconsin", "WV": "West Virginia", "WY": "Wyoming",
    },
    "CA": {
        "AB": "Alberta", "BC": "British Columbia", "MB": "Manitoba", "NB": "New Brunswick",
        "NL": "Newfoundland and Labrador", "NS": "Nova Scotia", "NT": "Northwest Territories",
        "NU": "Nunavut", "ON": "Ontario", "PE": "Prince Edward Island", "QC": "Quebec",
        "SK": "Saskatchewan", "YT": "Yukon",
    },
    "AU": {
        "ACT": "Australian Capital Territory", "NSW": "New South Wales", "NT": "Northern Territory",
        "QLD": "Queensland", "SA": "South Australia", "TAS": "Tasmania", "VIC": "Victoria",
        "WA": "Western Australia",
    },
}


def money() -> dict:
    """For choosing your own prices: the currencies with an exchange rate, and each country's currency, pump unit and priced regions."""
    regions = {"US": sorted(prices.EIA_REGION_OF), "CA": sorted({*world_prices.STATCAN_CITIES.values(), "NU"}), "AU": ["ACT", "NSW", "NT", "QLD", "SA", "TAS", "VIC", "WA"]}
    known = {currency_for(c) for c in emissions.countries()} | set(fx.ECB)
    parent_url, parent_name = config.parent_site()
    return {
        "version": PAGE,
        "public": config.is_public(),
        "provider": "ors" if config.ors_key() else "osm",
        "turnstile_sitekey": config.turnstile_sitekey() or "",
        "theme": config.theme(),
        "parent_url": parent_url,
        "parent_name": parent_name,
        "currencies": sorted(known),
        "countries": [
            {"code": c, "currency": currency_for(c), "unit": "gal" if c == "US" else "L", "regions": regions.get(c, [])}
            for c in sorted(emissions.countries())
        ],
        "region_names": {cc: {code: REGION_NAMES[cc][code] for code in codes} for cc, codes in regions.items()},
    }


# ---- trip files

def read_file(text: str | None, name: str = "", *, bytes_b64: str | None = None) -> dict:
    """files.read(), with each car looked up, so the page can show it: `found` is the listed vehicle, or None with a note.
    `problem` is the first setting that can't be used, as trouble.describe() has it."""
    if bytes_b64 is not None and bytes_b64 != "":
        if not isinstance(bytes_b64, str):
            raise ValueError("'bytes_b64' must be a base64 string")
        cleaned = re.sub(r"\s+", "", bytes_b64)
        if len(cleaned) > ((files.MAX_TEXT + 2) // 3) * 4:
            raise ValueError(f"the file is too large (over {files.MAX_TEXT // 1024} kB)")
        try:
            raw = base64.b64decode(cleaned, validate=True)
        except (binascii.Error, ValueError):
            raise ValueError("the uploaded file data isn't valid base64") from None
        if len(raw) > files.MAX_TEXT:
            raise ValueError(f"the file is too large (over {files.MAX_TEXT // 1024} kB)")
        text_in = files.decode(raw)
    else:
        text_in = str(text or "")
    out = files.read(text_in, str(name or ""))
    out["problem"] = None
    if out["kind"] == "trip":
        try:      # a stand-in for the car, which is checked below
            settings = files.to_body({k: v for k, v in out["trip"].items() if k != "cars"})
            tank_s = str(settings.get("tank") or "").lower()
            has_bike = any(
                str(c.get("preset") or "").strip().lower() == "bicycle"
                or str(c.get("id") or "").strip().lower() in ("bicycle", "preset:bicycle")
                or (c.get("car") and presets.match_bicycle(str(c["car"])))
                for c in (out["trip"].get("cars") or []) if isinstance(c, dict)
            )
            if tank_s and "kwh" in tank_s:
                stand_in = {"kwh100km": 18}
            elif (tank_s and re.search(r"(?<![a-z])k?cal\b", tank_s)) or has_bike:
                stand_in = {"preset": "bicycle"}
            else:
                stand_in = {"l100km": 7}
            request(settings | stand_in)
        except ValueError as e:
            out["problem"] = describe(e)
    for car in out["trip"].get("cars", []):
        car["found"] = None
        car["kind"] = "EV" if car.get("kwh100km") else "fuel"
        if car.get("car") or car.get("id"):
            try:
                req_v = request(files.car_body({k: x for k, x in car.items() if k in ("car", "id", "option")}))
                v = req_v.vehicle
                if v:
                    car["found"] = {"id": v.id, "year": str(v.year), "make": v.make, "model": v.model, "variant": v.variant, "kind": v.kind}
                    car["kind"] = "EV" if v.is_ev else "PHEV" if v.kind == "Plug-in Hybrid" else "fuel"
                elif req_v.economy and req_v.economy.kind == "bicycle":
                    car["kind"] = "bicycle"
                elif req_v.economy and req_v.economy.kind == "electric":
                    car["kind"] = "EV"
            except (LookupError, ValueError, http.FetchError) as e:
                out["notes"].append(f"{car.get('name') or car.get('car') or car['id']}: {describe(e)['error']}")
        elif car.get("preset"):
            try:
                p = presets.get(str(car["preset"]))
                car["kind"] = "bicycle" if p.kind == "bicycle" else ("EV" if p.fuel == "electricity" else "fuel")
            except ValueError as e:
                out["notes"].append(f"{car.get('name') or car['preset']}: {describe(e)['error']}")
    return out


def write_file(body: dict, fmt: str, names: list[str] | None = None, cars: list[dict] | None = None) -> str:
    """A trip file from a request; see files.from_body."""
    return files.dump(files.from_body({k: v for k, v in body.items() if k != "cars"}, names, cars or []), fmt)


def export_result(result: dict, fmt: str, *, depart: Any = None) -> dict:
    """Export a trip result as GPX, KML, ICS calendar, or Markdown summary."""
    if not isinstance(result, dict):
        raise ValueError("'result' must be a JSON object")
    if not isinstance(fmt, str):
        raise ValueError("'format' must be a string")
    key = fmt.strip().lower()
    if key == "gpx":
        return {"text": integrations.to_gpx(result), "ext": "gpx"}
    if key == "kml":
        return {"text": integrations.to_kml(result), "ext": "kml"}
    if key == "ics":
        return {"text": integrations.to_ics(result, depart=depart), "ext": "ics"}
    if key == "summary":
        return {"text": integrations.to_summary(result), "ext": "md"}
    raise ValueError(f"unknown export format '{fmt}' (use {', '.join(EXPORT_FORMATS)})")


# ---- road trips library

def _opt_float(value: Any, name: str) -> float | None:
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise ValueError(f"'{name}' must be a number")
    try:
        num = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"'{name}' must be a number") from None
    if not math.isfinite(num):
        raise ValueError(f"'{name}' must be a number")
    return num


def _opt_nonneg_int(value: Any, name: str, *, default: int | None = None) -> int | None:
    if value is None or value == "":
        return default
    if isinstance(value, bool):
        raise ValueError(f"'{name}' must be a non-negative integer")
    try:
        if isinstance(value, float):
            if not math.isfinite(value) or not value.is_integer():
                raise ValueError
            num = int(value)
        elif isinstance(value, int):
            num = value
        elif isinstance(value, str):
            num = int(value.strip())
        else:
            raise ValueError
    except (TypeError, ValueError):
        raise ValueError(f"'{name}' must be a non-negative integer") from None
    if num < 0:
        raise ValueError(f"'{name}' must be a non-negative integer")
    return num


def list_road_trips(
    *,
    query: str = "",
    region: str = "",
    season: str = "",
    theme: str = "",
    mode: str = "",
    days: str = "",
    ev: str = "",
    country: str = "",
    min_rating: Any = None,
    sort: str = "rating",
    limit: Any = None,
    offset: Any = 0,
) -> dict:
    """Search and filter the road trips library, with catalog metadata for UI/CLI/MCP."""
    min_r = _opt_float(min_rating, "min_rating")
    lim = _opt_nonneg_int(limit, "limit", default=None)
    off = _opt_nonneg_int(offset, "offset", default=0)
    assert off is not None
    result = roadtrips.search_trips(
        query=query,
        region=region,
        season=season,
        theme=theme,
        mode=mode,
        days=days,
        ev=ev,
        country=country,
        min_rating=min_r,
        sort=sort,
        limit=lim,
        offset=off,
    )
    return {
        **result,
        "regions": [{"id": k, "label": v} for k, v in roadtrips.REGIONS.items()],
        "seasons": [{"id": k, "label": v} for k, v in roadtrips.SEASONS.items()],
        "themes": [{"id": k, "label": v} for k, v in roadtrips.THEMES.items()],
        "modes": [{"id": k, "label": v} for k, v in roadtrips.MODES.items()],
        "ev_levels": [{"id": k, "label": v} for k, v in roadtrips.EV_LEVELS.items()],
    }


def get_road_trip(trip_id: str, *, use_season_date: bool = False) -> dict:
    """Return one road trip (with resolved sources and external links) plus its web/API form state."""
    if not isinstance(trip_id, str) or not trip_id.strip():
        raise ValueError("missing parameter 'id'")
    entry = roadtrips.get_trip(trip_id)
    state = roadtrips.to_trip_state(entry, use_season_date=bool(use_season_date))
    return {"trip": roadtrips.enrich_trip(entry), "state": state}
