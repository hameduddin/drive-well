"""Fuel use along a route: rated economy adjusted for speed, traffic, towing and vehicle type.

Per segment:  fuel = km x L/100km(effective speed) / 100 x towing factor
- Above ~45 mph: the highway figure scaled by ORNL's steady-speed curve (ref ornl-speed-2013).
- Below 21.2 mph (the FTP-75 city cycle's average, ref epa-test-cycles): the city figure scaled by
  Barth & Boriboonsomsin's speed-emission curve (ref barth-2008); between the two we blend linearly.
- Heavy trucks: 0.1 MPG lost per mph above 55 (ref truck-speed-rule).
- Outside temperature and engine warm-up: see temperature.py. Hills, wind, rain and air density: see resistance.py.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from functools import lru_cache
from typing import TYPE_CHECKING

from . import resistance, temperature, towing, traffic
from .load import VehicleLoad, flat_factor as load_flat_factor
from .routing.base import Segment
from .towing import Trailer
from .units import KM_PER_MI, mpg_to_l100km

if TYPE_CHECKING:
    from .resistance import Path
    from .weather import Weather

# ORNL steady-speed fuel economy, average of 74 light-duty vehicles (mph, MPG).
ORNL_MPG = [(40, 33.17), (50, 31.86), (60, 27.93), (70, 24.12), (80, 20.49)]
HWY_ANCHOR_MPH = 60.0   # speed at which a vehicle is assumed to match its highway rating (calibration choice)
CITY_ANCHOR_MPH = 21.2  # FTP-75 average speed
BLEND_HIGH_MPH = 45.0
URBAN_FLOW = 0.65       # share of the road's speed kept on urban streets (signals, turns); assumption
HYBRID_MAX_SLOWDOWN = 1 / 0.85
TRUCK_CITY_FACTOR = 1.35  # heavy truck in stop-and-go vs its typical figure; rough assumption
TRUCK_MPG_PER_MPH = 0.1
BIKE_CRUISE_KMH = 21.0    # flat touring cruising speed (~13 mph)
BIKE_URBAN_FLOW = 0.85    # urban intersections and signals for bicycles


def _interp(points: list[tuple[float, float]], x: float) -> float:
    if x <= points[0][0]:
        (x0, y0), (x1, y1) = points[0], points[1]
    elif x >= points[-1][0]:
        (x0, y0), (x1, y1) = points[-2], points[-1]
    else:
        for (x0, y0), (x1, y1) in zip(points, points[1:]):
            if x0 <= x <= x1:
                break
    return y0 + (y1 - y0) * (x - x0) / (x1 - x0)


def speed_mpg_ratio(mph: float) -> float:
    """Fuel economy at `mph` relative to the highway anchor (ORNL curve, clamped to 30-90 mph)."""
    v = min(max(mph, 30.0), 90.0)
    return _interp(ORNL_MPG, v) / _interp(ORNL_MPG, HWY_ANCHOR_MPH)


def barth_g(mph: float) -> float:
    v = min(max(mph, 3.0), 80.0)
    return math.exp(7.6135 - 0.13857 * v + 0.0039151 * v ** 2 - 4.9451e-5 * v ** 3 + 2.3863e-7 * v ** 4)


@dataclass(frozen=True)
class Economy:
    """Rated consumption (per 100 km, litres or kWh) and what the vehicle is."""
    kind: str                # "fuel" or "electric"
    city: float
    highway: float
    combined: float
    fuel: str                # requirement name, e.g. "regular", "diesel"
    vehicle_class: str = "car"
    weight_kg: float = 1450.0
    tank: float | None = None  # litres or kWh; None = class default
    heavy: bool = False
    hybrid: bool = False
    source: str = ""
    references: tuple[str, ...] = ()
    split: str = "type"      # city/highway figures: "rated", or estimated from the "model"'s earlier years or the vehicle "type"
    as_of: str | None = None   # date of the data, when it isn't live
    original: tuple[float, str] | None = None   # (combined, source) before the user replaced or adjusted it
    dc_kw: float | None = None   # electric: highest fast-charging power; None = not known
    plug: "Economy | None" = None   # plug-in hybrid: its figures when driving on the battery (tank = the battery)
    two_wheeler: bool = False       # motorized two-wheeler (motorcycle or scooter)
    motorway_ok: bool = True        # False for low-speed urban mopeds/scooters (avoid motorways)
    top_speed_kmh: float | None = None  # practical top/cruising speed limit (km/h)
    cda_m2: float | None = None     # aerodynamic drag area (m2) for motorcycles/scooters

    @staticmethod
    def split_combined(combined: float, electric: bool = False) -> tuple[float, float]:
        """Estimated city and highway figures (per 100 km) for a combined one.
        Combustion: a typical 0.75 city/highway MPG ratio with EPA's 55/45 weighting.
        Electric: the median ratios of EPA-rated 2017-2023 EVs, which use less in the city than on the highway."""
        if electric:
            return combined * 0.955, combined * 1.054
        return combined * 1.127, combined / 1.183

    def with_combined(self, combined: float, source: str) -> "Economy":
        """Same vehicle with its figures rescaled so the combined value is `combined`."""
        from dataclasses import replace
        k = combined / self.combined
        return replace(self, city=self.city * k, highway=self.highway * k, combined=combined, source=source,
                       original=self.original or (self.combined, self.source))

    def adjusted(self, pct: float) -> "Economy":
        """pct > 0: better fuel economy (less fuel per km)."""
        if pct <= -100:
            raise ValueError("an adjustment must be above -100%")
        return self.with_combined(self.combined / (1 + pct / 100),
                                  f"{self.source}, adjusted {pct:+g}%") if pct else self

    def per_100km(self, mph: float) -> float:
        if self.kind == "bicycle":
            return self.combined
        if self.heavy:
            base = self.combined
            if mph <= CITY_ANCHOR_MPH:
                return base * TRUCK_CITY_FACTOR * barth_g(mph) / barth_g(CITY_ANCHOR_MPH)
            if mph < BLEND_HIGH_MPH:
                t = (mph - CITY_ANCHOR_MPH) / (BLEND_HIGH_MPH - CITY_ANCHOR_MPH)
                return base * (TRUCK_CITY_FACTOR + (1 - TRUCK_CITY_FACTOR) * t)
            mpg = mpg_to_l100km(base) - TRUCK_MPG_PER_MPH * max(0.0, mph - 55)  # the conversion is its own inverse
            return mpg_to_l100km(max(mpg, 1.0))
        if mph <= CITY_ANCHOR_MPH:
            slowdown = barth_g(mph) / barth_g(CITY_ANCHOR_MPH)
            if self.hybrid:
                slowdown = min(slowdown, HYBRID_MAX_SLOWDOWN)
            return self.city * slowdown
        if self.two_wheeler and mph > HWY_ANCHOR_MPH:
            # Exposed riders have a higher CdA-to-mass ratio than enclosed cars: drag rises steeper above 60 mph
            car_mult = 1.0 / speed_mpg_ratio(mph)
            high = self.highway * (1.0 + (car_mult - 1.0) * 1.35)
        else:
            high = self.highway / speed_mpg_ratio(max(mph, BLEND_HIGH_MPH))
        if mph >= BLEND_HIGH_MPH:
            return high
        t = (mph - CITY_ANCHOR_MPH) / (BLEND_HIGH_MPH - CITY_ANCHOR_MPH)
        return self.city + (high - self.city) * t


@dataclass(frozen=True)
class Conditions:
    traffic: str | None = None        # a level from traffic.LEVELS; None = use depart time or "light"
    depart: datetime | None = None
    max_speed_kmh: float | None = None
    trailer: Trailer | None = None
    speed_model: bool = True          # False: use one rated figure for the whole trip
    basis: str = "combined"           # which rated figure when speed_model is False
    temp_c: float | None = None       # outside temperature; None = mild
    weather: "Weather | None" = None  # temperatures by place and hour; used instead of temp_c
    temp_model: bool = True           # False: ignore temperature and engine warm-up
    mild: bool = False                # True: as if it were mild, whatever temp_c and the weather say (wind and rain stay)
    starts_km: tuple[float, ...] = (0.0,)  # where along the trip the engine is started cold
    path: "Path | None" = None        # grades and directions along the route; None = level road
    exact_starts: bool = False        # True when the user said how many; else warm-up can only add to the rating
    pauses: tuple[tuple[float, float], ...] = ()   # (km, hours) standing still: stops, charging, waiting for a ferry
    pace: tuple[float, ...] = ()      # per route leg: the router's time / this model's without traffic
    load: VehicleLoad | None = None   # passengers + cargo or flat payload
    fuel_kg_by_leg: tuple[float, ...] | None = None  # midpoint liquid fuel mass (kg) per segment
    fuel_mean_kg: float | None = None  # mean liquid fuel mass (kg) when per-leg profile isn't set
    fuel_ref_kg: float = 0.0          # full-tank liquid fuel mass (kg) baked into curb/test weight
    weight_explicit: bool = False     # True when user passed --vehicle-weight

    def delta_mass_kg(self, seg_index: int = 0, *, bicycle: bool = False) -> float:
        """Net mass delta (kg) relative to the rating's reference load (1 driver + full tank)."""
        delta = self.load.delta_payload_kg(bicycle=bicycle) if self.load else 0.0
        if not bicycle and self.fuel_ref_kg > 0.0:
            if self.fuel_kg_by_leg is not None and seg_index < len(self.fuel_kg_by_leg):
                delta += self.fuel_kg_by_leg[seg_index] - self.fuel_ref_kg
            elif self.fuel_mean_kg is not None:
                delta += self.fuel_mean_kg - self.fuel_ref_kg
        return delta

    def temperature(self, km: float, elapsed_h: float) -> float | None:
        """Outside temperature (Celsius) at this point of the trip; None = not known, taken as mild."""
        if not self.temp_model or self.mild:
            return None
        return self.weather.at(km, elapsed_h) if self.weather else self.temp_c

    def level(self, when: datetime | None) -> str:
        if self.traffic:
            return self.traffic
        if self.depart and when:
            return traffic.level_at(when)
        return "light"


@dataclass
class Leg:
    km: float
    fuel: float      # litres or kWh
    hours: float
    kmh: float       # effective average speed
    segment: Segment
    temp_c: float | None = None  # outside temperature
    kwh: float = 0.0             # plug-in hybrid: electricity from the battery (fuel is then 0)
    start_h: float = 0.0         # hours after setting off, pauses included


@dataclass
class Run:
    legs: list[Leg] = field(default_factory=list)
    warmup_fuel: float = 0.0   # litres burned warming the engine up (included in the legs)
    extra: dict = field(default_factory=dict)   # change in fuel from hills, wind, rain and air density (included too)
    electric_km: float = 0.0   # plug-in hybrid: driven on the battery

    @property
    def kwh(self) -> float:
        return sum(l.kwh for l in self.legs)

    @property
    def km(self) -> float:
        return sum(l.km for l in self.legs)

    @property
    def fuel(self) -> float:
        return sum(l.fuel for l in self.legs)

    def leg_at(self, km: float) -> Leg:
        """The leg being driven at this distance (the next one, when two meet there)."""
        at = 0.0
        for leg in self.legs:
            at += leg.km
            if at > km + 1e-6:
                return leg
        return self.legs[-1]

    @property
    def hours(self) -> float:
        """Driving (and sailing) time, without pauses."""
        return sum(l.hours for l in self.legs)

    @property
    def elapsed(self) -> float:
        """Hours from setting off to arriving, pauses included."""
        return self.legs[-1].start_h + self.legs[-1].hours if self.legs else 0.0

    def hours_by_leg(self) -> dict[int, float]:
        out: dict[int, float] = {}
        for l in self.legs:
            out[l.segment.leg] = out.get(l.segment.leg, 0.0) + l.hours
        return out


def cruise_kmh(seg: Segment, econ: Economy, cond: Conditions) -> float:
    if econ.kind == "bicycle":
        v = BIKE_CRUISE_KMH
        if cond.max_speed_kmh:
            v = min(v, cond.max_speed_kmh)
        return v
    v = seg.speed_kmh or seg.speed_limit_kmh or 50.0
    if seg.speed_limit_kmh:
        v = seg.speed_limit_kmh if seg.motorway else min(v, seg.speed_limit_kmh)
    if econ.heavy and seg.truck_speed_kmh:
        v = min(v, seg.truck_speed_kmh)
    if econ.top_speed_kmh:
        v = min(v, econ.top_speed_kmh)
    if cond.max_speed_kmh:
        v = min(v, cond.max_speed_kmh)
    if cond.trailer:
        limit = towing.limit_kmh(seg.country, seg.region, seg.motorway)
        if limit:
            v = min(v, limit)
    return v


def run(segments: list[Segment], econ: Economy, cond: Conditions, level_override: str | None = None,
        _warmup: bool = True) -> Run:
    out = Run()
    rated, km, elapsed = econ, 0.0, 0.0
    pauses = sorted(cond.pauses, reverse=True)
    seg_idx = 0
    for seg in segments:
        if seg.length_km <= 0:
            continue
        while pauses and pauses[-1][0] <= km + 1e-6:
            elapsed += pauses.pop()[1]
        clock = (cond.weather.local_time(km, elapsed) if cond.weather else None) or (
            cond.depart + timedelta(hours=elapsed) if cond.depart else None)
        pace = cond.pace[seg.leg] if seg.leg < len(cond.pace) else 1.0
        temp = cond.temperature(km, elapsed)
        econ = _at(rated, temp)
        v = cruise_kmh(seg, econ, cond)
        if seg.ferry:
            hours = seg.length_km / (seg.speed_kmh or 20.0) * (1.0 if econ.kind == "bicycle" else pace)
            out.legs.append(Leg(seg.length_km, 0.0, hours, seg.speed_kmh or 20.0, seg, temp, start_h=elapsed))
        elif econ.kind == "bicycle":
            u = max(v * (BIKE_URBAN_FLOW if seg.urban and not seg.motorway else 1.0), 5.0)
            per100 = econ.combined
            if not cond.path:
                delta_kg = cond.delta_mass_kg(seg_idx, bicycle=True)
                if delta_kg:
                    per100 *= load_flat_factor(delta_kg, rated.weight_kg, u / KM_PER_MI,
                                               urban=seg.urban, motorway=seg.motorway, traffic_level="none", econ=rated)
            hours = seg.length_km / u
            out.legs.append(Leg(seg.length_km, seg.length_km * per100 / 100, hours, u, seg, temp, start_h=elapsed))
        else:
            level = level_override or cond.level(clock)
            u = v * (URBAN_FLOW if seg.urban and not seg.motorway else 1.0)
            u *= traffic.speed_share(level, seg.urban, seg.motorway)
            u = max(u, 3.0)
            mph = u / KM_PER_MI
            if cond.speed_model:
                per100 = econ.per_100km(mph)
            else:
                per100 = {"city": econ.city, "highway": econ.highway}.get(cond.basis, econ.combined)
            delta_kg = cond.delta_mass_kg(seg_idx, bicycle=False)
            if delta_kg:
                eff_mph = mph if cond.speed_model else 45.0
                per100 *= load_flat_factor(delta_kg, rated.weight_kg, eff_mph,
                                           urban=seg.urban, motorway=seg.motorway, traffic_level=level, econ=rated)
            if cond.trailer:
                per100 *= cond.trailer.factor(rated.weight_kg, mph)
            hours = seg.length_km / u * pace
            out.legs.append(Leg(seg.length_km, seg.length_km * per100 / 100, hours, u, seg, temp, start_h=elapsed))
        km += seg.length_km
        elapsed += hours
        seg_idx += 1
    if cond.path and out.legs:
        resistance.apply(out, rated, cond)
    if _warmup and cond.temp_model and temperature.has_warmup(rated):
        _add_warmup(out, rated, cond)
    return out


def run_plug_in(segments: list[Segment], econ: Economy, cond: Conditions, charge_kwh: float,
                level_override: str | None = None) -> Run:
    """A plug-in hybrid: on the battery until it's used up, then on fuel (the engine starts cold there)."""
    electric = run(segments, econ.plug, cond, level_override)
    used = km = 0.0
    for leg in electric.legs:
        if used + leg.fuel > charge_kwh:
            km += leg.km * max(0.0, (charge_kwh - used) / leg.fuel)
            break
        used, km = used + leg.fuel, km + leg.km
    total = electric.km
    if km < total - 1e-6:     # cut the road where the battery runs out, so both runs have the same pieces
        cut, at = [], 0.0
        for s in segments:
            if at < km - 1e-9 < km + 1e-9 < at + s.length_km:
                part = (km - at) / s.length_km
                cut += [s.scaled(part), s.scaled(1 - part)]
            else:
                cut.append(s)
            at += s.length_km
        segments = cut
        electric = run(segments, econ.plug, cond, level_override)
        starts = tuple(sorted({km} | {s for s in cond.starts_km if s > km})) if cond.starts_km else ()
        fuel_cond = replace(cond, starts_km=starts)
        out = run(segments, econ, fuel_cond, level_override, _warmup=False)
    else:
        fuel_cond = replace(cond, starts_km=())
        out = run(segments, econ, fuel_cond, level_override, _warmup=False)
    at, extra_share = 0.0, 0.0
    for leg, e in zip(out.legs, electric.legs):
        if at + leg.km <= km + 1e-6:
            leg.fuel, leg.kwh = 0.0, e.fuel
            extra_share += leg.km
        at += leg.km
    out.electric_km = min(km, total)
    if out.extra and total:    # shown as a share of fuel: keep the part driven on fuel (roughly)
        out.extra = {k: v * (1 - extra_share / total) for k, v in out.extra.items()}
    if km < total - 1e-6 and cond.temp_model and temperature.has_warmup(econ):
        _add_warmup(out, econ, fuel_cond)
    return out


@lru_cache(maxsize=512)
def _at_tenth(econ: Economy, tenths: int) -> Economy:
    return temperature.at_temperature(econ, tenths / 10)


def _at(econ: Economy, temp_c: float | None) -> Economy:
    """The vehicle's figures at this temperature (to a tenth of a degree, so long routes stay quick)."""
    return econ if temp_c is None else _at_tenth(econ, round(temp_c * 10))


def by_the_hour(segments: list[Segment], max_km: float = 15.0) -> list[Segment]:
    """Cut long road pieces up, so the time of day and the weather can change along them."""
    out = []
    for s in segments:
        n = max(1, math.ceil(s.length_km / max_km))
        out += [s.scaled(1 / n)] * n if n > 1 else [s]
    return out


def _add_warmup(out: Run, econ: Economy, cond: Conditions) -> None:
    """Replace the cold starts averaged into the rating with the ones this trip really has."""
    diesel = econ.fuel == "diesel"
    in_city, in_highway = temperature.rating_allowance(diesel)
    warm_city = lambda leg: _at(econ, leg.temp_c).city / 100 / (1 + in_city)  # litres per km, engine warm
    electric_km = out.electric_km
    burns_fuel = lambda leg, at: not leg.segment.ferry and not leg.kwh and at + leg.km > electric_km + 1e-6
    total = out.km
    starts = sorted(s for s in cond.starts_km if s < total)
    extras = []
    for begin, end in zip(starts, starts[1:] + [total]):
        span, at = [], 0.0
        for leg in out.legs:
            overlap = min(at + leg.km, end) - max(at, begin)
            if overlap > 0 and burns_fuel(leg, at):
                span.append((leg, overlap))
            at += leg.km
        drive_km = sum(ov for _, ov in span)
        if drive_km <= 0:
            continue
        first = span[0][0]
        km = temperature.warmup_km(drive_km, temperature.start_temp(econ, first.temp_c), diesel)
        extras.append((span, warm_city(first) * km))
    included, at = [], 0.0
    for leg in out.legs:
        if not burns_fuel(leg, at):
            included.append(0.0)
            at += leg.km
            continue
        if cond.speed_model:
            mph = leg.kmh / KM_PER_MI
            city_share = min(max((BLEND_HIGH_MPH - mph) / (BLEND_HIGH_MPH - CITY_ANCHOR_MPH), 0.0), 1.0)
        else:
            city_share = {"city": 1.0, "highway": 0.0}.get(cond.basis, 0.55)
        included.append(leg.km * warm_city(leg) * (city_share * in_city + (1 - city_share) * in_highway))
        at += leg.km
    if not cond.exact_starts and sum(x for _, x in extras) <= sum(included):
        return  # the rating already covers this trip's warm-up
    for leg, x in zip(out.legs, included):
        if x > 0:
            leg.fuel = max(0.0, leg.fuel - x)
    for span, extra in extras:
        out.warmup_fuel += extra
        budget = min(sum(ov for _, ov in span), 12.0)   # burned over the first few km of fuel-burning road
        rem = budget
        for leg, ov in span:
            take = min(ov, rem)
            if take > 0:
                leg.fuel += extra * take / budget
                rem -= take
            if rem <= 1e-9:
                break
