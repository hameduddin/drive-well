"""Commuting and recurring trip cost projections (weekly, monthly, annual, or specific calendar dates).

Reuses the already-routed trip geometry, elevation path, vehicle model, and regional prices so
projecting a schedule never makes extra OSM routing or geocoding calls. Incorporates:
- Outbound and return departure times (driving both hourly traffic and morning/evening weather/cold starts)
- Weekday vs. weekend split (with intelligent minimum weekend trips when schedule exceeds weekdays)
- Optional 12-month 5-year ERA5 seasonal weather (default on, toggleable off)
- Exact forecast / archive / seasonal weather for specific calendar dates
- Opt-in summer fuel/energy price adjustment (off by default; hemispheric May-Sep or Nov-Mar)
- Per-commute-day EV/PHEV charging vs. ICE fill-up cadence
"""

from __future__ import annotations

import calendar
import math
import re
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta, timezone
from typing import Any

from . import emissions, http, load as vload, refuel, resistance, temperature, weather
from .model import Conditions, Run, by_the_hour, run as run_model, run_plug_in
from .routing.base import Segment
from .trouble import fault

MODES = ("weekly", "monthly", "annual", "dates")
DEFAULT_DEPART_TIME = "08:00"
DEFAULT_WORKDAY_HOURS = 9.0
DEFAULT_WEEKS_PER_YEAR = 52
COOL_H = 4.0
MAX_DATES = 400
SUMMER_NORTH = frozenset((5, 6, 7, 8, 9))     # May-Sep (US EIA summer-grade season)
SUMMER_SOUTH = frozenset((11, 12, 1, 2, 3))   # Nov-Mar (Southern Hemisphere summer)
MONTH_NAMES = ("", "Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
_WEEKDAY_MAP = {
    "mon": 0, "monday": 0, "mo": 0,
    "tue": 1, "tues": 1, "tuesday": 1, "tu": 1,
    "wed": 2, "wednesday": 2, "we": 2,
    "thu": 3, "thur": 3, "thurs": 3, "thursday": 3, "th": 3,
    "fri": 4, "friday": 4, "fr": 4,
    "sat": 5, "saturday": 5, "sa": 5,
    "sun": 6, "sunday": 6, "su": 6,
}
_PERIOD_LIMITS = {
    # (standard_weekdays_in_period, standard_weekend_days_in_period, hard_max_trips)
    "weekly": (5, 2, 21),
    "monthly": (22, 9, 93),
    "annual": (261, 104, 1098),
}


def parse_hhmm(text: str, field: str = "commute_depart") -> tuple[int, int]:
    """Parse 'HH:MM' or 'H:MM' (24-hour clock) -> (hour, minute)."""
    s = str(text).strip()
    m = re.fullmatch(r"(\d{1,2}):(\d{2})", s)
    if not m:
        raise fault(ValueError(f"can't read time '{text}' (use HH:MM, e.g. 08:00 or 17:30)"), field=field)
    hh, mm = int(m.group(1)), int(m.group(2))
    if not (0 <= hh <= 23 and 0 <= mm <= 59):
        raise fault(ValueError(f"time '{text}' must be between 00:00 and 23:59"), field=field)
    return hh, mm


def format_hhmm(hh: int, mm: int) -> str:
    return f"{hh:02d}:{mm:02d}"


def default_return_time(depart_hhmm: str, workday_hours: float = DEFAULT_WORKDAY_HOURS) -> str:
    hh, mm = parse_hhmm(depart_hhmm)
    total_min = (hh * 60 + mm + int(round(workday_hours * 60))) % (24 * 60)
    return format_hhmm(total_min // 60, total_min % 60)


def parse_schedule(text: str) -> tuple[str, int]:
    """Parse '5/week', '20/month', '240/year' -> (mode, trips)."""
    s = str(text).strip().lower().replace(" ", "")
    m = re.fullmatch(r"(\d+)(?:/|per)?(w|wk|week|weeks|weekly|m|mo|mon|month|months|monthly|y|yr|year|years|annual|annually)", s)
    if not m:
        raise fault(ValueError(f"can't read commute schedule '{text}' (use e.g. 5/week, 20/month, or 240/year)"), field="commute")
    trips = int(m.group(1))
    unit = m.group(2)
    mode = "weekly" if unit.startswith("w") else ("monthly" if unit.startswith("m") else "annual")
    if trips < 1:
        raise fault(ValueError("commute trips must be at least 1"), field="commute")
    _, _, hard_max = _PERIOD_LIMITS[mode]
    if trips > hard_max:
        raise fault(ValueError(f"commute trips for {mode} must be at most {hard_max}"), field="commute")
    return mode, trips


def weekend_bounds(mode: str, trips: int) -> tuple[int, int]:
    """Intelligent (min_weekends, max_weekends) for a weekly/monthly/annual commute count.

    When `trips` fits within 1 trip/day (<= 7/wk, <= 31/mo, <= 365/yr) and exceeds the
    weekday count (5, 22, 261), at least `trips - weekdays` trips must fall on weekends.
    """
    if mode not in _PERIOD_LIMITS:
        return 0, 0
    wkdays, wkend_days, _ = _PERIOD_LIMITS[mode]
    daily_cap = wkdays + wkend_days
    min_we = max(0, trips - wkdays) if trips <= daily_cap else 0
    max_we = min(trips, wkend_days) if trips <= daily_cap else trips
    return min_we, max_we


def _parse_iso_date(s: str, field: str) -> date:
    try:
        return date.fromisoformat(s.strip())
    except ValueError:
        raise fault(ValueError(f"can't read date '{s}' (use YYYY-MM-DD)"), field=field) from None


def _expand_date_token(tok: str, field: str) -> list[date]:
    tok = tok.strip()
    if not tok:
        return []
    day_filter: set[int] | None = None
    if ":" in tok:
        tok, flt = tok.split(":", 1)
        flt = flt.strip().lower()
        if flt in ("weekdays", "weekday", "wd"):
            day_filter = {0, 1, 2, 3, 4}
        elif flt in ("weekends", "weekend", "we"):
            day_filter = {5, 6}
        else:
            day_filter = set()
            for part in re.split(r"[,+/\s]+", flt):
                if not part:
                    continue
                if part not in _WEEKDAY_MAP:
                    raise fault(ValueError(f"unknown weekday '{part}' in '{tok}:{flt}' (use mon..sun, weekdays, or weekends)"), field=field)
                day_filter.add(_WEEKDAY_MAP[part])
            if not day_filter:
                raise fault(ValueError(f"empty weekday filter in '{tok}:{flt}'"), field=field)
    if ".." in tok:
        a_s, b_s = tok.split("..", 1)
        a, b = _parse_iso_date(a_s, field), _parse_iso_date(b_s, field)
        if b < a:
            raise fault(ValueError(f"date range '{tok}' ends before it starts"), field=field)
        span = (b - a).days + 1
        if span > 732:
            raise fault(ValueError(f"date range '{tok}' is too long (at most 2 years)"), field=field)
        days = [a + timedelta(days=i) for i in range(span)]
    else:
        days = [_parse_iso_date(tok, field)]
    if day_filter is not None:
        days = [d for d in days if d.weekday() in day_filter]
    return days


def parse_dates(spec: str, exclude: str = "") -> tuple[date, ...]:
    """Parse specific calendar dates, ranges, and weekday filters:
    e.g. '2026-12-16,2026-12-18' or '2026-01-05..2026-01-30:mon,wed,fri'.
    """
    chosen: set[date] = set()
    # Split on semicolons or commas that precede a YYYY-MM-DD token (preserving commas inside :mon,wed,fri)
    tokens = re.split(r"\s*;\s*|,\s*(?=\d{4}-\d{2}-\d{2})", spec.strip())
    for tok in tokens:
        for d in _expand_date_token(tok, "commute_dates"):
            chosen.add(d)
    if exclude and exclude.strip():
        ex_tokens = re.split(r"\s*;\s*|,\s*(?=\d{4}-\d{2}-\d{2})", exclude.strip())
        for tok in ex_tokens:
            for d in _expand_date_token(tok, "commute_exclude"):
                chosen.discard(d)
    ordered = tuple(sorted(chosen))
    if not ordered:
        raise fault(ValueError("give at least one calendar date for commuting"), field="commute_dates")
    if len(ordered) > MAX_DATES:
        raise fault(ValueError(f"at most {MAX_DATES} specific commute dates can be evaluated at once (got {len(ordered)})"), field="commute_dates")
    return ordered


def parse_month(text: str) -> tuple[int, int]:
    s = str(text).strip()
    m = re.fullmatch(r"(\d{4})-(\d{2})", s)
    if not m or not 1 <= int(m.group(2)) <= 12:
        raise fault(ValueError(f"can't read month '{text}' (use YYYY-MM, e.g. 2026-01)"), field="commute_month")
    return int(m.group(1)), int(m.group(2))


@dataclass(frozen=True)
class CommuteSpec:
    mode: str                                       # "weekly", "monthly", "annual", "dates"
    trips: int | None = None                        # trips per week/month/year
    weekends: int | None = None                     # None = auto minimum; int = explicit weekend count
    depart_time: str = DEFAULT_DEPART_TIME          # outbound HH:MM
    return_time: str | None = None                  # return HH:MM (None = depart + 9h when round_trip)
    round_trip: bool = True
    seasonal: bool = True
    weeks_per_year: int = DEFAULT_WEEKS_PER_YEAR
    month: str | None = None                        # optional YYYY-MM anchor for monthly mode
    dates: tuple[date, ...] = ()
    dates_expr: str = ""
    exclude_expr: str = ""
    summer_price_adjust: float = 0.0                # opt-in % applied during summer months

    def __post_init__(self) -> None:
        if self.mode not in MODES:
            raise fault(ValueError(f"commute mode must be one of {', '.join(MODES)}"), field="commute")
        parse_hhmm(self.depart_time, "commute_depart")
        if self.return_time is not None:
            parse_hhmm(self.return_time, "return_depart")
        if not 1 <= self.weeks_per_year <= 52:
            raise fault(ValueError("working weeks per year must be between 1 and 52"), field="commute_weeks")
        if not -50.0 <= self.summer_price_adjust <= 100.0:
            raise fault(ValueError("summer price adjustment must be between -50% and +100%"), field="summer_price_adjust")
        if self.month is not None:
            parse_month(self.month)
        if self.mode == "dates":
            if not self.dates:
                raise fault(ValueError("give at least one calendar date"), field="commute_dates")
        else:
            if self.trips is None or self.trips < 1:
                raise fault(ValueError("commute trips must be at least 1"), field="commute")
            _, _, hard_max = _PERIOD_LIMITS[self.mode]
            if self.trips > hard_max:
                raise fault(ValueError(f"commute trips for {self.mode} must be at most {hard_max}"), field="commute")
            min_we, max_we = weekend_bounds(self.mode, self.trips)
            if self.weekends is not None:
                if self.weekends < 0 or self.weekends > self.trips:
                    raise fault(ValueError(f"weekend trips must be between 0 and {self.trips}"), field="commute_weekends")
                if self.weekends < min_we:
                    unit_word = {"weekly": "week", "monthly": "month", "annual": "year"}.get(self.mode, self.mode)
                    raise fault(ValueError(f"{self.trips} trips/{unit_word} requires at least {min_we} weekend trip{'s' if min_we != 1 else ''}"), field="commute_weekends")
                if self.weekends > max_we:
                    raise fault(ValueError(f"weekend trips for {self.mode} ({self.trips} trips) can be at most {max_we}"), field="commute_weekends")

    @property
    def effective_weekends(self) -> int:
        if self.mode == "dates":
            return sum(1 for d in self.dates if d.weekday() >= 5)
        min_we, _ = weekend_bounds(self.mode, self.trips or 0)
        return min_we if self.weekends is None else self.weekends

    @property
    def effective_weekdays(self) -> int:
        if self.mode == "dates":
            return sum(1 for d in self.dates if d.weekday() < 5)
        return (self.trips or 0) - self.effective_weekends

    @property
    def effective_return_time(self) -> str | None:
        if not self.round_trip:
            return None
        return self.return_time or default_return_time(self.depart_time)


def _reverse_segments(segs: list[Segment], leg_offset: int) -> list[Segment]:
    """Mirror outbound segments into a return leg without calling the router."""
    max_leg = max((s.leg for s in segs), default=0)
    out: list[Segment] = []
    for s in reversed(segs):
        out.append(replace(s, leg=leg_offset + (max_leg - s.leg)))
    return out


def _mirror_path(path: resistance.Path | None, base_round_trip: bool, want_round_trip: bool) -> resistance.Path | None:
    """Adapt an existing elevation Path when toggling between one-way and round-trip."""
    if path is None or base_round_trip == want_round_trip:
        return path
    if want_round_trip and not base_round_trip:
        total = path.km[-1]
        n = len(path.grade)
        km = list(path.km) + [total + (total - k) for k in reversed(path.km[:-1])]
        grade = list(path.grade) + [-g for g in reversed(path.grade)]
        height = list(path.height) + list(reversed(path.height[:-1]))
        heading = list(path.heading) + [((h + math.pi) % (2 * math.pi) - math.pi) for h in reversed(path.heading[:-1])]
        return resistance.Path(km, grade, height, heading)
    # Slice first half (outbound) of a round-trip path
    half = len(path.grade) // 2
    if half < 1:
        return path
    return resistance.Path(path.km[:half + 1], path.grade[:half], path.height[:half + 1], path.heading[:half + 1])


def _adapt_segments(segments: list[Segment], base_round_trip: bool, want_round_trip: bool) -> tuple[list[Segment], float | None]:
    """Return (segments_for_commute, turnaround_km_or_None)."""
    if base_round_trip == want_round_trip:
        if not want_round_trip:
            return segments, None
        total_km = sum(s.length_km for s in segments)
        return segments, total_km / 2.0
    if want_round_trip and not base_round_trip:
        out_km = sum(s.length_km for s in segments)
        leg_offset = max((s.leg for s in segments), default=0) + 1
        return [*segments, *_reverse_segments(segments, leg_offset)], out_km
    # Slice outbound half from a round-trip segment list
    half_km = sum(s.length_km for s in segments) / 2.0
    out: list[Segment] = []
    acc = 0.0
    for s in segments:
        if acc >= half_km - 1e-6:
            break
        if acc + s.length_km > half_km + 1e-6:
            out.append(s.scaled((half_km - acc) / s.length_km))
            break
        out.append(s)
        acc += s.length_km
    return out or segments, None


def _adapt_pace(pace: tuple[float, ...], base_round_trip: bool, want_round_trip: bool) -> tuple[float, ...]:
    if not pace or base_round_trip == want_round_trip:
        return pace
    if want_round_trip and not base_round_trip:
        return (*pace, *reversed(pace))
    half = max(1, len(pace) // 2)
    return pace[:half]


def _turnaround_gap_hours(depart_hhmm: str, return_hhmm: str, outbound_hours: float) -> float:
    dh, dm = parse_hhmm(depart_hhmm)
    rh, rm = parse_hhmm(return_hhmm)
    depart_h = dh + dm / 60.0
    return_h = rh + rm / 60.0
    arrive_h = depart_h + outbound_hours
    gap = (return_h - arrive_h) % 24.0
    return max(0.0, gap)


def _representative_day(year: int, month: int, *, weekend: bool) -> date:
    """Pick a mid-month Wednesday (weekday) or Saturday (weekend)."""
    target_wd = 5 if weekend else 2
    d = date(year, month, 15)
    delta = (target_wd - d.weekday()) % 7
    cand = d + timedelta(days=delta)
    if cand.month != month:
        cand = d - timedelta(days=(d.weekday() - target_wd) % 7)
    return cand


_SOUTH_COUNTRIES = frozenset({"AU", "NZ", "ZA", "AR", "CL", "BR", "UY", "PY", "BO", "PE", "NA", "BW", "ZW", "MZ", "MG"})


def _summer_months(places: list, country: str | None = None) -> frozenset[int]:
    if places and getattr(places[0], "lat", 0.0) < 0:
        return SUMMER_SOUTH
    if not places and (country or "").upper() in _SOUTH_COUNTRIES:
        return SUMMER_SOUTH
    return SUMMER_NORTH


def _summer_label(summer_set: frozenset[int]) -> str:
    return "Nov-Mar" if 11 in summer_set else "May-Sep"


def _run_one_trip(
    segments: list[Segment],
    econ,
    cond: Conditions,
    req,
    unit_price: dict[tuple, float],
    per_kwh: float,
    priced: dict[tuple, Any],
    need,
    price_mult: float,
    tank_eff_base: float,
    start_fuel_val: float,
    reserve_val: float,
    public_kwh_price: float | None,
) -> dict[str, float]:
    """Run one commute trip (outbound or outbound+return) and return energy, cost, CO2, time, and charging metrics."""
    plug = econ.plug
    if plug:
        temp0 = cond.temperature(0.0, 0.0)
        charge_kwh = plug.tank * (req.battery_health or 1.0) * req.start_charge * (temperature.battery_share(temp0) if temp0 is not None else 1.0)
        r = run_plug_in(segments, econ, cond, charge_kwh) if charge_kwh > 0 else run_model(segments, econ, cond)
    else:
        r = run_model(segments, econ, cond)

    energy_cost = 0.0
    exhaust_co2 = 0.0
    total_co2 = 0.0
    electric = econ.kind == "electric"
    for leg in r.legs:
        key = (leg.segment.country, leg.segment.region)
        up = unit_price.get(key, 0.0) * price_mult
        energy_cost += leg.fuel * up + leg.kwh * per_kwh * price_mult
        if electric:
            g = emissions.grid(key[0], key[1], req.grid_co2).g_per_kwh / 1000.0
            total_co2 += leg.fuel * g
        else:
            p = priced.get(key)
            ex, wtw = emissions.fuel_factors(need.kind, p.grade if p else None)
            exhaust_co2 += leg.fuel * ex
            total_co2 += leg.fuel * wtw
            if leg.kwh > 0:
                g = emissions.grid(key[0], key[1], req.grid_co2).g_per_kwh / 1000.0
                total_co2 += leg.kwh * g

    # Per-day EV public charging premium: only if one commute exceeds usable daily battery (minus reserve)
    charging_premium = 0.0
    needs_public_charge = False
    if electric and r.fuel > 0:
        temps = [(l.temp_c, l.km) for l in r.legs if l.temp_c is not None]
        cold = temperature.battery_share(sum(t * k for t, k in temps) / sum(k for _, k in temps)) if temps else 1.0
        usable = max(1.0, tank_eff_base * cold)
        avail = max(0.0, min(usable, start_fuel_val) - reserve_val)
        prof = refuel.Profile.from_run(r)
        if prof.need(0.0, prof.total_km) > avail:
            needs_public_charge = True
            excess_kwh = max(0.0, r.fuel - avail)
            avg_home = (energy_cost / r.fuel) if r.fuel > 0 else 0.0
            pub = (public_kwh_price * price_mult) if public_kwh_price is not None else avg_home
            charging_premium = excess_kwh * max(0.0, pub - avg_home)

    mean_temp = None
    tleggs = [(l.temp_c, l.km) for l in r.legs if l.temp_c is not None and l.km > 0]
    if tleggs:
        mean_temp = sum(t * k for t, k in tleggs) / sum(k for _, k in tleggs)

    return {
        "km": r.km,
        "fuel": r.fuel,
        "kwh": r.kwh,
        "hours": r.hours,
        "energy_cost": energy_cost + charging_premium,
        "charging_premium": charging_premium,
        "needs_public_charge": 1.0 if needs_public_charge else 0.0,
        "exhaust_co2_kg": exhaust_co2,
        "total_co2_kg": total_co2,
        "temp_c": mean_temp,
    }


def estimate_commute(basis, spec: CommuteSpec, refs: set, *, today: date | None = None) -> dict[str, Any]:
    """Compute commuting cost projection from an already-planned `factors.Basis`."""
    today = today or date.today()
    req, econ, disp = basis.req, basis.econ, basis.disp
    bicycle = econ.kind == "bicycle"
    electric = econ.kind == "electric"

    base_rt = bool(req.round_trip)
    want_rt = bool(spec.round_trip)
    segs, turn_km = _adapt_segments(basis.segments, base_rt, want_rt)
    segs = by_the_hour(segs)
    path = _mirror_path(basis.cond.path, base_rt, want_rt)
    pace = _adapt_pace(basis.cond.pace, base_rt, want_rt)

    dh, dm = parse_hhmm(spec.depart_time)
    ret_str = spec.effective_return_time
    # Estimate outbound driving duration once to determine exact turnaround pause for return_time
    out_segs = _adapt_segments(basis.segments, base_rt, False)[0] if want_rt else segs
    out_pace = _adapt_pace(basis.cond.pace, base_rt, False) if want_rt else pace
    probe_cond = replace(basis.cond, depart=datetime(today.year, today.month, today.day, dh, dm),
                         weather=None, path=None, pauses=(), pace=out_pace, temp_model=False, temp_c=None)
    out_hours = run_model(out_segs, econ, probe_cond).hours if want_rt else 0.0
    gap_h = _turnaround_gap_hours(spec.depart_time, ret_str, out_hours) if (want_rt and ret_str) else 0.0
    pauses = ((turn_km, gap_h),) if (want_rt and turn_km is not None and gap_h > 0) else ()

    # Cold starts per commute trip: outbound start + return start if parked >= COOL_H (unless user forced --cold-starts)
    if req.cold_starts == 0:
        starts_km: tuple[float, ...] = ()
    elif req.cold_starts == 1:
        starts_km = (0.0,)
    elif want_rt and turn_km is not None and gap_h >= COOL_H:
        starts_km = (0.0, turn_km)
    else:
        starts_km = (0.0,)

    # Per-trip extras (tolls, ferry fares, ferry CO2, road user charges), scaled if round_trip differs from base
    rt_scale = 1.0 if base_rt == want_rt else (2.0 if want_rt else 0.5)
    extras_per_trip = sum(float(x.get("amount", 0.0)) for x in basis.extras) * rt_scale
    road_per_trip = float(basis.road_total) * rt_scale
    ferry_co2_per_trip = float(basis.ferry_co2_kg) * rt_scale

    # Usable tank / battery for per-day EV charging check and ICE fill-up cadence
    from . import economy as economies, prices as mod_prices, volume as mod_volume
    tank_raw = req.tank or economies.default_tank(econ)
    tank_eff_base = tank_raw * (req.battery_health or 1.0) if electric else tank_raw
    start_amt = req.start_fuel or mod_volume.Amount(share=1.0, to_level=True, text="full")
    reserve_amt = req.reserve or mod_volume.Amount(share=1 / 8, text="1/8")
    start_fuel_val = min(tank_eff_base, start_amt.resolve(tank_eff_base))
    reserve_val = reserve_amt.resolve(tank_eff_base)
    usable_fill = max(1.0, tank_eff_base - reserve_val)

    # Public fast-charging price in display currency (only needed if a single EV commute exceeds daily range)
    public_kwh_price: float | None = None
    if electric:
        def _own_charge_price(val) -> float:
            if isinstance(val, mod_prices.OwnPrice):
                return basis.convert(val.amount, val.currency) if val.currency else float(val.amount)
            return float(val)

        sc = (basis.start_country or "").upper()
        sr = (basis.places[0].region_code or "").upper() if basis.places and getattr(basis.places[0], "region_code", None) else ""
        cp_match = None
        for k in (f"{sc}-{sr}" if sc and sr else None, sc or None, mod_prices.EVERYWHERE):
            if k and req.charge_prices and k in req.charge_prices:
                cp_match = req.charge_prices[k]
                break
        if cp_match is not None:
            public_kwh_price = _own_charge_price(cp_match)
        elif req.charge_price is not None:
            public_kwh_price = _own_charge_price(req.charge_price)
        elif basis.start_country:
            pub_p = mod_prices.public_charging(basis.start_country)
            if pub_p:
                public_kwh_price = basis.convert(pub_p.per_unit, pub_p.currency)

    # Fuel-weight reference: reset per-leg fuel profile if round-trip changed, keeping mean fuel mass
    fuel_kg_by_leg = basis.cond.fuel_kg_by_leg if (base_rt == want_rt and len(segs) == len(basis.segments)) else None
    base_cond = replace(
        basis.cond,
        path=path,
        pace=pace,
        pauses=pauses,
        starts_km=starts_km,
        exact_starts=req.cold_starts is not None,
        fuel_kg_by_leg=fuel_kg_by_leg,
        traffic=req.conditions.traffic,   # preserve explicit --traffic if set; else None uses depart clock
    )

    summer_set = _summer_months(basis.places, basis.start_country or req.country)
    if spec.summer_price_adjust:
        refs.add("eia-summer-gasoline")

    notes: list[str] = []
    if spec.summer_price_adjust:
        sign = "+" if spec.summer_price_adjust > 0 else ""
        notes.append(f"{sign}{spec.summer_price_adjust:g}% summer price adjustment applied to {_summer_label(summer_set)} months")

    # Decide weather strategy
    can_weather = bool(req.weather and basis.cond.temp_model and not econ.heavy and basis.places)
    weather_spots = (
        [weather.Place(p.km, p.lat, p.lon) for p in basis.cond.weather.places]
        if basis.cond.weather else
        [weather.Place(0.0, basis.places[0].lat, basis.places[0].lon)] if basis.places else []
    )
    climate: weather.SeasonalClimate | None = None
    seasonal_active = False
    weather_note = "single-day trip weather"

    if spec.seasonal and can_weather:
        if spec.mode in ("weekly", "annual") or (spec.mode == "monthly" and not spec.month):
            try:
                climate = weather.seasonal_months(weather_spots, today=today)
                seasonal_active = True
                refs |= {"open-meteo", "era5"}
                weather_note = f"12-month seasonal weather ({climate.years[0]}-{climate.years[1]} ERA5 average)"
            except http.FetchError:
                notes.append("seasonal weather could not be loaded; using the trip's weather instead")
        elif spec.mode == "monthly" and spec.month:
            yr, mo = parse_month(spec.month)
            try:
                climate = weather.seasonal_months(weather_spots, today=today)
                seasonal_active = True
                refs |= {"open-meteo", "era5"}
                weather_note = f"{MONTH_NAMES[mo]} seasonal weather ({climate.years[0]}-{climate.years[1]} ERA5 average)"
            except http.FetchError:
                notes.append("monthly seasonal weather could not be loaded; using the trip's weather instead")
    elif not spec.seasonal:
        weather_note = "seasonal weather off (using current trip temperature/weather)"
    elif not can_weather:
        weather_note = "fixed temperature" if basis.cond.temp_c is not None else "mild weather assumed"

    def eval_day(day_date: date, day_weather: weather.Weather | None, *, apply_summer: bool = True) -> dict[str, float]:
        tz = day_weather.places[0].tz if (day_weather and day_weather.places) else None
        dep_dt = datetime(day_date.year, day_date.month, day_date.day, dh, dm, tzinfo=tz)
        if day_weather is not None:
            dw = replace(day_weather, start=dep_dt.timestamp())
        else:
            dw = basis.cond.weather
            if dw is not None and dw.start is not None:
                # Drop fixed clock start so weekday/weekend traffic follows `dep_dt`, while keeping trip temperatures
                dw = replace(dw, start=None)
        c = replace(base_cond, depart=dep_dt.replace(tzinfo=None), weather=dw)
        pm = (1.0 + spec.summer_price_adjust / 100.0) if (apply_summer and spec.summer_price_adjust and day_date.month in summer_set) else 1.0
        return _run_one_trip(
            segs, econ, c, req, basis.unit_price, basis.per_kwh, basis.priced, basis.need,
            pm, tank_eff_base, start_fuel_val, reserve_val, public_kwh_price,
        )

    monthly_rows: list[dict[str, Any]] = []
    weekday_cost_sum = weekday_trips_total = 0.0
    weekend_cost_sum = weekend_trips_total = 0.0
    total_trips = 0.0
    total_energy_cost = total_extras_cost = total_road_cost = 0.0
    total_fuel = total_kwh = total_km = total_hours = 0.0
    total_exhaust_co2 = total_wtw_co2 = 0.0
    any_public_charge = False

    if spec.mode == "dates":
        dates = spec.dates
        # Fetch weather per regime (forecast / archive / seasonal climatology)
        forecast_spots: list[weather.Place] | None = None
        archive_spots: list[weather.Place] | None = None
        if spec.seasonal and can_weather:
            # for_date_range() pads lo/hi by +/- 1 day, so keep near_dates strictly inside [-(PAST-1), +(FORECAST-1)]
            near_lo = today - timedelta(days=weather.PAST_DAYS - 1)
            near_hi = today + timedelta(days=weather.FORECAST_DAYS - 1)
            near_dates = [d for d in dates if near_lo <= d <= near_hi]
            past_dates = [d for d in dates if d < near_lo]
            fut_dates = [d for d in dates if d > near_hi]
            used_kinds: list[str] = []
            if near_dates:
                try:
                    forecast_spots, k, _ = weather.for_date_range(weather_spots, min(near_dates), max(near_dates), today=today)
                    refs.add("open-meteo")
                    used_kinds.append("forecast" if k == "forecast" else "recent weather")
                except http.FetchError:
                    notes.append("forecast weather for some dates could not be loaded")
            if past_dates:
                try:
                    archive_spots, _, _ = weather.for_date_range(weather_spots, min(past_dates), max(past_dates), today=today)
                    refs |= {"open-meteo", "era5"}
                    used_kinds.append("historical ERA5 weather")
                except http.FetchError:
                    notes.append("historical weather for past dates could not be loaded")
            if fut_dates:
                try:
                    climate = weather.seasonal_months(weather_spots, today=today)
                    refs |= {"open-meteo", "era5"}
                    used_kinds.append(f"{climate.years[0]}-{climate.years[1]} ERA5 seasonal average")
                except http.FetchError:
                    notes.append("seasonal weather for future dates could not be loaded")
            if used_kinds:
                seasonal_active = True
                weather_note = ", ".join(dict.fromkeys(used_kinds))

        by_month: dict[tuple[int, int], list[dict[str, float]]] = {}
        for d in dates:
            dw: weather.Weather | None = None
            if forecast_spots and today - timedelta(days=weather.PAST_DAYS) <= d <= today + timedelta(days=weather.FORECAST_DAYS):
                dw = weather.Weather(forecast_spots, None, "forecast")
            elif archive_spots and d < today - timedelta(days=weather.PAST_DAYS):
                dw = weather.Weather(archive_spots, None, "past", records=True)
            elif climate is not None:
                dw = weather.weather_for_day(climate, d, dh, dm)
            res = eval_day(d, dw)
            trip_cost = res["energy_cost"] + extras_per_trip + road_per_trip
            by_month.setdefault((d.year, d.month), []).append(res)
            total_trips += 1
            total_energy_cost += res["energy_cost"]
            total_extras_cost += extras_per_trip
            total_road_cost += road_per_trip
            total_fuel += res["fuel"]
            total_kwh += res["kwh"]
            total_km += res["km"]
            total_hours += res["hours"]
            total_exhaust_co2 += res["exhaust_co2_kg"]
            total_wtw_co2 += res["total_co2_kg"] + ferry_co2_per_trip
            if res["needs_public_charge"]:
                any_public_charge = True
            if d.weekday() >= 5:
                weekend_cost_sum += trip_cost
                weekend_trips_total += 1
            else:
                weekday_cost_sum += trip_cost
                weekday_trips_total += 1

        for (yr, mo), items in sorted(by_month.items()):
            n = len(items)
            m_energy = sum(x["energy_cost"] for x in items)
            m_cost = m_energy + (extras_per_trip + road_per_trip) * n
            m_co2 = sum(x["total_co2_kg"] for x in items) + ferry_co2_per_trip * n
            m_temps = [x["temp_c"] for x in items if x["temp_c"] is not None]
            monthly_rows.append({
                "month": mo, "year": yr, "label": f"{MONTH_NAMES[mo]} {yr}",
                "trips": n,
                "cost": round(m_cost, 2),
                "energy_cost": round(m_energy, 2),
                "energy": disp.vol(sum(x["fuel"] for x in items)),
                "co2_kg": round(m_co2, 1),
                "avg_temp_c": round(sum(m_temps) / len(m_temps), 1) if m_temps else None,
                "summer_adjusted": bool(spec.summer_price_adjust and mo in summer_set),
            })
    else:
        # Recurring schedule: weekly, monthly, or annual
        wkday_n = spec.effective_weekdays
        wkend_n = spec.effective_weekends
        period_trips = spec.trips or 1
        wk_share = wkday_n / period_trips
        we_share = wkend_n / period_trips

        if spec.mode == "monthly" and spec.month:
            anchor_yr, anchor_mo = parse_month(spec.month)
            eval_months = [(anchor_yr, anchor_mo, float(period_trips))]
        elif seasonal_active or spec.summer_price_adjust or spec.mode == "annual":
            # Weight 12 months by calendar length (total 365 days) for accurate annual / monthly seasonal projection
            yr = today.year
            annual_total_trips = (
                period_trips * spec.weeks_per_year if spec.mode == "weekly" else
                period_trips * 12.0 if spec.mode == "monthly" else
                float(period_trips)
            )
            days_in_yr = sum(calendar.monthrange(yr, m)[1] for m in range(1, 13))
            eval_months = [(yr, m, annual_total_trips * calendar.monthrange(yr, m)[1] / days_in_yr) for m in range(1, 13)]
        else:
            eval_months = [(today.year, today.month, float(period_trips))]

        for yr, mo, m_trips in eval_months:
            wd_day = _representative_day(yr, mo, weekend=False)
            we_day = _representative_day(yr, mo, weekend=True)
            dw_wd = weather.weather_for_day(climate, wd_day, dh, dm) if climate is not None else None
            dw_we = weather.weather_for_day(climate, we_day, dh, dm) if climate is not None else None

            res_wd = eval_day(wd_day, dw_wd) if wk_share > 0 else None
            res_we = eval_day(we_day, dw_we) if we_share > 0 else None

            def blend(key: str) -> float:
                v = 0.0
                if res_wd is not None:
                    v += wk_share * (res_wd[key] or 0.0)
                if res_we is not None:
                    v += we_share * (res_we[key] or 0.0)
                return v

            m_energy = blend("energy_cost") * m_trips
            m_extras = extras_per_trip * m_trips
            m_road = road_per_trip * m_trips
            m_cost = m_energy + m_extras + m_road
            m_fuel = blend("fuel") * m_trips
            m_kwh = blend("kwh") * m_trips
            m_km = blend("km") * m_trips
            m_hours = blend("hours") * m_trips
            m_ex_co2 = blend("exhaust_co2_kg") * m_trips
            m_wtw_co2 = (blend("total_co2_kg") + ferry_co2_per_trip) * m_trips
            if (res_wd and res_wd["needs_public_charge"]) or (res_we and res_we["needs_public_charge"]):
                any_public_charge = True

            if res_wd is not None:
                weekday_cost_sum += (res_wd["energy_cost"] + extras_per_trip + road_per_trip) * (m_trips * wk_share)
                weekday_trips_total += m_trips * wk_share
            if res_we is not None:
                weekend_cost_sum += (res_we["energy_cost"] + extras_per_trip + road_per_trip) * (m_trips * we_share)
                weekend_trips_total += m_trips * we_share

            total_trips += m_trips
            total_energy_cost += m_energy
            total_extras_cost += m_extras
            total_road_cost += m_road
            total_fuel += m_fuel
            total_kwh += m_kwh
            total_km += m_km
            total_hours += m_hours
            total_exhaust_co2 += m_ex_co2
            total_wtw_co2 += m_wtw_co2

            if len(eval_months) > 1 or (spec.mode == "monthly" and spec.month):
                t_val = res_wd["temp_c"] if res_wd and res_wd["temp_c"] is not None else (res_we["temp_c"] if res_we else None)
                monthly_rows.append({
                    "month": mo, "year": yr, "label": MONTH_NAMES[mo],
                    "trips": round(m_trips, 1),
                    "cost": round(m_cost, 2),
                    "energy_cost": round(m_energy, 2),
                    "energy": disp.vol(m_fuel),
                    "co2_kg": round(m_wtw_co2, 1),
                    "avg_temp_c": round(t_val, 1) if t_val is not None else None,
                    "summer_adjusted": bool(spec.summer_price_adjust and mo in summer_set),
                })

    # Compute per-trip averages & period projections
    per_trip_cost = (total_energy_cost + total_extras_cost + total_road_cost) / total_trips if total_trips else 0.0
    per_trip_energy_cost = total_energy_cost / total_trips if total_trips else 0.0
    per_trip_fuel = total_fuel / total_trips if total_trips else 0.0
    per_trip_kwh = total_kwh / total_trips if total_trips else 0.0
    per_trip_km = total_km / total_trips if total_trips else 0.0
    per_trip_hours = total_hours / total_trips if total_trips else 0.0
    per_trip_co2 = total_wtw_co2 / total_trips if total_trips else 0.0

    occupants = req.load.passengers if (req.load.mode == "people" and not bicycle and req.load.passengers >= 1) else 1

    def _pack_period(n_trips: float) -> dict[str, Any]:
        e_cost = per_trip_energy_cost * n_trips
        ex_cost = extras_per_trip * n_trips
        rd_cost = road_per_trip * n_trips
        fuel_n = per_trip_fuel * n_trips
        co2_n = per_trip_co2 * n_trips
        return {
            "trips": round(n_trips, 1),
            "distance": disp.dist(per_trip_km * n_trips),
            "energy": disp.vol(fuel_n),
            "kwh": round(per_trip_kwh * n_trips, 1),
            "driving_s": round(per_trip_hours * n_trips * 3600),
            "energy_cost": round(e_cost, 2),
            "extras_cost": round(ex_cost, 2),
            "road_charges_cost": round(rd_cost, 2),
            "cost": round(e_cost + ex_cost + rd_cost, 2),
            "co2_kg": round(co2_n, 1),
            "per_passenger_co2_kg": round(co2_n / occupants, 1),
            "fillups": round(fuel_n / usable_fill, 1) if (not electric and not bicycle and usable_fill > 0) else None,
        }

    periods: dict[str, Any] = {}
    if spec.mode == "dates":
        selected_trips = float(len(spec.dates))
        headline_key = "dates"
        periods["dates"] = {
            "trips": len(spec.dates),
            "start": spec.dates[0].isoformat(),
            "end": spec.dates[-1].isoformat(),
            "distance": disp.dist(total_km),
            "energy": disp.vol(total_fuel),
            "kwh": round(total_kwh, 1),
            "driving_s": round(total_hours * 3600),
            "energy_cost": round(total_energy_cost, 2),
            "extras_cost": round(total_extras_cost, 2),
            "road_charges_cost": round(total_road_cost, 2),
            "cost": round(total_energy_cost + total_extras_cost + total_road_cost, 2),
            "co2_kg": round(total_wtw_co2, 1),
            "per_passenger_co2_kg": round(total_wtw_co2 / occupants, 1),
            "fillups": round(total_fuel / usable_fill, 1) if (not electric and not bicycle and usable_fill > 0) else None,
        }
    else:
        period_n = float(spec.trips or 1)
        if spec.mode == "weekly":
            wk_trips = period_n
            an_trips = period_n * spec.weeks_per_year
            mo_trips = an_trips / 12.0
            headline_key = "weekly"
        elif spec.mode == "monthly":
            mo_trips = period_n
            an_trips = period_n * 12.0
            wk_trips = an_trips / spec.weeks_per_year
            headline_key = "monthly"
        else:
            an_trips = period_n
            mo_trips = an_trips / 12.0
            wk_trips = an_trips / spec.weeks_per_year
            headline_key = "annual"
        periods = {
            "weekly": _pack_period(wk_trips),
            "monthly": _pack_period(mo_trips),
            "annual": _pack_period(an_trips),
        }
        selected_trips = periods[headline_key]["trips"]

    # Fill-up / charging cadence summary
    if bicycle:
        cadence = f"~{disp.vol(per_trip_fuel):g} {disp.vol_unit} per commute {'round trip' if want_rt else 'trip'}"
    elif electric:
        cadence = ("exceeds single-charge range on some days (includes public fast charging)"
                   if any_public_charge else
                   f"home charging overnight (~{disp.vol(per_trip_fuel):g} kWh per commute {'round trip' if want_rt else 'trip'})")
    else:
        trips_per_tank = usable_fill / per_trip_fuel if per_trip_fuel > 0 else 0.0
        if trips_per_tank >= 1.0:
            cadence = f"about 1 fill-up every {trips_per_tank:.1f} commute {'round trips' if want_rt else 'trips'}"
        elif trips_per_tank > 0:
            cadence = f"about {1.0 / trips_per_tank:.1f} fill-ups per commute {'round trip' if want_rt else 'trip'}"
        else:
            cadence = "no fuel fill-ups needed (covered by battery)"

    # Highlight seasonal spread if 12 months evaluated
    seasonal_spread = None
    if len(monthly_rows) >= 2:
        hi_m = max(monthly_rows, key=lambda r: r["cost"])
        lo_m = min(monthly_rows, key=lambda r: r["cost"])
        seasonal_spread = {
            "highest": {"label": hi_m["label"], "cost": hi_m["cost"], "avg_temp_c": hi_m["avg_temp_c"]},
            "lowest": {"label": lo_m["label"], "cost": lo_m["cost"], "avg_temp_c": lo_m["avg_temp_c"]},
            "diff": round(hi_m["cost"] - lo_m["cost"], 2),
        }

    return {
        "mode": spec.mode,
        "headline": headline_key,
        "round_trip": want_rt,
        "trips": selected_trips,
        "weekdays": spec.effective_weekdays,
        "weekends": spec.effective_weekends,
        "weeks_per_year": spec.weeks_per_year,
        "month": spec.month,
        "depart_time": spec.depart_time,
        "return_time": ret_str,
        "seasonal": spec.seasonal,
        "seasonal_active": seasonal_active,
        "weather_basis": weather_note,
        "summer_price_adjust": spec.summer_price_adjust,
        "summer_months": _summer_label(summer_set) if spec.summer_price_adjust else None,
        "currency": basis.currency,
        "distance_unit": disp.dist_unit,
        "energy_unit": disp.vol_unit,
        "passengers": occupants,
        "per_trip": {
            "cost": round(per_trip_cost, 2),
            "energy_cost": round(per_trip_energy_cost, 2),
            "extras_cost": round(extras_per_trip, 2),
            "road_charges_cost": round(road_per_trip, 2),
            "distance": disp.dist(per_trip_km),
            "energy": disp.vol(per_trip_fuel),
            "kwh": round(per_trip_kwh, 2),
            "driving_s": round(per_trip_hours * 3600),
            "co2_kg": round(per_trip_co2, 2),
            "per_passenger_co2_kg": round(per_trip_co2 / occupants, 2),
            "weekday_cost": round(weekday_cost_sum / weekday_trips_total, 2) if weekday_trips_total else None,
            "weekend_cost": round(weekend_cost_sum / weekend_trips_total, 2) if weekend_trips_total else None,
        },
        "periods": periods,
        "monthly": monthly_rows,
        "seasonal_spread": seasonal_spread,
        "cadence": cadence,
        "notes": notes,
    }
