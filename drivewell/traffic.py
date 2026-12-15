"""Traffic: a level the user picks, or a typical level by time of day (built-in curve)."""

from __future__ import annotations

from datetime import datetime

LEVELS = ("none", "light", "moderate", "heavy")
# Share of free-flow speed kept, as (urban streets, urban motorways). Rural roads are not slowed.
SPEED_SHARE = {"none": (1.0, 1.0), "light": (0.85, 0.97), "moderate": (0.6, 0.8), "heavy": (0.35, 0.55)}

# A generic urban congestion profile by hour (0-23). Rough: it marks the usual peaks, not a specific city.
_N, _L, _M, _H = LEVELS
WEEKDAY = [_N] * 6 + [_L, _H, _H, _M] + [_L] * 5 + [_M, _H, _H, _H, _M, _L, _L, _N, _N]
WEEKEND = [_N] * 9 + [_L, _L] + [_M] * 7 + [_L, _L, _L, _N, _N, _N]
assert len(WEEKDAY) == len(WEEKEND) == 24


def level_at(when: datetime) -> str:
    return (WEEKEND if when.weekday() >= 5 else WEEKDAY)[when.hour]


def speed_share(level: str, urban: bool, motorway: bool) -> float:
    if not urban:
        return 1.0
    urban_share, motorway_share = SPEED_SHARE[level]
    return motorway_share if motorway else urban_share
