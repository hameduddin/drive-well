"""Tests for Drive Well's pre-bundled Quick Demos (`drivewell/demos.py` and `drivewell/data/demos.json`)."""

from __future__ import annotations

import json
import re
import shlex
import unittest
from unittest import mock

from drivewell import api, cli, demos, files

EXPECTED_IDS = (
    "us-ev",
    "bike-marin-climb",
    "eu-cross-border",
    "metro-day",
    "middle-east",
    "compare-powertrains",
    "east-asia",
    "oceania",
    "africa",
    "south-america",
)
EXPECTED_FEATURED = ("us-ev", "bike-marin-climb", "eu-cross-border", "metro-day", "middle-east")
CLI_FLAG_RE = re.compile(r"(?<!\w)--[a-z][a-z0-9-]+")


def _forbid_network(*args, **kwargs):
    raise AssertionError(f"unexpected network call: {args} {kwargs}")


class DemosTest(unittest.TestCase):
    def setUp(self):
        demos._load.cache_clear()

    def test_zero_network_and_metadata(self):
        with (
            mock.patch("drivewell.http.get_json", _forbid_network),
            mock.patch("drivewell.http.get_bytes", _forbid_network),
            mock.patch("drivewell.http.post_json", _forbid_network),
            mock.patch("drivewell.http.post_form", _forbid_network),
        ):
            items = demos.list_demos()
            self.assertEqual(tuple(d["id"] for d in items), EXPECTED_IDS)
            self.assertEqual(demos.demo_ids(), EXPECTED_IDS)

            featured = demos.list_demos(featured_only=True)
            self.assertEqual(tuple(d["id"] for d in featured), EXPECTED_FEATURED)

            regions = {d["region"] for d in items}
            for region in ("North America", "Europe", "Metro / Local", "Middle East", "Asia", "Oceania", "Africa", "South America"):
                self.assertIn(region, regions)

            for meta in items:
                self.assertEqual(set(meta.keys()), set(demos.META_KEYS))
                self.assertIn(meta["mode"], ("estimate", "compare"))
                self.assertEqual(meta["saved_on"], "2026-12-12")
                self.assertTrue(meta["title"])
                self.assertTrue(meta["subtitle"])
                self.assertTrue(meta["cli"].startswith("python3 -m drivewell "))
                self.assertNotIn("trip", meta)
                self.assertNotIn("result", meta)

    def test_unknown_demo_raises(self):
        with self.assertRaises(ValueError) as ctx:
            demos.get_demo("no-such-demo")
        self.assertIn("unknown demo", str(ctx.exception))

        with self.assertRaises(ValueError) as ctx:
            demos.get_demo("us-evv")
        self.assertIn("us-ev", str(ctx.exception))

    def test_defensive_copy(self):
        a = demos.get_demo("us-ev")
        a["title"] = "MUTATED"
        a["trip"]["stops"][0]["place"] = "MUTATED"
        b = demos.get_demo("us-ev")
        self.assertNotEqual(b["title"], "MUTATED")
        self.assertNotEqual(b["trip"]["stops"][0]["place"], "MUTATED")

    def test_version_matches_page(self):
        raw = json.loads(demos.DATA.read_text(encoding="utf-8"))
        self.assertEqual(raw["version"], api.PAGE)

    def test_every_trip_validates_and_cli_parses(self):
        parser = cli._parser()
        with (
            mock.patch("drivewell.http.get_json", _forbid_network),
            mock.patch("drivewell.http.get_bytes", _forbid_network),
            mock.patch("drivewell.http.post_json", _forbid_network),
            mock.patch("drivewell.http.post_form", _forbid_network),
        ):
            for demo_id in EXPECTED_IDS:
                with self.subTest(demo=demo_id):
                    entry = demos.get_demo(demo_id)
                    trip = entry["trip"]

                    # 1. Pure files.py validation + TOML round-trip
                    checked, notes = files.check(trip)
                    self.assertEqual(notes, [])
                    self.assertGreaterEqual(len(checked["stops"]), 2)
                    self.assertGreaterEqual(len(checked["cars"]), 1)
                    for stop in checked["stops"]:
                        self.assertTrue(stop["place"])
                        self.assertRegex(stop["at"], r"^-?\d+\.\d+,-?\d+\.\d+$")

                    dumped = files.dump(trip, "toml")
                    reread = files.read(dumped, f"{demo_id}.toml")
                    self.assertEqual(reread["kind"], "trip")

                    # 2. Web page_trip carries offline-resolved `found` & `kind` for stateFrom()
                    for_page = demos.get_demo(demo_id, for_page=True)
                    self.assertEqual(for_page["trip"], entry["page_trip"])
                    for car in for_page["trip"]["cars"]:
                        self.assertIn(car["kind"], ("fuel", "EV", "PHEV", "bicycle"))
                        if car.get("preset"):
                            self.assertIsNone(car.get("found"))
                        else:
                            self.assertIsInstance(car.get("found"), dict)
                            for k in ("id", "year", "make", "model", "variant", "kind"):
                                self.assertIn(k, car["found"])

                    # 3. CLI command parses cleanly via drivewell's real argparse parser
                    tokens = shlex.split(entry["cli"])
                    self.assertEqual(tokens[:3], ["python3", "-m", "drivewell"])
                    parsed = parser.parse_args(tokens[3:])
                    self.assertEqual(parsed.command, entry["mode"])

    def test_every_result_matches_page_contract(self):
        for demo_id in EXPECTED_IDS:
            with self.subTest(demo=demo_id):
                entry = demos.get_demo(demo_id)
                r = entry["result"]

                # Common PAGE = 2 fields
                self.assertNotIn("trip_id", r)
                self.assertNotIn("trip_id", demos.get_demo(demo_id, for_page=True)["result"])
                self.assertIn("attention", r)
                self.assertIn("notes", r)
                self.assertIsInstance(r["attention"], list)
                self.assertIsInstance(r["notes"], list)
                self.assertTrue(r.get("geometry"), "geometry must be non-empty for Leaflet")
                self.assertGreaterEqual(len(r["geometry"]), 10)
                for pt in r["geometry"]:
                    self.assertEqual(len(pt), 2)
                    self.assertTrue(-180 <= pt[0] <= 180 and -90 <= pt[1] <= 90)
                self.assertTrue(r.get("references"))
                self.assertGreater(r["distance"], 0)
                self.assertEqual(r["units"], "metric")
                self.assertEqual(r["distance_unit"], "km")

                # Page copy must never contain CLI flags or EPA offline-fallback noise
                for note in r["notes"]:
                    self.assertIsNone(CLI_FLAG_RE.search(note), f"CLI flag leaked into note: {note}")
                    self.assertNotIn("can't be reached", note)

                if entry["mode"] == "compare":
                    self.assertGreaterEqual(len(r["cars"]), 2)
                    self.assertIn("cheapest", r)
                    self.assertIn("lowest_co2", r)
                    self.assertIn("currency", r)
                    self.assertEqual(len(r["stop_points"]), len(r["stops"]))
                    for sp in r["stop_points"]:
                        self.assertIn("lat", sp)
                        self.assertIn("lon", sp)
                        self.assertIn("name", sp)
                    for car in r["cars"]:
                        self.assertIsNone(car["error"])
                        self.assertGreater(car["cost"], 0)
                        self.assertGreater(car["co2_kg"], 0)
                        for note in car.get("notes", []):
                            self.assertIsNone(CLI_FLAG_RE.search(note))
                else:
                    for key in ("cost", "total_cost", "distance", "distance_unit", "units", "stops",
                                "tank", "consumption", "energy", "emissions", "time", "conditions",
                                "factors", "regions", "fills", "router"):
                        self.assertIn(key, r)
                    self.assertGreater(r["total_cost"], 0)
                    self.assertGreater(r["emissions"]["total_kg"], 0)
                    self.assertGreaterEqual(len(r["stops"]), 2)
                    for stop in r["stops"]:
                        self.assertIn("lat", stop)
                        self.assertIn("lon", stop)
                        self.assertNotIn("County", stop["name"])

    def test_regional_showcases(self):
        # 1. US Rockies EV: real fast-charging stop planned
        us_ev = demos.get_demo("us-ev")["result"]
        self.assertIsNotNone(us_ev["charging"])
        self.assertGreaterEqual(len(us_ev["fills"]), 1)
        self.assertEqual(us_ev["cost"]["currency"], "USD")

        # 1b. Cycling Marin Headlands: North America, index 1, human-powered carb burn, hills, bananas & 0 g tailpipe CO2
        listed = demos.list_demos()
        self.assertEqual(listed[1]["id"], "bike-marin-climb")
        self.assertEqual(listed[1]["title"], "Cycling Marin Headlands")
        self.assertEqual(listed[1]["region"], "North America")
        self.assertTrue(listed[1]["featured"])
        bike_demo = demos.get_demo("bike-marin-climb")["result"]
        self.assertEqual(bike_demo["vehicle_kind"], "bicycle")
        self.assertEqual(bike_demo["energy"]["unit"], "kcal")
        self.assertEqual(bike_demo["emissions"]["exhaust_kg"], 0)
        self.assertGreater(bike_demo["emissions"]["total_kg"], 0)
        self.assertFalse(bike_demo["tolls"])
        self.assertEqual(bike_demo["extras"], [])
        self.assertEqual(bike_demo["road_charges"], [])
        self.assertIsInstance(bike_demo.get("bike"), dict)
        self.assertGreater(bike_demo["bike"]["kcal"], 1500)
        self.assertGreater(bike_demo["bike"]["climbing_kcal"], 300)
        self.assertGreater(bike_demo["bike"]["bananas"], 10)
        self.assertGreater(bike_demo["bike"]["vam_m_per_h"], 300)
        self.assertGreater(bike_demo["bike"]["hydration_l"], 0.8)
        self.assertGreater(bike_demo["bike"]["bottles_750ml"], 1.0)
        self.assertGreater(bike_demo["bike"]["total_sodium_mg"], 500)
        self.assertGreater(bike_demo["bike"]["carbs_g_per_hr"], 40)
        self.assertTrue(bike_demo["bike"]["gut_mix"])
        self.assertGreater(bike_demo["bike"]["co2_saved_vs_car_kg"], 8.0)
        self.assertIn("Zero tailpipe CO₂", bike_demo["bike"]["quip"])
        self.assertNotIn("smugness", bike_demo["bike"]["quip"].lower())
        self.assertNotIn("pure leg power", bike_demo["bike"]["quip"].lower())

        # 2. Europe Cross-Border: crosses DE & FR in EUR
        eu = demos.get_demo("eu-cross-border")["result"]
        self.assertEqual(eu["cost"]["currency"], "EUR")
        countries = {g["country"] for g in eu["regions"]}
        self.assertTrue({"DE", "FR"}.issubset(countries))

        # 3. Metro Day: 5 stops, extra cold start after 4h stop, stop-order optimization available
        metro = demos.get_demo("metro-day")["result"]
        self.assertEqual(len(metro["stops"]), 5)
        self.assertGreaterEqual(metro["conditions"]["cold_starts"], 2)
        self.assertIsNotNone(metro["reorder"])
        self.assertIsNone(metro["reorder"]["why"])

        # 4. Middle East: crosses AE & OM with custom prices in AED
        me = demos.get_demo("middle-east")
        self.assertEqual(me["result"]["cost"]["currency"], "AED")
        self.assertTrue({"AE", "OM"}.issubset({g["country"] for g in me["result"]["regions"]}))
        self.assertIn("price_for", me["trip"])

        # 5. Compare Powertrains: 3 cars (gas, PHEV, EV), Prius Prime cheapest, Model 3 lowest CO2
        cmp = demos.get_demo("compare-powertrains")["result"]
        self.assertEqual(len(cmp["cars"]), 3)
        self.assertIn("Prius Prime", cmp["cars"][cmp["cheapest"]]["name"])
        self.assertIn("Model 3", cmp["cars"][cmp["lowest_co2"]]["name"])

        # 6. Oceania (NZ): built-in NZ pricing + NZ Road User Charges (RUC) + fast charging
        nz = demos.get_demo("oceania")["result"]
        self.assertEqual(nz["cost"]["currency"], "NZD")
        self.assertTrue(nz["road_charges"])
        self.assertEqual(nz["road_charges"][0]["country"], "NZ")
        self.assertIsNotNone(nz["charging"])
        self.assertGreaterEqual(len(nz["fills"]), 1)

        # 7. East Asia, Africa, South America currencies & custom prices
        self.assertEqual(demos.get_demo("east-asia")["result"]["cost"]["currency"], "JPY")
        self.assertEqual(demos.get_demo("africa")["result"]["cost"]["currency"], "ZAR")
        self.assertEqual(demos.get_demo("south-america")["result"]["cost"]["currency"], "CLP")


if __name__ == "__main__":
    unittest.main()
