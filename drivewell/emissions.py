"""Greenhouse gases of a trip.

Two figures, because they answer different questions:
- exhaust: the CO2 that leaves the car (zero for an electric car);
- total: CO2e including producing the fuel or the electricity, the fair way to compare cars on different fuels.

Fuels: UK government conversion factors 2026 (ref desnz-2026), one method for every fuel. Their exhaust CO2 is within 0.4%
(gasoline) and 2.5% (diesel) of EPA's (ref epa-co2-per-gallon).
- Gasoline counts as plain petrol whatever the pump's ethanol share: a blend holds less carbon per litre but takes more
  litres, and fuel-economy ratings are per litre of plain gasoline.
- By convention the CO2 from burning biofuel counts in the exhaust figure but not in the total, as the plants took it up.
Electricity: ref grid-co2 by country, refs egrid-2023 by US state, plus grid losses (ref egrid-losses).
Making the vehicle or its battery isn't included.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from .fuels import Grade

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


@lru_cache(maxsize=1)
def _table() -> dict:
    return json.loads(DATA.read_text())


def countries() -> list[str]:
    """Every country we know something about."""
    return list(_table()["countries"])


def grid(country: str | None, region: str | None = None, own: dict[str, float] | None = None) -> Grid:
    """`own`: your figures in g per kWh at the charger, by "CC-REGION", "CC" or "" for everywhere."""
    t, c = _table(), (country or "").upper()
    for key in (f"{c}-{region}", c, ""):
        if own and key in own:
            return Grid(own[key], "your figure")
    supply = lambda g: g / (1 - GRID_LOSS.get(c, OTHER_GRID_LOSS))
    if c == "US" and region in t["us_states"]:
        g, label = t["us_states"][region]
        return Grid(supply(g), f"{label or region} {'grid' if label else 'power plants'}, {t['egrid_year']}")
    if c in t["countries"]:
        g, year = t["countries"][c]
        return Grid(supply(g), f"{c} average, {year}")
    g, year = t["world"]
    return Grid(supply(g), f"world average, {year}", known=False)


def fuel_factors(kind: str, grade: Grade | None = None) -> tuple[float, float]:
    """(exhaust CO2, total CO2e) in kg per litre."""
    if grade and kind == "diesel" and grade.biodiesel == "paraffinic":
        kind = "hvo"
    if grade and kind == "e85" and (grade.ethanol or "").startswith("E100"):
        kind = "e100"
    return FUELS[kind]
