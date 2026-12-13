#!/usr/bin/env python3
"""Build drivewell/data/epa_vehicles.csv.gz, the copy of EPA's ratings used when fueleconomy.gov is unreachable.

    python3 scripts/build_epa_snapshot.py               # downloads the pinned copies
    python3 scripts/build_epa_snapshot.py --files DIR   # uses files already downloaded (same file names)

Inputs are public copies of EPA data (US government data):
  FULL    1984 on: every EPA column, records to January 2025
  NEWER   1984 on: combined ratings only, records to September 2026 (adds most 2025-2027 models)
  OLD     1978-1983: EPA's original guide files (49-state list). They hold unadjusted lab results, so they are
          converted to today's rating method with EPA's own formula (40 CFR 600.210-08). The build first checks
          that the formula reproduces EPA's published 1984 ratings from their lab results.
The build stops if the copies disagree on what a shared record is, or on more than a handful of ratings.
Where NEWER has a revised combined rating it wins. City/highway figures FULL doesn't have are estimated
from the combined one, using the same model's earlier years if possible, else the typical ratio for its type.
"""

from __future__ import annotations

import csv
import gzip
import io
import statistics
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from drivewell import http  # noqa: E402

_fetched: dict[str, bytes] = {}

FULL_URL = ("https://raw.githubusercontent.com/jhernandez4/vehicles_dataset/"
            "67cd8c9c87b24272805cf44af7e124d32186f6ad/vehicles.csv")
NEWER_URL = ("https://raw.githubusercontent.com/jrsheppard/streamlit-vehicle-tco/"
             "b0b73b07c48bd6329abf733c1cdb939ff925c408/data/epa_vehicles.csv")
OLD_URL = ("https://raw.githubusercontent.com/hadley/data-fuel-economy/"
           "7464a2defe7dd3ae84957385fa6e4f962b54207b/1978-1983/{}")
OUT = Path(__file__).resolve().parent.parent / "drivewell" / "data" / "epa_vehicles.csv.gz"
FIELDS = ["id", "year", "make", "model", "trany", "drive", "cylinders", "displ", "engine", "fuelType1", "atvType", "VClass",
          "city", "highway", "combined", "range", "split", "as_of",
          "ev_city", "ev_highway", "ev_combined", "ev_range"]   # plug-in hybrids on battery: kWh/100 mi and miles
MAX_REVISED = 100

# Columns of the 1978-1983 ??FG.DAT files (widths and names from the same repository's clean.r and colnames78-83.csv)
OLD_COLUMNS = list(zip(
    "sc low high both eng carline f1 cls est_city est_hwy est_comb fcost displ trans f2 od cyl f3 ftype tr1 cat city hwy "
    "comb optdispl sales fl f4 salesc f5 name f6 d1 d2".split(),
    [1, 1, 1, 2, 5, 5, 3, 2, 3, 3, 3, 6, 4, 2, 1, 1, 2, 2, 2, 1, 1, 8, 8, 8, 8, 6, 2, 3, 6, 15, 28, 4, 10, 10]))
OLD_CLASSES = {
    1: "Two Seaters", 2: "Minicompact Cars", 3: "Subcompact Cars", 4: "Compact Cars", 5: "Midsize Cars", 6: "Large Cars",
    7: "Small Station Wagons", 8: "Midsize Station Wagons", 9: "Large Station Wagons", 10: "Small Pickup Trucks 2WD",
    11: "Small Pickup Trucks 4WD", 12: "Standard Pickup Trucks 2WD", 13: "Standard Pickup Trucks 4WD", 14: "Vans, Cargo",
    15: "Vans, Passenger"}
OLD_MAKES = {"AMC": "AMC", "BMW": "BMW", "GMC": "GMC", "MG": "MG", "TVR": "TVR"}


def adjusted_city(lab: float) -> float:
    return 1 / (0.003259 + 1.1805 / lab)


def adjusted_highway(lab: float) -> float:
    return 1 / (0.001376 + 1.3466 / lab)


def tidy(name: str) -> str:
    """'GRAND PRIX' -> 'Grand Prix'; codes such as '240D' or 'CJ-5' stay as they are."""
    def word(w: str) -> str:
        return w if any(c.isdigit() for c in w) or (len(w) <= 3 and w not in ("EL", "VAN", "LE", "DE", "CAR")) else w.capitalize()
    return " ".join("/".join(word(p) for p in w.split("/")) for w in name.split())


def old_rows(known_makes: dict[str, str]) -> list[list]:
    codes = {}
    for r in csv.reader(fetch(OLD_URL.format("mfgcodes.csv")).splitlines()):
        if len(r) == 4 and r[3].strip().isdigit():
            codes[int(r[3])] = r[2].strip()
    rows = []
    for year in range(1978, 1984):
        serial = 0
        for line in fetch(OLD_URL.format(f"{year % 100}FG.DAT"), "latin-1").splitlines():
            line, pos, r = line.rstrip("\x1a "), 0, {}
            for name, width in OLD_COLUMNS:
                r[name] = line[pos:pos + width].strip()
                pos += width
            if not r["city"]:
                continue
            serial += 1
            if r["high"] == "1" and r["low"] != "1" and r["both"] != "1":
                continue  # sold for high altitude only
            make = codes.get(int(r["carline"]) // 100, "")
            if not make:
                continue
            make = OLD_MAKES.get(make) or known_makes.get(make.lower()) or make.title()
            lab_city, lab_hwy = float(r["city"]), float(r["hwy"])
            c, h = adjusted_city(lab_city), adjusted_highway(lab_hwy)
            gears = {"M": "Manual", "A": "Automatic", "L": "Automatic (lockup)", "S": "Semi-automatic",
                     "C": "Manual (creeper gear)", "D": "Automatic"}.get(r["tr1"], r["tr1"])
            if r["trans"][-1:].isdigit():
                gears += f" {r['trans'][-1]}-spd"
            detail = " ".join(d.strip("()") for d in (r["d1"], r["d2"]) if d)
            rows.append([f"{year}{serial:04d}", str(year), make, tidy(r["name"]), gears, "", r["cyl"],
                         f"{float(r['displ']) * 0.0163871:.1f}", detail, "Diesel" if r["fl"] == "9" else "Regular Gasoline",
                         "Diesel" if r["fl"] == "9" else "", OLD_CLASSES.get(int(r["cls"] or 0), "Special Purpose Vehicles"),
                         round(c), round(h), round(1 / (0.55 / c + 0.45 / h)), 0, "rated", ""])
    return rows


def fetch(url: str, encoding: str = "utf-8-sig") -> str:
    if url not in _fetched and "--files" in sys.argv:
        _fetched[url] = (Path(sys.argv[sys.argv.index("--files") + 1]) / url.rsplit("/", 1)[1]).read_bytes()
    if url not in _fetched:
        _fetched[url] = http.get_bytes(url, timeout=180)  # retries downloads that get cut short
    return _fetched[url].decode(encoding)


def load(url: str) -> list[dict]:
    return list(csv.DictReader(io.StringIO(fetch(url), newline="")))


def num(x) -> float:
    try:
        return float(x or 0)
    except ValueError:
        return 0.0


def day(stamp: str) -> str:
    p = stamp.split()  # "Thu Aug 21 00:00:00 EDT 2025"
    return time.strftime("%Y-%m-%d", time.strptime(" ".join((p[1], p[2], p[5])), "%b %d %Y"))


def kind(atv: str) -> str:
    return atv if atv in ("Hybrid", "Plug-in Hybrid", "EV") else "combustion"


def main() -> int:
    full = {r["id"]: r for r in load(FULL_URL)}
    newer = {r["source_vehicle_id"]: r for r in load(NEWER_URL)}
    full_date = max(day(r["modifiedOn"]) for r in full.values())
    newer_date = max(day(r["source_modified_on"]) for r in newer.values())

    same = {"year": "year", "make": "make", "model": "model", "trany": "transmission", "fuelType1": "fuel_type1",
            "atvType": "atv_type", "VClass": "epa_vclass"}
    shared = full.keys() & newer.keys()
    clash = [i for i in shared for a, b in same.items() if full[i][a].strip() != newer[i][b].strip()]
    if clash:
        print(f"the copies describe {len(clash)} shared records differently, e.g. id {clash[0]}; not building", file=sys.stderr)
        return 1

    lab = [r for r in full.values() if r["year"] == "1984" and num(r["UCity"]) and num(r["UHighway"])]
    wrong = [r["id"] for r in lab if (round(adjusted_city(num(r["UCity"]))), round(adjusted_highway(num(r["UHighway"]))))
             != (int(r["city08"]), int(r["highway08"]))]
    if wrong or not lab:
        print(f"the lab-to-label formula misses {len(wrong)} of {len(lab)} 1984 ratings; not building", file=sys.stderr)
        return 1

    rows, ratios, revised = [], defaultdict(list), 0
    for i, r in full.items():
        ev = r["atvType"] == "EV"
        city, hwy, comb = ((num(r["cityE"]), num(r["highwayE"]), num(r["combE"])) if ev
                           else (num(r["city08"]), num(r["highway08"]), num(r["comb08"])))
        split, as_of = "rated", full_date
        n = newer.get(i)
        new = num(n["epa_kwh_per_100mi"] if ev else n["epa_comb_mpg"]) if n else 0
        unrounded = num(r["combE"] if ev else r["comb08U"])
        if new and comb and abs(new - comb) > 0.51 and abs(new - unrounded) > 0.01:
            revised += 1
            city, hwy, comb, split, as_of = 0, 0, round(new, 0 if not ev else 4), "", newer_date
        rows.append([i, r["year"], r["make"], r["model"], r["trany"], r["drive"], r["cylinders"], r["displ"],
                     "Turbo" if r["tCharger"] else "", r["fuelType1"], r["atvType"], r["VClass"], city, hwy, comb,
                     num(r["range"]), split, as_of])
        if split and city and hwy and comb and int(r["year"]) >= 2017:
            ratio = (city / comb, hwy / comb)
            ratios[kind(r["atvType"])].append(ratio)
            ratios[(r["make"], r["model"], r["fuelType1"])].append(ratio)
    if revised > MAX_REVISED:
        print(f"{revised} combined ratings differ between the copies; not building", file=sys.stderr)
        return 1
    for i in newer.keys() - full.keys():
        r = newer[i]
        ev = r["atv_type"] == "EV"
        comb = round(num(r["epa_kwh_per_100mi"]), 4) if ev else round(num(r["epa_comb_mpg"]))
        rows.append([i, r["year"], r["make"], r["model"], r["transmission"], r["drive"], "", "", "", r["fuel_type1"],
                     r["atv_type"], r["epa_vclass"], 0, 0, comb, num(r["epa_electric_range_mi"]) if ev else 0, "", newer_date])

    by_id = {row[0]: row for row in rows}
    plug_ins = 0
    for i, row in by_id.items():
        if row[10] != "Plug-in Hybrid":
            continue
        f, n = full.get(i), newer.get(i)
        kwh = num(f["combE"]) if f else num(n["epa_kwh_per_100mi"])
        miles = num(f["rangeA"]) if f else num(n["epa_electric_range_mi"])
        if kwh and miles:
            plug_ins += 1
            row += [f"{x:g}" if x else "" for x in (num(f["cityE"]) if f else 0, num(f["highwayE"]) if f else 0, kwh, miles)]
    splits = Counter()
    for row in rows:
        if not row[16]:
            hist = ratios.get((row[2], row[3], row[9]))
            row[16] = "model" if hist else "type"
            pool = hist or ratios[kind(row[10])]
            digits = 4 if row[10] == "EV" else 1
            row[12] = round(row[14] * statistics.median(x[0] for x in pool), digits)
            row[13] = round(row[14] * statistics.median(x[1] for x in pool), digits)
        splits[row[16]] += 1
        row[12:16] = [f"{x:g}" if x else "" for x in row[12:16]]
    old = old_rows({r["make"].lower(): r["make"] for r in full.values()})
    rows += old
    rows.sort(key=lambda r: (-int(r[1]), r[2], r[3], int(r[0])))

    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(FIELDS)
    w.writerows(row + [""] * (len(FIELDS) - len(row)) for row in rows)
    with open(OUT, "wb") as f, gzip.GzipFile(fileobj=f, mode="wb", filename="", mtime=0) as z:  # reproducible bytes
        z.write(buf.getvalue().encode())
    print(f"formula reproduces all {len(lab)} ratings of 1984; added {len(old)} vehicles from 1978-1983")
    print(f"{OUT.name}: {len(rows)} vehicles, {OUT.stat().st_size / 1e6:.2f} MB; {len(shared)} records cross-checked, "
          f"{revised} revised ratings; {plug_ins} plug-in hybrids with battery figures; city/highway: {dict(splits)}; records to {full_date} / {newer_date}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
