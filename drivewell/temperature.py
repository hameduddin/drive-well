"""Outside temperature and engine warm-up: why cold days and short trips use more fuel.

Combustion cars (ref emep-cold-start): a cold engine burns extra fuel until it warms up, so the cost is per start,
not per mile. The EMEP/EEA (COPERT) method gives the share of a trip driven cold (beta) and how much more fuel
a cold engine uses, both by temperature. We express the extra as "warm city km": beta x trip km x (ratio - 1).
  - Its trip-length range is 8-15 km. beta x length peaks near 12.7 km; longer trips keep that value, because an
    engine only warms up once. Shorter ones extrapolate, and it was made for fleet averages, so they are rough.
  - EPA ratings already include some cold starts (ref epa-5-cycle): 0.33 per 4.1 city miles and per 60 highway
    miles, 76% at 75 F and 24% at 20 F. That allowance is taken out before this trip's own starts are added.
Hybrids and electric cars (ref aaa-2026-temperature): tested city and highway losses at 20 F and 95 F against 75 F
with climate control at 72 F, interpolated linearly. Hybrids also get warm-day engine starts; electric cars don't.
"""

from __future__ import annotations

from dataclasses import replace

from .units import KM_PER_MI

DEFAULT_C = 20.0                 # assumed when no temperature is given
EMEP_RANGE_C = (-10.0, 30.0)
EMEP_MIN_KM = 8.0
F = lambda f: (f - 32) / 1.8
NEUTRAL_C = F(75)
# change in MPG/MPGe vs 75 F: (city, highway)
AAA = {"electric": {20: (-0.425, -0.254), 95: (-0.140, -0.054)},
       "hybrid": {20: (-0.326, -0.052), 95: (-0.168, -0.053)}}
# Range fell more than efficiency in the cold (combined: -39.0% against -35.6% at 20 F), so a cold battery also gives
# less charge. In the heat it didn't (-8.5% against -10.4% at 95 F).
COLD_BATTERY_SHARE = (1 - 0.390) / (1 - 0.356)
STARTS_PER_MILE_CITY, STARTS_PER_MILE_HIGHWAY = 0.33 / 4.1, 0.33 / 60


def running_factors(kind: str, temp_c: float) -> tuple[float, float]:
    """(city, highway) consumption multipliers for an "electric" or "hybrid" car at this temperature."""
    cold, hot = F(20), F(95)
    t = min(max(temp_c, cold), hot)
    end, share = (20, (NEUTRAL_C - t) / (NEUTRAL_C - cold)) if t < NEUTRAL_C else (95, (t - NEUTRAL_C) / (hot - NEUTRAL_C))
    return tuple(1 + share * (1 / (1 + loss) - 1) for loss in AAA[kind][end])


def battery_share(temp_c: float) -> float:
    """Share of an electric car's normal charge a battery at this temperature delivers (AAA, see above)."""
    cold = F(20)
    return 1 - (1 - COLD_BATTERY_SHARE) * min(max((NEUTRAL_C - temp_c) / (NEUTRAL_C - cold), 0.0), 1.0)


def at_temperature(econ, temp_c: float | None):
    """The vehicle's figures at this temperature with the engine (if any) warm."""
    if econ.kind == "bicycle":
        if temp_c is None or temp_c >= 10.0:
            return econ
        # Cold-weather cycling overhead: bulkier winter kit and thermoregulation below 10 C (up to +15%).
        factor = 1.0 + min(0.15, (10.0 - temp_c) * 0.005)
        return replace(econ, city=econ.city * factor, highway=econ.highway * factor, combined=econ.combined * factor)
    kind = "electric" if econ.kind == "electric" else ("hybrid" if econ.hybrid else None)
    if temp_c is None or kind is None or econ.heavy:
        return econ
    city, highway = running_factors(kind, temp_c)
    return replace(econ, city=econ.city * city, highway=econ.highway * highway,
                   combined=econ.combined * (0.55 * city + 0.45 * highway))


def warmup_km(trip_km: float, temp_c: float, diesel: bool = False) -> float:
    """Extra fuel for one cold start, as km of warm city driving."""
    t = min(max(temp_c, EMEP_RANGE_C[0]), EMEP_RANGE_C[1])
    a, b = 0.6474 - 0.00974 * t, 0.02545 - 0.000385 * t     # beta = a - b x trip length
    km = min(max(trip_km, 0.0), a / (2 * b))
    ratio = (1.34 - 0.008 * t) if diesel else (1.47 - 0.009 * t)
    return (a - b * km) * km * max(ratio - 1, 0.0)


def rating_allowance(diesel: bool = False) -> tuple[float, float]:
    """Warm-up already inside EPA's city and highway ratings, in warm-city-km per km driven."""
    start = 0.76 * warmup_km(1e3, F(75), diesel) + 0.24 * warmup_km(1e3, F(20), diesel)
    return STARTS_PER_MILE_CITY * start / KM_PER_MI, STARTS_PER_MILE_HIGHWAY * start / KM_PER_MI


def has_warmup(econ) -> bool:
    return econ.kind not in ("electric", "bicycle") and not econ.heavy


def start_temp(econ, temp_c: float | None) -> float:
    """Hybrids' temperature losses are already in the AAA figures, so their starts count as warm-day ones."""
    return NEUTRAL_C if econ.hybrid else (DEFAULT_C if temp_c is None else temp_c)
