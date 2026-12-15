"""A fake internet: answers the way EPA, Nominatim, Valhalla, OSRM, Overpass, EIA and Frankfurter would."""

from __future__ import annotations

import contextlib
import os
import tempfile
from unittest import mock

from drivewell import cache, geo, http, vehicles
from drivewell.routing import polyline, valhalla

PLACES = {
    "boston, ma": {"lat": "42.3601", "lon": "-71.0589", "display_name": "Boston, Suffolk County, Massachusetts, United States",
                   "address": {"county": "Suffolk County", "state": "Massachusetts", "country": "United States", "country_code": "us", "ISO3166-2-lvl4": "US-MA"}},
    "hartford, ct": {"lat": "41.7658", "lon": "-72.6734", "display_name": "Hartford, Connecticut, United States",
                     "address": {"state": "Connecticut", "country": "United States", "country_code": "us", "ISO3166-2-lvl4": "US-CT"}},
    "new york, ny": {"lat": "40.7128", "lon": "-74.0060", "display_name": "New York, New York, United States",
                     "address": {"state": "New York", "country": "United States", "country_code": "us", "ISO3166-2-lvl4": "US-NY"}},
    "chicago, il": {"lat": "41.8781", "lon": "-87.6298", "display_name": "Chicago, Illinois, United States",
                    "address": {"state": "Illinois", "country": "United States", "country_code": "us", "ISO3166-2-lvl4": "US-IL"}},
    "denver, co": {"lat": "39.7392", "lon": "-104.9903", "display_name": "Denver, Colorado, United States",
                   "address": {"state": "Colorado", "country": "United States", "country_code": "us", "ISO3166-2-lvl4": "US-CO"}},
    "berlin": {"lat": "52.52", "lon": "13.405", "display_name": "Berlin, Germany",
               "address": {"state": "Berlin", "country": "Deutschland", "country_code": "de", "ISO3166-2-lvl4": "DE-BE"}},
    "hamburg": {"lat": "53.55", "lon": "9.99", "display_name": "Hamburg, Germany",
                "address": {"state": "Hamburg", "country": "Deutschland", "country_code": "de", "ISO3166-2-lvl4": "DE-HH"}},
    "paris": {"lat": "48.8566", "lon": "2.3522", "display_name": "Paris, Île-de-France, France",
              "address": {"state": "Île-de-France", "country": "France", "country_code": "fr", "ISO3166-2-lvl4": "FR-IDF"}},
}
MI = 1.609344
# Each fake route: list of (km, speed, limit, road_class, density, admin_index)
ROUTES = {
    "boston->new york": ([{"country_code": "US", "state_code": "MA"}, {"country_code": "US", "state_code": "CT"},
                          {"country_code": "US", "state_code": "NY"}],
                         [(5, 40, 40, "residential", 10, 0), (120, 105, 105, "motorway", 3, 0),
                          (150, 105, 105, "motorway", 3, 1), (40, 105, 105, "motorway", 3, 2),
                          (200 * MI - 315, 40, 40, "residential", 12, 2)]),
    "chicago->denver": ([{"country_code": "US", "state_code": "IL"}, {"country_code": "US", "state_code": "IA"},
                         {"country_code": "US", "state_code": "NE"}, {"country_code": "US", "state_code": "CO"}],
                        [(10, 40, 40, "residential", 12, 0), (250, 113, 113, "motorway", 2, 0),
                         (500, 113, 113, "motorway", 2, 1), (500, 121, 121, "motorway", 1, 2),
                         (300, 121, 121, "motorway", 1, 3), (10, 40, 40, "residential", 12, 3)]),
    "berlin->hamburg": ([{"country_code": "DE", "state_code": "BE"}, {"country_code": "DE", "state_code": "BB"},
                         {"country_code": "DE", "state_code": "HH"}],
                        [(10, 40, 50, "residential", 12, 0), (280, 120, None, "motorway", 2, 1), (10, 40, 50, "residential", 12, 2)]),
    "berlin->paris": ([{"country_code": "DE", "state_code": "BE"}, {"country_code": "FR", "state_code": "IDF"}],
                      [(10, 40, 50, "residential", 12, 0), (600, 120, None, "motorway", 2, 0),
                       (440, 120, 130, "motorway", 2, 1), (10, 40, 50, "residential", 12, 1)]),
}
VEHICLES = {
    "100": {"id": "100", "year": "2020", "make": "Honda", "model": "Civic 4Dr", "trany": "Automatic (AV)",
            "fuelType": "Regular", "fuelType1": "Regular Gasoline", "atvType": None, "VClass": "Compact Cars",
            "city08": "20", "highway08": "30", "comb08": "25"},
    "150": {"id": "150", "year": "2020", "make": "BMW", "model": "330i", "fuelType1": "Premium Gasoline",
            "atvType": None, "VClass": "Compact Cars", "city08": "26", "highway08": "36", "comb08": "30"},
    "200": {"id": "200", "year": "2020", "make": "Tesla", "model": "Model 3", "fuelType1": "Electricity",
            "atvType": "EV", "VClass": "Midsize Cars", "city08": "138", "highway08": "124", "comb08": "131",
            "cityE": "24.0", "highwayE": "27.0", "combE": "25.0", "range": "250"},
    "250": {"id": "250", "year": "2020", "make": "Toyota", "model": "Prius Prime", "fuelType1": "Regular Gasoline",
            "atvType": "Plug-in Hybrid", "VClass": "Midsize Cars", "city08": "55", "highway08": "53", "comb08": "54",
            "cityE": "23.0", "highwayE": "28.0", "combE": "25.0", "range": "640", "rangeA": "25"},
}
MODELS = {"Honda": ["Accord", "Civic 4Dr", "Civic 5Dr", "Civic Type R", "CR-V AWD"],
          "Land Rover": ["Defender 110", "Range Rover Sport"], "BMW": ["330i"], "Tesla": ["Model 3"], "Toyota": ["Prius Prime"]}
EIA_FUEL = {("SMA", "EPMR"): 4.00, ("R1X", "EPMR"): 4.10, ("SNY", "EPMR"): 4.20, ("NUS", "EPMR"): 3.50,
            ("SMA", "EPMP"): 4.80, ("R1X", "EPMP"): 4.90, ("SNY", "EPMP"): 5.00, ("NUS", "EPMP"): 4.30,
            ("R20", "EPD2D"): 3.60, ("R40", "EPD2D"): 3.90, ("SCO", "EPD2D"): 4.00, ("NUS", "EPD2D"): 3.80,
            ("R20", "EPMR"): 3.00, ("R40", "EPMR"): 3.20, ("SCO", "EPMR"): 3.30}


def address(house: str | None, road: str, town: str, lat, lon) -> dict:
    parts = [p for p in (house, road, town, "New York" if town == "New York" else "Massachusetts", "United States") if p]
    code = "US-NY" if town == "New York" else "US-MA"
    return {"lat": str(lat), "lon": str(lon), "display_name": ", ".join(parts), "category": "building", "addresstype": "building",
            "address": {**({"house_number": house} if house else {}), "road": road, "city": town, "state": parts[-2],
                        "country": "United States", "country_code": "us", "ISO3166-2-lvl4": code}}


class FakeWeb:
    def __init__(self, stations: list[tuple[float, float, dict]] | None = None, eia: dict | None = None,
                 height=lambda km, total: 0.0, wind: tuple[float, float] = (0.0, 0.0), rain: float = 0.0):
        self.height, self.wind, self.rain = height, wind, rain   # metres at a km; (m/s, degrees it blows from); mm per hour
        self.stations = stations or []
        self.eia = EIA_FUEL if eia is None else eia
        self.calls: list[tuple[str, object]] = []
        self._route_key = None

    # --- GET
    def get_json(self, url: str, params: dict | None = None, **_):
        params = params or {}
        self.calls.append((url, params))
        if "photon" in url:
            if "broken" in params["q"]:
                raise http.FetchError("down")
            base = {"housenumber": "10", "street": "Downing Street", "type": "house"}
            return {"features": [
                {"properties": {**base, "city": "London", "state": "England", "postcode": "SW1A 2AA", "country": "United Kingdom", "countrycode": "GB"},
                 "geometry": {"coordinates": [-0.1276965, 51.5034878]}},
                {"properties": {**base, "street": "Hauptstraße", "city": "Berlin", "country": "Deutschland", "countrycode": "DE"},
                 "geometry": {"coordinates": [13.4, 52.5]}},
                {"properties": {"name": "Downing Street", "type": "street", "city": "Boston", "state": "Massachusetts", "country": "United States", "countrycode": "US"},
                 "geometry": {"coordinates": [-71.06, 42.36]}}]}
        if url.endswith("/reverse"):
            if float(params["lat"]) < -60:
                return {"error": "Unable to geocode"}
            return address("350", "5th Avenue", "New York", params["lat"], params["lon"])
        if url.endswith("/search") and params["q"].lower() == "12 main st":
            return [address("12", "Main Street", town, lat, -71) for town, lat in (("Concord", 42), ("Salem", 43), ("Concord", 42.01))][:params["limit"]]
        if url.endswith("/search") and params["q"].lower() == "999 elm street, salem":
            return [{**address(None, "Elm Street", "Salem", 42.5, -70.9), "category": "highway", "addresstype": "road"}]
        if url.endswith("/search"):
            hit = PLACES.get(params["q"].lower())
            return [hit] if hit else []
        if url.endswith("/menu/year"):
            return {"menuItem": [{"text": "2021", "value": "2021"}, {"text": "2020", "value": "2020"}]}
        if url.endswith("/menu/make"):
            return {"menuItem": [{"text": m, "value": m} for m in ["BMW", "Honda", "Land Rover", "Tesla", "Toyota"]]}
        if url.endswith("/menu/model"):
            return {"menuItem": [{"text": m, "value": m} for m in MODELS.get(params["make"], [])]}
        if url.endswith("/menu/options"):
            if params["model"] == "Civic 4Dr":
                return {"menuItem": [{"text": "Auto (AV), 4 cyl, 2.0 L", "value": "100"},
                                     {"text": "Manual 6-spd, 4 cyl, 2.0 L", "value": "101"}]}
            return {"menuItem": {"text": "Auto (A1)", "value": "250" if params["model"] == "Prius Prime" else "200"}}
        if "/ws/rest/vehicle/" in url:
            return VEHICLES.get(url.rsplit("/", 1)[1])
        if "petroleum/pri/gnd" in url:
            rows = [{"period": "2026-12-08", "duoarea": a, "product": p, "value": v, "area-name": a}
                    for (a, p), v in self.eia.items() if p in params["facets[product][]"]]
            rows += [{"period": "2026-12-01", "duoarea": a, "product": p, "value": v + 1, "area-name": a}
                     for (a, p), v in self.eia.items()]  # older rows must be ignored
            return {"response": {"data": rows}}
        if "electricity/retail-sales" in url:
            return {"response": {"data": [
                {"period": "2026-09", "stateid": "MA", "stateDescription": "Massachusetts", "price": "30.97"},
                {"period": "2026-09", "stateid": "US", "stateDescription": "U.S. Total", "price": "17.50"},
                {"period": "2026-08", "stateid": "MA", "stateDescription": "Massachusetts", "price": "99"}]}}
        if "open-meteo.com" in url:
            return self.weather(url, params)
        if "frankfurter" in url and "/v2/" in url:
            return [{"date": "2026-12-12", "base": "USD", "quote": q, "rate": r} for q, r in (("EUR", 0.924), ("MAD", 10.1687), ("UAH", 45.244), ("JPY", 161.35), ("CAD", 1.4343))]
        if "frankfurter" in url:
            return {"amount": 1.0, "base": "USD", "date": "2026-12-11", "rates": {"EUR": 0.92421, "CAD": 1.4348, "GBP": 0.77177, "AUD": 1.5, "NZD": 1.7}}
        if "/route/v1/driving/" in url:
            raise AssertionError("OSRM should not be needed when Valhalla works")
        if "gov.uk/api/content" in url:
            return {"details": {"attachments": [
                {"title": "Weekly road fuel prices (CSV) 2003 to 2017", "url": "https://files/old.csv", "content_type": "text/csv"},
                {"title": "Weekly road fuel prices (CSV) 2018 to 2026", "url": "https://files/uk.csv", "content_type": "text/csv"}]}}
        if "eurostat" in url:
            return {"id": ["freq", "geo", "time"], "size": [1, 3, 2], "value": {"0": 0.39, "1": 0.38, "2": 0.25, "5": 0.3},
                    "dimension": {"geo": {"category": {"index": {"DE": 0, "EL": 1, "EU27_2020": 2}}},
                                  "time": {"category": {"index": {"2025-S2": 0, "2026-S1": 1}}}}}
        raise AssertionError(f"unexpected GET {url}")

    def get_bytes(self, url: str, params: dict | None = None, **_) -> bytes:
        self.calls.append((url, params or {}))
        if url.endswith("weekly-oil-bulletin_en"):
            return (b'<a href="/d/1_en?filename=Weekly%20prices%20without%20taxes%20-%202026.xlsx">x</a>'
                    b'<a href="/d/2_en?filename=Weekly%20prices%20with%20Taxes%20-%202026.xlsx&amp;v=1">y</a>')
        if "/d/2_en" in url:
            from drivewell import world_prices
            rows = [["in EUR", "Euro-super 95  (I)", "Gas oil automobile\nDieselkraftstoff (I)", "GPL pour moteur"], [46363, "1000 l", "1000 l", "1000 l"]]
            return make_xlsx(rows + [[name, 1900 if code == "DE" else 2000, 2100, None if code == "MT" else 1000]
                                     for name, code in world_prices.EU.items()] + [["EUR27 average", 1, 1, 1]])
        if url == "https://files/uk.csv":
            return ("Date,ULSP Pump price in pence/litre,ULSD Pump price in pence/litre,ULSP Duty rate\n"
                    "30/11/2026,157.47,190.02,52.95\n07/12/2026,153.62,187.44,52.95\n,,,\n").encode("utf-8-sig")
        if "fuelwatch" in url:
            price = {1: 190, 2: 205, 4: 240}.get((params or {})["Product"], 220)
            return ("<rss><channel>" + "".join(f"<item><date>2026-12-12</date><price>{price + d}</price></item>" for d in (-9, 0, 30))
                    + "</channel></rss>").encode("utf-8-sig")
        raise AssertionError(f"unexpected download {url}")

    @staticmethod
    def statcan(payload: list[dict]) -> list[dict]:
        cents = {(9, 2): 150.0, (10, 2): 170.0, (9, 4): 190.0, (9, 5): 180.0, (16, 1): 200.0}   # (city, fuel); 16 has full service only
        out = []
        for ask in payload:
            city, fuel = (int(x) for x in ask["coordinate"].split(".")[:2])
            if (city, fuel) in cents:
                out.append({"status": "SUCCESS", "object": {"coordinate": ask["coordinate"], "vectorDataPoint": [
                    {"refPer": "2026-09-01", "value": 999.0}, {"refPer": "2026-10-01", "value": cents[city, fuel]}, {"refPer": "2026-11-01", "value": None}]}})
            else:
                out.append({"status": "FAILED", "object": {"coordinate": ask["coordinate"], "vectorDataPoint": []}})
        return out

    # --- weather (Open-Meteo): -10 C at 00:00 UTC, one degree warmer each hour up to 13 C at 23:00
    def weather(self, url: str, params: dict):
        from datetime import datetime, timedelta
        from zoneinfo import ZoneInfo
        out = []
        for lat, lon in zip(params["latitude"].split(","), params["longitude"].split(",")):
            zone = "Europe/Berlin" if float(lon) > -30 else "America/Denver" if float(lon) < -100 else "America/New_York"
            begin = datetime.fromisoformat(params["start_date"]).replace(tzinfo=ZoneInfo(zone))
            end = datetime.fromisoformat(params["end_date"]).replace(tzinfo=ZoneInfo(zone)) + timedelta(days=1)
            times = list(range(int(begin.timestamp()), int(end.timestamp()), 3600))
            offset = begin.year - 2020 if "archive" in url else 0
            out.append({"latitude": float(lat), "longitude": float(lon), "timezone": zone, "utc_offset_seconds": 0,
                        "hourly": {"time": times, "temperature_2m": [t // 3600 % 24 - 10.0 + offset for t in times],
                                   "wind_speed_10m": [self.wind[0]] * len(times), "wind_direction_10m": [self.wind[1]] * len(times),
                                   "precipitation": [self.rain] * len(times)}})
        return out if len(out) > 1 else out[0]

    # --- POST (Valhalla)
    def post_json(self, url: str, payload, **_):
        self.calls.append((url, payload))
        if url.endswith("/route"):
            locs = payload["locations"]
            names = [self._name(l) for l in locs]
            legs = []
            for a, b in zip(names, names[1:]):
                admins, edges = self._route(a, b)
                km = sum(e[0] for e in edges)
                secs = sum(e[0] / e[1] * 3600 for e in edges)
                pts = self._points(locs[len(legs)], locs[len(legs) + 1], edges)
                legs.append({"shape": polyline.encode(pts), "summary": {"length": km, "time": secs}})
            self._traced = 0
            return {"trip": {"status": 0, "status_message": "Found route between points", "units": "kilometers",
                             "legs": legs, "summary": {"length": sum(l["summary"]["length"] for l in legs),
                                                       "time": sum(l["summary"]["time"] for l in legs)}}}
        if "statcan" in url:
            return self.statcan(payload)
        if url.endswith("/height"):
            from drivewell.stations import cumulative_km
            total = cumulative_km(polyline.decode(payload["encoded_polyline"]))[-1]
            step = payload["resample_distance"]
            kms = [i * step / 1000 for i in range(int(total * 1000 / step) + 1)] + [total]
            return {"range_height": [[km * 1000, self.height(km, total)] for km in kms]}
        if url.endswith("/trace_attributes"):
            # Long routes are traced in consecutive pieces: answer with the part of the road this piece covers.
            pts = polyline.decode(payload["encoded_polyline"])
            legs = [self._route(a, b) for a, b in self._legs_seen]
            steps = 40 * len(legs)  # _points gives every leg 40 steps
            at_step = [sum(sum(e[0] for e in legs[i][1]) * min(max(n - 40 * i, 0), 40) / 40 for i in range(len(legs)))
                       for n in range(steps + 1)]
            begin = getattr(self, "_traced", 0)
            begin = 0 if begin >= steps else begin
            self._traced = begin + len(pts) - 1
            lo, hi = at_step[begin], at_step[min(self._traced, steps)]
            out_edges, admins_all, at = [], [], 0.0
            for admins, edges in legs:
                offset = len(admins_all)
                admins_all += admins
                for km, speed, limit, cls, density, admin in edges:
                    at, part = at + km, min(at + km, hi) - max(at, lo)
                    if part <= 1e-9:
                        continue
                    e = {"length": part, "speed": speed, "road_class": cls, "density": density, "use": "road",
                         "end_node": {"admin_index": admin + offset}}
                    if limit:
                        e["speed_limit"] = limit
                    out_edges.append(e)
            return {"edges": out_edges, "admins": admins_all, "units": "kilometers"}
        raise AssertionError(f"unexpected POST {url}")

    # --- POST form (Overpass)
    def post_form(self, url: str, fields: dict, **_):
        self.calls.append((url, fields))
        assert "amenity" in fields["data"]
        return {"elements": [{"type": "node", "id": i, "lat": lat, "lon": lon, "tags": {"amenity": "fuel", **tags}}
                             for i, (lat, lon, tags) in enumerate(self.stations)]}

    def _name(self, loc) -> str:
        for name, p in PLACES.items():
            if abs(float(p["lat"]) - loc["lat"]) < 1e-3 and abs(float(p["lon"]) - loc["lon"]) < 1e-3:
                return name.split(",")[0]
        return f"{loc['lat']:.2f},{loc['lon']:.2f}"

    def _route(self, a: str, b: str):
        key = f"{a}->{b}"
        if key in ROUTES:
            return ROUTES[key]
        rev = f"{b}->{a}"
        if rev in ROUTES:
            admins, edges = ROUTES[rev]
            return admins, list(reversed(edges))
        if (a, b) == ("boston", "hartford"):
            admins, edges = ROUTES["boston->new york"]
            return admins[:2], edges[:3]
        if (a, b) == ("hartford", "new york"):
            admins, edges = ROUTES["boston->new york"]
            return admins[1:], [(km, s, l, c, d, max(0, ad - 1)) for km, s, l, c, d, ad in edges[3:]]
        raise AssertionError(f"no fake route {key}")

    def _points(self, la, lb, edges):
        self._legs_seen = getattr(self, "_legs_seen_next", [])
        n = 40
        pts = [[la["lon"] + (lb["lon"] - la["lon"]) * i / n, la["lat"] + (lb["lat"] - la["lat"]) * i / n] for i in range(n + 1)]
        return pts


def make_xlsx(rows: list[list]) -> bytes:
    import io
    import zipfile
    from xml.sax.saxutils import escape
    shared, body = [], []
    for r, row in enumerate(rows, 1):
        cells = []
        for c, value in enumerate(row):
            ref = f"{chr(65 + c)}{r}"
            if isinstance(value, str):
                cells.append(f'<c r="{ref}" t="s"><v>{len(shared)}</v></c>')
                shared.append(value)
            elif value is not None:
                cells.append(f'<c r="{ref}"><v>{value}</v></c>')
        body.append(f'<row r="{r}">{"".join(cells)}</row>')
    ns = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.writestr("xl/worksheets/sheet1.xml", f"<worksheet {ns}><sheetData>{''.join(body)}</sheetData></worksheet>")
        z.writestr("xl/sharedStrings.xml", f"<sst {ns}>{''.join(f'<si><t>{escape(s)}</t></si>' for s in shared)}</sst>")
    return out.getvalue()


def patch_web(fake: FakeWeb):
    """Route all HTTP through `fake`; isolate caches; no throttling."""
    stack = contextlib.ExitStack()
    geo._cache.clear()
    geo._suggestions.clear()
    geo._suggest_down_until = 0.0
    vehicles._menu.cache_clear()
    vehicles._live_down_until = 0.0
    cache.clear_memory()
    valhalla._slow_until.clear()
    tmp = tempfile.mkdtemp(prefix="drivewell-test-")
    stack.enter_context(mock.patch.dict(os.environ, {"DRIVEWELL_CACHE_DIR": tmp, "DRIVEWELL_ROUTER": "valhalla"}))
    stack.enter_context(mock.patch("drivewell.config.keychain", lambda item: None))
    from drivewell import prices
    prices._eia_key_cache.clear()
    from drivewell import stations
    stations._nextgis_key.clear()
    from drivewell import weather
    weather._memory.clear()
    orig_post = fake.post_json

    def post_json(url, payload, **kw):
        if url.endswith("/route"):
            names = [fake._name(l) for l in payload["locations"]]
            fake._legs_seen_next = list(zip(names, names[1:]))
        return orig_post(url, payload, **kw)

    stack.enter_context(mock.patch("drivewell.http.get_json", fake.get_json))
    stack.enter_context(mock.patch("drivewell.http.get_bytes", fake.get_bytes))
    stack.enter_context(mock.patch("drivewell.http.post_json", post_json))
    stack.enter_context(mock.patch("drivewell.http.post_form", fake.post_form))
    return stack
