"""Vehicles the official catalogues don't cover: heavy-duty pickups, vans, box trucks, semis, RVs, motorcycles, scooters, and bicycles.

The figures are rough typical values, not ratings; every result that uses one says so. Pass your own
figure (--mpg / --l100km / --kwh100km) whenever you know it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class Preset:
    id: str
    label: str
    fuel: str              # requirement name in fuels.REQUIREMENTS
    mpg: float             # typical combined US MPG (0 for non-fuel presets like bicycle or electric)
    weight_kg: float       # typical operating curb weight (rider + bike for bicycle)
    tank_l: float          # tank in L (kWh for electric, glycogen kcal for bicycle)
    heavy: bool            # use the heavy-truck speed rule and truck routing
    height_m: float | None = None
    length_m: float | None = None
    width_m: float | None = None
    axles: int | None = None
    reference: str = ""    # id in references.py
    kind: str = "fuel"     # "fuel", "electric", or "bicycle"
    kcal_per_km: float | None = None   # bicycle: flat cruising baseline (kcal/km)
    cruise_kmh: float | None = None    # bicycle: flat touring cruising speed (km/h)
    kwh_per_100km: float | None = None # electric presets: combined consumption (kWh/100 km)
    two_wheeler: bool = False          # motorcycles and scooters (motorized two-wheelers)
    motorway_ok: bool = True           # False for low-speed urban mopeds/scooters (avoid motorways)
    top_speed_kmh: float | None = None # practical cruising/legal top speed cap (km/h)
    cda_m2: float | None = None        # aerodynamic drag area (m2) for motorcycles/scooters
    charge_kw: float | None = None     # electric presets: typical AC/DC peak charging power (kW)


PRESETS = {p.id: p for p in [
    Preset("hd-pickup-diesel", "Heavy-duty pickup, diesel (¾-1 ton: F-250/350, Ram 2500/3500, Silverado HD)",
           "diesel", 15.0, 3600, 130, False, reference="cr-hd-pickup"),
    Preset("hd-pickup-gas", "Heavy-duty pickup, gasoline (¾-1 ton)", "regular", 12.0, 3300, 130, False,
           reference="rough-typical"),
    Preset("cargo-van-diesel", "Large van, diesel (Sprinter/Transit/ProMaster class)", "diesel", 18.0, 2800, 95, False,
           reference="rough-typical"),
    Preset("camper-van", "Camper van (class B)", "diesel", 17.0, 3500, 95, False, height_m=2.9,
           reference="rough-typical"),
    Preset("rv-class-c", "Motorhome, class C", "regular", 10.0, 5500, 210, True, height_m=3.4, length_m=8.0,
           width_m=2.5, axles=2, reference="rough-typical"),
    Preset("rv-class-a", "Motorhome, class A (gasoline)", "regular", 8.0, 9000, 300, True, height_m=3.8,
           length_m=11.0, width_m=2.6, axles=2, reference="rough-typical"),
    Preset("box-truck", "Box truck, class 6 diesel", "diesel", 8.1, 9000, 190, True, height_m=3.8, length_m=9.0,
           width_m=2.6, axles=2, reference="fhwa-vm1"),
    Preset("semi", "Tractor-trailer, class 8 diesel", "diesel", 6.4, 30000, 1140, True, height_m=4.1, length_m=21.5,
           width_m=2.6, axles=5, reference="nacfe-run-on-less"),
    Preset("scooter-50", "Moped / 50 cc scooter (no motorways)", "regular", 102.0, 95.0, 5.0, False,
           reference="rough-typical", two_wheeler=True, motorway_ok=False, top_speed_kmh=50.0, cda_m2=0.62),
    Preset("scooter-125", "Commuter scooter (125-150 cc)", "regular", 90.0, 125.0, 7.0, False,
           reference="rough-typical", two_wheeler=True, motorway_ok=True, top_speed_kmh=95.0, cda_m2=0.62),
    Preset("motorcycle-commuter", "Motorcycle, commuter / middleweight (300-500 cc)", "regular", 62.0, 175.0, 14.0, False,
           reference="rough-typical", two_wheeler=True, motorway_ok=True, cda_m2=0.60),
    Preset("motorcycle-touring", "Motorcycle, touring / adventure (750-1200 cc)", "regular", 43.0, 245.0, 20.0, False,
           reference="rough-typical", two_wheeler=True, motorway_ok=True, cda_m2=0.68),
    Preset("e-scooter", "Electric scooter / moped (urban, no motorways)", "electricity", 0.0, 100.0, 3.5, False,
           reference="rough-typical", kind="electric", kwh_per_100km=5.0,
           two_wheeler=True, motorway_ok=False, top_speed_kmh=55.0, cda_m2=0.60, charge_kw=1.5),
    Preset("e-motorcycle", "Electric motorcycle (highway-capable)", "electricity", 0.0, 210.0, 14.0, False,
           reference="rough-typical", kind="electric", kwh_per_100km=9.0,
           two_wheeler=True, motorway_ok=True, cda_m2=0.55, charge_kw=6.6),
    Preset("bicycle", "Bicycle (human-powered, carb-fueled)", "carbs", 0.0, 85.0, 1500.0, False,
           reference="cycling-physics", kind="bicycle", kcal_per_km=22.0, cruise_kmh=21.0),
]}

_BIKE_STRONG = ("bicycle", "bicycles", "bike", "bikes", "cycling", "cyclist", "pedal", "pedals", "pedaling", "biking")
_BIKE_MODIFIERS = ("road", "touring", "commuter", "gravel", "hybrid", "mountain", "city", "human", "powered", "carb", "carbs", "fueled", "push", "preset")

_TWO_WHEELER_ALIASES: dict[str, str] = {
    "moped": "scooter-50",
    "50cc scooter": "scooter-50",
    "scooter 50": "scooter-50",
    "scooter-50": "scooter-50",
    "scooter": "scooter-125",
    "motor scooter": "scooter-125",
    "125cc scooter": "scooter-125",
    "150cc scooter": "scooter-125",
    "scooter 125": "scooter-125",
    "scooter-125": "scooter-125",
    "motorcycle": "motorcycle-commuter",
    "motorbike": "motorcycle-commuter",
    "commuter motorcycle": "motorcycle-commuter",
    "motorcycle-commuter": "motorcycle-commuter",
    "touring motorcycle": "motorcycle-touring",
    "adventure motorcycle": "motorcycle-touring",
    "motorcycle-touring": "motorcycle-touring",
    "e-scooter": "e-scooter",
    "escooter": "e-scooter",
    "electric scooter": "e-scooter",
    "electric moped": "e-scooter",
    "e-motorcycle": "e-motorcycle",
    "emotorcycle": "e-motorcycle",
    "electric motorcycle": "e-motorcycle",
    "electric motorbike": "e-motorcycle",
}


def match_bicycle(text: str) -> bool:
    """True when `text` is asking for the human-powered bicycle preset (e.g. 'bicycle', 'bike', 'cycling', 'pedal', 'road bike')."""
    words = [w for w in re.findall(r"[a-z0-9]+", (text or "").lower()) if not re.fullmatch(r"(19|20)\d\d", w)]
    if not words:
        return False
    allowed = set(_BIKE_STRONG) | set(_BIKE_MODIFIERS)
    if not all(w in allowed or (len(w) >= 3 and any(s.startswith(w) for s in _BIKE_STRONG)) for w in words):
        return False
    if any(w in _BIKE_STRONG or (len(w) >= 3 and any(s.startswith(w) for s in ("bicycle", "cycling", "cyclist", "pedal"))) for w in words):
        return True
    return "human" in words and "powered" in words


def match_two_wheeler(text: str) -> str | None:
    """Return a motorcycle/scooter preset id when `text` unambiguously names one (e.g. 'motorcycle', '50cc scooter', 'e-scooter')."""
    words = [w for w in re.findall(r"[a-z0-9-]+", (text or "").lower()) if not re.fullmatch(r"(19|20)\d\d", w)]
    cleaned = " ".join(words)
    if not cleaned:
        return None
    if cleaned in _TWO_WHEELER_ALIASES:
        return _TWO_WHEELER_ALIASES[cleaned]
    # Normalize spaces/hyphens for e.g. "e scooter" -> "e-scooter"
    compact = cleaned.replace("-", " ")
    for k, pid in _TWO_WHEELER_ALIASES.items():
        if compact == k.replace("-", " "):
            return pid
    return None


def get(preset_id: str) -> Preset:
    try:
        return PRESETS[preset_id]
    except KeyError:
        raise ValueError(f"unknown preset '{preset_id}' (see 'drivewell presets')") from None
