#!/usr/bin/env python3
"""Build drivewell/data/grid_co2.json: greenhouse gases per kWh of electricity, by country and US state.

Inputs (download them yourself; they are read, never executed):
  --owid   owid-energy-data.csv  https://raw.githubusercontent.com/owid/energy-data/e7897aed55b514b8d16e0a3d8f1518789ac3de31/owid-energy-data.csv
  --iso    all.csv               https://raw.githubusercontent.com/lukes/ISO-3166-Countries-with-Regional-Codes/master/all/all.csv
  --egrid  text of EPA's eGRID2023 summary tables (pdftotext -layout summary_tables_rev2.pdf egrid.txt)
           https://www.epa.gov/system/files/documents/2025-06/summary_tables_rev2.pdf
"""

from __future__ import annotations

import argparse
import csv
import json
import re
from pathlib import Path

LB_PER_MWH_TO_G_PER_KWH = 0.45359237
EGRID_YEAR = 2023
OLDEST_YEAR = 2022
# States import and export power, so EPA recommends the rate of the grid region. Used where EPA's region name makes
# the match plain (NPCC New England, WECC California, FRCC [Florida]) and for DC, which generates almost nothing itself.
REGION = {**dict.fromkeys(("CT", "MA", "ME", "NH", "RI", "VT"), ("NEWE", "New England")),
          "CA": ("CAMX", "California"), "FL": ("FRCC", "Florida"), "DC": ("RFCE", "Mid-Atlantic")}


def egrid(text: str) -> tuple[dict[str, float], dict[str, float]]:
    """(states, regions) -> total output CO2e in g/kWh."""
    number = r"([\d,]+\.\d+)"
    # code, name (regions only), then CO2, CH4, N2O, CO2e in lb/MWh
    row = lambda code: re.compile(rf"^[ ]*({code})[ ]+(?:[A-Za-z][^\n]*?[ ]{{2,}})?{number}[ ]+{number}[ ]+{number}[ ]+{number}[ ]", re.M)
    one, three = text.index("1. Subregion Output Emission Rates ("), text.index("3. State Output Emission Rates (")
    pick = lambda part, code: {m[1]: float(m[5].replace(",", "")) * LB_PER_MWH_TO_G_PER_KWH for m in row(code).finditer(part)}
    regions = pick(text[one:text.index("2. Subregion Re", one)], "[A-Z]{4}")
    states = pick(text[three:text.index("4. State Resource Mix (", three)], r"[A-Z]{2}|U\.S\.")
    return states, regions


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    for name in ("owid", "iso", "egrid"):
        p.add_argument(f"--{name}", type=Path, required=True)
    p.add_argument("--out", type=Path, default=Path(__file__).resolve().parent.parent / "drivewell" / "data" / "grid_co2.json")
    args = p.parse_args()

    two = {r["alpha-3"]: r["alpha-2"] for r in csv.DictReader(args.iso.open(encoding="utf-8"))}
    countries, us, world = {}, {}, None
    for r in csv.DictReader(args.owid.open(encoding="utf-8")):
        if not r["carbon_intensity_elec"]:
            continue
        year, g = int(r["year"]), round(float(r["carbon_intensity_elec"]), 1)
        if r["country"] == "World":
            world = [g, year]
        if r["iso_code"] == "USA":
            us[year] = g
        if r["iso_code"] in two and year >= OLDEST_YEAR:
            countries[two[r["iso_code"]]] = [g, year]   # rows run by year, so the latest stays

    states, regions = egrid(args.egrid.read_text())
    if len(states) != 53 or not set(code for code, _ in REGION.values()) <= set(regions):   # 50 + DC + PR + U.S.
        raise SystemExit(f"unexpected eGRID tables: {len(states)} states, {len(regions)} regions")
    # eGRID counts power-plant emissions only; the country figures are life-cycle. The gap between the two for the
    # whole US in the same year (building plants, mining and moving fuel) is added to every state.
    upstream = us[EGRID_YEAR] - states.pop("U.S.")
    if not 10 < upstream < 90 or not all(10 < g < 1000 for g in [*states.values(), *regions.values()]):
        raise SystemExit(f"implausible rates (upstream {upstream:.1f} g/kWh): the tables were probably misread")
    table = {}
    for state, plant in sorted(states.items()):
        code, label = REGION.get(state, (None, None))
        table[state] = [round((regions[code] if code else plant) + upstream, 1), label]
    out = {"_about": "g CO2e per kWh generated, life-cycle. Built by scripts/build_grid_co2.py. US states: [value, grid region "
                     "used instead of the state, or null]. Canadian provinces (ECCC NIR): [g CO2e/kWh delivered, province name].",
           "egrid_year": EGRID_YEAR, "us_upstream": round(upstream, 1), "world": world,
           "countries": dict(sorted(countries.items())), "us_states": table}
    if args.out.exists():
        prev = json.loads(args.out.read_text())
        if "ca_provinces" in prev:
            out["ca_nir_year"] = prev.get("ca_nir_year", 2024)
            out["ca_provinces"] = prev["ca_provinces"]
    args.out.write_text(json.dumps(out, indent=1) + "\n")
    print(f"{len(countries)} countries, {len(table)} US states, upstream {upstream:.1f} g/kWh -> {args.out}")


if __name__ == "__main__":
    main()
