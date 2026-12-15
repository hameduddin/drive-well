"""What makes this trip's cost and CO2 higher or lower than usual: each factor by itself, and how out of the ordinary it is.

Each one is measured by working the same trip out again with only that factor set to its usual case (a typical car, mild
weather, no traffic, ...), so a factor's effect is this trip against that one. They overlap, so they don't add up.

The usual cases:
- car: the median of the models rated in the last ten years, in EPA's list, or in the European ones for trips that start
  in Europe. Each model counts once, whatever its sales.
- temperature: the average of the last five years for the same places, dates and hours (Open-Meteo's records).
- time of day: the 24 hours one could leave at, with Drive Well's own daily traffic pattern.
- hills: a level road; roads add 1-3% on average (ref nrel-grade).
- price: the country's average, or the average of the EU's countries. Electricity CO2: the world average.
"""

from __future__ import annotations

import statistics
from bisect import bisect_left, bisect_right
from dataclasses import dataclass, replace
from datetime import datetime
from functools import cached_property, lru_cache
from typing import Any, Callable

from . import emissions, http, load as vload, prices, progress, vehicles, weather, world_prices
from .model import Conditions, Economy, Run, by_the_hour, run as run_model
from .units import KM_PER_MI, money, mpg_to_l100km

SHOW = 0.01              # smaller effects than this are only named
YEARS = 10               # model years a "typical car" is taken from
CRUISE_KMH = {True: 60 * KM_PER_MI, False: 100.0}      # by US units or not: about where the highway rating applies
EUROPE = {*world_prices.EU.values(), "GB", "NO", "CH", "IS", "LI"}
# Where "unusual" and "very unusual" start: our own choice, shown next to the figures they rest on.
CAR_SHARES = (0.20, 0.05)      # share of models at least this far from the middle
DEGREES = (4.0, 8.0)
HILLS = (0.03, 0.06)
PRICE = (0.10, 0.25)
GRID = (0.4, 0.8)
RARE = ("usual", "unusual", "very unusual")


@dataclass
class Basis:
    """One finished estimate, with what's needed to work it out again."""
    req: Any
    econ: Economy
    cond: Conditions
    segments: list
    main: Run
    free: Run                             # without traffic
    drive: Callable[..., Run]             # drive(cond=..., econ=...): the same trip under other conditions
    unit_price: dict[tuple, float]        # per litre or kWh in the display currency, by (country, region)
    per_kwh: float                        # plug-in hybrid: the battery's electricity
    priced: dict[tuple, Any]
    need: Any
    disp: Any
    convert: Callable[[float, str], float]
    places: list
    cost: float                           # of the fuel or electricity, without the extra for charging on the road
    premium: float
    co2_kg: float
    extras: list[dict]
    start_country: str | None
    currency: str
    road_total: float = 0.0
    ferry_co2_kg: float = 0.0

    @cached_property
    def mild(self) -> Run:
        """The trip in mild weather; the wind and the rain stay."""
        return self.drive(cond=replace(self.cond, mild=True)) if any(l.temp_c is not None for l in self.main.legs) else self.main


def _level(value: float, limits: tuple[float, float]) -> str:
    return RARE[sum(abs(value) >= x for x in limits)]


def explain(b: Basis, refs: set) -> dict:
    """{"rows": [...], "small": [...], "cost": id, "co2": id}: rows with the largest effect first."""
    progress.step("Working out what matters most")
    rows, small = [], []
    for make in (_car, _temperature, _warmup, _traffic, _speed, _hills, _weather, _load, _towing, _price, _charging, _grid, _own):
        for row in make(b, refs) or []:
            if max(abs(row["cost_share"]), abs(row["co2_share"])) >= SHOW:
                rows.append({"usual": None, "rarity": None, "detail": None, **row, "cost_share": round(row["cost_share"], 3), "co2_share": round(row["co2_share"], 3),
                             "cost_change": round(row["cost_change"], 2), "co2_change_kg": round(row["co2_change_kg"], 2)})
            else:
                small.append(row["name"])
    rows.sort(key=lambda r: -max(abs(r["cost_share"]), abs(r["co2_share"])))
    top = lambda key: max(rows, key=lambda r: abs(r[key]))["id"] if rows and max(abs(r[key]) for r in rows) >= SHOW else None
    return {"rows": rows, "small": small, "cost": top("cost_share"), "co2": top("co2_share")}


# ---- comparing

def _cost(b: Basis, run: Run) -> float:
    return sum(l.fuel * b.unit_price.get((l.segment.country, l.segment.region), 0.0) + l.kwh * b.per_kwh for l in run.legs)


def _co2(b: Basis, run: Run) -> float:
    out, electric = 0.0, b.econ.kind == "electric"
    for l in run.legs:
        s = l.segment
        out += (l.fuel if electric else l.kwh) * _grid_kg(b, s.country, s.region) + (0.0 if electric else l.fuel * _fuel_kg(b, s.country, s.region))
    return out


def _grid_kg(b: Basis, country, region) -> float:
    return emissions.grid(country, region, b.req.grid_co2).g_per_kwh / 1000


def _fuel_kg(b: Basis, country, region) -> float:
    price = b.priced.get((country, region))
    return emissions.fuel_factors(b.need.kind, price.grade if price else None)[1]


def _against(b: Basis, usual: Run) -> dict:
    """This trip compared with the same one under the usual case."""
    cost, co2 = _cost(b, usual), _co2(b, usual)
    mine, my_co2 = _cost(b, b.main), _co2(b, b.main)
    return {"cost_change": mine - cost if cost else 0.0, "cost_share": mine / cost - 1 if cost else 0.0,
            "co2_change_kg": my_co2 - co2, "co2_share": my_co2 / co2 - 1 if co2 else 0.0}


def _share_of(b: Basis, share: float) -> dict:
    """The same for a part of the fuel used, given as a share of the rest."""
    part = share / (1 + share)
    return {"cost_change": _cost(b, b.main) * part, "cost_share": share, "co2_change_kg": _co2(b, b.main) * part, "co2_share": share}


# ---- the car

@lru_cache(maxsize=8)
def typical_cars(european: bool, electric: bool) -> tuple[list[float], int, int]:
    """(consumption per 100 km of every model, sorted; first and last model year)"""
    best: dict[tuple, list[float]] = {}
    if european:
        rows = [(int(r["last"]), r["make"], r["model"], r["kind"], float(r["combined"])) for r in vehicles._world().values() if r["id"][:2] in ("eu", "uk")]
    else:
        per100 = lambda r: float(r["combined"]) / KM_PER_MI if r["atvType"] == "EV" else mpg_to_l100km(float(r["combined"]))
        rows = [(int(r["year"]), r["make"], r["model"], r["atvType"], per100(r)) for r in vehicles._copy().values() if r["combined"] and float(r["combined"]) > 0]
    last = max(y for y, *_ in rows)
    for year, make, model, kind, figure in rows:
        if year > last - YEARS and (kind == "EV") == electric and kind != "Plug-in Hybrid":
            best.setdefault((year, make, model), []).append(figure)
    return sorted(statistics.median(x) for x in best.values()), last - YEARS + 1, last


def _car(b: Basis, refs: set) -> list[dict]:
    if b.econ.heavy or b.econ.kind == "bicycle" or b.econ.two_wheeler:
        return []
    electric, european = b.econ.kind == "electric", b.start_country in EUROPE
    cars, first, last = typical_cars(european, electric)
    middle, mine = statistics.median(cars), b.econ.combined
    usual = replace(b.econ.with_combined(middle, "typical"), plug=None, hybrid=False)
    refs |= {"eea-cars", "vca-cars", "eu-to-epa"} if european else {"epa-copy-full", "epa-copy-newer"}
    what = "electric cars" if electric else "petrol, diesel and hybrid cars"
    less, more = bisect_left(cars, mine * 0.995) / len(cars), 1 - bisect_right(cars, mine * 1.005) / len(cars)
    show = lambda x: "{:g} {}".format(*b.disp.economy(x))
    value = show(mine) + " rated"
    if b.econ.plug and b.main.kwh:
        if b.main.fuel <= 0:
            e_val, e_unit = type(b.disp)(b.disp.us, True).economy(b.econ.plug.combined)
            value = f"{e_val:g} {e_unit} rated"
            rank, rarity = "the whole trip is driven on the battery", None
        else:
            rank, rarity = "part of the trip is driven on the battery", None
    else:
        rank = f"uses less than {more:.0%}" if more >= less else f"uses more than {less:.0%}"
        rank, rarity = f"{rank} of {what} {'sold in Europe' if european else 'on the US list'}, {first}-{last}", RARE[sum(1 - max(less, more) <= x for x in CAR_SHARES)]
    return [{"id": "car", "name": "Your car", "value": value, "usual": f"{show(middle)} for a typical one", "rarity": rarity, "detail": rank,
             **_against(b, run_model(b.segments, usual, b.cond))}]


# ---- the weather

def _temperature(b: Basis, refs: set) -> list[dict]:
    legs = [l for l in b.main.legs if l.temp_c is not None and l.km]
    if not legs:
        return []
    km = sum(l.km for l in legs)
    mean = sum(l.temp_c * l.km for l in legs) / km
    low, high = min(l.temp_c for l in legs), max(l.temp_c for l in legs)
    span = f" ({b.disp.temp(low)} to {b.disp.temp(high)})" if high - low >= 3 else ""
    row = {"id": "temperature", "name": "Temperature", "value": f"{b.disp.temp(mean)} on average{span}", "usual": "mild weather",
           **_against(b, b.mild)}
    if max(abs(row["cost_share"]), abs(row["co2_share"])) < SHOW:
        return [row]
    w = b.cond.weather
    if w and w.kind == "typical":
        return [{**row, "rarity": "usual", "detail": f"the {w.years[0]}-{w.years[1]} average for these dates, as it's too early for a forecast"}]
    normal = _normal_temperature(b)
    if normal:
        usual, here, years = normal
        gap = here - usual
        size = f"{abs(gap) * 1.8:.0f}°F" if b.disp.us else f"{abs(gap):.0f}°C"
        refs.add("era5")
        row |= {"rarity": _level(gap, DEGREES), "detail": (f"{size} {'warmer' if gap > 0 else 'colder'} than" if abs(gap) >= 1 else "about the same as")
                + f" the {years[0]}-{years[1]} average for this place and time of year"}
    return [row]


def _normal_temperature(b: Basis) -> tuple[float, float, tuple[int, int]] | None:
    """(usual temperature, this trip's, years averaged) at the start, the middle and the end of the trip."""
    w, total = b.cond.weather, b.main.km
    if w:
        chosen = {0: w.places[0], 1: w.places[len(w.places) // 2], 2: w.places[-1]}.values()
        spots = [weather.Place(p.km, p.lat, p.lon) for p in {id(p): p for p in chosen}.values()]
    elif b.places and b.cond.depart:
        spots = [weather.Place(0.0, b.places[0].lat, b.places[0].lon)]
    else:
        return None
    start = b.cond.depart or datetime.combine(datetime.now().date(), datetime.min.time())
    try:
        usual = weather.usual(spots, b.cond.depart, start, b.main.elapsed)
    except http.FetchError:
        return None
    times = [b.main.leg_at(min(p.km, total - 1e-6)).start_h for p in spots]
    mine = statistics.mean(w.at(p.km, h) for p, h in zip(spots, times)) if w else b.cond.temp_c
    return statistics.mean(usual.at(p.km, h) for p, h in zip(spots, times)), mine, usual.years


def _warmup(b: Basis, refs: set) -> list[dict]:
    if not b.main.warmup_fuel or b.main.fuel <= b.main.warmup_fuel:
        return []
    if 0 < b.main.electric_km < b.main.km:
        n = len({b.main.electric_km} | {s for s in b.cond.starts_km if b.main.electric_km < s < b.main.km})
        fuel_km = b.main.km - b.main.electric_km
    else:
        n = len(b.cond.starts_km)
        fuel_km = b.main.km
    trips = b.disp.where(fuel_km / max(n, 1))
    value = f"1 cold start, {trips}" if n == 1 else f"{n} cold starts, {trips} each"
    return [{"id": "warmup", "name": "Cold engine", "value": value, "usual": "a warm engine",
             "detail": "a cold engine uses more fuel, so short trips cost more per distance", **_share_of(b, b.main.warmup_fuel / (b.main.fuel - b.main.warmup_fuel))}]


def _weather(b: Basis, refs: set) -> list[dict]:
    rows = []
    for key, name, usual in (("wind", "Wind", "still air"), ("rain", "Wet roads", "dry roads"), ("air", "Altitude", "sea level")):
        share = _extra(b.mild if key == "air" else b.main, key)      # what the cold does to the air counts as temperature
        if share:
            value = {"wind": "headwind on balance" if share > 0 else "tailwind on balance", "rain": "rain on the way", "air": "thinner air"}[key]
            rows.append({"id": key, "name": name, "value": value, "usual": usual, **_share_of(b, share)})
    return rows


def _extra(run: Run, key: str) -> float:
    """What hills, wind, ... changed, as a share of the fuel without it."""
    change = run.extra.get(key, 0.0)
    return change / (run.fuel - change) if change and run.fuel > change else 0.0


# ---- the road

def _hills(b: Basis, refs: set) -> list[dict]:
    share = _extra(b.main, "hills")
    if not share or not b.cond.path or not any(b.cond.path.height):
        return []
    bicycle = b.econ.kind == "bicycle"
    if not bicycle:
        refs.add("nrel-grade")
    climb = b.cond.path.climb_m
    detail = "gravity takes ~1 kcal per kJ of climbing with zero downhill regen" if bicycle else "hills add 1-3% on an average road"
    return [{"id": "hills", "name": "Hills", "value": f"{climb / 0.3048:,.0f} ft of climbing" if b.disp.us else f"{climb:,.0f} m of climbing", "usual": "a level road",
             "rarity": _level(share, HILLS) if share > 0 else "usual", "detail": detail, **_share_of(b, share)}]


def _traffic(b: Basis, refs: set) -> list[dict]:
    if not b.cond.speed_model or b.econ.kind == "bicycle" or b.econ.heavy and not (b.cond.traffic or b.cond.depart):
        return []
    effect = _against(b, b.free)
    if b.cond.traffic or not b.cond.depart:
        level = b.cond.traffic or "light"
        rarity = {"heavy": "unusual"}.get(level, "usual")
        return [{"id": "traffic", "name": "Traffic", "value": level + ("" if b.cond.traffic else " (assumed)"), "usual": "no traffic", "rarity": rarity, **effect,
                 "detail": None if b.cond.traffic else "give a departure time to allow for rush hours"}]
    when = b.cond.depart
    day = [when.replace(hour=h, minute=0) for h in range(24)]
    segments = by_the_hour(b.segments) if len(b.segments) < 5 else b.segments
    quick = replace(b.cond, weather=None, path=None, temp_model=False, temp_c=None)
    use = [_cost(b, run_model(segments, b.econ, replace(quick, depart=t))) for t in day]
    mine = _cost(b, run_model(segments, b.econ, quick))
    worse = sum(mine > x * 1.002 for x in use)
    best = min(range(24), key=lambda h: (use[h], abs(h - when.hour)))
    gain = 1 - use[best] / mine if mine else 0.0
    over = mine / (statistics.median(use) or mine or 1) - 1      # the worst hour is nothing out of the ordinary when it hardly matters
    rank = f"traffic costs more than for {worse} of the 24 hours you could leave at" if worse >= 12 else f"only {worse} of the 24 hours you could leave at cost less" if worse else "no better hour to leave"
    return [{"id": "traffic", "name": "Time of day", "value": f"leaving {when:%a %H:%M}", "usual": "no traffic", "rarity": RARE[(worse >= 18 and over >= 0.03) + (worse >= 22 and over >= 0.08)],
             "detail": rank + (f"; leaving around {best:02d}:00 would save {gain:.0%}" if gain >= SHOW else ""), **effect}]


def _speed(b: Basis, refs: set) -> list[dict]:
    if b.econ.kind == "bicycle":
        return []
    cap = CRUISE_KMH[b.disp.us]
    fast = sum(l.km for l in b.main.legs if l.kmh > cap + 2)
    if not b.cond.speed_model or not fast:
        return []
    unit = "mph" if b.disp.us else "km/h"
    effect = _against(b, b.drive(cond=replace(b.cond, max_speed_kmh=min(cap, b.cond.max_speed_kmh or cap))))
    return [{"id": "speed", "name": "Motorway speed", "value": f"{fast / b.main.km:.0%} of the way above {b.disp.speed(cap):g} {unit}", "usual": f"at most {b.disp.speed(cap):g} {unit}",
             "detail": f"keeping to that would save {effect['cost_share'] / (1 + effect['cost_share']):.0%}" if effect["cost_share"] > 0 else None, **effect}]


def _load(b: Basis, refs: set) -> list[dict]:
    ld = b.cond.load
    if not ld or ld.is_default:
        return []
    bicycle = b.econ.kind == "bicycle"
    delta = ld.delta_payload_kg(bicycle=bicycle)
    if abs(delta) < 1e-6:
        return []
    refs.add("jrc-in-use")
    if ld.mode == "flat":
        val = f"{b.disp.mass(ld.non_fuel_kg)} flat load"
        usual = "no extra gear" if bicycle else f"solo driver ({b.disp.mass(vload.DEFAULT_PASSENGER_KG)})"
        name = "Cargo & gear" if bicycle else "Vehicle load"
    else:
        parts = []
        if not bicycle:
            parts.append(f"{ld.passengers} {'person' if ld.passengers == 1 else 'people'} ({b.disp.mass(ld.passengers * ld.passenger_kg)})")
        if ld.cargo_kg > 0:
            parts.append(f"{b.disp.mass(ld.cargo_kg)} cargo")
        val = " + ".join(parts) if parts else b.disp.mass(ld.non_fuel_kg)
        usual = "no cargo" if bicycle else f"1 person ({b.disp.mass(vload.DEFAULT_PASSENGER_KG)}), no cargo"
        name = "Cargo" if bicycle else "Passengers & cargo"
    return [{"id": "load", "name": name, "value": val, "usual": usual,
             **_against(b, b.drive(cond=replace(b.cond, load=vload.DEFAULT_LOAD)))}]


def _towing(b: Basis, refs: set) -> list[dict]:
    if not b.cond.trailer:
        return []
    t = b.cond.trailer
    return [{"id": "towing", "name": "Towing", "value": f"{t.kind} trailer, {b.disp.mass(t.weight_kg)}", "usual": "no trailer", **_against(b, b.drive(cond=replace(b.cond, trailer=None)))}]


# ---- prices and electricity

PRICE_LABEL = {
    "US": "US", "CA": "Canadian", "AU": "Australian", "GB": "UK", "NZ": "New Zealand",
    "NO": "Norwegian", "CH": "Swiss", "IS": "Icelandic", "LI": "Liechtenstein",
    "TR": "Turkish", "RS": "Serbian", "UA": "Ukrainian", "BA": "Bosnian",
    "AL": "Albanian", "ME": "Montenegrin", "MK": "North Macedonian", "MD": "Moldovan", "GE": "Georgian", "XK": "Kosovo",
}


def _average_price(b: Basis, country: str) -> tuple[float, str] | None:
    """(price per litre, kWh, or kcal in the display currency, whose average it is)"""
    if b.need.kind == "carbs":
        p = prices.lookup(country, None, b.need)
        return (b.convert(p.per_unit, p.currency), "typical cyclist snack") if p else None
    try:
        if country in world_prices.EU.values():
            if b.need.kind == "electricity":
                eu = set(world_prices.EU.values())
                known = [v["value"] for c, v in world_prices.household_power().items() if c in eu]
                return (b.convert(statistics.mean(known), "EUR"), "EU countries'") if known else None
            if b.need.kind not in ("gasoline", "diesel", "lpg"):
                return None
            known = [x[b.need.kind] for x in world_prices.oil_bulletin()["prices"].values() if b.need.kind in x]
            return (b.convert(statistics.mean(known), "EUR"), "EU countries'") if known else None
        p = prices.lookup(country, None, b.need, preferred=b.req.grade, key=b.req.eia_key)
    except (http.FetchError, ValueError, KeyError):
        return None
    return (b.convert(p.per_unit, p.currency), PRICE_LABEL.get(country, country or "national")) if p else None


def _price(b: Basis, refs: set) -> list[dict]:
    used: dict[tuple, float] = {}
    for l in b.main.legs:
        key = (l.segment.country, l.segment.region)
        used[key] = used.get(key, 0.0) + l.fuel
    mine = usual = amount = 0.0
    names = []
    for (country, region), fuel in used.items():
        if fuel <= 0:
            continue
        p = b.priced.get((country, region))
        if not p:
            return []
        average = _average_price(b, country)
        if not average:
            return []
        names.append(average[1])
        mine, usual, amount = mine + fuel * b.unit_price[country, region], usual + fuel * average[0], amount + fuel
    if not usual or not amount:
        return []
    share, per = mine / usual - 1, "100 kcal" if b.disp.bicycle else ("kWh" if b.disp.electric else "gal" if b.disp.us else "L")
    show = lambda total: f"{money(b.disp.unit_price(total / amount), b.currency, 3)}/{per}"
    uniq = list(dict.fromkeys(names))
    whose = f"{', '.join(uniq[:-1])} and {uniq[-1]}" if len(uniq) > 1 else uniq[0]
    label = "Snack / carb price" if b.disp.bicycle else ("Electricity price" if b.disp.electric else "Fuel price")
    usual_s = f"{show(usual)}, {whose} estimate" if b.disp.bicycle else f"{show(usual)}, the {whose} average"
    return [{"id": "price", "name": label, "value": show(mine), "usual": usual_s,
             "rarity": _level(share, PRICE), "cost_change": mine - usual, "cost_share": share, "co2_change_kg": 0.0, "co2_share": 0.0}]


def _charging(b: Basis, refs: set) -> list[dict]:
    if not b.disp.electric or not b.premium or not b.cost:
        return []
    return [{"id": "charging", "name": "Charging on the road", "value": "public fast chargers", "usual": "charging at home", "cost_change": b.premium, "cost_share": b.premium / b.cost,
             "co2_change_kg": 0.0, "co2_share": 0.0}]


def _grid(b: Basis, refs: set) -> list[dict]:
    kwh = sum(l.fuel if b.disp.electric else l.kwh for l in b.main.legs)
    if not kwh:
        return []
    mine = sum((l.fuel if b.disp.electric else l.kwh) * _grid_kg(b, l.segment.country, l.segment.region) for l in b.main.legs)
    world = kwh * emissions.grid(None).g_per_kwh / 1000
    rest = _co2(b, b.main) - mine
    refs.add("grid-co2")
    return [{"id": "grid", "name": "Electricity supply", "value": f"{mine / kwh * 1000:.0f} g CO2e per kWh", "usual": f"{world / kwh * 1000:.0f} g, the world average",
             "rarity": _level(mine / world - 1, GRID), "cost_change": 0.0, "cost_share": 0.0, "co2_change_kg": mine - world, "co2_share": (mine + rest) / (world + rest) - 1}]


def _own(b: Basis, refs: set) -> list[dict]:
    """Tolls and ferry fares, when you entered them."""
    cost = b.cost + b.premium
    return [{"id": x["name"].replace(" ", "-"), "name": x["name"].capitalize(), "value": x["detail"], "usual": "none", "cost_change": x["amount"],
             "cost_share": x["amount"] / cost if cost else 0.0, "co2_change_kg": 0.0, "co2_share": 0.0} for x in b.extras if x["amount"]]
