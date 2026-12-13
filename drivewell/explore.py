"""Interactive Explore experiments: 100% offline physics and data, zero external HTTP calls.

Shared by the web page (/api/explore), command line (`drivewell explore`), and MCP server.
Every calculation delegates directly to Drive Well's real physics and emissions modules:
model.py, temperature.py, charging.py, resistance.py, towing.py, emissions.py, refuel.py, and references.py.
"""

from __future__ import annotations

import math
import secrets
import threading
from collections import OrderedDict
from dataclasses import dataclass, replace
from typing import Any

from . import (
    charging,
    config,
    economy,
    emissions,
    factors,
    model,
    presets,
    prices,
    references,
    refuel,
    resistance,
    temperature,
    towing,
)
from .model import Conditions, Economy
from .routing.base import Segment
from .units import (
    KM_PER_MI,
    L_PER_GAL,
    money,
    mpg_to_l100km,
    parse_quantity,
    parse_temperature,
)
from .weather import Sky

LABS: tuple[str, ...] = ("speed", "temp", "charging", "towing", "grid", "cycling", "trip")

LB_PER_KG = 1.0 / 0.45359237
KG_PER_LB = 0.45359237
FT_PER_M = 1.0 / 0.3048
M_PER_FT = 0.3048
_CYCLING_GAS_CAR_L_PER_100KM = 8.0
_CYCLING_GAS_CAR_KG_CO2_PER_L = emissions.fuel_factors("gasoline")[1]
_CYCLING_DEFAULT_CARB_PRICE: dict[str, float] = {
    "USD": prices.CARB_USD_PER_100KCAL,
    "EUR": 0.42,
    "GBP": 0.36,
    "CAD": 0.60,
    "AUD": 0.68,
    "NZD": 0.75,
    "CHF": 0.40,
}
_CYCLING_CAR_FUEL_PER_L: dict[str, float] = {
    "USD": 3.50 / L_PER_GAL,
    "EUR": 1.65,
    "GBP": 1.45,
    "CAD": 1.55,
    "AUD": 1.85,
    "NZD": 2.65,
    "CHF": 1.75,
}
_CYCLING_GAS_CAR_KMH = 55.0     # Mixed/suburban average driving speed for comparison
_CYCLING_RHO = 1.225            # Standard sea-level air density (kg/m^3)
_CYCLING_F_W = 0.0044           # Wheel rotational aerodynamic drag factor (m^2), Martin et al. (1998)
_CYCLING_G = 9.80665            # Standard gravity (m/s^2)
_CYCLING_CHAIN_EFF = 0.976      # Chain drivetrain efficiency, Martin et al. (1998)
_CYCLING_MASS_EXPONENT = 0.425  # Cyclist frontal-area body-mass exponent, Heil (2001)
_CYCLING_CLIMB_GRADE = 0.05     # Nominal 5% climbing grade
_CYCLING_WHEEL_CIRC_M = 2.105   # 700x28c wheel circumference (m)
_CYCLING_START_GLYCOGEN_G = 450.0  # Standard fed usable muscle + liver cycling glycogen (g)
_CYCLING_SWEAT_NA_MG_PER_L = 800.0 # Literature mean sweat sodium concentration (mg/L), Baker (2017)
_CYCLING_VO2_REST = 3.5         # Resting oxygen uptake (1 MET, mL/kg/min)
_CYCLING_VO2_UNLOADED = 7.0     # Resting + unloaded leg-cycling baseline (mL/kg/min), ACSM
_CYCLING_VO2_PER_W = 10.8       # Leg-cycling oxygen cost per watt (mL O2/min/W), ACSM
_CYCLING_FTP_OF_MAP = 0.76      # Sustainable threshold share of MAP, Coyle (1991) / Hawley & Noakes (1992)
_CYCLING_GEAR_COMBOS: tuple[tuple[str, float], ...] = (
    ("34x28", 34.0 / 28.0),
    ("34x32", 34.0 / 32.0),
    ("34x34", 34.0 / 34.0),
    ("30x34", 30.0 / 34.0),
    ("28x36", 28.0 / 36.0),
)

_CYCLING_BIKE_AERO: dict[str, tuple[float, float]] = {
    "aero": (0.065, 0.0038),
    "road": (0.085, 0.0045),
    "gravel": (0.115, 0.0065),
    "touring": (0.165, 0.0075),
}
_CYCLING_POSITION_CDA: dict[str, float] = {
    "aero_bars": 0.175,
    "drops": 0.235,
    "hoods": 0.285,
    "upright": 0.365,
}
_CYCLING_CLOTHING_CDA: dict[str, float] = {
    "skinsuit": 0.0,
    "fitted_kit": 0.018,
    "casual": 0.065,
    "jacket": 0.095,
}
_CYCLING_HELMET_CDA: dict[str, float] = {
    "tt_helmet": -0.012,
    "aero_road": -0.005,
    "standard": 0.0,
    "commuter": 0.010,
}
# (zone, name, ftp_lo, ftp_hi, ftp_mid, rer): Coggan power bands + Brooks/Mercier & Romijn RER
_CYCLING_ZONES: tuple[tuple[int, str, float, float, float, float], ...] = (
    (1, "Recovery", 0.35, 0.55, 0.50, 0.78),
    (2, "Endurance", 0.55, 0.75, 0.68, 0.85),
    (3, "Tempo", 0.75, 0.90, 0.82, 0.90),
    (4, "Threshold", 0.90, 1.05, 0.96, 0.95),
    (5, "VO2 Max", 1.05, 1.32, 1.12, 0.99),
)

# Representative vehicles built with Drive Well's real Economy dataclass.
_EV_COMBINED_KWH_100KM = 28.0 / KM_PER_MI  # 28.0 kWh/100 mi (~17.4 kWh/100 km)
_EV_CITY, _EV_HWY = Economy.split_combined(_EV_COMBINED_KWH_100KM, electric=True)
_SEMI = presets.PRESETS["semi"]
_SEMI_L100 = mpg_to_l100km(_SEMI.mpg)

_VEHICLES: dict[str, Economy] = {
    "gas": Economy(
        kind="fuel",
        city=mpg_to_l100km(28.0),
        highway=mpg_to_l100km(36.0),
        combined=mpg_to_l100km(31.0),
        fuel="regular",
        vehicle_class="car",
        weight_kg=1450.0,
        source="Typical gasoline car (31 MPG combined)",
    ),
    "hybrid": Economy(
        kind="fuel",
        city=mpg_to_l100km(52.0),
        highway=mpg_to_l100km(50.0),
        combined=mpg_to_l100km(51.0),
        fuel="regular",
        vehicle_class="car",
        weight_kg=1500.0,
        hybrid=True,
        source="Typical hybrid car (51 MPG combined)",
    ),
    "ev": Economy(
        kind="electric",
        city=_EV_CITY,
        highway=_EV_HWY,
        combined=_EV_COMBINED_KWH_100KM,
        fuel="electricity",
        vehicle_class="car",
        weight_kg=1900.0,
        tank=75.0,
        dc_kw=150.0,
        source="Typical electric car (28 kWh/100 mi combined)",
    ),
    "truck": Economy(
        kind="fuel",
        city=_SEMI_L100,
        highway=_SEMI_L100,
        combined=_SEMI_L100,
        fuel=_SEMI.fuel,
        vehicle_class="semi",
        weight_kg=_SEMI.weight_kg,
        tank=_SEMI.tank_l,
        heavy=True,
        source=f"{_SEMI.label} ({_SEMI.mpg:g} MPG typical)",
    ),
}

_VEHICLE_LABELS = {
    "gas": "Gasoline car",
    "hybrid": "Hybrid car",
    "ev": "Electric car",
    "truck": "Heavy truck (class 8)",
}

_TRAILER_DEFAULTS_KG = {
    "utility": 680.0,    # ~1,500 lb
    "boat": 1360.0,      # ~3,000 lb
    "enclosed": 1590.0,  # ~3,500 lb (matches ORNL SAE 2014 calibration)
    "camper": 2270.0,    # ~5,000 lb
}

_GRID_PRESETS: tuple[tuple[str, str], ...] = (
    ("NO", "Norway"),
    ("FR", "France"),
    ("CA", "Canada"),
    ("US-CA", "California"),
    ("DE", "Germany"),
    ("US", "US average"),
    ("AU", "Australia"),
    ("PL", "Poland"),
)

# ---- Bounded thread-safe LRU store for "What-If on Your Current Trip"

MAX_BASES = 16
PUBLIC_MAX_BASES = 128
_BASIS_LOCK = threading.Lock()
_BASES: OrderedDict[str, tuple[factors.Basis, dict[str, Any]]] = OrderedDict()


def max_bases() -> int:
    """Maximum cached trip bases: 128 in public mode, 16 locally."""
    return PUBLIC_MAX_BASES if config.is_public() else MAX_BASES


def store_basis(basis: factors.Basis, summary: dict[str, Any] | None = None) -> str:
    """Cache a computed trip's Basis and lightweight summary; return an opaque token."""
    token = secrets.token_urlsafe(9)
    limit = max_bases()
    with _BASIS_LOCK:
        _BASES[token] = (basis, dict(summary or {}))
        _BASES.move_to_end(token)
        while len(_BASES) > limit:
            _BASES.popitem(last=False)
    return token


def get_basis(token: str) -> tuple[factors.Basis, dict[str, Any]] | None:
    """Look up a cached (Basis, summary) pair by token, refreshing LRU recency."""
    if not isinstance(token, str) or not token:
        return None
    with _BASIS_LOCK:
        hit = _BASES.get(token)
        if hit is not None:
            _BASES.move_to_end(token)
        return hit


# ---- Validation helpers


def _units(params: dict[str, Any]) -> str:
    raw = params.get("units")
    if raw is None:
        return "metric"
    u = str(raw).strip().lower()
    if u not in ("us", "metric"):
        raise ValueError(f"units must be 'us' or 'metric', got '{u}'")
    return u


def _num(
    params: dict[str, Any],
    key: str,
    default: float,
    lo: float | None = None,
    hi: float | None = None,
    *,
    aliases: tuple[str, ...] = (),
) -> float:
    raw = None
    used = key
    for name in (key, *aliases):
        if name in params and params[name] is not None and params[name] != "":
            raw = params[name]
            used = name
            break
    if raw is None:
        return float(default)
    try:
        if isinstance(raw, bool):
            raise TypeError
        val = float(raw)
    except (TypeError, ValueError):
        raise ValueError(f"'{used}' must be a number") from None
    if not math.isfinite(val):
        raise ValueError(f"'{used}' must be a finite number")
    if lo is not None and val < lo:
        raise ValueError(f"'{used}' must be at least {lo:g}")
    if hi is not None and val > hi:
        raise ValueError(f"'{used}' must be at most {hi:g}")
    return val


def _whole(
    params: dict[str, Any],
    key: str,
    default: int,
    lo: int,
    hi: int,
) -> int:
    raw = params.get(key)
    if raw is None or raw == "":
        return default
    try:
        if isinstance(raw, bool):
            raise TypeError
        fval = float(raw)
    except (TypeError, ValueError):
        raise ValueError(f"'{key}' must be a whole number") from None
    if not math.isfinite(fval) or not fval.is_integer():
        raise ValueError(f"'{key}' must be a whole number")
    val = int(fval)
    if val < lo or val > hi:
        raise ValueError(f"'{key}' must be between {lo} and {hi}")
    return val


def _flag(params: dict[str, Any], key: str, default: bool = False) -> bool:
    raw = params.get(key)
    if raw is None or raw == "":
        return default
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        return bool(raw)
    text = str(raw).strip().lower()
    if text in ("true", "yes", "on", "1"):
        return True
    if text in ("false", "no", "off", "0"):
        return False
    raise ValueError(f"'{key}' must be true or false")


def _economy_display(per100: float, electric: bool, us: bool) -> tuple[float, str]:
    if electric:
        return (round(per100 * KM_PER_MI, 1), "kWh/100 mi") if us else (round(per100, 1), "kWh/100 km")
    if us:
        return (round(100 * L_PER_GAL / (KM_PER_MI * per100), 1), "MPG") if per100 > 0 else (0.0, "MPG")
    return (round(per100, 1), "L/100 km")


def _energy_display(amount_l_or_kwh: float, electric: bool, us: bool) -> tuple[float, str]:
    if electric:
        return round(amount_l_or_kwh, 2), "kWh"
    if us:
        return round(amount_l_or_kwh / L_PER_GAL, 2), "gal"
    return round(amount_l_or_kwh, 2), "L"


def _c_to_disp(c: float, us: bool) -> float:
    return round(c * 1.8 + 32.0, 1) if us else round(c, 1)


def _disp_to_c(val: float, us: bool) -> float:
    return (val - 32.0) / 1.8 if us else val


def _fuel_kind(econ: Economy) -> str:
    if econ.kind == "electric":
        return "electricity"
    return "diesel" if econ.fuel == "diesel" else "gasoline"


# ---- Lab 1: Cruising Speed vs. Cost, CO2 & Time


def _lab_speed(params: dict[str, Any]) -> dict[str, Any]:
    units = _units(params)
    us = units == "us"
    vehicle = str(params.get("vehicle", "gas")).strip().lower()
    if vehicle not in _VEHICLES:
        raise ValueError(f"vehicle must be one of {', '.join(_VEHICLES)}")
    econ = _VEHICLES[vehicle]
    electric = econ.kind == "electric"

    speed_lo, speed_hi = (45.0, 85.0) if us else (70.0, 140.0)
    baseline_speed = 60.0 if us else 100.0
    default_speed = 70.0 if us else 120.0
    speed = _num(params, "speed", default_speed, speed_lo, speed_hi)
    distance = _num(params, "distance", 200.0 if us else 300.0, 1.0, 10000.0)
    dist_km = distance * KM_PER_MI if us else distance

    default_price = (
        (0.18 if us else 0.25)
        if electric
        else (3.85 if econ.fuel == "diesel" else 3.50)
        if us
        else (1.55 if econ.fuel == "diesel" else 1.65)
    )
    price = _num(params, "price", default_price, 0.0, 100.0)
    currency = str(params.get("currency") or ("USD" if us else "EUR")).strip().upper()
    price_unit = "kWh" if electric else ("gal" if us else "L")
    speed_unit = "mph" if us else "km/h"
    dist_unit = "mi" if us else "km"

    # Unit price per litre or per kWh
    price_per_base = price if (electric or not us) else price / L_PER_GAL

    # CO2 factors (kg per litre or kg per kWh)
    refs: set[str] = {"truck-speed-rule", "nacfe-run-on-less"} if econ.heavy else {"ornl-speed-2013"}
    if electric:
        default_grid = emissions.grid("US" if us else None).g_per_kwh
        grid_g = _num(params, "grid_g_per_kwh", default_grid, 0.0, 1500.0)
        co2_total_per_base = grid_g / 1000.0
        co2_exhaust_per_base = 0.0
        refs |= {"grid-co2", "egrid-2023"} if us else {"grid-co2"}
    else:
        exhaust_kg, total_kg = emissions.fuel_factors(_fuel_kind(econ))
        co2_exhaust_per_base, co2_total_per_base = exhaust_kg, total_kg
        refs |= {"desnz-2026", "epa-co2-per-gallon"}

    def evaluate(v_disp: float) -> dict[str, Any]:
        v_kmh = v_disp * KM_PER_MI if us else v_disp
        seg = Segment(dist_km, v_kmh, v_kmh, road_class="motorway")
        run_res = model.run([seg], econ, Conditions(temp_model=False), level_override="none")
        energy_base = run_res.fuel  # L or kWh
        per100 = energy_base / dist_km * 100.0
        econ_val, econ_unit = _economy_display(per100, electric, us)
        energy_val, energy_unit = _energy_display(energy_base, electric, us)
        return {
            "speed": round(v_disp, 1),
            "speed_unit": speed_unit,
            "cost": round(energy_base * price_per_base, 2),
            "co2_kg": round(energy_base * co2_total_per_base, 2),
            "exhaust_co2_kg": round(energy_base * co2_exhaust_per_base, 2),
            "minutes": round(run_res.hours * 60.0, 1),
            "energy": energy_val,
            "energy_unit": energy_unit,
            "economy": econ_val,
            "economy_unit": econ_unit,
            "_raw_cost": energy_base * price_per_base,
            "_raw_co2": energy_base * co2_total_per_base,
            "_raw_min": run_res.hours * 60.0,
        }

    sweep_speeds = list(range(45, 90, 5)) if us else list(range(70, 150, 10))
    raw_points = [evaluate(float(v)) for v in sweep_speeds]
    points = [{k: v for k, v in p.items() if not k.startswith("_")} for p in raw_points]

    sel_raw = evaluate(speed)
    base_raw = evaluate(baseline_speed)
    selected = {k: v for k, v in sel_raw.items() if not k.startswith("_")}
    baseline = {k: v for k, v in base_raw.items() if not k.startswith("_")}

    cost_delta = sel_raw["_raw_cost"] - base_raw["_raw_cost"]
    cost_pct = (sel_raw["_raw_cost"] / base_raw["_raw_cost"] - 1.0) * 100.0 if base_raw["_raw_cost"] > 0 else 0.0
    co2_delta = sel_raw["_raw_co2"] - base_raw["_raw_co2"]
    min_delta = sel_raw["_raw_min"] - base_raw["_raw_min"]
    min_saved = -min_delta

    # Local marginal cost per minute saved (centered finite difference around selected speed)
    dv = 1.0 if us else 2.0
    lo_pt = evaluate(max(speed_lo, speed - dv))
    hi_pt = evaluate(min(speed_hi, speed + dv))
    dt_saved = lo_pt["_raw_min"] - hi_pt["_raw_min"]
    local_marginal = max(0.0, (hi_pt["_raw_cost"] - lo_pt["_raw_cost"]) / dt_saved) if dt_saved > 1e-6 else 0.0
    vs_baseline_marginal = cost_delta / min_saved if min_saved > 0.05 else None

    if min_saved > 0.5:
        takeaway = (
            f"Cruising at {speed:g} {speed_unit} instead of {baseline_speed:g} {speed_unit} over "
            f"{distance:g} {dist_unit} saves {min_saved:.0f} min, but costs "
            f"{money(cost_delta, currency)} more ({cost_pct:+.1f}%) and adds {co2_delta:+.1f} kg CO2e, "
            f"about {money(vs_baseline_marginal or 0.0, currency)} per minute saved "
            f"({money((vs_baseline_marginal or 0.0) * 60, currency)}/hour)."
        )
    elif min_saved < -0.5:
        takeaway = (
            f"Slowing to {speed:g} {speed_unit} instead of {baseline_speed:g} {speed_unit} over "
            f"{distance:g} {dist_unit} adds {-min_saved:.0f} min, saves {money(-cost_delta, currency)} "
            f"({cost_pct:.1f}%), and cuts {-co2_delta:.1f} kg CO2e."
        )
    else:
        takeaway = (
            f"At {baseline_speed:g} {speed_unit} (where highway ratings are anchored), a {distance:g} {dist_unit} "
            f"drive in a {_VEHICLE_LABELS[vehicle].lower()} costs {money(sel_raw['_raw_cost'], currency)}; "
            f"speeding up from here costs about {money(local_marginal, currency)} per minute saved."
        )

    kpis = [
        {"id": "cost", "label": "Trip cost", "value": money(selected["cost"], currency), "raw": selected["cost"],
         "delta": f"{cost_pct:+.1f}% vs {baseline_speed:g} {speed_unit}"},
        {"id": "time", "label": "Driving time", "value": f"{selected['minutes']:.0f} min", "raw": selected["minutes"],
         "delta": f"{min_delta:+.0f} min vs {baseline_speed:g} {speed_unit}"},
        {"id": "co2", "label": "Total CO2e", "value": f"{selected['co2_kg']:.1f} kg", "raw": selected["co2_kg"],
         "delta": f"{co2_delta:+.1f} kg"},
        {"id": "economy", "label": "Economy", "value": f"{selected['economy']:g} {selected['economy_unit']}",
         "raw": selected["economy"], "unit": selected["economy_unit"]},
        {"id": "marginal", "label": "Cost per min saved",
         "value": f"{money(vs_baseline_marginal if vs_baseline_marginal is not None else local_marginal, currency)}/min",
         "raw": round(vs_baseline_marginal if vs_baseline_marginal is not None else local_marginal, 3),
         "delta": "vs baseline" if vs_baseline_marginal is not None else "at this speed"},
    ]

    return {
        "lab": "speed",
        "title": "Cruising Speed vs. Cost, CO2 & Time",
        "subtitle": "Aerodynamic drag rises with the square of speed; time saved flattens out.",
        "units": units,
        "currency": currency,
        "params": {
            "vehicle": vehicle,
            "vehicle_label": _VEHICLE_LABELS[vehicle],
            "speed": round(speed, 1),
            "speed_unit": speed_unit,
            "distance": round(distance, 1),
            "distance_unit": dist_unit,
            "price": round(price, 3),
            "price_unit": price_unit,
        },
        "baseline_speed": baseline_speed,
        "baseline": baseline,
        "selected": selected,
        "deltas": {
            "cost": round(cost_delta, 2),
            "cost_pct": round(cost_pct, 1),
            "co2_kg": round(co2_delta, 2),
            "minutes": round(min_delta, 1),
            "minutes_saved": round(min_saved, 1),
            "marginal_cost_per_min_saved": round(local_marginal, 3),
            "baseline_cost_per_min_saved": round(vs_baseline_marginal, 3) if vs_baseline_marginal is not None else None,
        },
        "points": points,
        "kpis": kpis,
        "takeaway": takeaway,
        "references": references.cite(refs),
    }


# ---- Lab 2: Temperature & Short-Trip Cold Starts


def _temp_trip_segments(trip_km: float, trips: int) -> tuple[list[Segment], tuple[float, ...]]:
    """Build `trips` identical 55% city / 45% highway trips with a cold start at each trip."""
    city_kmh = model.CITY_ANCHOR_MPH * KM_PER_MI
    hwy_kmh = model.HWY_ANCHOR_MPH * KM_PER_MI
    segs: list[Segment] = []
    starts: list[float] = []
    at = 0.0
    for i in range(trips):
        starts.append(at)
        segs.append(Segment(trip_km * 0.55, city_kmh, city_kmh, road_class="primary", leg=i))
        segs.append(Segment(trip_km * 0.45, hwy_kmh, hwy_kmh, road_class="motorway", leg=i))
        at += trip_km
    return segs, tuple(starts)


def _lab_temp(params: dict[str, Any]) -> dict[str, Any]:
    units = _units(params)
    us = units == "us"
    temp_unit = "°F" if us else "°C"
    dist_unit = "mi" if us else "km"

    if "temp_c" in params and params["temp_c"] is not None and params["temp_c"] != "":
        temp_c = _num(params, "temp_c", -5.0, -15.0, 38.0)
    else:
        default_temp = 20.0 if us else -5.0
        lo_t, hi_t = (5.0, 100.4) if us else (-15.0, 38.0)
        temp_disp = _num(params, "temp", default_temp, lo_t, hi_t)
        temp_c = _disp_to_c(temp_disp, us)
        temp_c = min(max(temp_c, -15.0), 38.0)

    dist_hi = 50.0 if us else 80.0
    trip_dist = _num(params, "trip_distance", 3.0 if us else 5.0, 1.0, dist_hi, aliases=("distance",))
    trips = _whole(params, "trips", 5, 1, 20)
    trip_km = trip_dist * KM_PER_MI if us else trip_dist
    total_km = trip_km * trips

    gas, hybrid, ev = _VEHICLES["gas"], _VEHICLES["hybrid"], _VEHICLES["ev"]
    segs, starts = _temp_trip_segments(trip_km, trips)
    combined_segs, combined_starts = _temp_trip_segments(total_km, 1)

    # Mild warm baseline (75 F / 23.9 C, warm engine without cold-start surcharge) for clean % comparisons
    warm_cond = Conditions(temp_c=temperature.NEUTRAL_C, temp_model=False)
    base_gas = model.run(segs, gas, warm_cond, level_override="none").fuel / total_km * 100.0
    base_hyb = model.run(segs, hybrid, warm_cond, level_override="none").fuel / total_km * 100.0
    base_ev = model.run(segs, ev, warm_cond, level_override="none").fuel / total_km * 100.0

    def evaluate(tc: float, use_segs: list[Segment] = segs, use_starts: tuple[float, ...] = starts) -> dict[str, Any]:
        cond = Conditions(temp_c=tc, temp_model=True, starts_km=use_starts, exact_starts=True)
        r_gas = model.run(use_segs, gas, cond, level_override="none")
        r_hyb = model.run(use_segs, hybrid, cond, level_override="none")
        r_ev = model.run(use_segs, ev, cond, level_override="none")

        gas_p100 = r_gas.fuel / total_km * 100.0
        hyb_p100 = r_hyb.fuel / total_km * 100.0
        ev_p100 = r_ev.fuel / total_km * 100.0

        gas_pct = (gas_p100 / base_gas - 1.0) * 100.0
        hyb_pct = (hyb_p100 / base_hyb - 1.0) * 100.0
        ev_pct = (ev_p100 / base_ev - 1.0) * 100.0

        b_share = temperature.battery_share(tc)
        ev_range_pct = b_share * (base_ev / ev_p100) * 100.0 if ev_p100 > 0 else 100.0
        gas_warmup_pct = (r_gas.warmup_fuel / (r_gas.fuel - r_gas.warmup_fuel)) * 100.0 if r_gas.fuel > r_gas.warmup_fuel else 0.0

        gas_econ, fuel_econ_unit = _economy_display(gas_p100, False, us)
        hyb_econ, _ = _economy_display(hyb_p100, False, us)
        ev_econ, ev_econ_unit = _economy_display(ev_p100, True, us)

        return {
            "temp_c": round(tc, 1),
            "temp": _c_to_disp(tc, us),
            "temp_unit": temp_unit,
            "gas_pct": round(gas_pct, 1),
            "hybrid_pct": round(hyb_pct, 1),
            "ev_pct": round(ev_pct, 1),
            "gas_economy": gas_econ,
            "hybrid_economy": hyb_econ,
            "ev_economy": ev_econ,
            "fuel_economy_unit": fuel_econ_unit,
            "ev_economy_unit": ev_econ_unit,
            "gas_warmup_pct": round(gas_warmup_pct, 1),
            "ev_battery_share_pct": round(b_share * 100.0, 1),
            "ev_effective_range_pct": round(ev_range_pct, 1),
        }

    sweep_c = (
        [_disp_to_c(f, True) for f in (5, 14, 20, 32, 41, 50, 59, 68, 75, 86, 95, 100)]
        if us
        else [-15.0, -10.0, -5.0, 0.0, 5.0, 10.0, 15.0, 20.0, 24.0, 30.0, 35.0, 38.0]
    )
    points = [evaluate(tc) for tc in sweep_c]
    selected = evaluate(temp_c)

    # Errands comparison: N x d vs 1 x (N * d) at the selected temperature
    single_trip = evaluate(temp_c, combined_segs, combined_starts)
    total_dist = round(trip_dist * trips, 1)
    errands_gas_extra_pct = round(
        ((100.0 + selected["gas_pct"]) / (100.0 + single_trip["gas_pct"]) - 1.0) * 100.0, 1
    )
    errands = {
        "many_label": f"{trips}×{trip_dist:g} {dist_unit}",
        "single_label": f"1×{total_dist:g} {dist_unit}",
        "many": selected,
        "single": single_trip,
        "gas_extra_pct": errands_gas_extra_pct,
    }

    temp_str = f"{selected['temp']:g}{temp_unit}"
    if trips > 1 and errands_gas_extra_pct > 2.0:
        takeaway = (
            f"At {temp_str}, doing {trips} cold trips of {trip_dist:g} {dist_unit} burns "
            f"{errands_gas_extra_pct:+.1f}% more gasoline than one {total_dist:g} {dist_unit} trip "
            f"(engine warm-up is per start, not per mile). Meanwhile an EV uses {selected['ev_pct']:+.1f}% "
            f"more energy and keeps {selected['ev_effective_range_pct']:.0f}% of its mild-weather range."
        )
    else:
        takeaway = (
            f"At {temp_str} over {trips}×{trip_dist:g} {dist_unit}, consumption changes by "
            f"{selected['gas_pct']:+.1f}% (gas), {selected['hybrid_pct']:+.1f}% (hybrid), and "
            f"{selected['ev_pct']:+.1f}% (EV), leaving an EV with {selected['ev_effective_range_pct']:.0f}% "
            f"of its mild-weather range ({selected['ev_battery_share_pct']:.1f}% usable battery charge)."
        )

    kpis = [
        {"id": "gas", "label": "Gasoline change", "value": f"{selected['gas_pct']:+.1f}%",
         "raw": selected["gas_pct"], "delta": f"{selected['gas_economy']:g} {selected['fuel_economy_unit']}"},
        {"id": "hybrid", "label": "Hybrid change", "value": f"{selected['hybrid_pct']:+.1f}%",
         "raw": selected["hybrid_pct"], "delta": f"{selected['hybrid_economy']:g} {selected['fuel_economy_unit']}"},
        {"id": "ev", "label": "EV change", "value": f"{selected['ev_pct']:+.1f}%",
         "raw": selected["ev_pct"], "delta": f"{selected['ev_economy']:g} {selected['ev_economy_unit']}"},
        {"id": "ev_range", "label": "Effective EV range", "value": f"{selected['ev_effective_range_pct']:.0f}%",
         "raw": selected["ev_effective_range_pct"],
         "delta": f"{selected['ev_battery_share_pct']:.1f}% battery charge"},
    ]

    refs = {"emep-cold-start", "epa-5-cycle", "aaa-2026-temperature", "doe-cold-weather"}
    return {
        "lab": "temp",
        "title": "Temperature & Short-Trip Cold Starts",
        "subtitle": "Cold engines pay a per-start penalty; EVs and hybrids pay cabin-heating and cold-battery losses.",
        "units": units,
        "params": {
            "temp_c": round(temp_c, 1),
            "temp": selected["temp"],
            "temp_unit": temp_unit,
            "trip_distance": round(trip_dist, 1),
            "distance_unit": dist_unit,
            "trips": trips,
            "total_distance": total_dist,
        },
        "selected": selected,
        "errands_comparison": errands,
        "points": points,
        "kpis": kpis,
        "takeaway": takeaway,
        "references": references.cite(refs),
    }


# ---- Lab 3: EV Fast-Charging Taper


def _lab_charging(params: dict[str, Any]) -> dict[str, Any]:
    units = _units(params)
    us = units == "us"
    dist_unit = "mi" if us else "km"

    start_pct = _num(params, "start_pct", 10.0, 5.0, 80.0, aliases=("from_pct", "start"))
    target_pct = _num(params, "target_pct", 80.0, 20.0, 100.0, aliases=("to_pct", "target"))
    if target_pct <= start_pct:
        raise ValueError("target_pct must be higher than start_pct")
    car_kw = _num(params, "car_kw", charging.typical_kw(), 50.0, 350.0)
    charger_kw = _num(params, "charger_kw", charging.TYPICAL_FAST_KW, 50.0, 350.0)
    battery_kwh = _num(params, "battery_kwh", 75.0, 25.0, 200.0)

    eff_kwh_100km = _EV_COMBINED_KWH_100KM  # 28.0 kWh/100 mi (~17.4 kWh/100 km)
    eff_per_100_disp = eff_kwh_100km * KM_PER_MI if us else eff_kwh_100km

    def session(a_pct: float, b_pct: float, stops: int = 1) -> dict[str, Any]:
        a_kwh = battery_kwh * a_pct / 100.0
        b_kwh = battery_kwh * b_pct / 100.0
        kwh_one = b_kwh - a_kwh
        plug_one = charging.minutes(a_kwh, b_kwh, battery_kwh, car_kw, charger_kw)
        kwh_total = kwh_one * stops
        plug_total = plug_one * stops
        overhead = charging.STOP_MINUTES * stops
        total_min = plug_total + overhead
        range_km = kwh_total / eff_kwh_100km * 100.0
        range_disp = range_km / KM_PER_MI if us else range_km
        avg_plug_kw = kwh_total / (plug_total / 60.0) if plug_total > 0 else 0.0
        min_per_100 = total_min / (range_disp / 100.0) if range_disp > 0 else 0.0
        return {
            "stops": stops,
            "start_pct": round(a_pct, 1),
            "target_pct": round(b_pct, 1),
            "kwh_added": round(kwh_total, 1),
            "plug_minutes": round(plug_total, 1),
            "stop_overhead_minutes": round(overhead, 1),
            "total_minutes": round(total_min, 1),
            "avg_kw": round(avg_plug_kw, 1),
            "range_added": round(range_disp, 0),
            "range_unit": dist_unit,
            "minutes_per_100": round(min_per_100, 1),
            "minutes_per_100_unit": f"min/100 {dist_unit}",
        }

    curve = []
    for soc in range(0, 105, 5):
        share = charging.share_at(soc / 100.0)
        car_at = car_kw * share
        actual = min(charger_kw, car_at)
        curve.append({
            "soc_pct": soc,
            "share_pct": round(share * 100.0, 1),
            "car_kw": round(car_at, 1),
            "charger_kw": round(charger_kw, 1),
            "actual_kw": round(actual, 1),
            "in_window": start_pct <= soc <= target_pct,
        })

    window = session(start_pct, target_pct, stops=1)
    two_to_80 = session(10.0, 80.0, stops=2)
    one_to_100 = session(10.0, 100.0, stops=1)
    tail_80_to_100 = session(80.0, 100.0, stops=1)

    comparison = {
        "two_to_80": two_to_80,
        "one_to_100": one_to_100,
        "tail_80_to_100": tail_80_to_100,
        "stop_minutes": charging.STOP_MINUTES,
        "extra_kwh_two_to_80": round(two_to_80["kwh_added"] - one_to_100["kwh_added"], 1),
        "extra_minutes_two_to_80": round(two_to_80["total_minutes"] - one_to_100["total_minutes"], 1),
        "faster_per_100_pct": round(
            (1.0 - two_to_80["minutes_per_100"] / one_to_100["minutes_per_100"]) * 100.0, 1
        )
        if one_to_100["minutes_per_100"] > 0
        else 0.0,
    }

    takeaway = (
        f"Charging {start_pct:g}%→{target_pct:g}% adds {window['kwh_added']:.1f} kWh "
        f"(~{window['range_added']:.0f} {dist_unit}) in {window['plug_minutes']:.1f} min on the plug "
        f"({window['total_minutes']:.1f} min with a {charging.STOP_MINUTES:g}-min stop). "
        f"Two 10→80% stops take {two_to_80['total_minutes']:.0f} min for {two_to_80['kwh_added']:.0f} kWh "
        f"({two_to_80['minutes_per_100']:.1f} {two_to_80['minutes_per_100_unit']}), while one 10→100% stop "
        f"takes {one_to_100['total_minutes']:.0f} min for only {one_to_100['kwh_added']:.0f} kWh "
        f"({one_to_100['minutes_per_100']:.1f} {one_to_100['minutes_per_100_unit']}); "
        f"80→100% alone takes {tail_80_to_100['plug_minutes']:.0f} min."
    )

    faster_pct = comparison["faster_per_100_pct"]
    if faster_pct > 0.5:
        pace_delta = f"{faster_pct:.0f}% faster per 100 {dist_unit}"
    elif faster_pct < -0.5:
        pace_delta = f"{-faster_pct:.0f}% slower per 100 {dist_unit}"
    else:
        pace_delta = f"about equal per 100 {dist_unit}"

    kpis = [
        {"id": "plug_minutes", "label": "Time on plug", "value": f"{window['plug_minutes']:.1f} min",
         "raw": window["plug_minutes"], "delta": f"{window['total_minutes']:.1f} min incl. stop"},
        {"id": "kwh_added", "label": "Energy added", "value": f"{window['kwh_added']:.1f} kWh",
         "raw": window["kwh_added"], "delta": f"~{window['range_added']:.0f} {dist_unit}"},
        {"id": "avg_kw", "label": "Average power", "value": f"{window['avg_kw']:.0f} kW",
         "raw": window["avg_kw"], "delta": f"cap {min(car_kw, charger_kw):g} kW"},
        {"id": "pace", "label": "2×(10→80%) vs 1×(10→100%)",
         "value": f"{two_to_80['minutes_per_100']:.1f} vs {one_to_100['minutes_per_100']:.1f}",
         "raw": faster_pct, "unit": window["minutes_per_100_unit"],
         "delta": pace_delta},
    ]

    return {
        "lab": "charging",
        "title": "EV Fast-Charging Taper",
        "subtitle": "Charging power drops sharply past 80% SoC; two 10→80% stops beat one 10→100% stop per mile added.",
        "units": units,
        "params": {
            "start_pct": round(start_pct, 1),
            "target_pct": round(target_pct, 1),
            "car_kw": round(car_kw, 1),
            "charger_kw": round(charger_kw, 1),
            "battery_kwh": round(battery_kwh, 1),
            "assumed_consumption": round(eff_per_100_disp, 1),
            "assumed_consumption_unit": f"kWh/100 {dist_unit}",
            "stop_minutes": charging.STOP_MINUTES,
        },
        "window": window,
        "comparison": comparison,
        "points": curve,
        "kpis": kpis,
        "takeaway": takeaway,
        "references": references.cite({"open-ev-data"}),
    }


# ---- Lab 4: Hills, Regen, Towing, Wind & Rain


@dataclass
class _ConstantWeather:
    """Offline weather object returning a constant wind/rain Sky (for Lab 4)."""
    sky_val: Sky

    def at(self, km: float, elapsed_h: float) -> float | None:
        return None

    def sky(self, km: float, elapsed_h: float) -> Sky | None:
        return self.sky_val

    def local_time(self, km: float, elapsed_h: float) -> None:
        return None


def _round_trip_hill_path(dist_km: float, grade_pct: float) -> resistance.Path:
    """Symmetric round-trip grade path (half up at +grade%, half down at -grade%, net 0 elevation)."""
    n = max(4, round(dist_km / resistance.STEP_KM))
    if n % 2:
        n += 1
    half = n // 2
    g = grade_pct / 100.0
    kms = [dist_km * i / n for i in range(n + 1)]
    grades = [g] * half + [-g] * half
    # Keep height at sea level so altitude air-density doesn't confound pure hill grade.
    heights = [0.0] * (n + 1)
    headings = [0.0] * (n + 1)
    return resistance.Path(kms, grades, heights, headings)


def _lab_towing(params: dict[str, Any]) -> dict[str, Any]:
    units = _units(params)
    us = units == "us"
    speed_unit = "mph" if us else "km/h"
    mass_unit = "lb" if us else "kg"
    dist_unit = "mi" if us else "km"
    currency = str(params.get("currency") or ("USD" if us else "EUR")).strip().upper()

    grade_pct = _num(params, "grade_pct", 4.0, 0.0, 8.0, aliases=("grade",))
    trailer_kind = str(params.get("trailer", "none")).strip().lower()
    valid_trailers = ("none", *towing.DRAG.keys())
    if trailer_kind not in valid_trailers:
        raise ValueError(f"trailer must be one of {', '.join(valid_trailers)}")

    if trailer_kind == "none":
        trailer_obj: towing.Trailer | None = None
        trailer_weight_kg = 0.0
        trailer_weight_disp = 0.0
    else:
        default_kg = _TRAILER_DEFAULTS_KG[trailer_kind]
        if "trailer_weight_kg" in params and params["trailer_weight_kg"] not in (None, ""):
            trailer_weight_kg = _num(params, "trailer_weight_kg", default_kg, 50.0, 15000.0)
        else:
            default_disp = round(default_kg * LB_PER_KG) if us else default_kg
            w_lo, w_hi = (100.0, 30000.0) if us else (50.0, 15000.0)
            w_disp = _num(params, "trailer_weight", default_disp, w_lo, w_hi)
            trailer_weight_kg = w_disp * KG_PER_LB if us else w_disp
        trailer_weight_disp = round(trailer_weight_kg * LB_PER_KG, 0) if us else round(trailer_weight_kg, 0)
        trailer_obj = towing.Trailer(trailer_kind, trailer_weight_kg)

    wind_lo, wind_hi = (-30.0, 40.0) if us else (-50.0, 65.0)
    headwind_disp = _num(params, "headwind", 15.0 if us else 25.0, wind_lo, wind_hi)
    headwind_kmh = headwind_disp * KM_PER_MI if us else headwind_disp
    headwind_ms = headwind_kmh / 3.6
    rain = _flag(params, "rain", False)

    speed_lo, speed_hi = (45.0, 85.0) if us else (70.0, 140.0)
    speed = _num(params, "speed", 65.0 if us else 105.0, speed_lo, speed_hi)
    speed_kmh = speed * KM_PER_MI if us else speed

    distance = _num(params, "distance", 100.0 if us else 150.0, 10.0, 2000.0)
    dist_km = distance * KM_PER_MI if us else distance

    fuel_price = _num(params, "fuel_price", 3.50 if us else 1.65, 0.0, 100.0)
    kwh_price = _num(params, "kwh_price", 0.18 if us else 0.25, 0.0, 100.0)
    fuel_per_l = fuel_price / L_PER_GAL if us else fuel_price

    seg = Segment(dist_km, speed_kmh, speed_kmh, road_class="motorway")
    path = _round_trip_hill_path(dist_km, grade_pct)
    sky = Sky(from_east_ms=0.0, from_north_ms=headwind_ms, rain_mm=resistance.WET_FULL_MM_H if rain else 0.0)
    wx = _ConstantWeather(sky)

    def evaluate_vehicle(key: str) -> dict[str, Any]:
        econ = _VEHICLES[key]
        electric = econ.kind == "electric"
        unit_price = kwh_price if electric else fuel_per_l

        flat_run = model.run([seg], econ, Conditions(temp_model=False), level_override="none")
        base_energy = flat_run.fuel

        if trailer_obj:
            tow_flat = model.run([seg], econ, Conditions(temp_model=False, trailer=trailer_obj), level_override="none")
            towing_extra = tow_flat.fuel - base_energy
        else:
            towing_extra = 0.0

        full_cond = Conditions(temp_model=False, trailer=trailer_obj, path=path, weather=wx)  # type: ignore[arg-type]
        full_run = model.run([seg], econ, full_cond, level_override="none")

        causes_raw = {
            "hills": full_run.extra.get("hills", 0.0),
            "wind": full_run.extra.get("wind", 0.0),
            "rain": full_run.extra.get("rain", 0.0),
            "towing": towing_extra,
        }
        breakdown = {}
        for cause, delta_e in causes_raw.items():
            pct = (delta_e / base_energy * 100.0) if base_energy > 0 else 0.0
            breakdown[cause] = {
                "pct": round(pct, 1),
                "cost": round(delta_e * unit_price, 2),
                "energy": _energy_display(delta_e, electric, us)[0],
            }

        total_extra = full_run.fuel - base_energy
        total_pct = (total_extra / base_energy * 100.0) if base_energy > 0 else 0.0
        base_cost = base_energy * unit_price
        total_cost = full_run.fuel * unit_price
        base_econ, econ_unit = _economy_display(base_energy / dist_km * 100.0, electric, us)
        full_econ, _ = _economy_display(full_run.fuel / dist_km * 100.0, electric, us)
        regen_pct = round((resistance.REGEN if (electric or econ.hybrid) else 0.0) * 100)

        return {
            "vehicle": key,
            "label": _VEHICLE_LABELS[key],
            "regen_pct": regen_pct,
            "base_cost": round(base_cost, 2),
            "total_cost": round(total_cost, 2),
            "cost_delta": round(total_cost - base_cost, 2),
            "total_pct": round(total_pct, 1),
            "base_economy": base_econ,
            "economy": full_econ,
            "economy_unit": econ_unit,
            "breakdown": breakdown,
        }

    vehicles = {k: evaluate_vehicle(k) for k in ("gas", "hybrid", "ev")}
    gas_v, hyb_v, ev_v = vehicles["gas"], vehicles["hybrid"], vehicles["ev"]

    hill_cost_gap = gas_v["breakdown"]["hills"]["cost"] - ev_v["breakdown"]["hills"]["cost"]
    gas_hill_pct = gas_v["breakdown"]["hills"]["pct"]
    ev_hill_pct = ev_v["breakdown"]["hills"]["pct"]
    if trailer_obj:
        takeaway = (
            f"Towing a {trailer_kind} trailer ({trailer_weight_disp:g} {mass_unit}) at {speed:g} {speed_unit} "
            f"adds {gas_v['breakdown']['towing']['pct']:+.1f}% from trailer drag & weight alone "
            f"(+{money(gas_v['breakdown']['towing']['cost'], currency)} over {distance:g} {dist_unit}). "
            f"On a {grade_pct:g}% round-trip grade, regen ({ev_v['regen_pct']}%) keeps EV hill cost to "
            f"{money(ev_v['breakdown']['hills']['cost'], currency)} vs {money(gas_v['breakdown']['hills']['cost'], currency)} for gas."
        )
    elif grade_pct > 0:
        if ev_hill_pct < gas_hill_pct:
            hill_note = (
                f"EV's {ev_v['regen_pct']}% regen holds hill loss to {ev_hill_pct:+.1f}% "
                f"({money(ev_v['breakdown']['hills']['cost'], currency)}) vs {gas_hill_pct:+.1f}% "
                f"({money(gas_v['breakdown']['hills']['cost'], currency)}) in a gas car"
            )
        else:
            hill_note = (
                f"despite an EV's heavier battery, its {ev_v['regen_pct']}% regen recovers downhill energy "
                f"({ev_hill_pct:+.1f}%, {money(ev_v['breakdown']['hills']['cost'], currency)}) "
                f"compared with {gas_hill_pct:+.1f}% ({money(gas_v['breakdown']['hills']['cost'], currency)}) in a gas car"
            )
        takeaway = (
            f"On a {grade_pct:g}% round-trip grade, {hill_note}. "
            f"Combined with wind and rain over {distance:g} {dist_unit}, extra cost is "
            f"{money(gas_v['cost_delta'], currency)} (gas) vs {money(ev_v['cost_delta'], currency)} (EV)."
        )
    else:
        takeaway = (
            f"On flat roads at {speed:g} {speed_unit}, wind and rain shift energy use by "
            f"{gas_v['total_pct']:+.1f}% (gas), {hyb_v['total_pct']:+.1f}% (hybrid), and {ev_v['total_pct']:+.1f}% (EV)."
        )

    kpis = [
        {"id": "gas_total", "label": "Gas (0% regen)", "value": f"{gas_v['total_pct']:+.1f}%",
         "raw": gas_v["total_pct"], "delta": f"{money(gas_v['cost_delta'], currency)} over {distance:g} {dist_unit}"},
        {"id": "hybrid_total", "label": "Hybrid (65% regen)", "value": f"{hyb_v['total_pct']:+.1f}%",
         "raw": hyb_v["total_pct"], "delta": f"{money(hyb_v['cost_delta'], currency)} over {distance:g} {dist_unit}"},
        {"id": "ev_total", "label": "EV (65% regen)", "value": f"{ev_v['total_pct']:+.1f}%",
         "raw": ev_v["total_pct"], "delta": f"{money(ev_v['cost_delta'], currency)} over {distance:g} {dist_unit}"},
        {"id": "regen_savings", "label": "Hill extra cost: Gas vs EV",
         "value": f"{money(gas_v['breakdown']['hills']['cost'], currency)} vs {money(ev_v['breakdown']['hills']['cost'], currency)}",
         "raw": round(hill_cost_gap, 2), "delta": f"{gas_hill_pct:+.1f}% vs {ev_hill_pct:+.1f}%"},
    ]

    refs = {"epa-test-cars", "nrel-grade", "vti-wet-road", "ornl-towing"}
    return {
        "lab": "towing",
        "title": "Hills, Regen, Towing, Wind & Rain",
        "subtitle": "Wheel-force physics: why gas cars waste descents in brakes and trailer aero drag surges with speed.",
        "units": units,
        "currency": currency,
        "params": {
            "grade_pct": round(grade_pct, 1),
            "trailer": trailer_kind,
            "trailer_weight": trailer_weight_disp,
            "trailer_weight_unit": mass_unit,
            "headwind": round(headwind_disp, 1),
            "speed_unit": speed_unit,
            "rain": rain,
            "speed": round(speed, 1),
            "distance": round(distance, 1),
            "distance_unit": dist_unit,
            "fuel_price": round(fuel_price, 3),
            "kwh_price": round(kwh_price, 3),
        },
        "causes": ("hills", "wind", "rain", "towing"),
        "vehicles": vehicles,
        "kpis": kpis,
        "takeaway": takeaway,
        "references": references.cite(refs),
    }


# ---- Lab 5: Grid CO2 & "When Does an EV Beat a Hybrid?"


def _resolve_grid_code(code: str) -> tuple[str, emissions.Grid]:
    cleaned = code.strip().upper()
    if "-" in cleaned:
        cc, reg = cleaned.split("-", 1)
        g = emissions.grid(cc, reg)
    else:
        g = emissions.grid(cleaned, None)
    if not g.known:
        raise ValueError(f"unknown country or region '{code}'")
    return cleaned, g


def _lab_grid(params: dict[str, Any]) -> dict[str, Any]:
    units = _units(params)
    us = units == "us"
    dist_unit = "mi" if us else "km"
    rate_unit = f"g CO2e/{dist_unit}"

    country_param = params.get("country")
    selected_country: str | None = None
    selected_source = "Custom grid intensity"
    if "grid_g_per_kwh" in params and params["grid_g_per_kwh"] not in (None, ""):
        grid_g = _num(params, "grid_g_per_kwh", 400.0, 0.0, 900.0, aliases=("grid",))
        if country_param:
            selected_country = str(country_param).strip().upper()
    elif country_param not in (None, ""):
        selected_country, g_obj = _resolve_grid_code(str(country_param))
        grid_g = g_obj.g_per_kwh
        selected_source = g_obj.what
    else:
        default_code = "US" if us else "DE"
        selected_country, g_obj = _resolve_grid_code(default_code)
        grid_g = g_obj.g_per_kwh
        selected_source = g_obj.what

    if us:
        gas_mpg = _num(params, "gas_mpg", 31.0, 5.0, 120.0)
        hybrid_mpg = _num(params, "hybrid_mpg", 51.0, 10.0, 150.0)
        ev_kwh_100mi = _num(params, "ev_kwh_per_100mi", 28.0, 10.0, 90.0, aliases=("ev_kwh100mi",))
        gas_l100 = mpg_to_l100km(gas_mpg)
        hybrid_l100 = mpg_to_l100km(hybrid_mpg)
        ev_kwh_100km = ev_kwh_100mi / KM_PER_MI
    else:
        if "gas_mpg" in params and params["gas_mpg"] not in (None, ""):
            gas_mpg = _num(params, "gas_mpg", 31.0, 5.0, 120.0)
            gas_l100 = mpg_to_l100km(gas_mpg)
        else:
            gas_l100 = _num(params, "gas_l100km", 7.6, 2.0, 40.0)
            gas_mpg = mpg_to_l100km(gas_l100)
        if "hybrid_mpg" in params and params["hybrid_mpg"] not in (None, ""):
            hybrid_mpg = _num(params, "hybrid_mpg", 51.0, 10.0, 150.0)
            hybrid_l100 = mpg_to_l100km(hybrid_mpg)
        else:
            hybrid_l100 = _num(params, "hybrid_l100km", 4.6, 1.5, 25.0)
            hybrid_mpg = mpg_to_l100km(hybrid_l100)
        if "ev_kwh_per_100mi" in params and params["ev_kwh_per_100mi"] not in (None, ""):
            ev_kwh_100mi = _num(params, "ev_kwh_per_100mi", 28.0, 10.0, 90.0, aliases=("ev_kwh100mi",))
            ev_kwh_100km = ev_kwh_100mi / KM_PER_MI
        else:
            ev_kwh_100km = _num(params, "ev_kwh_per_100km", 17.4, 6.0, 55.0, aliases=("ev_kwh100km",))
            ev_kwh_100mi = ev_kwh_100km * KM_PER_MI

    # Total well-to-wheel CO2e per litre of gasoline (DESNZ 2026)
    gas_exhaust_kg_l, gas_total_kg_l = emissions.fuel_factors("gasoline")
    gas_g_km = gas_l100 / 100.0 * gas_total_kg_l * 1000.0
    hybrid_g_km = hybrid_l100 / 100.0 * gas_total_kg_l * 1000.0
    gas_exhaust_g_km = gas_l100 / 100.0 * gas_exhaust_kg_l * 1000.0
    hybrid_exhaust_g_km = hybrid_l100 / 100.0 * gas_exhaust_kg_l * 1000.0

    scale_dist = KM_PER_MI if us else 1.0
    gas_g_dist = gas_g_km * scale_dist
    hybrid_g_dist = hybrid_g_km * scale_dist

    # Exact crossover grid intensities (g CO2e/kWh at the charger), invariant to units.
    ev_kwh_per_km = ev_kwh_100km / 100.0
    crossover_hybrid = hybrid_g_km / ev_kwh_per_km
    crossover_gas = gas_g_km / ev_kwh_per_km

    def ev_g_dist(g_kwh: float) -> float:
        return ev_kwh_per_km * g_kwh * scale_dist

    points = [
        {
            "grid_g_per_kwh": float(g),
            "ev_g_per_dist": round(ev_g_dist(float(g)), 1),
            "hybrid_g_per_dist": round(hybrid_g_dist, 1),
            "gas_g_per_dist": round(gas_g_dist, 1),
        }
        for g in range(0, 950, 100)
    ]

    presets_out = []
    for code, label in _GRID_PRESETS:
        _, g_obj = _resolve_grid_code(code)
        ev_val = ev_g_dist(g_obj.g_per_kwh)
        presets_out.append({
            "code": code,
            "label": label,
            "g_per_kwh": round(g_obj.g_per_kwh, 1),
            "source": g_obj.what,
            "ev_g_per_dist": round(ev_val, 1),
            "beats_hybrid": g_obj.g_per_kwh < crossover_hybrid,
            "beats_gas": g_obj.g_per_kwh < crossover_gas,
        })

    sel_ev = ev_g_dist(grid_g)
    vs_gas_pct = (sel_ev / gas_g_dist - 1.0) * 100.0 if gas_g_dist > 0 else 0.0
    vs_hybrid_pct = (sel_ev / hybrid_g_dist - 1.0) * 100.0 if hybrid_g_dist > 0 else 0.0

    selected = {
        "grid_g_per_kwh": round(grid_g, 1),
        "country": selected_country,
        "source": selected_source,
        "ev_g_per_dist": round(sel_ev, 1),
        "hybrid_g_per_dist": round(hybrid_g_dist, 1),
        "gas_g_per_dist": round(gas_g_dist, 1),
        "hybrid_exhaust_g_per_dist": round(hybrid_exhaust_g_km * scale_dist, 1),
        "gas_exhaust_g_per_dist": round(gas_exhaust_g_km * scale_dist, 1),
        "ev_vs_gas_pct": round(vs_gas_pct, 1),
        "ev_vs_hybrid_pct": round(vs_hybrid_pct, 1),
        "ev_beats_hybrid": grid_g < crossover_hybrid,
        "ev_beats_gas": grid_g < crossover_gas,
    }

    crossovers = {
        "beats_hybrid_below_g_per_kwh": round(crossover_hybrid, 1),
        "beats_gas_below_g_per_kwh": round(crossover_gas, 1),
    }

    if sel_ev < hybrid_g_dist and sel_ev < gas_g_dist:
        verdict = f"cuts CO2e by {-vs_hybrid_pct:.0f}% vs the hybrid and {-vs_gas_pct:.0f}% vs the gas car"
    elif sel_ev < hybrid_g_dist:
        verdict = f"cuts CO2e by {-vs_hybrid_pct:.0f}% vs the hybrid, while emitting {vs_gas_pct:.0f}% more than the gas car"
    elif sel_ev < gas_g_dist:
        verdict = f"emits {vs_hybrid_pct:.0f}% more than the hybrid, though still {-vs_gas_pct:.0f}% less than the gas car"
    else:
        verdict = f"emits {vs_hybrid_pct:.0f}% more than the hybrid and {vs_gas_pct:.0f}% more than the gas car on this grid"
    takeaway = (
        f"At {grid_g:.0f} g CO2e/kWh ({selected_source}), an EV emits {sel_ev:.0f} {rate_unit}, which {verdict}. "
        f"This EV beats the hybrid on any grid cleaner than {crossover_hybrid:.0f} g CO2e/kWh, "
        f"and beats the gas car below {crossover_gas:.0f} g CO2e/kWh."
    )

    kpis = [
        {"id": "ev_co2", "label": "EV emissions", "value": f"{sel_ev:.0f} {rate_unit}", "raw": round(sel_ev, 1),
         "delta": f"{vs_gas_pct:+.0f}% vs gas"},
        {"id": "hybrid_co2", "label": "Hybrid (WTW)", "value": f"{hybrid_g_dist:.0f} {rate_unit}",
         "raw": round(hybrid_g_dist, 1), "delta": f"EV is {vs_hybrid_pct:+.0f}%"},
        {"id": "crossover_hybrid", "label": "EV beats Hybrid below", "value": f"{crossover_hybrid:.0f} g/kWh",
         "raw": round(crossover_hybrid, 1)},
        {"id": "crossover_gas", "label": "EV beats Gas below", "value": f"{crossover_gas:.0f} g/kWh",
         "raw": round(crossover_gas, 1)},
    ]

    refs = {"desnz-2026", "epa-co2-per-gallon", "grid-co2", "egrid-2023"}
    return {
        "lab": "grid",
        "title": "Grid CO2 & EV vs. Hybrid Crossover",
        "subtitle": "Total well-to-wheel CO2e including fuel production and grid transmission losses.",
        "units": units,
        "rate_unit": rate_unit,
        "params": {
            "grid_g_per_kwh": round(grid_g, 1),
            "country": selected_country,
            "gas_mpg": round(gas_mpg, 1),
            "hybrid_mpg": round(hybrid_mpg, 1),
            "ev_kwh_per_100mi": round(ev_kwh_100mi, 1),
            "gas_l100km": round(gas_l100, 1),
            "hybrid_l100km": round(hybrid_l100, 1),
            "ev_kwh_per_100km": round(ev_kwh_100km, 1),
        },
        "selected": selected,
        "crossovers": crossovers,
        "presets": presets_out,
        "points": points,
        "kpis": kpis,
        "takeaway": takeaway,
        "references": references.cite(refs),
    }


# ---- Lab 6: Cycling Energy, Aerodynamics & Physiology


def _cycling_air_density(altitude_m: float, temp_c: float = 15.0) -> float:
    """Barometric air density (kg/m^3) adjusted for altitude and temperature (ISA 15 C reference)."""
    return _CYCLING_RHO * math.exp(-altitude_m / 8500.0) * (288.15 / (273.15 + temp_c))


def _cycling_altitude_retention(altitude_m: float) -> float:
    """Non-acclimatized cyclist VO2 max retention factor across 0-4,000 m (Bassett et al. 1999)."""
    x = altitude_m / 1000.0
    return max(0.55, min(1.0, 0.00178 * x**3 - 0.0143 * x**2 - 0.0407 * x + 1.0))


def _cycling_apparent_temp_c(temp_c: float, humidity_pct: float) -> float:
    """NWS Steadman/Rothfusz heat index in C with low/high RH adjustments and 60 C physical ceiling."""
    if temp_c < 26.0:
        return temp_c
    tf = temp_c * 1.8 + 32.0
    rh = humidity_pct
    hi_simple = 0.5 * (tf + 61.0 + (tf - 68.0) * 1.2 + rh * 0.094)
    if 0.5 * (hi_simple + tf) < 80.0:
        hi_f = hi_simple
    else:
        hi_f = (
            -42.379
            + 2.04901523 * tf
            + 10.14333127 * rh
            - 0.22475541 * tf * rh
            - 0.00683783 * tf * tf
            - 0.05481717 * rh * rh
            + 0.00122874 * tf * tf * rh
            + 0.00085282 * tf * rh * rh
            - 0.00000199 * tf * tf * rh * rh
        )
        if rh < 13.0 and 80.0 <= tf <= 112.0:
            hi_f -= ((13.0 - rh) / 4.0) * math.sqrt((17.0 - abs(tf - 95.0)) / 17.0)
        elif rh > 85.0 and 80.0 <= tf <= 87.0:
            hi_f += ((rh - 85.0) / 10.0) * ((87.0 - tf) / 5.0)
    return min(60.0, max(temp_c, (hi_f - 32.0) / 1.8))


def _cycling_heat_stress(apparent_c: float) -> str:
    if apparent_c < 26.0:
        return "Low"
    if apparent_c < 32.0:
        return "Moderate"
    if apparent_c < 39.0:
        return "High"
    if apparent_c < 52.0:
        return "Very high"
    return "Extreme"


def _cycling_vam_label(vam_m_per_h: float) -> str:
    if vam_m_per_h <= 0.0:
        return "Flat"
    if vam_m_per_h < 450.0:
        return "Easy touring"
    if vam_m_per_h < 700.0:
        return "Recreational"
    if vam_m_per_h < 1000.0:
        return "Strong club"
    if vam_m_per_h < 1350.0:
        return "Racing"
    return "Pro-level"


def _cycling_te_label(te: float) -> str:
    if te < 2.0:
        return "Recovery"
    if te < 3.0:
        return "Maintaining"
    if te < 4.0:
        return "Improving"
    if te < 4.6:
        return "Highly improving"
    return "Overreaching"


def _cycling_jeukendrup(ride_min: float, carbs_g_per_hr: float) -> tuple[int, str]:
    """Jeukendrup (2014) duration-based carbohydrate fueling target and gut transport mix."""
    if ride_min < 45.0:
        return 0, "Water only (short ride)"
    scaled = max(0, round(carbs_g_per_hr * 0.75))
    if ride_min < 75.0:
        return min(30, scaled), "Single-source carbs (up to 60 g/h)"
    if ride_min <= 150.0:
        return min(60, scaled), "Single-source carbs (up to 60 g/h)"
    rec = min(90, scaled)
    mix = "Single-source carbs (up to 60 g/h)" if rec <= 60 else "Dual-source glucose:fructose (60-90 g/h)"
    return rec, mix


def _martin_power_terms(
    v: float,
    m_total_kg: float,
    cda_m2: float,
    crr: float,
    grade: float,
    v_wind: float,
    rho: float = _CYCLING_RHO,
) -> tuple[float, float, float, float]:
    """Martin et al. (1998) road cycling power components at the pedals (W): aero, rolling+bearings, gravity, total."""
    theta = math.atan(grade)
    p_at = 0.5 * rho * (cda_m2 + _CYCLING_F_W) * (v + v_wind) * abs(v + v_wind) * v
    p_rr = crr * m_total_kg * _CYCLING_G * math.cos(theta) * v
    p_pe = m_total_kg * _CYCLING_G * math.sin(theta) * v
    p_wb = v * (91.0 + 8.7 * v) * 1e-3
    inv_eff = 1.0 / _CYCLING_CHAIN_EFF
    aero_w = p_at * inv_eff
    roll_w = (p_rr + p_wb) * inv_eff
    grav_w = p_pe * inv_eff
    return aero_w, roll_w, grav_w, aero_w + roll_w + grav_w


def _solve_cycling_speed(
    power_w: float,
    m_total_kg: float,
    cda_m2: float,
    crr: float,
    grade: float,
    v_wind: float,
    rho: float = _CYCLING_RHO,
) -> float:
    """Solve Martin et al. (1998) cubic power balance for steady speed v (m/s) via deterministic bisection."""
    lo, hi = 0.0, 40.0
    while _martin_power_terms(hi, m_total_kg, cda_m2, crr, grade, v_wind, rho)[3] < power_w and hi < 120.0:
        hi *= 1.5
    if v_wind < 0.0:
        w_abs = -v_wind
        if _martin_power_terms(w_abs, m_total_kg, cda_m2, crr, grade, v_wind, rho)[3] <= power_w:
            lo = w_abs
        else:
            hi = w_abs
    for _ in range(60):
        mid = 0.5 * (lo + hi)
        if _martin_power_terms(mid, m_total_kg, cda_m2, crr, grade, v_wind, rho)[3] < power_w:
            lo = mid
        else:
            hi = mid
    return max(1e-3, 0.5 * (lo + hi))


def _vo2_classification(vo2_max: float) -> str:
    if vo2_max < 35.0:
        return "Poor"
    if vo2_max < 42.0:
        return "Fair"
    if vo2_max < 49.0:
        return "Good"
    if vo2_max < 56.0:
        return "Excellent"
    return "Superior"


def _format_hm(minutes: float) -> str:
    total = max(0, round(minutes))
    h, m = divmod(total, 60)
    return f"{h} h {m:02d} min" if h else f"{m} min"


def _lab_cycling(params: dict[str, Any]) -> dict[str, Any]:
    units = _units(params)
    us = units == "us"
    dist_unit = "mi" if us else "km"
    elev_unit = "ft" if us else "m"
    speed_unit = "mph" if us else "km/h"
    mass_unit = "lb" if us else "kg"
    temp_unit = "°F" if us else "°C"
    vam_unit = "ft/h" if us else "m/h"
    currency = str(params.get("currency") or ("USD" if us else "EUR")).strip().upper()

    if "distance_km" in params and params["distance_km"] not in (None, ""):
        dist_km = _num(params, "distance_km", 50.0, 10.0, 200.0)
        dist_disp = dist_km / KM_PER_MI if us else dist_km
    else:
        d_default = 30.0 if us else 50.0
        d_lo, d_hi = (6.0, 125.0) if us else (10.0, 200.0)
        dist_disp = _num(params, "distance", d_default, d_lo, d_hi)
        dist_km = dist_disp * KM_PER_MI if us else dist_disp
        dist_km = min(max(dist_km, 10.0), 200.0)
        if us:
            dist_disp = dist_km / KM_PER_MI

    if "climb_m" in params and params["climb_m"] not in (None, ""):
        climb_m = _num(params, "climb_m", 500.0, 0.0, 2500.0)
        climb_disp = climb_m * FT_PER_M if us else climb_m
    else:
        c_default = 1640.0 if us else 500.0
        c_hi = 8205.0 if us else 2500.0
        climb_disp = _num(params, "climb", c_default, 0.0, c_hi)
        climb_m = climb_disp * M_PER_FT if us else climb_disp
        climb_m = min(max(climb_m, 0.0), 2500.0)
        if us:
            climb_disp = climb_m * FT_PER_M

    if "wind_kmh" in params and params["wind_kmh"] not in (None, ""):
        wind_kmh = _num(params, "wind_kmh", 0.0, -30.0, 40.0)
        wind_disp = wind_kmh / KM_PER_MI if us else wind_kmh
    else:
        w_lo, w_hi = (-20.0, 25.0) if us else (-30.0, 40.0)
        wind_disp = _num(params, "wind", 0.0, w_lo, w_hi, aliases=("headwind",))
        wind_kmh = wind_disp * KM_PER_MI if us else wind_disp
        wind_kmh = min(max(wind_kmh, -30.0), 40.0)
        if us:
            wind_disp = wind_kmh / KM_PER_MI

    if "altitude_m" in params and params["altitude_m"] not in (None, ""):
        altitude_m = _num(params, "altitude_m", 0.0, 0.0, 4000.0)
        altitude_disp = altitude_m * FT_PER_M if us else altitude_m
    else:
        a_hi = 13125.0 if us else 4000.0
        altitude_disp = _num(params, "altitude", 0.0, 0.0, a_hi)
        altitude_m = altitude_disp * M_PER_FT if us else altitude_disp
        altitude_m = min(max(altitude_m, 0.0), 4000.0)
        if us:
            altitude_disp = altitude_m * FT_PER_M

    if "temp_c" in params and params["temp_c"] not in (None, ""):
        temp_c = _num(params, "temp_c", 20.0, 0.0, 40.0)
    else:
        default_temp = 68.0 if us else 20.0
        lo_t, hi_t = (32.0, 104.0) if us else (0.0, 40.0)
        temp_disp_in = _num(params, "temp", default_temp, lo_t, hi_t)
        temp_c = min(max(_disp_to_c(temp_disp_in, us), 0.0), 40.0)
    temp_disp = _c_to_disp(temp_c, us)

    humidity_pct = _num(params, "humidity_pct", 50.0, 20.0, 95.0, aliases=("humidity",))
    intake_g_per_hr = _num(params, "intake_g_per_hr", 30.0, 0.0, 90.0, aliases=("intake",))
    max_grade_pct = _num(params, "max_grade_pct", 8.0, 2.0, 20.0, aliases=("max_grade",))

    # Bike weight (parsed first so legacy combined weight_kg can derive rider_weight_kg cleanly)
    if "bike_weight_kg" in params and params["bike_weight_kg"] not in (None, ""):
        bike_weight_kg = _num(params, "bike_weight_kg", 9.5, 6.5, 22.0)
        bike_weight_disp = bike_weight_kg * LB_PER_KG if us else bike_weight_kg
    elif "bike_weight" in params and params["bike_weight"] not in (None, ""):
        bw_lo, bw_hi = (14.0, 49.0) if us else (6.5, 22.0)
        bike_weight_disp = _num(params, "bike_weight", 21.0 if us else 9.5, bw_lo, bw_hi)
        bike_weight_kg = bike_weight_disp * KG_PER_LB if us else bike_weight_disp
        bike_weight_kg = min(max(bike_weight_kg, 6.5), 22.0)
        if us:
            bike_weight_disp = bike_weight_kg * LB_PER_KG
    else:
        bike_weight_disp = 21.0 if us else 9.5
        bike_weight_kg = min(max(bike_weight_disp * KG_PER_LB if us else bike_weight_disp, 6.5), 22.0)
        if us:
            bike_weight_disp = bike_weight_kg * LB_PER_KG

    # Rider weight (with backward compatibility for legacy total weight_kg / weight)
    if "rider_weight_kg" in params and params["rider_weight_kg"] not in (None, ""):
        rider_weight_kg = _num(params, "rider_weight_kg", 75.0, 45.0, 130.0)
        rider_weight_disp = rider_weight_kg * LB_PER_KG if us else rider_weight_kg
    elif "rider_weight" in params and params["rider_weight"] not in (None, ""):
        rw_lo, rw_hi = (99.0, 290.0) if us else (45.0, 130.0)
        rider_weight_disp = _num(params, "rider_weight", 165.0 if us else 75.0, rw_lo, rw_hi)
        rider_weight_kg = rider_weight_disp * KG_PER_LB if us else rider_weight_disp
        rider_weight_kg = min(max(rider_weight_kg, 45.0), 130.0)
        if us:
            rider_weight_disp = rider_weight_kg * LB_PER_KG
    elif "weight_kg" in params and params["weight_kg"] not in (None, ""):
        legacy_total_kg = _num(params, "weight_kg", 84.5, 55.0, 152.0)
        rider_weight_kg = min(max(legacy_total_kg - bike_weight_kg, 45.0), 130.0)
        rider_weight_disp = rider_weight_kg * LB_PER_KG if us else rider_weight_kg
    elif "weight" in params and params["weight"] not in (None, ""):
        wt_lo, wt_hi = (120.0, 335.0) if us else (55.0, 152.0)
        legacy_disp = _num(params, "weight", 186.0 if us else 84.5, wt_lo, wt_hi)
        legacy_total_kg = legacy_disp * KG_PER_LB if us else legacy_disp
        rider_weight_kg = min(max(legacy_total_kg - bike_weight_kg, 45.0), 130.0)
        rider_weight_disp = rider_weight_kg * LB_PER_KG if us else rider_weight_kg
    else:
        rider_weight_disp = 165.0 if us else 75.0
        rider_weight_kg = min(max(rider_weight_disp * KG_PER_LB if us else rider_weight_disp, 45.0), 130.0)
        if us:
            rider_weight_disp = rider_weight_kg * LB_PER_KG

    total_mass_kg = rider_weight_kg + bike_weight_kg
    total_mass_disp = total_mass_kg * LB_PER_KG if us else total_mass_kg

    raw_bike_aero = params.get("bike_aero")
    if raw_bike_aero in (None, ""):
        raw_bike_aero = params.get("bike_type")
    bike_aero = str(raw_bike_aero or "road").strip().lower()
    if bike_aero not in _CYCLING_BIKE_AERO:
        raise ValueError(f"bike_aero must be one of {', '.join(_CYCLING_BIKE_AERO)}")

    position = str(params.get("position") or "hoods").strip().lower()
    if position not in _CYCLING_POSITION_CDA:
        raise ValueError(f"position must be one of {', '.join(_CYCLING_POSITION_CDA)}")

    clothing = str(params.get("clothing") or "fitted_kit").strip().lower()
    if clothing not in _CYCLING_CLOTHING_CDA:
        raise ValueError(f"clothing must be one of {', '.join(_CYCLING_CLOTHING_CDA)}")

    helmet = str(params.get("helmet") or "standard").strip().lower()
    if helmet not in _CYCLING_HELMET_CDA:
        raise ValueError(f"helmet must be one of {', '.join(_CYCLING_HELMET_CDA)}")

    vo2_max = _num(params, "vo2_max", 48.0, 28.0, 85.0)
    resting_hr = _num(params, "resting_hr", 58.0, 38.0, 90.0)
    max_hr = _num(params, "max_hr", 185.0, 140.0, 215.0)
    max_hr = max(max_hr, resting_hr + 40.0)
    zone = _whole(params, "zone", 2, 1, 5)
    default_carb_price = _CYCLING_DEFAULT_CARB_PRICE.get(currency, prices.CARB_USD_PER_100KCAL)
    carb_price = _num(params, "carb_price", default_carb_price, 0.10, 3.00, aliases=("price",))

    # 1. Aerodynamics (Heil 2001 body-mass scaling + Crouch et al. 2017 equipment CdA) & Altitude/temp air density (Bassett et al. 1999)
    rho = _cycling_air_density(altitude_m, temp_c)
    alt_factor = _cycling_altitude_retention(altitude_m)
    bike_cda, crr = _CYCLING_BIKE_AERO[bike_aero]
    mass_scale = (rider_weight_kg / 75.0) ** _CYCLING_MASS_EXPONENT
    cda_m2 = max(
        0.18,
        _CYCLING_POSITION_CDA[position] * mass_scale
        + bike_cda
        + _CYCLING_CLOTHING_CDA[clothing]
        + _CYCLING_HELMET_CDA[helmet],
    )
    race_cda_m2 = max(
        0.18,
        _CYCLING_POSITION_CDA["aero_bars"] * mass_scale
        + _CYCLING_BIKE_AERO["aero"][0]
        + _CYCLING_CLOTHING_CDA["skinsuit"]
        + _CYCLING_HELMET_CDA["tt_helmet"],
    )

    # 2. Altitude-adjusted ACSM leg-cycling VO2 -> MAP & FTP (Bassett 1999; Coyle 1991; Hawley & Noakes 1992)
    map_sea_w = max(40.0, ((vo2_max - _CYCLING_VO2_UNLOADED) * rider_weight_kg) / _CYCLING_VO2_PER_W)
    ftp_sea_w_raw = _CYCLING_FTP_OF_MAP * map_sea_w
    ftp_sea_w = round(ftp_sea_w_raw)

    vo2_max_eff = vo2_max * alt_factor
    map_w = max(40.0, ((vo2_max_eff - _CYCLING_VO2_UNLOADED) * rider_weight_kg) / _CYCLING_VO2_PER_W)
    ftp_w_raw = _CYCLING_FTP_OF_MAP * map_w
    ftp_w = round(ftp_w_raw)
    altitude_power_loss_pct = round(max(0.0, (1.0 - ftp_w_raw / ftp_sea_w_raw) * 100.0), 1) if ftp_sea_w_raw > 0 else 0.0
    w_per_kg = round(ftp_w_raw / rider_weight_kg, 2)
    vo2_class = _vo2_classification(vo2_max)

    # 3. Karvonen (1957) & Swain & Leutholtz (1997) coupled HRR = %VO2R zones
    hrr = max_hr - resting_hr
    vo2_r = max(1.0, vo2_max_eff - _CYCLING_VO2_REST)

    def _power_to_vo2_hr(p_w: float) -> tuple[float, int]:
        vo2_rel = (_CYCLING_VO2_PER_W * p_w) / rider_weight_kg + _CYCLING_VO2_UNLOADED
        vo2r_frac = min(1.0, max(0.0, (vo2_rel - _CYCLING_VO2_REST) / vo2_r))
        return vo2_rel, round(resting_hr + vo2r_frac * hrr)

    zones_table: list[dict[str, Any]] = []
    sel_zone_info: dict[str, Any] = {}
    for z_num, z_name, lo_f, hi_f, mid_f, z_rer in _CYCLING_ZONES:
        p_lo = min(map_w, ftp_w_raw * lo_f)
        p_hi = min(map_w, ftp_w_raw * hi_f)
        p_mid = min(map_w, ftp_w_raw * mid_f)
        _, hr_lo = _power_to_vo2_hr(p_lo)
        _, hr_hi = _power_to_vo2_hr(p_hi)
        vo2_mid, hr_mid = _power_to_vo2_hr(p_mid)
        f_o2 = (z_rer - 0.707) / (1.0 - 0.707)
        z_carb_frac = max(0.25, min(0.97, f_o2 * 5.047 / (3.941 + 1.106 * z_rer)))
        z_carb_pct = round(z_carb_frac * 100.0)
        row = {
            "zone": z_num,
            "name": z_name,
            "hr_low": hr_lo,
            "hr_high": hr_hi,
            "power_w": round(p_mid),
            "carb_pct": z_carb_pct,
        }
        zones_table.append(row)
        if z_num == zone:
            sel_zone_info = {
                "name": z_name,
                "mid_f": mid_f,
                "power_w": p_mid,
                "hr_bpm": hr_mid,
                "vo2_rel": vo2_mid,
                "rer": z_rer,
                "carb_frac": z_carb_frac,
                "carb_pct": z_carb_pct,
            }

    target_power_w = sel_zone_info["power_w"]
    target_hr_bpm = sel_zone_info["hr_bpm"]
    vo2_rel = sel_zone_info["vo2_rel"]
    rer = sel_zone_info["rer"]
    carb_frac = sel_zone_info["carb_frac"]
    carb_pct = sel_zone_info["carb_pct"]
    fat_pct = 100 - carb_pct

    # 4. Indirect calorimetry (Weir 1949; Peronnet & Massicotte 1991) & temp/humidity sweat rate (Sawka 2007; Baker 2017)
    vo2_l_min = vo2_rel * rider_weight_kg / 1000.0
    kcal_per_l_o2 = 3.941 + 1.106 * rer
    kcal_per_min = vo2_l_min * kcal_per_l_o2
    p_met_w = kcal_per_min * 4184.0 / 60.0
    gross_eff = target_power_w / p_met_w if p_met_w > 0 else 0.22
    p_heat_w = max(0.0, p_met_w - target_power_w)
    evap_share = min(0.85, max(0.35, 0.45 + 0.015 * (temp_c - 15.0)))
    hum_factor = 1.0 + max(0.0, humidity_pct - 65.0) * 0.006
    sweat_l_per_h = min(2.2, max(0.35, evap_share * p_heat_w / 674.0 * hum_factor))

    # 5. Route speed & energy evaluation via Martin et al. (1998)
    distance_m = dist_km * 1000.0
    wind_ms = wind_kmh / 3.6
    v_flat = _solve_cycling_speed(target_power_w, total_mass_kg, cda_m2, crr, 0.0, wind_ms, rho)
    v_flat_calm = _solve_cycling_speed(target_power_w, total_mass_kg, cda_m2, crr, 0.0, 0.0, rho)
    flat_calm_s = distance_m / v_flat_calm
    flat_kcal_raw = kcal_per_min * (flat_calm_s / 60.0)

    def evaluate(cm: float) -> dict[str, Any]:
        if cm > 0.0:
            d_climb = min(distance_m, cm / _CYCLING_CLIMB_GRADE)
            sin_theta = min(0.95, cm / d_climb)
            g_climb = sin_theta / math.sqrt(1.0 - sin_theta * sin_theta)
        else:
            d_climb = 0.0
            g_climb = _CYCLING_CLIMB_GRADE
        d_flat = max(0.0, distance_m - d_climb)

        v_climb = _solve_cycling_speed(target_power_w, total_mass_kg, cda_m2, crr, g_climb, wind_ms, rho)
        t_flat_s = d_flat / v_flat
        t_climb_s = d_climb / v_climb if d_climb > 0.0 else 0.0
        saddle_s = t_flat_s + t_climb_s
        saddle_min = saddle_s / 60.0
        avg_kmh = (distance_m / saddle_s) * 3.6 if saddle_s > 0 else v_flat * 3.6
        avg_disp = avg_kmh / KM_PER_MI if us else avg_kmh

        v_climb_calm = _solve_cycling_speed(target_power_w, total_mass_kg, cda_m2, crr, g_climb, 0.0, rho)
        climb_calm_s = (d_flat / v_flat_calm) + (d_climb / v_climb_calm if d_climb > 0.0 else 0.0)

        total_kcal = kcal_per_min * saddle_min
        climb_kcal = kcal_per_min * ((climb_calm_s - flat_calm_s) / 60.0)
        wind_kcal = total_kcal - flat_kcal_raw - climb_kcal

        work_kj = target_power_w * saddle_s / 1000.0
        carbs_g = (total_kcal * carb_frac) / 4.03
        bananas = total_kcal / 105.0
        burritos = total_kcal / 650.0
        cost = total_kcal / 100.0 * carb_price
        return {
            "climb_m": round(cm, 1),
            "climb": round(cm * FT_PER_M) if us else round(cm, 1),
            "climb_unit": elev_unit,
            "kcal": round(total_kcal),
            "work_kj": round(work_kj),
            "carbs_g": round(carbs_g),
            "bananas": round(bananas, 1),
            "burritos": round(burritos, 1),
            "gels": round(total_kcal / 100.0, 1),
            "croissants": round(total_kcal / 270.0, 1),
            "cost": round(cost, 2),
            "saddle_min": round(saddle_min, 1),
            "avg_speed": round(avg_disp, 1),
            "avg_speed_unit": speed_unit,
            "_raw_kcal": total_kcal,
            "_raw_hills": climb_kcal,
            "_raw_wind": wind_kcal,
            "_saddle_s": saddle_s,
            "_t_flat_s": t_flat_s,
            "_t_climb_s": t_climb_s,
            "_d_flat": d_flat,
            "_d_climb": d_climb,
            "_v_climb": v_climb,
            "_g_climb": g_climb,
            "_carbs_g": carbs_g,
        }

    sweep_climbs = [float(c) for c in range(0, 2750, 250)]
    series = [
        {
            "climb_m": pt["climb_m"],
            "climb": pt["climb"],
            "climb_unit": pt["climb_unit"],
            "kcal": pt["kcal"],
            "bananas": pt["bananas"],
            "burritos": pt["burritos"],
            "cost": pt["cost"],
            "saddle_min": pt["saddle_min"],
        }
        for pt in (evaluate(c) for c in sweep_climbs)
    ]

    sel_raw = evaluate(climb_m)
    saddle_s = sel_raw["_saddle_s"]
    saddle_h = saddle_s / 3600.0
    d_flat = sel_raw["_d_flat"]
    d_climb = sel_raw["_d_climb"]
    g_climb = sel_raw["_g_climb"]
    v_climb = sel_raw["_v_climb"]

    # Aero power breakdown (time-weighted over flat + climb segments) & drag delta vs race setup
    af, rf, gf, _ = _martin_power_terms(v_flat, total_mass_kg, cda_m2, crr, 0.0, wind_ms, rho)
    ac, rc, gc, _ = _martin_power_terms(v_climb, total_mass_kg, cda_m2, crr, g_climb, wind_ms, rho)
    aero_w_raw = (af * sel_raw["_t_flat_s"] + ac * sel_raw["_t_climb_s"]) / saddle_s
    roll_w_raw = (rf * sel_raw["_t_flat_s"] + rc * sel_raw["_t_climb_s"]) / saddle_s
    grav_w_raw = (gf * sel_raw["_t_flat_s"] + gc * sel_raw["_t_climb_s"]) / saddle_s
    total_w_int = round(target_power_w)
    grav_w_int = round(grav_w_raw)
    rolling_w_int = max(0, round(roll_w_raw))
    aero_w_int = total_w_int - rolling_w_int - grav_w_int
    aero_pct = max(0, min(100, round((aero_w_raw / target_power_w) * 100.0))) if target_power_w > 0 else 0

    p_at_cur = _martin_power_terms(v_flat, total_mass_kg, cda_m2, crr, 0.0, wind_ms, rho)[0]
    p_at_race = _martin_power_terms(v_flat, total_mass_kg, race_cda_m2, _CYCLING_BIKE_AERO["aero"][1], 0.0, wind_ms, rho)[0]
    drag_delta_w = max(0, round(p_at_cur - p_at_race))

    v_flat_disp = (v_flat * 3.6) / KM_PER_MI if us else (v_flat * 3.6)
    v_climb_disp = (v_climb * 3.6) / KM_PER_MI if us else (v_climb * 3.6)

    aero = {
        "cda_m2": round(cda_m2, 3),
        "crr": round(crr, 4),
        "flat_speed": round(v_flat_disp, 1),
        "flat_speed_unit": speed_unit,
        "climb_speed": round(v_climb_disp, 1),
        "climb_speed_unit": speed_unit,
        "aero_w": aero_w_int,
        "rolling_w": rolling_w_int,
        "gravity_w": grav_w_int,
        "aero_pct": aero_pct,
        "total_w": total_w_int,
        "drag_delta_w": drag_delta_w,
    }

    # 6. Performance, pacing, marginal gains & gearing check (Martin et al. 1998)
    climb_hours = sel_raw["_t_climb_s"] / 3600.0
    if climb_m > 0.0 and climb_hours > 0.0:
        vam_m_per_h = round(climb_m / climb_hours)
        vam_ft_per_h = round(vam_m_per_h * FT_PER_M)
    else:
        vam_m_per_h = 0
        vam_ft_per_h = 0
    vam_disp = vam_ft_per_h if us else vam_m_per_h
    vam_label = "Flat" if climb_m <= 0.0 else _cycling_vam_label(vam_m_per_h)

    v_cross_ms = math.sqrt((crr * total_mass_kg * _CYCLING_G) / (0.5 * rho * (cda_m2 + _CYCLING_F_W)))
    aero_crossover_kmh = round(v_cross_ms * 3.6, 1)
    aero_crossover_mph = round((v_cross_ms * 3.6) / KM_PER_MI, 1)
    aero_crossover_disp = aero_crossover_mph if us else aero_crossover_kmh

    def _ride_time_for(m_kg: float, cda_val: float, crr_val: float) -> float:
        vf = _solve_cycling_speed(target_power_w, m_kg, cda_val, crr_val, 0.0, wind_ms, rho)
        tf = d_flat / vf
        if d_climb > 0.0:
            vc = _solve_cycling_speed(target_power_w, m_kg, cda_val, crr_val, g_climb, wind_ms, rho)
            tc = d_climb / vc
        else:
            tc = 0.0
        return tf + tc

    # Marginal gain 1: Drop 1 kg bike weight
    t_weight = _ride_time_for(total_mass_kg - 1.0, cda_m2, crr)
    p_climb_old = _martin_power_terms(v_climb, total_mass_kg, cda_m2, crr, g_climb, wind_ms, rho)[3]
    p_climb_new = _martin_power_terms(v_climb, total_mass_kg - 1.0, cda_m2, crr, g_climb, wind_ms, rho)[3]
    mg_weight = {
        "id": "weight",
        "label": "Drop 1 kg bike weight",
        "time_saved_min": round(max(0.0, (saddle_s - t_weight) / 60.0), 2),
        "watts_saved_climb": round(max(0.0, p_climb_old - p_climb_new), 1),
    }

    # Marginal gain 2: Clothing upgrade
    p_flat_old = _martin_power_terms(v_flat, total_mass_kg, cda_m2, crr, 0.0, wind_ms, rho)[3]
    if clothing == "jacket":
        target_clothing = "fitted_kit"
        cloth_label = "Fitted kit vs. loose jacket"
    elif clothing == "casual":
        target_clothing = "fitted_kit"
        cloth_label = "Fitted kit vs. casual wear"
    elif clothing == "fitted_kit":
        target_clothing = "skinsuit"
        cloth_label = "Switch to aero skinsuit"
    else:
        target_clothing = "skinsuit"
        cloth_label = "Already in aero skinsuit"
    cda_cloth = max(
        0.18,
        _CYCLING_POSITION_CDA[position] * mass_scale
        + bike_cda
        + _CYCLING_CLOTHING_CDA[target_clothing]
        + _CYCLING_HELMET_CDA[helmet],
    )
    t_cloth = _ride_time_for(total_mass_kg, cda_cloth, crr)
    p_flat_cloth = _martin_power_terms(v_flat, total_mass_kg, cda_cloth, crr, 0.0, wind_ms, rho)[3]
    mg_clothing = {
        "id": "clothing",
        "label": cloth_label,
        "time_saved_min": round(max(0.0, (saddle_s - t_cloth) / 60.0), 2),
        "watts_saved_flat": round(max(0.0, p_flat_old - p_flat_cloth), 1),
    }

    # Marginal gain 3: Riding position upgrade
    if position == "aero_bars":
        target_pos = "aero_bars"
        pos_label = "Already on aero bars"
    elif position == "drops":
        target_pos = "aero_bars"
        pos_label = "Aero bars vs. drops"
    elif position == "hoods":
        target_pos = "drops"
        pos_label = "Ride in drops (vs. hoods)"
    else:
        target_pos = "drops"
        pos_label = "Ride in drops (vs. upright)"
    cda_pos = max(
        0.18,
        _CYCLING_POSITION_CDA[target_pos] * mass_scale
        + bike_cda
        + _CYCLING_CLOTHING_CDA[clothing]
        + _CYCLING_HELMET_CDA[helmet],
    )
    t_pos = _ride_time_for(total_mass_kg, cda_pos, crr)
    p_flat_pos = _martin_power_terms(v_flat, total_mass_kg, cda_pos, crr, 0.0, wind_ms, rho)[3]
    mg_position = {
        "id": "position",
        "label": pos_label,
        "time_saved_min": round(max(0.0, (saddle_s - t_pos) / 60.0), 2),
        "watts_saved_flat": round(max(0.0, p_flat_old - p_flat_pos), 1),
    }

    # Marginal gain 4: Faster road tires (-0.0015 Crr)
    crr_fast = max(0.0022, crr - 0.0015)
    t_tires = _ride_time_for(total_mass_kg, cda_m2, crr_fast)
    p_flat_tires = _martin_power_terms(v_flat, total_mass_kg, cda_m2, crr_fast, 0.0, wind_ms, rho)[3]
    mg_tires = {
        "id": "tires",
        "label": "Faster road tires (-0.0015 Crr)",
        "time_saved_min": round(max(0.0, (saddle_s - t_tires) / 60.0), 2),
        "watts_saved_flat": round(max(0.0, p_flat_old - p_flat_tires), 1),
    }
    marginal_gains = [mg_weight, mg_clothing, mg_position, mg_tires]

    # Steepest climb gearing check
    g_steep = max_grade_pct / 100.0
    v_steep = _solve_cycling_speed(target_power_w, total_mass_kg, cda_m2, crr, g_steep, wind_ms, rho)
    steep_speed_kmh = v_steep * 3.6
    steep_speed_disp = round(steep_speed_kmh / KM_PER_MI if us else steep_speed_kmh, 1)
    wheel_rpm = (v_steep / _CYCLING_WHEEL_CIRC_M) * 60.0
    min_ratio_75 = round(wheel_rpm / 75.0, 2)
    min_ratio_85 = round(wheel_rpm / 85.0, 2)
    cadence_34x28 = round(wheel_rpm / (34.0 / 28.0))
    recommended_gear = _CYCLING_GEAR_COMBOS[-1][0]
    for combo_label, combo_ratio in _CYCLING_GEAR_COMBOS:
        if combo_ratio <= (wheel_rpm / 75.0) + 1e-6:
            recommended_gear = combo_label
            break
    if cadence_34x28 < 65:
        gearing_note = (
            f"Low cadence ({cadence_34x28} rpm) on a compact 34x28 at {max_grade_pct:g}% grade; "
            f"a {recommended_gear} climbing gear keeps cadence closer to 75+ rpm."
        )
    elif cadence_34x28 < 75:
        gearing_note = (
            f"Moderate cadence ({cadence_34x28} rpm) on a compact 34x28 at {max_grade_pct:g}% grade; "
            f"{recommended_gear} gives easier spinning on sustained climbs."
        )
    else:
        gearing_note = f"Comfortable {cadence_34x28} rpm on a standard compact 34x28 at {max_grade_pct:g}% grade."

    performance = {
        "vam_m_per_h": vam_m_per_h,
        "vam_ft_per_h": vam_ft_per_h,
        "vam": vam_disp,
        "vam_unit": vam_unit,
        "vam_label": vam_label,
        "aero_crossover_kmh": aero_crossover_kmh,
        "aero_crossover_mph": aero_crossover_mph,
        "aero_crossover": aero_crossover_disp,
        "speed_unit": speed_unit,
        "marginal_gains": marginal_gains,
        "gearing": {
            "max_grade_pct": round(max_grade_pct, 1),
            "steep_speed": steep_speed_disp,
            "speed_unit": speed_unit,
            "min_ratio_75": min_ratio_75,
            "min_ratio_85": min_ratio_85,
            "recommended_gear": recommended_gear,
            "cadence_34x28": cadence_34x28,
            "note": gearing_note,
        },
    }

    # 7. Physiology, fueling, glycogen/bonk (Jeukendrup 2014), training load (Allen & Coggan 2010),
    # hydration & sodium (Sawka 2007; Baker 2017), heat stress & training effect
    intensity_factor = round(target_power_w / ftp_w_raw, 2)
    tss = round((saddle_s * target_power_w * (target_power_w / ftp_w_raw)) / (ftp_w_raw * 3600.0) * 100.0)
    recovery_hours = round(min(96.0, max(6.0, tss * 0.35)))
    carbs_g_raw = sel_raw["_carbs_g"]
    carbs_g = round(carbs_g_raw)
    carbs_g_per_hr_raw = carbs_g_raw / saddle_h if saddle_h > 0 else 0.0
    carbs_g_per_hr = round(carbs_g_per_hr_raw)
    fat_g = round((sel_raw["_raw_kcal"] * (1.0 - carb_frac)) / 9.75)
    hydration_l = round(max(0.4, saddle_h * sweat_l_per_h), 1)
    bottles_500ml = round(hydration_l / 0.5, 1)
    bottles_750ml = round(hydration_l / 0.75, 1)
    sodium_mg_per_hr = round(sweat_l_per_h * _CYCLING_SWEAT_NA_MG_PER_L)
    total_sodium_mg = round(sodium_mg_per_hr * saddle_h)

    net_burn_g_h = max(0.0, carbs_g_per_hr_raw - intake_g_per_hr)
    end_glyc_unfueled_g = max(0.0, _CYCLING_START_GLYCOGEN_G - carbs_g_raw)
    end_glyc_fueled_g = max(0.0, _CYCLING_START_GLYCOGEN_G - net_burn_g_h * saddle_h)
    end_glycogen_unfueled_pct = round(min(100.0, max(0.0, end_glyc_unfueled_g / _CYCLING_START_GLYCOGEN_G * 100.0)))
    end_glycogen_pct = round(min(100.0, max(0.0, end_glyc_fueled_g / _CYCLING_START_GLYCOGEN_G * 100.0)))

    if carbs_g_per_hr_raw > 0.0 and (_CYCLING_START_GLYCOGEN_G / carbs_g_per_hr_raw) < saddle_h:
        bonk_km_unfueled: float | None = dist_km * ((_CYCLING_START_GLYCOGEN_G / carbs_g_per_hr_raw) / saddle_h)
    else:
        bonk_km_unfueled = None

    if net_burn_g_h > 0.0 and (_CYCLING_START_GLYCOGEN_G / net_burn_g_h) < saddle_h:
        bonk_km_fueled: float | None = dist_km * ((_CYCLING_START_GLYCOGEN_G / net_burn_g_h) / saddle_h)
    else:
        bonk_km_fueled = None

    bonk_unfueled = (
        round(bonk_km_unfueled / KM_PER_MI if us else bonk_km_unfueled, 1)
        if bonk_km_unfueled is not None
        else None
    )
    bonk_fueled = (
        round(bonk_km_fueled / KM_PER_MI if us else bonk_km_fueled, 1)
        if bonk_km_fueled is not None
        else None
    )
    recommended_g_per_hr, gut_mix = _cycling_jeukendrup(saddle_h * 60.0, carbs_g_per_hr_raw)

    fueling = {
        "start_glycogen_g": _CYCLING_START_GLYCOGEN_G,
        "intake_g_per_hr": round(intake_g_per_hr, 1),
        "recommended_g_per_hr": recommended_g_per_hr,
        "gut_mix": gut_mix,
        "bonk_km_unfueled": round(bonk_km_unfueled, 1) if bonk_km_unfueled is not None else None,
        "bonk_km_fueled": round(bonk_km_fueled, 1) if bonk_km_fueled is not None else None,
        "bonk_unfueled": bonk_unfueled,
        "bonk_fueled": bonk_fueled,
        "distance_unit": dist_unit,
        "end_glycogen_pct": end_glycogen_pct,
        "end_glycogen_unfueled_pct": end_glycogen_unfueled_pct,
        "sweat_l_per_hr": round(sweat_l_per_h, 2),
        "hydration_l": hydration_l,
        "bottles_500ml": bottles_500ml,
        "bottles_750ml": bottles_750ml,
        "sodium_mg_per_hr": sodium_mg_per_hr,
        "total_sodium_mg": total_sodium_mg,
    }

    apparent_temp_c = _cycling_apparent_temp_c(temp_c, humidity_pct)
    apparent_temp_disp = _c_to_disp(apparent_temp_c, us)
    heat_stress = _cycling_heat_stress(apparent_temp_c)
    hr_drift_bpm = round(
        min(
            25.0,
            max(
                0.0,
                (saddle_h - 0.5)
                * (2.5 + max(0.0, temp_c - 20.0) * 0.4 + max(0.0, humidity_pct - 60.0) * 0.08),
            ),
        )
    )
    training_effect = min(5.0, max(1.0, round(1.0 + 4.0 * (1.0 - math.exp(-tss / 115.0)), 1)))
    training_effect_label = _cycling_te_label(training_effect)

    environment = {
        "altitude_m": round(altitude_m, 1),
        "altitude": round(altitude_disp) if us else round(altitude_m, 1),
        "altitude_unit": elev_unit,
        "air_density_kg_m3": round(rho, 3),
        "altitude_retention_pct": round(alt_factor * 100.0, 1),
        "ftp_sea_w": ftp_sea_w,
        "ftp_alt_w": ftp_w,
        "altitude_power_loss_pct": altitude_power_loss_pct,
        "temp_c": round(temp_c, 1),
        "temp": temp_disp,
        "temp_unit": temp_unit,
        "humidity_pct": round(humidity_pct, 1),
        "apparent_temp_c": round(apparent_temp_c, 1),
        "apparent_temp": apparent_temp_disp,
        "heat_stress": heat_stress,
        "hr_drift_bpm": hr_drift_bpm,
        "training_effect": training_effect,
        "training_effect_label": training_effect_label,
    }

    physiology = {
        "vo2_max": int(vo2_max) if float(vo2_max).is_integer() else round(vo2_max, 1),
        "vo2_class": vo2_class,
        "map_w": round(map_w),
        "ftp_sea_w": ftp_sea_w,
        "ftp_w": ftp_w,
        "altitude_power_loss_pct": altitude_power_loss_pct,
        "w_per_kg": w_per_kg,
        "resting_hr": round(resting_hr),
        "max_hr": round(max_hr),
        "zone": zone,
        "zone_name": sel_zone_info["name"],
        "target_power_w": total_w_int,
        "target_hr_bpm": target_hr_bpm,
        "intensity_factor": intensity_factor,
        "tss": tss,
        "recovery_hours": recovery_hours,
        "rer": round(rer, 2),
        "gross_efficiency_pct": round(gross_eff * 100.0, 1),
        "carb_pct": carb_pct,
        "fat_pct": fat_pct,
        "carbs_g": carbs_g,
        "carbs_g_per_hr": carbs_g_per_hr,
        "fat_g": fat_g,
        "sweat_l_per_hr": round(sweat_l_per_h, 2),
        "hydration_l": hydration_l,
        "zones": zones_table,
    }

    # 8. Drive vs. Ride & Annualized Impact (WHO HEAT; Kelly et al. 2014)
    dietary_co2_kg = sel_raw["_raw_kcal"] * emissions.CARB_CO2E_KG_PER_KCAL
    gas_car_co2_kg = dist_km * (_CYCLING_GAS_CAR_L_PER_100KM / 100.0) * _CYCLING_GAS_CAR_KG_CO2_PER_L
    co2_saved_kg = max(0.0, gas_car_co2_kg - dietary_co2_kg)
    co2_less_pct = (1.0 - dietary_co2_kg / gas_car_co2_kg) * 100.0 if gas_car_co2_kg > 0 else 0.0

    selected = {k: v for k, v in sel_raw.items() if not k.startswith("_")}
    selected["dietary_co2_kg"] = round(dietary_co2_kg, 2)
    selected["gas_car_co2_kg"] = round(gas_car_co2_kg, 2)
    selected["co2_saved_kg"] = round(co2_saved_kg, 2)
    selected["co2_less_pct"] = round(co2_less_pct, 1)

    car_fuel_l = dist_km * (_CYCLING_GAS_CAR_L_PER_100KM / 100.0)
    car_fuel_per_l = _CYCLING_CAR_FUEL_PER_L.get(currency, 3.50 / L_PER_GAL if currency == "USD" else 1.65)
    car_fuel_cost = round(car_fuel_l * car_fuel_per_l, 2)
    net_money_saved = round(car_fuel_cost - selected["cost"], 2)
    car_drive_min = round(dist_km / _CYCLING_GAS_CAR_KMH * 60.0, 1)
    time_diff_min = round(selected["saddle_min"] - car_drive_min, 1)
    weekly_min = round(selected["saddle_min"])
    if weekly_min >= 100:
        health_note = (
            f"At {weekly_min} min/week, one ride a week meets the WHO HEAT benchmark "
            "(~100 min/week of cycling is associated with ~10% lower all-cause mortality risk, Kelly et al. 2014)."
        )
    else:
        pct_goal = round(weekly_min / 100.0 * 100)
        health_note = (
            f"At {weekly_min} min/week, one ride a week reaches {pct_goal}% of the WHO HEAT benchmark "
            "(~100 min/week of cycling is associated with ~10% lower all-cause mortality risk, Kelly et al. 2014)."
        )

    comparison = {
        "vs_driving": {
            "car_fuel_cost": car_fuel_cost,
            "net_money_saved": net_money_saved,
            "car_co2_kg": round(gas_car_co2_kg, 2),
            "co2_saved_kg": round(co2_saved_kg, 2),
            "car_drive_min": car_drive_min,
            "time_diff_min": time_diff_min,
        },
        "annual": {
            "rides_per_year": 52,
            "distance": round(dist_disp * 52.0, 1),
            "distance_unit": dist_unit,
            "kcal": round(selected["kcal"] * 52),
            "money_saved": round(net_money_saved * 52.0, 2),
            "co2_saved_kg": round(co2_saved_kg * 52.0, 1),
            "weekly_min": weekly_min,
            "health_note": health_note,
        },
    }

    # 9. 4-Way Single-Axis Chart Series
    selected_climb_disp = round(climb_disp) if us else round(climb_m, 1)
    elevation_chart = {
        "points": [
            {
                "climb": pt["climb"],
                "climb_m": pt["climb_m"],
                "kcal": pt["kcal"],
                "saddle_min": pt["saddle_min"],
                "cost": pt["cost"],
            }
            for pt in series
        ],
        "climb_unit": elev_unit,
        "selected_x": selected_climb_disp,
        "selected_y": selected["kcal"],
    }

    ps_speeds = [round(6.0 + i * (22.0 / 14.0), 1) for i in range(15)] if us else [round(10.0 + i * 2.5, 1) for i in range(15)]
    ps_points: list[dict[str, Any]] = []
    for sp_disp in ps_speeds:
        v_ms = (sp_disp * KM_PER_MI if us else sp_disp) / 3.6
        aw, rw, _gw, tw = _martin_power_terms(v_ms, total_mass_kg, cda_m2, crr, 0.0, 0.0, rho)
        ps_points.append({
            "speed": sp_disp,
            "total_w": round(tw, 1),
            "aero_w": round(aw, 1),
            "rolling_w": round(rw, 1),
        })
    selected_calm_speed = round((v_flat_calm * 3.6) / KM_PER_MI if us else (v_flat_calm * 3.6), 1)
    power_speed_chart = {
        "points": ps_points,
        "speed_unit": speed_unit,
        "crossover_speed": aero_crossover_disp,
        "selected_speed": selected_calm_speed,
        "selected_w": total_w_int,
    }

    glyc_points: list[dict[str, Any]] = []
    for i in range(11):
        frac = i / 10.0
        t_h = saddle_h * frac
        glyc_points.append({
            "distance": round(dist_disp * frac, 1),
            "unfueled_g": round(max(0.0, _CYCLING_START_GLYCOGEN_G - carbs_g_per_hr_raw * t_h), 1),
            "fueled_g": round(max(0.0, _CYCLING_START_GLYCOGEN_G - net_burn_g_h * t_h), 1),
        })
    glycogen_chart = {
        "points": glyc_points,
        "distance_unit": dist_unit,
        "start_g": _CYCLING_START_GLYCOGEN_G,
        "bonk_unfueled": bonk_unfueled,
        "bonk_fueled": bonk_fueled,
        "intake_g_per_hr": round(intake_g_per_hr, 1),
    }

    alt_points: list[dict[str, Any]] = []
    sel_mid_f = sel_zone_info["mid_f"]
    for a_m in range(0, 4500, 500):
        rho_a = _cycling_air_density(float(a_m), temp_c)
        ret_a = _cycling_altitude_retention(float(a_m))
        vo2_a = vo2_max * ret_a
        map_a = max(40.0, ((vo2_a - _CYCLING_VO2_UNLOADED) * rider_weight_kg) / _CYCLING_VO2_PER_W)
        ftp_a = _CYCLING_FTP_OF_MAP * map_a
        p_zone_a = min(map_a, ftp_a * sel_mid_f)
        vf_a = _solve_cycling_speed(p_zone_a, total_mass_kg, cda_m2, crr, 0.0, wind_ms, rho_a)
        vc_a = _solve_cycling_speed(p_zone_a, total_mass_kg, cda_m2, crr, g_climb, wind_ms, rho_a)
        alt_points.append({
            "altitude": round(a_m * FT_PER_M) if us else a_m,
            "altitude_m": a_m,
            "ftp_w": round(ftp_a),
            "flat_speed": round((vf_a * 3.6) / KM_PER_MI if us else (vf_a * 3.6), 1),
            "climb_speed": round((vc_a * 3.6) / KM_PER_MI if us else (vc_a * 3.6), 1),
            "retention_pct": round(ret_a * 100.0, 1),
        })
    altitude_chart = {
        "points": alt_points,
        "altitude_unit": elev_unit,
        "selected_altitude": environment["altitude"],
        "selected_ftp_w": ftp_w,
        "selected_retention_pct": environment["altitude_retention_pct"],
    }

    charts = {
        "elevation": elevation_chart,
        "power_speed": power_speed_chart,
        "glycogen": glycogen_chart,
        "altitude": altitude_chart,
    }

    total_kcal_int = selected["kcal"]
    flat_kcal_int = round(flat_kcal_raw)
    if abs(wind_kmh) < 1e-9:
        wind_kcal_int = 0
        climb_kcal_int = 0 if climb_m <= 0.0 else total_kcal_int - flat_kcal_int
    else:
        climb_kcal_int = 0 if climb_m <= 0.0 else round(sel_raw["_raw_hills"])
        wind_kcal_int = total_kcal_int - flat_kcal_int - climb_kcal_int

    breakdown = {
        "flat_kcal": flat_kcal_int,
        "climb_kcal": climb_kcal_int,
        "wind_kcal": wind_kcal_int,
        "total_kcal": total_kcal_int,
    }

    bananas_s = f"{selected['bananas']:.1f}" if selected["bananas"] < 10 else f"{round(selected['bananas']):,}"
    burritos_s = f"{selected['burritos']:.1f}"
    saddle_str = _format_hm(selected["saddle_min"])

    parts: list[str] = []
    if breakdown["climb_kcal"] > 0:
        parts.append(f"+{breakdown['climb_kcal']:,} kcal from hills")
    if breakdown["wind_kcal"] >= 5:
        parts.append(f"+{breakdown['wind_kcal']:,} kcal from headwind")
    elif breakdown["wind_kcal"] <= -5:
        parts.append(f"{-breakdown['wind_kcal']:,} kcal saved by tailwind")
    extra_clause = f" ({', '.join(parts)})" if parts else ""
    alt_clause = (
        f" At {environment['altitude']:g} {elev_unit}, FTP drops {altitude_power_loss_pct:.1f}% to {ftp_w} W."
        if altitude_m > 0.0
        else ""
    )
    takeaway = (
        f"Riding {round(dist_disp, 1):g} {dist_unit} with {round(climb_disp):,} {elev_unit} of climbing in "
        f"Z{zone} ({physiology['zone_name']}, {total_w_int} W, {target_hr_bpm} bpm) takes about {saddle_str} "
        f"at {selected['avg_speed']:.1f} {speed_unit} and burns {selected['kcal']:,} kcal{extra_clause} "
        f"({carbs_g:,} g carbs, {carbs_g_per_hr} g/h, {hydration_l:.1f} L water, {total_sodium_mg:,} mg sodium, "
        f"TSS {tss}).{alt_clause} "
        f"Dietary CO2e is {selected['dietary_co2_kg']:.2f} kg, {selected['co2_less_pct']:.0f}% less than "
        f"driving an 8.0 L/100 km gasoline car ({selected['gas_car_co2_kg']:.2f} kg, "
        f"saving {selected['co2_saved_kg']:.2f} kg CO2e)."
    )

    kpis = [
        {"id": "energy", "label": "Total energy", "value": f"{selected['kcal']:,} kcal",
         "raw": selected["kcal"], "delta": f"~{carbs_g:,} g carbs ({carb_pct}%)"},
        {"id": "snacks", "label": "Snacks", "value": f"~{bananas_s} bananas",
         "raw": selected["bananas"], "delta": f"or ~{burritos_s} burritos"},
        {"id": "cost", "label": "Snack cost", "value": money(selected["cost"], currency),
         "raw": selected["cost"], "delta": f"{money(carb_price, currency)}/100 kcal"},
        {"id": "time", "label": "Saddle time", "value": saddle_str,
         "raw": selected["saddle_min"], "delta": f"avg {selected['avg_speed']:.1f} {speed_unit} · TSS {tss}"},
        {"id": "co2", "label": "Dietary CO2e", "value": f"{selected['dietary_co2_kg']:.2f} kg",
         "raw": selected["dietary_co2_kg"], "delta": f"{selected['co2_less_pct']:.0f}% less than gas car"},
    ]

    refs = {
        "martin-1998",
        "heil-2001",
        "crouch-2017",
        "bassett-1999",
        "acsm-cycling-eq",
        "coyle-1991",
        "hawley-noakes-1992",
        "karvonen-1957",
        "swain-leutholtz-1997",
        "weir-1949",
        "peronnet-massicotte-1991",
        "brooks-mercier-1994",
        "romijn-1993",
        "jeukendrup-2014",
        "allen-coggan-tss",
        "sawka-2007",
        "baker-2017",
        "kelly-2014-heat",
        "ecf-cycling-co2",
        "poore-nemecek-2018",
        "brand-2021-cycling",
        "usda-fooddata",
        "desnz-2026",
    }
    return {
        "lab": "cycling",
        "title": "Cycling Energy, Aerodynamics & Physiology",
        "subtitle": "Road power balance, aerodynamics, altitude, fueling, hydration, gearing, and dietary CO2e.",
        "units": units,
        "currency": currency,
        "params": {
            "distance_km": round(dist_km, 1),
            "distance": round(dist_disp, 1),
            "distance_unit": dist_unit,
            "climb_m": round(climb_m, 1),
            "climb": selected_climb_disp,
            "climb_unit": elev_unit,
            "wind_kmh": round(wind_kmh, 1),
            "wind": round(wind_disp, 1),
            "wind_unit": speed_unit,
            "altitude_m": round(altitude_m, 1),
            "altitude": environment["altitude"],
            "altitude_unit": elev_unit,
            "temp_c": round(temp_c, 1),
            "temp": temp_disp,
            "temp_unit": temp_unit,
            "humidity_pct": round(humidity_pct, 1),
            "intake_g_per_hr": round(intake_g_per_hr, 1),
            "max_grade_pct": round(max_grade_pct, 1),
            "rider_weight_kg": round(rider_weight_kg, 1),
            "rider_weight": round(rider_weight_disp, 1),
            "bike_weight_kg": round(bike_weight_kg, 1),
            "bike_weight": round(bike_weight_disp, 1),
            "total_weight_kg": round(total_mass_kg, 1),
            "total_weight": round(total_mass_disp, 1),
            "weight_kg": round(total_mass_kg, 1),
            "weight": round(total_mass_disp, 1),
            "weight_unit": mass_unit,
            "bike_aero": bike_aero,
            "position": position,
            "clothing": clothing,
            "helmet": helmet,
            "vo2_max": physiology["vo2_max"],
            "resting_hr": physiology["resting_hr"],
            "max_hr": physiology["max_hr"],
            "zone": zone,
            "carb_price": round(carb_price, 2),
        },
        "selected": selected,
        "aero": aero,
        "physiology": physiology,
        "performance": performance,
        "fueling": fueling,
        "environment": environment,
        "comparison": comparison,
        "charts": charts,
        "series": series,
        "breakdown": breakdown,
        "kpis": kpis,
        "takeaway": takeaway,
        "references": references.cite(refs),
    }


# ---- Lab 7: "What-If on Your Current Trip"


class _FixedTempWeather:
    """Wraps an existing Weather object, overriding temperature while preserving wind, rain, and local time."""

    def __init__(self, base: Any, temp_c: float):
        self._base = base
        self._temp_c = temp_c

    def at(self, km: float, elapsed_h: float) -> float:
        return self._temp_c

    def sky(self, km: float, elapsed_h: float):
        return self._base.sky(km, elapsed_h)

    def local_time(self, km: float, elapsed_h: float):
        return self._base.local_time(km, elapsed_h)


def _parse_battery_health(val: Any) -> float:
    try:
        if isinstance(val, bool):
            raise TypeError
        num = float(val)
    except (TypeError, ValueError):
        raise ValueError("'battery_health' must be a number") from None
    if not math.isfinite(num):
        raise ValueError("'battery_health' must be a finite number")
    share = num / 100.0 if num > 1.0 else num
    if not (0.4 <= share <= 1.0):
        raise ValueError("'battery_health' must be between 40% and 100%")
    return share


def _resolve_tank_amount(val: Any, tank: float, default_share: float) -> float:
    if val is None:
        return tank * default_share
    if hasattr(val, "resolve"):
        return float(val.resolve(tank))
    return tank * float(val)


def _estimate_stops(run_obj: model.Run, basis: factors.Basis, health: float) -> int:
    """Fast offline estimate of refuel/charging stops needed for a run."""
    econ = basis.econ
    req_tank = getattr(basis.req, "tank", None)
    tank = float(req_tank) if req_tank else float(economy.default_tank(econ))
    if econ.kind == "electric":
        temps = [(leg.temp_c, leg.km) for leg in run_obj.legs if leg.temp_c is not None and leg.km > 0]
        if temps:
            total_t_km = sum(km for _, km in temps)
            mean_t = sum(t * km for t, km in temps) / total_t_km
            b_share = temperature.battery_share(mean_t)
        else:
            b_share = 1.0
        tank = tank * health * b_share
    if tank <= 0:
        return 0
    start = min(tank, _resolve_tank_amount(getattr(basis.req, "start_fuel", None), tank, 1.0))
    reserve = min(tank * 0.9, _resolve_tank_amount(getattr(basis.req, "reserve", None), tank, 1.0 / 8.0))
    prof = refuel.Profile.from_run(run_obj)
    if prof.need(0.0, prof.total_km) <= max(start - reserve, 0.0) + 1e-6:
        return 0
    step_km = max(15.0, prof.total_km / 40.0)
    cands = refuel.virtual_candidates(prof, step_km, lambda _km: (1.0, {}), basis.disp.where)
    charge_to = getattr(basis.req, "charge_to", None)
    if econ.kind == "electric":
        fill_to = min(tank, _resolve_tank_amount(charge_to, tank, charging.DEFAULT_LIMIT))
    else:
        fill_to = tank
    plan = refuel.suggest(prof, tank, start, reserve, cands, basis.disp.where, fill_to=fill_to)
    return len(plan.fills)


def explore_trip(
    token: str,
    *,
    max_speed: float | str | None = None,
    temp_c: float | str | None = None,
    temp: float | str | None = None,
    battery_health: float | None = None,
    trailer: str | None = None,
    trailer_weight: float | None = None,
    trailer_weight_kg: float | None = None,
    price_scale: float = 1.0,
    units: str | None = None,
) -> dict[str, Any]:
    """Recompute a cached trip under what-if overrides in <10 ms with ZERO network calls."""
    hit = get_basis(token)
    if hit is None:
        raise ValueError("This trip is no longer in memory; run Estimate again to explore it.")
    basis, summary = hit
    us = (units == "us") if units in ("us", "metric") else bool(basis.disp.us)
    if units is not None and units not in ("us", "metric"):
        raise ValueError(f"units must be 'us' or 'metric', got '{units}'")
    unit_name = "us" if us else "metric"
    disp = type(basis.disp)(us, basis.disp.electric, bicycle=basis.disp.bicycle)

    # Validate price_scale
    try:
        if isinstance(price_scale, bool):
            raise TypeError
        p_scale = float(price_scale)
    except (TypeError, ValueError):
        raise ValueError("'price_scale' must be a number") from None
    if not math.isfinite(p_scale) or not (0.1 <= p_scale <= 5.0):
        raise ValueError("'price_scale' must be between 0.1 and 5.0")

    cond = basis.cond
    applied: dict[str, Any] = {"price_scale": round(p_scale, 3)}
    refs: set[str] = set()

    # 1. Speed cap override
    if max_speed is not None and max_speed != "":
        if isinstance(max_speed, str):
            max_speed_kmh = parse_quantity(max_speed, "speed", unit_name)
        elif isinstance(max_speed, bool):
            raise ValueError("'max_speed' must be a number")
        else:
            try:
                v = float(max_speed)
            except (TypeError, ValueError):
                raise ValueError("'max_speed' must be a number") from None
            if not math.isfinite(v) or v <= 0:
                raise ValueError("'max_speed' must be positive")
            max_speed_kmh = v * KM_PER_MI if us else v
        if not (20.0 <= max_speed_kmh <= 220.0):
            raise ValueError("'max_speed' is outside a plausible driving speed")
        cond = replace(cond, max_speed_kmh=max_speed_kmh)
        applied["max_speed"] = round(max_speed_kmh / KM_PER_MI if us else max_speed_kmh, 1)
        refs.add(
            "bicycle-performance"
            if basis.econ.kind == "bicycle"
            else ("truck-speed-rule" if basis.econ.heavy else "ornl-speed-2013")
        )

    # 2. Temperature override (preserving wind/rain from cached weather if any)
    override_tc: float | None = None
    if temp_c is not None and temp_c != "":
        try:
            if isinstance(temp_c, bool):
                raise TypeError
            override_tc = float(temp_c)
        except (TypeError, ValueError):
            raise ValueError("'temp_c' must be a number") from None
        if not math.isfinite(override_tc) or not (-45.0 <= override_tc <= 55.0):
            raise ValueError("'temp_c' must be between -45 and 55 C")
    elif temp is not None and temp != "":
        override_tc = parse_temperature(str(temp), unit_name)
        if not (-45.0 <= override_tc <= 55.0):
            raise ValueError("'temp' is outside a plausible outside temperature")

    if override_tc is not None:
        if cond.weather is not None:
            cond = replace(cond, weather=_FixedTempWeather(cond.weather, override_tc), temp_c=override_tc, temp_model=True, mild=False)  # type: ignore[arg-type]
        else:
            cond = replace(cond, temp_c=override_tc, temp_model=True, mild=False)
        applied["temp_c"] = round(override_tc, 1)
        applied["temp"] = _c_to_disp(override_tc, us)
        if basis.econ.kind == "bicycle":
            refs |= {"cycling-physics", "bicycle-performance"}
        elif basis.econ.kind == "electric" or basis.econ.hybrid:
            refs |= {"aaa-2026-temperature"}
        else:
            refs |= {"emep-cold-start", "epa-5-cycle"}

    # 3. Trailer override
    if trailer is not None and trailer != "":
        t_kind = str(trailer).strip().lower()
        if t_kind == "none":
            cond = replace(cond, trailer=None)
            applied["trailer"] = "none"
        else:
            if t_kind not in towing.DRAG:
                raise ValueError(f"trailer must be 'none' or one of {', '.join(towing.DRAG)}")
            if trailer_weight_kg is not None and trailer_weight_kg != "":
                try:
                    if isinstance(trailer_weight_kg, bool):
                        raise TypeError
                    w_kg = float(trailer_weight_kg)
                except (TypeError, ValueError):
                    raise ValueError("'trailer_weight_kg' must be a number") from None
            elif trailer_weight is not None and trailer_weight != "":
                try:
                    if isinstance(trailer_weight, bool):
                        raise TypeError
                    w_val = float(trailer_weight)
                except (TypeError, ValueError):
                    raise ValueError("'trailer_weight' must be a number") from None
                w_kg = w_val * KG_PER_LB if us else w_val
            elif basis.cond.trailer is not None:
                w_kg = basis.cond.trailer.weight_kg
            else:
                w_kg = _TRAILER_DEFAULTS_KG[t_kind]
            if not math.isfinite(w_kg) or not (50.0 <= w_kg <= 15000.0):
                raise ValueError("trailer weight must be between 50 kg and 15,000 kg")
            cond = replace(cond, trailer=towing.Trailer(t_kind, w_kg))
            applied["trailer"] = t_kind
            applied["trailer_weight_kg"] = round(w_kg, 1)
            refs.add("ornl-towing")

    # 4. Battery health override
    base_health = float(getattr(basis.req, "battery_health", None) or 1.0)
    new_health = _parse_battery_health(battery_health) if (battery_health is not None and battery_health != "") else base_health
    applied["battery_health_pct"] = round(new_health * 100.0, 1)

    # Run physics 100% offline using cached segments & Economy
    plug = basis.econ.plug
    if plug is not None:
        t0 = cond.temperature(0.0, 0.0)
        raw_sc = getattr(basis.req, "start_charge", None)
        start_charge = 1.0 if raw_sc is None else float(raw_sc)
        charge_kwh = (plug.tank or 0.0) * new_health * start_charge * (temperature.battery_share(t0) if t0 is not None else 1.0)
        new_run = model.run_plug_in(basis.segments, basis.econ, cond, charge_kwh) if charge_kwh > 0 else model.run(basis.segments, basis.econ, cond)
    else:
        new_run = model.run(basis.segments, basis.econ, cond)

    # Cost, CO2, Time, Energy & Stops deltas (all offline)
    base_energy_cost = factors._cost(basis, basis.main)
    new_energy_cost = factors._cost(basis, new_run) * p_scale
    base_premium = basis.premium
    new_premium = (
        base_premium * (new_run.fuel / basis.main.fuel if basis.main.fuel > 0 else 1.0) * p_scale
        if base_premium
        else 0.0
    )
    extras_total = sum(x["amount"] for x in basis.extras)
    road_total = float(getattr(basis, "road_total", 0.0) or 0.0)
    base_total_cost = base_energy_cost + base_premium + extras_total + road_total
    new_total_cost = new_energy_cost + new_premium + extras_total + road_total
    cost_delta = new_total_cost - base_total_cost
    cost_pct = (cost_delta / base_total_cost * 100.0) if base_total_cost > 0 else 0.0

    ferry_co2 = float(getattr(basis, "ferry_co2_kg", 0.0) or 0.0)
    base_co2 = factors._co2(basis, basis.main) + ferry_co2
    new_co2 = factors._co2(basis, new_run) + ferry_co2
    co2_delta = new_co2 - base_co2
    co2_pct = (co2_delta / base_co2 * 100.0) if base_co2 > 0 else 0.0

    base_min = basis.main.hours * 60.0
    new_min = new_run.hours * 60.0
    min_delta = new_min - base_min

    base_energy = disp.vol(basis.main.fuel)
    new_energy = disp.vol(new_run.fuel)
    energy_delta = new_energy - base_energy
    energy_pct = ((new_run.fuel / basis.main.fuel) - 1.0) * 100.0 if basis.main.fuel > 0 else 0.0

    base_econ_val, econ_unit = disp.economy(basis.main.fuel / basis.main.km * 100.0) if basis.main.km > 0 else (0.0, "")
    new_econ_val, _ = disp.economy(new_run.fuel / new_run.km * 100.0) if new_run.km > 0 else (0.0, "")

    base_stops = _estimate_stops(basis.main, basis, base_health)
    new_stops = _estimate_stops(new_run, basis, new_health)
    stops_delta = new_stops - base_stops

    currency = basis.currency
    if basis.econ.kind == "bicycle":
        refs |= {"cycling-physics", "bicycle-performance", "ecf-cycling-co2", "poore-nemecek-2018"}
    elif basis.econ.kind == "electric":
        refs |= {"grid-co2"}
    else:
        refs |= {"desnz-2026"}
    if cond.path is not None:
        refs.add("bicycle-performance" if basis.econ.kind == "bicycle" else "epa-test-cars")

    baseline_dict = {
        "cost": round(base_total_cost, 2),
        "co2_kg": round(base_co2, 2),
        "minutes": round(base_min, 1),
        "energy": base_energy,
        "energy_unit": disp.vol_unit,
        "economy": base_econ_val,
        "economy_unit": econ_unit,
        "stops": base_stops,
    }
    scenario_dict = {
        "cost": round(new_total_cost, 2),
        "co2_kg": round(new_co2, 2),
        "minutes": round(new_min, 1),
        "energy": new_energy,
        "energy_unit": disp.vol_unit,
        "economy": new_econ_val,
        "economy_unit": econ_unit,
        "stops": new_stops,
    }
    deltas = {
        "cost": round(cost_delta, 2),
        "cost_pct": round(cost_pct, 1),
        "co2_kg": round(co2_delta, 2),
        "co2_pct": round(co2_pct, 1),
        "minutes": round(min_delta, 1),
        "energy": round(energy_delta, 2),
        "energy_pct": round(energy_pct, 1),
        "energy_unit": disp.vol_unit,
        "stops": stops_delta,
    }

    sign_cost = f"+{money(cost_delta, currency)}" if cost_delta > 0 else money(cost_delta, currency)
    takeaway = (
        f"Under these what-if settings, your trip changes by {sign_cost} ({cost_pct:+.1f}%), "
        f"{co2_delta:+.1f} kg CO2e ({co2_pct:+.1f}%), {min_delta:+.0f} min, and "
        f"{energy_delta:+.2f} {disp.vol_unit}."
    )
    if stops_delta != 0:
        takeaway += f" Estimated stops change by {stops_delta:+d}."

    kpis = [
        {"id": "cost", "label": "Trip cost", "value": money(scenario_dict["cost"], currency),
         "raw": scenario_dict["cost"], "delta": f"{sign_cost} ({cost_pct:+.1f}%)"},
        {"id": "co2", "label": "Total CO2e", "value": f"{scenario_dict['co2_kg']:.1f} kg",
         "raw": scenario_dict["co2_kg"], "delta": f"{co2_delta:+.1f} kg ({co2_pct:+.1f}%)"},
        {"id": "time", "label": "Driving time", "value": f"{scenario_dict['minutes']:.0f} min",
         "raw": scenario_dict["minutes"], "delta": f"{min_delta:+.0f} min"},
        {"id": "energy", "label": "Energy used", "value": f"{scenario_dict['energy']:g} {disp.vol_unit}",
         "raw": scenario_dict["energy"], "delta": f"{energy_delta:+.2f} {disp.vol_unit} ({energy_pct:+.1f}%)"},
    ]

    return {
        "lab": "trip",
        "title": "What-If on Your Current Trip",
        "subtitle": "Instant offline sensitivity check on your last estimated route.",
        "units": unit_name,
        "currency": currency,
        "token": token,
        "trip_summary": summary,
        "params": applied,
        "baseline": baseline_dict,
        "scenario": scenario_dict,
        "deltas": deltas,
        "kpis": kpis,
        "takeaway": takeaway,
        "references": references.cite(refs),
    }


def _lab_trip(params: dict[str, Any]) -> dict[str, Any]:
    token = params.get("token") or params.get("trip_id")
    if not token or not isinstance(token, str):
        raise ValueError("A trip token is required; run an estimate first to explore your trip.")
    return explore_trip(
        token,
        max_speed=params.get("max_speed"),
        temp_c=params.get("temp_c"),
        temp=params.get("temp"),
        battery_health=params.get("battery_health"),
        trailer=params.get("trailer"),
        trailer_weight=params.get("trailer_weight"),
        trailer_weight_kg=params.get("trailer_weight_kg"),
        price_scale=params.get("price_scale", 1.0) if params.get("price_scale") not in (None, "") else 1.0,
        units=params.get("units"),
    )


# ---- Public dispatcher & CLI formatting


_DISPATCH = {
    "speed": _lab_speed,
    "temp": _lab_temp,
    "charging": _lab_charging,
    "towing": _lab_towing,
    "grid": _lab_grid,
    "cycling": _lab_cycling,
    "trip": _lab_trip,
}


def run(lab: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    """Run one of the 7 Drive Well Explore labs and return a JSON-ready dictionary."""
    key = lab.strip().lower() if isinstance(lab, str) else ""
    if key not in _DISPATCH:
        raise ValueError(f"unknown lab '{lab}'; choose from {', '.join(LABS)}")
    if params is not None and not isinstance(params, dict):
        raise ValueError("params must be a dictionary")
    return _DISPATCH[key](params or {})


def _table(headers: list[str], rows: list[list[str]], right_align: set[int] | None = None) -> list[str]:
    right = right_align or set()
    widths = [max(len(h), *(len(r[i]) for r in rows)) for i, h in enumerate(headers)] if rows else [len(h) for h in headers]

    def fmt_row(cells: list[str]) -> str:
        return "  ".join(
            c.rjust(widths[i]) if i in right else c.ljust(widths[i])
            for i, c in enumerate(cells)
        )

    lines = [fmt_row(headers), "  ".join("-" * w for w in widths)]
    lines.extend(fmt_row(r) for r in rows)
    return lines


def format_cli(lab: str, data: dict[str, Any]) -> str:
    """Format a lab result as clean aligned ASCII tables + takeaway + cited sources."""
    key = lab.strip().lower()
    if key not in _DISPATCH:
        raise ValueError(f"unknown lab '{lab}'; choose from {', '.join(LABS)}")

    lines: list[str] = [
        f"{data['title']}",
        "=" * len(data["title"]),
        data["subtitle"],
        "",
    ]

    if key == "speed":
        cur = data["currency"]
        p = data["params"]
        lines.append(
            f"Vehicle: {p['vehicle_label']}  |  Distance: {p['distance']:g} {p['distance_unit']}  |  "
            f"Price: {money(p['price'], cur, 3)}/{p['price_unit']}  |  Selected: {p['speed']:g} {p['speed_unit']}"
        )
        lines.append("")
        headers = [
            f"Speed ({p['speed_unit']})",
            "Time (min)",
            f"Economy ({data['selected']['economy_unit']})",
            "Cost",
            "CO2e (kg)",
        ]
        rows = [
            [
                f"{pt['speed']:g}",
                f"{pt['minutes']:.0f}",
                f"{pt['economy']:.1f}",
                money(pt["cost"], cur),
                f"{pt['co2_kg']:.1f}",
            ]
            for pt in data["points"]
        ]
        lines.extend(_table(headers, rows, right_align={0, 1, 2, 3, 4}))

    elif key == "temp":
        p = data["params"]
        lines.append(
            f"Trips: {p['trips']}×{p['trip_distance']:g} {p['distance_unit']} "
            f"(total {p['total_distance']:g} {p['distance_unit']})  |  Selected: {p['temp']:g}{p['temp_unit']}"
        )
        lines.append("")
        headers = [
            f"Temp ({p['temp_unit']})",
            "Gas vs mild",
            "Hybrid vs mild",
            "EV vs mild",
            "EV range %",
        ]
        rows = [
            [
                f"{pt['temp']:g}",
                f"{pt['gas_pct']:+.1f}%",
                f"{pt['hybrid_pct']:+.1f}%",
                f"{pt['ev_pct']:+.1f}%",
                f"{pt['ev_effective_range_pct']:.0f}%",
            ]
            for pt in data["points"]
        ]
        lines.extend(_table(headers, rows, right_align={0, 1, 2, 3, 4}))
        err = data["errands_comparison"]
        lines.append("")
        lines.append(
            f"Errands check ({err['many_label']} vs {err['single_label']}): "
            f"Gas {err['gas_extra_pct']:+.1f}% extra fuel from repeated cold starts."
        )

    elif key == "charging":
        p = data["params"]
        w = data["window"]
        c = data["comparison"]
        lines.append(
            f"Window: {p['start_pct']:g}%->{p['target_pct']:g}%  |  Car peak: {p['car_kw']:g} kW  |  "
            f"Charger: {p['charger_kw']:g} kW  |  Battery: {p['battery_kwh']:g} kWh"
        )
        lines.append("")
        headers = ["SoC (%)", "Curve (%)", "Car (kW)", "Actual (kW)", "Window"]
        rows = [
            [
                f"{pt['soc_pct']}",
                f"{pt['share_pct']:.1f}%",
                f"{pt['car_kw']:.0f}",
                f"{pt['actual_kw']:.0f}",
                "*" if pt["in_window"] else "",
            ]
            for pt in data["points"]
            if pt["soc_pct"] % 10 == 0
        ]
        lines.extend(_table(headers, rows, right_align={0, 1, 2, 3}))
        lines.append("")
        cmp_headers = ["Strategy", "kWh", "Plug min", "Total min", c["two_to_80"]["minutes_per_100_unit"]]
        cmp_rows = [
            [f"Selected ({w['start_pct']:g}->{w['target_pct']:g}%)", f"{w['kwh_added']:.1f}",
             f"{w['plug_minutes']:.1f}", f"{w['total_minutes']:.1f}", f"{w['minutes_per_100']:.1f}"],
            ["2x (10->80%)", f"{c['two_to_80']['kwh_added']:.1f}",
             f"{c['two_to_80']['plug_minutes']:.1f}", f"{c['two_to_80']['total_minutes']:.1f}",
             f"{c['two_to_80']['minutes_per_100']:.1f}"],
            ["1x (10->100%)", f"{c['one_to_100']['kwh_added']:.1f}",
             f"{c['one_to_100']['plug_minutes']:.1f}", f"{c['one_to_100']['total_minutes']:.1f}",
             f"{c['one_to_100']['minutes_per_100']:.1f}"],
        ]
        lines.extend(_table(cmp_headers, cmp_rows, right_align={1, 2, 3, 4}))

    elif key == "towing":
        p = data["params"]
        cur = data["currency"]
        trailer_txt = "none" if p["trailer"] == "none" else f"{p['trailer']} ({p['trailer_weight']:g} {p['trailer_weight_unit']})"
        lines.append(
            f"Grade: {p['grade_pct']:g}% round-trip  |  Trailer: {trailer_txt}  |  "
            f"Headwind: {p['headwind']:g} {p['speed_unit']}  |  Rain: {'yes' if p['rain'] else 'no'}  |  "
            f"Speed: {p['speed']:g} {p['speed_unit']}"
        )
        lines.append("")
        headers = ["Vehicle", "Regen", "Hills", "Wind", "Rain", "Towing", "Total", "Extra cost"]
        rows = []
        for vkey in ("gas", "hybrid", "ev"):
            v = data["vehicles"][vkey]
            b = v["breakdown"]
            rows.append([
                v["label"],
                f"{v['regen_pct']}%",
                f"{b['hills']['pct']:+.1f}%",
                f"{b['wind']['pct']:+.1f}%",
                f"{b['rain']['pct']:+.1f}%",
                f"{b['towing']['pct']:+.1f}%",
                f"{v['total_pct']:+.1f}%",
                money(v["cost_delta"], cur),
            ])
        lines.extend(_table(headers, rows, right_align={1, 2, 3, 4, 5, 6, 7}))

    elif key == "grid":
        rate_u = data["rate_unit"]
        cx = data["crossovers"]
        lines.append(
            f"Selected grid: {data['selected']['grid_g_per_kwh']:.0f} g CO2e/kWh ({data['selected']['source']})  |  "
            f"EV beats Hybrid < {cx['beats_hybrid_below_g_per_kwh']:.0f} g/kWh  |  "
            f"EV beats Gas < {cx['beats_gas_below_g_per_kwh']:.0f} g/kWh"
        )
        lines.append("")
        headers = ["Region", "Grid (g/kWh)", f"EV ({rate_u})", "Beats Hybrid", "Beats Gas"]
        rows = [
            [
                f"{pr['label']} ({pr['code']})",
                f"{pr['g_per_kwh']:.0f}",
                f"{pr['ev_g_per_dist']:.0f}",
                "yes" if pr["beats_hybrid"] else "no",
                "yes" if pr["beats_gas"] else "no",
            ]
            for pr in data["presets"]
        ]
        lines.extend(_table(headers, rows, right_align={1, 2}))

    elif key == "cycling":
        cur = data["currency"]
        p = data["params"]
        b = data["breakdown"]
        s = data["selected"]
        a = data["aero"]
        ph = data["physiology"]
        perf = data["performance"]
        fuel = data["fueling"]
        env = data["environment"]
        cmp_ = data["comparison"]
        wind_str = f"{p['wind']:+g}" if p["wind"] != 0 else "0"
        lines.append(
            f"Distance: {p['distance']:g} {p['distance_unit']}  |  Climb: {p['climb']:g} {p['climb_unit']}  |  "
            f"Wind: {wind_str} {p['wind_unit']}  |  Rider: {p['rider_weight']:g} {p['weight_unit']} + "
            f"Bike: {p['bike_weight']:g} {p['weight_unit']} ({p['bike_aero']}, {p['position']}, "
            f"{p['clothing']}, {p['helmet']})"
        )
        lines.append(
            f"Environment: Altitude {env['altitude']:g} {env['altitude_unit']} "
            f"(rho {env['air_density_kg_m3']:.3f} kg/m^3, {env['altitude_retention_pct']:.1f}% VO2 max)  |  "
            f"Temp {env['temp']:g}{env['temp_unit']} ({env['humidity_pct']:g}% RH, heat stress: {env['heat_stress']}, "
            f"+{env['hr_drift_bpm']} bpm drift)  |  Training Effect {env['training_effect']:.1f} ({env['training_effect_label']})"
        )
        lines.append(
            f"Aerodynamics: CdA {a['cda_m2']:.3f} m^2  |  Crr {a['crr']:.4f}  |  "
            f"Flat {a['flat_speed']:.1f} {a['flat_speed_unit']}  |  Climb {a['climb_speed']:.1f} {a['climb_speed_unit']}  |  "
            f"Aero crossover {perf['aero_crossover']:.1f} {perf['speed_unit']}  |  "
            f"Power split {a['aero_w']} W aero / {a['rolling_w']} W rolling / {a['gravity_w']} W gravity "
            f"(+{a['drag_delta_w']} W drag vs race setup)"
        )
        ftp_str = (
            f"FTP {ph['ftp_w']} W (sea level {env['ftp_sea_w']} W, -{env['altitude_power_loss_pct']:.1f}%)"
            if env["altitude_m"] > 0
            else f"FTP {ph['ftp_w']} W"
        )
        lines.append(
            f"Physiology: VO2 max {ph['vo2_max']} ({ph['vo2_class']})  |  {ftp_str} ({ph['w_per_kg']:.2f} W/kg)  |  "
            f"Z{ph['zone']} {ph['zone_name']} ({ph['target_power_w']} W, {ph['target_hr_bpm']} bpm)  |  "
            f"IF {ph['intensity_factor']:.2f}  |  TSS {ph['tss']} (~{ph['recovery_hours']} h recovery)"
        )
        gr = perf["gearing"]
        lines.append(
            f"Performance: VAM {perf['vam']:,} {perf['vam_unit']} ({perf['vam_label']})  |  "
            f"Gearing at {gr['max_grade_pct']:g}%: {gr['recommended_gear']} recommended "
            f"(34x28 cadence {gr['cadence_34x28']} rpm, {gr['steep_speed']:.1f} {gr['speed_unit']})"
        )
        bonk_str = (
            f"unfueled bonk at {fuel['bonk_unfueled']:g} {fuel['distance_unit']}"
            if fuel["bonk_unfueled"] is not None
            else "no unfueled bonk"
        )
        lines.append(
            f"Fueling: {ph['carb_pct']}% carbs / {ph['fat_pct']}% fat ({ph['carbs_g']} g carbs, {ph['carbs_g_per_hr']} g/h, "
            f"intake {fuel['intake_g_per_hr']:g} g/h, target {fuel['recommended_g_per_hr']} g/h, {fuel['gut_mix']})  |  "
            f"Glycogen finish {fuel['end_glycogen_pct']}% ({bonk_str})  |  "
            f"Hydration {fuel['hydration_l']:.1f} L ({fuel['bottles_750ml']:.1f} x 750 mL)  |  "
            f"Sodium {fuel['sodium_mg_per_hr']} mg/h ({fuel['total_sodium_mg']:,} mg total)"
        )
        vs = cmp_["vs_driving"]
        ann = cmp_["annual"]
        lines.append(
            f"Vs. driving: car fuel {money(vs['car_fuel_cost'], cur)}, net saved {money(vs['net_money_saved'], cur)}, "
            f"CO2e saved {vs['co2_saved_kg']:.2f} kg ({ann['rides_per_year']}x/yr: "
            f"{ann['distance']:,.0f} {ann['distance_unit']}, {ann['kcal']:,} kcal, "
            f"{money(ann['money_saved'], cur)}, {ann['co2_saved_kg']:.0f} kg CO2e)"
        )
        lines.append("")
        headers = [f"Climb ({p['climb_unit']})", "Energy (kcal)", "Bananas", "Snack cost", "Saddle time"]
        rows = [
            [
                f"{pt['climb']:g}",
                f"{pt['kcal']:,}",
                f"{pt['bananas']:.1f}",
                money(pt["cost"], cur),
                _format_hm(pt["saddle_min"]),
            ]
            for pt in data["series"]
        ]
        lines.extend(_table(headers, rows, right_align={0, 1, 2, 3, 4}))
        lines.append("")
        z_headers = ["Zone", "Heart rate (bpm)", "Power (W)", "Carb share"]
        z_rows = [
            [
                f"{'* ' if z['zone'] == ph['zone'] else '  '}Z{z['zone']} {z['name']}",
                f"{z['hr_low']}-{z['hr_high']}",
                f"{z['power_w']}",
                f"{z['carb_pct']}%",
            ]
            for z in ph["zones"]
        ]
        lines.extend(_table(z_headers, z_rows, right_align={1, 2, 3}))
        lines.append("")
        lines.append(
            f"Breakdown at {p['climb']:g} {p['climb_unit']}: flat {b['flat_kcal']:,} kcal, "
            f"hills {b['climb_kcal']:+,} kcal, wind {b['wind_kcal']:+,} kcal = {b['total_kcal']:,} kcal "
            f"(Dietary CO2e: {s['dietary_co2_kg']:.2f} kg vs {s['gas_car_co2_kg']:.2f} kg gas car, "
            f"{s['co2_less_pct']:.0f}% less)."
        )

    elif key == "trip":
        cur = data["currency"]
        b, s, d = data["baseline"], data["scenario"], data["deltas"]
        headers = ["Metric", "Baseline", "What-If", "Delta"]
        cost_delta_str = f"+{money(d['cost'], cur)}" if d["cost"] > 0 else money(d["cost"], cur)
        stops_delta_str = f"{d['stops']:+d}" if d["stops"] else "0"
        rows = [
            ["Cost", money(b["cost"], cur), money(s["cost"], cur), f"{cost_delta_str} ({d['cost_pct']:+.1f}%)"],
            ["CO2e (kg)", f"{b['co2_kg']:.1f}", f"{s['co2_kg']:.1f}", f"{d['co2_kg']:+.1f} ({d['co2_pct']:+.1f}%)"],
            ["Time (min)", f"{b['minutes']:.0f}", f"{s['minutes']:.0f}", f"{d['minutes']:+.0f}"],
            [f"Energy ({b['energy_unit']})", f"{b['energy']:g}", f"{s['energy']:g}", f"{d['energy']:+.2f} ({d['energy_pct']:+.1f}%)"],
            ["Stops", f"{b['stops']}", f"{s['stops']}", stops_delta_str],
        ]
        lines.extend(_table(headers, rows, right_align={1, 2, 3}))

    lines.extend(["", f"Takeaway: {data['takeaway']}"])

    if data.get("references"):
        lines.extend(["", "Sources:"])
        for r in data["references"]:
            url = f" ({r['url']})" if r.get("url") else ""
            lines.append(f"  - {r['title']}{url}")

    return "\n".join(lines)
