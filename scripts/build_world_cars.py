#!/usr/bin/env python3
"""Build drivewell/data/world_vehicles.csv.gz: cars EPA doesn't list, with their ratings put on EPA's basis.

    python3 scripts/build_world_cars.py               # downloads the pinned copies
    python3 scripts/build_world_cars.py --files DIR   # uses DIR/<name>/file for each name in SOURCES

Sources (public copies of official data, plus one community dataset):
  ca*    Natural Resources Canada, fuel consumption ratings 1995-2025 (Open Government Licence - Canada).
         Canada uses EPA's 5-cycle method, so nothing is converted. Only models EPA doesn't list are kept.
  eea    European Environment Agency, CO2 monitoring of new cars 2012-2019, added up by model (CC BY 4.0). NEDC test.
  uk*    UK Vehicle Certification Agency, car fuel data, snapshots of mid-2022 and September 2025. WLTP test.
  oev    open-ev-data v1.24.0 (CDLA-Permissive-2.0): electric cars in none of the above. WLTP range and usable battery.

Different tests can't be compared, so NEDC and WLTP figures are multiplied by the ratio between EPA's rating and
theirs for cars sold on both sides (PAIRS, medians, per year for NEDC). The build prints those ratios and stops if
they leave the range expected from published work (ICCT's lab-to-road reports, the EU's on-board fuel data).
"""

from __future__ import annotations

import csv
import gzip
import hashlib
import io
import json
import re
import statistics as st
import sys
from collections import Counter, defaultdict
from functools import lru_cache
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
OUT = ROOT / "drivewell" / "data" / "world_vehicles.csv.gz"
EPA = ROOT / "drivewell" / "data" / "epa_vehicles.csv.gz"
GH = "https://raw.githubusercontent.com/"
NRCAN = GH + "olagunjuahmed/fuel_consumption_ratings/8aba1ff2be76d4e15463b9c88e88877cca8e4a14/dataset/"
SOURCES = {
    "ca9504": NRCAN + "my1995-2004-fuel-consumption-ratings-5-cycle.csv", "ca0514": NRCAN + "my2005-2014-fuel-consumption-ratings-5-cycle.csv",
    "ca1519": NRCAN + "my2015-2019-fuel-consumption-ratings.csv",
    **{f"ca{y}": NRCAN + f"my20{y}-fuel-consumption-ratings.csv" for y in (20, 21, 22, 23, 24)},
    "caev": NRCAN + "my2012-2024-battery-electric-vehicles.csv",
    "nrcan": GH + "Vicmandip1/Fuel-Ratings/912c5c455a302e9006dea346660144b3896daff4/data/fuel_consumption_master.csv",
    "eea": GH + "gpinvestigativ/EEA-CO2-emissions-passenger-cars/9d686cc00ef91c4298e69953eba48fedadaa4a68/aggregated-classified.tsv",
    "vca_old": GH + "avulapravallika/Passenger-Car-Fuel-Emissions-Analysis/53eee23765187510540d9098da8eb9166c1071e0/car_latest.csv",
    "vca2": GH + "damian2551/Predictive-Modelling-of-Gas-Emissions-from-Cars/cba85f06b8fd2db3b90851c37db30a846ec5154e/DataFolder/Euro_6_latest.csv",
    "oev": "https://github.com/open-ev-data/open-ev-data-dataset/releases/download/v1.24.0/open-ev-data-v1.24.0.json",
}
# consumption: L/100 km, or kWh/100 km for electric cars, on EPA's basis. rated: as published, in the source's own test.
FIELDS = ["id", "year", "last", "make", "model", "variant", "fuel", "kind", "body", "city", "highway", "combined", "rated", "test", "market",
          "ev_combined", "range_km", "weight_kg"]
EU_PETROL = "Premium Gasoline"      # Europe's normal petrol is 95 RON, which is EPA's "premium" (91 AKI)
CO2_PER_L = {"petrol": 2280.0, "diesel": 2620.0}       # g/L in these tests; the UK file gives both CO2 and litres, see check_co2()

MAKES = ["Abarth", "Alfa Romeo", "Alpine", "Alpina", "Aston Martin", "Audi", "Bentley", "BMW", "BYD", "Cadillac", "Chevrolet", "Chrysler", "Citroen",
         "Cupra", "Dacia", "Daihatsu", "Dodge", "DS", "Ferrari", "Fiat", "Ford", "Genesis", "GWM", "Honda", "Hyundai", "Infiniti", "Jaguar", "Jeep",
         "KGM", "Kia", "Lada", "Lamborghini", "Lancia", "Land Rover", "Lexus", "Lotus", "Maserati", "Mazda", "McLaren Automotive", "Mercedes-Benz",
         "MG", "MINI", "Mitsubishi", "Morgan", "Nissan", "Opel", "Peugeot", "Polestar", "Porsche", "Renault", "Rolls-Royce", "Saab", "Seat", "Skoda",
         "smart", "SsangYong", "Subaru", "Suzuki", "Tata", "Tesla", "Toyota", "Vauxhall", "Volkswagen", "Volvo", "XPeng"]
ALIASES = {"vw": "Volkswagen", "olkswagen": "Volkswagen", "koda": "Skoda", "oda": "Skoda", "citron": "Citroen", "citroends": "DS", "mercedes": "Mercedes-Benz",
           "rangerover": "Land Rover", "bmwmini": "MINI", "chryslerjeep": "Jeep", "ssangjong": "SsangYong", "mclaren": "McLaren Automotive",
           "ineos": "INEOS Automotive", "magyarsuzuki": "Suzuki", "fiatabarth": "Abarth", "kgmuk": "KGM"}
SMALL = {"Porsche", "Ferrari", "Lamborghini", "Maserati", "Bentley", "Aston Martin", "Lotus", "Alpine", "Morgan", "McLaren Automotive", "Rolls-Royce", "Alpina", "Subaru"}

# The same car on both sides: (make, European name, EPA name)
NEDC_PAIRS = [tuple(p.split("|")) for p in """Porsche|CAYMAN|Cayman;Porsche|911 CARRERA|911 Carrera;Porsche|911 CARRERA S|911 Carrera S;Porsche|BOXSTER|Boxster;
Porsche|MACAN S|Macan S;Porsche|MACAN TURBO|Macan Turbo;Porsche|MACAN|Macan;Porsche|CAYENNE S|Cayenne S;BMW|328I|328i;BMW|320I|320i;BMW|330I|330i;BMW|335I|335i;
BMW|M3|M3;BMW|M5|M5;BMW|528I|528i;BMW|X5 XDRIVE50I|X5 xDrive50i;BMW|X1 XDRIVE28I|X1 xDrive28i;BMW|M2|M2;BMW|X3 XDRIVE28I|X3 xDrive28i;BMW|428I|428i;Toyota|GT86|86;
Mazda|MX-5|MX-5;Mazda|CX-3|CX-3 2WD;Mercedes-Benz|C 300|C300;Mercedes-Benz|E 400|E400;Mercedes-Benz|CLA 250|CLA250;Mercedes-Benz|GLA 250 4MATIC|GLA250 4matic;Audi|S3|S3;
Audi|RS7|RS 7;Audi|S4|S4;Audi|TT COUPE QUATTRO|TT Coupe quattro;Jaguar|F-TYPE|F-Type Convertible;MINI|COOPER S|Cooper S Hardtop 2 door;MINI|COOPER|Cooper Hardtop 2 door;
Subaru|BRZ|BRZ;Subaru|FORESTER|Forester AWD;Ford|FIESTA ST|Fiesta ST;Volkswagen|GOLF R|Golf R;Volkswagen|GOLF GTI|GTI;Fiat|500|500;Nissan|370Z|370Z;Nissan|GT-R|GT-R;
Ferrari|458 ITALIA|458 Italia Coupe;Bentley|CONTINENTAL GT|Continental GT;Maserati|GHIBLI|Ghibli;Alfa Romeo|4C|4C""".replace("\n", "").split(";")]
WLTP_PAIRS = [tuple(p.split("|")) for p in """Lexus|nx350h;Lexus|rx350h;Lexus|es300h;Lexus|ux300h;Lexus|rx500h;Toyota|corolla;Toyota|gr86;Mazda|mx5;Mazda|cx30;Mazda|cx5;Honda|civic;
Honda|crv;Hyundai|tucson;Hyundai|santafe;Hyundai|kona;Hyundai|ioniq5;Hyundai|ioniq6;Kia|sportage;Kia|sorento;Kia|niro;Kia|ev6;Kia|ev9;Porsche|911carrera;Porsche|macan;
Porsche|cayenne;Subaru|outback;Tesla|model3;Tesla|modely;Ford|mustangmache;Volvo|xc40;Volvo|xc60;Volvo|xc90;Volvo|ex90;Mercedes-Benz|eqe;Mercedes-Benz|eqs;Mercedes-Benz|eqb;
Mercedes-Benz|gla;Mercedes-Benz|glc;Mercedes-Benz|cla;Genesis|gv60;Genesis|gv70;Genesis|g70;Genesis|gv80;Nissan|leaf;Ferrari|roma;Bentley|bentayga""".replace("\n", "").split(";")]
DIESEL_VS_PETROL = 1.181 / 1.237      # the EU's on-board data: real use is 18.1% (diesel) and 23.7% (petrol) above WLTP
EXPECTED = {"petrol": (1.05, 1.15), "hybrid": (0.97, 1.08), "electric": (1.08, 1.22), "nedc": (1.18, 1.38), "battery": (1.2, 1.55)}

GENERIC = set("sedan coupe convertible cabriolet wagon hatchback turbo diesel cargo passenger hybrid quattro sport pickup door bluetec matic spyder spider conv".split())

num = lambda x: float(x) if re.fullmatch(r"\s*-?\d+(\.\d+)?\s*", str(x or "")) else 0.0
norm = lambda s: re.sub(r"[^a-z0-9]", "", s.lower())


@lru_cache(maxsize=None)
def make_of(text: str) -> str | None:
    key = norm(text)
    if key in ALIASES:
        return ALIASES[key]
    for known in sorted([*MAKES, *ALIASES], key=lambda m: -len(norm(m))):
        if len(norm(known)) > 2 and key.startswith(norm(known)) or key == norm(known):
            if key.startswith("jaguarlandrover"):      # one company name for two makes
                return None
            return ALIASES.get(known, known)
    return None


@lru_cache(maxsize=None)
def tidy(make: str, text: str) -> str:
    """'TOYOTA COROLLA+' -> 'Corolla'. Short names and ones with digits keep their capitals."""
    t = re.sub(r"\(?(MY|Model Year) ?(Pre|Post)? ?[\d.]+(/\d\d)?\)?|[+*_#]|\((sil|mds)\)", " ", text.split(" / ")[0], flags=re.I)
    t = re.sub(r"\s+", " ", t).strip(" ,.-/")
    for prefix in (make, make.split()[0], "VW", "Mercedes", "Citroën", "New"):
        if t.lower().startswith(prefix.lower() + " ") and norm(t) != norm(prefix):
            t = t[len(prefix):].strip(" ,-")
    if make == "Vauxhall":      # only the UK sells these, and it reports each trim level by itself
        t = t.split(" ")[0]

    def word(w: str) -> str:
        if re.fullmatch(r"[SX]?\d{2,3}[DI]", w):
            return w[:-1] + w[-1].lower()      # 320D -> 320d
        return w if any(c.isdigit() for c in w) or len(w) <= 3 or not w.isupper() else w.capitalize()
    t = " ".join("-".join(word(w) for w in part.split("-")) if len(part) > 3 else part for part in t.split(" "))
    return re.sub(r"\b[xX][dD]rive", "xDrive", t)


class Build:
    def __init__(self, files: dict[str, bytes]):
        self.files, self.rows = files, []
        self.epa = list(csv.DictReader(io.StringIO(gzip.decompress(EPA.read_bytes()).decode())))
        self.epa_names = defaultdict(set)
        for e in self.epa:
            for y in (-1, 0, 1):
                self.epa_names[int(e["year"]) + y, norm(e["make"])].add(norm(e["model"]))
        names = {norm(e["make"]): e["make"] for e in self.epa if int(e["year"]) > 2000}
        self.spelled = lambda make: names.get(norm(make), make)

    def table(self, name: str, delimiter: str = ",") -> list[dict]:
        data = self.files[name]
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = data.decode("cp1252", errors="replace")
        return list(csv.DictReader(io.StringIO(text, newline=""), delimiter=delimiter))

    def add(self, prefix: str, **row) -> None:
        row["make"] = self.spelled(row["make"])
        key = "|".join(str(row.get(k) or "") for k in ("year", "make", "model", "variant"))
        row["id"] = f"{prefix}-{hashlib.sha1(key.encode()).hexdigest()[:8]}"
        self.rows.append({k: ("" if row.get(k) in (None, 0) else f"{row[k]:.4g}" if isinstance(row[k], float) else row[k]) for k in FIELDS})

    def in_epa(self, year: int, make: str, model: str) -> bool:
        words = [norm(w) for w in re.split(r"[ /]", model) if norm(w)]
        telling = [w for w in words if w.isalpha() and len(w) >= 4 and w not in GENERIC]      # "C1500 Sierra 4X4" is EPA's "Sierra 1500 4WD"
        if any(w in name for w in telling for name in self.epa_names[year, norm(make)]):
            return True
        key = words[0] if words and len(words[0]) > 2 else "".join(words[:2])
        return bool(key) and any(key in name or name in norm(model) and len(name) > 2 for name in self.epa_names[year, norm(make)])

    # ---- the ratios between the tests
    def check(self, what: str, ratios: list[float], least: int = 8) -> float:
        low, high = EXPECTED[what]
        if len(ratios) < least or not low <= st.median(ratios) <= high:
            raise SystemExit(f"{what}: ratio to EPA is {st.median(ratios) if ratios else None} from {len(ratios)} cars; expected {low}-{high}")
        q = st.quantiles(ratios, n=4)
        print(f"  EPA / {what}: {st.median(ratios):.3f} ({len(ratios)} cars, middle half {q[0]:.2f}-{q[2]:.2f})")
        return round(st.median(ratios), 3)

    def wltp_ratios(self, uk: list[dict]) -> None:
        found = defaultdict(list)
        epa = defaultdict(list)
        for e in self.epa:
            if 2019 <= int(e["year"]) <= 2026 and num(e["combined"]):
                epa[norm(e["make"])].append(e)
        for make, name in WLTP_PAIRS:
            ours = [x for x in uk if x["make"] == make and x["combined"] and name in norm(x["text"])]
            theirs = [e for e in epa[norm(make)] if name in norm(e["model"])]
            for group, kind in (("petrol", ""), ("hybrid", "Hybrid"), ("electric", "EV")):
                a = [x for x in ours if x["group"] == group]
                b = [e for e in theirs if e["atvType"] == kind and (kind == "EV" or "Gasoline" in e["fuelType1"])]
                if group == "electric":
                    if a and b:
                        found[group].append(st.median(num(e["combined"]) for e in b) / 1.609344 / st.median(x["combined"] for x in a))
                    continue
                for litres in {x["litres"] for x in a}:      # the same engine size
                    aa = [x["combined"] for x in a if x["litres"] == litres]
                    bb = [235.215 / num(e["combined"]) for e in b if abs(num(e["displ"]) - litres) < 0.06]
                    if aa and bb:
                        found[group].append(st.median(bb) / st.median(aa))
        self.wltp = {g: self.check(g, found[g]) for g in ("petrol", "hybrid", "electric")}
        self.wltp["diesel"] = round(self.wltp["petrol"] * DIESEL_VS_PETROL, 3)

    # ---- sources
    def canada(self) -> None:
        seen = set()
        for name in [n for n in SOURCES if n.startswith("ca") or n == "nrcan"]:
            for r in self.table(name):
                make, year, electric = r["Make"].strip(), int(r["Model year"]), name == "caev"
                fuel = {"X": "Regular Gasoline", "Z": "Premium Gasoline", "D": "Diesel", "B": "Electricity"}.get(r["Fuel type"])
                unit = "kWh/100 km" if electric else "L/100 km"
                city, highway, combined = (num(r[f"{k} ({unit})"]) for k in ("City", "Highway", "Combined"))
                model = tidy(make, r["Model"])
                if not fuel or not combined or self.in_epa(year, make, model):
                    continue
                variant = f"{num(r['Motor (kW)']):g} kW" if electric else f"{num(r['Engine size (L)']):.1f} L, {r['Cylinders']} cyl, {r['Transmission']}"
                key = (year, make, model, variant, fuel)
                if key in seen:
                    continue
                seen.add(key)
                body = "truck" if "pickup" in r["Vehicle class"].lower() else "suv" if "utility" in r["Vehicle class"].lower() else "van" if "van" in r["Vehicle class"].lower() else "car"
                self.add("ca", year=year, last=year, make=make, model=model, variant=variant, fuel=fuel, kind="EV" if electric else "", body=body, city=city, highway=highway,
                         combined=combined, rated=combined, test="5-cycle", market="Canada", range_km=num(r["Range (km)"]) if electric else None)

    def europe(self) -> None:
        total = defaultdict(lambda: defaultdict(float))
        spelling = defaultdict(Counter)
        for r in self.table("eea", "\t"):
            make, fuel = make_of(r["Mk"]), r["Ft"].strip().lower()
            count, rated = num(r["count"]), num(r["enedc_avgcount"])
            if not make or fuel not in ("petrol", "diesel") or not rated or r["Country"] == "GB" and make != "Vauxhall":      # the UK lists every trim
                continue
            model = tidy(make, r["Cn"])
            if not norm(model) or norm(model) in ("unknown", norm(make)):
                continue
            t = total[int(r["year"]), make, norm(model), fuel]
            spelling[make, norm(model)][model] += count
            t["n"] += count
            for key, value in (("co2", "enedc"), ("kw", "ep"), ("kg", "m")):
                if num(r[value + "_avg"]):
                    t[key] += num(r[value + "_avg"]) * num(r[value + "_avgcount"])
                    t[key + "_n"] += num(r[value + "_avgcount"])
        mean = lambda t, key: t[key] / t[key + "_n"] if t[key + "_n"] else None
        epa = defaultdict(list)
        for e in self.epa:
            if num(e["combined"]) and e["atvType"] == "" and "Gasoline" in e["fuelType1"]:
                epa[int(e["year"]), norm(e["make"]), norm(e["model"])].append(235.215 / num(e["combined"]))
        self.nedc = {}
        for year in range(2012, 2020):
            ratios = [st.median(epa[year, norm(m), norm(us)]) / (mean(t, "co2") / CO2_PER_L["petrol"] * 100)
                      for m, eu, us in NEDC_PAIRS for t in [total.get((year, m, norm(eu), "petrol"))] if t and t["n"] >= 20 and epa.get((year, norm(m), norm(us)))]
            print(f"  {year}", end="")
            self.nedc[year] = self.check("nedc", ratios)
        self.weights = {}
        for (year, make, model, fuel), t in sorted(total.items()):
            co2, kw, kg = mean(t, "co2"), mean(t, "kw"), mean(t, "kg")
            if kg:
                self.weights[make, model] = round(kg)
            if t["n"] < (100 if make in SMALL else 1000) or not 60 <= co2 <= 500:
                continue
            rated = co2 / CO2_PER_L[fuel] * 100
            self.add("eu", year=year, last=year, make=make, model=spelling[make, model].most_common(1)[0][0],
                     variant=f"{fuel.capitalize()}{f', about {kw:.0f} kW' if kw else ''}, average of {t['n']:,.0f} sold", fuel="Diesel" if fuel == "diesel" else EU_PETROL,
                     combined=rated * self.nedc[year], rated=rated, test="NEDC", market="Europe", weight_kg=round(kg) if kg else None)

    def uk_rows(self, name: str) -> list[dict]:
        out = []
        for r in self.table(name):
            g = {norm(k): v for k, v in r.items() if k}
            make = make_of(g["manufacturer"])
            if not make or g["testingscheme"] != "WLTP":
                continue
            power, fuel = g["powertrain"], g["fueltype"].lower()
            group = "electric" if "(BEV)" in power else "plug" if "(PHEV)" in power or "(REEV)" in power else "hybrid" if "(HEV)" in power else "diesel" if "diesel" in fuel else "petrol"
            ps = num(g.get("enginepowerps")) or num(g.get("enginepower")) * 1.3596
            wh = num(g.get("whkm"))
            wh = wh * 10 if 0 < wh < 45 else wh      # a few makers give kWh/100 km
            per_kwh = num(g.get("electricenergyconsumptionmileskwh") or g.get("electricenergyconsumption"))
            if wh and per_kwh and abs(wh * per_kwh / 621.37 - 1) > 0.12:
                wh = 0.0
            date = re.search(r"-(\d\d)$", g.get("dateofchange") or "")
            phases = [num(g[f"wltpmetric{p}"]) for p in ("low", "medium", "high", "extrahigh")]
            combined = num(g["wltpmetriccombined"])
            if name == "vca_old" and not combined and all(phases):      # this copy has the four phases only; shares of the test's distance
                combined = sum(p * km for p, km in zip(phases, (3.095, 4.756, 7.162, 8.254))) / 23.267
            out.append(dict(make=make, model=tidy(make, g["model"]), text=g["model"] + " " + g["description"], group=group, fuel=fuel, ps=round(ps),
                            litres=round(num(g["enginecapacity"]) / 1000, 1), gear=(g.get("manualorautomatic") or g.get("geartype") or "").split(" ")[0], mild="MHEV" in power,
                            combined=wh / 10 if group == "electric" else combined, phases=phases, wh=wh, co2=num(g["wltpco2"]),
                            range_km=num(g.get("equivalentallelectricrangekm")) or num(g.get("equivalentallelectricrangemiles")) * 1.609 if group == "plug"
                            else num(g.get("maximumrangekm")) or num(g.get("maximumrange")),
                            first=2000 + int(date[1]) if date else 2021, last=2025 if name == "vca2" else 2022))
        return out

    def uk(self) -> None:
        new, old = self.uk_rows("vca2"), self.uk_rows("vca_old")
        per_l = [x["co2"] / x["combined"] * 100 for x in new if x["group"] == "petrol" and x["combined"] and x["co2"]]
        if abs(st.median(per_l) / CO2_PER_L["petrol"] - 1) > 0.02:
            raise SystemExit(f"CO2 per litre of petrol is {st.median(per_l):.0f} g, not {CO2_PER_L['petrol']:.0f}")
        self.wltp_ratios(new)
        dropped = Counter()
        for rows in (new, old):
            groups = defaultdict(list)
            for x in rows:
                ok = 8 <= x["combined"] <= 45 and x["range_km"] if x["group"] == "electric" else 2 <= x["combined"] <= 35
                if x["group"] == "plug" and not (80 <= x["wh"] <= 450 and x["range_km"]):
                    ok = False
                if not ok or "lpg" in x["fuel"] and x["group"] != "petrol":
                    dropped[x["group"]] += 1
                    continue
                size = round(x["range_km"], -1) if x["group"] == "electric" else x["litres"]
                groups[x["make"], x["model"], x["group"], "diesel" in x["fuel"], x["ps"], size, x["gear"], x["mild"], x["last"]].append(x)
            for (make, model, group, diesel, ps, size, gear, mild, last), xs in groups.items():
                mid = lambda key: st.median(x[key] for x in xs)
                factor = self.wltp["hybrid" if group == "plug" else group if group != "hybrid" or not diesel else "diesel"]
                rated, combined = mid("combined"), mid("combined") * factor
                phases = [st.median(x["phases"][i] for x in xs) for i in range(4)]
                city = highway = None
                if group != "electric" and all(phases):      # EPA's city and highway tests average about 34 and 78 km/h, between WLTP's phases
                    city, highway = 0.26 * phases[0] + 0.74 * phases[1], 0.4 * phases[2] + 0.6 * phases[3]
                    scale = combined / (0.55 * city + 0.45 * highway)
                    city, highway = city * scale, highway * scale
                what = {"electric": f"{ps} PS, {size:.0f} km WLTP range", "plug": f"{size:.1f} L {ps} PS plug-in hybrid"}.get(
                    group, f"{size:.1f} L {ps} PS {'diesel' if diesel else 'petrol'}{' hybrid' if group == 'hybrid' else ' mild hybrid' if mild else ''}, {gear.lower()}")
                self.add("uk", year=min(x["first"] for x in xs), last=last, make=make, model=model, variant=what,
                         fuel="Electricity" if group == "electric" else "Diesel" if diesel else EU_PETROL,
                         kind={"electric": "EV", "plug": "Plug-in Hybrid", "hybrid": "Hybrid"}.get(group, ""), city=city, highway=highway, combined=combined, rated=rated, test="WLTP",
                         market="UK", ev_combined=mid("wh") / 10 * self.wltp["electric"] if group == "plug" else None, range_km=mid("range_km") / (self.wltp["electric"] if group in ("electric", "plug") else 1) if group in ("electric", "plug") else None,
                         weight_kg=self.weight(make, model, electric=group == "electric"))
        print(f"  UK rows left out (figures missing or contradictory): {dict(dropped)}")

    def weight(self, make: str, model: str, electric: bool) -> int | None:
        key, digits = norm(model), lambda s: re.sub(r"\D", "", s)
        near = [m for (mk, m) in self.weights if mk == make and len(m) > 1 and (key.startswith(m) or m.startswith(key)) and digits(m) == digits(key)]
        if electric:      # the EU's figures here are for petrol and diesel versions
            return None
        return self.weights[make, max(near, key=len)] if near else None

    def electric(self) -> None:
        cars = json.loads(self.files["oev"])["vehicles"]
        have = {(norm(r["make"]), norm(r["model"])) for r in self.rows if r["kind"] == "EV"}
        best, out, skipped = {}, {}, Counter()
        epa = defaultdict(list)
        for e in self.epa:
            if e["atvType"] == "EV" and num(e["combined"]):
                epa[norm(e["make"]), int(e["year"])].append((norm(e["model"]), num(e["combined"]) / 1.609344))
        for v in cars:
            make, model, year = v["make"]["name"].replace("Š", "S").replace("ë", "e").replace(" Automobiles", "").replace(" Motors", "").replace(" Motor", ""), v["model"]["name"], int(v["year"])
            make = {"Mini": "MINI", "Smart": "smart", "smart EQ": "smart", "McLaren": "McLaren Automotive"}.get(make, make)
            model = tidy(make, model)
            kwh = num(v["battery"].get("pack_capacity_kwh_net"))
            km = next((q["range_km"] for q in v["range"]["rated"] if q["cycle"] == "wltp"), None)
            if not kwh or not km or (v.get("availability") or {}).get("status") in ("announced", "concept"):
                skipped["no WLTP range or not on sale"] += 1
                continue
            use = kwh / km * 100
            same = [kwh100 for name, kwh100 in epa[norm(make), year] if name.startswith(norm(model)) or norm(model) in name]
            if same:
                pair = best.setdefault((year, make, model), [use, min(same)])      # the most efficient version on each side
                pair[0] = min(pair[0], use)
                continue
            if (norm(make), norm(model)) in have or not 9 <= use <= 40:
                skipped["listed already or implausible"] += 1
                continue
            if "PHEV" in model or kwh < 14 or km < 100:
                skipped["plug-in hybrid"] += 1
                continue
            trim = " ".join(dict.fromkeys(x for x in ((v.get("trim") or {}).get("name"), (v.get("variant") or {}).get("name")) if x and x != "Base"))
            style = (v.get("body") or {}).get("style") or ""
            out[year, make, model, f"{trim + ', ' if trim else ''}{kwh:g} kWh battery"] = (use, km, {"pickup": "truck", "van": "van", "suv": "suv"}.get(v["vehicle_type"], "suv" if style == "suv" else "car"),
                                                                                         (v.get("weights") or {}).get("curb_weight_kg"))
        factor = self.check("battery", [epa_use / use for use, epa_use in best.values()])      # covers charging losses (about 12%) and the difference between the tests
        for (year, make, model, variant), (use, km, body, kg) in out.items():
            self.add("ev", year=year, last=year, make=make, model=model, variant=variant, fuel="Electricity", kind="EV", body=body, combined=use * factor, rated=use, test="WLTP range",
                     market="Electric cars worldwide", range_km=km / self.wltp["electric"], weight_kg=round(kg) if kg else None)
        print(f"  electric cars left out: {dict(skipped)}")


def main() -> int:
    files = {}
    folder = Path(sys.argv[sys.argv.index("--files") + 1]) if "--files" in sys.argv else None
    for name, url in SOURCES.items():
        if folder:
            files[name] = (folder / name / "file").read_bytes()
        else:
            from drivewell import http
            files[name] = http.get_bytes(url, timeout=180)
    b = Build(files)
    b.canada()
    b.europe()
    b.uk()
    b.electric()
    ids = Counter(r["id"] for r in b.rows)
    rows = [r for r in {r["id"]: r for r in b.rows}.values()]
    print(f"  repeated names: {sum(n - 1 for n in ids.values())}")
    count = Counter(r["market"] for r in rows)
    if count["Europe"] < 4000 or count["UK"] < 800 or count["Canada"] < 100:
        raise SystemExit(f"too few cars: {dict(count)}")
    rows.sort(key=lambda r: (r["make"], r["model"], r["year"], r["variant"]))
    text = io.StringIO()
    w = csv.DictWriter(text, FIELDS, lineterminator="\n")
    w.writeheader()
    w.writerows(rows)
    OUT.write_bytes(gzip.compress(text.getvalue().encode(), 9, mtime=0))
    print(f"{OUT.name}: {dict(count)}, {OUT.stat().st_size / 1e3:.0f} kB\n  WLTP ratios {b.wltp}\n  NEDC ratios {b.nedc}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
