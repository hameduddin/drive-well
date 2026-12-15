"""Fuel grades by country, described so they compare across jurisdictions (octane, ethanol, biodiesel)."""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

DATA = Path(__file__).with_name("data") / "fuel_grades.json"
KINDS = ("gasoline", "diesel", "lpg", "cng", "e85", "electricity", "carbs")


def aki_to_ron(aki: float) -> float:
    """US/Canada pump octane (AKI = (RON+MON)/2) to RON. RON is typically 4-5 above AKI; we use +4.5."""
    return aki + 4.5


@dataclass(frozen=True)
class Grade:
    id: str
    country: str
    name: str
    kind: str
    ron: float | None = None
    aki: float | None = None
    ethanol: str | None = None
    biodiesel: str | None = None
    standard: str | None = None
    note: str | None = None

    @property
    def octane_ron(self) -> float | None:
        if self.ron:
            return float(self.ron)
        return aki_to_ron(self.aki) if self.aki else None

    def describe(self) -> str:
        bits = []
        if self.aki and not self.ron:
            bits.append(f"{self.aki:g} AKI ≈ {aki_to_ron(self.aki):g} RON")
        elif self.aki:
            bits.append(f"{self.aki:g} AKI / {self.ron:g} RON")
        elif self.ron:
            bits.append(f"{self.ron:g} RON")
        bits += [b for b in (self.ethanol, self.biodiesel, self.standard) if b]
        return f"{self.name} ({', '.join(bits)})" if bits else self.name


@dataclass(frozen=True)
class Requirement:
    """What a vehicle needs: a fuel kind and, for gasoline, a minimum RON."""
    kind: str
    min_ron: float | None = None
    label: str = ""

    def accepts(self, grade: Grade) -> bool:
        if grade.kind != self.kind:
            return False
        return self.min_ron is None or (grade.octane_ron or 0) >= self.min_ron

    def describe(self) -> str:
        if self.kind == "gasoline":
            if self.label == "regular":
                return "regular gasoline"
            if self.label == "midgrade":
                return "midgrade gasoline (89 AKI / 93 RON)"
            if self.label == "premium":
                return "premium gasoline (91 AKI / 95 RON)"
            if self.min_ron:
                return f"gasoline, {self.min_ron:g}+ RON" + (f" ({self.label})" if self.label else "")
        return self.label or self.kind


# Minimum RON we accept for each requirement. "Regular" is set at 89 so the base grades sold in
# Japan (89+ RON) and elsewhere count; US regular is 87 AKI ≈ 91.5 RON.
REQUIREMENTS = {
    "regular": Requirement("gasoline", 89, "regular"),
    "midgrade": Requirement("gasoline", 93, "midgrade"),
    "premium": Requirement("gasoline", 95, "premium"),
    "diesel": Requirement("diesel", label="diesel"),
    "lpg": Requirement("lpg", label="LPG / autogas"),
    "cng": Requirement("cng", label="CNG"),
    "e85": Requirement("e85", label="E85"),
    "electricity": Requirement("electricity", label="electricity"),
    "carbs": Requirement("carbs", label="cyclist carbs (food calories)"),
}
FUEL_CHOICES = tuple(REQUIREMENTS)

EPA_FUEL = {  # EPA fuelType1 -> requirement name
    "Regular Gasoline": "regular", "Midgrade Gasoline": "midgrade", "Premium Gasoline": "premium",
    "Diesel": "diesel", "Electricity": "electricity", "Natural Gas": "cng", "E85": "e85",
}


def requirement(name: str) -> Requirement:
    try:
        return REQUIREMENTS[name]
    except KeyError:
        raise ValueError(f"unknown fuel '{name}'; choose from {', '.join(FUEL_CHOICES)}") from None


@lru_cache(maxsize=1)
def _table() -> dict[str, list[Grade]]:
    raw = json.loads(DATA.read_text())
    out: dict[str, list[Grade]] = {}
    for country, rows in raw.get("countries", {}).items():
        out[country.upper()] = [Grade(country=country.upper(), **{k: v for k, v in r.items() if k != "source"})
                                for r in rows]
    return out


def grades(country: str | None) -> list[Grade]:
    return list(_table().get((country or "").upper(), []))


def by_id(grade_id: str) -> Grade | None:
    for rows in _table().values():
        for g in rows:
            if g.id == grade_id:
                return g
    return None


def named(country: str | None, req: Requirement, preferred: str | None) -> Grade | None:
    """The grade this country sells among those asked for: ids or local names, separated by commas ("DE-plus, FR-sp98")."""
    wanted = [p.strip().lower() for p in (preferred or "").split(",") if p.strip()]
    return next((g for p in wanted for g in grades(country) if g.kind == req.kind and p in (g.id.lower(), g.name.lower())), None)


def unknown_names(preferred: str | None) -> list[str]:
    known = {t for rows in _table().values() for g in rows for t in (g.id.lower(), g.name.lower())}
    return [p.strip() for p in (preferred or "").split(",") if p.strip() and p.strip().lower() not in known]


def pick(country: str | None, req: Requirement, preferred: str | None = None) -> Grade | None:
    """The grade to buy: the one named (id or local name), else the lowest-octane grade that meets `req`."""
    options = grades(country)
    chosen = named(country, req, preferred)
    if chosen:
        return chosen
    fits = [g for g in options if req.accepts(g)]
    if fits:
        return min(fits, key=lambda g: g.octane_ron or 0)
    same = [g for g in options if g.kind == req.kind]  # nothing meets it: the best there is (caller warns)
    return max(same, key=lambda g: g.octane_ron or 0) if same else None


# ---- in plain words, for someone who doesn't know this country's names

def _whole(x: float) -> int:
    return math.floor(x + 0.5)


def octane_text(g: Grade) -> str:
    """Both scales: most of the world posts RON, the US and Canada (and Mexico) post AKI, which is 4-5 lower."""
    if g.aki and g.ron:
        return f"{g.aki:g} AKI = {g.ron:g} RON"
    if g.aki:
        return f"{g.aki:g} AKI, about {_whole(aki_to_ron(g.aki))} RON"
    if g.ron:
        return f"{g.ron:g} RON, about {_whole(g.ron - 4.5)} AKI"
    return ""


def blend_text(g: Grade) -> str:
    """'E10' -> 'E10: up to 10% ethanol'."""
    code = g.ethanol or g.biodiesel
    if not code:
        return ""
    what = "ethanol" if g.ethanol else "biodiesel"
    if code == "paraffinic":
        return "paraffinic (renewable or synthetic) diesel"
    numbers = [float(x) for x in re.findall(r"\d+(?:\.\d+)?", code)]
    if not numbers:
        return code
    if max(numbers) == 0:
        return f"no {what}"
    low = f"{numbers[0]:g} to " if len(numbers) > 1 and numbers[0] else "up to "
    return f"{code.removeprefix('up to ')}: {low}{numbers[-1]:g}% {what}"


def need_text(req: Requirement) -> str:
    if req.kind == "gasoline" and req.min_ron:
        aki, ron = {"regular": (87, 91), "midgrade": (89, 93), "premium": (91, 95)}.get(req.label, (_whole(req.min_ron - 4.5), req.min_ron))
        return (f"{req.label} gasoline: {aki} AKI, the octane number on US and Canadian pumps, which is about {ron:g} RON, the number on most other pumps"
                + (f" (ordinary grades from {req.min_ron:g} RON are accepted too)" if req.min_ron < ron else ""))
    return req.label or req.kind


def fit(g: Grade, req: Requirement) -> tuple[bool, str]:
    if not req.accepts(g):
        return False, f"too low: your car needs {req.min_ron:g} RON" if g.kind == req.kind else "wrong fuel"
    if g.kind == "diesel" and g.biodiesel and (g.biodiesel == "paraffinic" or max(map(float, re.findall(r"\d+", g.biodiesel) or [0])) > 7):
        return True, "only if your car's manual allows it"
    if g.ethanol and g.kind == "gasoline" and max(map(float, re.findall(r"\d+", g.ethanol) or [0])) > 10:
        return True, "only if your car's manual allows it"
    if req.label == "regular" and g.octane_ron and g.octane_ron < 91:
        return True, "the ordinary grade, a little below US regular: check your car's manual"
    spare = (g.octane_ron or 0) - max(req.min_ron, 91) if req.min_ron else 0
    return True, "fine, but more octane than your car needs" if spare >= 3 else "meets your car's needs"


def like(g: Grade, home: str | None) -> str | None:
    """How this grade compares with the ones sold at home."""
    if not home or home.upper() == g.country:
        return None
    same = [x for x in grades(home) if x.kind == g.kind and not (x.ethanol or "").startswith("E15")]
    if not same:
        return None
    if g.octane_ron is None:
        return f"like {same[0].name} in {home.upper()}"
    near = min(same, key=lambda x: abs((x.octane_ron or 0) - g.octane_ron))
    gap = g.octane_ron - (near.octane_ron or 0)
    label = f"{near.name} in {home.upper()}"
    return f"like {label}" if abs(gap) <= 1.5 else f"{'higher' if gap > 0 else 'lower'} octane than {label}"


def compare(country: str, req: Requirement, home: str | None = None, chosen: str | None = None) -> list[dict]:
    """Every grade of the right kind sold here, explained."""
    out = []
    for g in sorted((g for g in grades(country) if g.kind == req.kind), key=lambda g: g.octane_ron or 0):
        ok, why = fit(g, req)
        out.append({"id": g.id, "name": g.name, "octane": octane_text(g), "blend": blend_text(g), "fits": ok, "advice": why,
                    "like": like(g, home), "note": g.note, "standard": g.standard, "chosen": g.id == chosen})
    return out
