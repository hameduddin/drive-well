"""Puts it together: places -> route -> fuel model -> prices by region -> cost and tank plan."""

from __future__ import annotations

import math
import re
from bisect import bisect_left
from dataclasses import dataclass, field, replace
from datetime import date
from typing import Any

from . import economy as economies
from . import load as vload
from . import charging, commute, config, emissions, explore, factors, fuels, fx, geo, http, prices, progress, references, refuel, resistance, routing, stations, temperature, towing, weather, world_prices
from .geo import GeoError
from .model import Conditions, Economy, Run, by_the_hour, run as run_model, run_plug_in
from .prices import FuelPrice, OwnPrice
from .routing import valhalla
from .routing.base import Segment, TruckSpec
from .trouble import Note, about, fault, service
from .units import KM_PER_MI, L_PER_GAL, currency_for, money
from .volume import Amount


class NeedsPrice(ValueError):
    """No automatic price covers part of the trip and the caller gave none. `short` says so without the command line's options;
    `places` are what's missing: {"country", "region", "unit", "currency", "fuel" (its kind)}."""

    def __init__(self, text: str, short: str | None = None, places=(), retry: bool = False):
        super().__init__(text)
        self.short, self.places, self.retry = short or text, list(places), retry      # retry: a price source didn't answer, so it may work later


def _lacking(where: tuple, kind: str) -> dict:
    return {"country": where[0], "region": where[1], "unit": "kWh" if kind == "electricity" else _pump_unit(where[0]), "currency": currency_for(where[0]), "fuel": kind}


@dataclass
class TripRequest:
    stops: list[str] = field(default_factory=list)
    economy: Economy | None = None
    vehicle_label: str | None = None
    vehicle: Any = None                              # the listed vehicles.Vehicle, when there is one
    conditions: Conditions = field(default_factory=Conditions)
    # Your own prices: numbers, or prices.OwnPrice with a currency and unit. The place is "DE", "US-CA" or "ALL".
    price: float | OwnPrice | None = None            # for the whole trip; a bare number is per display unit, in the display currency
    region_prices: dict[str, float | OwnPrice] = field(default_factory=dict)  # a bare number is in local currency, per local pump unit
    power_prices: dict[str, float | OwnPrice] = field(default_factory=dict)   # electricity at home, when given per kWh
    currency: str | None = None
    units: str | None = None
    round_trip: bool = False
    distance_km: float | None = None
    country: str | None = None
    region: str | None = None
    grade: str | None = None
    fuel: str | None = None
    eia_key: str | None = None
    truck: TruckSpec | None = None
    tank: float | None = None                         # litres or kWh
    start_fuel: Amount | None = None
    reserve: Amount | None = None
    fills: list[tuple] = field(default_factory=list)  # your stops: (where, Amount or None for automatic[, charger kW])
    list_stations: bool = False                       # give the stations along the route even when none is needed
    min_charger_kw: float | None = None               # electric: slowest charger to suggest
    home: str | None = None                           # compare fuel grades with this country's; default: where the trip starts
    suggest_stops: bool = True
    find_stations: bool = True
    geometry: bool = False
    cold_starts: int | None = None                    # None: one, or two for a round trip
    weather: bool = False                             # look temperatures up along the way
    weather_default: bool = False                     # nobody asked for it: do without, quietly, where there's no place to look up
    battery_health: float | None = None               # electric: share of the original capacity left
    charge_to: Amount | None = None                   # electric: highest level at suggested charging stops (default 80% if enough)
    charge_kw: float | None = None                    # electric: the car's highest fast-charging power
    charge_price: float | OwnPrice | None = None      # electric: price per kWh at public fast chargers, display currency
    charge_prices: dict[str, float | OwnPrice] = field(default_factory=dict)  # the same by place, in local currency
    start_charge: float = 1.0                         # plug-in hybrid: share of the battery charged at the start
    hills: bool = True                                # allow for grades and altitude along the route
    router: str | None = None                         # optional router override: "ors", "valhalla", or "osrm"
    stop_hours: dict[int, float] = field(default_factory=dict)   # time spent at a stop, by its place in `stops` (0 = start)
    ferries: bool = True                              # False: go round wherever there is another way
    # Your own figures for what can't be looked up, in the display currency. A ferry's count once per crossing.
    ferry_fare: float | None = None
    ferry_co2_kg: float | None = None
    ferry_wait_h: float | None = None                 # at the terminal, before each crossing
    tolls: float | None = None                        # for the whole trip
    grid_co2: dict[str, float] = field(default_factory=dict)     # g CO2e per kWh by "CC-REGION", "CC" or "" (everywhere)
    explain: bool = False                             # work out what makes the cost and CO2 high or low (a few extra look-ups)
    load: vload.VehicleLoad = field(default_factory=lambda: vload.DEFAULT_LOAD)
    weight_explicit: bool = False                     # True when user passed --vehicle-weight
    return_depart: str | None = None                  # optional HH:MM return time for round trips
    commute: commute.CommuteSpec | None = None        # optional commuting cost schedule
    notes: list[str] = field(default_factory=list)
    references: set = field(default_factory=set)


class Display:
    def __init__(self, us: bool, electric: bool, bicycle: bool = False):
        self.us, self.electric, self.bicycle = us, electric, bicycle
        self.dist_unit = "mi" if us else "km"
        self.vol_unit = "kcal" if bicycle else ("kWh" if electric else ("gal" if us else "L"))
        self.price_unit = "100 kcal" if bicycle else self.vol_unit

    def dist(self, km: float) -> float:
        return round(km / KM_PER_MI if self.us else km, 1)

    def vol(self, litres: float) -> float:
        if self.bicycle:
            return round(litres) if litres >= 10 else round(litres, 1)
        return round(litres if self.electric else (litres / L_PER_GAL if self.us else litres), 2)

    def unit_price(self, per_litre: float) -> float:
        if self.bicycle:
            return round(per_litre * 100.0, 3)
        return round(per_litre * L_PER_GAL if self.us and not self.electric else per_litre, 3)

    def where(self, km: float) -> str:
        return f"{self.dist(km):,.0f} {self.dist_unit}"

    def speed(self, kmh: float) -> float:
        return round(kmh / KM_PER_MI if self.us else kmh)

    def mass(self, kg: float) -> str:
        show = lambda x: f"{x:,.0f}" if x >= 10 else f"{x:.1f}"
        return f"{show(kg / 0.45359237)} lb ({show(kg)} kg)" if self.us else f"{show(kg)} kg"

    def temp(self, c: float) -> str:
        return f"{c * 1.8 + 32:.0f}°F" if self.us else f"{c:.0f}°C"

    def economy(self, per100: float) -> tuple[float, str]:
        if self.bicycle:
            return (round(per100 / 100 * KM_PER_MI, 1), "kcal/mi") if self.us else (round(per100 / 100, 1), "kcal/km")
        if self.electric:
            return (round(per100 * KM_PER_MI, 1), "kWh/100 mi") if self.us else (round(per100, 1), "kWh/100 km")
        return (round(100 * L_PER_GAL / (KM_PER_MI * per100), 1), "MPG") if self.us else (round(per100, 1), "L/100 km")


BANDS_KMH = [(0, 50), (50, 80), (80, 105), (105, 1e9)]
BAND_LABELS = {"us": ["under 30 mph", "30-50 mph", "50-65 mph", "65+ mph"],
               "metric": ["under 50 km/h", "50-80 km/h", "80-105 km/h", "105+ km/h"]}


SPLIT_TEXT = {"model": "city and highway estimated from earlier years of this model",
              "type": "city and highway estimated from the combined figure"}


def describe_economy(econ: Economy, cond: Conditions, disp: Display, per100_trip: float, warmup: bool = False,
                     part: str = "on this trip") -> dict[str, Any]:
    """Which fuel-economy figure the estimate rests on, where it came from, and what the trip turned it into."""
    show = lambda per100: disp.economy(per100)[0]
    value, unit = disp.economy(per100_trip)
    rated = show(econ.combined)
    bicycle = econ.kind == "bicycle"
    per_vehicle = not econ.heavy and not bicycle  # heavy vehicles and bicycles use one baseline figure
    figures = (f"{show(econ.city):g} city / {show(econ.highway):g} highway / {rated:g} combined {unit}" if per_vehicle
               else f"{rated:g} {unit} flat baseline" if bicycle
               else f"{rated:g} {unit} typical")
    source = econ.source + (f", from a copy of EPA's data dated {econ.as_of}" if econ.as_of else "")
    details = [source] if source else []
    if per_vehicle and econ.split != "rated":
        details.append(SPLIT_TEXT[econ.split])
    original = None
    if econ.original:
        original = {"value": show(econ.original[0]), "source": econ.original[1]}
        details.append(f"replaces {original['value']:g} {unit}, {original['source']}")
    diff = econ.combined / per100_trip - 1 if per100_trip else 0.0  # > 0: goes further per unit of fuel
    if bicycle:
        effort = per100_trip / econ.combined - 1 if econ.combined else 0.0
        causes = ["cycling pace"]
        if cond.path and any(cond.path.height):
            causes.append("hills")
        if cond.path and cond.weather:
            causes.extend(["wind", "rain"])
        if cond.temp_c is not None or cond.weather:
            causes.append("temperature")
        if cond.trailer:
            causes.append("the trailer")
        causes_s = causes[0] if len(causes) == 1 else ", ".join(causes[:-1]) + " and " + causes[-1]
        change = (f"{abs(effort):.0%} {'more' if effort > 0 else 'less'} energy than flat cruising" if abs(effort) >= 0.005
                  else "the same as flat cruising")
        used = f"{value:g} {unit} {part}, {change}, from {causes_s}"
    elif cond.speed_model:
        causes = ["road speeds", "traffic"]
        if (cond.temp_c is not None or cond.weather) and (econ.hybrid or econ.kind == "electric"):
            causes.append("temperature")
        if warmup:
            causes.append("engine warm-up")
        if cond.path and any(cond.path.height):
            causes.append("hills")
        if cond.path and cond.weather:
            causes.extend(["wind", "rain"])
        if cond.trailer:
            causes.append("the trailer")
        causes = ", ".join(causes[:-1]) + " and " + causes[-1]
        change = (f"{abs(diff):.0%} {'better' if diff > 0 else 'worse'} than the combined figure" if abs(diff) >= 0.005
                  else "the same as the combined figure")
        used = f"{value:g} {unit} {part}, {change}, from {causes}"
    else:
        used = (f"{value:g} {unit} for the whole trip ({cond.basis} figure{', plus engine warm-up' if warmup else ''}, "
                "no speed or traffic modelling)")
    return {"value": value, "unit": unit, "rated": rated, "city": show(econ.city) if per_vehicle else None,
            "highway": show(econ.highway) if per_vehicle else None, "split": econ.split if per_vehicle else None,
            "source": source, "as_of": econ.as_of, "original": original, "vs_rated": round(diff, 3),
            "figures": figures, "details": "; ".join(details), "used": used}


COOL_H = 4.0      # after standing this long, an engine counts as cold again; assumption
Pauses = tuple[tuple[float, float], ...]          # (km along the trip, hours)


def plan_trip(req: TripRequest, *, places: list[geo.Place] | None = None, route: routing.Route | None = None,
              kept: dict[str, Any] | None = None) -> dict[str, Any]:
    """`places` and `route`: when they're already known (the route between the places, and back for a round trip).
    `kept`: a dict to share between estimates of the same route, so places, roads and hills are looked up once."""
    charging_stops: Pauses = ()
    fuel_profile: tuple[float, ...] | None = None
    kept = {} if kept is None else kept      # what doesn't change from one pass to the next
    kept.setdefault("places", places)
    kept.setdefault("route", route)
    result: dict[str, Any] = {}
    basis: factors.Basis | None = None
    for _ in range(4):      # charging pauses and fuel burn-down converge in 1-2 passes
        result, found, basis = _plan(req, kept, charging_stops, fuel_profile)
        next_fuel = kept.pop("_next_fuel", None)
        same_charge = (not req.conditions.depart) or (
            len(found) == len(charging_stops) and all(abs(a[0] - b[0]) < 2 and abs(a[1] - b[1]) < 0.05 for a, b in zip(found, charging_stops))
        )
        same_fuel = (next_fuel is None) or (
            fuel_profile is not None and len(next_fuel) == len(fuel_profile)
            and all(abs(a - b) < 0.5 for a, b in zip(next_fuel, fuel_profile))
        )
        if same_charge and same_fuel:
            break
        charging_stops = found
        fuel_profile = next_fuel
    result["factors"] = None
    if req.explain:
        refs = {r["id"] for r in result["references"]}
        result["factors"] = factors.explain(basis, refs)
        result["references"] = references.cite(refs)
    result["commute"] = None
    if req.commute is not None and basis is not None:
        refs = {r["id"] for r in result["references"]}
        result["commute"] = commute.estimate_commute(basis, req.commute, refs)
        result["references"] = references.cite(refs)
    try:
        if basis is not None:
            summary = {
                "distance": result["distance"],
                "distance_unit": result["distance_unit"],
                "units": result["units"],
                "currency": result["cost"]["currency"],
                "cost": result["total_cost"],
                "co2_kg": result["emissions"]["total_kg"],
                "time_s": result["time"]["total_s"],
                "energy": result["energy"],
                "stops": [s["name"] for s in result["stops"]],
                "vehicle": result["vehicle"],
                "electric": result["energy"]["unit"] == "kWh",
                "plug_in": bool(result.get("plug_in")),
                "round_trip": bool(req.round_trip),
                "depart": req.conditions.depart.isoformat(" ", "minutes") if req.conditions.depart else None,
            }
            result["trip_id"] = explore.store_basis(basis, summary)
    except Exception:
        pass
    return result


def _plan(req: TripRequest, kept: dict[str, Any], charging_stops: Pauses,
          fuel_profile: tuple[float, ...] | None = None) -> tuple[dict[str, Any], Pauses, factors.Basis]:
    econ = req.economy
    if econ is None:
        raise ValueError("give a vehicle or its fuel economy")
    need = fuels.requirement(req.fuel or econ.fuel)
    if (need.kind == "electricity") != (econ.kind == "electric"):
        raise fault(ValueError("that fuel doesn't match the vehicle (electric vs. fuel)"), field="fuel", short="That fuel doesn't match the car: one is electric, the other isn't.")
    if (need.kind == "carbs") != (econ.kind == "bicycle"):
        raise fault(ValueError("cyclist carbs only apply to human-powered bicycles"), field="fuel", short="Cyclist carbs only apply to the bicycle option.")
    bicycle = econ.kind == "bicycle"
    refs = set(req.references) | set(econ.references)
    notes = list(req.notes)
    cond = req.conditions

    # --- route
    stops = [s.strip() for s in req.stops if s and s.strip()]
    places: list[geo.Place] = []
    route = None
    if len(stops) >= 2:
        if not kept["places"]:
            kept["places"] = []
            for i, s in enumerate(stops, 1):
                progress.step(f"Finding the places, {i} of {len(stops)}")
                with about("stops", stop=i - 1):
                    kept["places"].append(geo.geocode(s))
        places = kept["places"]
        refs |= {"ors-api", "osm"} if config.ors_key() else {"nominatim", "osm"}
        path = places + [places[0]] if req.round_trip else places
        want_geometry = req.geometry or bool(req.fills) or req.suggest_stops or req.list_stations or req.weather or req.hills
        moto_mode = ("motor_scooter" if not econ.motorway_ok else "motorcycle") if econ.two_wheeler else None
        route = kept["route"] = kept["route"] or routing.route(
            path, truck=req.truck, with_geometry=want_geometry, ferries=req.ferries,
            bicycle=bicycle, router=req.router, motorcycle=moto_mode, top_speed_kmh=econ.top_speed_kmh,
        )
        refs.add("ors-api" if route.router == "ors" else route.router)
        notes += route.notes
        segments = route.segments
        if not segments:
            raise GeoError("the route came back without any road segments")
    elif req.distance_km:
        path = []
        country, region = (req.country or "").upper() or None, req.region
        if stops:  # a place and a distance: driving around there
            with about("stops", stop=0):
                places = [geo.geocode(stops[0])]
            refs |= {"ors-api", "osm"} if config.ors_key() else {"nominatim", "osm"}
            if not country:
                country, region = (places[0].country_code or "").upper() or None, geo.region_of(places[0])
        segments = [Segment(req.distance_km, None, country=country, region=region)]
        if cond.speed_model:
            cond = replace(cond, speed_model=False, basis="combined")
            notes.append("no route given: used the combined rating without speed or traffic modelling")
    else:
        raise ValueError("give a start and a destination, or a distance")

    notes += [p.note for p in places if p.note]
    start_country = ((places[0].country_code or "").upper() or None) if route else segments[0].country
    start_region = places[0].region_code if route else segments[0].region
    if route and not start_region and not segments[0].region:
        start_region = geo.region_of(places[0])      # a place picked from the suggestions has no province code
    segments = _fill_places(segments, start_country, start_region)
    if route and req.distance_km:
        k = req.distance_km / sum(s.length_km for s in segments)
        segments = [s.scaled(k) for s in segments]
        text = f"distance set by you; the route's speed profile is scaled to it ({k:.2f}x)"
        notes.append(text if 0.5 <= k <= 2 else Note(f"the distance you gave is {k:.1f} times the route's own length: check it", "distance"))
    else:
        k = 1.0
    base_s = 0.0 if bicycle else (route.duration_s * k if route else 0.0)
    units = req.units or "metric"
    disp = Display(units == "us", econ.kind == "electric", bicycle=bicycle)

    # --- fuel model
    stays = _stays(req, segments) if route else ()
    # Optional explicit return departure time on a round trip (adds turnaround pause when no stop-time was entered at turnaround)
    explicit_turn_gap: float | None = None
    if req.round_trip and req.return_depart and cond.depart and route and len(places) >= 2:
        turn_idx = len(places) - 1
        starts_map = _leg_starts(segments)
        if turn_idx in starts_map and turn_idx not in req.stop_hours:
            out_s = sum(t for _, t in route.legs[:turn_idx]) * k
            out_stops_h = sum(h for i, h in req.stop_hours.items() if 0 < i < turn_idx)
            gap_h = commute._turnaround_gap_hours(f"{cond.depart:%H:%M}", req.return_depart, out_s / 3600.0 + out_stops_h)
            explicit_turn_gap = gap_h
            if gap_h > 0:
                stays = tuple(sorted((*stays, (starts_map[turn_idx], gap_h))))
    starts_km = _cold_starts(req, segments, bool(route))
    if req.round_trip and req.return_depart and req.cold_starts is None and route and len(places) >= 2:
        turn_idx = len(places) - 1
        starts_map = _leg_starts(segments)
        turn_km = starts_map.get(turn_idx)
        turn_gap = explicit_turn_gap if explicit_turn_gap is not None else next(
            (h for km_p, h in stays if turn_km is not None and abs(km_p - turn_km) < 1e-6), None
        )
        if turn_km is not None and turn_gap is not None and turn_gap < COOL_H:
            starts_km = tuple(s for s in starts_km if abs(s - turn_km) >= 1e-6)
    cond = replace(cond, starts_km=starts_km, exact_starts=req.cold_starts is not None)
    crossings = _crossings(segments)
    waits = tuple((km, req.ferry_wait_h) for km, _ in crossings) if req.ferry_wait_h else ()
    cond = replace(cond, pauses=tuple(sorted((*stays, *waits, *charging_stops))))

    # Fuel weight (always included for liquid-fuel & PHEV tanks) + passenger/cargo/flat load
    liquid_tank = 0.0 if (disp.electric or bicycle) else (req.tank or economies.default_tank(econ))
    stock_tank = 0.0 if (disp.electric or bicycle) else economies.default_tank(econ)
    liquid_start = (
        0.0 if (disp.electric or bicycle) else
        min(liquid_tank, (req.start_fuel or Amount(share=1.0, to_level=True, text="full")).resolve(liquid_tank))
    )
    fuel_ref_kg = 0.0 if (disp.electric or bicycle) else vload.fuel_reference_kg(stock_tank, need.kind)
    init_fuel_kg = 0.0 if (disp.electric or bicycle) else vload.fuel_mass_kg(liquid_start, need.kind)
    if fuel_ref_kg > 0.0:
        refs.add("afdc-fuel-properties")
    if not req.load.is_default:
        refs.add("jrc-in-use")
    cond = replace(
        cond,
        load=req.load,
        fuel_ref_kg=fuel_ref_kg,
        fuel_mean_kg=init_fuel_kg if fuel_ref_kg > 0.0 else None,
        fuel_kg_by_leg=fuel_profile if (fuel_profile is not None and fuel_ref_kg > 0.0) else None,
        weight_explicit=req.weight_explicit,
    )
    if route and not bicycle:      # the model's speeds set the fuel; the router's times set the clock, leg by leg
        plain = run_model(segments, econ, Conditions(traffic="none", temp_model=False)).hours_by_leg()
        floor = 1.0 if econ.top_speed_kmh else 0.0
        cond = replace(cond, pace=tuple(max(floor, t * k / 3600 / plain[i]) if plain.get(i) and t else 1.0 for i, (_, t) in enumerate(route.legs)))
    asked = cond.temp_c is not None or (req.weather and not req.weather_default) or req.cold_starts is not None
    if not cond.temp_model or econ.heavy:
        if asked:
            notes.append("temperature and warm-up aren't modelled for heavy vehicles" if econ.heavy else
                         "the temperature and short-trip adjustment is off, so the temperature and cold starts you gave aren't used")
        cond = replace(cond, temp_model=False, temp_c=None)
    elif req.weather and (places or not req.weather_default):
        w_key = ("weather", cond.depart, len(charging_stops), tuple((round(k, 1), round(h, 2)) for k, h in charging_stops))
        if w_key not in kept:
            w_notes: list[str] = []
            kept[w_key] = (_weather(req, cond, places, route, segments, w_notes, bicycle=bicycle), w_notes)
        cond = replace(cond, weather=kept[w_key][0])
        notes += kept[w_key][1]
    if route and route.geometry and (req.hills or cond.weather):
        if "path" not in kept:
            path_refs: set = set()
            told: list[str] = []
            kept["path"] = (_path(req, route, segments, disp, path_refs, told, bicycle=bicycle), path_refs, told)
        refs |= kept["path"][1]
        if bicycle:
            refs -= {"epa-test-cars", "willans-factors", "nrel-grade"}
            refs.add("bicycle-performance")
        notes += kept["path"][2]
        cond = replace(cond, path=kept["path"][0])
    if cond.depart or cond.weather or cond.path or (route and fuel_ref_kg > 0.0):
        segments = by_the_hour(segments)
    plug = econ.plug

    def charge_for(c: Conditions) -> float:
        if not plug:
            return 0.0
        temp = c.temperature(0.0, 0.0)
        return plug.tank * (req.battery_health or 1.0) * req.start_charge * (temperature.battery_share(temp) if temp is not None else 1.0)

    charge = charge_for(cond)

    def drive(level: str | None = None, cond: Conditions = cond) -> Run:
        kwh = charge_for(cond)
        return run_plug_in(segments, econ, cond, kwh, level) if kwh else run_model(segments, econ, cond, level)

    main = drive()
    if cond.temp_model:
        notes += _temperature_notes(econ, cond, main, disp)
        if any(l.temp_c is not None for l in main.legs) and (econ.hybrid or econ.kind == "electric"):
            refs.add("aaa-2026-temperature")
    if cond.weather and cond.path:
        refs |= {"vti-wet-road", "jrc-in-use"}
    if cond.weather:
        refs.add("open-meteo")
        if cond.weather.records:
            refs.add("era5")
    if main.warmup_fuel:
        refs |= {"emep-cold-start", "epa-5-cycle"}
    free = drive("none")
    if econ.top_speed_kmh and route:
        base_s = max(base_s, free.hours * 3600)
    want_range = cond.speed_model and cond.traffic is None and cond.depart is None and not bicycle
    heavy = drive("heavy") if want_range else main
    if cond.speed_model and not bicycle:
        refs |= {"ornl-speed-2013", "barth-2008", "epa-test-cycles"}
    if bicycle:
        refs |= {"cycling-physics", "bicycle-performance", "usda-fooddata"}
    if econ.heavy:
        refs.add("truck-speed-rule")
    if cond.trailer and not bicycle:
        refs |= {"ornl-towing", "towing-limits"}
        for c, r in {(s.country, s.region) for s in segments}:
            hit = towing.limit_entry(c, r)
            if hit:
                refs.add(f"towing:{hit[0]}")
    duration = main.hours * 3600
    base_s = base_s or duration

    # --- prices by region
    display_currency = (req.currency or currency_for(start_country) or "USD").upper()
    groups: dict[tuple, dict] = {}
    for leg in main.legs:
        g = groups.setdefault((leg.segment.country, leg.segment.region), {"km": 0.0, "road_km": 0.0, "fuel": 0.0, "kwh": 0.0})
        g["km"] += leg.km
        if not leg.segment.ferry:
            g["road_km"] += leg.km
        g["fuel"] += leg.fuel
        g["kwh"] += leg.kwh
    progress.step("Looking up prices")
    price_failures: list[str] = []
    priced: dict[tuple, FuelPrice | None] = {key: _price(key, req, need, disp, display_currency, notes, price_failures)
                                             for key in groups}
    missing = [k for k, p in priced.items() if p is None and groups[k]["fuel"] > 0]
    if missing:
        failures = sorted(set(price_failures))
        lacking = [_lacking(k, need.kind) for k in missing]
        if main.kwh:      # ask for a plug-in hybrid's electricity at the same time
            try:
                _battery_price(req, groups, main, display_currency, set(), [])
            except NeedsPrice as e:
                lacking += e.places
        where = ", ".join(sorted({"-".join(x for x in k if x) or "unknown" for k in missing}))
        per = "kWh" if disp.electric else ("gallon" if disp.us else "litre")
        why = f" (the price source failed: {'; '.join(failures)})" if failures else ""
        hint = (" A free EIA key avoids the shared DEMO_KEY's limits: https://www.eia.gov/opendata/register.php"
                if any("api.eia.gov" in f for f in failures) else "")
        raise NeedsPrice(f"no automatic {need.describe()} price for {where}{why}; give --price (per {per}) "
                         f"or --price-for COUNTRY[-REGION]=PRICE, e.g. --price-for '{missing[0][0] or 'DE'}=1.50 {currency_for(missing[0][0]) or display_currency}/"
                         f"{'kWh' if disp.electric else _pump_unit(missing[0][0])}'.{hint}",
                         (f"The {service(failures[0]) or 'price source'} isn't answering. Enter a price, or try again in a minute." if failures else
                          f"There's no automatic price for {'charging at home' if disp.electric else need.kind.replace('gasoline', 'petrol')} in {where}. Enter yours."), lacking, retry=bool(failures))
    for key, p in priced.items():
        if p and p.reference:
            refs.add(p.reference)
        if p and p.grade:
            refs.add("fuel-grades")
            if not need.accepts(p.grade):
                better = fuels.pick(key[0], need)
                if better and need.accepts(better):
                    notes.append(Note(f"the grade you chose for {key[0]}, {p.grade.name}, is below what your car needs ({need.describe()}); {better.name} meets it", "grade"))
                else:
                    notes.append(f"{key[0]} sells nothing that meets {need.describe()}; best available: {p.grade.describe()}")
    seen_old: set[tuple] = set()
    for (country, _), p in priced.items():
        if not p or not p.as_of:
            continue
        limit = OLD_POWER_DAYS if p.unit == "kWh" else OLD_PRICE_DAYS
        if (_price_age(p.as_of) or 0) > limit and (country, p.as_of, p.source) not in seen_old:
            seen_old.add((country, p.as_of, p.source))
            where_s = f"{country} " if country else ""
            if p.unit == "kWh":
                notes.append(Note(f"the {where_s}electricity price is from {p.as_of} ({p.source}): check it against your rate, or enter one with --price", "price_for", place=country))
            else:
                notes.append(Note(f"the {where_s}fuel price is from {p.as_of} ({p.source}): check it against a pump price, or enter one with --price", "price_for", place=country))
    notes += _unused_prices(req, disp.electric, plug is not None, bicycle=bicycle)
    road = [] if bicycle else _road_charges(groups, need, plug is not None, econ, disp, display_currency, refs)
    unit_display = {k: _convert(p.per_unit, p.currency, display_currency, refs) for k, p in priced.items() if p}
    power = _battery_price(req, groups, main, display_currency, refs, notes) if main.kwh else None
    per_kwh = power["amount"] if power else 0.0

    def cost_of(run: Run) -> float:
        return round(sum(l.fuel * unit_display.get((l.segment.country, l.segment.region), 0.0) + l.kwh * per_kwh for l in run.legs), 2)

    for name in fuels.unknown_names(req.grade):
        notes.append(f"no grade is called '{name}', so it's ignored ('drivewell fuels COUNTRY' lists them)")
    home = ((start_country or "") if (req.home or "").strip().lower() in ("", "start") else req.home).upper() or None
    chosen = {key[0]: p.grade.id for key, p in priced.items() if p and p.grade}
    grades = [] if disp.electric or disp.bicycle else [
        {"country": c, "home": home, "chosen": chosen.get(c), "rows": rows}
        for c in dict.fromkeys(k[0] for k in groups) if (rows := fuels.compare(c, need, home, chosen.get(c)))]
    if grades:
        refs.add("fuel-grades")

    regions = []
    for key, g in groups.items():
        p = priced.get(key)
        local = g["fuel"] * p.per_unit if p else 0.0
        battery_cost = g["kwh"] * per_kwh
        regions.append({
            "country": key[0], "region": key[1], "distance": disp.dist(g["km"]), "energy": disp.vol(g["fuel"]),
            "kwh": round(g["kwh"], 2), "battery_cost": round(battery_cost, 2),
            "charging_kwh": 0.0, "charging_premium": 0.0,
            "grade": p.grade.describe() if p and p.grade else None, "grade_name": p.grade.name if p and p.grade else None,
            "grade_octane": fuels.octane_text(p.grade) if p and p.grade else None,
            "price": None if not p else {"currency": p.currency, "source": p.source, "as_of": p.as_of,
                                         # yours is shown as you entered it
                                         **({"amount": p.amount, "unit": {"impgal": "imperial gal", "100kcal": "100 kcal"}.get(p.unit, p.unit)} if p.source == YOURS else
                                            {"amount": disp.unit_price(p.per_unit), "unit": disp.price_unit})},
            "cost_local": round(local, 2), "cost": round(g["fuel"] * unit_display.get(key, 0.0) + battery_cost, 2),
        })

    regions = _merge_regions(regions, priced)
    rated_kwh = (req.tank or economies.default_tank(econ)) if disp.electric else None
    co2 = _emissions(groups, priced, need, main, econ, cond, disp, refs, notes, req, len(crossings), battery_kwh=rated_kwh)
    tolled = False if bicycle else bool(route and any(route.tolls))
    extras = _extras(req, len(crossings), tolled, disp, sum(km for _, km in crossings), notes)

    # --- tank plan
    if not disp.electric:
        if not plug and req.battery_health:
            notes.append("battery health and the charging limit only apply to electric vehicles, so they aren't used")
        elif req.charge_to:
            notes.append("the charging limit only applies to electric vehicles, so it isn't used")
    tank = full = req.tank or economies.default_tank(econ)
    if disp.electric:
        tank *= req.battery_health or 1.0
        temps = [(l.temp_c, l.km) for l in main.legs if l.temp_c is not None]
        if temps:
            cold = temperature.battery_share(sum(t * km for t, km in temps) / sum(km for _, km in temps))
            tank *= cold
            if cold < 0.995:
                notes.append(f"the cold leaves about {1 - cold:.0%} less usable charge in the battery; the plan allows for it")
    tank_assumed = req.tank is None and econ.tank is None
    start = min(tank, (req.start_fuel or Amount(share=1.0, to_level=True, text="full")).resolve(tank))
    reserve = (req.reserve or Amount(share=1 / 8, text="1/8")).resolve(tank)
    if reserve >= tank:
        raise fault(ValueError("the reserve must be less than the battery capacity" if disp.electric else "the reserve must be less than the tank"), field="reserve")
    prof = refuel.Profile.from_run(main)

    def seg_at(km: float) -> Segment:
        return main.legs[min(max(bisect_left(prof.km, km) - 1, 0), len(main.legs) - 1)].segment

    public: dict[tuple, tuple[float, FuelPrice | None]] = {}

    def price_at(km: float):
        s = seg_at(km)
        p = priced.get((s.country, s.region))
        if disp.electric:
            where = (s.country, s.region)
            if where not in public:
                public[where] = _public_price(req, where, unit_display.get(where), display_currency, refs, notes)
            return public[where][0], {"country": s.country, "region": s.region, "grade": None}
        return unit_display.get((s.country, s.region)), {
            "country": s.country, "region": s.region, "grade": p.grade.describe() if p and p.grade else None}

    geom_scale = 1.0
    if route and route.geometry:
        geom_scale = prof.total_km / max(stations.cumulative_km(route.geometry)[-1], 1e-9)
    top = req.charge_to.resolve(tank) if disp.electric and req.charge_to else None
    if top is not None and top <= reserve:
        raise fault(ValueError("the charging limit must be above the reserve"), field="charge_to")
    tesla = "tesla" in (req.vehicle_label or "").lower()
    found: list[refuel.Candidate] | None = None

    def along() -> list[refuel.Candidate]:
        """The stations along the route that sell what this vehicle needs, in order; looked up once, when first needed."""
        nonlocal found
        if found is None:
            found = []
            if route and route.geometry and req.find_stations and not disp.bicycle:
                st_key = ("stations", disp.electric)
                if st_key not in kept:
                    progress.step("Looking for " + ("chargers" if disp.electric else "stations") + " along the route")
                    try:
                        kept[st_key] = (stations.along_route(route.geometry, electric=disp.electric), None)
                    except http.FetchError as e:
                        kept[st_key] = ([], str(e))
                raw_stations, st_err = kept[st_key]
                if st_err:
                    notes.append(Note(f"couldn't look up fuel stations ({st_err}); suggesting stops by distance instead", retry=True))
                else:
                    for st in raw_stations:
                        if st.sells(need):
                            km = st.km * geom_scale
                            unit_price, info = price_at(km)
                            found.append(refuel.Candidate(km, st.name, unit_price, {
                                **info, "lat": st.lat, "lon": st.lon, "osm": st.id,
                                **({"kw": st.dc_kw, "tesla": st.tesla} if disp.electric else {})}))
                    refs.update({"overpass", "osm"})
                    if not found:
                        notes.append("no fuel stations found along the route in OpenStreetMap")
        return found

    compromises: set[str] = set()

    def gap(begin: float, end: float, level: float) -> refuel.TankPlan:
        """Suggested stops for a part of the trip."""
        cands = along()
        if not cands:
            cands = refuel.virtual_candidates(prof, 25.0, price_at, disp.where)
            for c in cands:
                if disp.bicycle:
                    c.label = f"snack & water stop {c.label.removeprefix('a station ')}"
                else:
                    c.info["kw"] = req.min_charger_kw
        if not disp.electric:
            return refuel.suggest(prof, tank, level, reserve, cands, disp.where, fill_to=top, begin=begin, end=end)
        # Best first: fast chargers any car can use, then Tesla's (not all take other makes), then ones of unknown speed.
        fast = [c for c in cands if c.info.get("virtual") or c.info.get("kw")]
        open_to_all = [c for c in fast if tesla or not c.info.get("tesla")]
        unknown = [c for c in cands if c.info.get("virtual") or c.info.get("kw") != 0]
        pools = [(open_to_all, ()), (fast, ("tesla",)), (unknown, ("tesla", "unknown"))]
        if req.min_charger_kw:
            enough = lambda pool: [c for c in pool if c.info.get("virtual") or c.info["kw"] >= req.min_charger_kw]
            pools = [(enough(open_to_all), ()), (enough(fast), ("tesla",))] + [(pool, (*why, "slower")) for pool, why in pools]
        limits = [top] if top is not None else [charging.DEFAULT_LIMIT * tank, None]
        choices = [(pool, limit, why) for pool, why in pools for limit in limits]
        part, picked = refuel.best_plan(prof, tank, level, reserve, [c[:2] for c in choices], disp.where, begin, end, electric=True)
        compromises.update(choices[picked][2])
        return part

    asked = []
    for where, amount, *more in req.fills:
        with about("fill", fill=len(asked)):
            km, label, info = _locate(where, places, route, prof, geom_scale, disp, along)
        if more and more[0]:
            info = {**info, "kw": more[0], "kw_yours": True}
        asked.append((km, amount, label, {**info, "asked": len(asked)}))
    if not disp.electric and (req.min_charger_kw or any(f[3].get("kw_yours") for f in asked)):
        notes.append("charger speeds only apply to electric vehicles, so they aren't used")
    plan = refuel.simulate(prof, tank, start, reserve, asked, price_at, disp.where, gap if req.suggest_stops else None,
                           top if top is not None else charging.DEFAULT_LIMIT * tank if disp.electric else None,
                           electric=disp.electric)
    if disp.electric and plan.fills:
        refs.add("open-ev-data")
    used = [f.info for f in plan.fills if f.suggested]
    if "unknown" in compromises and any(i.get("kw") is None and not i.get("virtual") for i in used):
        notes.append("too few chargers on this route are marked as fast, so some stops may be slow ones: check them before you go")
    if "tesla" in compromises and not tesla and any(i.get("tesla") for i in used):
        notes.append("some stops are Tesla Superchargers: check that they take your car and whether you need an adapter")
    if "slower" in compromises and any((i.get("kw") or 0) < req.min_charger_kw for i in used):
        notes.append(f"there aren't enough chargers of {req.min_charger_kw:g} kW or more on this route, so some stops are slower")
    if req.list_stations:
        along()

    fills = [{
        "at": f.label, "where": disp.where(f.km), "distance": disp.dist(f.km), "suggested": f.suggested,
        "bought": disp.vol(f.bought), "bought_share": round(f.bought / tank, 3),
        "level_before_share": round(max(f.before, 0.0) / tank, 3), "level_after_share": round(f.after / tank, 3),
        "grade": f.info.get("grade"), "country": f.info.get("country"),
        "yours": f.info.get("asked"), "station": f.info.get("osm"),
        "unit_price": disp.unit_price(f.unit_price) if f.unit_price is not None else None,
        "cost": round(f.cost, 2) if f.cost is not None else None,
        "lat": f.info.get("lat"), "lon": f.info.get("lon"), "virtual": bool(f.info.get("virtual")),
        "charger_kw": None, "charger_kw_source": None, "minutes": None,
    } for f in plan.fills]
    charge_info, premium, charging_h = None, 0.0, []
    if disp.electric:
        car_kw = req.charge_kw or econ.dc_kw or charging.typical_kw()
        if fills:
            base_cost = sum(l.fuel * unit_display.get((l.segment.country, l.segment.region), 0.0) for l in main.legs)
            avg_home = base_cost / main.fuel if main.fuel > 0 else None
            region_extra = {id(g): [0.0, 0.0] for g in regions}
            for f, row in zip(plan.fills, fills):
                kw, source = f.info.get("kw"), "yours" if f.info.get("kw_yours") else "map"
                if not kw:
                    kw, source = charging.SLOW_KW if kw == 0 else charging.TYPICAL_FAST_KW, "assumed"
                row["charger_kw"], row["charger_kw_source"] = kw, source
                row["minutes"] = round(charging.minutes(max(f.before, 0.0), f.after, tank, car_kw, kw))
                home_price = avg_home if avg_home is not None else unit_display.get((f.info.get("country"), f.info.get("region")))
                if f.unit_price is not None and home_price is not None:
                    delta = f.bought * (f.unit_price - home_price)
                    premium += delta
                    fc, fr = f.info.get("country"), f.info.get("region")
                    target = (next((g for g in regions if (g["country"], g["region"]) == (fc, fr)), None)
                              or next((g for g in regions if g["country"] == fc and g["region"] is None), None)
                              or next((g for g in regions if g["country"] == fc), None)
                              or (regions[0] if regions else None))
                    if target is not None:
                        region_extra[id(target)][0] += f.bought
                        region_extra[id(target)][1] += delta
                charging_h.append((f.km, (row["minutes"] + charging.STOP_MINUTES) / 60))
            for g in regions:
                ckwh, cprem = region_extra[id(g)]
                if ckwh or cprem:
                    g["charging_kwh"] = round(ckwh, 2)
                    g["charging_premium"] = round(cprem, 2)
                    g["cost"] = round(g["cost"] + cprem, 2)
            seen_pub_old: set[tuple] = set()
            for f in plan.fills:
                fc = f.info.get("country")
                pub = public.get((fc, f.info.get("region")))
                p = pub[1] if pub else None
                if p and p.as_of and (_price_age(p.as_of) or 0) > OLD_POWER_DAYS and (fc, p.as_of, p.source) not in seen_pub_old:
                    seen_pub_old.add((fc, p.as_of, p.source))
                    where_s = f"{fc} " if fc else ""
                    notes.append(Note(f"the {where_s}public charging price is from {p.as_of} ({p.source}): check it, or enter one with --charge-price", "charge_price_for", place=fc))
            on_plug = sum(row["minutes"] for row in fills)
            charge_info = {"minutes": on_plug, "stop_minutes": round(charging.STOP_MINUTES * len(fills)),
                           "car_kw": round(car_kw, 1) if car_kw < 10 else round(car_kw),
                           "car_kw_source": "yours" if req.charge_kw else "car" if econ.dc_kw else "typical",
                           "total_s": round(duration + sum(h for _, h in (*charging_h, *stays, *waits)) * 3600),
                           "price_sources": sorted({p.source + (f", {p.as_of}" if p.as_of else "") for _, p in public.values() if p}),
                           "premium": round(premium, 2)}
            if premium <= -0.01:
                notes.append(f"charging on the road costs {money(-premium, display_currency)} less than the home electricity price here")
            if not req.charge_kw and not econ.dc_kw:
                notes.append(f"this car's fast-charging speed isn't known, so a typical {car_kw:.0f} kW is used (--charge-kw to set it)")
            if any(l.temp_c is not None and l.temp_c < 5 for l in main.legs):
                notes.append("a cold battery charges slower than the times shown, unless the car warms it up before the stop")
            if prof.total_km and not req.charge_to and any(f.after > (charging.DEFAULT_LIMIT + 0.005) * tank for f in plan.fills if f.suggested):
                notes.append("charging slows a lot above 80%, but the chargers here are too far apart to stop at that level")

    on_fuel_km = sum(l.km for l in main.legs if not l.kwh and not l.segment.ferry)
    avg_per100 = main.fuel / on_fuel_km * 100 if on_fuel_km and main.fuel > 0 else econ.combined
    if disp.electric:
        plan.warnings = [_for_battery(w) for w in plan.warnings]
        notes = [_for_battery(n) if "station" in n else n for n in notes]
    elif disp.bicycle:
        plan.warnings = [_for_bicycle(w) for w in plan.warnings]
        notes = [_for_bicycle(n) if "station" in n else n for n in notes]
    bands = []
    for (lo, hi), label in zip(BANDS_KMH, BAND_LABELS[units]):
        legs = [l for l in main.legs if lo <= l.kmh < hi]
        if legs and cond.speed_model and not bicycle:
            bands.append({"label": label, "distance": disp.dist(sum(l.km for l in legs)),
                          "energy": disp.vol(sum(l.fuel for l in legs)), "kwh": round(sum(l.kwh for l in legs), 1)})
    if bicycle:
        traffic_text = "bicycles filter past car traffic"
        if route:
            notes.append("route follows OpenStreetMap road routing, so check local bike lanes, paths, and bicycle access before riding")
        if main.km > 400:
            notes.append("that's multi-day bikepacking territory: budget for real meals, a tent or motel, and a very understanding saddle")
        elif main.km > 150:
            notes.append("that's century-ride territory: pack extra snacks and chamois cream")
    elif cond.traffic:
        traffic_text = cond.traffic
    elif cond.depart:
        traffic_text = f"typical for leaving {cond.depart:%a %H:%M} (built-in daily pattern)"
    else:
        traffic_text = "light (assumed); the range runs from no traffic to heavy"
    if refs & {"rough-typical", "cr-hd-pickup"}:
        notes.append("the preset's fuel economy is a rough typical figure; pass your own (--mpg/--l100km) if you know it")

    if main.fuel > 0 or not main.kwh:
        consumption = describe_economy(econ, cond, disp, avg_per100, main.warmup_fuel > 0,
                                       "once the battery is used up" if main.kwh else "on this trip")
    else:
        on_elec_km = sum(l.km for l in main.legs if l.kwh and not l.segment.ferry)
        elec_per100 = main.kwh / on_elec_km * 100 if on_elec_km else plug.combined
        elec_disp = Display(disp.us, True)
        ec, eh = Economy.split_combined(plug.combined, electric=True)
        plug_for_desc = replace(plug, split="rated") if plug.split == "type" and (abs(plug.city - ec) > 1e-6 or abs(plug.highway - eh) > 1e-6) else plug
        consumption = describe_economy(plug_for_desc, cond, elec_disp, elec_per100)
        consumption["used"] = f"no fuel: the battery covers the whole trip ({consumption['value']:g} {consumption['unit']})"

    estimate = round(cost_of(main) + premium, 2)
    if bicycle:
        refs |= {"jeukendrup-2014", "sawka-2007", "baker-2017"}
    bike_info = _bike_summary(main, tank, fills, plan, disp, unit_display, groups, cond, co2, econ) if bicycle else None
    hours_by_leg = main.hours_by_leg()
    # Compute actual per-leg fuel weight from the simulated tank plan (used for load reporting & 2nd-pass convergence)
    next_fuel_profile: tuple[float, ...] | None = None
    fuel_start_kg = fuel_mean_kg = fuel_end_kg = 0.0
    if fuel_ref_kg > 0.0 and main.legs:
        per_leg_kg, fuel_start_kg, fuel_mean_kg, fuel_end_kg = vload.leg_fuel_profile(
            main.legs, liquid_start, liquid_tank, [(f.km, f.bought) for f in plan.fills], need.kind,
        )
        max_leg_diff = max((abs(kg - init_fuel_kg) for kg in per_leg_kg), default=0.0)
        if (max_leg_diff > 0.5 or fuel_profile is not None) and len(per_leg_kg) == len(segments):
            next_fuel_profile = tuple(per_leg_kg)
    payload_kg = req.load.non_fuel_kg if not bicycle else req.load.delta_payload_kg(bicycle=True)
    delta_total_kg = req.load.delta_payload_kg(bicycle=bicycle) + (fuel_mean_kg - fuel_ref_kg if fuel_ref_kg > 0.0 else 0.0)
    load_info = {
        "mode": req.load.mode,
        "passengers": req.load.passengers if (req.load.mode == "people" and not bicycle) else None,
        "passenger_weight_kg": round(req.load.passenger_kg, 1) if (req.load.mode == "people" and not bicycle) else None,
        "cargo_kg": round(req.load.cargo_kg, 1) if req.load.mode == "people" else None,
        "payload_kg": round(payload_kg, 1),
        "fuel_start_kg": round(fuel_start_kg, 1),
        "fuel_mean_kg": round(fuel_mean_kg, 1),
        "fuel_end_kg": round(fuel_end_kg, 1),
        "total_load_kg": round(payload_kg + fuel_mean_kg, 1),
        "delta_kg": round(delta_total_kg, 1),
        "vehicle_weight_kg": round(econ.weight_kg, 1),
        "vehicle_weight_explicit": req.weight_explicit,
    }
    kept["_next_fuel"] = next_fuel_profile

    return {
        "units": units, "router": route.router if route else None,
        "distance": disp.dist(main.km), "distance_unit": disp.dist_unit,
        "duration_s": round(duration), "duration_free_s": round(base_s), "round_trip": req.round_trip,
        "time": {"driving_s": round(duration), "charging_s": round(sum(h for _, h in charging_h) * 3600), "stops_s": round(sum(h for _, h in stays) * 3600),
                 "ferry_wait_s": round(sum(h for _, h in waits) * 3600),
                 "total_s": round(duration + sum(h for _, h in (*charging_h, *stays, *waits)) * 3600)},
        "stops": [{"query": p.query, "name": p.name, "address": p.address, "lat": p.lat, "lon": p.lon,
                   "precision": p.precision, "note": p.note} for p in places],
        "legs": _legs(route, path, disp, hours_by_leg) if route else [],
        "ferries": {"allowed": req.ferries, "crossings": len(crossings), "distance": disp.dist(sum(km for _, km in crossings))},
        "tolls": tolled,
        "vehicle": req.vehicle_label, "vehicle_class": econ.vehicle_class, "vehicle_kind": econ.kind,
        "load": load_info,
        "fuel": {"needs": need.describe(), "kind": need.kind, "explained": fuels.need_text(need)},
        "consumption": consumption,
        "energy": {"amount": disp.vol(main.fuel), "unit": disp.vol_unit},
        "effects": _effects(main, cond, disp), "speed_bands": bands,
        "conditions": {
            "traffic": traffic_text, "speed_model": cond.speed_model,
            "max_speed": disp.speed(cond.max_speed_kmh) if cond.max_speed_kmh else None,
            "temp_model": cond.temp_model or econ.heavy,  # False only when the user turned it off
            "temperature": _temperature_text(main, cond.weather, disp),
            "weather": cond.weather.describe() if cond.weather else None,
            "cold_starts": len(cond.starts_km) if cond.temp_model and temperature.has_warmup(econ) else None,
            "warmup_fuel": round(disp.vol(main.warmup_fuel), 2),
            "warmup_share": round(main.warmup_fuel / main.fuel, 3) if main.fuel else 0.0,
            "trailer": {"type": cond.trailer.kind, "weight_kg": cond.trailer.weight_kg} if cond.trailer else None,
            "return_depart": req.return_depart,
        },
        "emissions": co2,
        "weather": _weather_rows(main, cond.weather, disp) if cond.weather else [],
        "regions": regions, "grades": grades,
        "stations": None if found is None or disp.bicycle else [
            {"n": i, "id": c.info["osm"], "name": c.label, "distance": disp.dist(c.km), "lat": c.info["lat"], "lon": c.info["lon"],
             "kw": c.info.get("kw"), "tesla": c.info.get("tesla", False)} for i, c in enumerate(found, 1)],
        "extras": extras,
        "total_cost": round(estimate + sum(x["amount"] for x in extras) + sum(x["display_cost"] for x in road), 2),
        "cost": {"estimate": estimate,
                 "low": round((min(cost_of(r) for r in (main, free, heavy)) if want_range else cost_of(main)) + premium, 2),
                 "high": round((max(cost_of(r) for r in (main, free, heavy)) if want_range else cost_of(main)) + premium, 2),
                 "currency": display_currency},
        "road_charges": road,
        "tank": {"capacity": disp.vol(tank), "capacity_assumed": tank_assumed, "unit": disp.vol_unit,
                 **({"rated_capacity": disp.vol(full)} if disp.electric and tank < full - 0.5 else {}),
                 "start": disp.vol(start), "start_share": round(start / tank, 3),
                 "range": {"here": disp.dist(tank / avg_per100 * 100), "rated": disp.dist(full / econ.combined * 100)}
                 if disp.electric else None,
                 "reserve": disp.vol(reserve), "arrive": disp.vol(max(plan.arrive, 0.0)),
                 "arrive_share": round(max(plan.arrive, 0.0) / tank, 3), "needs_refuel": plan.needed,
                 "warnings": plan.warnings},
        "fills": fills, "charging": charge_info, "plug_in": _plug_in_row(main, plug, charge, power, disp) if plug else None,
        "bike": bike_info,
        "pump_cost": round(sum(f["cost"] for f in fills), 2) if fills and all(f["cost"] is not None for f in fills) else (0.0 if not fills else None),
        "notes": notes,
        "references": references.cite(refs),
        "geometry": route.geometry if route and req.geometry else None,
    }, tuple(charging_h), factors.Basis(
        req, econ, cond, segments, main, free, drive, unit_display, per_kwh, priced, need, disp, lambda amount, currency: _convert(amount, currency, display_currency, set()),
        places, cost_of(main), premium, co2["total_kg"], extras, start_country, display_currency,
        road_total=sum(x["display_cost"] for x in road),
        ferry_co2_kg=len(crossings) * (req.ferry_co2_kg or 0.0))


def _crossings(segments: list[Segment]) -> list[tuple[float, float]]:
    """Each ferry: (km along the trip where it leaves, its length in km)."""
    out, at, sailing = [], 0.0, False
    for s in segments:
        if s.ferry:
            out = [*out[:-1], (out[-1][0], out[-1][1] + s.length_km)] if sailing else [*out, (at, s.length_km)]
        sailing = s.ferry
        at += s.length_km
    return out


def _leg_starts(segments: list[Segment]) -> dict[int, float]:
    out, at = {}, 0.0
    for s in segments:
        out.setdefault(s.leg, at)
        at += s.length_km
    return out


def _stays(req: TripRequest, segments: list[Segment]) -> Pauses:
    """Time spent at stops: where each begins, and for how long. The start, and a one-way trip's end, don't count."""
    starts = _leg_starts(segments)
    return tuple((starts[i], h) for i, h in sorted(req.stop_hours.items()) if h and i > 0 and i in starts)


def _extras(req: TripRequest, crossings: int, tolled: bool, disp: Display, ferry_km: float, notes: list[str]) -> list[dict]:
    """Costs nobody publishes in a form we can look up: shown when you enter them, and named when you don't."""
    rows = []
    ferry = f"{crossings} ferry crossing{'s' if crossings != 1 else ''}"
    if crossings:
        if not req.ferries:
            notes.append("there's no way round by road, so this trip still uses a ferry")
        if req.ferry_fare is not None:
            rows.append({"name": "ferry fare", "amount": round(crossings * req.ferry_fare, 2), "detail": f"{ferry}, your figure"})
        lacking = [x for x, v in (("fare", req.ferry_fare), ("the ship's emissions", req.ferry_co2_kg), ("waiting time", req.ferry_wait_h)) if v is None]
        if lacking:
            notes.append(Note(f"{ferry} ({disp.where(ferry_km)}): {', '.join(lacking)} not included; enter your own (--ferry-fare, --ferry-co2, --ferry-wait), "
                              "or avoid ferries (--no-ferries)", "ferry_fare" if req.ferry_fare is None else "ferry_co2" if req.ferry_co2_kg is None else "ferry_wait"))
    if req.tolls is not None:
        if disp.bicycle:
            if req.tolls > 0:
                notes.append("road tolls aren't applied to bicycles (ferry fares still apply)")
        else:
            rows.append({"name": "tolls", "amount": round(req.tolls, 2), "detail": "your figure"})
    elif tolled and not disp.bicycle:
        notes.append(Note("part of this route charges a toll" + (" (perhaps just the ferry's fare)" if crossings else "") + ", which isn't included; enter it with --tolls", "tolls"))
    return rows


OLD_PRICE_DAYS = 60
OLD_POWER_DAYS = 180


def _price_age(as_of: str | None) -> int | None:
    """Days since the period `as_of` ended; handles YYYY-MM-DD, YYYY-MM and YYYY-Qn."""
    age = world_prices.age_days(as_of)
    if age is not None or not as_of:
        return age
    m = re.fullmatch(r"(\d{4})-Q([1-4])", as_of.strip())
    if not m:
        return None
    y, mo = int(m[1]), int(m[2]) * 3
    end = date.fromordinal(date(y + mo // 12, mo % 12 + 1, 1).toordinal() - 1)
    return (date.today() - end).days


def _cold_starts(req: TripRequest, segments: list[Segment], routed: bool) -> tuple[float, ...]:
    """Where the engine is started cold (km): at the start, and before the drive home on a round trip."""
    total = sum(s.length_km for s in segments)
    legs = sorted({s.leg for s in segments})
    leg_starts = [sum(s.length_km for s in segments if s.leg < leg) for leg in legs]
    n = req.cold_starts
    if n is None:
        home = [leg_starts[-1]] if req.round_trip and routed and len(legs) > 1 and (len(legs) - 1) not in req.stop_hours else []
        return tuple(sorted({0.0, *home, *(km for km, h in _stays(req, segments) if routed and h >= COOL_H)}))
    if n < 0:
        raise fault(ValueError("--cold-starts can't be negative"), field="cold_starts")
    if n <= len(legs):
        return tuple(leg_starts[:n])
    return tuple(total * i / n for i in range(n))  # more starts than legs: many equal short trips


def _for_battery(text: str) -> str:
    out = text
    for a, b in (("the tank runs dry", "the battery runs flat"), ("fuel drops", "the charge drops"), ("fuel station", "charging station"),
                 ("within a full tank", "within reach on a full charge"), ("starting fuel", "starting charge"),
                 ("as far as the fuel goes", "as far as the charge goes"),
                 ("start with more fuel or add a fill-up", "start with more charge or add a charging stop")):
        out = out.replace(a, b)
    return Note(out, text.field, text.retry, text.place) if isinstance(text, Note) else out


def _for_bicycle(text: str) -> str:
    out = text
    for a, b in (("the tank runs dry", "your legs hit the wall (bonk!)"), ("fuel drops", "glycogen drops"), ("fuel station", "snack stop"),
                 ("within a full tank", "before bonking"), ("starting fuel", "starting glycogen"),
                 ("as far as the fuel goes", "as far as your glycogen lasts"),
                 ("start with more fuel or add a fill-up", "eat a bigger breakfast or add a snack stop")):
        out = out.replace(a, b)
    return Note(out, text.field, text.retry, text.place) if isinstance(text, Note) else out


def _bike_summary(run: Run, tank: float, fills: list[dict], plan: refuel.TankPlan, disp: Display,
                  unit_display: dict[tuple, float], groups: dict[tuple, dict],
                  cond: Conditions | None = None, co2: dict | None = None, econ: Economy | None = None) -> dict[str, Any]:
    """Cycling energy, snack equivalents, climbing kcal, fueling, hydration, VAM, and CO2 savings."""
    kcal = round(run.fuel)
    # Z2 touring carb oxidation fraction (RER 0.85 -> ~50.5% of kcal via Weir 1949 / Peronnet & Massicotte 1991, 4.03 kcal/g)
    z2_carb_frac = ((0.85 - 0.707) / (1.0 - 0.707)) * 5.047 / (3.941 + 1.106 * 0.85)
    carbs_g = round((run.fuel * z2_carb_frac) / 4.03)
    bananas = round(run.fuel / 105.0, 1)
    gels = round(run.fuel / 100.0, 1)
    burritos = round(run.fuel / 650.0, 1)
    croissants = round(run.fuel / 270.0, 1)
    climbing_kcal = round(max(0.0, run.extra.get("hills", 0.0)))
    wind_kcal = round(run.extra.get("wind", 0.0))
    rain_kcal = round(max(0.0, run.extra.get("rain", 0.0)))
    hours = run.hours if run.hours > 0 else (run.km / 21.0)
    avg_kmh = round(run.km / run.hours, 1) if run.hours > 0 else 21.0
    avg_mph = round((run.km / KM_PER_MI) / run.hours, 1) if run.hours > 0 else 13.0
    total_cost = sum(g["fuel"] * unit_display.get(k, 0.0) for k, g in groups.items())
    price_per_100 = round(total_cost / (run.fuel / 100.0), 2) if run.fuel > 0 else 0.45

    # Climbing rate (VAM) when route climbs > 100 m
    vam_m_per_h: int | None = None
    if cond and cond.path and cond.path.climb_m > 100.0:
        p = cond.path
        mass_kg = max(25.0, (econ.weight_kg if econ else 85.0) + cond.delta_mass_kg(0, bicycle=True) + (cond.trailer.weight_kg if cond.trailer else 0.0))
        base_kmh = min(21.0, cond.max_speed_kmh) if cond.max_speed_kmh else 21.0
        climb_h = 0.0
        for g, a_km, b_km, pres in zip(p.grade, p.km, p.km[1:], p.pressure):
            if g > 0.005 and b_km > a_km:
                step_kmh = resistance._bike_step_kmh(base_kmh, g, mass_kg, resistance.AIR_KG_M3 * pres)
                climb_h += (b_km - a_km) / step_kmh
        if climb_h > 0.0:
            vam_m_per_h = round(p.climb_m / climb_h)

    # Hydration, sodium (Sawka 2007; Baker 2017), and carb gut-mix guidance (Jeukendrup 2014)
    temp_legs = [(l.temp_c, l.km) for l in run.legs if l.temp_c is not None and l.km > 0]
    temp_km = sum(km for _, km in temp_legs)
    mean_temp_c = sum(t * km for t, km in temp_legs) / temp_km if temp_km > 0 else 20.0
    kcal_per_h = run.fuel / hours if hours > 0 else 450.0
    p_met_w = kcal_per_h * 4184.0 / 3600.0
    p_heat_w = max(0.0, p_met_w * (1.0 - resistance.BIKE_EFFICIENCY))
    evap_share = min(0.85, max(0.35, 0.45 + 0.015 * (mean_temp_c - 15.0)))
    sweat_l_per_h = min(2.2, max(0.35, evap_share * p_heat_w / 674.0))
    hydration_l = round(max(0.4, hours * sweat_l_per_h), 1)
    bottles_750ml = round(hydration_l / 0.75, 1)
    total_sodium_mg = round(sweat_l_per_h * 800.0 * hours)

    carbs_g_per_hr = round(carbs_g / hours) if hours > 0 else 0
    ride_min = hours * 60.0
    if ride_min < 45.0:
        gut_mix = "Water only (short ride)"
    elif ride_min <= 150.0:
        gut_mix = "Single-source carbs (up to 60 g/h)"
    else:
        rec_g = min(90, round(carbs_g_per_hr * 0.75))
        gut_mix = "Single-source carbs (up to 60 g/h)" if rec_g <= 60 else "Dual-source glucose:fructose (60-90 g/h)"

    # CO2e avoided vs typical 8.0 L/100 km gasoline car (DESNZ WTW kg CO2e/L)
    car_co2_kg = run.km * (8.0 / 100.0) * emissions.fuel_factors("gasoline")[1]
    dietary_co2_kg = co2["total_kg"] if co2 else (run.fuel * emissions.CARB_CO2E_KG_PER_KCAL)
    co2_saved_vs_car_kg = round(max(0.0, car_co2_kg - dietary_co2_kg), 2)

    bananas_s = f"{bananas:.1f}" if bananas < 10 else f"{round(bananas):,}"
    burritos_s = f"{burritos:.1f}"
    if climbing_kcal >= 400:
        quip = (f"About {bananas_s} bananas (or {burritos_s} burritos) for {kcal:,} kcal, "
                f"including {climbing_kcal:,} kcal for the hills. Zero tailpipe CO₂.")
    elif run.km > 150:
        quip = (f"About {bananas_s} bananas (or {burritos_s} burritos) for {kcal:,} kcal "
                f"over {disp.where(run.km)}. Zero tailpipe CO₂.")
    elif kcal < 250:
        quip = (f"About {bananas_s} bananas ({kcal:,} kcal), barely a pastry's worth. "
                "Zero tailpipe CO₂.")
    else:
        quip = (f"About {bananas_s} bananas (or {burritos_s} burritos) for {kcal:,} kcal. "
                "Zero tailpipe CO₂.")
    return {
        "kcal": kcal,
        "carbs_g": carbs_g,
        "carbs_g_per_hr": carbs_g_per_hr,
        "gut_mix": gut_mix,
        "bananas": bananas,
        "gels": gels,
        "burritos": burritos,
        "croissants": croissants,
        "climbing_kcal": climbing_kcal,
        "wind_kcal": wind_kcal,
        "rain_kcal": rain_kcal,
        "avg_speed_kmh": avg_kmh,
        "avg_speed_mph": avg_mph,
        "vam_m_per_h": vam_m_per_h,
        "hydration_l": hydration_l,
        "bottles_750ml": bottles_750ml,
        "total_sodium_mg": total_sodium_mg,
        "co2_saved_vs_car_kg": co2_saved_vs_car_kg,
        "glycogen_tank_kcal": round(tank),
        "snack_stops": len(fills),
        "bonk_risk": bool(plan.needed or run.fuel > tank * 0.875),
        "price_per_100kcal": price_per_100,
        "quip": quip,
    }


def _path(req: TripRequest, route, segments: list[Segment], disp: Display, refs: set, notes: list[str], bicycle: bool = False):
    """Grades and directions along the route (level, with a note, when the heights can't be fetched)."""
    total, heights = sum(s.length_km for s in segments), None
    if req.hills:
        progress.step("Looking up the hills")
        try:
            from_ors = bool(route.heights and route.router == "ors")
            heights = route.heights or valhalla.heights(route.geometry, resistance.STEP_KM * 1000)
            elev_ref = "ors-api" if from_ors else "elevation"
            refs |= {elev_ref} if bicycle else {elev_ref, "nrel-grade"}
        except http.FetchError as e:
            notes.append(Note(f"couldn't look up the hills on this route ({e}), so a level road is assumed", retry=True))
    refs |= {"bicycle-performance"} if bicycle else {"epa-test-cars", "willans-factors"}
    return resistance.build_path(route.geometry, stations.cumulative_km(route.geometry), total, heights, bridges(segments))


def bridges(segments: list[Segment]) -> list[tuple[float, float]]:
    """Where the road runs over a bridge or through a tunnel, in km."""
    out, at = [], 0.0
    for s in segments:
        if s.structure:
            out.append((at, at + s.length_km))
        at += s.length_km
    return out


EFFECTS = {"hills": "hills", "wind": "wind", "rain": "wet roads", "air": "air density (height, temperature)"}


def _effects(run: Run, cond: Conditions, disp: Display) -> dict | None:
    """How much hills and weather changed the fuel used, as a share of what level, still and dry would take."""
    if not run.extra:
        return None
    level = run.fuel - sum(run.extra.values())
    rows = [{"cause": EFFECTS[k], "share": round(v / level, 3)} for k, v in run.extra.items() if level > 0 and abs(v / level) >= 0.005]
    up, down = cond.path.climb_m, cond.path.drop_m
    height = lambda m: f"{m / 0.3048:,.0f} ft" if disp.us else f"{m:,.0f} m"
    return {"rows": rows, "climb": height(up), "drop": height(down), "hills_known": any(cond.path.height),
            "total_share": round(sum(run.extra.values()) / level, 3) if level > 0 else 0.0}


def _public_price(req: TripRequest, where: tuple, home: float | None, currency: str, refs: set, notes: list[str]):
    """(price per kWh at public fast chargers in the display currency, where it came from)."""
    country = where[0]
    found = _own_price(where, [req.charge_prices], req.charge_price, "kWh", currency, "electricity", "charge_price_for") or prices.public_charging(country)
    if not found:
        note = Note(f"no public fast-charging price for {country or 'this place'}: charging stops use the home price, "
                    "which is usually too low (--charge-price to set it)", "charge_price_for", place=country)
        if note not in notes:
            notes.append(note)
        return home, None
    if found.reference:
        refs.add(found.reference)
    return _convert(found.amount, found.currency, currency, refs), found


def _road_charges(groups: dict, need, plug_in: bool, econ: Economy, disp: Display, display_currency: str, refs: set) -> list[dict]:
    """Per-km road charges that fuel and electricity prices leave out; excludes ferry crossings."""
    out: dict[str, dict] = {}
    for (country, _), g in groups.items():
        road_km = g.get("road_km", g["km"])
        if road_km <= 0:
            continue
        rate = world_prices.road_charge(country, need.kind, plug_in)
        if rate and not econ.heavy:
            refs.add(rate["reference"])
            row = out.setdefault(country, {"country": country, "name": rate["name"], "currency": rate["currency"],
                                           "per_1000_km": rate["per_1000_km"], "as_of": rate["as_of"], "km": 0.0})
            row["km"] += road_km
    rows = []
    for row in out.values():
        amount = round(row["km"] / 1000 * row["per_1000_km"], 2)
        converted = round(_convert(amount, row["currency"], display_currency, refs), 2)
        rows.append({**row, "distance": disp.dist(row["km"]), "amount": amount,
                     "converted": converted, "display_cost": converted, "display_currency": display_currency})
    return rows


def _battery_price(req: TripRequest, groups: dict, run: Run, currency: str, refs: set, notes: list[str]) -> dict:
    """Plug-in hybrid: what the electricity in the battery cost, at home where the trip starts."""
    country, region = next(iter(groups))
    mine = _own_price((country, region), [(req.power_prices, "price_for"), (req.charge_prices, "charge_price_for")],
                      req.charge_price, "kWh", currency, "electricity", "charge_price_for")
    if mine:
        return {"amount": _convert(mine.per_unit, mine.currency, currency, refs), "source": YOURS}
    failed = None
    try:
        p = prices.lookup(country, region, fuels.requirement("electricity"), key=req.eia_key)
    except http.FetchError as e:
        p, failed = None, str(e)
        what = service(failed)
        notes.append(Note(f"couldn't look up the electricity price for {country or 'this place'}: the {what or 'electricity price source'} isn't answering", retry=True))
    if not p:
        why = f" (the price source failed: {failed})" if failed else ""
        short = (f"The {service(failed) or 'electricity price source'} isn't answering. Enter yours, set the battery charge at the start to 0, or try again in a minute."
                 if failed else f"There's no automatic electricity price for {country or 'this place'}. Enter yours, or set the battery charge at the start to 0.")
        raise NeedsPrice(f"no automatic electricity price for {country or 'this place'}{why}; give --charge-price (per kWh), "
                         "or --start-charge 0 if the battery is empty",
                         short, [_lacking((country, region), "electricity")], retry=bool(failed))
    refs.add(p.reference)
    if p.as_of and (_price_age(p.as_of) or 0) > OLD_POWER_DAYS:
        where_s = f"{country} " if country else ""
        notes.append(Note(f"the {where_s}electricity price is from {p.as_of} ({p.source}): check it against your rate, or enter one with --charge-price", "charge_price_for", place=country))
    return {"amount": _convert(p.per_unit, p.currency, currency, refs), "source": p.source + (f", {p.as_of}" if p.as_of else "")}


def _plug_in_row(run: Run, plug: Economy, charge: float, power: dict | None, disp: Display) -> dict:
    return {"distance": disp.dist(run.electric_km), "kwh": round(run.kwh, 1), "battery_kwh": round(plug.tank, 1),
            "start_share": round(charge / plug.tank, 2), "cost": round(run.kwh * power["amount"], 2) if power else 0.0,
            "price": round(power["amount"], 3) if power else None, "source": power["source"] if power else None}


def _merge_regions(rows: list[dict], priced: dict) -> list[dict]:
    """One row per country where the automatic price is the same all over it (a German trip isn't eight identical rows)."""
    out: list[dict] = []
    for row in rows:
        p = priced.get((row["country"], row["region"]))
        twin = None
        if p and row["country"] != "US" and (p.reference or p.source == YOURS):
            twin = next((o for o in out if (o["country"], o["grade"], o["price"]) == (row["country"], row["grade"], row["price"])), None)
        if twin:
            twin["region"] = None
            for k, digits in (("distance", 1), ("energy", 2), ("kwh", 2), ("battery_cost", 2), ("cost", 2), ("cost_local", 2)):
                twin[k] = round(twin[k] + row[k], digits)
        else:
            out.append(row)
    return out


def _emissions(
    groups: dict,
    priced: dict,
    need,
    run: Run,
    econ: Economy,
    cond: Conditions,
    disp: Display,
    refs: set,
    notes: list[str],
    req: TripRequest,
    crossings: int,
    *,
    battery_kwh: float | None = None,
) -> dict:
    """CO2 from the exhaust, well-to-wheel CO2e, per-passenger CO2e, air pollutants, non-exhaust PM, and lifecycle."""
    exhaust = total = 0.0
    grids = []
    for (country, region), g in groups.items():
        kwh = g["fuel"] if disp.electric else g["kwh"]
        if kwh:      # a plug-in hybrid's charge is counted where it is used; close enough on one charge
            grid = emissions.grid(country, region, req.grid_co2)
            total += kwh * grid.g_per_kwh / 1000
            by_region = (
                country == "US"
                or (country == "CA" and grid.ref == "eccc-nir-ca-grid")
                or (bool(region) and f"{country}-{region}" in req.grid_co2)
            )
            row = {"where": ("-".join(x for x in (country, region) if x) if by_region else country) or "trip",
                   "g_per_kwh": round(grid.g_per_kwh), "what": grid.what}
            if row not in grids:      # outside US/CA provinces the figure is the country's, so one line is enough
                grids.append(row)
            if grid.what != "your figure":
                if grid.ref == "eccc-nir-ca-grid":
                    refs.add("eccc-nir-ca-grid")
                else:
                    refs.add("grid-co2")
                    if grid.ref:
                        refs.add(grid.ref)
                    elif country == "US":
                        refs.add("egrid-2023")
            if not grid.known:
                note = Note(f"no electricity emissions data for {country or 'this place'}: the world average is used (--grid-co2 to enter yours)", "grid_co2", place=country)
                if note not in notes:
                    notes.append(note)
        if not disp.electric and g["fuel"]:
            price = priced.get((country, region))
            per_litre = emissions.fuel_factors(need.kind, price.grade if price else None)
            exhaust += g["fuel"] * per_litre[0]
            total += g["fuel"] * per_litre[1]
            if need.kind == "carbs":
                refs |= {"ecf-cycling-co2", "poore-nemecek-2018", "brand-2021-cycling"}
            else:
                refs.add("desnz-2026")
    ferry = crossings * (req.ferry_co2_kg or 0.0)
    total += ferry
    distance = (run.km / KM_PER_MI if disp.us else run.km) or 1.0

    # Per-passenger CO2e
    occupants = req.load.passengers if (req.load.mode == "people" and not disp.bicycle and req.load.passengers >= 1) else 1
    per_pax_kg = total / occupants

    # Non-exhaust PM2.5 / PM10 (tyre, brake, and road-surface wear)
    non_exhaust = emissions.non_exhaust_pm(run, econ, cond, cond.trailer)
    if run.km > 0:
        refs.add("emep-non-exhaust")

    # Tailpipe air pollutants (NOx, exhaust PM2.5, CO, NMVOC)
    eff_fuel_kind = need.kind
    if eff_fuel_kind == "diesel" and any(
        p and p.grade and p.grade.biodiesel == "paraffinic" for p in priced.values()
    ):
        eff_fuel_kind = "hvo"
    vehicle_year = getattr(req.vehicle, "year", None) if req.vehicle else None
    pollutants = emissions.tailpipe_pollutants(
        run, econ, cond, fuel_kind=eff_fuel_kind, vehicle_year=vehicle_year,
    )
    if econ.kind == "fuel" and any(l.fuel > 0 and not l.segment.ferry for l in run.legs):
        refs.add("emep-exhaust")
    pollutants["total_pm25_g"] = round(non_exhaust["pm25_g"] + pollutants["pm25_g"], 3)

    # Amortized vehicle & traction-battery manufacturing CO2e + cradle-to-grave lifecycle total
    mfg = emissions.manufacturing_co2(econ, run.km, battery_kwh=battery_kwh)
    mfg["amount"] = disp.mass(mfg["kg"])
    if disp.bicycle:
        refs.add("ecf-cycling-co2")
    else:
        refs.add("icct-lca-2021")
    lifecycle_kg = total + mfg["kg"]

    return {
        "ferry": disp.mass(ferry) if ferry else None,
        "exhaust_kg": round(exhaust, 2),
        "total_kg": round(total, 2),
        "exhaust": disp.mass(exhaust),
        "total": disp.mass(total),
        "exhaust_per_distance": round(exhaust * 1000 / distance),
        "total_per_distance": round(total * 1000 / distance),
        "per": f"g/{disp.dist_unit}",
        "grids": grids,
        "passengers": occupants,
        "per_passenger_kg": round(per_pax_kg, 2),
        "per_passenger": disp.mass(per_pax_kg),
        "per_passenger_per_distance": round(per_pax_kg * 1000 / distance),
        "non_exhaust": non_exhaust,
        "pollutants": pollutants,
        "manufacturing": mfg,
        "lifecycle_kg": round(lifecycle_kg, 2),
        "lifecycle": disp.mass(lifecycle_kg),
        "lifecycle_per_distance": round(lifecycle_kg * 1000 / distance),
    }


def _weather(req: TripRequest, cond: Conditions, places, route, segments: list[Segment], notes: list[str], bicycle: bool = False):
    """Temperatures along the trip, or None (with a note) when they can't be fetched."""
    total = sum(s.length_km for s in segments)
    if route and route.geometry:
        spots = weather.route_places(route.geometry, stations.cumulative_km(route.geometry), total)
    elif places:
        spots = [weather.Place(0.0, places[0].lat, places[0].lon)]
    else:
        raise fault(ValueError("the weather look-up needs a place: give a start and destination, one place with --distance, "
                               "or a temperature (--temp 20F)"), field="temp")
    base_h = (total / 21.0) if bicycle else (route.duration_s / 3600 if route else total / 50)
    hours = base_h * 1.6 + 2 + sum(h for _, h in cond.pauses)  # room for traffic, climbs, and slow progress
    progress.step("Looking up the weather")
    try:
        found = weather.look_up(spots, cond.depart, hours)
    except http.FetchError as e:
        notes.append(Note(f"couldn't look up the weather ({e}), so mild weather is assumed", retry=True))
        return None
    if found.kind == "today":
        notes.append("no departure time given, so this uses today's average temperature at each place; "
                     "add one (--depart) for hour-by-hour temperatures")
    elif found.kind == "typical":
        notes.append(f"too far ahead for an hourly forecast: temperatures are the {found.years[0]}-{found.years[1]} average "
                     "for the same dates and hours, so the real weather can differ a lot")
    if req.round_trip and route and cond.depart and not req.stop_hours.get(len(places) - 1) and not req.return_depart:
        notes.append("the weather for the way back assumes you turn around right after arriving")
    if not found.covers(hours):
        notes.append("the forecast ends before the trip might; its last temperature is used after that")
    return found


def _temperature_text(run: Run, w, disp: Display) -> str | None:
    temps = [l.temp_c for l in run.legs if l.temp_c is not None]
    if not temps:
        return None
    if w:
        temps.append(w.at(run.km, run.elapsed))  # legs hold the temperature where they begin; add the arrival
    low, high = disp.temp(min(temps)), disp.temp(max(temps))
    return low if low == high else f"{low} to {high}"


def _weather_rows(run: Run, w, disp: Display) -> list[dict]:
    """The temperature for every hour of the trip (or, without a start time, at up to 8 points along the way)."""
    if w.start is None:
        n = min(8, len(w.places))
        points = [(run.km * i / max(n - 1, 1), 0.0) for i in range(n)]
    else:
        step = max(1, math.ceil(run.elapsed / 24))
        elapsed = [float(h) for h in range(0, math.ceil(run.elapsed), step)]
        if len(elapsed) > 1 and run.elapsed - elapsed[-1] < 0.25:
            elapsed.pop()
        points = [(_km_after(run, h), h) for h in elapsed + [run.elapsed]]
    rows = []
    for km, h in points:
        place = run.leg_at(km).segment
        when = w.local_time(km, h)
        rows.append({"time": when.strftime("%Y-%m-%dT%H:%M") if when else None, "clock": when.strftime("%a %H:%M") if when else None,
                     "distance": disp.dist(km), "where": "-".join(x for x in (place.country, place.region) if x),
                     "temperature": disp.temp(w.at(km, h)), "sky": _sky_text(w.sky(km, h), disp)})
    return rows


def _sky_text(sky, disp: Display) -> str | None:
    if sky is None:
        return None
    points = ["N", "NE", "E", "SE", "S", "SW", "W", "NW"]
    kmh = sky.speed_ms * 3.6
    wind = f"wind {disp.speed(kmh):.0f} {'mph' if disp.us else 'km/h'}"
    if kmh >= 5:
        wind += f" from {points[round(math.degrees(math.atan2(sky.from_east_ms, sky.from_north_ms)) / 45) % 8]}"
    if sky.rain_mm < 0.05:
        rain = ""
    elif disp.us:
        inches = sky.rain_mm / 25.4
        rain = ", < 0.01 in/h rain or snow" if inches < 0.005 else f", {inches:.2f} in/h rain or snow"
    else:
        rain = f", {sky.rain_mm:.1f} mm/h rain or snow"
    return wind + rain


def _km_after(run: Run, hours: float) -> float:
    km = 0.0
    for leg in run.legs:
        if leg.start_h + leg.hours >= hours:      # still standing at the previous stop when it hasn't begun
            return km + (leg.km * max(0.0, hours - leg.start_h) / leg.hours if leg.hours else 0.0)
        km += leg.km
    return km


def _temperature_notes(econ: Economy, cond: Conditions, run: Run, disp: Display) -> list[str]:
    notes, f = [], temperature.F
    temps = [l.temp_c for l in run.legs if l.temp_c is not None]
    coldest, hottest = (min(temps), max(temps)) if temps else (None, None)
    if econ.kind == "bicycle":
        if temps:
            if coldest < 5:
                notes.append("chilly riding weather: cold air is denser and winter layers add a little effort, so pack warm gloves")
            if hottest > 28:
                notes.append("warm riding weather: pack extra water and electrolytes")
            if cond.weather and coldest <= 0.5 and _may_snow(run, cond.weather):
                notes.append("it may snow on the way: snow and ice aren't modelled and make cycling much harder")
        return notes
    tested = econ.kind == "electric" or econ.hybrid
    per_start = run.km / max(len(cond.starts_km), 1)
    if not temps:
        if tested or per_start < 25:
            notes.append(f"mild weather assumed; cold or heat can matter a lot {'for this vehicle' if tested else 'on short trips'} (--temp 20F to set it)")
    elif tested and (coldest < f(20) - 0.5 or hottest > f(95) + 0.5):
        notes.append(f"tests cover {disp.temp(f(20))} to {disp.temp(f(95))}; beyond that this uses the nearest tested value, so expect worse")
    elif not tested:
        lo, hi = temperature.EMEP_RANGE_C
        start_temps = [t for s in cond.starts_km if (t := run.leg_at(s).temp_c) is not None]
        if start_temps and min(start_temps) < lo:
            notes.append(f"the warm-up formula stops at {disp.temp(lo)}; colder than that is likely worse than shown")
        if hottest > 25:
            notes.append("air conditioning isn't modelled for gasoline and diesel cars, so hot-weather use is likely a bit higher")
    if temperature.has_warmup(econ) and cond.starts_km and per_start < temperature.EMEP_MIN_KM:
        notes.append(f"warm-up fuel for trips under {disp.where(temperature.EMEP_MIN_KM)} is a rough estimate (the formula is meant for longer ones)")
    if cond.weather and temps and coldest <= 0.5 and _may_snow(run, cond.weather):
        notes.append("it may snow on the way: snow on the road isn't modelled and can add 10-20% to fuel use")
    if econ.kind == "electric" and temps and coldest < 10 and per_start < 25:
        notes.append("heating a cold cabin takes a burst of power, so a short trip can use more than shown")
    return notes


def _may_snow(run: Run, w) -> bool:
    """True when freezing temperatures and precipitation occur together during the trip."""
    km = 0.0
    for leg in run.legs:
        if leg.temp_c is not None and leg.temp_c <= 0.5:
            sky = w.sky(km, leg.start_h)
            if sky and sky.rain_mm >= 0.2:
                return True
        km += leg.km
    if run.legs and w.at(run.km, run.elapsed) <= 0.5:
        sky = w.sky(run.km, run.elapsed)
        if sky and sky.rain_mm >= 0.2:
            return True
    return False


def _fill_places(segments: list[Segment], country: str | None, region: str | None) -> list[Segment]:
    out, last = [], (country, region)
    for s in segments:
        if s.country:
            last = (s.country.upper(), s.region or (last[1] if s.country.upper() == last[0] else None))
            out.append(replace(s, country=last[0], region=last[1]))
        else:
            out.append(replace(s, country=last[0], region=last[1]))
    later = (None, None)      # no region yet just after a border: use the next one known in the same country
    for i in range(len(out) - 1, -1, -1):
        if out[i].region:
            later = (out[i].country, out[i].region)
        elif out[i].country == later[0]:
            out[i] = replace(out[i], region=later[1])
    return out


YOURS = "entered by you"


def _pump_unit(country: str | None) -> str:
    """What fuel is sold by: gallons in the US, litres elsewhere."""
    return "gal" if (country or "").upper() == "US" else "L"


def _own_price(where: tuple, by_place: list, overall, unit: str, display_currency: str, kind: str,
               field: str = "price_for") -> FuelPrice | None:
    """The price you gave for this place, most specific first, or None. `unit` is the display unit; prices for the other kind
    of energy (per litre for an electric car, say) are passed over."""
    country, region = ((x or "").upper() for x in where)
    electric = unit == "kWh"
    carbs = kind == "carbs" or unit in ("kcal", "100kcal")
    tables = [item if isinstance(item, tuple) else (item, field) for item in by_place]
    tried = [(place, table[key], f_name) for place in (f"{country}-{region}", country, prices.EVERYWHERE)
             for key in (f"{place}:{kind}", place) for table, f_name in tables if key in table]
    for place, given, f_name in [*tried, *([(prices.EVERYWHERE, overall, field)] if overall is not None else [])]:
        p = prices.own(given)
        if p.fuel and p.fuel != kind:
            continue
        if p.unit:
            if carbs and p.unit not in ("kcal", "100kcal"):
                continue
            if not carbs and (p.unit in ("kcal", "100kcal") or (p.unit == "kWh") != electric):
                continue
        local = place != prices.EVERYWHERE
        default_unit = "100kcal" if carbs else (_pump_unit(country) if local and not electric else unit)
        mine = FuelPrice(p.amount, p.currency or (currency_for(country) if local else None) or display_currency,
                         p.unit or default_unit, YOURS)
        with about(f_name, place=place):
            _plausible(mine)
        return mine
    return None


TOO_HIGH = 12      # US dollars per litre, kWh, or kcal: several times the dearest anywhere


def _plausible(p: FuelPrice) -> None:
    """Catches cents entered as euros, or a price in the wrong currency."""
    if p.per_unit <= TOO_HIGH:      # in any currency worth more than a few cents; saves asking for the exchange rate
        return
    try:
        dollars = fx.convert(p.per_unit, p.currency, "USD")
    except (fx.FXError, http.FetchError):
        return
    if dollars > TOO_HIGH:
        per = "kWh" if p.unit == "kWh" else ("kcal" if p.unit in ("kcal", "100kcal") else "litre")
        raise ValueError(f"{money(p.amount, p.currency)} per {UNIT_WORDS[p.unit]} is about {dollars:,.0f} US dollars per {per}, "
                         "which can't be right: check the amount, the currency and the unit")


UNIT_WORDS = {"L": "litre", "gal": "US gallon", "impgal": "imperial gallon", "kWh": "kWh", "kcal": "kcal", "100kcal": "100 kcal"}


def _unused_prices(req: TripRequest, electric: bool, plug_in: bool, bicycle: bool = False) -> list[str]:
    given = [*([] if req.price is None else [(prices.EVERYWHERE, prices.own(req.price))]),
             *((k.split(":", 1)[0], prices.own(v)) for table in (req.region_prices, req.power_prices) for k, v in table.items())]
    if bicycle:
        bad = next((place for place, p in given if p.unit in {"L", "gal", "impgal", "kWh"}), None)
        if bad is not None:
            return [Note("your fuel or electricity price isn't used, as this trip is on a bicycle (use a price per 100 kcal)", "price_for", place=bad)]
        return []
    if electric:
        bad = next((place for place, p in given if p.unit in {"L", "gal", "impgal", "kcal", "100kcal"}), None)
        if bad is not None:
            return [Note("your price per litre or gallon isn't used, as this car is electric", "price_for", place=bad)]
    elif not plug_in:
        bad = next((place for place, p in given if p.unit in {"kWh", "kcal", "100kcal"}), None)
        if bad is not None:
            return [Note("your price per kWh isn't used, as this car doesn't charge", "price_for", place=bad)]
    return []


def _price(key: tuple, req: TripRequest, need, disp: Display, display_currency: str, notes: list[str],
           failures: list[str] | None = None) -> FuelPrice | None:
    country, region = key
    mine = _own_price(key, [req.power_prices, req.region_prices] if disp.electric else [req.region_prices], req.price, disp.vol_unit, display_currency, need.kind)
    if mine:
        return replace(mine, grade=fuels.pick(country, need, req.grade))
    try:
        found = prices.lookup(country, region, need, preferred=req.grade, key=req.eia_key)
    except http.FetchError as e:
        if failures is not None:
            failures.append(str(e))
        what = service(str(e))
        reason = f"the {what} isn't answering" if what else "the price source isn't answering"
        note = Note(f"couldn't look up the automatic price for {country or 'this place'}: {reason}", retry=True)
        if note not in notes:
            notes.append(note)
        found = None
    # an electric car where only the price of public charging is known: use that for all of it
    return found or (_own_price(key, [req.charge_prices], req.charge_price, "kWh", display_currency, "electricity", "charge_price_for") if disp.electric else None)


def _convert(amount: float, frm: str, to: str, refs: set) -> float:
    if frm.upper() == to.upper():
        return amount
    try:
        refs.add("frankfurter" if fx.official(frm, to) else "frankfurter-wide")
        return fx.convert(amount, frm, to)
    except (fx.FXError, http.FetchError) as e:
        again = isinstance(e, http.FetchError)
        raise fault(ValueError(f"can't convert {frm} to {to} ({e}); show costs in {frm} (--currency {frm}) or give prices in {to}"), field="currency", **({
            "kind": "retry", "short": f"The exchange-rate service isn't answering. Try again in a minute, or show costs in {frm}."} if again else {})) from None


def _legs(route, path, disp: Display, hours: dict[int, float]) -> list[dict]:
    return [{"from": path[i].name, "to": path[i + 1].name, "distance": disp.dist(d / 1000), "duration_s": round(hours.get(i, 0.0) * 3600)}
            for i, (d, t) in enumerate(route.legs) if i + 1 < len(path)]


def _locate(where: str, places, route, prof: refuel.Profile, geom_scale: float, disp: Display, along=list) -> tuple[float, str, dict]:
    """A fill-up location -> (km along the route, label, what is known about it). `along()` lists the route's stations."""
    w = where.strip()
    lw = w.lower()
    if lw in ("start", "origin"):
        return 0.0, places[0].name if places else "start", {}
    m = re.fullmatch(r"station\s*(\d+)", lw)
    if m or re.fullmatch(r"(node|way|relation)/\d+", lw):
        rows = along()
        one, many = ("charger", "chargers") if disp.electric else ("station", "stations")
        if not rows:
            raise ValueError(f"'{w}': the {many} along the route couldn't be looked up; give a place or a distance instead")
        hit = next((c for i, c in enumerate(rows, 1) if (i == int(m[1]) if m else c.info["osm"] == lw)), None)
        if not hit:
            count = f"there is 1 {one}" if len(rows) == 1 else f"there are {len(rows)} {many}"
            raise ValueError(f"'{w}': {count} on this route (--stations all lists them)" if m
                             else f"{one} {w} isn't on this route")
        return hit.km, hit.label, {k: hit.info.get(k) for k in ("lat", "lon", "osm", "kw", "tesla") if k in hit.info}
    m = re.fullmatch(r"stop\s*(\d+)", lw)
    if m:
        n = int(m[1])
        if not places or not 1 <= n <= len(places):
            raise ValueError(f"'{w}': there is 1 stop" if len(places) == 1 else f"'{w}': there are {len(places)} stops")
        if n == 1:
            return 0.0, places[0].name, {}
        scale = prof.total_km / (route.distance_m / 1000) if route.distance_m else 1.0
        return sum(d for d, _ in route.legs[: n - 1]) / 1000 * scale, places[n - 1].name, {"lat": places[n - 1].lat, "lon": places[n - 1].lon}
    m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*(km|mi|miles?)?", lw)
    if m:
        unit = m[2] or disp.dist_unit
        km = float(m[1]) * (KM_PER_MI if unit.startswith("mi") else 1.0)
        if km > prof.total_km * 1.01 + 1:
            raise ValueError(f"'{w}' is past the end of the trip, which is {disp.where(prof.total_km)} long")
        return km, f"around {disp.where(km)}", {}
    if not route or not route.geometry:
        raise ValueError(f"can't place '{w}' without a route; use a distance like '300km'")
    p = geo.geocode(w)
    cum = stations.cumulative_km(route.geometry)
    km, off = stations.project(route.geometry, cum, p.lat, p.lon)
    if off > 25_000:
        raise ValueError(f"'{w}' is {off / 1000:.0f} km from the route")
    return km * geom_scale, p.name, {"lat": p.lat, "lon": p.lon}
