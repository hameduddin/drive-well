"""Fuel prices by country, region and grade. Each provider returns a FuelPrice for a grade, so prices compare
like for like across jurisdictions. The US comes from EIA; other countries from world_prices.py."""

from __future__ import annotations

import json
import math
import os
import re
import threading
from dataclasses import dataclass
from datetime import date, timedelta
from functools import lru_cache
from pathlib import Path
from typing import Any

from . import cache, config, fuels, http
from .fuels import Grade, Requirement
from .trouble import about
from .units import L_PER_GAL

L_PER_IMPGAL = 4.54609
CARB_USD_PER_100KCAL = 0.45
CARB_PRICE_SOURCE = "estimated cyclist carbs (bananas, oats & trail mix; enter your own price if you run on café croissants and energy gels)"

@dataclass(frozen=True)
class FuelPrice:
    amount: float
    currency: str
    unit: str                 # "gal", "impgal", "L", "kWh", "kcal" or "100kcal"
    source: str
    as_of: str | None = None
    grade: Grade | None = None
    reference: str | None = None

    @property
    def per_unit(self) -> float:
        """Per litre (fuel), per kWh (electric), or per kcal (carbs)."""
        return self.amount / {"gal": L_PER_GAL, "impgal": L_PER_IMPGAL, "100kcal": 100.0}.get(self.unit, 1.0)


@dataclass(frozen=True)
class OwnPrice:
    """A price you enter. Without a currency or unit it takes the place's own, or the result's when it's for the whole trip."""
    amount: float
    currency: str | None = None
    unit: str | None = None   # "gal", "impgal", "L", "kWh", "kcal" or "100kcal"
    fuel: str | None = None   # the kind it is for ("diesel", "carbs"), when that matters: comparing cars


EVERYWHERE = "ALL"            # the place of a price that holds for the whole trip
FUEL_WORDS = {"petrol": "gasoline", "gasoline": "gasoline", "diesel": "diesel", "lpg": "lpg", "cng": "cng", "e85": "e85", "carbs": "carbs"}
UNIT_NAMES = {"l": "L", "litre": "L", "liter": "L", "gal": "gal", "gallon": "gal", "usgal": "gal", "impgal": "impgal", "ukgal": "impgal", "kwh": "kWh",
              "kcal": "kcal", "100kcal": "100kcal", "cal": "kcal", "100cal": "100kcal"}
THOUSANDS_CURRENCIES = {"KRW", "JPY", "IDR", "VND", "COP", "CLP", "HUF", "ISK", "PYG", "IRR", "LBP", "LAK",
                        "UZS", "MMK", "MNT", "UGX", "TZS", "NGN", "PKR", "LKR", "KHR", "RWF", "GNF", "MGA",
                        "SLL", "CDF", "BIF", "KMF", "DJF", "ARS", "CRC", "IQD", "KPW", "SYP", "YER"}


def own(text) -> OwnPrice:
    """'1.79', '1.79 EUR/L', '1,799 EUR/L', '1,650 KRW/L', '3.49USD/gal', '6.90 GBP/impgal', '0.59 EUR/kWh' or '1.69 EUR/L diesel'."""
    if isinstance(text, OwnPrice):
        return text
    s = str(text)
    if re.search(r"^\s*[1-9]\d{0,2}(?:,\d{3}){2,}(?:\.\d+)?(?:\D|$)", s) or (
        re.search(r"^\s*[1-9]\d{0,2},\d{3}(?:\.\d+)(?:\D|$)", s)
    ):
        s = re.sub(r"(?<=\d),(?=\d{3}(?:\D|$))", "", s)
    elif re.search(r"^\s*[1-9]\d{0,2},\d{3}(?:\D|$)", s):
        m_cur = re.search(r"^\s*[1-9]\d{0,2},\d{3}\s*([A-Za-z]{3})\b", s)
        if m_cur and m_cur[1].upper() in THOUSANDS_CURRENCIES:
            s = re.sub(r"(?<=\d),(?=\d{3}(?:\D|$))", "", s)
        else:
            s = re.sub(r"^(\s*\d+),(\d{3})(?!\d)", r"\1.\2", s)
    else:
        s = re.sub(r"^(\s*\d+),(\d{1,3})(?!\d)", r"\1.\2", s)
    m = re.fullmatch(r"\s*(\d+(?:\.\d+)?|\.\d+)\s*([A-Za-z]{3})?\s*(?:(?:/|\bper\b)\s*(100\s*[A-Za-z]+|[A-Za-z]+))?(?:\s+(petrol|gasoline|diesel|lpg|cng|e85|carbs))?\s*",
                     s, re.I)
    code, unit, fuel = (m[2] or "", (m[3] or "").lower().replace(" ", ""), (m[4] or "").lower()) if m else ("", "", "")
    if code.lower() in FUEL_WORDS and not unit and not fuel:
        fuel, code = code.lower(), ""
    if not m or (unit and unit not in UNIT_NAMES) or code.lower() in UNIT_NAMES or code.lower() in FUEL_WORDS:
        raise ValueError(f"can't read the price '{text}' (use e.g. 1.79, '1.79 EUR/L', '3.49 USD/gal', '0.59 EUR/kWh' or '0.45 USD/100kcal'; units are L, gal, impgal, kWh and 100kcal)")
    if float(m[1]) <= 0:
        raise ValueError("prices must be positive")
    return OwnPrice(float(m[1]), code.upper() or None, UNIT_NAMES.get(unit), FUEL_WORDS.get(fuel))


def own_by_place(items, option: str) -> dict[str, OwnPrice]:
    """['DE=1.79 EUR/L', 'US-CA=4.89', 'DE=1.69 EUR/L diesel'] -> {"DE": price, "US-CA": price, "DE:diesel": price}"""
    out = {}
    for item in items:
        place, sep, value = str(item).partition("=")
        place = re.sub(r"^UK\b", "GB", place.strip().upper())
        if not sep or not re.fullmatch(r"ALL|[A-Z]{2}(-[A-Z0-9]{1,3})?", place):
            raise ValueError(f"{option} '{item}': use COUNTRY[-REGION]=PRICE, e.g. DE=1.79 or 'CA-BC=1.85 CAD/L'")
        with about(place=place):
            mine = own(value)
        out[place + (f":{mine.fuel}" if mine.fuel else "")] = mine
    return out


CHARGING = Path(__file__).with_name("data") / "charging_prices.json"


@lru_cache(maxsize=1)
def _charging_table() -> dict:
    return json.loads(CHARGING.read_text())


def public_charging(country: str | None) -> FuelPrice | None:
    """Typical price at public fast chargers (50 kW and up), from a dated built-in table; None when the country isn't in it."""
    row = _charging_table().get((country or "").upper())
    return FuelPrice(row["amount"], row["currency"], "kWh", row["source"], row["as_of"], None, row["reference"]) if row else None


def _eia_url() -> str:
    return config.env("EIA_URL", "https://api.eia.gov/v2/petroleum/pri/gnd/data/")


def _eia_power_url() -> str:
    return config.env("EIA_POWER_URL", "https://api.eia.gov/v2/electricity/retail-sales/data/")


EIA_KEYCHAIN_ITEM = "api-key.EIA"  # macOS keychain item tried when EIA_API_KEY isn't set
_eia_key_lock = threading.Lock()
_eia_key_cache: list[str] = []


def eia_key(explicit: str | None = None) -> str:
    """Your key (--eia-key, EIA_API_KEY, or the macOS keychain item api-key.EIA), else EIA's shared,
    heavily rate-limited DEMO_KEY."""
    if explicit:
        return explicit
    with _eia_key_lock:
        if not _eia_key_cache:
            found = config.secret("DRIVEWELL_EIA_KEY") or config.secret("EIA_API_KEY", EIA_KEYCHAIN_ITEM)
            item = os.environ.get("EIA_API_KEY_KEYCHAIN_ITEM", EIA_KEYCHAIN_ITEM)
            if found is None and item and config.keychain_transient_failure(item):
                return "DEMO_KEY"
            _eia_key_cache.append(found or "DEMO_KEY")
        return _eia_key_cache[0]


EIA_GRADE_PRODUCT = {"US-regular": "EPMR", "US-midgrade": "EPMM", "US-premium": "EPMP", "US-diesel": "EPD2D"}
EIA_STATES = {s: f"S{s}" for s in "CA CO FL MA MN NY OH TX WA".split()}
_REGIONS = {
    "R1X": "CT ME MA NH RI VT",             # New England
    "R1Y": "DE DC MD NJ NY PA",             # Central Atlantic
    "R1Z": "FL GA NC SC VA WV",             # Lower Atlantic
    "R20": "IL IN IA KS KY MI MN MO NE ND SD OH OK TN WI",  # Midwest
    "R30": "AL AR LA MS NM TX",             # Gulf Coast
    "R40": "CO ID MT UT WY",                # Rocky Mountain
    "R50": "AK AZ CA HI NV OR WA",          # West Coast
}
EIA_REGION_OF = {state: region for region, states in _REGIONS.items() for state in states.split()}


def eia_areas(state: str | None) -> list[str]:
    """Most specific EIA area first, falling back to the nation."""
    state = (state or "").upper()
    region = EIA_REGION_OF.get(state)
    areas = [EIA_STATES.get(state), region, "R10" if region and region.startswith("R1") else None, "NUS"]
    return [a for a in dict.fromkeys(areas) if a]


def _eia_rows(data: Any) -> list[dict]:
    if not isinstance(data, dict):
        raise http.FetchError("EIA sent an unexpected response")
    response = data.get("response")
    if not isinstance(response, dict):
        raise http.FetchError("EIA sent an unexpected response")
    rows = response.get("data")
    if not isinstance(rows, list):
        raise http.FetchError("EIA sent an unexpected response")
    return [r for r in rows if isinstance(r, dict)]


def eia_fuel_table(key: str | None = None, force: bool = False) -> dict:
    """Latest weekly price for every EIA area and grade, from one request (cached a day)."""
    def fetch():
        data = http.get_json(_eia_url(), {
            "api_key": eia_key(key), "frequency": "weekly", "data[0]": "value",
            "facets[product][]": list(EIA_GRADE_PRODUCT.values()),
            "start": (date.today() - timedelta(days=35)).isoformat(),
            "sort[0][column]": "period", "sort[0][direction]": "desc", "length": 5000,
        })
        table = {}
        for row in _eia_rows(data):
            k = f"{row.get('duoarea')}|{row.get('product')}"
            if k in table or row.get("value") in (None, ""):
                continue  # rows come newest first
            try:
                value = float(row["value"])
            except (TypeError, ValueError):
                continue
            if not math.isfinite(value) or value <= 0:
                continue
            table[k] = {"value": value, "period": row.get("period"),
                        "area": row.get("area-name") or row.get("duoarea")}
        if not table:
            raise http.FetchError("EIA returned no fuel prices")
        return table
    return cache.cached("eia-fuel", cache.DAY, fetch, force=force)


def eia_power_table(key: str | None = None, force: bool = False) -> dict:
    """Latest monthly residential electricity price (cents/kWh) by state, plus "US"."""
    def fetch():
        start = date.today().replace(day=1) - timedelta(days=430)
        data = http.get_json(_eia_power_url(), {
            "api_key": eia_key(key), "frequency": "monthly", "data[0]": "price",
            "facets[sectorid][]": "RES", "start": start.strftime("%Y-%m"),
            "sort[0][column]": "period", "sort[0][direction]": "desc", "length": 5000,
        })
        table = {}
        for row in _eia_rows(data):
            s = row.get("stateid")
            if not s or s in table or row.get("price") in (None, ""):
                continue
            try:
                value = float(row["price"])
            except (TypeError, ValueError):
                continue
            if not math.isfinite(value) or value <= 0:
                continue
            table[s] = {"value": value, "period": row.get("period"),
                        "name": row.get("stateDescription") or s}
        if not table:
            raise http.FetchError("EIA returned no electricity prices")
        return table
    return cache.cached("eia-electricity", 7 * cache.DAY, fetch, force=force)


def lookup(country: str | None, region: str | None, req: Requirement, *, preferred: str | None = None,
           key: str | None = None) -> FuelPrice | None:
    """Automatic price for this place and fuel, or None when no source covers it."""
    if req.kind == "carbs":
        return FuelPrice(CARB_USD_PER_100KCAL, "USD", "100kcal", CARB_PRICE_SOURCE, reference="usda-fooddata")
    country = (country or "").upper()
    if country == "US":
        if req.kind == "electricity":
            table = eia_power_table(key)
            row = table.get((region or "").upper()) or table.get("US")
            if not row:
                return None
            return FuelPrice(row["value"] / 100, "USD", "kWh",
                             f"EIA average residential electricity, {row['name']} (public chargers cost more)",
                             row["period"], None, "eia-electricity")
        grade = fuels.pick("US", req, preferred)
        product, remark = EIA_GRADE_PRODUCT.get(grade.id) if grade else None, ""
        if grade and not product:      # E15, for example: EIA has no average for it
            other = fuels.pick("US", req)
            product = EIA_GRADE_PRODUCT.get(other.id) if other else None
            remark = f"; this is the {other.name} price, as there's no average for {grade.name}" if product else ""
        if not product:
            return None
        table = eia_fuel_table(key)
        for area in eia_areas(region):
            row = table.get(f"{area}|{product}")
            if row:
                return FuelPrice(row["value"], "USD", "gal", f"EIA weekly retail average, {row['area']}{remark}",
                                 row["period"], grade, "eia-gasdiesel")
        return None
    from . import world_prices
    return world_prices.lookup(country, region, req, preferred)
