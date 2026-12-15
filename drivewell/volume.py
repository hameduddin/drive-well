"""Fuel amounts: litres, US/imperial gallons, kWh, or shares of the tank, with handy presets."""

from __future__ import annotations

import re
from dataclasses import dataclass
from fractions import Fraction

from .units import L_PER_GAL, uncomma

L_PER_IMP_GAL = 4.54609
PRESETS = {"full": 1.0, "7/8": 7 / 8, "3/4": 0.75, "5/8": 5 / 8, "1/2": 0.5, "half": 0.5, "3/8": 3 / 8,
           "1/4": 0.25, "quarter": 0.25, "1/8": 1 / 8, "reserve": 1 / 8, "empty": 0.0}
UNITS = {"l": 1.0, "litre": 1.0, "litres": 1.0, "liter": 1.0, "liters": 1.0,
         "gal": L_PER_GAL, "gallon": L_PER_GAL, "gallons": L_PER_GAL, "usgal": L_PER_GAL,
         "impgal": L_PER_IMP_GAL, "imperialgal": L_PER_IMP_GAL, "ukgal": L_PER_IMP_GAL,
         "kwh": 1.0,  # for EVs the "tank" is the battery, counted in kWh
         "kcal": 1.0, "cal": 1.0}  # for bicycles the "tank" is usable glycogen, counted in kcal
_NUM = r"(\d+(?:\.\d+)?|\d+/\d+)"


@dataclass(frozen=True)
class Amount:
    """An amount of fuel: either absolute (litres or kWh) or a share of the tank."""
    litres: float | None = None
    share: float | None = None
    to_level: bool = False  # "to 3/4" fills up TO that level instead of adding it
    text: str = ""

    def resolve(self, tank: float) -> float:
        return self.litres if self.litres is not None else (self.share or 0.0) * tank

    def describe(self) -> str:
        return self.text


def parse(text: str) -> Amount:
    """'full', '3/4', '1/2 tank', 'to 3/4', '50%', '40L', '10 gal', '8 impgal', '30 kWh'."""
    raw = text.strip()
    t = uncomma(raw.lower())
    if re.search(r"/\s*0+(\D|$)", t):
        raise ValueError(f"can't read the fuel amount '{raw}'")
    to_level = False
    if t.startswith("to "):
        to_level, t = True, t[3:].strip()
    t = re.sub(r"\s*(of\s+)?(the\s+)?tank$", "", t).strip()
    if t in PRESETS:
        return Amount(share=PRESETS[t], to_level=to_level or t == "full", text=raw)
    m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*%", t)
    if m:
        share = float(m[1]) / 100
        if not 0 <= share <= 1:
            raise ValueError(f"'{raw}': a percentage of the tank must be between 0% and 100%")
        return Amount(share=share, to_level=to_level, text=raw)
    m = re.fullmatch(r"(\d+/\d+)", t)
    if m:
        share = float(Fraction(m[1]))
        if not 0 <= share <= 1:
            raise ValueError(f"'{raw}': a share of the tank must be between 0 and 1")
        return Amount(share=share, to_level=to_level, text=raw)
    m = re.fullmatch(_NUM + r"\s*([a-z. ]+)", t)
    if m:
        unit = m[2].replace(" ", "").replace(".", "")
        unit = {"imperialgallons": "impgal", "imperialgallon": "impgal", "impgallons": "impgal",
                "usgallons": "gal", "usgallon": "gal"}.get(unit, unit)
        if unit in UNITS:
            return Amount(litres=float(Fraction(m[1])) * UNITS[unit], to_level=to_level, text=raw)
    raise ValueError(f"can't read the fuel amount '{raw}' (try full, 3/4, 50%, 40L, 10gal, 8impgal)")
