"""Vehicle weight dependence: fuel mass, passengers, cargo, or flat payload.

EPA's 5-cycle test weight (40 CFR 86.1803) and WLTP test mass already include a reference load:
one driver (~75 kg) plus a full (or nearly full) tank of fuel. Drive Well therefore computes
weight effects from delta mass relative to that baseline:
  delta_m(x) = (non_fuel_payload - REF_DRIVER_KG) + (fuel_mass(x) - full_tank_fuel_mass)

- Fuel weight is always included from tank capacity, start level, burn-down, and fill-ups
  (densities from US DOE AFDC, ref afdc-fuel-properties; 0 kg/kWh for electric batteries).
- Flat-road mass sensitivity combines rolling resistance share s_rr(v) = A / (A + B*v + C*v^2)
  from EPA road-load medians (ref epa-test-cars) with urban/stop-and-go braking inertia reduced
  by (1 - regen) for hybrids and EVs (ref jrc-in-use).
- Grade (hill climbing) and wet-road rolling resistance use the actual loaded mass directly in
  resistance.py, avoiding double counting.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from .trouble import fault

if TYPE_CHECKING:
    from .model import Economy, Leg

DEFAULT_PASSENGER_KG = 75.0    # ISO / WLTP standard adult mass (165.3 lb, 11.8 st)
REF_PASSENGERS = 1
FUEL_REF_SHARE = 0.92          # regulatory test tank fill (between EPA 100% curb weight and WLTP 90% tank)
MAX_PASSENGERS = 60
MAX_PASSENGER_KG = 300.0
MAX_CARGO_KG = 45000.0
MAX_PAYLOAD_KG = 45000.0

# Liquid / gaseous fuel mass densities in kg per litre (or kg per gasoline-equivalent L for CNG).
# Electric batteries and cycling calories have zero mass change with state of charge.
FUEL_DENSITY_KG_PER_L: dict[str, float] = {
    "gasoline": 0.745,
    "regular": 0.745,
    "midgrade": 0.745,
    "premium": 0.745,
    "diesel": 0.835,
    "hvo": 0.780,
    "e85": 0.785,
    "e100": 0.789,
    "lpg": 0.540,
    "cng": 0.680,
    "electricity": 0.0,
    "carbs": 0.0,
}

# Stop-and-go braking inertia share by traffic congestion level (on urban / non-motorway roads).
_URBAN_INERTIA = {"none": 0.22, "light": 0.30, "moderate": 0.38, "heavy": 0.45}
_MOTORWAY_INERTIA = {"none": 0.0, "light": 0.02, "moderate": 0.08, "heavy": 0.18}
_REGEN_INERTIA_RECOVERY = 0.65


@dataclass(frozen=True)
class VehicleLoad:
    """Non-fuel load carried by the vehicle (people + cargo, or a flat payload)."""
    mode: str = "people"                       # "people" or "flat"
    passengers: int = REF_PASSENGERS           # total people incl. driver (people mode)
    passenger_kg: float = DEFAULT_PASSENGER_KG
    cargo_kg: float = 0.0
    payload_kg: float | None = None            # flat total load in addition to curb weight + fuel

    def __post_init__(self) -> None:
        if self.mode not in ("people", "flat"):
            raise fault(ValueError("load mode must be 'people' or 'flat'"), field="payload")
        if self.mode == "flat":
            if self.payload_kg is None or self.payload_kg < 0:
                raise fault(ValueError("payload weight must be 0 or more"), field="payload")
            if self.payload_kg > MAX_PAYLOAD_KG:
                raise fault(ValueError(f"payload weight must be at most {MAX_PAYLOAD_KG:,.0f} kg"), field="payload")
        else:
            if not isinstance(self.passengers, int) or isinstance(self.passengers, bool) or self.passengers < 1:
                raise fault(ValueError("number of passengers (including driver) must be at least 1"), field="passengers")
            if self.passengers > MAX_PASSENGERS:
                raise fault(ValueError(f"number of passengers must be at most {MAX_PASSENGERS}"), field="passengers")
            if self.passenger_kg <= 0 or self.passenger_kg > MAX_PASSENGER_KG:
                raise fault(ValueError(f"average passenger weight must be between 1 and {MAX_PASSENGER_KG:,.0f} kg"), field="passenger_weight")
            if self.cargo_kg < 0 or self.cargo_kg > MAX_CARGO_KG:
                raise fault(ValueError(f"cargo weight must be between 0 and {MAX_CARGO_KG:,.0f} kg"), field="cargo")

    @property
    def non_fuel_kg(self) -> float:
        """Total non-fuel weight (people + cargo, or flat payload)."""
        if self.mode == "flat":
            return float(self.payload_kg or 0.0)
        return self.passengers * self.passenger_kg + self.cargo_kg

    @property
    def is_default(self) -> bool:
        return (
            self.mode == "people"
            and self.passengers == REF_PASSENGERS
            and abs(self.passenger_kg - DEFAULT_PASSENGER_KG) < 1e-6
            and self.cargo_kg == 0.0
        )

    def delta_payload_kg(self, *, bicycle: bool = False) -> float:
        """Payload mass delta relative to the vehicle rating's reference load."""
        if bicycle:
            # Bicycle econ.weight_kg already represents rider + bike; only cargo/flat gear is extra.
            return float(self.payload_kg or 0.0) if self.mode == "flat" else self.cargo_kg
        return self.non_fuel_kg - (REF_PASSENGERS * DEFAULT_PASSENGER_KG)


DEFAULT_LOAD = VehicleLoad()


def fuel_density(fuel_kind: str | None) -> float:
    """Mass density of a fuel in kg per litre (0.0 for electricity and cycling carbs)."""
    if not fuel_kind:
        return FUEL_DENSITY_KG_PER_L["gasoline"]
    return FUEL_DENSITY_KG_PER_L.get(fuel_kind.strip().lower(), FUEL_DENSITY_KG_PER_L["gasoline"])


def fuel_mass_kg(litres: float, fuel_kind: str | None) -> float:
    """Mass in kg of `litres` of fuel."""
    return max(0.0, litres) * fuel_density(fuel_kind)


def fuel_reference_kg(tank_l: float, fuel_kind: str | None) -> float:
    """Reference fuel weight baked into rated test weight (FUEL_REF_SHARE = 92% of stock tank for liquid fuels, 0 for EVs)."""
    return fuel_mass_kg(tank_l * FUEL_REF_SHARE, fuel_kind)


def leg_fuel_profile(
    legs: list["Leg"],
    start_l: float,
    tank_l: float,
    fills: list[tuple[float, float]],
    fuel_kind: str | None,
) -> tuple[list[float], float, float, float]:
    """Compute per-leg midpoint fuel mass (kg) along a trip, accounting for burn-down and fill-ups.

    `fills` is a sorted list of (km, litres_added).
    Returns (per_leg_fuel_kg, start_kg, mean_kg, end_kg).
    """
    dens = fuel_density(fuel_kind)
    if dens <= 0.0 or not legs:
        return [0.0] * len(legs), 0.0, 0.0, 0.0
    ordered = sorted(fills, key=lambda x: x[0])
    fi = 0
    level = min(max(start_l, 0.0), tank_l)
    start_kg = level * dens
    per_leg: list[float] = []
    km = 0.0
    weighted_sum = 0.0
    total_km = 0.0
    for leg in legs:
        start_km = km
        end = km + leg.km
        # Apply any fills at or before the start of this leg
        while fi < len(ordered) and ordered[fi][0] <= start_km + 1e-6:
            level = min(tank_l, level + max(0.0, ordered[fi][1]))
            fi += 1
        # Exact distance-weighted piecewise integration across any mid-leg refills
        burn = leg.fuel if leg.fuel > 0 else 0.0
        if leg.km > 0:
            rate = burn / leg.km
            pos = start_km
            area_l_km = 0.0
            while fi < len(ordered) and ordered[fi][0] < end - 1e-6:
                f_km, f_add = ordered[fi]
                sub_km = max(0.0, f_km - pos)
                next_lvl = max(0.0, level - rate * sub_km)
                area_l_km += 0.5 * (level + next_lvl) * sub_km
                level = min(tank_l, next_lvl + max(0.0, f_add))
                pos = f_km
                fi += 1
            rem_km = max(0.0, end - pos)
            end_level = max(0.0, level - rate * rem_km)
            area_l_km += 0.5 * (level + end_level) * rem_km
            mid_level = area_l_km / leg.km
        else:
            end_level = max(0.0, level - burn)
            mid_level = 0.5 * (level + end_level)
        kg = mid_level * dens
        per_leg.append(kg)
        weighted_sum += kg * leg.km
        total_km += leg.km
        level = end_level
        km = end
    # Apply any fill right at the destination for end_kg reporting
    while fi < len(ordered) and ordered[fi][0] <= km + 1e-6:
        level = min(tank_l, level + max(0.0, ordered[fi][1]))
        fi += 1
    end_kg = level * dens
    mean_kg = weighted_sum / total_km if total_km > 0 else start_kg
    return per_leg, start_kg, mean_kg, end_kg


def flat_factor(
    delta_kg: float,
    base_kg: float,
    mph: float,
    *,
    urban: bool,
    motorway: bool,
    traffic_level: str,
    econ: "Economy",
) -> float:
    """Flat-road fuel/energy multiplier for mass change `delta_kg` relative to rated reference mass.

    Combines:
      1. Rolling resistance share s_rr(v) = A / (A + B*v + C*v^2) from EPA test road-load curves.
      2. Stop-and-go inertial braking work on urban/congested segments, reduced by (1 - regen)
         for EVs and hybrids.
    Hills and wet-road rolling resistance are handled separately in resistance.py using actual mass.
    """
    if abs(delta_kg) < 1e-6 or base_kg <= 0:
        return 1.0
    if econ.kind == "bicycle":
        # Flat-road cycling rolling resistance share (~40% at 21 km/h) when resistance.apply is not run.
        ratio = delta_kg / base_kg
        return max(0.75, 1.0 + 0.40 * ratio)
    from . import resistance
    if econ.two_wheeler:
        a = resistance.MOTO_ROLLING * (base_kg + REF_PASSENGERS * DEFAULT_PASSENGER_KG) * resistance.G
        area = econ.cda_m2 or resistance.MOTO_DRAG_AREA
        c = 0.5 * resistance.AIR_KG_M3 * area * (1.609344 / 3.6) ** 2
        b = 0.0
    elif econ.heavy:
        a = resistance.HEAVY_ROLLING * base_kg * resistance.G
        area = resistance.HEAVY_DRAG_AREA.get(econ.vehicle_class, resistance.OTHER_HEAVY_DRAG_AREA)
        c = 0.5 * resistance.AIR_KG_M3 * area * (1.609344 / 3.6) ** 2
        b = 0.0
    else:
        size = "car" if econ.vehicle_class == "car" else "truck"
        ref_test_kg, a_lbf, b_lbf, c_lbf = resistance.LOADS[(size, econ.kind)]
        a, b, c = a_lbf * resistance.LBF, b_lbf * resistance.LBF, c_lbf * resistance.LBF
        if econ.vehicle_class not in ("car", "suv", "pickup", "van") and ref_test_kg > 0:
            a = a * (base_kg / ref_test_kg)
    road_load = a + b * mph + c * mph * mph
    s_rr = a / road_load if road_load > 0 else 0.35
    if motorway:
        inertia = _MOTORWAY_INERTIA.get(traffic_level, 0.0)
    elif urban:
        inertia = _URBAN_INERTIA.get(traffic_level, 0.30)
    else:
        # Rural non-motorway roads have occasional junctions/slowdowns
        inertia = 0.12 if traffic_level in ("none", "light") else 0.22
    regen = _REGEN_INERTIA_RECOVERY if (econ.kind == "electric" or econ.hybrid) else 0.0
    sensitivity = s_rr + inertia * (1.0 - regen)
    ref_mass = base_kg + REF_PASSENGERS * DEFAULT_PASSENGER_KG
    return max(0.75, 1.0 + sensitivity * (delta_kg / ref_mass))
