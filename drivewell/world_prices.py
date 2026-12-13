"""Fuel and electricity prices outside the US: official feeds for the EU, Great Britain, Canada and Western Australia,
and a dated built-in table (data/default_prices.json) where no feed can be read. Amounts are per litre or per kWh,
in local currency, with taxes."""

from __future__ import annotations

import csv
import html
import io
import json
import re
import statistics
from datetime import date, datetime
from functools import lru_cache
from pathlib import Path
from urllib.parse import unquote, urljoin
from xml.etree import ElementTree

from . import cache, config, fuels, http, xlsx
from .fuels import Requirement

DEFAULTS = Path(__file__).with_name("data") / "default_prices.json"

EU = {"Austria": "AT", "Belgium": "BE", "Bulgaria": "BG", "Croatia": "HR", "Cyprus": "CY", "Czechia": "CZ", "Denmark": "DK",
      "Estonia": "EE", "Finland": "FI", "France": "FR", "Germany": "DE", "Greece": "GR", "Hungary": "HU", "Ireland": "IE",
      "Italy": "IT", "Latvia": "LV", "Lithuania": "LT", "Luxembourg": "LU", "Malta": "MT", "Netherlands": "NL", "Poland": "PL",
      "Portugal": "PT", "Romania": "RO", "Slovakia": "SK", "Slovenia": "SI", "Spain": "ES", "Sweden": "SE"}
BULLETIN_PAGE = "https://energy.ec.europa.eu/data-and-analysis/weekly-oil-bulletin_en"
BULLETIN_COLUMNS = {"gasoline": "euro-super 95", "diesel": "gas oil automobile", "lpg": "gpl pour moteur"}

UK_CONTENT = "https://www.gov.uk/api/content/government/statistics/weekly-road-fuel-prices"

STATCAN = "https://www150.statcan.gc.ca/t1/wds/rest/getDataFromCubePidCoordAndLatestNPeriods"
STATCAN_TABLE = 18100001
STATCAN_CITIES = {2: "NL", 3: "PE", 4: "NS", 5: "NB", 6: "QC", 7: "QC", 8: "ON", 9: "ON", 10: "ON", 11: "MB", 12: "SK",
                  13: "SK", 14: "AB", 15: "AB", 16: "BC", 17: "BC", 18: "YT", 19: "NT"}
STATCAN_FUELS = {"CA-regular": (2, 1), "CA-premium": (4, 3), "CA-diesel": (6, 5)}      # self service first, else full service

FUELWATCH = "https://www.fuelwatch.wa.gov.au/fuelwatch/fuelWatchRSS"
FUELWATCH_PRODUCTS = {"AU-ulp91": 1, "AU-pulp95": 2, "AU-diesel": 4, "AU-lpg": 5, "AU-pulp98": 6}

EUROSTAT = "https://ec.europa.eu/eurostat/api/dissemination/statistics/1.0/data/nrg_pc_204"
EUROSTAT_CODES = {"EL": "GR"}


def oil_bulletin(force: bool = False) -> dict:
    """EU Weekly Oil Bulletin: {"date", "prices": {country: {"gasoline"|"diesel"|"lpg": EUR per litre}}}."""
    def fetch():
        page = http.get_bytes(BULLETIN_PAGE).decode("utf-8", "replace")
        links = [html.unescape(x) for x in re.findall(r'href="([^"]+)"', page)]
        link = next((x for x in links if re.search(r"prices with taxes.*\.xlsx", unquote(x), re.I)), None)
        if not link:
            raise http.FetchError("the EU oil bulletin page has no prices-with-taxes file")
        return _bulletin(http.get_bytes(urljoin(BULLETIN_PAGE, link)))
    return cache.cached("eu-oil-bulletin", cache.DAY, fetch, force=force)


def _bulletin(data: bytes) -> dict:
    try:
        table = xlsx.rows(data)
    except ValueError as e:
        raise http.FetchError(f"the EU oil bulletin file can't be read: {e}") from e
    if len(table) < 3 or not table[0] or not table[1] or "EUR" not in str(table[0][0]).upper() or not isinstance(table[1][0], float):
        raise http.FetchError("the EU oil bulletin file has an unexpected layout")
    heads = [re.sub(r"\s+", " ", str(x or "")).strip().lower() for x in table[0]]
    columns = {}
    for kind, start in BULLETIN_COLUMNS.items():
        i = next((i for i, text in enumerate(heads) if text.startswith(start)), None)
        if i is not None and i < len(table[1]) and str(table[1][i]).strip().lower() == "1000 l":
            columns[kind] = i
    out: dict[str, dict] = {}
    for row in table[2:]:
        code = EU.get(str(row[0] or "").strip())
        if code:
            found = {k: row[i] / 1000 for k, i in columns.items() if i < len(row) and isinstance(row[i], float) and row[i] > 0}
            if found:
                out[code] = found
    if len(out) < 20:
        raise http.FetchError("the EU oil bulletin file has an unexpected layout")
    return {"date": xlsx.day(table[1][0]).isoformat(), "prices": out}


def uk_pump(force: bool = False) -> dict:
    """UK weekly average: {"date", "prices": {"GB-e10", "GB-diesel": GBP per litre}}."""
    def fetch():
        raw = http.get_json(UK_CONTENT)
        details = raw.get("details") if isinstance(raw, dict) else None
        files = details.get("attachments") if isinstance(details, dict) else None
        sheets = [f for f in (files or []) if isinstance(f, dict) and f.get("content_type") == "text/csv" and f.get("url")]
        if not sheets:
            raise http.FetchError("gov.uk lists no road fuel price file")
        newest = max(sheets, key=lambda f: max([int(y) for y in re.findall(r"20\d\d", f.get("title") or "")] or [0]))
        rows = list(csv.reader(io.StringIO(http.get_bytes(newest["url"]).decode("utf-8-sig", "replace"))))
        try:
            petrol = next(i for i, h in enumerate(rows[0]) if h.startswith("ULSP") and "pump price" in h.lower())
            diesel = next(i for i, h in enumerate(rows[0]) if h.startswith("ULSD") and "pump price" in h.lower())
            last = max((r for r in rows[1:] if len(r) > diesel and r[petrol].strip()), key=lambda r: datetime.strptime(r[0].strip(), "%d/%m/%Y"))
            return {"date": datetime.strptime(last[0].strip(), "%d/%m/%Y").date().isoformat(),
                    "prices": {"GB-e10": float(last[petrol]) / 100, "GB-diesel": float(last[diesel]) / 100}}
        except (StopIteration, ValueError, IndexError) as e:
            raise http.FetchError("the gov.uk road fuel price file has an unexpected layout") from e
    return cache.cached("uk-fuel", cache.DAY, fetch, force=force)


def canada_pump(force: bool = False) -> dict:
    """Statistics Canada monthly averages: {"date": "YYYY-MM", "prices": {province or "CA": {grade id: CAD per litre}}}.
    A province with several surveyed cities gets their plain average."""
    def fetch():
        ask = [{"productId": STATCAN_TABLE, "coordinate": f"{city}.{fuel}" + ".0" * 8, "latestN": 3}
               for city in STATCAN_CITIES for both in STATCAN_FUELS.values() for fuel in both]
        seen: dict[tuple[int, int], tuple[str, float]] = {}
        raw_items = http.post_json(STATCAN, ask, timeout=60)
        if not isinstance(raw_items, list):
            raise http.FetchError("Statistics Canada returned an unexpected response")
        for item in raw_items:
            found = item.get("object") if isinstance(item, dict) and item.get("status") == "SUCCESS" else None
            if not isinstance(found, dict):
                continue
            points = []
            for p in found.get("vectorDataPoint") or []:
                if not isinstance(p, dict) or p.get("value") in (None, ""):
                    continue
                try:
                    ref = str(p["refPer"])[:7]
                    val = float(p["value"])
                except (KeyError, TypeError, ValueError):
                    continue
                if ref and val > 0:
                    points.append((ref, val))
            if points:
                try:
                    city, fuel = (int(x) for x in str(found["coordinate"]).split(".")[:2])
                except (KeyError, TypeError, ValueError):
                    continue
                seen[city, fuel] = max(points)
        if not seen:
            raise http.FetchError("Statistics Canada returned no fuel prices")
        latest = max(month for month, _ in seen.values())
        out: dict[str, dict] = {}
        for grade, both in STATCAN_FUELS.items():
            by_province: dict[str, list[float]] = {}
            for city, province in STATCAN_CITIES.items():
                hit = next((seen[city, f] for f in both if seen.get((city, f), ("", 0))[0] == latest), None)
                if hit:
                    by_province.setdefault(province, []).append(hit[1] / 100)
            for province, values in by_province.items():
                out.setdefault(province, {})[grade] = statistics.mean(values)
            if by_province:
                out.setdefault("CA", {})[grade] = statistics.mean(v for values in by_province.values() for v in values)
        return {"date": latest, "prices": out}
    return cache.cached("statcan-fuel", cache.DAY, fetch, force=force)


def western_australia(grade_id: str, force: bool = False) -> dict | None:
    """FuelWatch: today's middle price across the state's stations, {"date", "price": AUD per litre, "stations"}."""
    product = FUELWATCH_PRODUCTS.get(grade_id)
    if not product:
        return None

    def fetch():
        raw = http.get_bytes(FUELWATCH, {"Product": product})
        if b"<!DOCTYPE" in raw[:2000].upper():
            raise http.FetchError("FuelWatch sent something other than its price feed")
        try:
            items = list(ElementTree.fromstring(raw.decode("utf-8-sig", "replace")).iter("item"))
            values = [float(i.findtext("price") or "nan") for i in items]
            days = [i.findtext("date") or "" for i in items]
        except (ElementTree.ParseError, ValueError) as e:
            raise http.FetchError("FuelWatch's price feed can't be read") from e
        values = [v for v in values if v > 0]
        if not values:
            raise http.FetchError("FuelWatch returned no prices")
        return {"date": max(days), "price": statistics.median(values) / 100, "stations": len(values)}
    return cache.cached(f"fuelwatch-{product}", cache.DAY / 2, fetch, force=force)


def household_power(force: bool = False) -> dict:
    """Eurostat household electricity, all taxes included: {country: {"value": EUR per kWh, "period"}}."""
    def fetch():
        data = http.get_json(EUROSTAT, {"format": "JSON", "lang": "EN", "unit": "KWH", "tax": "I_TAX", "currency": "EUR",
                                        "nrg_cons": "KWH2500-4999", "lastTimePeriod": 4}, timeout=60) or {}
        try:
            places = data["dimension"]["geo"]["category"]["index"]
            times = data["dimension"]["time"]["category"]["index"]
            if data["id"][-2:] != ["geo", "time"] or any(n != 1 for n in data["size"][:-2]):
                raise KeyError("layout")
            out = {}
            for geo, i in places.items():
                points = [(t, data["value"].get(str(i * len(times) + j))) for t, j in times.items()]
                known = [(t, v) for t, v in points if v]
                if known and len(geo) == 2 and geo not in ("EA", "UK"):      # Eurostat's UK figures stopped in 2020
                    out[EUROSTAT_CODES.get(geo, geo)] = {"value": float(max(known)[1]), "period": max(known)[0]}
        except (KeyError, TypeError, AttributeError, ValueError) as e:
            raise http.FetchError("Eurostat's answer has an unexpected layout") from e
        if not out:
            raise http.FetchError("Eurostat returned no electricity prices")
        return out
    return cache.cached("eurostat-electricity", 7 * cache.DAY, fetch, force=force)


@lru_cache(maxsize=1)
def _defaults() -> dict:
    return json.loads(DEFAULTS.read_text())


def _built_in(kind: str, country: str, region: str | None, today: date | None = None) -> dict | None:
    if kind == "fuel" and country == "AU" and config.is_public():
        return None
    table = _defaults()[kind]
    local = f"{country}-{region}"
    row = table[local] if local in table else table.get(country)
    if isinstance(row, dict) and row.get("reference") == "aip-weekly" and config.is_public():
        return None
    if not isinstance(row, list):
        return row
    today = (today or date.today()).isoformat()      # prices set in advance for fixed periods
    return next((r for r in row if r["from"] <= today <= r["to"]), row[-1] if today > row[-1]["to"] else row[0])


def _typical(country: str) -> dict | None:
    """For an unknown province or state: the plain average of those with a price, saying so."""
    rows = [r for place, r in _defaults()["electricity"].items() if place.startswith(f"{country}-") and r]
    if not rows:
        return None
    return {**rows[0], "amount": round(statistics.mean(r["amount"] for r in rows), 4), "as_of": min(r["as_of"] for r in rows),
            "source": f"plain average of {len(rows)} regions, as this one isn't known; {rows[0]['source']}"}


def _match(country: str, req: Requirement, preferred: str | None, known: dict[str, float]):
    """(grade to buy, its price, remark). When the wanted grade has no average, the next grade up that has one."""
    grade = fuels.pick(country, req, preferred)
    if not grade:
        return None
    if grade.id in known:
        return grade, known[grade.id], ""
    priced = [g for g in fuels.grades(country) if g.kind == grade.kind and g.id in known]
    up = [g for g in priced if (g.octane_ron or 0) >= (grade.octane_ron or 0)]
    if up:
        best = min(up, key=lambda g: g.octane_ron or 0)
        if fuels.named(country, req, preferred):      # you chose it, so keep it
            return grade, known[best.id], f"; this is the {best.name} price, as there's no average for {grade.name}"
        return best, known[best.id], "" if best.octane_ron == grade.octane_ron else f"; no average for {grade.name}, so this is the next grade up"
    if priced:
        best = max(priced, key=lambda g: g.octane_ron or 0)
        return grade, known[best.id], f"; this is the {best.name} price, as there's no average for {grade.name}, which costs more"
    return None


def lookup(country: str, region: str | None, req: Requirement, preferred: str | None = None):
    """A prices.FuelPrice, or None when no source covers this place and fuel."""
    from .prices import FuelPrice
    region = (region or "").upper() or None
    if req.kind == "electricity":
        row = _built_in("electricity", country, region) or (None if region else _typical(country))
        if row:
            return FuelPrice(row["amount"], row["currency"], "kWh", row["source"], row["as_of"], None, row["reference"])
        if country in EU.values() or country in ("NO", "IS", "LI", "CH", "AL", "BA", "GE", "MD", "ME", "MK", "RS", "TR", "UA", "XK"):
            hit = household_power().get(country)
            if hit:
                return FuelPrice(hit["value"], "EUR", "kWh", "Eurostat average household electricity, with taxes (public chargers cost more)",
                                 hit["period"], None, "eurostat-electricity")
        return None

    source = currency = reference = when = None
    known: dict[str, float] = {}
    if country in EU.values():
        data = oil_bulletin()
        mine = data["prices"].get(country, {})
        known = {g.id: mine[g.kind] for g in fuels.grades(country) if g.kind in mine and (g.kind != "gasoline" or g.ron == 95)}
        source, currency, reference, when = "EU Weekly Oil Bulletin, national average", "EUR", "eu-oil-bulletin", data["date"]
    elif country == "GB":
        data = uk_pump()
        known, when = data["prices"], data["date"]
        source, currency, reference = "UK government weekly average", "GBP", "uk-desnz-fuel"
    elif country == "CA":
        data = canada_pump()
        where = region if region in data["prices"] else "CA"
        known, when = data["prices"][where], data["date"]
        source, currency, reference = f"Statistics Canada monthly average, {'Canada' if where == 'CA' else where}", "CAD", "statcan-fuel"
    elif country == "AU" and region == "WA":
        wanted = fuels.pick(country, req, preferred)
        ids = [wanted.id] if wanted and wanted.id in FUELWATCH_PRODUCTS else [g.id for g in fuels.grades(country) if wanted and g.kind == wanted.kind]
        for gid in ids:
            hit = western_australia(gid)
            if hit:
                known[gid], when = hit["price"], hit["date"]
        source, currency, reference = "FuelWatch, middle price in Western Australia", "AUD", "fuelwatch-wa"
    else:
        row = _built_in("fuel", country, region)
        if row:
            known, when = row["prices"], row["as_of"]
            source, currency, reference = row["source"], row["currency"], row["reference"]
    found = _match(country, req, preferred, known) if known else None
    if not found:
        return None
    grade, amount, remark = found
    return FuelPrice(amount, currency, "L", source + remark, when, grade, reference)


def road_charge(country: str | None, fuel: str, plug_in: bool) -> dict | None:
    """A per-km road charge that pump or electricity prices leave out (New Zealand), or None."""
    row = _defaults()["road_charges"].get(country or "")
    kind = "plug-in hybrid" if plug_in and fuel != "diesel" else fuel
    if not row or kind not in row["per_1000_km"]:
        return None
    return {"per_1000_km": row["per_1000_km"][kind], **{k: row[k] for k in ("currency", "name", "as_of", "reference")}}


def age_days(as_of: str | None, today: date | None = None) -> int | None:
    """Days since the end of the day or month a price is for; None for other periods."""
    m = re.fullmatch(r"(\d{4})-(\d{2})(?:-(\d{2}))?", as_of or "")
    if not m:
        return None
    y, mo = int(m[1]), int(m[2])
    end = date(y, mo, int(m[3])) if m[3] else date.fromordinal(date(y + mo // 12, mo % 12 + 1, 1).toordinal() - 1)
    return ((today or date.today()) - end).days
