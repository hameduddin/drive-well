#!/usr/bin/env python3
"""Build drivewell/data/ev_charging.json: how fast each electric car charges, and the typical charging curve.

    python3 scripts/build_ev_charging.py --new open-ev-data-v1.24.0.json --old ev-data.json

--new  github.com/open-ev-data/open-ev-data-dataset, release v1.24.0 (CDLA-Permissive-2.0): peak fast-charging power
--old  github.com/OpenChargingCloud/open-ev-data, data/ev-data.json (MIT): older cars, and measured charging curves
"""

from __future__ import annotations

import argparse
import json
import re
import statistics
from pathlib import Path

OUT = Path(__file__).resolve().parent.parent / "drivewell" / "data" / "ev_charging.json"


def norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", str(text or "").lower())


def at(curve: list[tuple[float, float]], soc: float) -> float:
    for (a, x), (b, y) in zip(curve, curve[1:]):
        if a <= soc <= b:
            return x + (y - x) * (soc - a) / (b - a) if b > a else y
    return curve[-1][1]


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--new", required=True)
    p.add_argument("--old", required=True)
    a = p.parse_args()
    rows, curves = set(), []
    for v in json.loads(Path(a.new).read_text())["vehicles"]:
        kw = ((v.get("charging") or {}).get("dc") or {}).get("max_power_kw")
        if v.get("vehicle_type") != "passenger_car" and kw is None or not kw:
            continue
        trim = " ".join(x for x in ((v.get("trim") or {}).get("name"), (v.get("variant") or {}).get("name")) if x and x != "Base")
        rows.add((v["make"]["name"], v["model"]["name"], int(v["year"]), trim, round(v["battery"].get("pack_capacity_kwh_net") or
                  v["battery"].get("pack_capacity_kwh_gross") or 0, 1), round(float(kw))))
    for v in json.loads(Path(a.old).read_text())["data"]:
        dc = v.get("dc_charger")
        if not dc:
            continue
        rows.add((v["brand"], v["model"], int(v.get("release_year") or 0), v.get("variant") or "", v.get("usable_battery_size") or 0,
                  round(float(dc["max_power"]))))
        if not dc.get("is_default_charging_curve", True):
            pts = sorted((float(q["percentage"]), float(q["power"]) / dc["max_power"]) for q in dc["charging_curve"])
            curves.append(pts)
    if len(rows) < 500 or len(curves) < 20:
        raise SystemExit("the inputs look wrong: too few cars or curves")
    curve = [[s, round(statistics.median(at(c, s) for c in curves), 3)] for s in range(0, 101, 10)]
    makes: dict[str, list] = {}
    for make, *rest in sorted(rows):
        makes.setdefault(norm(make), []).append(rest)
    modern = [r[-1] for r in rows if r[2] >= 2020]
    OUT.write_text(json.dumps({"curve": curve, "curves": len(curves), "typical_kw": statistics.median(modern), "makes": makes},
                              ensure_ascii=False, separators=(",", ":")))
    print(f"{OUT.name}: {len(rows)} cars, curve from {len(curves)} measured, typical {statistics.median(modern)} kW, {OUT.stat().st_size / 1e3:.0f} kB")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
