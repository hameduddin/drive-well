"""What hills, wind, rain and thin or dense air do to fuel use, worked out from the forces on the vehicle.

The rating (adjusted for speed and traffic) is taken as level road, still and dry air at 20 C and sea level. The extra
force at the wheels then changes the fuel used by:  extra energy / drivetrain efficiency.

- Weight, rolling resistance and drag: medians of EPA's 2025-2026 test vehicles (ref epa-test-cars).
- Efficiency: the same tests. Electric: 71% from the wall plug to the wheels. Gasoline: each extra megajoule at the wheels
  takes about 0.095 L (a 33% marginal efficiency); Atkinson-cycle hybrids use 0.78x that; diesel takes 0.81 times the litres (ref willans-factors).
- Downhill: electric cars recover REGEN of what the same climb would cost into their battery; hybrids offset their own
  fuel use down to zero and bank up to HYBRID_BUFFER_KJ (~1.5 kWh) of excess regen across steps, while other engines
  recover nothing once the car would roll by itself. On real routes in the same four cities this gives 0-2.0% more energy
  for electric cars (NREL's simulation, ref nrel-grade: 0.1-2.8%) and 0-1.5% for gasoline ones (NREL: 0.2-4.1%), so it's
  on the low side there.
- Wind: the part along the road, at the height of a car (WIND_AT_CAR of the forecast's 10 m wind). Side wind also adds
  drag; that isn't modelled.
- Rain: rolling resistance up to 30% higher on a wet road (ref vti-wet-road). Snow isn't modelled.
- Air density from height and temperature (ref jrc-in-use reviews the effect of altitude).
"""

from __future__ import annotations

import math
from bisect import bisect_right
from dataclasses import dataclass
from functools import cached_property
from typing import TYPE_CHECKING

from .units import KM_PER_MI

if TYPE_CHECKING:
    from .model import Conditions, Economy, Run

STEP_KM = 0.25
SMOOTH = 3                 # heights are averaged over this many steps: survey noise isn't hills (chosen against nrel-grade)
MAX_GRADE = 0.12
G, LBF = 9.81, 4.4482216
MPH_PER_KMH = 1 / KM_PER_MI
KWH_PER_MJ = 1 / 3.6 / 0.71
GASOLINE_L_PER_MJ = 0.095
HYBRID_PER_MJ_SCALE = 0.78 # Atkinson-cycle hybrid drivetrain marginal efficiency (~42% vs 33% Otto)
HYBRID_BUFFER_KJ = 1.5 * 3600.0  # ~1.5 kWh usable hybrid traction-battery regen buffer (5.4 MJ)
DIESEL_PER_GASOLINE = 0.0611 / 0.0756
PER_LITRE = {"lpg": 1.3, "e85": 1.35, "cng": 1.0}   # litres needed instead of one of gasoline (energy content)
REGEN = 0.65               # assumption; guides give 60-70%
WIND_AT_CAR = 0.6          # log wind profile over open country, 10 m down to 1 m; assumption
WET_ROLLING, WET_FULL_MM_H = 0.30, 1.0   # reached at this much rain per hour; the link to rain rate is an assumption
# EPA test vehicles, medians: test weight (kg), then A (lbf), B (lbf/mph), C (lbf/mph2)
LOADS = {("car", "fuel"): (1814, 38.2, 0.199, 0.0200), ("car", "electric"): (2381, 36.8, 0.213, 0.0173),
         ("truck", "fuel"): (2268, 36.7, 0.261, 0.0283), ("truck", "electric"): (2722, 41.1, 0.249, 0.0212)}
HEAVY_ROLLING = 0.0065     # typical for truck tyres; assumption
HEAVY_DRAG_AREA = {"semi": 6.0, "box-truck": 5.0}   # m2, typical; assumption
OTHER_HEAVY_DRAG_AREA = 4.5
AIR_KG_M3 = 1.2
MOTO_ROLLING = 0.015       # typical motorcycle / scooter tyre Crr
MOTO_DRAG_AREA = 0.60      # m2, typical upright rider + motorcycle CdA
MOTO_REGEN = 0.50          # electric two-wheelers recover rear-wheel regen (~50%)
BIKE_ROLLING = 0.005       # typical touring/road bicycle tyre Crr
BIKE_DRAG_AREA = 0.40      # m2, upright/hoods touring cyclist CdA
BIKE_EFFICIENCY = 0.24     # human gross muscular efficiency (~1 kcal per kJ of mechanical work)
BIKE_KCAL_PER_MJ = 1000.0 / (4.184 * BIKE_EFFICIENCY)
BIKE_BMR_KCAL_PER_MIN = 1.2  # resting basal metabolic rate (~1 MET, 72 kcal/h) separate from pedaling
BIKE_CLIMB_WATTS = 150.0   # sustainable touring power on climbs (W)
BIKE_MIN_CLIMB_KMH = 5.0
BIKE_MAX_DESCENT_KMH = 32.0


@dataclass(frozen=True)
class Load:
    mass_kg: float
    a: float       # N
    b: float       # N per mph
    c: float       # N per mph2
    per_mj: float  # litres or kWh for one more megajoule at the wheels
    regen: float   # share of that recovered when the wheels push back


def load_for(econ: "Economy", trailer=None, *, delta_mass_kg: float = 0.0, weight_explicit: bool = False) -> Load:
    if econ.kind == "bicycle":
        mass = max(25.0, econ.weight_kg + delta_mass_kg)
        a = BIKE_ROLLING * mass * G
        c = 0.5 * AIR_KG_M3 * BIKE_DRAG_AREA * (KM_PER_MI / 3.6) ** 2
        if trailer:
            a, mass = a * (1 + trailer.weight_kg / mass), mass + trailer.weight_kg
        return Load(mass, a, 0.0, c, BIKE_KCAL_PER_MJ, 0.0)
    if econ.kind == "electric":
        per_mj, regen = KWH_PER_MJ, (MOTO_REGEN if econ.two_wheeler else REGEN)
    else:
        per_mj = GASOLINE_L_PER_MJ * (DIESEL_PER_GASOLINE if econ.fuel == "diesel" else PER_LITRE.get(econ.fuel, 1.0))
        if econ.hybrid:
            per_mj *= HYBRID_PER_MJ_SCALE
        regen = REGEN if econ.hybrid else 0.0
    if econ.two_wheeler:
        # Curb weight + 75 kg reference rider; exposed rider CdA dominates highway drag
        mass = max(60.0, econ.weight_kg + 75.0)
        area = econ.cda_m2 or MOTO_DRAG_AREA
        a, b, c = MOTO_ROLLING * mass * G, 0.0, 0.5 * AIR_KG_M3 * area * (KM_PER_MI / 3.6) ** 2
    elif econ.heavy:
        mass = econ.weight_kg
        area = HEAVY_DRAG_AREA.get(econ.vehicle_class, OTHER_HEAVY_DRAG_AREA)
        a, b, c = HEAVY_ROLLING * mass * G, 0.0, 0.5 * AIR_KG_M3 * area * (KM_PER_MI / 3.6) ** 2
    else:
        size = "car" if econ.vehicle_class == "car" else "truck"
        mass, a, b, c = LOADS[(size, econ.kind)]
        a, b, c = a * LBF, b * LBF, c * LBF
        if weight_explicit or econ.vehicle_class not in ("car", "suv", "pickup", "van"):
            a, mass = a * econ.weight_kg / mass, econ.weight_kg
    if delta_mass_kg:
        new_mass = max(mass * 0.5, mass + delta_mass_kg)
        a, mass = a * new_mass / mass, new_mass
    if trailer:
        a, mass = a * (1 + trailer.weight_kg / mass), mass + trailer.weight_kg
    return Load(mass, a, b, c, per_mj, regen)


@dataclass
class Path:
    """The road every STEP_KM: grade, height and compass direction of travel."""
    km: list[float]
    grade: list[float]
    height: list[float]
    heading: list[float]   # radians from north

    @cached_property
    def pressure(self) -> list[float]:
        """Air pressure relative to sea level, for each step."""
        return [air_ratio(h, None) for h in self.height]

    @cached_property
    def direction(self) -> list[tuple[float, float]]:
        return [(math.cos(h), math.sin(h)) for h in self.heading]

    @property
    def climb_m(self) -> float:
        return sum(max(0.0, g) * (b - a) * 1000 for g, a, b in zip(self.grade, self.km, self.km[1:]))

    @property
    def drop_m(self) -> float:
        return sum(max(0.0, -g) * (b - a) * 1000 for g, a, b in zip(self.grade, self.km, self.km[1:]))


def build_path(geometry: list[list[float]], cum_km: list[float], total_km: float,
               heights: list[tuple[float, float]] | None, structures: list[tuple[float, float]] = ()) -> Path:
    """`cum_km` runs along the geometry, `heights` along the same line; both are scaled to total_km."""
    n = max(1, round(total_km / STEP_KM))
    kms = [total_km * i / n for i in range(n + 1)]
    scale = total_km / cum_km[-1] if cum_km[-1] else 1.0
    along = [k * scale for k in cum_km]
    heading, i = [], 0
    for k in kms:
        while i < len(along) - 2 and along[i + 1] <= k:
            i += 1
        (x1, y1), (x2, y2) = geometry[i], geometry[min(i + 1, len(geometry) - 1)]
        heading.append(math.atan2((x2 - x1) * math.cos(math.radians(y1)), y2 - y1))
    if not heights:
        return Path(kms, [0.0] * n, [0.0] * (n + 1), heading)
    stretch = total_km / heights[-1][0] if heights[-1][0] else 1.0
    at, metres = [k * stretch for k, _ in heights], [h for _, h in heights]
    raw = [_interpolate(at, metres, k) for k in kms]
    for lo, hi in structures:     # over a bridge or through a tunnel the road runs straight between its ends
        a, b = max(0, math.floor(lo / STEP_KM) - 1), min(n, math.ceil(hi / STEP_KM) + 1)
        for j in range(a + 1, b):
            raw[j] = raw[a] + (raw[b] - raw[a]) * (j - a) / (b - a)
    half = SMOOTH // 2
    smooth = [sum(raw[max(0, j - half):j + half + 1]) / len(raw[max(0, j - half):j + half + 1]) for j in range(n + 1)]
    step_m = total_km / n * 1000
    grade = [min(max((b - a) / step_m, -MAX_GRADE), MAX_GRADE) for a, b in zip(smooth, smooth[1:])]
    return Path(kms, grade, smooth, heading)


def _interpolate(xs: list[float], ys: list[float], x: float) -> float:
    i = min(max(bisect_right(xs, x), 1), len(xs) - 1)
    x0, x1 = xs[i - 1], xs[i]
    return ys[i - 1] + (ys[i] - ys[i - 1]) * (min(max((x - x0) / (x1 - x0), 0.0), 1.0) if x1 > x0 else 0.0)


def air_ratio(height_m: float, temp_c: float | None) -> float:
    """Air density relative to 20 C at sea level."""
    pressure = (1 - 2.25577e-5 * min(max(height_m, -400.0), 9000.0)) ** 5.2559
    return pressure * (293.15 / (273.15 + temp_c) if temp_c is not None else 1.0)


CAUSES = ("hills", "wind", "rain", "air")


def _bike_step_kmh(base_kmh: float, grade: float, mass_kg: float, air_kg_m3: float) -> float:
    """Realistic cycling pace on a grade: ~150 W sustainable climbing power, modest safe descent speed."""
    if grade > 0.005:
        fg = mass_kg * G * (BIKE_ROLLING + grade)
        ka = 0.5 * air_kg_m3 * BIKE_DRAG_AREA
        v = min(base_kmh / 3.6, BIKE_CLIMB_WATTS / max(fg, 1.0))
        for _ in range(4):
            f = (fg + ka * v * v) * v - BIKE_CLIMB_WATTS
            df = fg + 3.0 * ka * v * v
            if df <= 0:
                break
            v = max(0.5, v - f / df)
        return min(max(v * 3.6, BIKE_MIN_CLIMB_KMH), base_kmh)
    if grade < -0.02:
        boost = 1.0 + min(0.4, (-grade - 0.02) * 5.0)
        return min(BIKE_MAX_DESCENT_KMH, base_kmh * boost)
    return base_kmh


def apply(run: "Run", econ: "Economy", cond: "Conditions") -> None:
    """Change each leg's fuel for hills, wind, rain and air density; run.extra holds the total for each cause."""
    path = cond.path
    bicycle = econ.kind == "bicycle"
    base_load = load_for(econ, cond.trailer, weight_explicit=cond.weight_explicit)
    is_hybrid = econ.kind == "fuel" and econ.hybrid
    old_starts = [l.start_h for l in run.legs] if bicycle else []
    old_hours = [l.hours for l in run.legs] if bicycle else []
    run.extra = dict.fromkeys(CAUSES, 0.0)
    k = base_load.per_mj / 1000.0
    hyb_soc = [0.0, 0.0, 0.0, 0.0]
    hyb_stage_extra = [0.0, 0.0, 0.0, 0.0]
    hyb_base_total = 0.0
    km = 0.0
    for leg_idx, leg in enumerate(run.legs):
        end = km + leg.km
        if leg.km > 0 and not leg.segment.ferry:
            delta_kg = cond.delta_mass_kg(leg_idx, bicycle=bicycle)
            load = load_for(econ, cond.trailer, delta_mass_kg=delta_kg, weight_explicit=cond.weight_explicit) if delta_kg else base_load
            flat = leg.fuel / leg.km                        # litres, kWh, or kcal per km, level road and still air
            if is_hybrid:
                hyb_base_total += leg.fuel
            mph = leg.kmh * MPH_PER_KMH
            sky = cond.weather.sky(km, leg.start_h) if cond.weather else None
            i = min(int(km / path.km[-1] * len(path.grade)), len(path.grade) - 1)
            at, last_step = km, len(path.grade) - 1
            gravity = load.mass_kg * G
            warm = 293.15 / (273.15 + leg.temp_c) if leg.temp_c is not None else 1.0
            north, east = (sky.from_north_ms, sky.from_east_ms) if sky else (0.0, 0.0)
            if bicycle:
                # Compute bicycle pedaling work directly at actual step speed plus resting BMR separate from pedaling,
                # so coasting descents burn only BMR and climbs evaluate aero drag at climbing speed.
                wet = (load.a * WET_ROLLING * min(sky.rain_mm / WET_FULL_MM_H, 1.0)
                       if sky and (leg.temp_c is None or leg.temp_c > 0.5) else 0.0)
                base_f = load.a + load.c * mph * mph
                hills = wind_sum = rain = air_sum = leg_kcal = leg_hours = 0.0
                while at < end - 1e-9:
                    stop = end if i >= last_step else min(end, path.km[i + 1])
                    part = stop - at
                    if part > 0:
                        step_kmh = _bike_step_kmh(leg.kmh, path.grade[i], load.mass_kg, AIR_KG_M3 * path.pressure[i] * warm)
                        step_mph = step_kmh * MPH_PER_KMH
                        step_hours = part / step_kmh
                        leg_hours += step_hours
                        step_bmr = BIKE_BMR_KCAL_PER_MIN * step_hours * 60.0
                        flat_bmr = BIKE_BMR_KCAL_PER_MIN * (part / leg.kmh) * 60.0
                        base_kcal = base_f * k * part + flat_bmr
                        drag_step = load.c * step_mph * step_mph
                        f1 = load.a + drag_step + gravity * path.grade[i]
                        e1 = max(0.0, f1) * k * part + step_bmr
                        wind_mph = 0.0
                        if sky:
                            cos, sin = path.direction[i]
                            wind_mph = (north * cos + east * sin) * WIND_AT_CAR * 3.6 * MPH_PER_KMH
                        rel_mph = step_mph + wind_mph
                        drag_wind = load.c * rel_mph * abs(rel_mph)
                        f2 = f1 + (drag_wind - drag_step)
                        e2 = max(0.0, f2) * k * part + step_bmr
                        f3 = f2 + wet
                        e3 = max(0.0, f3) * k * part + step_bmr
                        f4 = f3 + (drag_wind * (path.pressure[i] * warm - 1.0) if path.height else 0.0)
                        e4 = max(0.0, f4) * k * part + step_bmr
                        hills += e1 - base_kcal
                        wind_sum += e2 - e1
                        rain += e3 - e2
                        air_sum += e4 - e3
                        leg_kcal += e4
                    at = stop
                    i = min(i + 1, last_step)
                for cause, change in zip(CAUSES, (hills, wind_sum, rain, air_sum)):
                    run.extra[cause] += change
                leg.fuel = leg_kcal
                if leg_hours > 0:
                    leg.hours = leg_hours
                    leg.kmh = leg.km / leg_hours
            else:
                base = load.a + load.b * mph + load.c * mph * mph
                fit = min(1.0, 0.95 * flat / (base / 1000 * load.per_mj))   # a car more efficient than the typical one
                a, c = load.a * fit, load.c * fit
                base *= fit
                wet = 0.0
                if sky and (leg.temp_c is None or leg.temp_c > 0.5):
                    wet = a * WET_ROLLING * min(sky.rain_mm / WET_FULL_MM_H, 1.0)
                # The fuel for a force at the wheels is linear in it; below zero the wheels push back, and only `regen` of it is recovered.
                # Hybrids offset own fuel to 0 and bank excess regen in a bounded ~1.5 kWh battery buffer; other fuel cars clamp at >= 0.
                push = load.regen
                floor = base - flat / k if econ.kind != "electric" else -math.inf
                square = mph * mph
                if is_hybrid:
                    acc = [0.0, 0.0, 0.0, 0.0]
                    while at < end - 1e-9:
                        stop = end if i >= last_step else min(end, path.km[i + 1])
                        part = stop - at
                        if part > 0:
                            speed = mph
                            if sky:
                                cos, sin = path.direction[i]
                                speed += (north * cos + east * sin) * WIND_AT_CAR * 3.6 * MPH_PER_KMH
                            drag = c * speed * abs(speed)
                            f1 = base + gravity * path.grade[i]
                            f2 = f1 + drag - c * square
                            f3 = f2 + wet
                            f4 = f3 + (drag * (path.pressure[i] * warm - 1) if path.height else 0.0)
                            for j, f in enumerate((f1, f2, f3, f4)):
                                if f > 0:
                                    use = min(hyb_soc[j], f * part)
                                    hyb_soc[j] -= use
                                    acc[j] += (f - base) * part - use
                                else:
                                    step_zero = max(floor, push * f)
                                    extra = max(0.0, (step_zero - push * f) * part)
                                    stored = min(HYBRID_BUFFER_KJ - hyb_soc[j], extra)
                                    hyb_soc[j] += stored
                                    acc[j] += (step_zero - base) * part
                        at = stop
                        i = min(i + 1, last_step)
                    for j in range(4):
                        hyb_stage_extra[j] += acc[j] * k
                    changes = [acc[0] * k, (acc[1] - acc[0]) * k, (acc[2] - acc[1]) * k, (acc[3] - acc[2]) * k]
                else:
                    hills = wind_sum = rain = air_sum = 0.0
                    while at < end - 1e-9:
                        stop = end if i >= last_step else min(end, path.km[i + 1])
                        part = stop - at
                        if part > 0:
                            speed = mph
                            if sky:
                                cos, sin = path.direction[i]
                                speed += (north * cos + east * sin) * WIND_AT_CAR * 3.6 * MPH_PER_KMH
                            drag = c * speed * abs(speed)
                            f1 = base + gravity * path.grade[i]
                            f2 = f1 + drag - c * square
                            f3 = f2 + wet
                            f4 = f3 + (drag * (path.pressure[i] * warm - 1) if path.height else 0.0)
                            u1 = f1 if f1 > 0 else max(floor, push * f1)
                            u2 = f2 if f2 > 0 else max(floor, push * f2)
                            u3 = f3 if f3 > 0 else max(floor, push * f3)
                            u4 = f4 if f4 > 0 else max(floor, push * f4)
                            hills += (u1 - base) * part
                            wind_sum += (u2 - u1) * part
                            rain += (u3 - u2) * part
                            air_sum += (u4 - u3) * part
                        at = stop
                        i = min(i + 1, last_step)
                    changes = [x * k for x in (hills, wind_sum, rain, air_sum)]
                for cause, change in zip(CAUSES, changes):
                    run.extra[cause] += change
                    leg.fuel += change
                if econ.kind != "electric" and leg.fuel < 0:
                    leg.fuel = 0.0
        km = end
    if is_hybrid and any(s > 0.0 for s in hyb_soc):
        # Credit remaining hybrid battery buffer stored on final descent (SoC-neutral round-trip benefit, never < 0 fuel).
        credits = [min(hyb_soc[j] * k, max(0.0, hyb_base_total + hyb_stage_extra[j])) for j in range(4)]
        credit_deltas = [credits[0], credits[1] - credits[0], credits[2] - credits[1], credits[3] - credits[2]]
        for cause, delta in zip(CAUSES, credit_deltas):
            run.extra[cause] -= delta
        rem = credits[3]
        for leg in reversed(run.legs):
            if rem <= 0.0:
                break
            if not leg.segment.ferry and leg.fuel > 0.0:
                take = min(leg.fuel, rem)
                leg.fuel -= take
                rem -= take
    if bicycle and run.legs:
        elapsed = old_starts[0]
        for idx, leg in enumerate(run.legs):
            if idx > 0:
                elapsed += max(0.0, old_starts[idx] - (old_starts[idx - 1] + old_hours[idx - 1]))
            leg.start_h = elapsed
            elapsed += leg.hours

