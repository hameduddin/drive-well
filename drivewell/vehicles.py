"""Vehicle lookup. US models: EPA's fueleconomy.gov web service (free, no key), or, when that can't be reached, the
built-in copy of EPA's data (data/epa_vehicles.csv.gz, see scripts/build_epa_snapshot.py). Models EPA doesn't list, from
Canada, Europe and the UK, and electric cars from elsewhere: data/world_vehicles.csv.gz (see scripts/build_world_cars.py).

Test methods: every rating here is on EPA's current (2008) basis, so old and new cars compare fairly.
fueleconomy.gov restates 1984-2007 ratings itself. 1978-1983 exist only as unadjusted lab results, in the
built-in copy; the build script converts them with the same EPA formula. Canada tests the same way. European ratings
(NEDC to 2019, WLTP since) are converted with the ratio found between the same cars' ratings on both sides."""

from __future__ import annotations

import csv
import gzip
import io
import re
import time
import unicodedata
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Callable

from . import config, http, presets
from .units import KM_PER_MI, mpg_to_l100km

L_PER_100KM_PER_MPG = mpg_to_l100km(1.0)

SNAPSHOT = Path(__file__).with_name("data") / "epa_vehicles.csv.gz"
WORLD = Path(__file__).with_name("data") / "world_vehicles.csv.gz"
MARKETS = {"ca": "Canada", "eu": "Europe", "uk": "UK", "ev": "worldwide"}      # how the ids in WORLD start
MAX_YEARS_OFF = 5      # how far from the year asked another year's figures may be used (with a note)
FIRST_LIVE_YEAR = 1984  # fueleconomy.gov's catalogue starts here; older years are only in the copy
RETRY_LIVE_S = 600  # after a failure, use the copy for this long before trying fueleconomy.gov again
_live_down_until = 0.0

MAKE_ALIASES = {"chevy": "Chevrolet", "vw": "Volkswagen", "mercedes": "Mercedes-Benz", "merc": "Mercedes-Benz",
                "benz": "Mercedes-Benz", "alfa": "Alfa Romeo", "rangerover": "Land Rover",
                # names EPA used in 1978-1985; an alias only applies when that year's list has the make it points to
                "lincoln": "Lincoln-Mercury", "mercury": "Lincoln-Mercury", "nissan": "Datsun", "datsun": "Nissan",
                "amc": "American Motors Corporation", "americanmotors": "AMC", "rollsroyce": "Rolls-Royce/Bentley",
                "bentley": "Rolls-Royce/Bentley", "international": "International Harvester"}

# choose(kind, choices) -> index into choices, or None when the caller can't ask anyone
Chooser = Callable[[str, list[str]], "int | None"]


class VehicleLookupError(LookupError):
    def __init__(self, message: str, choices: list[str] | None = None):
        super().__init__(message)
        self.choices = choices or []


class NotListed(VehicleLookupError):
    """No such make or model that year (as opposed to several that match)."""


@dataclass(frozen=True)
class Vehicle:
    id: str
    year: int
    make: str
    model: str
    variant: str
    fuel_type: str          # EPA fuelType1, e.g. "Regular Gasoline", "Premium Gasoline", "Diesel", "Electricity"
    kind: str               # EPA atvType: "" for plain combustion, "Hybrid", "Plug-in Hybrid", "EV", ...
    mpg_city: float | None
    mpg_highway: float | None
    mpg_combined: float | None
    kwh_per_100mi_city: float | None = None
    kwh_per_100mi_highway: float | None = None
    kwh_per_100mi_combined: float | None = None
    vclass: str = ""           # EPA VClass, e.g. "Standard Pick-up Trucks 4WD"
    range_mi: float | None = None  # EPA "range" for EVs; miles on the battery for plug-in hybrids
    split: str = "rated"       # city/highway: "rated" by EPA, or estimated from the same "model"'s earlier years or its "type"
    copy_date: str | None = None   # set when this came from the built-in copy: the date of its EPA records
    market: str = ""           # "" for EPA's list, else one of MARKETS
    test: str = ""             # the test behind the published figure, when it isn't EPA's: "WLTP", "NEDC", "5-cycle", "WLTP range"
    rated: float | None = None       # the published combined figure, in L or kWh per 100 km
    converted: float | None = None   # the same on EPA's basis
    body: str = ""             # "car", "suv", "van", "truck" or "" when not known (EPA's list has vclass instead)
    weight_kg: float | None = None

    @property
    def is_ev(self) -> bool:
        return self.kind == "EV" or self.fuel_type == "Electricity"

    def label(self) -> str:
        return f"{self.year} {self.make} {self.model}" + (f" ({self.variant})" if self.variant else "")


def _base() -> str:
    return config.env("EPA_URL", "https://www.fueleconomy.gov/ws/rest").rstrip("/")


@lru_cache(maxsize=50_000)
def norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", unicodedata.normalize("NFKD", text).lower())      # Citroën -> citroen


@lru_cache(maxsize=1024)
def _menu(path: str, params: tuple[tuple[str, str], ...] = ()) -> tuple[tuple[str, str], ...]:
    data = http.get_json(f"{_base()}/vehicle/menu/{path}", dict(params) or None, timeout=LIVE_TIMEOUT_S, retries=1)
    items = (data or {}).get("menuItem") or []
    if not items:      # an empty answer isn't "EPA has no cars": use the copy
        raise http.FetchError("fueleconomy.gov sent an empty list")
    if isinstance(items, dict):  # the service sends a bare object when there is only one item
        items = [items]
    return tuple((str(i["text"]), str(i["value"])) for i in items)


LIVE_TIMEOUT_S = 8      # the copy is right here, so don't wait long for the site


def _live_or_copy(live: Callable, copy: Callable, year: int | str = FIRST_LIVE_YEAR):
    global _live_down_until
    if str(year).isdigit() and int(year) < FIRST_LIVE_YEAR:
        return copy()
    if time.monotonic() >= _live_down_until:
        try:
            return live()
        except http.FetchError:
            _live_down_until = time.monotonic() + RETRY_LIVE_S
    return copy()


@lru_cache(maxsize=1)
def _copy() -> dict[str, dict]:
    with gzip.open(SNAPSHOT, "rb") as f:
        return {r["id"]: r for r in csv.DictReader(io.StringIO(f.read().decode(), newline=""))}


@lru_cache(maxsize=1)
def _copy_by_year() -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {}
    for r in _copy().values():
        out.setdefault(r["year"], []).append(r)
    return out


def _copy_rows(year: int | str, **want: str) -> list[dict]:
    return [r for r in _copy_by_year().get(str(year), []) if all(norm(r[k]) == norm(v) for k, v in want.items())]


@lru_cache(maxsize=1)
def _world() -> dict[str, dict]:
    with gzip.open(WORLD, "rb") as f:
        return {r["id"]: r for r in csv.DictReader(io.StringIO(f.read().decode(), newline=""))}


@lru_cache(maxsize=1)
def _world_by_year() -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {}
    for r in _world().values():
        for y in range(int(r["year"]), int(r["last"]) + 1):
            out.setdefault(str(y), []).append(r)
    return out


def _world_rows(year: int | str, **want: str) -> list[dict]:
    return [r for r in _world_by_year().get(str(year), []) if all(norm(r[k]) == norm(v) for k, v in want.items())]


def _joined(epa: list[str], world: list[str]) -> list[str]:
    """Both lists as one, with EPA's spelling where they share a name."""
    names = {norm(x): x for x in reversed(world)} | {norm(x): x for x in epa}
    return sorted(names.values(), key=str.lower)


def _world_options(year, make, model) -> list[tuple[str, str]]:
    rows = sorted(_world_rows(year, make=make, model=model), key=lambda r: (list(MARKETS).index(r["id"][:2]), r["variant"]))
    texts = [", ".join(x for x in (r["variant"], MARKETS[r["id"][:2]]) if x) for r in rows]
    out = []
    for r, t in zip(rows, texts):
        if texts.count(t) > 1:      # say what tells them apart
            t += f", {float(r['rated']):g} {'kWh' if r['kind'] == 'EV' else 'L'}/100 km"
        out.append((t, r["id"]))
    return out


def _copy_options(year, make, model) -> list[tuple[str, str]]:
    rows = _copy_rows(year=year, make=make, model=model)

    def text(r: dict, *extra: str) -> str:
        parts = [r["trany"], f"{float(r['cylinders']):g} cyl" if r["cylinders"] else "",
                 f"{float(r['displ']):.1f} L" if r["displ"] else "", r["engine"], *extra]
        return ", ".join(p for p in parts if p) or "only variant"

    def descriptions(r: dict) -> list[str]:
        rating = f"{float(r['combined'] or 0):.3g} {'kWh/100 mi' if r['atvType'] == 'EV' else 'MPG'} combined"
        return [text(r), text(r, r["drive"]), text(r, r["drive"], rating), text(r, r["drive"], rating, f"record {r['id']}")]

    every = [descriptions(r) for r in rows]  # use the shortest description that no other variant shares
    return [(next(t for level, t in enumerate(mine) if sum(o[level] == t for o in every) == 1), r["id"])
            for r, mine in zip(rows, every)]


def years() -> list[str]:
    """Every model year with ratings, newest first."""
    in_copy = sorted(_copy_by_year(), reverse=True)
    older = [y for y in in_copy if int(y) < FIRST_LIVE_YEAR]
    found = _live_or_copy(lambda: [value for _, value in _menu("year")] + older, lambda: in_copy)
    return sorted({*found, *_world_by_year()}, reverse=True)


def makes(year: int | str) -> list[str]:
    return _joined(_epa_makes(year), [r["make"] for r in _world_rows(year)])


def models(year: int | str, make: str) -> list[str]:
    return _joined(_epa_models(year, make), [r["model"] for r in _world_rows(year, make=make)])


def options(year: int | str, make: str, model: str) -> list[dict[str, str]]:
    """Engine/transmission variants of one model: [{"text": "Auto (AV), 4 cyl, 2.0 L", "value": "<vehicle id>"}]."""
    epa = next((m for m in _epa_models(year, make) if norm(m) == norm(model)), None)      # asking EPA for others only gets an error
    rows = _live_or_copy(lambda: _menu("options", (("year", str(year)), ("make", _epa_make(year, make)), ("model", epa))),
                         lambda: _copy_options(year, make, model), year) if epa else []
    return [{"text": text, "value": value} for text, value in [*rows, *_world_options(year, make, model)]]


def _epa_make(year: int | str, make: str) -> str | None:
    return next((m for m in _epa_makes(year) if norm(m) == norm(make)), None)


def _epa_makes(year: int | str) -> list[str]:
    return _live_or_copy(lambda: [text for text, _ in _menu("make", (("year", str(year)),))],
                         lambda: sorted({r["make"] for r in _copy_rows(year=year)}), year)


def _epa_models(year: int | str, make: str) -> list[str]:
    name = _epa_make(year, make)
    if not name:
        return []
    return _live_or_copy(lambda: [text for text, _ in _menu("model", (("year", str(year)), ("make", name)))],
                         lambda: sorted({r["model"] for r in _copy_rows(year=year, make=name)}), year)


def menu(year: str | None = None, make: str | None = None, model: str | None = None) -> list:
    """The web page's lists, from the built-in data alone: they must appear at once, whatever fueleconomy.gov is doing."""
    if year is None:
        return sorted({*_copy_by_year(), *_world_by_year()}, reverse=True)
    if make is None:
        return _joined([r["make"] for r in _copy_rows(year)], [r["make"] for r in _world_rows(year)])
    if model is None:
        return _joined([r["model"] for r in _copy_rows(year, make=make)], [r["model"] for r in _world_rows(year, make=make)])
    return ([{"text": text, "value": value, "kind": _copy()[value]["atvType"], "market": "US"} for text, value in _copy_options(year, make, model)]
            + [{"text": text, "value": value, "kind": _world()[value]["kind"], "market": MARKETS[value[:2]]}
               for text, value in _world_options(year, make, model)])


@lru_cache(maxsize=1)
def _search_index() -> list[tuple[str, str, list[str], list[str], str, str, list[str]]]:
    """(make, model, years newest first, words, make and model squashed, model squashed, markets)"""
    names: dict[tuple[str, str], tuple[str, str]] = {}
    years_of: dict[tuple[str, str], set[str]] = {}
    sold: dict[tuple[str, str], dict[str, None]] = {}      # used as an ordered set
    for r in _copy().values():
        key = norm(r["make"]), norm(r["model"])
        names.setdefault(key, (r["make"], r["model"]))
        years_of.setdefault(key, set()).add(r["year"])
        sold.setdefault(key, {})["US"] = None
    for r in _world().values():
        key = norm(r["make"]), norm(r["model"])
        names.setdefault(key, (r["make"], r["model"]))
        years_of.setdefault(key, set()).update(str(y) for y in range(int(r["year"]), int(r["last"]) + 1))
        sold.setdefault(key, {})[MARKETS[r["id"][:2]]] = None
    return [(make, model, sorted(years_of[k], reverse=True), re.findall(r"[a-z0-9]+", unicodedata.normalize("NFKD", f"{make} {model}").encode("ascii", "ignore").decode().lower()),
             norm(make + model), norm(model), list(sold[k])) for k, (make, model) in names.items()]


def _preset_hit(pid: str) -> dict:
    p = presets.PRESETS[pid]
    make = "Human-Powered" if p.kind == "bicycle" else ("Electric Two-Wheeler" if p.kind == "electric" else "Motorcycle / Scooter")
    model = "Bicycle" if p.kind == "bicycle" else p.label
    return {"year": "2026", "make": make, "model": model, "first": "2026", "last": "2026",
            "year_given": False, "markets": ["worldwide", "preset"], "preset": p.id, "kind": p.kind, "label": p.label}


def search(text: str, limit: int = 12) -> list[dict]:
    """Cars matching part of a name: "330i", "f-150", "2020 honda civ", "octavia", "bicycle", or "motorcycle". Best first, each with its years and
    where the ratings come from."""
    bike = [_preset_hit("bicycle")] if presets.match_bicycle(text) else []
    tw_id = presets.match_two_wheeler(text)
    if tw_id:
        bike.append(_preset_hit(tw_id))
    tokens = [t for t in (norm(w) for w in text.split()) if t]
    years_asked = [t for t in tokens if re.fullmatch(r"(19|20)\d\d", t)]
    others = [t for t in tokens if t not in years_asked[:1]]
    tries = [(years_asked[0], others), (None, tokens), (None, others)] if years_asked else [(None, tokens)]      # "peugeot 2008" is a model
    for year, words in tries:
        hits = []
        for make, model, ys, parts, both, name, sold in _search_index() if words else []:
            if year and year not in ys:
                continue
            if all(any(p.startswith(w) for p in parts) or (len(w) >= 2 and w in both and (len(w) > 2 or name.startswith(w)))
                   or norm(MAKE_ALIASES.get(w, "")) == norm(make) for w in words):
                rest = "".join(w for w in words if not norm(make).startswith(w) and w not in MAKE_ALIASES)
                hits.append((not name.startswith(rest), name != rest, -int(ys[0]), len(model), make, model, ys, sold))
        if hits:
            asked = int(years_asked[0]) if years_asked and words is others else None
            out = [{"year": year or (min(ys, key=lambda y: abs(int(y) - asked)) if asked else ys[0]), "make": make, "model": model, "first": ys[-1], "last": ys[0], "year_given": bool(year), "markets": sold}
                   for *_, make, model, ys, sold in sorted(hits)]
            return (bike + out)[:limit]
    return bike[:limit]


def get_vehicle(vehicle_id: str, variant: str = "") -> Vehicle:
    if str(vehicle_id)[:2] in MARKETS:
        return _world_vehicle(str(vehicle_id), variant)
    if not str(vehicle_id).isdigit():
        raise VehicleLookupError(f"'{vehicle_id}' is not a vehicle id")
    return _live_or_copy(lambda: _live_vehicle(vehicle_id, variant), lambda: _copy_vehicle(vehicle_id, variant),
                         year=str(vehicle_id)[:4] if len(str(vehicle_id)) == 8 else FIRST_LIVE_YEAR)  # 1978-83 ids: year + serial


def _world_vehicle(vehicle_id: str, variant: str) -> Vehicle:
    r = _world().get(vehicle_id)
    if not r:
        raise VehicleLookupError(f"there's no vehicle with id {vehicle_id}; look the car up again")
    per_100mi = lambda key: float(r[key]) * KM_PER_MI if r[key] else None
    mpg = lambda key: L_PER_100KM_PER_MPG / float(r[key]) if r[key] else None
    ev, market = r["kind"] == "EV", MARKETS[vehicle_id[:2]]
    figures = (dict(mpg_city=None, mpg_highway=None, mpg_combined=None, kwh_per_100mi_city=per_100mi("city"),
                    kwh_per_100mi_highway=per_100mi("highway"), kwh_per_100mi_combined=per_100mi("combined")) if ev
               else dict(mpg_city=mpg("city"), mpg_highway=mpg("highway"), mpg_combined=mpg("combined"), kwh_per_100mi_combined=per_100mi("ev_combined")))
    variant = variant or ", ".join(x for x in (r["variant"], market) if x)
    return Vehicle(id=vehicle_id, year=int(r["year"]), make=r["make"], model=r["model"], variant=variant, fuel_type=r["fuel"], kind=r["kind"],
                   range_mi=float(r["range_km"]) / KM_PER_MI if r["range_km"] else None, market=market, test=r["test"], rated=float(r["rated"]),
                   converted=float(r["combined"]), body=r["body"], weight_kg=float(r["weight_kg"]) if r["weight_kg"] else None, **figures)


def _copy_vehicle(vehicle_id: str, variant: str) -> Vehicle:
    r = _copy().get(str(vehicle_id))
    if not r:
        raise VehicleLookupError(f"Drive Well's copy of EPA's data has no vehicle with id {vehicle_id}, "
                                 "and fueleconomy.gov can't be reached")
    city, highway, combined = (float(r[k]) if r[k] else None for k in ("city", "highway", "combined"))
    figures = (dict(mpg_city=None, mpg_highway=None, mpg_combined=None, kwh_per_100mi_city=city,
                    kwh_per_100mi_highway=highway, kwh_per_100mi_combined=combined) if r["atvType"] == "EV"
               else dict(mpg_city=city, mpg_highway=highway, mpg_combined=combined))
    if r.get("ev_combined"):     # plug-in hybrid
        figures |= {f"kwh_per_100mi_{k}": float(r[f"ev_{k}"]) if r[f"ev_{k}"] else None for k in ("city", "highway", "combined")}
    miles = r.get("ev_range") if r["atvType"] == "Plug-in Hybrid" else r["range"]   # a plug-in's "range" is on gasoline
    return Vehicle(id=r["id"], year=int(r["year"]), make=r["make"], model=r["model"], variant=variant or r["trany"],
                   fuel_type=r["fuelType1"], kind=r["atvType"], vclass=r["VClass"],
                   range_mi=float(miles) if miles else None, split=r["split"], copy_date=r["as_of"] or None, **figures)


def _live_vehicle(vehicle_id: str, variant: str) -> Vehicle:
    d = http.get_json(f"{_base()}/vehicle/{vehicle_id}", timeout=LIVE_TIMEOUT_S, retries=1)
    if not d:
        raise VehicleLookupError(f"EPA has no vehicle with id {vehicle_id}")
    if not isinstance(d, dict):
        raise http.FetchError("fueleconomy.gov sent an unexpected response")

    def num(key: str) -> float | None:
        try:
            value = float(d.get(key))
        except (TypeError, ValueError):
            return None
        return value if value > 0 else None

    def range_mi(key: str) -> float | None:
        raw = d.get(key)
        if raw is None:
            return None
        try:
            value = float(raw)
        except (TypeError, ValueError):
            # Live EPA API returns strings like "29/30" for some plug-in hybrids.
            parts = [float(x) for x in re.findall(r"\d+(?:\.\d+)?", str(raw)) if float(x) > 0]
            if not parts:
                return None
            value = sum(parts) / len(parts)
        return value if value > 0 else None

    return Vehicle(
        id=str(vehicle_id), year=int(d.get("year") or 0), make=str(d.get("make") or ""),
        model=str(d.get("model") or ""), variant=variant or str(d.get("trany") or ""),
        fuel_type=str(d.get("fuelType1") or d.get("fuelType") or ""), kind=str(d.get("atvType") or ""),
        mpg_city=num("city08"), mpg_highway=num("highway08"), mpg_combined=num("comb08"),
        kwh_per_100mi_city=num("cityE"), kwh_per_100mi_highway=num("highwayE"),
        kwh_per_100mi_combined=num("combE"), vclass=str(d.get("VClass") or ""),
        range_mi=range_mi("rangeA" if d.get("atvType") == "Plug-in Hybrid" else "range"),
    )


def parse_car(text: str) -> tuple[int | None, str]:
    """'2020 Honda Civic' -> (2020, 'Honda Civic'); the year may also come last."""
    words = text.split()
    for i in (0, -1):
        if words and re.fullmatch(r"(19|20)\d\d", words[i]):
            return int(words.pop(i)), " ".join(words)
    return None, text.strip()


def split_make(year: int | str, text: str) -> tuple[str, str]:
    """'Land Rover Defender 110' -> ('Land Rover', 'Defender 110'), using the makes listed for that year."""
    all_makes = makes(year)
    by_norm = {norm(m): m for m in all_makes}
    words = text.split()
    for i in range(len(words), 0, -1):
        key = norm("".join(words[:i]))
        alias = MAKE_ALIASES.get(key)
        found = by_norm.get(key) or (by_norm.get(norm(alias)) if alias else None)
        if found:
            return found, " ".join(words[i:])
    raise NotListed(f"no make in '{text}' matches the {year} list", choices=all_makes)


def other_year(year: int, text: str) -> tuple[int, str, str] | None:
    """The closest year, at most MAX_YEARS_OFF away, whose lists have this make and model: (year, make, model)."""
    for y in sorted(range(year - MAX_YEARS_OFF, year + MAX_YEARS_OFF + 1), key=lambda y: (abs(y - year), y)):
        names = {norm(m): m for m in menu(str(y))}
        words = text.split()
        for i in range(len(words), 0, -1):
            key = norm("".join(words[:i]))
            make = names.get(key) or names.get(norm(MAKE_ALIASES.get(key, "")))
            found = rank_matches(" ".join(words[i:]), menu(str(y), make)) if make and words[i:] else []
            if found and y != year:
                return y, make, " ".join(words[i:])
    return None


def rank_matches(query: str, names: list[str]) -> list[str]:
    """Best tier of matches: exact, then prefix, then all words contained (spacing/punctuation ignored)."""
    q = norm(query)
    if not q:
        return []
    exact = [n for n in names if norm(n) == q]
    if exact:
        return exact
    prefix = [n for n in names if norm(n).startswith(q)]
    if prefix:
        return prefix
    words = [norm(w) for w in query.split() if norm(w)]
    return [n for n in names if all(w in norm(n) for w in words)]


def find_vehicle(year: int, make: str, model_query: str, option: str | None = None,
                 choose: Chooser | None = None) -> tuple[Vehicle, list[str]]:
    """Resolve a model name (and optional variant) to one vehicle. Returns (vehicle, notes)."""
    notes: list[str] = []
    all_models = models(year, make)
    if not all_models:
        raise NotListed(f"there are no {year} {make} models in the lists")
    matches = rank_matches(model_query, all_models) if model_query else all_models
    if not matches:
        raise NotListed(f"no {year} {make} model matches '{model_query}'", choices=all_models)
    if len(matches) == 1:
        model = matches[0]
    else:
        index = choose("model", matches) if choose else None
        if index is None:
            what = f"'{model_query}' matches" if model_query else "there are"
            raise VehicleLookupError(f"{what} several {year} {make} models; name one", choices=matches)
        model = matches[index]

    variants = options(year, make, model)
    if not variants:
        raise VehicleLookupError(f"no variants are listed for the {year} {make} {model}")
    if option:
        if option.isdigit() and 1 <= int(option) <= len(variants):
            picked = variants[int(option) - 1]
        else:
            hits = [v for v in variants if norm(option) == norm(v["text"])] or [v for v in variants if norm(option) in norm(v["text"])]
            if len(hits) != 1:
                raise VehicleLookupError(f"variant '{option}' matches {len(hits)} of the {year} {make} {model}'s variants",
                                         choices=[v["text"] for v in variants])
            picked = hits[0]
    elif len(variants) == 1:
        picked = variants[0]
    else:
        index = choose("variant", [v["text"] for v in variants]) if choose else None
        if index is None:
            picked = variants[0]
            notes.append(f"the {year} {make} {model} has {len(variants)} variants; used '{picked['text']}' "
                         "(pick another with --option)")
        else:
            picked = variants[index]
    return get_vehicle(picked["value"], picked["text"]), notes
