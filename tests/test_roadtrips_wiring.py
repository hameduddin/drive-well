"""Offline wiring tests for the Road Trips Library across API, Web, CLI, and MCP."""

from __future__ import annotations

import contextlib
import http.client
import io
import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from drivewell import api, cli, files, mcp, roadtrips, web
from tests.fakes import FakeWeb, patch_web


def _synthetic_catalog() -> dict:
    """Deterministic synthetic catalog using FakeWeb-friendly coordinates so tests run offline."""
    trips = [
        {
            "id": "us-new-england-coast",
            "title": "New England Corridor: Boston to New York",
            "mode": "driving",
            "region": "north-america",
            "countries": ["US"],
            "stops": [
                {"place": "Boston, Massachusetts, United States", "at": "42.3601,-71.0589"},
                {"place": "Hartford, Connecticut, United States", "at": "41.7658,-72.6734"},
                {"place": "New York, New York, United States", "at": "40.7128,-74.0060"},
            ],
            "round_trip": False,
            "distance_km": 346,
            "days": [1, 2],
            "best_seasons": ["spring", "autumn"],
            "suggested_month": 10,
            "seasonal_notes": "Peak autumn foliage in October; winter brings coastal storms.",
            "themes": ["coastal", "forest", "historic"],
            "ev_readiness": "high",
            "rating": 5.0,
            "designation": "FHWA All-American Road",
            "summary": "Classic northeast corridor from Boston through Connecticut to New York.",
            "photo_query": "New England autumn coast",
            "source_ref": ["osm"],
            "default_prices": None,
            "special_links": [
                {"label": "New England 511", "url": "https://newengland511.org/"},
            ],
        },
        {
            "id": "eu-berlin-paris-loop",
            "title": "Continental Loop: Berlin to Paris",
            "mode": "driving",
            "region": "europe",
            "countries": ["DE", "FR"],
            "stops": [
                {"place": "Berlin, Germany", "at": "52.5200,13.4050"},
                {"place": "Paris, France", "at": "48.8566,2.3522"},
            ],
            "round_trip": True,
            "distance_km": 2100,
            "days": [5, 7],
            "best_seasons": ["summer", "autumn"],
            "suggested_month": 6,
            "seasonal_notes": "Long summer daylight across central Europe.",
            "themes": ["historic", "urban"],
            "ev_readiness": "high",
            "rating": 4.5,
            "designation": "National Tourism Signature Route",
            "summary": "Cross-border grand tour linking Berlin and Paris via motorways and historic towns.",
            "photo_query": "Paris Berlin boulevard",
            "source_ref": ["osm"],
            "default_prices": {
                "DE": {"price": 1.95, "unit": "L", "currency": "EUR"},
                "FR": {"price": 2.05, "unit": "L", "currency": "EUR"},
            },
        },
        {
            "id": "om-muscat-sur-desert",
            "title": "Oman Coast: Muscat to Sur",
            "mode": "driving",
            "region": "middle-east",
            "countries": ["OM"],
            "stops": [
                {"place": "Muscat, Oman", "at": "23.5880,58.3829"},
                {"place": "Sur, Oman", "at": "22.5667,59.5289"},
            ],
            "round_trip": False,
            "distance_km": 210,
            "days": [1, 1],
            "best_seasons": ["winter", "autumn"],
            "suggested_month": 11,
            "seasonal_notes": "Best Nov-Mar; summer coastal heat exceeds 40C.",
            "themes": ["coastal", "desert"],
            "ev_readiness": "sparse",
            "rating": 4.0,
            "designation": "Regional Scenic Drive",
            "summary": "Dramatic limestone wadis and Arabian Sea cliffs south of Muscat.",
            "photo_query": "Wadi Shab Oman",
            "source_ref": ["osm"],
            "default_prices": {
                "OM": {"price": 0.239, "unit": "L", "currency": "OMR"},
            },
        },
        {
            "id": "bike-boston-hartford",
            "title": "New England Greenway: Boston to Hartford",
            "mode": "cycling",
            "region": "north-america",
            "countries": ["US"],
            "stops": [
                {"place": "Boston, Massachusetts, United States", "at": "42.3601,-71.0589"},
                {"place": "Hartford, Connecticut, United States", "at": "41.7658,-72.6734"},
            ],
            "round_trip": False,
            "distance_km": 165,
            "days": [1, 2],
            "best_seasons": ["spring", "summer", "autumn"],
            "suggested_month": 9,
            "seasonal_notes": "Rolling New England rail trails and quiet country roads.",
            "themes": ["forest", "historic"],
            "ev_readiness": "high",
            "rating": 4.5,
            "designation": "Regional Cycling Corridor",
            "summary": "Scenic cycling corridor connecting Boston and Hartford through quiet wooded towns.",
            "photo_query": "New England cycling trail",
            "source_ref": ["osm"],
            "default_prices": None,
        },
    ]
    return {"version": 1, "updated": "2026-12-12", "trips": trips}


def _large_synthetic_catalog(n: int = 25) -> dict:
    base = _synthetic_catalog()
    trips = list(base["trips"])
    for i in range(len(trips), n):
        trips.append(
            {
                **base["trips"][0],
                "id": f"extra-route-{i:02d}",
                "title": f"Extra Scenic Route {i:02d}",
                "distance_km": 100 + i * 25,
                "days": [8, 10] if i % 2 == 0 else [2, 3],
                "rating": 4.0,
            }
        )
    return {"version": 1, "updated": "2026-12-12", "trips": trips}


class _CatalogMixin:
    def patch_catalog(self, catalog: dict | None = None):
        cat = catalog or _synthetic_catalog()
        roadtrips.clear_cache()
        self.addCleanup(roadtrips.clear_cache)
        return mock.patch.object(roadtrips, "load_catalog", return_value=cat)


class RoadTripsApiAndWebTest(_CatalogMixin, unittest.TestCase):
    def setUp(self):
        self.enterContext(self.patch_catalog())
        self.enterContext(patch_web(FakeWeb()))
        self.server = web.make_server("127.0.0.1", 0)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def get(self, path: str) -> tuple[int, dict]:
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=30)
        self.addCleanup(conn.close)
        conn.request("GET", path)
        resp = conn.getresponse()
        return resp.status, json.loads(resp.read())

    def test_list_road_trips_metadata_filters_and_validation(self):
        res = api.list_road_trips()
        self.assertEqual((res["total"], res["catalog_total"], res["updated"]), (4, 4, "2026-12-12"))
        self.assertEqual(
            [t["id"] for t in res["trips"]],
            ["us-new-england-coast", "eu-berlin-paris-loop", "bike-boston-hartford", "om-muscat-sur-desert"],
        )
        # List payload stays lean: enriched links/sources live on get_road_trip
        self.assertTrue(all("links" not in t for t in res["trips"]))
        for meta_key in ("regions", "seasons", "themes", "modes", "ev_levels"):
            self.assertIsInstance(res[meta_key], list)
            self.assertTrue(all("id" in item and "label" in item for item in res[meta_key]), meta_key)
        self.assertEqual(res["facets"]["regions"]["north-america"], 2)
        self.assertEqual(res["facets"]["regions"]["europe"], 1)
        self.assertEqual(res["facets"]["modes"], {"driving": 3, "cycling": 1})

        # Mode filtering
        bike_res = api.list_road_trips(mode="cycling")
        self.assertEqual([t["id"] for t in bike_res["trips"]], ["bike-boston-hartford"])
        drive_res = api.list_road_trips(mode="driving")
        self.assertEqual(drive_res["total"], 3)

        # Bad numeric / enum arguments raise ValueError
        for kwargs in (
            {"min_rating": "abc"},
            {"min_rating": True},
            {"min_rating": 6.0},
            {"limit": -1},
            {"limit": "1.5"},
            {"limit": False},
            {"offset": -2},
            {"offset": "nope"},
            {"region": "atlantis"},
            {"mode": "submarine"},
            {"sort": "popularity"},
        ):
            with self.assertRaises(ValueError, msg=str(kwargs)):
                api.list_road_trips(**kwargs)

    def test_get_road_trip_and_api_request_overrides(self):
        plain = api.get_road_trip("eu-berlin-paris-loop", use_season_date=False)
        self.assertEqual(plain["trip"]["id"], "eu-berlin-paris-loop")
        self.assertEqual(plain["trip"]["sources"][0]["id"], "osm")
        self.assertTrue(plain["trip"]["sources"][0]["note"])
        self.assertTrue(plain["trip"]["sources"][0]["url"])
        self.assertEqual(set(plain["trip"]["links"]), {"google_maps", "photos", "osm"})
        # Round trip: origin == destination (Berlin) with Paris as waypoint
        self.assertIn("origin=52.520000%2C13.405000", plain["trip"]["links"]["google_maps"])
        self.assertIn("destination=52.520000%2C13.405000", plain["trip"]["links"]["google_maps"])
        self.assertIn("waypoints=48.856600%2C2.352200", plain["trip"]["links"]["google_maps"])
        self.assertNotIn("depart", plain["state"])
        self.assertTrue(plain["state"]["round_trip"])
        self.assertEqual(plain["state"]["price_for"], ["DE=1.95 EUR/L", "FR=2.05 EUR/L"])

        seasonal = api.get_road_trip("eu-berlin-paris-loop", use_season_date=True)
        self.assertEqual(seasonal["state"]["depart"], roadtrips.next_season_date(6))

        # api.request merges stops (at coords), round_trip, seasonal depart, and default_prices
        req = api.request({"trip": "eu-berlin-paris-loop", "season_date": True, "l100km": 6})
        self.assertEqual(req.stops, ["52.5200,13.4050", "48.8566,2.3522"])
        self.assertTrue(req.round_trip)
        self.assertEqual(req.conditions.depart.strftime("%Y-%m-%dT%H:%M"), roadtrips.next_season_date(6))
        self.assertAlmostEqual(req.region_prices["DE"].amount, 1.95)
        self.assertAlmostEqual(req.region_prices["FR"].amount, 2.05)

        # Explicit user overrides win over trip defaults (and keep non-overridden countries)
        req_ovr = api.request(
            {
                "trip": "eu-berlin-paris-loop",
                "season_date": True,
                "stops": ["Boston, MA", "New York, NY"],
                "round_trip": False,
                "depart": "2027-01-15 09:30",
                "price_for": ["DE=1.70 EUR/L"],
                "l100km": 6,
            }
        )
        self.assertEqual(req_ovr.stops, ["Boston, MA", "New York, NY"])
        self.assertFalse(req_ovr.round_trip)
        self.assertEqual(req_ovr.conditions.depart.strftime("%Y-%m-%d %H:%M"), "2027-01-15 09:30")
        self.assertAlmostEqual(req_ovr.region_prices["DE"].amount, 1.70)
        self.assertAlmostEqual(req_ovr.region_prices["FR"].amount, 2.05)

        # Explicit whole-trip price suppresses fallback default_prices
        req_price = api.request({"trip": "eu-berlin-paris-loop", "price": "1.60 EUR/L", "l100km": 6})
        self.assertEqual(req_price.region_prices, {})
        self.assertAlmostEqual(req_price.price.amount, 1.60)

        # Cycling trip auto-selects preset="bicycle" unless caller passes an explicit vehicle
        req_bike = api.request({"trip": "bike-boston-hartford"})
        self.assertEqual(req_bike.economy.kind, "bicycle")
        req_bike_ovr = api.request({"trip": "bike-boston-hartford", "l100km": 6})
        self.assertNotEqual(req_bike_ovr.economy.kind, "bicycle")

        # Unknown trip id surfaces cleanly with field="trip"
        with self.assertRaises(ValueError) as ctx:
            api.request({"trip": "no-such-route", "mpg": 30})
        self.assertEqual(getattr(ctx.exception, "about", {}).get("field"), "trip")

    def test_web_get_roadtrips_and_roadtrip_endpoints(self):
        status, data = self.get("/api/roadtrips")
        self.assertEqual(status, 200)
        self.assertEqual((data["total"], data["catalog_total"]), (4, 4))
        self.assertEqual(len(data["regions"]), len(roadtrips.REGIONS))
        self.assertEqual(len(data["modes"]), len(roadtrips.MODES))

        status, bike_data = self.get("/api/roadtrips?mode=cycling")
        self.assertEqual(status, 200)
        self.assertEqual([t["id"] for t in bike_data["trips"]], ["bike-boston-hartford"])

        status, filtered = self.get("/api/roadtrips?q=muscat&region=middle-east&season=winter&theme=desert&mode=driving&days=day&ev=sparse&country=OM&min_rating=4.0&sort=distance&limit=5&offset=0")
        self.assertEqual(status, 200)
        self.assertEqual([t["id"] for t in filtered["trips"]], ["om-muscat-sur-desert"])

        for bad_url in (
            "/api/roadtrips?limit=abc",
            "/api/roadtrips?limit=-1",
            "/api/roadtrips?offset=1.5",
            "/api/roadtrips?min_rating=bad",
            "/api/roadtrips?min_rating=9",
            "/api/roadtrips?region=unknown",
            "/api/roadtrips?mode=boat",
            "/api/roadtrips?sort=bogus",
        ):
            st, err = self.get(bad_url)
            self.assertEqual(st, 400, bad_url)
            self.assertTrue(err.get("error"), bad_url)

        status, item = self.get("/api/roadtrip?id=us-new-england-coast&season_date=1")
        self.assertEqual(status, 200)
        self.assertEqual(item["trip"]["id"], "us-new-england-coast")
        self.assertTrue(item["trip"]["sources"])
        self.assertTrue(item["trip"]["sources"][0]["note"])
        self.assertEqual(set(item["trip"]["links"]), {"google_maps", "photos", "osm"})
        self.assertEqual(item["trip"]["special_links"], [{"label": "New England 511", "url": "https://newengland511.org/"}])
        self.assertEqual(item["state"]["depart"], roadtrips.next_season_date(10))
        self.assertEqual(item["state"]["stops"][0]["at"], "42.3601,-71.0589")

        status, item_no_date = self.get("/api/roadtrip?id=us-new-england-coast&season_date=0")
        self.assertEqual(status, 200)
        self.assertNotIn("depart", item_no_date["state"])

        for flag in ("true", "yes"):
            st, item_flag = self.get(f"/api/roadtrip?id=us-new-england-coast&season_date={flag}")
            self.assertEqual(st, 200, flag)
            self.assertEqual(item_flag["state"]["depart"], roadtrips.next_season_date(10), flag)

        for bad_item in ("/api/roadtrip", "/api/roadtrip?id=", "/api/roadtrip?id=not-a-trip"):
            st, err = self.get(bad_item)
            self.assertEqual(st, 400, bad_item)
            self.assertTrue(err.get("error"), bad_item)


class RoadTripsCliTest(_CatalogMixin, unittest.TestCase):
    def setUp(self):
        self.enterContext(self.patch_catalog())
        self.dir = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def run_cli(self, *args: str, fake: FakeWeb | None = None) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with patch_web(fake or FakeWeb()), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), \
                mock.patch("sys.stdin.isatty", return_value=False), mock.patch("sys.stderr.isatty", return_value=False):
            code = cli.main(list(args))
        return code, out.getvalue(), err.getvalue()

    def test_trips_subcommand_list_filter_detail_and_json(self):
        code, out, err = self.run_cli("trips")
        self.assertEqual(code, 0, err)
        self.assertIn("New England Corridor: Boston to New York (us-new-england-coast)", out)
        self.assertIn("km", out)

        code, out_us, err = self.run_cli("trips", "--units", "us")
        self.assertEqual(code, 0, err)
        self.assertIn("mi", out_us)

        code, out_bike, err = self.run_cli("trips", "--mode", "cycling")
        self.assertEqual(code, 0, err)
        self.assertIn("bike-boston-hartford", out_bike)
        self.assertNotIn("us-new-england-coast", out_bike)

        code, out_m, err = self.run_cli("trips", "--region", "europe", "--season", "summer", "--theme", "historic",
                                        "--mode", "driving", "--days", "week+", "--ev", "high", "--country", "DE",
                                        "--min-rating", "4.5", "--sort", "title", "--limit", "5", "--units", "metric")
        self.assertEqual(code, 0, err)
        self.assertIn("eu-berlin-paris-loop", out_m)
        self.assertIn("2,100 km", out_m)
        self.assertNotIn("us-new-england-coast", out_m)

        code, out_json, err = self.run_cli("trips", "--search", "muscat", "--json")
        self.assertEqual(code, 0, err)
        payload = json.loads(out_json)
        self.assertEqual([t["id"] for t in payload["trips"]], ["om-muscat-sur-desert"])
        self.assertIn("regions", payload)
        self.assertIn("modes", payload)

        code, out_page, err = self.run_cli("trips", "--sort", "title", "--limit", "1", "--offset", "1", "--json")
        self.assertEqual(code, 0, err)
        paged = json.loads(out_page)
        self.assertEqual(paged["total"], 4)
        self.assertEqual([t["id"] for t in paged["trips"]], ["us-new-england-coast"])

        code, _, err = self.run_cli("trips", "--offset", "-1")
        self.assertEqual(code, 1)
        self.assertIn("offset", err)

        code, detail, err = self.run_cli("trips", "eu-berlin-paris-loop", "--units", "metric")
        self.assertEqual(code, 0, err)
        self.assertIn("Continental Loop: Berlin to Paris (eu-berlin-paris-loop)", detail)
        self.assertIn("2,100 km (round trip)", detail)
        self.assertIn("DE: 1.95 EUR/L", detail)

        code, detail_json, err = self.run_cli("trips", "eu-berlin-paris-loop", "--json")
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(detail_json)["id"], "eu-berlin-paris-loop")

        code, _, err = self.run_cli("trips", "does-not-exist")
        self.assertEqual(code, 1)
        self.assertIn("unknown road trip", err)

    def test_estimate_and_compare_with_trip_preserves_coords_and_overrides(self):
        fake = FakeWeb()
        code, out, err = self.run_cli("estimate", "--trip", "eu-berlin-paris-loop", "--season-date", "--l100km", "6", "--no-stations", "--json", fake=fake)
        self.assertEqual(code, 0, err)
        est = json.loads(out)
        # Pre-geocoded `at` coordinates mean ZERO Nominatim /search calls
        self.assertEqual([u for u, _ in fake.calls if u.endswith("/search")], [])
        self.assertTrue(est["round_trip"])
        self.assertAlmostEqual(est["stops"][0]["lat"], 52.52, places=3)
        self.assertAlmostEqual(est["stops"][1]["lat"], 48.8566, places=3)
        # Seasonal departure sets exact suggested_month timestamp on weather timeline
        self.assertTrue(est["weather"])
        self.assertEqual(est["weather"][0]["time"], roadtrips.next_season_date(6))
        # Fallback default_prices applied for both DE and FR
        by_cc = {g["country"]: g["price"]["amount"] for g in est["regions"]}
        self.assertEqual(by_cc, {"DE": 1.95, "FR": 2.05})

        # User --depart, --one-way, and --price-for override trip defaults (while keeping non-overridden FR fallback)
        fake_ovr = FakeWeb()
        code, out, err = self.run_cli(
            "estimate",
            "--trip", "eu-berlin-paris-loop",
            "--season-date",
            "--depart", "2027-01-15 08:00",
            "--one-way",
            "--price-for", "DE=1.70 EUR/L",
            "--l100km", "6",
            "--no-stations",
            "--json",
            fake=fake_ovr,
        )
        self.assertEqual(code, 0, err)
        est_ovr = json.loads(out)
        self.assertFalse(est_ovr["round_trip"])
        self.assertEqual(est_ovr["weather"][0]["time"], "2027-01-15T08:00")
        by_cc_ovr = {g["country"]: g["price"]["amount"] for g in est_ovr["regions"]}
        self.assertEqual(by_cc_ovr, {"DE": 1.70, "FR": 2.05})

        # User --price overrides all fallback default_prices
        code, out, err = self.run_cli("estimate", "--trip", "eu-berlin-paris-loop", "--price", "1.60 EUR/L", "--l100km", "6", "--no-stations", "--json")
        self.assertEqual(code, 0, err)
        est_p = json.loads(out)
        self.assertEqual({g["price"]["amount"] for g in est_p["regions"]}, {1.60})

        # --save-config saves human-readable stop names alongside pre-geocoded coordinates and strips trip/season_date
        saved = self.dir / "saved.toml"
        code, _, err = self.run_cli("estimate", "--trip", "us-new-england-coast", "--season-date", "--mpg", "30", "--no-stations", "--save-config", str(saved))
        self.assertEqual(code, 0, err)
        reloaded = files.read(saved.read_text(encoding="utf-8"), "saved.toml")["trip"]
        self.assertEqual(reloaded["stops"][0]["place"], "Boston, Massachusetts, United States")
        self.assertEqual(reloaded["stops"][0]["at"], "42.360100,-71.058900")
        self.assertEqual(reloaded["depart"], roadtrips.next_season_date(10))
        self.assertNotIn("trip", reloaded)
        self.assertNotIn("season_date", reloaded)

        # Cycling --trip automatically selects bicycle preset unless an explicit vehicle is passed
        code, out_bike, err = self.run_cli("estimate", "--trip", "bike-boston-hartford", "--no-stations", "--json")
        self.assertEqual(code, 0, err)
        est_bike = json.loads(out_bike)
        self.assertEqual(est_bike["vehicle_kind"], "bicycle")

        code, out_bike_car, err = self.run_cli("estimate", "--trip", "bike-boston-hartford", "--l100km", "6", "--no-stations", "--json")
        self.assertEqual(code, 0, err)
        est_bike_car = json.loads(out_bike_car)
        self.assertNotEqual(est_bike_car["vehicle_kind"], "bicycle")

        # compare --trip works cleanly with 0 Nominatim /search calls and preserves overrides
        fake_cmp = FakeWeb()
        code, out, err = self.run_cli(
            "compare",
            "--trip", "eu-berlin-paris-loop",
            "--season-date",
            "--price-for", "DE=1.75 EUR/L",
            "--car", "l100km=6; name=Petrol",
            "--car", "l100km=8; name=Van",
            "--no-stations",
            "--json",
            fake=fake_cmp,
        )
        self.assertEqual(code, 0, err)
        cmp_res = json.loads(out)
        self.assertEqual([u for u, _ in fake_cmp.calls if u.endswith("/search")], [])
        self.assertTrue(cmp_res["round_trip"])
        self.assertEqual(len(cmp_res["cars"]), 2)
        self.assertEqual({p["amount"] for p in cmp_res["cars"][0]["prices"]}, {1.75, 2.05})


class RoadTripsMcpTest(_CatalogMixin, unittest.TestCase):
    def talk(self, *messages: dict, fake: FakeWeb | None = None) -> list[dict]:
        out = io.StringIO()
        with patch_web(fake or FakeWeb()):
            mcp.Server(io.StringIO("".join(json.dumps({"jsonrpc": "2.0", **m}) + "\n" for m in messages)), out).run()
        return [json.loads(line) for line in out.getvalue().splitlines()]

    def use(self, name: str, fake: FakeWeb | None = None, **args) -> dict:
        return self.talk({"id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}}, fake=fake)[-1]["result"]

    def test_mcp_schemas_clean_and_find_road_trips_default_limit(self):
        tools = {t["name"]: t for t in mcp.tools()}
        self.assertIn("find_road_trips", tools)
        self.assertIn("find_road_trips", mcp.INSTRUCTIONS)
        self.assertNotRegex(json.dumps(list(tools.values())), r"--[a-z][\w-]*")
        rt_props = tools["find_road_trips"]["inputSchema"]["properties"]
        self.assertEqual(rt_props["offset"]["type"], "integer")
        self.assertEqual(rt_props["mode"]["enum"], ["driving", "cycling"])
        est_props = tools["estimate_trip"]["inputSchema"]["properties"]
        self.assertEqual(est_props["trip"]["type"], ["string", "object"])
        self.assertEqual(est_props["season_date"]["type"], "boolean")

        with self.patch_catalog(_large_synthetic_catalog(25)):
            default_res = self.use("find_road_trips")
            self.assertFalse(default_res["isError"], default_res)
            sc = default_res["structuredContent"]
            self.assertEqual((sc["total"], sc["catalog_total"], len(sc["trips"])), (25, 25, 20))

            page2 = self.use("find_road_trips", limit=5, offset=20)
            self.assertFalse(page2["isError"], page2)
            sc2 = page2["structuredContent"]
            self.assertEqual((sc2["total"], sc2["catalog_total"], len(sc2["trips"])), (25, 25, 5))
            first_ids = {t["id"] for t in sc["trips"]}
            second_ids = {t["id"] for t in sc2["trips"]}
            self.assertTrue(first_ids.isdisjoint(second_ids))
            self.assertEqual(len(first_ids | second_ids), 25)

            filtered = self.use("find_road_trips", region="middle-east", season="winter", limit=5)
            self.assertFalse(filtered["isError"], filtered)
            self.assertEqual([t["id"] for t in filtered["structuredContent"]["trips"]], ["om-muscat-sur-desert"])

            bike_only = self.use("find_road_trips", mode="cycling")
            self.assertFalse(bike_only["isError"], bike_only)
            self.assertEqual([t["id"] for t in bike_only["structuredContent"]["trips"]], ["bike-boston-hartford"])

            bad = self.use("find_road_trips", region="mars")
            self.assertTrue(bad["isError"])
            self.assertNotRegex(bad["content"][0]["text"], r"--[a-z]")

            bad_off = self.use("find_road_trips", offset=-1)
            self.assertTrue(bad_off["isError"])
            self.assertNotRegex(bad_off["content"][0]["text"], r"--[a-z]")

    def test_mcp_estimate_compare_and_write_with_road_trip_id(self):
        with self.patch_catalog():
            fake = FakeWeb()
            got = self.use("estimate_trip", fake=fake, trip="eu-berlin-paris-loop", season_date=True, l100km=6, no_stations=True)
            self.assertFalse(got["isError"], got)
            sc = got["structuredContent"]
            self.assertEqual([u for u, _ in fake.calls if u.endswith("/search")], [])
            self.assertTrue(sc["round_trip"])
            self.assertEqual({g["country"]: g["price"]["amount"] for g in sc["regions"]}, {"DE": 1.95, "FR": 2.05})
            self.assertEqual(sc["weather"][0]["time"], roadtrips.next_season_date(6))

            # Overrides in MCP estimate_trip
            got_ovr = self.use(
                "estimate_trip",
                trip="eu-berlin-paris-loop",
                season_date=True,
                depart="2027-02-01 09:00",
                round_trip=False,
                price_for=["DE=1.65 EUR/L"],
                l100km=6,
                no_stations=True,
            )
            self.assertFalse(got_ovr["isError"], got_ovr)
            sc_ovr = got_ovr["structuredContent"]
            self.assertFalse(sc_ovr["round_trip"])
            self.assertEqual(sc_ovr["weather"][0]["time"], "2027-02-01T09:00")
            self.assertEqual({g["country"]: g["price"]["amount"] for g in sc_ovr["regions"]}, {"DE": 1.65, "FR": 2.05})

            # compare_cars with road trip id
            cmp_res = self.use("compare_cars", trip="us-new-england-coast", cars=[{"mpg": 30}, {"mpg": 20}], no_stations=True)
            self.assertFalse(cmp_res["isError"], cmp_res)
            self.assertEqual(cmp_res["structuredContent"]["cheapest"], 0)

            # write_trip_file with road trip id preserves place names and coordinates
            written = self.use("write_trip_file", format="toml", trip="us-new-england-coast", season_date=True, mpg=30)
            self.assertFalse(written["isError"], written)
            reloaded = files.read(written["structuredContent"]["text"], "trip.toml")["trip"]
            self.assertEqual(reloaded["stops"][0]["place"], "Boston, Massachusetts, United States")
            self.assertEqual(reloaded["stops"][0]["at"], "42.360100,-71.058900")
            self.assertEqual(reloaded["depart"], roadtrips.next_season_date(10))

            # Cycling road trip auto-selects bicycle preset in MCP estimate_trip
            got_bike = self.use("estimate_trip", trip="bike-boston-hartford", no_stations=True)
            self.assertFalse(got_bike["isError"], got_bike)
            self.assertEqual(got_bike["structuredContent"]["vehicle_kind"], "bicycle")

            # Unknown road trip id returns clean error
            bad = self.use("estimate_trip", trip="missing-trip-id", mpg=30)
            self.assertTrue(bad["isError"])
            self.assertIn("unknown road trip", bad["content"][0]["text"])


if __name__ == "__main__":
    unittest.main()
