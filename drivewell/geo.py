"""Geocoding with OpenRouteService Pelias (when keyed) or OpenStreetMap Nominatim/Photon. Routing lives in drivewell.routing."""

from __future__ import annotations

import hashlib
import json
import re
import time
from dataclasses import dataclass, replace

from . import cache, config, http

KEEP_S = 30 * cache.DAY      # Nominatim's policy: keep answers instead of asking again. (http.py limits the rate.)
_cache: dict[str, "Place"] = {}
_COORDS = re.compile(r"^\s*(-?\d{1,2}(?:\.\d+)?)\s*,\s*(-?\d{1,3}(?:\.\d+)?)\s*$")


class GeoError(LookupError):
    pass


@dataclass(frozen=True)
class Place:
    query: str
    name: str                       # short, e.g. "Boston, Massachusetts"
    address: str                    # Nominatim's display name without the county
    lat: float
    lon: float
    country_code: str | None = None  # ISO 3166-1 alpha-2, lower case
    country_name: str | None = None
    region_code: str | None = None   # ISO 3166-2 subdivision without the country, e.g. "MA"
    precision: str = "area"          # "address" (house number), "place" (a named spot), "street", "area" or "point"
    note: str | None = None          # what the user should know about the match


def _nominatim() -> str:
    return config.env("NOMINATIM_URL", "https://nominatim.openstreetmap.org").rstrip("/")


def _ors_geocode_base() -> str:
    explicit = config.env("ORS_GEOCODE_URL")
    if explicit:
        return explicit.rstrip("/")
    ors_url = config.env("ORS_URL")
    if ors_url:
        base = ors_url.rstrip("/")
        if base.endswith("/openrouteservice"):
            return f"{base[:-len('/openrouteservice')]}/pelias/v1"
        return f"{base}/geocode"
    return "https://api.heigit.org/pelias/v1"


# ISO 3166-1 alpha-3 -> alpha-2 (Pelias returns country_a as alpha-3 like "USA", "CAN", "GBR")
_ISO3_TO_ISO2: dict[str, str] = {
    "ABW": "aw", "AFG": "af", "AGO": "ao", "AIA": "ai", "ALA": "ax", "ALB": "al", "AND": "ad", "ARE": "ae",
    "ARG": "ar", "ARM": "am", "ASM": "as", "ATA": "aq", "ATF": "tf", "ATG": "ag", "AUS": "au", "AUT": "at",
    "AZE": "az", "BDI": "bi", "BEL": "be", "BEN": "bj", "BES": "bq", "BFA": "bf", "BGD": "bd", "BGR": "bg",
    "BHR": "bh", "BHS": "bs", "BIH": "ba", "BLM": "bl", "BLR": "by", "BLZ": "bz", "BMU": "bm", "BOL": "bo",
    "BRA": "br", "BRB": "bb", "BRN": "bn", "BTN": "bt", "BVT": "bv", "BWA": "bw", "CAF": "cf", "CAN": "ca",
    "CCK": "cc", "CHE": "ch", "CHL": "cl", "CHN": "cn", "CIV": "ci", "CMR": "cm", "COD": "cd", "COG": "cg",
    "COK": "ck", "COL": "co", "COM": "km", "CPV": "cv", "CRI": "cr", "CUB": "cu", "CUW": "cw", "CXR": "cx",
    "CYM": "ky", "CYP": "cy", "CZE": "cz", "DEU": "de", "DJI": "dj", "DMA": "dm", "DNK": "dk", "DOM": "do",
    "DZA": "dz", "ECU": "ec", "EGY": "eg", "ERI": "er", "ESH": "eh", "ESP": "es", "EST": "ee", "ETH": "et",
    "FIN": "fi", "FJI": "fj", "FLK": "fk", "FRA": "fr", "FRO": "fo", "FSM": "fm", "GAB": "ga", "GBR": "gb",
    "GEO": "ge", "GGY": "gg", "GHA": "gh", "GIB": "gi", "GIN": "gn", "GLP": "gp", "GMB": "gm", "GNB": "gw",
    "GNQ": "gq", "GRC": "gr", "GRD": "gd", "GRL": "gl", "GTM": "gt", "GUF": "gf", "GUM": "gu", "GUY": "gy",
    "HKG": "hk", "HMD": "hm", "HND": "hn", "HRV": "hr", "HTI": "ht", "HUN": "hu", "IDN": "id", "IMN": "im",
    "IND": "in", "IOT": "io", "IRL": "ie", "IRN": "ir", "IRQ": "iq", "ISL": "is", "ISR": "il", "ITA": "it",
    "JAM": "jm", "JEY": "je", "JOR": "jo", "JPN": "jp", "KAZ": "kz", "KEN": "ke", "KGZ": "kg", "KHM": "kh",
    "KIR": "ki", "KNA": "kn", "KOR": "kr", "KWT": "kw", "LAO": "la", "LBN": "lb", "LBR": "lr", "LBY": "ly",
    "LCA": "lc", "LIE": "li", "LKA": "lk", "LSO": "ls", "LTU": "lt", "LUX": "lu", "LVA": "lv", "MAC": "mo",
    "MAF": "mf", "MAR": "ma", "MCO": "mc", "MDA": "md", "MDG": "mg", "MDV": "mv", "MEX": "mx", "MHL": "mh",
    "MKD": "mk", "MLI": "ml", "MLT": "mt", "MMR": "mm", "MNE": "me", "MNG": "mn", "MNP": "mp", "MOZ": "mz",
    "MRT": "mr", "MSR": "ms", "MTQ": "mq", "MUS": "mu", "MWI": "mw", "MYS": "my", "MYT": "yt", "NAM": "na",
    "NCL": "nc", "NER": "ne", "NFK": "nf", "NGA": "ng", "NIC": "ni", "NIU": "nu", "NLD": "nl", "NOR": "no",
    "NPL": "np", "NRU": "nr", "NZL": "nz", "OMN": "om", "PAK": "pk", "PAN": "pa", "PCN": "pn", "PER": "pe",
    "PHL": "ph", "PLW": "pw", "PNG": "pg", "POL": "pl", "PRI": "pr", "PRK": "kp", "PRT": "pt", "PRY": "py",
    "PSE": "ps", "PYF": "pf", "QAT": "qa", "REU": "re", "ROU": "ro", "RUS": "ru", "RWA": "rw", "SAU": "sa",
    "SDN": "sd", "SEN": "sn", "SGP": "sg", "SGS": "gs", "SHN": "sh", "SJM": "sj", "SLB": "sb", "SLE": "sl",
    "SLV": "sv", "SMR": "sm", "SOM": "so", "SPM": "pm", "SRB": "rs", "SSD": "ss", "STP": "st", "SUR": "sr",
    "SVK": "sk", "SVN": "si", "SWE": "se", "SWZ": "sz", "SXM": "sx", "SYC": "sc",
    "SYR": "sy", "TCA": "tc", "TCD": "td", "TGO": "tg", "THA": "th", "TJK": "tj", "TKL": "tk", "TKM": "tm",
    "TLS": "tl", "TON": "to", "TTO": "tt", "TUN": "tn", "TUR": "tr", "TUV": "tv", "TWN": "tw", "TZA": "tz",
    "UGA": "ug", "UKR": "ua", "UMI": "um", "URY": "uy", "USA": "us", "UZB": "uz", "VAT": "va", "VCT": "vc",
    "VEN": "ve", "VGB": "vg", "VIR": "vi", "VNM": "vn", "VUT": "vu", "WLF": "wf", "WSM": "ws", "XKX": "xk",
    "YEM": "ye", "ZAF": "za", "ZMB": "zm", "ZWE": "zw",
}


def _iso2(raw: str | None) -> str | None:
    code = str(raw or "").strip().upper()
    if len(code) == 2:
        return "gb" if code == "UK" else code.lower()
    if len(code) == 3:
        return _ISO3_TO_ISO2.get(code)
    return None


def _ors_ask(path: str, params: dict, *, timeout: float = 15, retries: int | None = None):
    key = config.ors_key()
    url = f"{_ors_geocode_base()}/{path}"
    cache_key = "ors-place-" + hashlib.sha1(json.dumps([url, params], sort_keys=True).encode()).hexdigest()[:20]
    return cache.cached(
        cache_key,
        KEEP_S,
        lambda: http.get_json(
            url,
            params,
            timeout=timeout,
            retries=retries,
            headers={"Authorization": key, "Accept": "application/json, application/geo+json"},
        ),
    )


def _ors_place(query: str, feature: dict) -> Place:
    p = feature.get("properties") or {}
    coords = (feature.get("geometry") or {}).get("coordinates") or []
    lon, lat = float(coords[0]), float(coords[1])
    code = _iso2(p.get("country_code") or p.get("country_a"))
    house = str(p.get("housenumber") or "").strip() or None
    street = str(p.get("street") or "").strip() or None
    name = str(p.get("name") or "").strip() or None
    layer = str(p.get("layer") or "").strip().lower()
    town = str(p.get("locality") or p.get("localadmin") or p.get("borough") or p.get("neighbourhood") or "").strip() or None
    region = str(p.get("region") or "").strip() or None
    country = str(p.get("country") or "").strip() or None
    postcode = str(p.get("postalcode") or "").strip() or None
    county = str(p.get("county") or "").strip() or None

    line = street
    if house:
        if street:
            line = f"{house} {street}" if (code or "") in NUMBER_FIRST else f"{street} {house}"
        else:
            line = house

    if house:
        precision = "address"
    elif layer == "street":
        precision = "street"
    elif layer in ("locality", "localadmin", "county", "macrocounty", "region", "macroregion", "country", "dependency", "borough", "neighbourhood"):
        precision = "area"
    elif layer == "venue":
        precision = "place"
    else:
        precision = "area" if (not street and not name) else "place"

    if house and line:
        first = name if (name and name.lower() != line.lower() and layer == "venue") else line
    else:
        first = name or line or town or region or country or query

    parts = [first]
    if line and line.lower() != first.lower():
        parts.append(line)
    for part in (town, region, postcode, country):
        if part and part.lower() not in {x.lower() for x in parts}:
            parts.append(part)
    address = ", ".join(parts)
    if county and county.lower() not in {(town or "").lower(), (region or "").lower(), first.lower()}:
        address = ", ".join(seg for seg in address.split(", ") if seg.lower() != county.lower())

    area = (region or country) if precision == "area" else (town or region or country)
    short = f"{first}, {area}" if area and area.lower() != first.lower() else first

    raw_reg = str(p.get("region_a") or "").strip().upper()
    if "-" in raw_reg:
        raw_reg = raw_reg.split("-", 1)[1]
    region_code = raw_reg if 1 <= len(raw_reg) <= 4 else None
    note = _missing_number(query, street or first, postcode) if precision == "street" else None
    return Place(
        query=query,
        name=short,
        address=address,
        lat=round(lat, 6),
        lon=round(lon, 6),
        country_code=code,
        country_name=country,
        region_code=region_code,
        precision=precision,
        note=note,
    )


def _key(lat: float, lon: float) -> str:
    return f"{lat:.6f},{lon:.6f}"


def _remember(key: str, place: Place) -> Place:
    if len(_cache) > 2000:
        _cache.clear()
    _cache[key] = place
    return place


def _ask(path: str, params: dict):
    params = {**params, "format": "jsonv2", "addressdetails": 1, "accept-language": config.env("LANG", "en")}
    url = f"{_nominatim()}/{path}"
    key = "place-" + hashlib.sha1(json.dumps([url, params], sort_keys=True).encode()).hexdigest()[:20]
    return cache.cached(key, KEEP_S, lambda: http.get_json(url, params))


def _missing_number(query: str, street: str, postcode: str | None) -> str | None:
    """A note when someone asked for a house number and only the street was found."""
    words = re.sub(re.escape(street), " ", query, flags=re.I).replace(str(postcode or " "), " ")
    if not re.search(r"\b\d+[a-z]?\b", words, re.I):
        return None
    return f"OpenStreetMap doesn't have the house number in '{query}', so this uses a point on {street}"


def _without_county(display: str, addr: dict) -> str:
    """Counties (and the districts between them and the state) only lengthen an address; a place that is one keeps its name."""
    drop = {addr[k] for k in ("county", "state_district") if addr.get(k)} - {addr.get(k) for k in ("city", "town", "village", "hamlet", "state")}
    first, *rest = display.split(", ")
    return ", ".join([first, *(x for x in rest if x not in drop)])


def _told_apart(places: list["Place"]) -> list["Place"]:
    """The same place listed twice counts once; different places with the same address get their position added."""
    out: list[Place] = []
    for p in places:
        if not any(o.address == p.address and abs(o.lat - p.lat) < 0.25 and abs(o.lon - p.lon) < 0.25 for o in out):
            out.append(p)
    spot = lambda p: f"{abs(p.lat):.1f}°{'N' if p.lat >= 0 else 'S'} {abs(p.lon):.1f}°{'E' if p.lon >= 0 else 'W'}"
    return [replace(p, address=f"{p.address} ({spot(p)})") if sum(o.address == p.address for o in out) > 1 else p for p in out]


def _place(query: str, r: dict) -> Place:
    addr = r.get("address") or {}
    display = _without_county(str(r.get("display_name") or query), addr)
    first = display.split(", ")[0]
    house, road, kind = addr.get("house_number"), addr.get("road"), r.get("category")
    if house:
        precision = "address"
    elif kind == "highway" or r.get("addresstype") == "road":
        precision = "street"
    elif kind in (None, "boundary", "place", "landuse"):
        precision = "area"
    else:
        precision = "place"
    area = addr.get("state") or addr.get("country")
    if precision != "area":      # a street or building is easier to recognise with its town
        area = next((addr[k] for k in ("city", "town", "village", "hamlet", "municipality", "suburb") if addr.get(k)), area)
    if house and road and not r.get("name"):
        first = f"{house} {road}" if display.find(house) <= display.find(road) else f"{road} {house}"
    note = _missing_number(query, road or first, addr.get("postcode")) if precision == "street" else None
    iso = str(addr.get("ISO3166-2-lvl4") or "")
    return Place(
        query=query, name=f"{first}, {area}" if area and area != first else first, address=display,
        lat=round(float(r["lat"]), 6), lon=round(float(r["lon"]), 6),
        country_code=(addr.get("country_code") or "").lower() or None, country_name=addr.get("country"),
        region_code=iso.split("-", 1)[1] if "-" in iso else None, precision=precision, note=note,
    )


def _coordinates(text: str) -> tuple[float, float] | None:
    m = _COORDS.match(text)
    if not m:
        return None
    lat, lon = float(m[1]), float(m[2])
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise GeoError(f"'{text.strip()}' is not a valid latitude,longitude")
    return lat, lon


def search(query: str, *, limit: int = 6, box: tuple[float, float, float, float] | None = None) -> list[Place]:
    """Matches for an address or place name, best first. `box` (west, south, east, north) prefers places inside it.
    For searches a person asks for: Nominatim's policy forbids calling it on every keystroke."""
    q = query.strip()
    if not q:
        return []
    point = _coordinates(q)
    if point:
        return [reverse(*point)]
    if config.ors_key():
        params: dict = {"text": q, "size": limit}
        if box:
            params.update({
                "boundary.rect.min_lon": f"{box[0]:.4f}",
                "boundary.rect.min_lat": f"{box[1]:.4f}",
                "boundary.rect.max_lon": f"{box[2]:.4f}",
                "boundary.rect.max_lat": f"{box[3]:.4f}",
            })
        data = _ors_ask("search", params) or {}
        found = _told_apart([_ors_place(q, f) for f in data.get("features") or [] if isinstance(f, dict)])
        return [_remember(_key(p.lat, p.lon), p) for p in found]
    params = {"q": q, "limit": limit}
    if box:
        params["viewbox"] = ",".join(f"{x:.4f}" for x in box)
    found = _told_apart([_place(q, r) for r in _ask("search", params) or []])
    return [_remember(_key(p.lat, p.lon), p) for p in found]      # choosing one sends back its coordinates


NUMBER_FIRST = set("us ca gb au nz ie fr lu in za sg my ph th hk il".split())      # "10 Downing Street", not "Hauptstraße 10"
SUGGEST_PAUSE_S = 60.0
_suggestions: dict[tuple, list[Place]] = {}
_suggest_down_until = 0.0


def _photon() -> str:
    return config.env("PHOTON_URL", "https://photon.komoot.io").rstrip("/")


def suggest(text: str, near: tuple[float, float] | None = None, limit: int = 6) -> list[Place]:
    """Suggestions while someone types, from OpenRouteService Pelias (when keyed) or Photon. `near` (lat, lon) is preferred.
    The public server asks for light use: callers wait for a pause in typing, answers are kept, and errors pause the look-ups."""
    global _suggest_down_until
    q = " ".join(text.split())
    ors_k = config.ors_key()
    if len(q) < 3 or (not ors_k and _photon() == "off") or _COORDS.match(q):
        return []
    key = ("ors" if ors_k else "photon", q.lower(), near and (round(near[0], 1), round(near[1], 1)))
    if key in _suggestions:
        return _suggestions[key]
    if time.monotonic() < _suggest_down_until:
        raise http.FetchError("address suggestions are paused for a minute")
    try:
        if ors_k:
            params: dict = {"text": q, "size": limit}
            if near:
                params |= {"focus.point.lat": f"{near[0]:.2f}", "focus.point.lon": f"{near[1]:.2f}"}
            data = http.get_json(
                f"{_ors_geocode_base()}/autocomplete",
                params,
                timeout=6,
                retries=1,
                headers={"Authorization": ors_k, "Accept": "application/json, application/geo+json"},
            )
            found = [_ors_place(q, f) for f in (data or {}).get("features") or [] if isinstance(f, dict)]
        else:
            lang = config.env("LANG", "en")[:2]
            params = {"q": q, "limit": limit, **({"lang": lang} if lang in ("en", "de", "fr") else {})}
            if near:
                params |= {"lat": f"{near[0]:.1f}", "lon": f"{near[1]:.1f}"}      # a rough position is enough
            data = http.get_json(f"{_photon()}/api/", params, timeout=6, retries=1)
            found = [_suggested(q, f) for f in (data or {}).get("features") or []]
    except (http.FetchError, KeyError, TypeError, ValueError, AttributeError) as e:
        _suggest_down_until = time.monotonic() + SUGGEST_PAUSE_S
        raise http.FetchError("address suggestions aren't available right now") from e
    out = [_remember(_key(p.lat, p.lon), p) for p in _told_apart(found)]
    if len(_suggestions) > 2000:
        _suggestions.clear()
    _suggestions[key] = out
    return out


def _suggested(query: str, feature: dict) -> Place:
    p = feature["properties"]
    lon, lat = feature["geometry"]["coordinates"][:2]
    code = str(p.get("countrycode") or "").lower()
    name, street, house, kind = p.get("name"), p.get("street"), p.get("housenumber"), p.get("type")
    line = street
    if house:
        line = f"{house} {street}" if street and code in NUMBER_FIRST else f"{street} {house}" if street else str(house)
    town = p.get("city") or p.get("district") or p.get("locality")      # never the county
    first = name or line or town or p.get("state") or p.get("country") or query
    parts = [first, line, town, p.get("state"), p.get("postcode"), p.get("country")]
    precision = ("address" if house else "street" if kind == "street" else
                 "area" if kind in ("district", "city", "county", "state", "country", "locality") else "place")
    area = (p.get("state") or p.get("country")) if precision == "area" else town or p.get("state") or p.get("country")
    return Place(query=query, name=f"{first}, {area}" if area and area != first else str(first),
                 address=", ".join(dict.fromkeys(str(x) for x in parts if x)), lat=round(float(lat), 6), lon=round(float(lon), 6),
                 country_code=code or None, country_name=p.get("country"), precision=precision,
                 note=_missing_number(query, str(first), p.get("postcode")) if precision == "street" else None)


def region_of(place: Place) -> str | None:
    """The state or province of a place that came without one (Photon has names, not codes)."""
    if place.region_code or not place.country_code:
        return place.region_code
    try:
        if config.ors_key():
            data = _ors_ask("reverse", {"point.lon": f"{place.lon:.6f}", "point.lat": f"{place.lat:.6f}", "size": 1}) or {}
            feats = data.get("features") or []
            return _ors_place("", feats[0]).region_code if feats else None
        return _place("", {"lat": place.lat, "lon": place.lon, **(_ask("reverse", {"lat": place.lat, "lon": place.lon, "zoom": 10}) or {})}).region_code
    except http.FetchError:
        return None


def reverse(lat: float, lon: float) -> Place:
    """The address nearest to a point. The point itself is kept, and is still usable when no address is found."""
    if not _coordinates(f"{lat:.6f},{lon:.6f}"):
        raise GeoError("latitude and longitude must be numbers")
    key = _key(lat, lon)
    if key in _cache:
        return _cache[key]
    plain = Place(key, f"{lat:.4f}, {lon:.4f}", f"{lat:.6f}, {lon:.6f}", round(lat, 6), round(lon, 6), precision="point")
    if config.ors_key():
        try:
            data = _ors_ask("reverse", {"point.lon": f"{lon:.6f}", "point.lat": f"{lat:.6f}", "size": 1}) or {}
        except http.FetchError:
            return plain
        feats = data.get("features") or []
        if not feats or not isinstance(feats[0], dict):
            return _remember(key, plain)
        found = _ors_place(key, feats[0])
        return _remember(key, replace(found, lat=round(lat, 6), lon=round(lon, 6), note=None))
    try:
        r = _ask("reverse", {"lat": f"{lat:.6f}", "lon": f"{lon:.6f}", "zoom": 18})
    except http.FetchError:
        return plain      # not remembered, so the next try can still find it
    if not isinstance(r, dict) or not r.get("display_name"):
        return _remember(key, plain)
    return _remember(key, replace(_place(key, {**r, "lat": lat, "lon": lon}), note=None))


def geocode(query: str) -> Place:
    """Turn 'Boston, MA', a street address, or 'lat,lon' into a Place."""
    q = query.strip()
    point = _coordinates(q)
    if point:
        return reverse(*point)
    key = q.lower()
    if key in _cache:
        return _cache[key]
    if config.ors_key():
        data = _ors_ask("search", {"text": q, "size": 5}) or {}
        feats = [f for f in (data.get("features") or []) if isinstance(f, dict)]
        if not feats:
            raise GeoError(f"couldn't find a place called '{q}'; check the spelling, leave out any flat or suite number, "
                           "or give its latitude,longitude")
        return _remember(key, _ors_place(q, feats[0]))
    results = _ask("search", {"q": q, "limit": 1})
    if not results:
        raise GeoError(f"couldn't find a place called '{q}'; check the spelling, leave out any flat or suite number, "
                       "or give its latitude,longitude")
    return _remember(key, _place(q, results[0]))
