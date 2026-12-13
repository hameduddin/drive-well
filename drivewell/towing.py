"""Trailers: fuel penalty and the legal towing speed limits we know about."""

from __future__ import annotations

import json
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

DATA = Path(__file__).with_name("data") / "towing_limits.json"

# Aerodynamic drag term k_a per trailer type in  T = 1 + 0.5*W_trailer/W_vehicle + k_a*(v/55 mph)^2.
# Enclosed cargo is calibrated to ORNL's test (2009 Explorer + 3,500 lb enclosed trailer: ~30% worse
# in the city, ~50% worse at 80 mph). The other types are estimates scaled by frontal area.
DRAG = {"utility": 0.08, "boat": 0.12, "enclosed": 0.29, "camper": 0.35}
LENGTH_M = {"utility": 3.0, "boat": 6.0, "enclosed": 5.0, "camper": 7.0}
MASS_TERM = 0.5


@dataclass(frozen=True)
class Trailer:
    kind: str
    weight_kg: float

    def __post_init__(self):
        if self.kind not in DRAG:
            raise ValueError(f"trailer type must be one of {', '.join(DRAG)}")
        if self.weight_kg <= 0:
            raise ValueError("trailer weight must be positive")

    def factor(self, vehicle_kg: float, speed_mph: float) -> float:
        """Multiplier on fuel per distance."""
        return 1 + MASS_TERM * self.weight_kg / vehicle_kg + DRAG[self.kind] * (speed_mph / 55) ** 2


@lru_cache(maxsize=1)
def _limits() -> dict:
    try:
        return json.loads(DATA.read_text()).get("limits", {})
    except (OSError, ValueError):
        return {}


def limit_entry(country: str | None, region: str | None) -> tuple[str, dict] | None:
    table = _limits()
    for key in (f"{country}-{region}" if country and region else None, country):
        if key and key.upper() in table:
            return key.upper(), table[key.upper()]
    return None


def limit_kmh(country: str | None, region: str | None, motorway: bool = True) -> float | None:
    """Legal top speed when towing, or None if we don't know of a special limit."""
    hit = limit_entry(country, region)
    if not hit:
        return None
    entry = hit[1]
    return float(entry["kmh"] if motorway or "rural" not in entry else entry["rural"])
