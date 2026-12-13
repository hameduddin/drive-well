"""Offline tests for Drive Well Maps & Navigation integrations, GPX/KML/KMZ/ICS exports, and URL imports."""

from __future__ import annotations

from http import client as http_client
import io
import json
import socket
import unittest
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
import zlib
from datetime import date, timedelta
from pathlib import Path
from unittest import mock

from drivewell import api, files, http, integrations, references
from tests.fakes import FakeWeb, patch_web

SOON = f"{date.today() + timedelta(days=3)} 08:00"


def _sample_result(
    *,
    stops: list[dict] | None = None,
    fills: list[dict] | None = None,
    legs: list[dict] | None = None,
    round_trip: bool = False,
    ferries_allowed: bool = True,
    electric: bool = False,
    plug_in: bool = False,
    geometry: list[list[float]] | None = None,
    depart: str | None = None,
    stops_s: int = 0,
) -> dict:
    if stops is None:
        stops = [
            {"query": "Boston, MA", "name": "Boston, MA", "address": "Boston, Massachusetts, United States", "lat": 42.3601, "lon": -71.0589},
            {"query": "New York, NY", "name": "New York, NY", "address": "New York, New York, United States", "lat": 40.7128, "lon": -74.0060},
        ]
    if legs is None and len(stops) >= 2:
        path = [*stops, stops[0]] if round_trip else stops
        legs = [
            {"from": path[i]["name"], "to": path[i + 1]["name"], "distance": 100.0, "duration_s": 5400}
            for i in range(len(path) - 1)
        ]
    if geometry is None:
        geometry = [[-71.0589, 42.3601], [-72.6734, 41.7658], [-74.0060, 40.7128]]
    unit = "kWh" if electric else "gal"
    fuel_kind = "electricity" if electric else "gasoline"
    out = {
        "units": "us",
        "distance": sum(lg["distance"] for lg in (legs or [])) or 200.0,
        "distance_unit": "mi",
        "duration_s": sum(lg["duration_s"] for lg in (legs or [])) or 10800,
        "round_trip": round_trip,
        "time": {
            "driving_s": sum(lg["duration_s"] for lg in (legs or [])) or 10800,
            "charging_s": sum((f.get("minutes") or 0) * 60 for f in (fills or [])) if electric else 0,
            "stops_s": stops_s,
            "ferry_wait_s": 0,
            "total_s": (sum(lg["duration_s"] for lg in (legs or [])) or 10800) + stops_s,
        },
        "stops": stops,
        "legs": legs or [],
        "ferries": {"allowed": ferries_allowed, "crossings": 0, "distance": 0.0},
        "tolls": False,
        "vehicle": "2020 Tesla Model 3" if electric else "2020 Honda Civic 4Dr",
        "fuel": {"needs": "electricity" if electric else "regular gasoline", "kind": fuel_kind, "explained": ""},
        "consumption": {
            "value": 26.0 if electric else 28.5,
            "unit": "kWh/100 mi" if electric else "MPG",
            "rated": 25.0,
            "figures": "24 city / 27 highway / 25 combined kWh/100 mi" if electric else "20 city / 30 highway / 25 combined MPG",
            "source": "EPA fueleconomy.gov",
            "used": "26 kWh/100 mi on this trip" if electric else "28.5 MPG on this trip",
        },
        "energy": {"amount": 52.0 if electric else 7.02, "unit": unit},
        "emissions": {
            "exhaust_kg": 0.0 if electric else 62.4,
            "total_kg": 18.2 if electric else 78.1,
            "exhaust": "0 lb (0 kg)" if electric else "138 lb (62 kg)",
            "total": "40 lb (18 kg)" if electric else "172 lb (78 kg)",
            "total_per_distance": 91 if electric else 390,
            "per": "g/mi",
        },
        "total_cost": 18.40 if electric else 28.50,
        "cost": {"estimate": 18.40 if electric else 28.50, "low": 16.0, "high": 32.0, "currency": "USD"},
        "fills": fills or [],
        "charging": {"minutes": 25} if (electric and fills) else None,
        "plug_in": {"distance": 25.0, "kwh": 6.5, "cost": 1.10} if plug_in else None,
        "weather": [{"time": depart}] if depart else [],
        "geometry": geometry,
    }
    return out


class ExportUrlsTest(unittest.TestCase):
    def test_google_maps_basic_and_avoid_ferries(self):
        r = _sample_result(ferries_allowed=False)
        gm = integrations.google_maps_url(r)
        self.assertFalse(gm["truncated"])
        self.assertIsNone(gm["note"])
        self.assertEqual(gm["waypoints"], 0)
        parsed = urllib.parse.urlsplit(gm["url"])
        qs = urllib.parse.parse_qs(parsed.query)
        self.assertEqual(parsed.netloc, "www.google.com")
        self.assertEqual(qs["api"], ["1"])
        self.assertEqual(qs["origin"], ["42.360100,-71.058900"])
        self.assertEqual(qs["destination"], ["40.712800,-74.006000"])
        self.assertEqual(qs["travelmode"], ["driving"])
        self.assertEqual(qs["avoid"], ["ferries"])
        self.assertNotIn("waypoints", qs)

    def test_google_maps_round_trip_and_fills_ordering(self):
        stops = [
            {"name": "Boston", "lat": 42.3601, "lon": -71.0589},
            {"name": "Hartford", "lat": 41.7658, "lon": -72.6734},
            {"name": "New York", "lat": 40.7128, "lon": -74.0060},
        ]
        fills = [
            {"at": "New Haven Charger", "where": "150 mi", "distance": 150.0, "lat": 41.3083, "lon": -72.9279, "charger_kw": 150, "minutes": 20},
        ]
        r = _sample_result(stops=stops, fills=fills, round_trip=True, electric=True)
        gm = integrations.google_maps_url(r, include_fills=True)
        qs = urllib.parse.parse_qs(urllib.parse.urlsplit(gm["url"]).query)
        self.assertEqual(qs["origin"], ["42.360100,-71.058900"])
        self.assertEqual(qs["destination"], ["42.360100,-71.058900"])
        # Order: Hartford (100 mi), New Haven fill (150 mi), New York (200 mi)
        self.assertEqual(
            qs["waypoints"][0].split("|"),
            ["41.765800,-72.673400", "41.308300,-72.927900", "40.712800,-74.006000"],
        )
        self.assertEqual(gm["waypoints"], 3)

    def test_google_maps_waypoint_count_truncation(self):
        stops = [{"name": f"Stop {i}", "lat": 40.0 + i * 0.1, "lon": -74.0} for i in range(13)]
        r = _sample_result(stops=stops)
        gm = integrations.google_maps_url(r)
        self.assertTrue(gm["truncated"])
        self.assertEqual(gm["waypoints"], integrations.GOOGLE_MAX_WAYPOINTS)
        self.assertIn("9", gm["note"])
        self.assertLessEqual(len(gm["url"]), integrations.GOOGLE_MAX_URL_LEN)

    def test_google_maps_url_length_truncation(self):
        # Stops without coordinates and very long names to trigger the 2048-char limit with <= 9 waypoints
        long_addr = "A very long scenic mountain road address segment " * 8
        stops = [{"name": f"Stop {i}: {long_addr}", "address": f"Stop {i}: {long_addr}"} for i in range(8)]
        r = _sample_result(stops=stops, legs=[], geometry=[])
        gm = integrations.google_maps_url(r)
        self.assertTrue(gm["truncated"])
        self.assertLessEqual(len(gm["url"]), integrations.GOOGLE_MAX_URL_LEN)
        self.assertLess(gm["waypoints"], 6)
        self.assertIn("2,048", gm["note"])

    def test_google_maps_single_stop_returns_none(self):
        r = _sample_result(stops=[{"name": "Boston", "lat": 42.36, "lon": -71.06}], legs=[])
        gm = integrations.google_maps_url(r)
        self.assertIsNone(gm["url"])
        self.assertEqual(gm["waypoints"], 0)
        self.assertIsNotNone(gm["note"])

    def test_apple_maps_unified_directions(self):
        stops = [
            {"name": "Boston", "lat": 42.3601, "lon": -71.0589},
            {"name": "Hartford", "lat": 41.7658, "lon": -72.6734},
            {"name": "New York", "lat": 40.7128, "lon": -74.0060},
        ]
        r = _sample_result(stops=stops)
        am = integrations.apple_maps_url(r)
        self.assertFalse(am["truncated"])
        self.assertEqual(am["waypoints"], 1)
        parsed = urllib.parse.urlsplit(am["url"])
        qs = urllib.parse.parse_qs(parsed.query)
        self.assertEqual((parsed.netloc, parsed.path), ("maps.apple.com", "/directions"))
        self.assertEqual(qs["source"], ["42.360100,-71.058900"])
        self.assertEqual(qs["waypoint"], ["41.765800,-72.673400"])
        self.assertEqual(qs["destination"], ["40.712800,-74.006000"])
        self.assertEqual(qs["mode"], ["driving"])

    def test_waze_plugshare_abrp_osm(self):
        w = integrations.waze_url(40.7128, -74.0060, "New York, NY")
        self.assertEqual(w, "https://waze.com/ul?ll=40.712800,-74.006000&q=New%20York%2C%20NY&navigate=yes")
        self.assertEqual(integrations.waze_url(40.7128, -74.0060), "https://waze.com/ul?ll=40.712800,-74.006000&navigate=yes")
        with self.assertRaises(ValueError):
            integrations.waze_url(99.0, 0.0)

        ps = integrations.plugshare_url(41.7658, -72.6734)
        self.assertEqual(ps, "https://www.plugshare.com/view/map?latitude=41.765800&longitude=-72.673400&spanLat=0.1&spanLng=0.1")

        r = _sample_result(electric=True)
        abrp = integrations.abrp_url(r)
        qs = urllib.parse.parse_qs(urllib.parse.urlsplit(abrp).query)
        dests = json.loads(qs["destinations"][0])
        self.assertEqual(len(dests), 2)
        self.assertAlmostEqual(dests[0]["lat"], 42.3601)
        self.assertEqual(dests[1]["name"], "New York, NY")

        osm = integrations.osm_url(r)
        self.assertEqual(osm, "https://www.openstreetmap.org/directions?from=42.360100,-71.058900&to=40.712800,-74.006000")

    def test_export_links_bundle_gas_ev_and_phev(self):
        # 2-stop gas trip, no fills
        gas = _sample_result(electric=False)
        links = integrations.export_links(gas)
        self.assertIsNotNone(links["google_maps"]["url"])
        self.assertIsNone(links["google_maps_with_stops"])
        self.assertIsNotNone(links["waze"]["url"])
        self.assertEqual(len(links["waze"]["stops"]), 1)
        self.assertIsNone(links["abrp"])
        self.assertEqual(links["plugshare"], [])
        self.assertIsNotNone(links["osm"])

        # EV trip with a charging fill
        ev = _sample_result(
            electric=True,
            fills=[{"at": "Hartford Supercharger", "where": "100 mi", "distance": 100.0, "lat": 41.7658, "lon": -72.6734, "charger_kw": 250, "minutes": 18}],
        )
        ev_links = integrations.export_links(ev)
        self.assertIsNotNone(ev_links["google_maps_with_stops"])
        self.assertIsNotNone(ev_links["apple_maps_with_stops"])
        self.assertIsNone(ev_links["waze"]["url"])  # multi-stop (charger + dest)
        self.assertEqual(len(ev_links["waze"]["stops"]), 2)
        self.assertIsNotNone(ev_links["abrp"])
        self.assertEqual(len(ev_links["plugshare"]), 1)
        self.assertIn("plugshare.com", ev_links["plugshare"][0]["url"])

        # PHEV gets ABRP too
        phev = _sample_result(electric=False, plug_in=True)
        self.assertIsNotNone(integrations.export_links(phev)["abrp"])

    def test_end_to_end_with_api_estimate(self):
        with patch_web(FakeWeb()):
            r = api.estimate({"stops": ["Boston, MA", "Hartford, CT", "New York, NY"], "vehicle_id": "100", "depart": SOON})
        links = integrations.export_links(r)
        self.assertEqual(links["google_maps"]["waypoints"], 1)
        self.assertEqual(links["apple_maps"]["waypoints"], 1)
        gpx = integrations.to_gpx(r)
        self.assertIn("<trkpt", gpx)
        kml = integrations.to_kml(r)
        self.assertIn("<LineString>", kml)
        ics = integrations.to_ics(r)
        self.assertIn("SUMMARY:Drive: Boston", ics)
        summary = integrations.to_summary(r, markdown=True)
        self.assertIn("2020 Honda Civic 4Dr", summary)


class FileExportsTest(unittest.TestCase):
    def test_gpx_export_and_round_trip(self):
        fills = [{"at": "Shell Hartford", "where": "100 mi", "distance": 100.0, "lat": 41.7658, "lon": -72.6734, "bought": 5.5, "cost": 22.0}]
        r = _sample_result(fills=fills)
        xml_text = integrations.to_gpx(r)
        self.assertTrue(xml_text.startswith('<?xml version="1.0" encoding="UTF-8"?>'))
        root = ET.fromstring(xml_text)
        ns = "{http://www.topografix.com/GPX/1/1}"
        self.assertEqual(root.tag, f"{ns}gpx")
        self.assertEqual(root.attrib["version"], "1.1")
        wpts = root.findall(f"{ns}wpt")
        self.assertEqual(len(wpts), 3)  # 2 stops + 1 fill
        rtepts = root.findall(f"{ns}rte/{ns}rtept")
        self.assertEqual(len(rtepts), 3)
        trkpts = root.findall(f"{ns}trk/{ns}trkseg/{ns}trkpt")
        self.assertEqual(len(trkpts), 3)
        # Verify geometry [lon, lat] was mapped correctly to lat/lon attributes
        self.assertEqual((trkpts[0].attrib["lat"], trkpts[0].attrib["lon"]), ("42.360100", "-71.058900"))

        # Round-trip import through files.read()
        imported = files.read(xml_text, "trip.gpx")
        self.assertEqual(imported["kind"], "stops")
        self.assertEqual([s["place"] for s in imported["trip"]["stops"]], ["Boston, MA", "Shell Hartford", "New York, NY"])
        self.assertEqual(imported["trip"]["stops"][0]["at"], "42.360100,-71.058900")

    def test_kml_export_and_round_trip(self):
        r = _sample_result()
        kml_text = integrations.to_kml(r)
        root = ET.fromstring(kml_text)
        ns = "{http://www.opengis.net/kml/2.2}"
        self.assertEqual(root.tag, f"{ns}kml")
        points = root.findall(f".//{ns}Point/{ns}coordinates")
        self.assertEqual(len(points), 2)
        self.assertEqual(points[0].text, "-71.058900,42.360100,0")
        lines = root.findall(f".//{ns}LineString/{ns}coordinates")
        self.assertEqual(len(lines), 1)
        self.assertIn("-74.006000,40.712800,0", lines[0].text)

        imported = files.read(kml_text, "trip.kml")
        self.assertEqual(imported["kind"], "stops")
        self.assertEqual(len(imported["trip"]["stops"]), 2)
        self.assertEqual(imported["trip"]["stops"][1]["at"], "40.712800,-74.006000")

    def test_ics_with_depart_charging_and_stops(self):
        stops = [
            {"name": "Boston, MA", "address": "Boston, MA", "lat": 42.3601, "lon": -71.0589},
            {"name": "Hartford, CT", "address": "Hartford, CT", "lat": 41.7658, "lon": -72.6734},
            {"name": "New York, NY", "address": "New York, NY", "lat": 40.7128, "lon": -74.0060},
        ]
        fills = [
            {"at": "Worcester Fast Charger", "where": "45 mi", "distance": 45.0, "lat": 42.2626, "lon": -71.8023, "bought": 30.0, "charger_kw": 150, "minutes": 20, "cost": 12.0},
        ]
        r = _sample_result(stops=stops, fills=fills, electric=True, depart="2026-12-20T08:00", stops_s=2700)
        ics = integrations.to_ics(r)
        self.assertIn("\r\n", ics)
        self.assertTrue(ics.startswith("BEGIN:VCALENDAR\r\n"))
        self.assertTrue(ics.endswith("END:VCALENDAR\r\n"))
        for line in ics.split("\r\n"):
            self.assertLessEqual(len(line.encode("utf-8")), 75, f"unfolded line > 75 octets: {line!r}")
        unfolded = ics.replace("\r\n ", "")
        self.assertIn("SUMMARY:Depart: Boston\\, MA", unfolded)
        self.assertIn("SUMMARY:Charge: Worcester Fast Charger", unfolded)
        self.assertIn("SUMMARY:Stop: Hartford\\, CT", unfolded)
        self.assertIn("DTSTART:20261220T080000", unfolded)

    def test_ics_without_depart_graceful_fallback(self):
        r = _sample_result(depart=None)
        ics = integrations.to_ics(r)
        unfolded = ics.replace("\r\n ", "")
        self.assertIn("DTSTART;VALUE=DATE:", unfolded)
        self.assertIn("No departure time was set", unfolded)
        self.assertIn("BEGIN:VEVENT", unfolded)

    def test_summary_markdown_and_plain(self):
        fills = [{"at": "Shell Hartford", "where": "100 mi", "distance": 100.0, "lat": 41.7658, "lon": -72.6734, "bought": 5.5, "cost": 22.0}]
        r = _sample_result(fills=fills)
        md = integrations.to_summary(r, markdown=True)
        self.assertIn("# Boston, MA → New York, NY", md)
        self.assertIn("**Vehicle:** 2020 Honda Civic 4Dr", md)
        self.assertIn("$28.50", md)
        self.assertIn("CO₂e", md)
        self.assertIn("EPA fueleconomy.gov", md)
        self.assertIn("## Planned stops", md)
        self.assertIn("Shell Hartford", md)

        plain = integrations.to_summary(r, markdown=False)
        self.assertNotIn("**", plain)
        self.assertNotIn("# ", plain)
        self.assertIn("Vehicle: 2020 Honda Civic 4Dr", plain)
        self.assertIn("Shell Hartford", plain)
        self.assertNotIn("\u2014", md)
        self.assertNotIn("\u2014", plain)
        self.assertNotIn("\u2014", integrations.to_kml(r))

    def test_bicycle_ics_uses_ride_for_continuations_and_no_legs(self):
        stops = [
            {"name": "San Francisco, CA", "address": "San Francisco, CA", "lat": 37.7749, "lon": -122.4194},
            {"name": "Mount Tamalpais, CA", "address": "Mount Tamalpais, CA", "lat": 37.9235, "lon": -122.5965},
        ]
        fills = [
            {"at": "snack & water stop around 25 km", "where": "25 km", "distance": 25.0, "lat": 37.85, "lon": -122.50},
        ]
        r = _sample_result(stops=stops, fills=fills, depart="2026-12-20T08:00")
        r["vehicle_kind"] = "bicycle"
        r["vehicle"] = "Bicycle (human-powered, carb-fueled)"
        r["energy"] = {"amount": 1800.0, "unit": "kcal"}
        r["fuel"] = {"needs": "food & water", "kind": "carbs", "explained": ""}
        r["legs"] = [{"from": "San Francisco, CA", "to": "Mount Tamalpais, CA", "distance": 50.0, "duration_s": 9000}]
        ics = integrations.to_ics(r).replace("\r\n ", "")
        self.assertIn("SUMMARY:Ride: San Francisco\\, CA to snack & water stop around 25 km", ics)
        self.assertIn("SUMMARY:Snack stop: snack & water stop around 25 km", ics)
        self.assertIn("SUMMARY:Ride: snack & water stop around 25 km to Mount Tamalpais\\, CA", ics)
        self.assertNotIn("SUMMARY:Drive:", ics)

        # No-legs bicycle fallback also uses Ride:
        r_no_legs = {**r, "legs": []}
        ics_no_legs = integrations.to_ics(r_no_legs).replace("\r\n ", "")
        self.assertIn("SUMMARY:Ride: San Francisco\\, CA to Mount Tamalpais\\, CA", ics_no_legs)
        self.assertNotIn("SUMMARY:Drive:", ics_no_legs)

    def test_malformed_result_shapes_raise_value_error(self):
        with self.assertRaises(ValueError):
            integrations.to_gpx({"fills": [{"lat": 40, "lon": -70}], "energy": "bad"})
        with self.assertRaises(ValueError):
            integrations.to_kml({"cost": "bad"})
        with self.assertRaises(ValueError):
            integrations.to_ics({"legs": ["bad"]}, depart="2026-12-20 08:00")
        with self.assertRaises(ValueError):
            integrations.to_summary({"fills": ["bad"]})
        with self.assertRaises(ValueError):
            integrations.to_summary({"bike": "bad"})
        # Partial bike dict with only kcal does not crash with KeyError
        partial = integrations.to_summary({"bike": {"kcal": 100}})
        self.assertIsInstance(partial, str)
        self.assertNotIn("\u2014", partial)


class MapUrlImportTest(unittest.TestCase):
    def test_google_api_v1_url(self):
        url = (
            "https://www.google.com/maps/dir/?api=1&origin=Boston,+MA"
            "&waypoints=Hartford,+CT|41.3083,-72.9279&destination=New+York,+NY&travelmode=driving"
        )
        got = integrations.parse_map_url(url)
        self.assertEqual(got["kind"], "stops")
        self.assertEqual(got["notes"], [])
        self.assertEqual(
            got["trip"]["stops"],
            [
                {"place": "Boston, MA"},
                {"place": "Hartford, CT"},
                {"place": "41.308300,-72.927900", "at": "41.308300,-72.927900"},
                {"place": "New York, NY"},
            ],
        )

    def test_google_dir_path_with_data_coords(self):
        url = (
            "https://www.google.com/maps/dir/Boston,+MA/New+York,+NY/@41.5,-72.5,8z/"
            "data=!3m1!4b1!4m14!4m13!1m5!1m1!1s0x0!2m2!1d-71.0589!2d42.3601!1m5!1m1!1s0x0!2m2!1d-74.0060!2d40.7128!3e0"
        )
        got = integrations.parse_map_url(url)
        self.assertEqual(
            got["trip"]["stops"],
            [
                {"place": "Boston, MA", "at": "42.360100,-71.058900"},
                {"place": "New York, NY", "at": "40.712800,-74.006000"},
            ],
        )

    def test_google_dir_omitted_origin_and_place_and_viewport(self):
        got = integrations.parse_map_url("https://www.google.co.uk/maps/dir//London,+UK/")
        self.assertEqual(got["trip"]["stops"], [{"place": "London, UK"}])
        self.assertTrue(any("starting point" in n.lower() for n in got["notes"]))

        place = integrations.parse_map_url(
            "https://www.google.com/maps/place/Empire+State+Building/@40.7484,-73.9857,17z/data=!3m1!4b1!3d40.748441!4d-73.985664"
        )
        self.assertEqual(place["trip"]["stops"], [{"place": "Empire State Building", "at": "40.748441,-73.985664"}])

        view = integrations.parse_map_url("https://www.google.com/maps/@42.3601,-71.0589,14z")
        self.assertEqual(view["trip"]["stops"], [{"place": "42.360100,-71.058900", "at": "42.360100,-71.058900"}])

        legacy = integrations.parse_map_url("https://maps.google.com/?saddr=Boston,+MA&daddr=Hartford,+CT+to:New+York,+NY")
        self.assertEqual([s["place"] for s in legacy["trip"]["stops"]], ["Boston, MA", "Hartford, CT", "New York, NY"])

    def test_apple_maps_modern_legacy_and_place(self):
        modern = integrations.parse_map_url(
            "https://maps.apple.com/directions?source=Boston,%20MA&waypoint=Hartford,%20CT&waypoint=41.3083,-72.9279&destination=New%20York,%20NY&mode=driving"
        )
        self.assertEqual(
            modern["trip"]["stops"],
            [
                {"place": "Boston, MA"},
                {"place": "Hartford, CT"},
                {"place": "41.308300,-72.927900", "at": "41.308300,-72.927900"},
                {"place": "New York, NY"},
            ],
        )

        legacy = integrations.parse_map_url("https://maps.apple.com/?saddr=Cupertino,+CA&daddr=San+Francisco,+CA&dirflg=d")
        self.assertEqual([s["place"] for s in legacy["trip"]["stops"]], ["Cupertino, CA", "San Francisco, CA"])

        pin = integrations.parse_map_url("https://maps.apple.com/place?coordinate=37.7749,-122.4194&name=San%20Francisco")
        self.assertEqual(pin["trip"]["stops"], [{"place": "San Francisco", "at": "37.774900,-122.419400"}])

    def test_short_link_redirect_success_and_headers(self):
        seen_requests: list[object] = []
        seen_handlers: list[tuple[object, ...]] = []

        class FakeResp:
            def __init__(self):
                self.closed = False
                self.read_called = False

            def read(self):
                self.read_called = True
                return b"<html>should never be read</html>"

            def close(self):
                self.closed = True

        resp = FakeResp()
        public_dns = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("142.250.80.46", 443))]

        def fake_build_opener(*handlers):
            seen_handlers.append(handlers)
            handler = handlers[-1]

            class FakeOpener:
                def open(self, req, timeout=None):
                    seen_requests.append((req, timeout))
                    handler.location = "https://www.google.com/maps/dir/Boston,+MA/New+York,+NY/"
                    return resp

            return FakeOpener()

        with (
            mock.patch("socket.getaddrinfo", return_value=public_dns),
            mock.patch("urllib.request.build_opener", side_effect=fake_build_opener),
        ):
            got = integrations.parse_map_url("https://maps.app.goo.gl/AbCdEf123")

        self.assertEqual([s["place"] for s in got["trip"]["stops"]], ["Boston, MA", "New York, NY"])
        self.assertEqual(len(seen_requests), 1)
        self.assertTrue(any(isinstance(h, urllib.request.ProxyHandler) and h.proxies == {} for h in seen_handlers[0]))
        req, timeout = seen_requests[0]
        self.assertEqual(req.get_method(), "HEAD")
        self.assertEqual(req.get_header("User-agent"), http.USER_AGENT)
        self.assertGreater(timeout, 0)
        self.assertLessEqual(timeout, integrations.SHORT_LINK_TIMEOUT_S)
        self.assertTrue(resp.closed)
        self.assertFalse(resp.read_called)

    def test_short_link_405_head_falls_back_to_get_and_consent_unwrap(self):
        methods: list[str] = []
        public_dns = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("142.250.80.46", 443))]

        def fake_build_opener(*handlers):
            handler = handlers[-1]

            class FakeOpener:
                def open(self, req, timeout=None):
                    methods.append(req.get_method())
                    if req.get_method() == "HEAD":
                        raise urllib.error.HTTPError(req.full_url, 405, "Method Not Allowed", {}, io.BytesIO(b""))
                    target = urllib.parse.quote("https://www.google.com/maps/dir/Berlin/Paris/", safe="")
                    handler.location = f"https://consent.google.com/m?continue={target}"
                    return io.BytesIO(b"")

            return FakeOpener()

        with (
            mock.patch("socket.getaddrinfo", return_value=public_dns),
            mock.patch("urllib.request.build_opener", side_effect=fake_build_opener),
        ):
            got = integrations.parse_map_url("https://goo.gl/maps/xyz789")

        self.assertEqual(methods, ["HEAD", "GET"])
        self.assertEqual([s["place"] for s in got["trip"]["stops"]], ["Berlin", "Paris"])

    def test_short_link_failures_raise_short_link_error(self):
        public_dns = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("142.250.80.46", 443))]

        # 1. resolve_short=False makes zero network calls
        with (
            mock.patch("urllib.request.build_opener", side_effect=AssertionError("must not call network")),
            self.assertRaises(integrations.ShortLinkError) as ctx,
        ):
            integrations.parse_map_url("https://maps.app.goo.gl/offline", resolve_short=False)
        self.assertIn("address bar", str(ctx.exception))
        self.assertNotIn("--", str(ctx.exception))

        # 2. Offline / DNS failure
        def offline_opener(*_handlers):
            class FakeOpener:
                def open(self, req, timeout=None):
                    raise urllib.error.URLError("offline")
            return FakeOpener()

        with (
            mock.patch("socket.getaddrinfo", return_value=public_dns),
            mock.patch("urllib.request.build_opener", side_effect=offline_opener),
            self.assertRaises(integrations.ShortLinkError) as ctx,
        ):
            integrations.parse_map_url("https://maps.app.goo.gl/offline")
        self.assertIn("Open the link in your browser", str(ctx.exception))

        # 3. Timeout
        def timeout_opener(*_handlers):
            class FakeOpener:
                def open(self, req, timeout=None):
                    raise TimeoutError("timed out")
            return FakeOpener()

        with (
            mock.patch("socket.getaddrinfo", return_value=public_dns),
            mock.patch("urllib.request.build_opener", side_effect=timeout_opener),
            self.assertRaisesRegex(integrations.ShortLinkError, "timed out"),
        ):
            integrations.parse_map_url("https://maps.app.goo.gl/slow")

        # 4. Non-map redirect target rejected (SSRF / non-map safety)
        def evil_opener(*handlers):
            handler = handlers[-1]

            class FakeOpener:
                def open(self, req, timeout=None):
                    handler.location = "https://evil.example.com/phish"
                    return io.BytesIO(b"")
            return FakeOpener()

        with (
            mock.patch("socket.getaddrinfo", return_value=public_dns),
            mock.patch("urllib.request.build_opener", side_effect=evil_opener),
            self.assertRaises(integrations.ShortLinkError),
        ):
            integrations.parse_map_url("https://maps.app.goo.gl/evil")

        # 5. 200 OK HTML page with no Location header
        def html_opener(*_handlers):
            class FakeOpener:
                def open(self, req, timeout=None):
                    return io.BytesIO(b"<html>captcha</html>")
            return FakeOpener()

        with (
            mock.patch("socket.getaddrinfo", return_value=public_dns),
            mock.patch("urllib.request.build_opener", side_effect=html_opener),
            self.assertRaises(integrations.ShortLinkError),
        ):
            integrations.parse_map_url("https://maps.app.goo.gl/blocked")

    def test_short_link_ssrf_url_validation_and_http_exception_guards(self):
        # Reject control chars/tabs, userinfo, non-https, custom ports, and goo.gl/mapsfoo without '/'
        bad_urls = (
            "https://maps.app.goo.gl/foo\tbar",
            "https://maps.app.goo.gl/foo\nbar",
            "https://user:pass@maps.app.goo.gl/abc",
            "http://maps.app.goo.gl/abc",
            "http://maps.app.goo.gl:8000/secret",
            "https://maps.app.goo.gl:8443/secret",
            "https://goo.gl/mapsfoo",
        )
        for u in bad_urls:
            with self.subTest(url=u):
                self.assertFalse(integrations.is_map_url(u))
                with (
                    mock.patch("urllib.request.build_opener", side_effect=AssertionError("must not fetch")),
                    self.assertRaises(ValueError),
                ):
                    integrations.parse_map_url(u)

        # Reject private/loopback/link-local/IPv4-mapped IPv6 DNS resolution before connecting
        for bad_ip in ("127.0.0.1", "10.0.0.1", "169.254.169.254", "::1", "::ffff:127.0.0.1"):
            fam = socket.AF_INET6 if ":" in bad_ip else socket.AF_INET
            fake_dns = [(fam, socket.SOCK_STREAM, 6, "", (bad_ip, 443))]
            with (
                self.subTest(ip=bad_ip),
                mock.patch("socket.getaddrinfo", return_value=fake_dns),
                mock.patch("urllib.request.build_opener", side_effect=AssertionError("must not connect to private IP")),
                self.assertRaisesRegex(integrations.ShortLinkError, "non-public"),
            ):
                integrations.parse_map_url("https://maps.app.goo.gl/ssrf")

        # Catch http.client.InvalidURL / HTTPException as ShortLinkError (never 500)
        public_dns = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("142.250.80.46", 443))]

        def invalid_url_opener(*_handlers):
            class FakeOpener:
                def open(self, req, timeout=None):
                    raise http_client.InvalidURL("URL can't contain control characters")
            return FakeOpener()

        with (
            mock.patch("socket.getaddrinfo", return_value=public_dns),
            mock.patch("urllib.request.build_opener", side_effect=invalid_url_opener),
            self.assertRaises(integrations.ShortLinkError),
        ):
            integrations.parse_map_url("https://maps.app.goo.gl/ctrl")

        # Self-redirect loop stops on hop 1 (only 1 outbound request)
        hops = []

        def loop_opener(*handlers):
            handler = handlers[-1]

            class FakeOpener:
                def open(self, req, timeout=None):
                    hops.append(req.full_url)
                    handler.location = "https://maps.app.goo.gl/loop"
                    return io.BytesIO(b"")
            return FakeOpener()

        with (
            mock.patch("socket.getaddrinfo", return_value=public_dns),
            mock.patch("urllib.request.build_opener", side_effect=loop_opener),
            self.assertRaisesRegex(integrations.ShortLinkError, "loop"),
        ):
            integrations.parse_map_url("https://maps.app.goo.gl/loop")
        self.assertEqual(len(hops), 1)

        # Control chars in Location header rejected cleanly
        def bad_loc_opener(*handlers):
            handler = handlers[-1]

            class FakeOpener:
                def open(self, req, timeout=None):
                    handler.location = "https://www.google.com/maps/dir/A/B\tC"
                    return io.BytesIO(b"")
            return FakeOpener()

        with (
            mock.patch("socket.getaddrinfo", return_value=public_dns),
            mock.patch("urllib.request.build_opener", side_effect=bad_loc_opener),
            self.assertRaises(integrations.ShortLinkError),
        ):
            integrations.parse_map_url("https://maps.app.goo.gl/badloc")

    def test_files_read_delegates_map_urls(self):
        url = "https://maps.apple.com/directions?source=Boston,%20MA&destination=New%20York,%20NY&mode=driving"
        got = files.read(url)
        self.assertEqual(got["kind"], "stops")
        self.assertEqual([s["place"] for s in got["trip"]["stops"]], ["Boston, MA", "New York, NY"])


class FilesGeoFormatsTest(unittest.TestCase):
    def test_format_of_gpx_kml_kmz(self):
        self.assertEqual(files.format_of("route.gpx"), "gpx")
        self.assertEqual(files.format_of("places.kml"), "kml")
        self.assertEqual(files.format_of("map.kmz"), "kmz")
        self.assertEqual(files.format_of("", '<?xml version="1.0"?><gpx version="1.1"></gpx>'), "gpx")
        self.assertEqual(files.format_of("", '<kml xmlns="http://www.opengis.net/kml/2.2"></kml>'), "kml")

    def test_gpx_wpt_only_and_trk_only_endpoints(self):
        wpt_gpx = (
            '<?xml version="1.0"?>'
            '<gpx version="1.1" xmlns="http://www.topografix.com/GPX/1/1">'
            '<wpt lat="42.3601" lon="-71.0589"><name>Boston</name></wpt>'
            '<wpt lat="40.7128" lon="-74.0060"><name>NYC</name></wpt>'
            '</gpx>'
        )
        got = files.read(wpt_gpx, "wpts.gpx")
        self.assertEqual(
            got["trip"]["stops"],
            [
                {"place": "Boston", "at": "42.360100,-71.058900"},
                {"place": "NYC", "at": "40.712800,-74.006000"},
            ],
        )

        # Track-only GPX with 200 dense points -> returns just the 2 endpoints (start & end)
        pts = "".join(f'<trkpt lat="{40.0 + i * 0.01:.5f}" lon="{-74.0 + i * 0.01:.5f}"/>' for i in range(200))
        trk_gpx = f'<gpx version="1.1"><trk><name>Coast</name><trkseg>{pts}</trkseg></trk></gpx>'
        got_trk = files.read(trk_gpx, "track.gpx")
        self.assertEqual(len(got_trk["trip"]["stops"]), 2)
        self.assertEqual(got_trk["trip"]["stops"][0], {"place": "Coast (start)", "at": "40.000000,-74.000000"})
        self.assertEqual(got_trk["trip"]["stops"][1], {"place": "Coast (end)", "at": "41.990000,-72.010000"})

    def test_kml_linestring_fallback_and_kmz_decode(self):
        kml = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<kml xmlns="http://www.opengis.net/kml/2.2"><Document>'
            '<Placemark><name>Boston</name><Point><coordinates>-71.0589,42.3601,0</coordinates></Point></Placemark>'
            '<Placemark><name>Paris</name><Point><coordinates>2.3522,48.8566,0</coordinates></Point></Placemark>'
            '</Document></kml>'
        )
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("__MACOSX/._doc.kml", "junk")
            zf.writestr("doc.kml", kml)
        decoded = files.decode(buf.getvalue())
        got = files.read(decoded, "trip.kmz")
        self.assertEqual(
            got["trip"]["stops"],
            [
                {"place": "Boston", "at": "42.360100,-71.058900"},
                {"place": "Paris", "at": "48.856600,2.352200"},
            ],
        )

        # LineString-only KML falls back to start and end endpoints
        line_kml = (
            '<kml><Document><Placemark><name>Drive</name>'
            '<LineString><coordinates>-71.0589,42.3601,0 -72.5,41.5,0 -74.006,40.7128,0</coordinates></LineString>'
            '</Placemark></Document></kml>'
        )
        got_line = files.read(line_kml, "line.kml")
        self.assertEqual(len(got_line["trip"]["stops"]), 2)
        self.assertEqual(got_line["trip"]["stops"][0]["at"], "42.360100,-71.058900")
        self.assertEqual(got_line["trip"]["stops"][1]["at"], "40.712800,-74.006000")

    def test_xml_and_kmz_security_and_limits(self):
        # Reject DOCTYPE / ENTITY in GPX, KML, and KMZ
        xxe_kml = '<?xml version="1.0"?><!DOCTYPE foo [<!ENTITY xxe SYSTEM "file:///etc/passwd">]><kml></kml>'
        with self.assertRaisesRegex(ValueError, "DOCTYPE|ENTITY"):
            files.read(xxe_kml, "bad.kml")

        xxe_gpx = '<?xml version="1.0"?><!DOCTYPE gpx><gpx version="1.1"></gpx>'
        with self.assertRaisesRegex(ValueError, "DOCTYPE|ENTITY"):
            files.read(xxe_gpx, "bad.gpx")

        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("doc.kml", xxe_kml)
        with self.assertRaisesRegex(ValueError, "DOCTYPE|ENTITY"):
            files.decode(buf.getvalue())

        # Reject oversized decompressed KML inside a small KMZ (zip bomb protection)
        bomb = io.BytesIO()
        with zipfile.ZipFile(bomb, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("doc.kml", "<kml>" + ("A" * (files.MAX_TEXT + 5000)) + "</kml>")
        self.assertLess(len(bomb.getvalue()), files.MAX_TEXT)
        with self.assertRaisesRegex(ValueError, "too large"):
            files.decode(bomb.getvalue())

        # Reject KMZ with no KML inside
        no_kml = io.BytesIO()
        with zipfile.ZipFile(no_kml, "w") as zf:
            zf.writestr("readme.txt", "hi")
        with self.assertRaisesRegex(ValueError, "no.*KML|does not contain a KML"):
            files.decode(no_kml.getvalue())

        # Enforce MAX_STOPS = 50 on GPX and KML
        many_wpts = "".join(f'<wpt lat="{40.0 + i * 0.01:.4f}" lon="-74.0"><name>S{i}</name></wpt>' for i in range(55))
        with self.assertRaisesRegex(ValueError, "50"):
            files.read(f'<gpx version="1.1">{many_wpts}</gpx>', "many.gpx")

        # Encrypted / unsupported-compression / corrupt KMZ errors become ValueError (never 500)
        kmz_ok = io.BytesIO()
        with zipfile.ZipFile(kmz_ok, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("doc.kml", "<kml/>")
        kmz_bytes = kmz_ok.getvalue()
        for exc in (RuntimeError("encrypted"), NotImplementedError("unsupported"), zlib.error("corrupt"), EOFError("truncated")):
            with (
                self.subTest(exc=type(exc).__name__),
                mock.patch("zipfile.ZipFile.open", side_effect=exc),
                self.assertRaisesRegex(ValueError, "KMZ"),
            ):
                files.decode(kmz_bytes)


class ReferencesTest(unittest.TestCase):
    def test_integration_references_present_and_verified(self):
        expected = ("gpx-1-1", "kml-2-2", "google-maps-urls", "apple-maps-urls", "waze-deeplinks")
        for ref_id in expected:
            ref = references.get(ref_id)
            self.assertIsNotNone(ref.url, ref_id)
            self.assertIsNotNone(ref.verified, ref_id)
        md = references.markdown()
        docs_md = (Path(__file__).resolve().parent.parent / "docs" / "REFERENCES.md").read_text()
        self.assertEqual(docs_md, md)
        for ref_id in expected:
            self.assertIn(references.get(ref_id).url, docs_md)


if __name__ == "__main__":
    unittest.main()
