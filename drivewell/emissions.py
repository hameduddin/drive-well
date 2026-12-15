"""Greenhouse gases, air pollutants, non-exhaust particulates, and amortized lifecycle CO2e of a trip.

- exhaust: the CO2 that leaves the car (zero for an electric car or bicycle);
- total: well-to-wheel CO2e including producing the fuel or the electricity (fair across fuels);
- per-passenger CO2e: total CO2e divided by occupant count;
- non-exhaust PM2.5 / PM10: tyre, brake, and road-surface wear scaled by loaded mass, road type, traffic, and regen braking (EMEP/EEA 2023);
- tailpipe air pollutants: NOx, exhaust PM2.5, CO, and NMVOC by fuel, emission standard era, effort, and cold starts (EMEP/EEA COPERT 2023);
- manufacturing / lifecycle: amortized vehicle glider + traction battery manufacturing CO2e kept separate from operational totals (ICCT 2021).

Fuels: UK government conversion factors 2026 (ref desnz-2026), one method for every fuel. Their exhaust CO2 is within 0.4%
(gasoline) and 2.5% (diesel) of EPA's (ref epa-co2-per-gallon).
- Gasoline counts as plain petrol whatever the pump's ethanol share: a blend holds less carbon per litre but takes more
  litres, and fuel-economy ratings are per litre of plain gasoline.
- By convention the CO2 from burning biofuel counts in the exhaust figure but not in the total, as the plants took it up.
Electricity: ref grid-co2 by country, ref egrid-2023 by US state (plus grid losses, ref egrid-losses), and ref eccc-nir-ca-grid
by Canadian province/territory (delivered consumption intensity).
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING

from .fuels import Grade

if TYPE_CHECKING:
    from .model import Conditions, Economy, Run

DATA = Path(__file__).with_name("data") / "grid_co2.json"
PETROL_KWH_PER_L = 2.33955 / 0.25309          # net energy, from the same factors per litre and per kWh
ETHANOL = (1.52, 0.00901 + 0.61516)
PETROL = (2.33955, 2.35372 + 0.60664)
E85_ETHANOL = 0.75                            # sold with 51-83% ethanol; assumption
# Extra dietary food-system emissions for human-powered cycling (carb-rich diet: bananas, oats, bread, trail mix).
# ~0.73 g CO2e per kcal -> ~16 g CO2e/km at 22 kcal/km flat (refs ecf-cycling-co2, poore-nemecek-2018, brand-2021-cycling).
CARB_CO2E_KG_PER_KCAL = 0.00073
# kg per litre (or per kcal for carbs): (exhaust CO2, total CO2e)
FUELS = {
    "gasoline": PETROL,
    "diesel": (2.62818, 2.66155 + 0.62409),
    "hvo": (2.43, 0.03558 + 0.56439),         # renewable (paraffinic) diesel
    "lpg": (1.55491, 1.55713 + 0.18551),
    # CNG economy figures are per gasoline-equivalent litre, so convert through energy
    "cng": (0.20158 * PETROL_KWH_PER_L, (0.20199 + 0.04198) * PETROL_KWH_PER_L),
    "e85": tuple(E85_ETHANOL * e + (1 - E85_ETHANOL) * p for e, p in zip(ETHANOL, PETROL)),
    "e100": ETHANOL,
    "carbs": (0.0, CARB_CO2E_KG_PER_KCAL),
}
# Share of generated electricity lost on the way. UK: T&D share in the DESNZ factors. Elsewhere: our assumption between the two.
GRID_LOSS = {"US": 0.042, "GB": 0.01299 / (0.13096 + 0.01299)}
OTHER_GRID_LOSS = 0.07


@dataclass(frozen=True)
class Grid:
    g_per_kwh: float   # CO2e per kWh that reaches the charger
    what: str          # e.g. "New England grid, 2023"
    known: bool = True
    ref: str | None = None


@lru_cache(maxsize=1)
def _table() -> dict:
    return json.loads(DATA.read_text())


def countries() -> list[str]:
    """Every country we know something about."""
    return list(_table()["countries"])


def grid(country: str | None, region: str | None = None, own: dict[str, float] | None = None) -> Grid:
    """`own`: your figures in g per kWh at the charger, by "CC-REGION", "CC" or "" for everywhere."""
    t, c = _table(), (country or "").upper()
    reg = (region or "").upper() or None
    for key in (f"{c}-{reg}" if reg else None, c, ""):
        if key is not None and own and key in own:
            return Grid(own[key], "your figure")
    supply = lambda g: g / (1 - GRID_LOSS.get(c, OTHER_GRID_LOSS))
    if c == "US" and reg in t["us_states"]:
        g, label = t["us_states"][reg]
        return Grid(supply(g), f"{label or reg} {'grid' if label else 'power plants'}, {t['egrid_year']}", ref="egrid-2023")
    if c == "CA" and reg in t.get("ca_provinces", {}):
        g, label = t["ca_provinces"][reg]
        # ECCC NIR reports delivered Scope 2 consumption intensities (direct generation + T&D losses)
        return Grid(float(g), f"{label} grid, {t.get('ca_nir_year', 2024)} (ECCC NIR, direct + T&D)", ref="eccc-nir-ca-grid")
    if c in t["countries"]:
        g, year = t["countries"][c]
        return Grid(supply(g), f"{c} average, {year}", ref="grid-co2")
    g, year = t["world"]
    return Grid(supply(g), f"world average, {year}", known=False, ref="grid-co2")


def fuel_factors(kind: str, grade: Grade | None = None) -> tuple[float, float]:
    """(exhaust CO2, total CO2e) in kg per litre."""
    if grade and kind == "diesel" and grade.biodiesel == "paraffinic":
        kind = "hvo"
    if grade and kind == "e85" and (grade.ethanol or "").startswith("E100"):
        kind = "e100"
    return FUELS[kind]


# ---- Non-exhaust particulate matter: tyre, brake and road wear (EMEP/EEA 2023 Ch. 1.A.3.b.vi-vii)

_REF_CAR_KG = 1550.0
_MOTO_REF_KG = 220.0
# Passenger-car baseline mg/km at 1,550 kg (EMEP/EEA 2023 medians): (PM2.5, PM10)
_TIRE_MG_KM = (4.5, 6.4)       # TSP 10.7 mg/km * 0.42 (PM2.5) / 0.60 (PM10)
_BRAKE_MG_KM = (2.9, 7.5)      # TSP ~7.5-13.7 mg/km; PM2.5 ~2.9, PM10 ~7.5
_ROAD_MG_KM = (4.05, 7.5)      # TSP 15.0 mg/km * 0.27 (PM2.5) / 0.50 (PM10)
# Powered two-wheeler baseline mg/km at 220 kg (EMEP/EEA 2023 L-category): (PM2.5, PM10)
_MOTO_TIRE_MG_KM = (1.9, 2.8)
_MOTO_BRAKE_MG_KM = (1.4, 3.7)
_MOTO_ROAD_MG_KM = (1.6, 3.0)
_BIKE_TIRE_MG_KM = (0.3, 0.5)
_BIKE_BRAKE_MG_KM = (0.1, 0.2)
_CONGESTION_BRAKE = {"none": 1.0, "light": 1.15, "moderate": 1.35, "heavy": 1.60}


def non_exhaust_pm(run: "Run", econ: "Economy", cond: "Conditions", trailer=None) -> dict:
    """Estimate non-exhaust PM2.5 and PM10 (grams) from tyre, brake, and road-surface wear.

    Scales with total vehicle mass (curb + fuel + passengers/cargo + trailer), road class
    (urban/rural/motorway), traffic congestion, and regenerative braking (BEV ~75%, HEV/PHEV ~60%
    brake-wear reduction).
    """
    road_legs = [l for l in run.legs if l.km > 0 and not l.segment.ferry]
    total_km = sum(l.km for l in road_legs)
    if total_km <= 0:
        return {
            "pm25_g": 0.0, "pm10_g": 0.0, "pm25_mg_per_km": 0.0, "pm10_mg_per_km": 0.0,
            "tire_pm25_g": 0.0, "brake_pm25_g": 0.0, "road_pm25_g": 0.0,
            "tire_pm10_g": 0.0, "brake_pm10_g": 0.0, "road_pm10_g": 0.0,
            "regen_brake_reduction_pct": 0,
        }
    if econ.kind == "bicycle":
        t25, t10 = _BIKE_TIRE_MG_KM[0] * total_km / 1000.0, _BIKE_TIRE_MG_KM[1] * total_km / 1000.0
        b25, b10 = _BIKE_BRAKE_MG_KM[0] * total_km / 1000.0, _BIKE_BRAKE_MG_KM[1] * total_km / 1000.0
        pm25, pm10 = t25 + b25, t10 + b10
        return {
            "pm25_g": round(pm25, 3), "pm10_g": round(pm10, 3),
            "pm25_mg_per_km": round(pm25 * 1000.0 / total_km, 2),
            "pm10_mg_per_km": round(pm10 * 1000.0 / total_km, 2),
            "tire_pm25_g": round(t25, 3), "brake_pm25_g": round(b25, 3), "road_pm25_g": 0.0,
            "tire_pm10_g": round(t10, 3), "brake_pm10_g": round(b10, 3), "road_pm10_g": 0.0,
            "regen_brake_reduction_pct": 0,
        }

    # Regenerative braking cuts friction brake wear ~75% on BEV cars, ~60% on HEVs/PHEVs, ~50% on e-motos/e-scooters
    if econ.two_wheeler:
        regen_brake = 0.50 if econ.kind == "electric" else 1.0
        tire_base, brake_base, road_base = _MOTO_TIRE_MG_KM, _MOTO_BRAKE_MG_KM, _MOTO_ROAD_MG_KM
    else:
        regen_brake = 0.25 if econ.kind == "electric" else (0.40 if (econ.hybrid or econ.plug) else 1.0)
        tire_base, brake_base, road_base = _TIRE_MG_KM, _BRAKE_MG_KM, _ROAD_MG_KM
    trailer_kg = trailer.weight_kg if trailer else 0.0
    t25 = t10 = b25 = b10 = r25 = r10 = 0.0
    km_so_far = 0.0
    for idx, leg in enumerate(run.legs):
        if leg.km <= 0 or leg.segment.ferry:
            km_so_far += max(0.0, leg.km)
            continue
        min_mass = 120.0 if econ.two_wheeler else 600.0
        mass_kg = max(min_mass, econ.weight_kg + 75.0 + cond.delta_mass_kg(idx, bicycle=False) + trailer_kg)
        # Heavy trucks scale sub-linearly per tonne on multi-axle tires (~0.45 exponent above 3.5t -> ~5.5x car for 30t semi)
        if econ.two_wheeler:
            mass_ratio = mass_kg / _MOTO_REF_KG
        elif econ.heavy:
            mass_ratio = (3500.0 / _REF_CAR_KG) * (mass_kg / 3500.0) ** 0.45
        else:
            mass_ratio = mass_kg / _REF_CAR_KG
        seg = leg.segment
        if seg.motorway:
            tire_road_f, brake_road_f = 0.85, 0.25
        elif seg.urban:
            tire_road_f, brake_road_f = 1.25, 1.65
        else:
            tire_road_f, brake_road_f = 1.00, 0.85
        clock = None
        if cond.weather:
            clock = cond.weather.local_time(km_so_far, leg.start_h)
        if clock is None and cond.depart:
            from datetime import timedelta
            clock = cond.depart + timedelta(hours=leg.start_h)
        level_leg = cond.level(clock)
        cong_f = _CONGESTION_BRAKE.get(level_leg, 1.15) if seg.urban else 1.0
        km_g = leg.km / 1000.0   # mg -> g
        t25 += tire_base[0] * mass_ratio * tire_road_f * km_g
        t10 += tire_base[1] * mass_ratio * tire_road_f * km_g
        b25 += brake_base[0] * mass_ratio * brake_road_f * cong_f * regen_brake * km_g
        b10 += brake_base[1] * mass_ratio * brake_road_f * cong_f * regen_brake * km_g
        r25 += road_base[0] * mass_ratio * km_g
        r10 += road_base[1] * mass_ratio * km_g
        km_so_far += leg.km

    pm25 = t25 + b25 + r25
    pm10 = t10 + b10 + r10
    return {
        "pm25_g": round(pm25, 3), "pm10_g": round(pm10, 3),
        "pm25_mg_per_km": round(pm25 * 1000.0 / total_km, 1),
        "pm10_mg_per_km": round(pm10 * 1000.0 / total_km, 1),
        "tire_pm25_g": round(t25, 3), "brake_pm25_g": round(b25, 3), "road_pm25_g": round(r25, 3),
        "tire_pm10_g": round(t10, 3), "brake_pm10_g": round(b10, 3), "road_pm10_g": round(r10, 3),
        "regen_brake_reduction_pct": round((1.0 - regen_brake) * 100),
    }


# ---- Tailpipe air pollutants: NOx, exhaust PM2.5, CO, VOC (EMEP/EEA COPERT 2023)

# Hot-running emission factors in g/km: (NOx, PM2.5, CO, NMVOC) by (fuel_family, era)
_HOT_FACTORS: dict[tuple[str, str], tuple[float, float, float, float]] = {
    ("gasoline", "modern"):  (0.040, 0.0015, 0.45, 0.035),   # 2018+ (Euro 6d / Tier 3)
    ("gasoline", "mid"):     (0.065, 0.0020, 0.65, 0.055),   # 2011-2017 (Euro 5-6b / Tier 2)
    ("gasoline", "older"):   (0.160, 0.0030, 1.30, 0.140),   # 2001-2010 (Euro 3-4 / Tier 1-2)
    ("gasoline", "vintage"): (0.650, 0.0060, 4.50, 0.550),   # <=2000 (pre-Euro 3 / Tier 0-1)
    ("diesel", "modern"):    (0.140, 0.0018, 0.06, 0.010),   # 2018+ (Euro 6d SCR + DPF)
    ("diesel", "mid"):       (0.520, 0.0030, 0.10, 0.020),   # 2011-2017 (Euro 5-6b DPF, pre-RDE)
    ("diesel", "older"):     (0.720, 0.0350, 0.25, 0.045),   # 2001-2010 (Euro 3-4, mostly pre-DPF)
    ("diesel", "vintage"):   (0.950, 0.0850, 0.60, 0.110),   # <=2000 (pre-Euro 3)
    ("lpg", "modern"):       (0.035, 0.0010, 0.35, 0.030),
    ("lpg", "mid"):          (0.060, 0.0015, 0.55, 0.050),
    ("lpg", "older"):        (0.140, 0.0020, 1.10, 0.110),
    ("lpg", "vintage"):      (0.500, 0.0040, 3.20, 0.380),
    ("cng", "modern"):       (0.030, 0.0008, 0.25, 0.020),
    ("cng", "mid"):          (0.055, 0.0010, 0.40, 0.035),
    ("cng", "older"):        (0.120, 0.0015, 0.85, 0.080),
    ("cng", "vintage"):      (0.420, 0.0030, 2.50, 0.250),
    ("heavy_diesel", "modern"):  (0.450, 0.0080, 0.25, 0.025),  # Euro VI / EPA 2010+ HDV
    ("heavy_gasoline", "modern"): (0.180, 0.0040, 1.40, 0.090),
    # Powered two-wheelers (EMEP/EEA COPERT 2023 L-category): higher CO & VOC than modern cars
    ("moped", "modern"):      (0.060, 0.0120, 1.00, 0.350),     # Euro 5 50cc 4-stroke moped/scooter
    ("motorcycle", "modern"): (0.070, 0.0040, 1.10, 0.180),     # Euro 5 / EPA motorcycle
}
# Cold-start catalyst light-off over-emissions per cold start at 10 C (g/start): (NOx, PM2.5, CO, VOC)
_COLD_START_G: dict[str, tuple[float, float, float, float]] = {
    "gasoline":   (0.28, 0.008, 4.5, 0.65),
    "diesel":     (0.60, 0.012, 0.45, 0.08),
    "lpg":        (0.20, 0.004, 2.8, 0.40),
    "cng":        (0.18, 0.003, 2.0, 0.25),
    "moped":      (0.05, 0.006, 1.8, 0.45),
    "motorcycle": (0.12, 0.004, 3.2, 0.55),
}
_ERA_LABELS = {
    "modern": "Euro 6d / US Tier 3 (2018+)",
    "mid": "Euro 5-6b / US Tier 2 (2011-2017)",
    "older": "Euro 3-4 / US Tier 1-2 (2001-2010)",
    "vintage": "pre-2001 emission standard",
}


def _era_for_year(year: int | None) -> str:
    if year is None or year >= 2018:
        return "modern"
    if year >= 2011:
        return "mid"
    if year >= 2001:
        return "older"
    return "vintage"


def tailpipe_pollutants(
    run: "Run",
    econ: "Economy",
    cond: "Conditions",
    *,
    fuel_kind: str = "gasoline",
    vehicle_year: int | None = None,
) -> dict:
    """Estimate tailpipe air pollutants (NOx, exhaust PM2.5, CO, NMVOC) in grams (COPERT 2023)."""
    if econ.kind in ("electric", "bicycle"):
        return {
            "standard": "zero tailpipe", "standard_assumed": False,
            "nox_g": 0.0, "pm25_g": 0.0, "co_g": 0.0, "voc_g": 0.0,
            "cold_start_nox_g": 0.0,
        }
    fuel_legs = [l for l in run.legs if l.km > 0 and l.fuel > 0 and not l.segment.ferry]
    fuel_km = sum(l.km for l in fuel_legs)
    if fuel_km <= 0:
        return {
            "standard": "battery-only on this trip", "standard_assumed": False,
            "nox_g": 0.0, "pm25_g": 0.0, "co_g": 0.0, "voc_g": 0.0,
            "cold_start_nox_g": 0.0,
        }

    era = _era_for_year(vehicle_year)
    fk = fuel_kind.strip().lower()
    fam = "diesel" if fk in ("diesel", "hvo") else ("lpg" if fk == "lpg" else ("cng" if fk == "cng" else "gasoline"))
    if econ.two_wheeler:
        is_moped = econ.vehicle_class == "scooter-50" or not econ.motorway_ok
        fam = "moped" if is_moped else "motorcycle"
        base = _HOT_FACTORS[(fam, "modern")]
        std_label = "Euro 5 moped / 50 cc (L-category)" if is_moped else "Euro 5 / EPA motorcycle (L-category)"
    elif econ.heavy:
        base = _HOT_FACTORS[("heavy_diesel" if fam == "diesel" else "heavy_gasoline", "modern")]
        std_label = "Euro VI / EPA 2010+ heavy-duty"
    else:
        base = _HOT_FACTORS[(fam, era)]
        std_label = _ERA_LABELS[era]

    # Scale modestly with load/effort ratio (fuel burn vs typical class burn) and urban/highway mix
    if econ.two_wheeler:
        ref_l100 = 2.5 if fam == "moped" else 4.5
    elif econ.heavy:
        ref_l100 = 28.0
    elif fam == "diesel":
        ref_l100 = 7.5
    elif fk in ("e85", "e100"):
        ref_l100 = 8.5 * 1.35    # adjust for ethanol's lower volumetric energy density
    elif fk == "lpg":
        ref_l100 = 8.5 * 1.30    # adjust for LPG's lower volumetric energy density
    else:
        ref_l100 = 8.5
    actual_l100 = (sum(l.fuel for l in fuel_legs) / fuel_km) * 100.0
    effort = min(2.5, max(0.6, (actual_l100 / ref_l100) ** 0.7))
    # HVO renewable diesel cuts exhaust PM ~30% and NOx ~8% vs mineral diesel
    hvo_nox, hvo_pm = (0.92, 0.70) if fk == "hvo" else (1.0, 1.0)
    # E85 cuts exhaust PM ~25% and CO/VOC modestly (~12%)
    e85_pm, e85_covoc = (0.75, 0.88) if fk in ("e85", "e100") else (1.0, 1.0)

    nox = pm25 = co = voc = 0.0
    for leg in fuel_legs:
        seg = leg.segment
        # Urban driving elevates NOx/CO/VOC; motorway elevates diesel NOx slightly
        urb_f = 1.25 if seg.urban else (0.95 if seg.motorway else 0.90)
        nox += base[0] * effort * urb_f * hvo_nox * leg.km
        pm25 += base[1] * effort * urb_f * hvo_pm * e85_pm * leg.km
        co += base[2] * effort * (1.35 if seg.urban else 0.85) * e85_covoc * leg.km
        voc += base[3] * effort * (1.40 if seg.urban else 0.75) * e85_covoc * leg.km

    # Cold-start catalyst light-off over-emissions (when temp_model is active and non-heavy)
    cold_nox = 0.0
    if cond.temp_model and not econ.heavy and cond.starts_km:
        if run.electric_km > 0:
            # PHEV: only count starts after the battery runs out (+1 engine wake-up start if none falls at/after electric_km)
            after_ev = [s for s in cond.starts_km if run.electric_km - 1e-6 <= s < run.km - 1e-6]
            n_starts = len(after_ev) if after_ev else (1 if fuel_km > 0 else 0)
        else:
            n_starts = len([s for s in cond.starts_km if s < run.km - 1e-6])
        if n_starts > 0:
            temps = [l.temp_c for l in fuel_legs if l.temp_c is not None]
            t_mean = (sum(temps) / len(temps)) if temps else 15.0
            # Cold-start penalty rises strongly as temperature drops below 20 C
            t_mult = max(0.35, min(2.8, 1.0 + 0.055 * (10.0 - t_mean)))
            era_cold = {"modern": 0.75, "mid": 1.0, "older": 1.45, "vintage": 2.1}[era]
            cs = _COLD_START_G[fam]
            cold_nox = cs[0] * n_starts * t_mult * era_cold
            nox += cold_nox
            pm25 += cs[1] * n_starts * t_mult * era_cold
            co += cs[2] * n_starts * t_mult * era_cold
            voc += cs[3] * n_starts * t_mult * era_cold

    return {
        "standard": std_label,
        "standard_assumed": vehicle_year is None and not econ.heavy,
        "nox_g": round(nox, 2),
        "pm25_g": round(pm25, 3),
        "co_g": round(co, 2),
        "voc_g": round(voc, 2),
        "cold_start_nox_g": round(cold_nox, 2),
    }


# ---- Amortized cradle-to-grave vehicle & battery manufacturing CO2e (ICCT 2021 / ECF 2011)

# Vehicle glider + assembly + end-of-life (excluding traction battery), kg CO2e
_MFG_GLIDER_KG: dict[str, float] = {
    "car": 6500.0,
    "suv": 8200.0,
    "pickup": 9500.0,
    "van": 9500.0,
    "hd-pickup-gas": 11500.0,
    "hd-pickup-diesel": 12000.0,
    "cargo-van": 10500.0,
    "cargo-van-diesel": 10500.0,
    "camper-van": 13500.0,
    "rv-c": 16000.0,
    "rv-class-c": 16000.0,
    "rv-a": 22000.0,
    "rv-class-a": 22000.0,
    "box-truck": 18000.0,
    "semi": 35000.0,
    "scooter-50": 650.0,
    "scooter-125": 800.0,
    "motorcycle-commuter": 1100.0,
    "motorcycle-touring": 1500.0,
    "e-scooter": 650.0,
    "e-motorcycle": 1200.0,
    "bicycle": 100.0,
}
_MFG_LIFETIME_KM: dict[str, float] = {
    "box-truck": 600_000.0,
    "semi": 800_000.0,
    "camper-van": 200_000.0,
    "rv-c": 200_000.0,
    "rv-class-c": 200_000.0,
    "rv-a": 200_000.0,
    "rv-class-a": 200_000.0,
    "scooter-50": 40_000.0,
    "scooter-125": 60_000.0,
    "motorcycle-commuter": 80_000.0,
    "motorcycle-touring": 120_000.0,
    "e-scooter": 40_000.0,
    "e-motorcycle": 100_000.0,
    "bicycle": 15_000.0,
}
_DEFAULT_LIFETIME_KM = 240_000.0   # ICCT 2021 passenger-car lifetime (~150,000 mi)
_BATTERY_KG_CO2E_PER_KWH = 85.0    # ICCT 2021 global battery cell + pack manufacturing average


def manufacturing_co2(econ: "Economy", distance_km: float, *, battery_kwh: float | None = None) -> dict:
    """Amortized vehicle glider + traction-battery manufacturing CO2e for `distance_km` (ICCT 2021)."""
    glider = _MFG_GLIDER_KG.get(econ.vehicle_class, _MFG_GLIDER_KG["car"])
    life_km = _MFG_LIFETIME_KM.get(econ.vehicle_class, _DEFAULT_LIFETIME_KM)
    if econ.kind == "electric":
        kwh = battery_kwh if battery_kwh is not None else (econ.tank or 60.0)
        batt = kwh * _BATTERY_KG_CO2E_PER_KWH
    elif econ.plug is not None:
        kwh = econ.plug.tank or 14.0
        batt = kwh * _BATTERY_KG_CO2E_PER_KWH
    elif econ.hybrid:
        batt = 1.5 * _BATTERY_KG_CO2E_PER_KWH
    else:
        batt = 0.0
    total_mfg = glider + batt
    g_per_km = (total_mfg * 1000.0) / life_km
    trip_kg = (total_mfg / life_km) * max(0.0, distance_km)
    return {
        "kg": round(trip_kg, 2),
        "g_per_km": round(g_per_km, 1),
        "vehicle_kg": round(glider),
        "battery_kg": round(batt),
        "lifetime_km": round(life_km),
    }
