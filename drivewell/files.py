"""Trip files: a trip's settings as TOML, YAML or JSON, and lists of stops as CSV, TOML, YAML, JSON, GPX, KML/KMZ, map URLs or plain text.

A trip file holds the options of 'drivewell estimate' by name (dashes as underscores), the stops, and one or more cars:

    round_trip = true
    depart = "2026-12-20 07:30"

    [[stops]]
    place = "Vancouver, British Columbia"
    [[stops]]
    place = "Calgary, Alberta"
    at = "51.0447,-114.0719"      # optional: the exact spot
    time = "2h"                   # optional: time spent there

    [[cars]]                      # the first is the trip's car, the others are for 'drivewell compare'
    car = "2020 Honda Civic 4Dr"

API keys are never written, and are left out when a file has one.
"""

from __future__ import annotations

import csv
import io
import json
import math
import re
import xml.etree.ElementTree as ET
import zipfile
import zlib
from datetime import date, datetime, time

from . import integrations, yamlite
from .trouble import about

FORMATS = ("toml", "yaml", "json")
MAX_STOPS = 50           # each one is looked up with the shared OpenStreetMap servers, which forbid bulk look-ups
MAX_CARS = 8
MAX_TEXT = 256 * 1024
BOM = chr(0xFEFF)        # some programs start text files with this invisible character
FIGURES = ("mpg", "mpg_imp", "l100km", "kwh100km")
CAR_REPLACE = ("car", "vehicle_id", "preset", "make")
CAR_FIELDS = ("car", "id", "option", "name", "preset", *FIGURES, "adjust", "fuel", "price", "tank",
              "battery_health", "charge_kw", "charge_price", "start_charge", "vehicle_weight",
              "passengers", "passenger_weight", "cargo", "payload")
SECRET = ("eia_key",)
NOT_SETTINGS = ("json", "command", "func", "config", "save_config", "stops_file", "optimize_stops", "stations", "cars")
TEXT = (*FORMATS, "csv", "txt", "gpx", "kml", "kmz")
_FORBIDDEN_XML_RE = re.compile(r"<!\s*(?:DOCTYPE|ENTITY)\b", re.IGNORECASE)


# ---- reading

def format_of(name: str, text: str = "") -> str:
    """From the file's name, or else from what's in it."""
    ending = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    known = {"yml": "yaml", "geojson": "json", "tsv": "csv"}.get(ending, ending)
    if known in TEXT:
        return known
    head = text.lstrip()[:2048].lower()
    if head.startswith("<"):
        if "<gpx" in head:
            return "gpx"
        if "<kml" in head:
            return "kml"
    if re.search(r"^\s*(\[\[?[A-Za-z][\w.-]*\]\]?\s*(#.*)?|[\w-]+\s*=\s*\S.*)$", text, re.M):
        return "toml"
    if text.lstrip()[:1] in ("{", "["):
        return "json"
    if re.search(r"^(-\s+\S|[\w-]+:(\s|$))", text, re.M):
        return "yaml"
    return "csv" if re.search(r"[,;\t]", text) else "txt"


def _decode_text(data: bytes) -> str:
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return data.decode("utf-16", "replace")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("cp1252", "replace")      # older Excel


def _check_xml_safe(text: str) -> None:
    if _FORBIDDEN_XML_RE.search(text):
        raise ValueError("XML files with DOCTYPE or ENTITY declarations are not allowed")


def _decode_kmz(data: bytes) -> str:
    """Extract the KML document from a KMZ archive with bounded decompression and no XML entity declarations."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            kml_entries = [
                info for info in zf.infolist()
                if not info.is_dir()
                and info.filename.lower().endswith(".kml")
                and not info.filename.startswith("__MACOSX/")
            ]
            if not kml_entries:
                raise ValueError("the KMZ file does not contain a KML document")
            kml_entries.sort(key=lambda i: (i.filename.lower() != "doc.kml", "/" in i.filename, i.filename.lower()))
            info = kml_entries[0]
            if info.file_size > MAX_TEXT:
                raise ValueError(f"the KML inside the KMZ is too large (over {MAX_TEXT // 1024} kB)")
            with zf.open(info) as member:
                raw = member.read(MAX_TEXT + 1)
    except (zipfile.BadZipFile, zipfile.LargeZipFile, RuntimeError, NotImplementedError, zlib.error, EOFError):
        raise ValueError("the KMZ file couldn't be read (encrypted, damaged, or unsupported ZIP format)") from None
    if len(raw) > MAX_TEXT:
        raise ValueError(f"the KML inside the KMZ is too large (over {MAX_TEXT // 1024} kB)")
    text = _decode_text(raw)
    _check_xml_safe(text)
    return text


def decode(data: bytes) -> str:
    """The text of a file, whichever of the usual encodings it was saved in (including KMZ archives)."""
    if len(data) > MAX_TEXT:
        raise ValueError(f"the file is too large (over {MAX_TEXT // 1024} kB)")
    if data.startswith(b"PK\x03\x04"):
        return _decode_kmz(data)
    return _decode_text(data)


def parse(text: str, fmt: str):
    if fmt == "yaml":
        return yamlite.loads(text)
    if fmt == "json":
        try:
            return json.loads(text)
        except json.JSONDecodeError as e:
            raise ValueError(f"the JSON can't be read: {e.msg} on line {e.lineno}") from None
        except RecursionError:
            raise ValueError("the JSON is nested too deeply") from None
    try:
        import tomllib
    except ImportError:
        raise ValueError("reading TOML needs Python 3.11 or newer; use YAML or JSON") from None
    try:
        return _plain(tomllib.loads(text))
    except (tomllib.TOMLDecodeError, RecursionError) as e:
        raise ValueError(f"the TOML can't be read: {e}") from None


def _plain(x):
    """TOML's own dates and times as the text our options take."""
    if isinstance(x, dict):
        return {k: _plain(v) for k, v in x.items()}
    if isinstance(x, list):
        return [_plain(v) for v in x]
    if isinstance(x, datetime):
        return x.isoformat(" ", "minutes")
    return x.isoformat() if isinstance(x, (date, time)) else x


def read(text: str, name: str = "") -> dict:
    """Any supported file: {"kind": "trip" or "stops", "trip": {...}, "notes": [...]}"""
    text = text.removeprefix(BOM)
    if not text.strip():
        raise ValueError("the file is empty")
    if len(text) > MAX_TEXT:
        raise ValueError(f"the file is too large (over {MAX_TEXT // 1024} kB)")
    if integrations.is_map_url(text):
        return integrations.parse_map_url(text)
    fmt = format_of(name, text)
    if fmt == "gpx":
        stops = _from_gpx(text)
    elif fmt in ("kml", "kmz"):
        stops = _from_kml(text)
    elif fmt in ("csv", "txt"):
        stops = _from_csv(text) if fmt == "csv" else _from_lines(text)
    else:
        data = parse(text, fmt)
        if isinstance(data, dict) and data.get("type") == "FeatureCollection":
            stops = _from_geojson(data)
        elif isinstance(data, list):
            stops = [_stop(x) for x in data]
        elif isinstance(data, dict):
            trip, notes = check(data)
            return {"kind": "stops" if set(trip) == {"stops"} else "trip", "trip": trip, "notes": notes}
        else:
            raise ValueError("this doesn't look like a trip file or a list of stops")
    return {"kind": "stops", "trip": {"stops": _limited(stops)}, "notes": []}


def check(data: dict) -> tuple[dict, list[str]]:
    """A trip file's content in its standard shape, and notes about what was left out."""
    data = {str(k).strip().replace("-", "_"): v for k, v in data.items()}
    data.pop("drivewell", None)     # the file's version
    data.pop("tripfuel", None)      # legacy trip files from before the rename
    notes = []
    if any([data.pop(k, None) for k in SECRET]):
        notes.append("the file holds an API key, which was ignored: keep keys in your keychain or environment")
    stops = next((data.pop(k) for k in ("stops", "destinations", "places", "waypoints") if k in data), [])
    cars = data.pop("cars", [])
    if not isinstance(stops, list) or not isinstance(cars, list):
        raise ValueError("'stops' and 'cars' must be lists")
    own = {k: data.pop(k) for k in ("car", "id", "vehicle_id", "option", "name", "preset", *FIGURES, "fuel", "adjust") if k in data}
    if own and cars:
        raise ValueError("give the car either by itself or under 'cars', not both")
    cars = cars or ([own] if own else [])      # a single car may stand by itself
    if len(cars) > MAX_CARS:
        raise ValueError(f"at most {MAX_CARS} cars can be compared")
    allowed = options()
    unknown = [k for k in data if k not in allowed]
    if unknown:
        raise ValueError(f"unknown setting{'s' if len(unknown) > 1 else ''} in the file: {', '.join(unknown)}")
    out = {}
    for k, v in data.items():
        if v is None or v == "" or v == []:
            continue
        if isinstance(allowed[k], list):
            if isinstance(v, dict) or (isinstance(v, list) and any(isinstance(x, (dict, list)) for x in v)):
                raise ValueError(f"'{k}' must be a list")
            out[k] = [str(x) for x in (v if isinstance(v, list) else [v])]
        else:
            if isinstance(v, (dict, list)):
                raise ValueError(f"'{k}' takes a single value")
            out[k] = v
    if stops:
        out["stops"] = _limited([_stop(x) for x in stops])
    if cars:
        out["cars"] = [car_entry(c) for c in cars]
    if not out:
        raise ValueError("the file has no stops, car or settings in it")
    return out, notes


def options() -> dict:
    """What may stand in a trip file besides the stops and the cars: the estimate command's options, with their defaults."""
    from . import cli
    skip = {"stops", "car", "vehicle_id", "year", "make", "model", "option", "preset", *FIGURES, "fuel", "adjust", *NOT_SETTINGS, *SECRET}
    return {k: v for k, v in vars(cli._parser().parse_args(["estimate"])).items() if k not in skip}


def car_entry(c: dict | str) -> dict:
    """One car: {"car": "2020 Honda Civic 4Dr", ...}, or the short text form, "2020 Honda Civic 4Dr; adjust=-8; name=Ours"."""
    if isinstance(c, str):
        first, *rest = (x.strip() for x in c.split(";"))
        c = {}
        for part in filter(None, [first if re.match(r"[a-z_0-9-]+\s*=", first) else f"car={first}", *rest]):
            key, sep, value = part.partition("=")
            if not sep:
                raise ValueError(f"car '{first}': after ';' give settings like option=2 or adjust=-8")
            c[key.strip()] = value.strip()
    if not isinstance(c, dict):
        raise ValueError("each car must be a name or a set of settings")
    c = {str(k).strip().replace("-", "_"): v for k, v in c.items() if v is not None and v != ""}
    if "vehicle_id" in c:
        c["id"] = c.pop("vehicle_id")
    unknown = [k for k in c if k not in CAR_FIELDS]
    if unknown:
        raise ValueError(f"unknown car setting '{unknown[0]}' (use {', '.join(CAR_FIELDS)})")
    if not any(c.get(k) for k in ("car", "id", "preset", *FIGURES)):
        raise ValueError("each car needs a name like '2020 Honda Civic', a preset, or a figure like l100km=7")
    return c


# ---- stops

ALIASES = {"place": "place address destination location stop where waypoint fulladdress query", "name": "name label title",
           "street": "street streetaddress road", "city": "city town municipality suburb", "state": "state province region territory",
           "postcode": "postcode zip zipcode postalcode", "country": "country countrycode", "at": "at coordinates latlon latlng position",
           "lat": "lat latitude y", "lon": "lon lng long longitude x", "time": "time stay duration stoptime timethere minutes"}
FIELD_OF = {alias: field for field, aliases in ALIASES.items() for alias in aliases.split()}
letters = lambda x: re.sub(r"[^a-z]", "", str(x).lower())


def _stop(x) -> dict:
    if isinstance(x, dict):
        return _from_fields({letters(k): v for k, v in x.items()})
    if isinstance(x, list) and len(x) == 2 and all(_number(v) is not None for v in x):
        return {"place": f"{x[0]},{x[1]}"}
    if x is None or isinstance(x, (list, bool)) or not str(x).strip():
        raise ValueError(f"can't read the stop {json.dumps(x, default=str)}")
    return {"place": str(x).strip()}


def _number(x) -> float | None:
    try:
        value = float(x)
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) else None


def _from_fields(row: dict) -> dict:
    """A stop from named fields. Others are ignored, counties too: they aren't needed to find a place."""
    got = {}
    for key, value in row.items():
        field = FIELD_OF.get(key)
        if field and value is not None and str(value).strip():
            got.setdefault(field, value if isinstance(value, list) else str(value).strip())
    parts = [got[k] for k in ("street", "city", "state", "postcode", "country") if k in got]
    first = got.get("place") or (got.get("name") if "street" not in got else None)
    place = ", ".join([*([first] if first else []), *(p for p in parts if not first or p.lower() not in first.lower())])
    at = got.get("at")
    if "lat" in got and "lon" in got:
        at = [got["lat"], got["lon"]]
    if at is not None:
        lat, lon = (at if isinstance(at, list) else str(at).split(","))[:2] if isinstance(at, list) and len(at) == 2 or str(at).count(",") == 1 else (None, None)
        lat, lon = _number(lat), _number(lon)
        if lat is None or lon is None or not (-90 <= lat <= 90 and -180 <= lon <= 180):
            raise ValueError(f"'{at}' is not a latitude and longitude")
        at = f"{lat:.6f},{lon:.6f}"
    if not (place or at):
        raise ValueError(f"a stop has no place: {json.dumps(row, default=str, ensure_ascii=False)[:120]}")
    out = {"place": place or at}
    if at:
        out["at"] = at
    if got.get("time", "0") not in ("0", "0.0"):
        out["time"] = got["time"]
    return out


def _from_lines(text: str) -> list[dict]:
    lines = (re.sub(r"^\s*(?:[-*•]|\d+[.)])\s+", "", line).strip() for line in text.splitlines())
    return [{"place": x} for x in lines if x and not x.startswith("#")]


def _from_csv(text: str) -> list[dict]:
    """With a heading row, its columns are matched by name. Without one, each row is one place, its cells joined."""
    lines = [x for x in text.splitlines() if x.strip()]
    sep = max(";\t,", key=lambda c: lines[0].count(c))
    try:
        rows = [[c.strip() for c in row] for row in csv.reader(io.StringIO("\n".join(lines)), delimiter=sep, skipinitialspace=True)]
    except csv.Error as e:
        raise ValueError(f"the CSV can't be read: {e}") from None
    heads = [letters(c) for c in rows[0]]
    known = sum(h in FIELD_OF for h in heads)
    if not known or known < len([h for h in heads if h]) / 2 or any(re.search(r"\d", c) for c, h in zip(rows[0], heads) if h not in FIELD_OF):
        return [{"place": ", ".join(c for c in row if c)} for row in rows if any(row)]
    out = []
    for n, row in enumerate(rows[1:], 2):
        if any(row):
            try:
                out.append(_from_fields(dict(zip(heads, row))))
            except ValueError as e:
                raise ValueError(f"row {n}: {e}") from None
    return out


def _from_geojson(data: dict) -> list[dict]:
    out = []
    for f in data.get("features") or []:
        try:
            if f["geometry"]["type"] == "Point":
                lon, lat = f["geometry"]["coordinates"][:2]
                out.append(_from_fields({**{letters(k): v for k, v in (f.get("properties") or {}).items()}, "lat": lat, "lon": lon}))
        except (KeyError, TypeError, AttributeError):
            raise ValueError("the GeoJSON can't be read: a point has no coordinates") from None
    return out


def _xml_tag(el: ET.Element) -> str:
    return el.tag.rsplit("}", 1)[-1].lower()


def _xml_child_text(el: ET.Element, name: str) -> str:
    for child in el:
        if _xml_tag(child) == name and child.text and child.text.strip():
            return child.text.strip()
    return ""


def _parse_xml(text: str, label: str) -> ET.Element:
    _check_xml_safe(text)
    try:
        return ET.fromstring(text)
    except ET.ParseError as e:
        raise ValueError(f"the {label} can't be read: {e}") from None


def _gpx_stop(el: ET.Element, fallback_name: str = "") -> dict:
    lat, lon = _number(el.attrib.get("lat")), _number(el.attrib.get("lon"))
    if lat is None or lon is None or not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise ValueError("the GPX file has a point with invalid coordinates")
    at = f"{lat:.6f},{lon:.6f}"
    name = _xml_child_text(el, "name") or fallback_name or at
    return {"place": name, "at": at}


def _from_gpx(text: str) -> list[dict]:
    root = _parse_xml(text, "GPX")
    if _xml_tag(root) != "gpx":
        raise ValueError("the file is XML, not a GPX document")
    rtepts = [el for el in root.iter() if _xml_tag(el) == "rtept"]
    if rtepts:
        return [_gpx_stop(el) for el in rtepts]
    wpts = [el for el in root.iter() if _xml_tag(el) == "wpt"]
    if wpts:
        return [_gpx_stop(el) for el in wpts]
    # Track-only GPX: take the start and end endpoints of each track.
    out: list[dict] = []
    trks = [el for el in root.iter() if _xml_tag(el) == "trk"]
    for trk in trks:
        trk_name = _xml_child_text(trk, "name")
        pts = [el for el in trk.iter() if _xml_tag(el) == "trkpt"]
        if not pts:
            continue
        if len(pts) == 1:
            out.append(_gpx_stop(pts[0], trk_name))
        else:
            out.append(_gpx_stop(pts[0], f"{trk_name} (start)" if trk_name else ""))
            out.append(_gpx_stop(pts[-1], f"{trk_name} (end)" if trk_name else ""))
    return out


def _kml_coord_pairs(text: str) -> list[tuple[float, float]]:
    pairs: list[tuple[float, float]] = []
    for token in (text or "").split():
        parts = token.split(",")
        if len(parts) < 2:
            continue
        lon, lat = _number(parts[0]), _number(parts[1])
        if lat is None or lon is None or not (-90 <= lat <= 90 and -180 <= lon <= 180):
            raise ValueError("the KML file has a point with invalid coordinates")
        pairs.append((lat, lon))
    return pairs


def _from_kml(text: str) -> list[dict]:
    root = _parse_xml(text, "KML")
    if _xml_tag(root) != "kml":
        raise ValueError("the file is XML, not a KML document")
    points: list[dict] = []
    line_endpoints: list[dict] = []
    for pm in root.iter():
        if _xml_tag(pm) != "placemark":
            continue
        name = _xml_child_text(pm, "name") or _xml_child_text(pm, "address")
        for sub in pm.iter():
            tag = _xml_tag(sub)
            if tag == "point":
                pairs = _kml_coord_pairs(_xml_child_text(sub, "coordinates"))
                if pairs:
                    lat, lon = pairs[0]
                    at = f"{lat:.6f},{lon:.6f}"
                    points.append({"place": name or at, "at": at})
            elif tag == "linestring":
                pairs = _kml_coord_pairs(_xml_child_text(sub, "coordinates"))
                if len(pairs) == 1:
                    at = f"{pairs[0][0]:.6f},{pairs[0][1]:.6f}"
                    line_endpoints.append({"place": name or at, "at": at})
                elif len(pairs) >= 2:
                    at0 = f"{pairs[0][0]:.6f},{pairs[0][1]:.6f}"
                    at1 = f"{pairs[-1][0]:.6f},{pairs[-1][1]:.6f}"
                    line_endpoints.append({"place": f"{name} (start)" if name else at0, "at": at0})
                    line_endpoints.append({"place": f"{name} (end)" if name else at1, "at": at1})
    return points or line_endpoints


def _limited(stops: list[dict]) -> list[dict]:
    if not stops:
        raise ValueError("no stops found in the file")
    if len(stops) > MAX_STOPS:
        raise ValueError(f"{len(stops)} stops are too many: at most {MAX_STOPS}, as each is looked up on OpenStreetMap's shared servers")
    return stops


# ---- to and from the options of an estimate

def to_body(trip: dict, car: dict | None = None, round_trip: bool | None = None) -> dict:
    """A trip file's content as one estimate's options (as the web page sends them), for its first car or the one given."""
    from . import cli
    body = {k: v for k, v in trip.items() if k not in ("stops", "cars")}
    stops = trip.get("stops") or []
    if stops:
        body["stops"] = [s.get("at") or s["place"] for s in stops]
        rt = trip.get("round_trip") if round_trip is None else round_trip
        last = len(stops) if rt else len(stops) - 1
        times = []
        for i, s in enumerate(stops, 1):
            if not s.get("time"):
                continue
            if 1 < i <= last:
                times.append(f"{i}={s['time']}")
            else:
                with about("stop_time", stop=i - 1):
                    cli._hours(str(s["time"]), "--stop-time")
        if times:
            body["stop_time"] = [*body.get("stop_time", []), *times]
    car = car or next(iter(trip.get("cars") or []), None)
    return body | car_body(car) if car else body


def car_body(car: dict) -> dict:
    body = {k: v for k, v in car.items() if k not in ("id", "name", "car", "option")}
    return body | ({"vehicle_id": car["id"]} if car.get("id") else {}) | {k: car[k] for k in ("car", "option") if car.get(k)}


def with_car(body: dict, car: dict) -> dict:
    """Fill in a trip file's car unless `body` already names another car; a manual figure in `body` replaces any figure on `car`."""
    if any(body.get(k) for k in CAR_REPLACE):
        return body
    base = car_body(car)
    if body.get("option") and base.get("vehicle_id") and base.get("car"):
        base.pop("vehicle_id", None)
    if any(body.get(k) is not None for k in FIGURES):
        base = {k: v for k, v in base.items() if k not in FIGURES}
    return base | body


def from_body(body: dict, names: list[str] | None = None, cars: list[dict] | None = None) -> dict:
    """The reverse, for saving: `body` as the page or the CLI has it, `names` the addresses of stops given by coordinates,
    `cars` the ones to compare with."""
    if not isinstance(body, dict):
        raise ValueError("'trip' must be a JSON object")
    body = {k: v for k, v in body.items() if k not in (*SECRET, *NOT_SETTINGS, "variant") and not (v is None or v is False or v == "" or v == [])}
    raw_stops = body.pop("stops", [])
    if not isinstance(raw_stops, list):
        raise ValueError("'stops' must be a list")
    stops = []
    for i, where in enumerate(raw_stops):
        if isinstance(where, (dict, list, bool)):
            stops.append(_stop(where))
            continue
        label = names[i] if names and i < len(names) else None
        exact = label and label != where and re.fullmatch(r"\s*[+-]?\d+(?:\.\d+)?\s*,\s*[+-]?\d+(?:\.\d+)?\s*", str(where))
        stops.append({"place": label, "at": str(where)} if exact else {"place": str(where)})
    raw_stop_time = body.pop("stop_time", [])
    if not isinstance(raw_stop_time, list):
        raise ValueError("'stop_time' must be a list")
    rest = []
    for item in raw_stop_time:
        if not isinstance(item, str):
            raise ValueError("each entry in 'stop_time' must be a string")
        where, sep, took = (x.strip() for x in item.rpartition("="))
        if sep and where.isdigit() and 0 < int(where) <= len(stops):
            stops[int(where) - 1]["time"] = took
        elif sep and where:
            hits = [i for i in range(1, len(stops)) if where.lower() in stops[i]["place"].lower()]
            if len(hits) == 1:
                stops[hits[0]]["time"] = took
            else:
                rest.append(item)
        else:
            rest.append(item)
    own = {("id" if k == "vehicle_id" else k): body.pop(k) for k in ("car", "vehicle_id", "option", "name", "preset", *FIGURES, "adjust", "fuel") if k in body}
    if not own.get("adjust"):
        own.pop("adjust", None)
    named = [str(body.pop(k)) for k in ("year", "make", "model") if k in body]
    if named and "car" not in own:
        own["car"] = " ".join(named)
    defaults = options()
    trip = {k: v for k, v in body.items() if k in defaults and v != defaults[k]}
    if rest:
        trip["stop_time"] = rest
    if stops:
        trip["stops"] = stops
    if own or cars:
        trip["cars"] = [car_entry(c) for c in ([own] if own else []) + list(cars or [])]
    return trip


# ---- writing

TABLES = ("stops", "cars")
HEAD = "# A Drive Well trip. Use it with: python3 -m drivewell estimate --config FILE"


def dump(trip: dict, fmt: str) -> str:
    if fmt not in FORMATS:
        raise ValueError(f"unknown format '{fmt}' (use {', '.join(FORMATS)})")
    plain = {"drivewell": 1, **{k: v for k, v in trip.items() if k not in (*TABLES, *SECRET)}}
    tables = {k: trip[k] for k in TABLES if trip.get(k)}
    if fmt == "json":
        return json.dumps(plain | tables, indent=2, ensure_ascii=False) + "\n"
    toml = fmt == "toml"
    out = [HEAD, *(f"{k}{' =' if toml else ':'} {_value(v)}" for k, v in plain.items())]
    for k, rows in tables.items():
        if not toml:
            out.append(f"{k}:")
        for row in rows:
            if toml:
                out += ["", f"[[{k}]]", *(f"{name} = {_value(v)}" for name, v in row.items())]
            else:
                out += [f"  {'- ' if i == 0 else '  '}{name}: {_value(v)}" for i, (name, v) in enumerate(row.items())]
    return "\n".join(out) + "\n"


def _value(x) -> str:
    """Text, numbers, true/false and lists of them: written the same way in TOML and YAML."""
    if isinstance(x, bool):
        return "true" if x else "false"
    if isinstance(x, (int, float)):
        return repr(x)
    if isinstance(x, (list, tuple)):
        return "[" + ", ".join(_value(v) for v in x) + "]"
    return json.dumps(str(x).replace(chr(127), ""), ensure_ascii=False)
