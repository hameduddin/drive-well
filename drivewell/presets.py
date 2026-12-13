"""Vehicles the official catalogues don't cover: heavy-duty pickups, vans, box trucks, semis, RVs, and bicycles.

The figures are rough typical values, not ratings; every result that uses one says so. Pass your own
figure (--mpg / --l100km) whenever you know it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class Preset:
    id: str
    label: str
    fuel: str              # requirement name in fuels.REQUIREMENTS
    mpg: float             # typical combined US MPG (0 for non-fuel presets like bicycle)
    weight_kg: float       # typical operating weight (rider + bike for bicycle)
    tank_l: float          # tank in L (or glycogen tank in kcal for bicycle)
    heavy: bool            # use the heavy-truck speed rule and truck routing
    height_m: float | None = None
    length_m: float | None = None
    width_m: float | None = None
    axles: int | None = None
    reference: str = ""    # id in references.py
    kind: str = "fuel"     # "fuel", "electric", or "bicycle"
    kcal_per_km: float | None = None   # bicycle: flat cruising baseline (kcal/km)
    cruise_kmh: float | None = None    # bicycle: flat touring cruising speed (km/h)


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
    Preset("bicycle", "Bicycle (human-powered, carb-fueled)", "carbs", 0.0, 85.0, 1500.0, False,
           reference="cycling-physics", kind="bicycle", kcal_per_km=22.0, cruise_kmh=21.0),
]}

_BIKE_STRONG = ("bicycle", "bicycles", "bike", "bikes", "cycling", "cyclist", "pedal", "pedals", "pedaling", "biking")
_BIKE_MODIFIERS = ("road", "touring", "commuter", "gravel", "hybrid", "mountain", "city", "human", "powered", "carb", "carbs", "fueled", "push", "preset")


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


def get(preset_id: str) -> Preset:
    try:
        return PRESETS[preset_id]
    except KeyError:
        raise ValueError(f"unknown preset '{preset_id}' (see 'drivewell presets')") from None
