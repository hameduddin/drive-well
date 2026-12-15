"""Unit conversions and money formatting."""

from __future__ import annotations

import re

L_PER_GAL = 3.785411784  # US gallon
KM_PER_MI = 1.609344


def mpg_to_l100km(mpg: float) -> float:
    """US miles per gallon -> litres per 100 km (the conversion is its own inverse)."""
    return 100 * L_PER_GAL / (KM_PER_MI * mpg)


l100km_to_mpg = mpg_to_l100km

_EURO = "at be cy de ee es fi fr gr hr ie it lt lu lv mt nl pt si sk".split()
COUNTRY_CURRENCY = {
    **{c: "EUR" for c in _EURO},
    "us": "USD", "ca": "CAD", "mx": "MXN", "gb": "GBP", "ch": "CHF", "no": "NOK", "se": "SEK",
    "dk": "DKK", "pl": "PLN", "cz": "CZK", "hu": "HUF", "au": "AUD", "nz": "NZD", "jp": "JPY",
    "in": "INR", "za": "ZAR", "br": "BRL", "ae": "AED", "tr": "TRY", "kr": "KRW", "sg": "SGD",
    "bg": "EUR", "ro": "RON", "is": "ISK", "li": "CHF", "cn": "CNY", "hk": "HKD", "id": "IDR", "il": "ILS", "my": "MYR", "ph": "PHP", "th": "THB",
}
for _code, _places in {      # the rest of the world, ISO 4217
    "AFN": "AF", "XCD": "AG DM GD KN LC MS VC", "ALL": "AL", "AMD": "AM", "AOA": "AO", "ARS": "AR",
    "USD": "AS EC GU MP PR SV TC TL VG VI", "AWG": "AW", "AZN": "AZ", "BAM": "BA", "BBD": "BB", "BDT": "BD",
    "XOF": "BF BJ CI GW ML NE SN TG", "BHD": "BH", "BIF": "BI", "BMD": "BM", "BND": "BN", "BOB": "BO", "BSD": "BS", "BTN": "BT",
    "BWP": "BW", "BYN": "BY", "BZD": "BZ", "CDF": "CD", "XAF": "CF CG CM GA GQ TD", "NZD": "CK", "CLP": "CL", "COP": "CO", "CRC": "CR",
    "CUP": "CU", "CVE": "CV", "DJF": "DJ", "DOP": "DO", "DZD": "DZ", "EGP": "EG", "ERN": "ER", "ETB": "ET", "FJD": "FJ", "FKP": "FK",
    "DKK": "FO GL", "GEL": "GE", "EUR": "AD GF GP MC ME MQ PM RE SM VA XK YT", "GHS": "GH", "GIP": "GI", "GMD": "GM", "GNF": "GN",
    "GTQ": "GT", "GYD": "GY", "HNL": "HN", "HTG": "HT", "IQD": "IQ", "IRR": "IR", "JMD": "JM", "JOD": "JO", "KES": "KE", "KGS": "KG",
    "KHR": "KH", "AUD": "KI NR", "KMF": "KM", "KPW": "KP", "KWD": "KW", "KYD": "KY", "KZT": "KZ", "LAK": "LA", "LBP": "LB",
    "LKR": "LK", "LRD": "LR", "LSL": "LS", "LYD": "LY", "MAD": "MA EH", "MDL": "MD", "MGA": "MG", "MKD": "MK", "MMK": "MM",
    "MNT": "MN", "MOP": "MO", "MRU": "MR", "MUR": "MU", "MVR": "MV", "MWK": "MW", "MZN": "MZ", "NAD": "NA", "XPF": "NC PF WF",
    "NGN": "NG", "NIO": "NI", "NPR": "NP", "OMR": "OM", "PAB": "PA", "PEN": "PE", "PGK": "PG", "PKR": "PK", "ILS": "PS", "PYG": "PY",
    "QAR": "QA", "RSD": "RS", "RUB": "RU", "RWF": "RW", "SAR": "SA", "SBD": "SB", "SCR": "SC", "SDG": "SD", "SHP": "SH", "SLE": "SL",
    "SOS": "SO", "SRD": "SR", "SSP": "SS", "STN": "ST", "SYP": "SY", "SZL": "SZ", "TJS": "TJ", "TMT": "TM", "TND": "TN", "TOP": "TO",
    "TTD": "TT", "TWD": "TW", "TZS": "TZ", "UAH": "UA", "UGX": "UG", "UYU": "UY", "UZS": "UZ", "VES": "VE", "VND": "VN", "VUV": "VU",
    "WST": "WS", "YER": "YE", "ZMW": "ZM", "ZWG": "ZW",
}.items():
    COUNTRY_CURRENCY.update(dict.fromkeys(_places.lower().split(), _code))
_SYMBOLS = {"NZD": "NZ$", "USD": "$", "EUR": "€", "GBP": "£", "JPY": "¥", "INR": "₹", "CAD": "CA$", "AUD": "A$"}


_LENGTH = {"km": 1.0, "kilometre": 1.0, "kilometres": 1.0, "kilometer": 1.0, "kilometers": 1.0,
           "mi": KM_PER_MI, "mile": KM_PER_MI, "miles": KM_PER_MI}
_SPEED = {"kmh": 1.0, "km/h": 1.0, "kph": 1.0, "mph": KM_PER_MI}
_WEIGHT = {"kg": 1.0, "kgs": 1.0, "lb": 0.45359237, "lbs": 0.45359237,
           "st": 6.35029318, "stone": 6.35029318, "stones": 6.35029318,
           "t": 1000.0, "tonne": 1000.0, "tonnes": 1000.0}
KG_PER_LB = 0.45359237
KG_PER_ST = 6.35029318
_SIZE = {"m": 1.0, "ft": 0.3048, "feet": 0.3048}
KINDS = {"distance": (_LENGTH, "km"), "speed": (_SPEED, "km/h"), "weight": (_WEIGHT, "kg"), "size": (_SIZE, "m")}


def parse_temperature(text: str, units: str | None = None) -> float:
    """'20F', '-5C', '68 °F' or a bare number in the trip's units -> degrees Celsius."""
    m = re.fullmatch(r"\s*([+-]?\d+(?:\.\d+)?)\s*(?:°|deg)?\s*([cCfF]?)\s*", uncomma(str(text)))
    if not m:
        raise ValueError(f"can't read the temperature '{text}' (use e.g. 20F or -5C)")
    value, unit = float(m.group(1)), m.group(2).lower()
    if not unit:
        if units not in ("us", "metric"):
            raise ValueError(f"add a unit to the temperature '{text}': F or C")
        unit = "f" if units == "us" else "c"
    celsius = (value - 32) / 1.8 if unit == "f" else value
    if not -60 <= celsius <= 60:
        raise ValueError(f"'{text}' is not a plausible outside temperature")
    return celsius


EXAMPLES = {"distance": "mi or km", "speed": "mph or kmh", "weight": "kg, lb or st", "size": "ft or m"}


def uncomma(text: str) -> str:
    """'1,200km' -> '1200km', '20,5C' -> '20.5C'"""
    text = re.sub(r"(?<=\d),(?=\d{3}(\D|$))", "", text) if re.search(r"^\D*\d{1,3}(,\d{3})+(\D|$)", text) else text
    return re.sub(r"(?<=\d),(?=\d{1,2}(\D|$))", ".", text)


def parse_quantity(text: str | float, kind: str, units: str | None = None, *, allow_zero: bool = False) -> float:
    """'412mi' -> km, '65mph' -> km/h, '3500lb' or '12st' -> kg, '13.5ft' -> m. A bare number uses the display
    units (us: mi, mph, lb, ft; metric: km, km/h, kg, m) and needs them to be known."""
    table, base = KINDS[kind]
    s = uncomma(str(text).strip().lower().replace(" ", ""))
    m = re.fullmatch(r"(\d+(?:\.\d+)?)([a-z/]*)", s)
    if not m:
        raise ValueError(f"can't read the {kind} '{text}' (use a number with {EXAMPLES[kind]})")
    value, unit = float(m[1]), m[2]
    if not unit:
        if units not in ("us", "metric"):
            raise ValueError(f"'{text}': add a unit, {EXAMPLES[kind]}, or pass --units")
        unit = {"distance": ("mi", "km"), "speed": ("mph", "kmh"), "weight": ("lb", "kg"), "size": ("ft", "m")}[kind][units == "metric"]
    if unit not in table:
        raise ValueError(f"'{text}': unknown unit '{unit}' (use {', '.join(table)})")
    if not value and not allow_zero:
        raise ValueError(f"the {kind} must be more than 0")
    return value * table[unit]


def format_mass(kg: float, unit: str = "kg") -> str:
    """Format a mass in kg as kg, lb, or st (stone)."""
    u = (unit or "kg").strip().lower()
    if u in ("lb", "lbs"):
        val = kg / KG_PER_LB
        return f"{val:,.0f} lb" if abs(val) >= 10 else f"{val:.1f} lb"
    if u in ("st", "stone", "stones"):
        val = kg / KG_PER_ST
        return f"{val:.1f} st"
    return f"{kg:,.0f} kg" if abs(kg) >= 10 else f"{kg:.1f} kg"


def currency_for(country_code: str | None) -> str | None:
    return COUNTRY_CURRENCY.get((country_code or "").lower())


def money(amount: float, currency: str | None, digits: int = 2) -> str:
    value = round(amount, digits)
    if value == 0:
        value = 0.0
    sign = "-" if value < 0 else ""
    num = f"{abs(value):,.{digits}f}"
    symbol = _SYMBOLS.get((currency or "").upper())
    if symbol:
        return f"{sign}{symbol}{num}"
    return f"{sign}{num} {currency}" if currency else f"{sign}{num}"
