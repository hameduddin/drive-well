"""How long fast charging takes (ref open-ev-data).

Power at each moment is the lower of the charger's and the car's, and the car's falls as the battery fills: the shape
is the median of 45 measured charging curves. Cold batteries charge slower than this; that isn't modelled."""

from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path

DATA = Path(__file__).with_name("data") / "ev_charging.json"
FAST_KW = 50.0          # from here on we call a charger fast
TYPICAL_FAST_KW = 150.0  # a fast charger whose power isn't known; assumption
SLOW_KW = 11.0          # a charger marked as slow whose power isn't known; assumption
STOP_MINUTES = 5.0      # leaving the road, plugging in, paying; assumption
DEFAULT_LIMIT = 0.8     # charging slows a lot above this (see the curve), so suggested stops end here when they can


@lru_cache(maxsize=1)
def _data() -> dict:
    return json.loads(DATA.read_text())


def _words(text: str) -> set[str]:
    return {w for w in re.split(r"[^a-z0-9]+", text.lower()) if w} - {"electric", "ev", "awd", "rwd", "fwd"}


def peak_kw(year: int, make: str, model: str, battery_kwh: float | None = None) -> float | None:
    """This car's highest fast-charging power, or None when it isn't in the data."""
    rows = _data()["makes"].get(re.sub(r"[^a-z0-9]", "", make.lower()), [])
    squash = lambda t: re.sub(r"[^a-z0-9]", "", t.lower())
    name, words = squash(model), _words(model)
    fits = [r for r in rows if _words(r[0]) and (squash(" ".join(sorted(_words(r[0])))) in name or _words(r[0]) <= words
                                                or squash(r[0]) in name)]
    if not fits:
        return None
    longest = max(len(squash(r[0])) for r in fits)
    fits = [r for r in fits if len(squash(r[0])) == longest]

    def score(r):  # trim words in common, then a similar battery, then the nearest year
        size = abs(r[3] - battery_kwh * 0.87) / battery_kwh if battery_kwh and r[3] else 0.2   # rated kWh include charging losses
        return (-len(_words(r[2]) & words), round(size, 1), abs((r[1] or year) - year))
    return float(min(fits, key=score)[4])


def typical_kw() -> float:
    return float(_data()["typical_kw"])


def share_at(level: float) -> float:
    """Charging power at this battery level, as a share of the car's peak."""
    curve, pct = _data()["curve"], min(max(level, 0.0), 1.0) * 100
    for (a, x), (b, y) in zip(curve, curve[1:]):
        if pct <= b:
            return x + (y - x) * (pct - a) / (b - a)
    return curve[-1][1]


def minutes(start_kwh: float, end_kwh: float, battery_kwh: float, car_kw: float, charger_kw: float | None = None) -> float:
    """Minutes on the plug between two battery levels."""
    if end_kwh <= start_kwh:
        return 0.0
    top = charger_kw or TYPICAL_FAST_KW
    steps = 40
    de = (end_kwh - start_kwh) / steps
    # AC onboard charging (<= 22 kW, e.g. electric scooters/motorcycles or Level 2) holds nearly flat power until ~90% SoC
    if car_kw <= 22.0 or top <= 22.0:
        def ac_share(soc: float) -> float:
            return 1.0 if soc <= 0.90 else max(0.35, 1.0 - (soc - 0.90) * 6.5)
        return sum(de / min(top, car_kw * ac_share((start_kwh + (i + 0.5) * de) / battery_kwh)) for i in range(steps)) * 60
    return sum(de / min(top, car_kw * share_at((start_kwh + (i + 0.5) * de) / battery_kwh)) for i in range(steps)) * 60
