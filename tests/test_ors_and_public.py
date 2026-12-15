"""Offline tests for OpenRouteService routing/elevation/geocoding, DRIVEWELL_PUBLIC compliance, and public web hardening."""

from __future__ import annotations

import contextlib
from http.client import HTTPConnection
import io
import json
import os
import threading
import unittest
from pathlib import Path
from unittest import mock

from drivewell import api, cli, config, explore, fuels, geo, http, prices, references, routing, stations, trip, web, world_prices
from drivewell.routing import ors
from tests.fakes import FakeWeb, patch_web


def _ors_geojson(
    coords: list[list[float]],
    distance_m: float = 120_000.0,
    duration_s: float = 4200.0,
    waycat: list[list[int]] | None = None,
    tollways: list[list[int]] | None = None,
    way_points: list[int] | None = None,
) -> dict:
    n = len(coords) - 1
    return {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "geometry": {"type": "LineString", "coordinates": coords},
                "properties": {
                    "segments": [{"distance": distance_m, "duration": duration_s}],
                    "summary": {"distance": distance_m, "duration": duration_s},
                    "way_points": way_points if way_points is not None else [0, n],
                    "extras": {
                        "waycategory": {"values": waycat if waycat is not None else [[0, n, 1]]},
                        "tollways": {"values": tollways if tollways is not None else [[0, n, 0]]},
                    },
                },
            }
        ],
    }


class ConfigAndKeysTest(unittest.TestCase):
    def test_config_helpers(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertIsNone(config.ors_key())
            self.assertFalse(config.is_public())
            self.assertEqual(config.allowed_hosts(), [])
            self.assertIsNone(config.turnstile_secret())
            self.assertIsNone(config.turnstile_sitekey())
            self.assertEqual(config.turnstile_hostnames(), set())
            self.assertEqual(config.proxy_secret(), "")

        env = {
            "DRIVEWELL_ORS_KEY": "  ors-secret-123  ",
            "DRIVEWELL_PUBLIC": "YES",
            "DRIVEWELL_ALLOWED_HOSTS": "drivewell.benchwork.ca, https://alt.benchwork.ca:443/path, drivewell.benchwork.ca",
            "TURNSTILE_SECRET": "ts-sec-456",
            "TURNSTILE_SITEKEY": "0x4AAAAAAA_sitekey",
            "TURNSTILE_HOSTNAMES": "drivewell.benchwork.ca, staging.benchwork.ca",
            "DRIVEWELL_PROXY_SECRET": "  proxy-sec-789  ",
        }
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(config.ors_key(), "ors-secret-123")
            self.assertTrue(config.is_public())
            self.assertEqual(config.allowed_hosts(), ["drivewell.benchwork.ca", "alt.benchwork.ca"])
            self.assertEqual(config.turnstile_secret(), "ts-sec-456")
            self.assertEqual(config.turnstile_sitekey(), "0x4AAAAAAA_sitekey")
            self.assertEqual(config.turnstile_hostnames(), {"drivewell.benchwork.ca", "staging.benchwork.ca"})
            self.assertEqual(config.proxy_secret(), "proxy-sec-789")

        for val, want in (("1", True), ("true", True), ("True", True), ("yes", True), ("0", False), ("false", False), ("", False)):
            with mock.patch.dict(os.environ, {"DRIVEWELL_PUBLIC": val}, clear=True):
                self.assertEqual(config.is_public(), want, val)

    def test_eia_and_nextgis_drivewell_env_fallbacks_and_scrubbing(self):
        with mock.patch("drivewell.config.keychain", lambda item: None):
            prices._eia_key_cache.clear()
            stations._nextgis_key.clear()
            with mock.patch.dict(os.environ, {"DRIVEWELL_EIA_KEY": "eia-cf-key", "DRIVEWELL_NEXTGIS_KEY": "ng-cf-key"}, clear=True):
                self.assertEqual(prices.eia_key(), "eia-cf-key")
                self.assertEqual(stations.nextgis_key(), "ng-cf-key")
                self.assertNotIn("ng-cf-key", stations._hide_key("failed with ng-cf-key"))
                scrubbed = http._scrub_secrets("leak eia-cf-key and ng-cf-key")
                self.assertNotIn("eia-cf-key", scrubbed)
                self.assertNotIn("ng-cf-key", scrubbed)
            prices._eia_key_cache.clear()
            stations._nextgis_key.clear()
            with mock.patch.dict(
                os.environ,
                {"DRIVEWELL_ORS_KEY": "ors-secret-xyz", "TURNSTILE_SECRET": "ts-sec-xyz", "DRIVEWELL_PROXY_SECRET": "proxy-sec-xyz"},
                clear=True,
            ):
                scrubbed = http._scrub_secrets("bad ors-secret-xyz, ts-sec-xyz, and proxy-sec-xyz")
                self.assertNotIn("ors-secret-xyz", scrubbed)
                self.assertNotIn("ts-sec-xyz", scrubbed)
                self.assertNotIn("proxy-sec-xyz", scrubbed)

    def test_theme_and_parent_site_validation(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(config.theme(), "")
            self.assertEqual(config.parent_site(), ("", ""))

        with mock.patch.dict(os.environ, {"DRIVEWELL_THEME": "  BenchWork-2  "}, clear=True):
            self.assertEqual(config.theme(), "benchwork-2")

        for bad_theme in ("../etc", "a/b", "foo.css", "foo_bar", "bench work", "benchwork;alert(1)"):
            with mock.patch.dict(os.environ, {"DRIVEWELL_THEME": bad_theme}, clear=True):
                self.assertEqual(config.theme(), "", bad_theme)

        with mock.patch.dict(os.environ, {"DRIVEWELL_PARENT_URL": "https://benchwork.ca"}, clear=True):
            self.assertEqual(config.parent_site(), ("https://benchwork.ca", "benchwork.ca"))

        with mock.patch.dict(
            os.environ,
            {"DRIVEWELL_PARENT_URL": "https://benchwork.ca/projects", "DRIVEWELL_PARENT_NAME": "  Benchwork  "},
            clear=True,
        ):
            self.assertEqual(config.parent_site(), ("https://benchwork.ca/projects", "Benchwork"))

        with mock.patch.dict(os.environ, {"DRIVEWELL_PARENT_URL": "http://localhost:4321/"}, clear=True):
            self.assertEqual(config.parent_site(), ("http://localhost:4321/", "localhost"))

        for unsafe_url in (
            "javascript:alert(1)",
            "JAVASCRIPT:alert(1)",
            "data:text/html,<script>alert(1)</script>",
            "ftp://benchwork.ca",
            "//benchwork.ca",
            "/relative/path",
            "https://",
            "https://benchwork.ca\nX-Injected: 1",
        ):
            with mock.patch.dict(
                os.environ,
                {"DRIVEWELL_PARENT_URL": unsafe_url, "DRIVEWELL_PARENT_NAME": "ShouldIgnore"},
                clear=True,
            ):
                self.assertEqual(config.parent_site(), ("", ""), unsafe_url)


class OrsRoutingTest(unittest.TestCase):
    def test_car_routing_elevation_waycategory_tolls_and_no_key_leak(self):
        secret_key = "ors-super-secret-token-999"
        seen: list[tuple[str, dict, dict]] = []
        coords_3d = [
            [-71.0589, 42.3601, 10.0],
            [-71.4000, 42.1000, 210.0],
            [-71.8000, 41.9000, 360.0],
            [-72.2000, 41.8000, 120.0],
            [-72.6734, 41.7658, 25.0],
        ]
        # Edge 0: local (0), Edge 1: highway (1) + toll, Edge 2: tunnel+highway (33), Edge 3: ferry (4)
        payload = _ors_geojson(
            coords_3d,
            distance_m=160_000.0,
            duration_s=6400.0,
            waycat=[[0, 1, 0], [1, 2, 1], [2, 3, 33], [3, 4, 4]],
            tollways=[[0, 1, 0], [1, 2, 1], [2, 4, 0]],
        )

        fake = FakeWeb()
        def fake_post(url, body, **kw):
            seen.append((url, body, kw.get("headers") or {}))
            if "/v2/directions/" in url:
                return payload
            return fake.post_json(url, body, **kw)

        with patch_web(fake), mock.patch("drivewell.http.post_json", fake_post), mock.patch.dict(
            os.environ, {"DRIVEWELL_ORS_KEY": secret_key, "DRIVEWELL_ROUTER": ""}, clear=False
        ):
            p1 = geo.Place("Boston, MA", "Boston, Massachusetts", "Boston, Massachusetts, United States", 42.3601, -71.0589, "us", "United States", "MA")
            p2 = geo.Place("Hartford, CT", "Hartford, Connecticut", "Hartford, Connecticut, United States", 41.7658, -72.6734, "us", "United States", "CT")
            r = routing.route([p1, p2], with_geometry=True, ferries=True)

            self.assertEqual(r.router, "ors")
            self.assertEqual(len(seen), 1)
            req_url, req_body, req_headers = seen[0]
            self.assertEqual(req_url, "https://api.heigit.org/openrouteservice/v2/directions/driving-car/geojson")
            self.assertNotIn(secret_key, req_url)
            self.assertNotIn(secret_key, json.dumps(req_body))
            self.assertEqual(req_headers.get("Authorization"), secret_key)
            self.assertIn("application/geo+json", req_headers.get("Accept", ""))
            self.assertTrue(req_body["elevation"])
            self.assertFalse(req_body["instructions"])
            self.assertEqual(req_body["extra_info"], ["waycategory", "tollways"])

            # Verify cache directory never stores key in filenames
            cache_dir = Path(os.environ["DRIVEWELL_CACHE_DIR"])
            for f in cache_dir.iterdir():
                self.assertNotIn(secret_key, f.name)

            # 2D geometry + 3D heights populated
            self.assertIsNotNone(r.geometry)
            self.assertTrue(all(len(pt) == 2 for pt in r.geometry))
            self.assertIsNotNone(r.heights)
            self.assertEqual(len(r.heights), 5)
            self.assertAlmostEqual(r.heights[0][1], 10.0)
            self.assertAlmostEqual(r.heights[2][1], 360.0)

            # Waycategory & tollways parsed cleanly
            self.assertEqual(r.tolls, [True])
            self.assertTrue(any(s.motorway for s in r.segments))
            self.assertTrue(any(s.ferry for s in r.segments))
            self.assertTrue(any(s.structure for s in r.segments))

            # Full trip estimation uses ORS 3D heights without calling Valhalla /height!
            with mock.patch("drivewell.routing.valhalla.heights", side_effect=AssertionError("must not call Valhalla heights")):
                res = trip.plan_trip(
                    trip.TripRequest(
                        stops=["Boston, MA", "Hartford, CT"],
                        economy=trip.economies.manual(mpg=30),
                        price=3.5,
                        find_stations=False,
                        weather=False,
                        hills=True,
                    ),
                    places=[p1, p2],
                    route=r,
                )
            self.assertEqual(res["router"], "ors")
            self.assertTrue(res["tolls"])
            self.assertEqual(res["ferries"]["crossings"], 1)
            self.assertTrue(res["effects"]["hills_known"])
            self.assertIn("ors-api", {ref["id"] for ref in res["references"]})

    def test_bicycle_routing_and_avoid_ferries(self):
        seen: list[tuple[str, dict, dict]] = []
        coords_3d = [
            [-123.1207, 49.2827, 5.0],
            [-123.1350, 49.3000, 120.0],
            [-123.1500, 49.3200, 15.0],
        ]
        payload = _ors_geojson(coords_3d, distance_m=15_000.0, duration_s=2700.0, waycat=[[0, 2, 64]], tollways=[[0, 2, 0]])

        def fake_post(url, body, **kw):
            seen.append((url, body, kw.get("headers") or {}))
            return payload

        with patch_web(FakeWeb()), mock.patch("drivewell.http.post_json", fake_post), mock.patch.dict(
            os.environ, {"DRIVEWELL_ORS_KEY": "bike-key", "DRIVEWELL_ROUTER": ""}, clear=False
        ):
            p1 = geo.Place("A", "A", "A", 49.2827, -123.1207, "ca", "Canada", "BC")
            p2 = geo.Place("B", "B", "B", 49.3200, -123.1500, "ca", "Canada", "BC")
            r = routing.route([p1, p2], with_geometry=True, ferries=False, bicycle=True)
            self.assertEqual(r.router, "ors")
            self.assertEqual(seen[0][0], "https://api.heigit.org/openrouteservice/v2/directions/cycling-regular/geojson")
            self.assertIn("application/geo+json", seen[0][2].get("Accept", ""))
            self.assertEqual(seen[0][1].get("options"), {"avoid_features": ["ferries"]})
            self.assertIsNotNone(r.heights)

    def test_route_cap_6000km_and_cli_router_flag(self):
        p_ny = geo.Place("NY", "NY", "NY", 40.7128, -74.0060, "us")
        p_tyo = geo.Place("Tokyo", "Tokyo", "Tokyo", 35.6762, 139.6503, "jp")
        with patch_web(FakeWeb()), mock.patch.dict(os.environ, {"DRIVEWELL_ORS_KEY": "k"}, clear=False):
            with self.assertRaises(http.FetchError) as ctx:
                ors.route([p_ny, p_tyo])
            self.assertIn("6,000 km", str(ctx.exception))

        args = cli._parser().parse_args(["estimate", "Boston, MA", "New York, NY", "--mpg", "30", "--router", "ors"])
        self.assertEqual(args.router, "ors")
        req = cli.build_request(args)
        self.assertEqual(req.router, "ors")

    def test_valhalla_untouched_when_ors_key_unset(self):
        fake = FakeWeb()
        with patch_web(fake), mock.patch.dict(os.environ, {"DRIVEWELL_ORS_KEY": "", "DRIVEWELL_ROUTER": ""}, clear=False):
            p1 = geo.geocode("Boston, MA")
            p2 = geo.geocode("New York, NY")
            r = routing.route([p1, p2])
            self.assertEqual(r.router, "valhalla")

    def test_ors_omitted_segments_2_stop_and_3_stop(self):
        p1 = geo.Place("Boston, MA", "Boston, Massachusetts", "Boston, Massachusetts, United States", 42.3601, -71.0589, "us", "United States", "MA")
        p2 = geo.Place("Hartford, CT", "Hartford, Connecticut", "Hartford, Connecticut, United States", 41.7658, -72.6734, "us", "United States", "CT")
        p3 = geo.Place("New York, NY", "New York, New York", "New York, New York, United States", 40.7128, -74.0060, "us", "United States", "NY")

        coords_2 = [
            [-71.0589, 42.3601, 10.0],
            [-71.8000, 41.9000, 260.0],
            [-72.6734, 41.7658, 25.0],
        ]
        payload_2 = {
            "type": "FeatureCollection",
            "features": [
                {
                    "type": "Feature",
                    "geometry": {"type": "LineString", "coordinates": coords_2},
                    "properties": {
                        "summary": {"distance": 160_000.0, "duration": 6400.0},
                        "way_points": [0, 2],
                        "extras": {
                            "waycategory": {"values": [[0, 1, 1], [1, 2, 0]]},
                            "tollways": {"values": [[0, 1, 1], [1, 2, 0]]},
                        },
                    },
                }
            ],
        }

        # 3-stop trip: leg 0 covers 2 shorter edges, leg 1 covers 3 longer edges
        coords_3 = [
            [-71.0589, 42.3601, 10.0],
            [-71.4000, 42.1000, 120.0],
            [-71.7000, 41.9000, 200.0],
            [-72.4000, 41.5000, 150.0],
            [-73.2000, 41.1000, 80.0],
            [-74.0060, 40.7128, 15.0],
        ]
        payload_3 = {
            "type": "FeatureCollection",
            "features": [
                {
                    "type": "Feature",
                    "geometry": {"type": "LineString", "coordinates": coords_3},
                    "properties": {
                        "summary": {"distance": 350_000.0, "duration": 12_600.0},
                        "way_points": [0, 2, 5],
                        "extras": {
                            "waycategory": {"values": [[0, 2, 0], [2, 5, 1]]},
                            "tollways": {"values": [[0, 2, 0], [2, 5, 1]]},
                        },
                    },
                }
            ],
        }

        payload_empty = {
            "type": "FeatureCollection",
            "features": [
                {
                    "type": "Feature",
                    "geometry": {"type": "LineString", "coordinates": [[-71.0, 42.0], [-71.0, 42.0]]},
                    "properties": {"summary": {}},
                }
            ],
        }

        responses = [payload_2, payload_3, payload_empty]

        def fake_post(url, body, **kw):
            return responses.pop(0)

        with patch_web(FakeWeb()), mock.patch("drivewell.http.post_json", fake_post), mock.patch.dict(
            os.environ, {"DRIVEWELL_ORS_KEY": "ors-no-seg-key", "DRIVEWELL_ROUTER": "ors"}, clear=False
        ):
            r2 = routing.route([p1, p2], with_geometry=True)
            self.assertEqual(r2.router, "ors")
            self.assertEqual(r2.distance_m, 160_000.0)
            self.assertEqual(r2.duration_s, 6400.0)
            self.assertEqual(r2.legs, [(160_000.0, 6400.0)])
            self.assertEqual(r2.tolls, [True])
            self.assertIsNotNone(r2.geometry)
            self.assertIsNotNone(r2.heights)
            self.assertEqual(len(r2.heights), 3)
            self.assertTrue(any(s.motorway for s in r2.segments))

            r3 = routing.route([p1, p2, p3], with_geometry=True)
            self.assertEqual(r3.router, "ors")
            self.assertEqual(len(r3.legs), 2)
            self.assertAlmostEqual(sum(d for d, _ in r3.legs), 350_000.0, places=3)
            self.assertAlmostEqual(sum(t for _, t in r3.legs), 12_600.0, places=3)
            self.assertLess(r3.legs[0][0], r3.legs[1][0])
            self.assertLess(r3.legs[0][1], r3.legs[1][1])
            cum = stations.cumulative_km([[c[0], c[1]] for c in coords_3])
            expected_ratio = cum[2] / cum[5]
            self.assertAlmostEqual(r3.legs[0][0] / 350_000.0, expected_ratio, places=6)
            self.assertEqual(len(r3.leg_shapes), 2)
            self.assertEqual(len(r3.leg_shapes[0]), 3)
            self.assertEqual(len(r3.leg_shapes[1]), 4)
            self.assertEqual(r3.tolls, [False, True])
            self.assertIsNotNone(r3.heights)
            self.assertEqual(len(r3.heights), 6)

            with self.assertRaises(geo.GeoError):
                ors.route([p2, p3])

    def test_ors_2010_routable_point_retry_and_stderr_logging(self):
        secret_key = "ors-retry-secret-key"
        p1 = geo.Place("Boston, MA", "Boston, Massachusetts", "Boston, Massachusetts, United States", 42.3601, -71.0589, "us", "United States", "MA")
        p2 = geo.Place("Hartford, CT", "Hartford, Connecticut", "Hartford, Connecticut, United States", 41.7658, -72.6734, "us", "United States", "CT")
        coords = [[-71.0589, 42.3601, 10.0], [-72.6734, 41.7658, 25.0]]
        ok_payload = {
            "type": "FeatureCollection",
            "features": [
                {
                    "type": "Feature",
                    "geometry": {"type": "LineString", "coordinates": coords},
                    "properties": {
                        "summary": {"distance": 150_000.0, "duration": 6000.0},
                        "way_points": [0, 1],
                        "extras": {
                            "waycategory": {"values": [[0, 1, 1]]},
                            "tollways": {"values": [[0, 1, 0]]},
                        },
                    },
                }
            ],
        }

        seen_bodies: list[dict] = []

        def fake_post_retry(url, body, **kw):
            seen_bodies.append(dict(body))
            if len(seen_bodies) == 1:
                raise http.FetchError(
                    "api.heigit.org answered HTTP 404: Could not find routable point within a radius of 350.0 meters of specified coordinate 0"
                )
            return ok_payload

        with patch_web(FakeWeb()), mock.patch("drivewell.http.post_json", fake_post_retry), mock.patch.dict(
            os.environ, {"DRIVEWELL_ORS_KEY": secret_key, "DRIVEWELL_ROUTER": "ors"}, clear=False
        ):
            r = routing.route([p1, p2], with_geometry=True)
            self.assertEqual(r.router, "ors")
            self.assertEqual(len(seen_bodies), 2)
            self.assertNotIn("radiuses", seen_bodies[0])
            self.assertEqual(seen_bodies[1].get("radiuses"), [-1, -1])
            self.assertEqual(r.distance_m, 150_000.0)

        # When all routers fail, route() logs scrubbed summary to sys.stderr without leaking keys
        def fake_post_fail(url, body, **kw):
            raise http.FetchError(f"api.heigit.org answered HTTP 404: error 2010 with {secret_key}")

        err_buf = io.StringIO()
        with patch_web(FakeWeb()), mock.patch("drivewell.http.post_json", fake_post_fail), mock.patch.dict(
            os.environ, {"DRIVEWELL_ORS_KEY": secret_key, "DRIVEWELL_ROUTER": "ors"}, clear=False
        ), contextlib.redirect_stderr(err_buf):
            with self.assertRaises(geo.GeoError):
                routing.route([p1, p2])
        logged = err_buf.getvalue()
        self.assertIn("route fail (ors):", logged)
        self.assertIn("2010", logged)
        self.assertNotIn(secret_key, logged)


class OrsPeliasGeoTest(unittest.TestCase):
    def test_geocode_autocomplete_reverse_house_numbers_and_no_counties(self):
        secret_key = "pelias-secret-key-777"
        calls: list[tuple[str, dict, dict]] = []

        def fake_get(url, params=None, **kw):
            calls.append((url, dict(params or {}), dict(kw.get("headers") or {})))
            if url == "https://api.heigit.org/pelias/v1/search":
                return {
                    "type": "FeatureCollection",
                    "features": [
                        {
                            "type": "Feature",
                            "geometry": {"type": "Point", "coordinates": [-71.0972, 42.3467]},
                            "properties": {
                                "layer": "address",
                                "name": "4 Jersey Street",
                                "housenumber": "4",
                                "street": "Jersey Street",
                                "locality": "Boston",
                                "county": "Suffolk County",
                                "region": "Massachusetts",
                                "region_a": "MA",
                                "postalcode": "02215",
                                "country": "United States",
                                "country_a": "USA",
                            },
                        }
                    ],
                }
            if url == "https://api.heigit.org/pelias/v1/autocomplete":
                return {
                    "type": "FeatureCollection",
                    "features": [
                        {
                            "type": "Feature",
                            "geometry": {"type": "Point", "coordinates": [-0.127696, 51.503488]},
                            "properties": {
                                "layer": "address",
                                "name": "10 Downing Street",
                                "housenumber": "10",
                                "street": "Downing Street",
                                "locality": "London",
                                "county": "Greater London",
                                "region": "England",
                                "postalcode": "SW1A 2AA",
                                "country": "United Kingdom",
                                "country_a": "GBR",
                            },
                        },
                        {
                            "type": "Feature",
                            "geometry": {"type": "Point", "coordinates": [13.405, 52.52]},
                            "properties": {
                                "layer": "address",
                                "name": "Hauptstraße 10",
                                "housenumber": "10",
                                "street": "Hauptstraße",
                                "locality": "Berlin",
                                "county": "Berlin County",
                                "country": "Germany",
                                "country_a": "DEU",
                            },
                        },
                    ],
                }
            if url == "https://api.heigit.org/pelias/v1/reverse":
                return {
                    "type": "FeatureCollection",
                    "features": [
                        {
                            "type": "Feature",
                            "geometry": {"type": "Point", "coordinates": [-73.9857, 40.7484]},
                            "properties": {
                                "layer": "address",
                                "name": "350 5th Avenue",
                                "housenumber": "350",
                                "street": "5th Avenue",
                                "locality": "New York",
                                "county": "New York County",
                                "region": "New York",
                                "region_a": "NY",
                                "country": "United States",
                                "country_a": "USA",
                            },
                        }
                    ],
                }
            raise AssertionError(f"unexpected URL {url}")

        with patch_web(FakeWeb()), mock.patch("drivewell.http.get_json", fake_get), mock.patch.dict(
            os.environ, {"DRIVEWELL_ORS_KEY": secret_key}, clear=False
        ):
            p = geo.geocode("4 Jersey Street, Boston")
            self.assertEqual(p.country_code, "us")
            self.assertEqual(p.region_code, "MA")
            self.assertEqual(p.precision, "address")
            self.assertIn("4 Jersey Street", p.address)
            self.assertNotIn("Suffolk", p.address)
            self.assertNotIn("Suffolk", p.name)

            sugs = geo.suggest("10 Downing Street", near=(51.5, -0.1))
            self.assertEqual(len(sugs), 2)
            self.assertIn("10 Downing Street", sugs[0].address)
            self.assertNotIn("Greater London", sugs[0].address)
            self.assertEqual(sugs[0].country_code, "gb")
            self.assertIn("Hauptstraße 10", sugs[1].address)
            self.assertNotIn("Berlin County", sugs[1].address)
            self.assertEqual(sugs[1].country_code, "de")

            rev = geo.reverse(40.7484, -73.9857)
            self.assertIn("350 5th Avenue", rev.address)
            self.assertNotIn("New York County", rev.address)
            self.assertEqual(rev.region_code, "NY")

            # Verify auth and Accept headers sent and key never leaked into URL, params, or cache files
            self.assertEqual(len(calls), 3)
            for url, params, headers in calls:
                self.assertEqual(headers.get("Authorization"), secret_key)
                self.assertIn("application/geo+json", headers.get("Accept", ""))
                self.assertNotIn(secret_key, url)
                self.assertNotIn(secret_key, json.dumps(params))
            self.assertEqual(calls[0][1]["size"], 5)
            self.assertEqual(calls[1][1]["size"], 6)
            self.assertEqual(calls[2][1]["size"], 1)

            cache_dir = Path(os.environ["DRIVEWELL_CACHE_DIR"])
            for f in cache_dir.iterdir():
                self.assertNotIn(secret_key, f.name)

    def test_ors_geocode_base_and_http_accept_override_and_trouble(self):
        from drivewell import trouble

        with mock.patch.dict(os.environ, {"DRIVEWELL_ORS_URL": "", "DRIVEWELL_ORS_GEOCODE_URL": ""}, clear=False):
            self.assertEqual(geo._ors_geocode_base(), "https://api.heigit.org/pelias/v1")

        with mock.patch.dict(
            os.environ,
            {"DRIVEWELL_ORS_URL": "https://mirror.example/openrouteservice/", "DRIVEWELL_ORS_GEOCODE_URL": ""},
            clear=False,
        ):
            self.assertEqual(geo._ors_geocode_base(), "https://mirror.example/pelias/v1")

        with mock.patch.dict(
            os.environ,
            {"DRIVEWELL_ORS_URL": "http://localhost:8080/ors/", "DRIVEWELL_ORS_GEOCODE_URL": ""},
            clear=False,
        ):
            self.assertEqual(geo._ors_geocode_base(), "http://localhost:8080/ors/geocode")

        with mock.patch.dict(
            os.environ,
            {"DRIVEWELL_ORS_URL": "http://localhost:8080/ors", "DRIVEWELL_ORS_GEOCODE_URL": "http://localhost:4000/v1/"},
            clear=False,
        ):
            self.assertEqual(geo._ors_geocode_base(), "http://localhost:4000/v1")

        # http.get_json must accept a custom Accept header without TypeError
        captured: list[dict[str, str]] = []

        def fake_open(req, timeout, retries=None, deadline=None):
            captured.append(dict(req.header_items()))
            return b'{"type":"FeatureCollection","features":[]}'

        with mock.patch("drivewell.http._open", fake_open):
            http.get_json(
                "https://api.heigit.org/pelias/v1/search",
                {"text": "Boston"},
                headers={"Authorization": "k", "Accept": "application/json, application/geo+json"},
            )
        self.assertEqual(len(captured), 1)
        self.assertIn("application/geo+json", captured[0].get("Accept", ""))

        # trouble.service classifies api.heigit.org identically to openrouteservice
        self.assertEqual(trouble.service("api.heigit.org answered HTTP 503"), "route and address service")
        self.assertEqual(trouble.service("api.heigit.org error: quota exceeded"), "route and address service")


class PublicComplianceAndExploreTest(unittest.TestCase):
    def test_public_mode_strips_non_wa_aip_fuel_but_keeps_wa_fuelwatch(self):
        need = fuels.requirement("regular")
        with patch_web(FakeWeb()):
            # Local mode: non-WA AIP prices are returned
            with mock.patch.dict(os.environ, {"DRIVEWELL_PUBLIC": ""}, clear=False):
                nsw_local = world_prices.lookup("AU", "NSW", need)
                self.assertIsNotNone(nsw_local)
                self.assertEqual(nsw_local.reference, "aip-weekly")

            # Public mode: non-WA Australian states return None (ask user), WA FuelWatch still works!
            with mock.patch.dict(os.environ, {"DRIVEWELL_PUBLIC": "1"}, clear=False):
                for state in ("NSW", "VIC", "QLD", "SA", "TAS", "ACT", "NT", None):
                    self.assertIsNone(world_prices.lookup("AU", state, need), f"AU-{state}")
                wa_pub = world_prices.lookup("AU", "WA", need)
                self.assertIsNotNone(wa_pub)
                self.assertEqual(wa_pub.reference, "fuelwatch-wa")
                # NZ fuel and AU electricity remain intact
                self.assertIsNotNone(world_prices.lookup("NZ", None, need))
                self.assertIsNotNone(world_prices.lookup("AU", "NSW", fuels.requirement("electricity")))

                # End-to-end estimate in AU-NSW asks user for price
                with self.assertRaises(trip.NeedsPrice):
                    api.estimate({"distance": "100km", "country": "AU-NSW", "l100km": 7})

    def test_explore_max_bases_scales_in_public_mode(self):
        with explore._BASIS_LOCK:
            old = dict(explore._BASES)
            explore._BASES.clear()
        try:
            with mock.patch.dict(os.environ, {"DRIVEWELL_PUBLIC": ""}, clear=False):
                self.assertEqual(explore.max_bases(), 16)
                for i in range(25):
                    explore.store_basis(object(), {"i": i})  # type: ignore[arg-type]
                with explore._BASIS_LOCK:
                    self.assertEqual(len(explore._BASES), 16)

            with explore._BASIS_LOCK:
                explore._BASES.clear()
            with mock.patch.dict(os.environ, {"DRIVEWELL_PUBLIC": "1"}, clear=False):
                self.assertEqual(explore.max_bases(), 128)
                for i in range(140):
                    explore.store_basis(object(), {"i": i})  # type: ignore[arg-type]
                with explore._BASIS_LOCK:
                    self.assertEqual(len(explore._BASES), 128)
        finally:
            with explore._BASIS_LOCK:
                explore._BASES.clear()
                explore._BASES.update(old)


class PublicWebHardeningTest(unittest.TestCase):
    def _req(
        self,
        port: int,
        method: str,
        path: str,
        *,
        host: str | None = None,
        origin: str | None = None,
        body: dict | None = None,
        headers: dict[str, str] | None = None,
    ) -> tuple[int, dict[str, str], bytes]:
        conn = HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            hdrs = {"Host": host or f"127.0.0.1:{port}"}
            if origin is not None:
                hdrs["Origin"] = origin
            raw = None
            if body is not None:
                raw = json.dumps(body).encode()
                hdrs["Content-Type"] = "application/json"
                hdrs["Content-Length"] = str(len(raw))
            if headers:
                hdrs.update(headers)
            conn.request(method, path, body=raw, headers=hdrs)
            resp = conn.getresponse()
            data = resp.read()
            return resp.status, {k.lower(): v for k, v in resp.getheaders()}, data
        finally:
            conn.close()

    def test_money_metadata_and_serve_env_defaults(self):
        with mock.patch.dict(os.environ, {"DRIVEWELL_PUBLIC": "", "DRIVEWELL_ORS_KEY": "", "TURNSTILE_SITEKEY": ""}, clear=False):
            m = api.money()
            self.assertEqual(m["version"], api.PAGE)
            self.assertFalse(m["public"])
            self.assertEqual(m["provider"], "osm")
            self.assertEqual(m["turnstile_sitekey"], "")

        with mock.patch.dict(
            os.environ,
            {"DRIVEWELL_PUBLIC": "1", "DRIVEWELL_ORS_KEY": "k", "TURNSTILE_SITEKEY": "0x4AAA_key"},
            clear=False,
        ):
            m = api.money()
            self.assertEqual(m["version"], api.PAGE)
            self.assertTrue(m["public"])
            self.assertEqual(m["provider"], "ors")
            self.assertEqual(m["turnstile_sitekey"], "0x4AAA_key")

        with mock.patch.dict(os.environ, {"DRIVEWELL_HOST": "0.0.0.0", "DRIVEWELL_PORT": "8080"}, clear=False):
            self.assertEqual(web._default_host(None), "0.0.0.0")
            self.assertEqual(web._default_port(None), 8080)
            self.assertEqual(web._default_host("127.0.0.1"), "127.0.0.1")
            self.assertEqual(web._default_port(9001), 9001)
            args = cli._parser().parse_args(["serve", "--port", "8080", "--no-open"])
            self.assertIsNone(args.host)
            self.assertEqual(args.port, 8080)

    def test_allowed_hosts_healthz_favicon_and_rate_limiting(self):
        fake = FakeWeb()
        with patch_web(fake), mock.patch.dict(
            os.environ,
            {
                "DRIVEWELL_PUBLIC": "1",
                "DRIVEWELL_ALLOWED_HOSTS": "drivewell.benchwork.ca",
                "DRIVEWELL_ORS_KEY": "ors-test",
                "TURNSTILE_SECRET": "",
            },
            clear=False,
        ):
            srv = web.make_server("127.0.0.1", 0)
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            try:
                port = srv.server_port

                # /healthz works even with a container probe Host header
                status, _, raw = self._req(port, "GET", "/healthz", host="10.0.0.5:8080")
                self.assertEqual(status, 200)
                self.assertEqual(json.loads(raw), {"ok": True, "provider": "ors", "public": True})

                # /favicon.ico returns 204
                status, _, raw = self._req(port, "GET", "/favicon.ico", host="drivewell.benchwork.ca")
                self.assertEqual(status, 204)
                self.assertEqual(raw, b"")

                # Allowed host & HTTPS/HTTP origins succeed
                status, _, _ = self._req(
                    port, "GET", "/api/money",
                    host="drivewell.benchwork.ca",
                    origin="https://drivewell.benchwork.ca",
                )
                self.assertEqual(status, 200)
                status, _, _ = self._req(
                    port, "GET", "/api/money",
                    host="drivewell.benchwork.ca",
                    origin="http://drivewell.benchwork.ca",
                )
                self.assertEqual(status, 200)

                # Foreign Host and foreign Origin strictly rejected with 403
                status, _, _ = self._req(port, "GET", "/api/money", host="evil.example")
                self.assertEqual(status, 403)
                status, _, _ = self._req(
                    port, "GET", "/api/money",
                    host="drivewell.benchwork.ca",
                    origin="https://evil.example",
                )
                self.assertEqual(status, 403)

                # Per-IP sliding-window rate limiting: 12 req/min on /api/estimate
                trip_body = {"distance": "100km", "country": "US", "mpg": 30, "price": 3.5, "temp": "mild"}
                for _ in range(12):
                    st, _, _ = self._req(
                        port, "POST", "/api/estimate",
                        host="drivewell.benchwork.ca",
                        origin="https://drivewell.benchwork.ca",
                        body=trip_body,
                        headers={"CF-Connecting-IP": "198.51.100.10"},
                    )
                    self.assertEqual(st, 200)

                # 13th request from same IP -> 429 with Retry-After
                st, hdrs, raw = self._req(
                    port, "POST", "/api/estimate",
                    host="drivewell.benchwork.ca",
                    origin="https://drivewell.benchwork.ca",
                    body=trip_body,
                    headers={"CF-Connecting-IP": "198.51.100.10"},
                )
                self.assertEqual(st, 429)
                self.assertIn("retry-after", hdrs)
                self.assertGreaterEqual(int(hdrs["retry-after"]), 1)
                self.assertEqual(json.loads(raw)["error"], "Too many requests. Please wait a moment and try again.")

                # Different IP still succeeds
                st_other, _, _ = self._req(
                    port, "POST", "/api/estimate",
                    host="drivewell.benchwork.ca",
                    origin="https://drivewell.benchwork.ca",
                    body=trip_body,
                    headers={"CF-Connecting-IP": "198.51.100.11"},
                )
                self.assertEqual(st_other, 200)

                # Suggest/place bucket: 30 req/min
                for _ in range(30):
                    st, _, _ = self._req(
                        port, "GET", "/api/place",
                        host="drivewell.benchwork.ca",
                        headers={"CF-Connecting-IP": "203.0.113.5"},
                    )
                    self.assertEqual(st, 404)
                st_lim, hdrs_lim, _ = self._req(
                    port, "GET", "/api/place",
                    host="drivewell.benchwork.ca",
                    headers={"CF-Connecting-IP": "203.0.113.5"},
                )
                self.assertEqual(st_lim, 429)
                self.assertIn("retry-after", hdrs_lim)
            finally:
                srv.shutdown()
                srv.server_close()

    def test_turnstile_siteverify_canonical_fail_closed(self):
        fake = FakeWeb()
        verify_response: list[object] = [{"success": True, "hostname": "drivewell.benchwork.ca"}]
        verify_calls: list[tuple[str, dict]] = []

        def fake_post(url, payload, **kw):
            if url == web.TURNSTILE_VERIFY_URL:
                verify_calls.append((url, dict(payload)))
                nxt = verify_response[0]
                if isinstance(nxt, Exception):
                    raise nxt
                return nxt
            return fake.post_json(url, payload, **kw)

        with patch_web(fake), mock.patch("drivewell.http.post_json", fake_post), mock.patch.dict(
            os.environ,
            {
                "DRIVEWELL_PUBLIC": "",
                "DRIVEWELL_ALLOWED_HOSTS": "drivewell.benchwork.ca",
                "TURNSTILE_SECRET": "ts-live-secret",
                "TURNSTILE_SITEKEY": "0x4AAA_sitekey",
                "TURNSTILE_HOSTNAMES": "drivewell.benchwork.ca",
            },
            clear=False,
        ):
            srv = web.make_server("127.0.0.1", 0)
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            try:
                port = srv.server_port
                base_body = {"distance": "100km", "country": "US", "mpg": 30, "price": 3.5, "temp": "mild"}

                # 1. Valid token in JSON body succeeds and does not fail unknown field check
                st, _, _ = self._req(
                    port, "POST", "/api/estimate",
                    host="drivewell.benchwork.ca",
                    origin="https://drivewell.benchwork.ca",
                    body={**base_body, "cf-turnstile-response": "valid-tok-1"},
                    headers={"CF-Connecting-IP": "198.51.100.42"},
                )
                self.assertEqual(st, 200)
                self.assertEqual(verify_calls[-1][1]["secret"], "ts-live-secret")
                self.assertEqual(verify_calls[-1][1]["response"], "valid-tok-1")
                self.assertEqual(verify_calls[-1][1]["remoteip"], "198.51.100.42")

                # 2. Valid token in header also succeeds
                st, _, _ = self._req(
                    port, "POST", "/api/estimate",
                    host="drivewell.benchwork.ca",
                    origin="https://drivewell.benchwork.ca",
                    body=base_body,
                    headers={"cf-turnstile-response": "valid-tok-hdr"},
                )
                self.assertEqual(st, 200)

                # 3. Missing token -> 403 + safe empty_token diagnostic
                err_buf = io.StringIO()
                with contextlib.redirect_stderr(err_buf):
                    st, _, raw = self._req(
                        port, "POST", "/api/estimate",
                        host="drivewell.benchwork.ca",
                        origin="https://drivewell.benchwork.ca",
                        body=base_body,
                    )
                self.assertEqual(st, 403)
                self.assertEqual(json.loads(raw)["error"], "Verification failed. Please retry.")
                self.assertIn("empty_token", err_buf.getvalue())
                self.assertNotIn("ts-live-secret", err_buf.getvalue())

                # 4. Wrong hostname -> 403 + safe hostname_mismatch diagnostic
                verify_response[0] = {"success": True, "hostname": "phishing.example"}
                err_buf = io.StringIO()
                with contextlib.redirect_stderr(err_buf):
                    st, _, _ = self._req(
                        port, "POST", "/api/estimate",
                        host="drivewell.benchwork.ca",
                        origin="https://drivewell.benchwork.ca",
                        body={**base_body, "cf-turnstile-response": "tok-wrong-host"},
                    )
                self.assertEqual(st, 403)
                diag = err_buf.getvalue()
                self.assertIn("hostname_mismatch", diag)
                self.assertIn("phishing.example", diag)
                self.assertIn("drivewell.benchwork.ca", diag)
                self.assertNotIn("ts-live-secret", diag)
                self.assertNotIn("tok-wrong-host", diag)

                # 5. success=False -> 403 + safe siteverify_rejected diagnostic with error-codes
                verify_response[0] = {
                    "success": False,
                    "hostname": "drivewell.benchwork.ca",
                    "error-codes": ["timeout-or-duplicate"],
                }
                err_buf = io.StringIO()
                with contextlib.redirect_stderr(err_buf):
                    st, _, _ = self._req(
                        port, "POST", "/api/import",
                        host="drivewell.benchwork.ca",
                        origin="https://drivewell.benchwork.ca",
                        body={"text": "Boston, MA\nNew York, NY", "cf-turnstile-response": "tok-fail"},
                    )
                self.assertEqual(st, 403)
                diag = err_buf.getvalue()
                self.assertIn("siteverify_rejected", diag)
                self.assertIn("timeout-or-duplicate", diag)
                self.assertNotIn("ts-live-secret", diag)
                self.assertNotIn("tok-fail", diag)

                # 6. Network / non-2xx / invalid JSON error -> fail closed (403) + request_error type only
                verify_response[0] = http.FetchError("challenges.cloudflare.com answered HTTP 502")
                err_buf = io.StringIO()
                with contextlib.redirect_stderr(err_buf):
                    st, _, _ = self._req(
                        port, "POST", "/api/estimate",
                        host="drivewell.benchwork.ca",
                        origin="https://drivewell.benchwork.ca",
                        body={**base_body, "cf-turnstile-response": "tok-net-err"},
                    )
                self.assertEqual(st, 403)
                diag = err_buf.getvalue()
                self.assertIn("request_error", diag)
                self.assertIn("FetchError", diag)
                self.assertNotIn("ts-live-secret", diag)
                self.assertNotIn("tok-net-err", diag)

                # 7. Non-dict JSON -> fail closed (403) + bad_json diagnostic
                verify_response[0] = ["unexpected"]
                err_buf = io.StringIO()
                with contextlib.redirect_stderr(err_buf):
                    st, _, _ = self._req(
                        port, "POST", "/api/estimate",
                        host="drivewell.benchwork.ca",
                        origin="https://drivewell.benchwork.ca",
                        body={**base_body, "cf-turnstile-response": "tok-bad-json"},
                    )
                self.assertEqual(st, 403)
                diag = err_buf.getvalue()
                self.assertIn("bad_json", diag)
                self.assertNotIn("ts-live-secret", diag)
                self.assertNotIn("tok-bad-json", diag)

                # 8. Unprotected offline lab (/api/explore) does not require Turnstile
                st, _, _ = self._req(
                    port, "POST", "/api/explore",
                    host="drivewell.benchwork.ca",
                    origin="https://drivewell.benchwork.ca",
                    body={"lab": "speed"},
                )
                self.assertEqual(st, 200)
            finally:
                srv.shutdown()
                srv.server_close()

        # 9. Missing TURNSTILE_HOSTNAMES -> empty_config diagnostic without leaking secret or token
        err_buf = io.StringIO()
        with mock.patch.dict(
            os.environ,
            {"TURNSTILE_SECRET": "ts-live-secret", "TURNSTILE_HOSTNAMES": ""},
            clear=False,
        ), contextlib.redirect_stderr(err_buf):
            self.assertFalse(web._verify_turnstile("tok-unconfigured"))
        diag = err_buf.getvalue()
        self.assertIn("empty_config", diag)
        self.assertNotIn("ts-live-secret", diag)
        self.assertNotIn("tok-unconfigured", diag)

    def test_ors_reference_exists_and_no_em_dash(self):
        ref = references.get("ors-api")
        self.assertEqual(ref.url, "https://openrouteservice.org/")
        self.assertIsNotNone(ref.verified)
        self.assertNotIn("\u2014", ref.title)
        self.assertNotIn("\u2014", ref.used_for)

    def test_theme_routes_injection_and_money_branding(self):
        with mock.patch.dict(
            os.environ,
            {"DRIVEWELL_THEME": "", "DRIVEWELL_PARENT_URL": "", "DRIVEWELL_PARENT_NAME": ""},
            clear=False,
        ):
            m = api.money()
            self.assertEqual(m["version"], api.PAGE)
            self.assertEqual(m["theme"], "")
            self.assertEqual(m["parent_url"], "")
            self.assertEqual(m["parent_name"], "")

        with mock.patch.dict(
            os.environ,
            {
                "DRIVEWELL_THEME": "benchwork",
                "DRIVEWELL_PARENT_URL": "https://benchwork.ca",
                "DRIVEWELL_PARENT_NAME": "benchwork.ca",
            },
            clear=False,
        ):
            m = api.money()
            self.assertEqual(m["version"], api.PAGE)
            self.assertEqual(m["theme"], "benchwork")
            self.assertEqual(m["parent_url"], "https://benchwork.ca")
            self.assertEqual(m["parent_name"], "benchwork.ca")

        with mock.patch.dict(
            os.environ,
            {
                "DRIVEWELL_THEME": "",
                "DRIVEWELL_PARENT_URL": "javascript:alert(1)",
                "DRIVEWELL_PARENT_NAME": "Evil",
            },
            clear=False,
        ):
            m = api.money()
            self.assertEqual(m["parent_url"], "")
            self.assertEqual(m["parent_name"], "")

        web._page.cache_clear()
        base_html = web.INDEX.read_bytes()
        with mock.patch.dict(os.environ, {"DRIVEWELL_THEME": "", "DRIVEWELL_PUBLIC": ""}, clear=False):
            srv = web.make_server("127.0.0.1", 0)
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            try:
                port = srv.server_port

                # Valid theme CSS route
                st, hdrs, raw = self._req(port, "GET", "/themes/benchwork.css")
                self.assertEqual(st, 200)
                self.assertEqual(hdrs.get("content-type"), "text/css; charset=utf-8")
                self.assertEqual(hdrs.get("cache-control"), "public, max-age=3600")
                css_text = raw.decode("utf-8")
                self.assertIn(".parent-link", css_text)
                self.assertIn(".theme-toggle", css_text)

                # Traversal, invalid, and missing theme paths -> 404
                for bad_path in (
                    "/themes/nonexistent.css",
                    "/themes/../../etc/passwd.css",
                    "/themes/..%2findex.html",
                    "/themes/benchwork.txt",
                    "/themes/BENCHWORK.css",
                    "/themes/.css",
                    "/themes/",
                ):
                    st_bad, _, _ = self._req(port, "GET", bad_path)
                    self.assertEqual(st_bad, 404, bad_path)

                # Standalone default GET / serves exact unchanged INDEX
                st, _, raw = self._req(port, "GET", "/")
                self.assertEqual(st, 200)
                self.assertEqual(raw, base_html)
                clean_head = raw.split(b"</head>", 1)[0]
                self.assertNotIn(b"/themes/benchwork.css", raw)
                self.assertNotIn(b"fonts.googleapis.com", raw)
                self.assertNotIn(b"themeAdapter", clean_head)

                # Query preview GET /?theme=benchwork injects fonts, stylesheet, and zero-FOUC script before </head>
                st, _, raw = self._req(port, "GET", "/?theme=benchwork")
                self.assertEqual(st, 200)
                head_html = raw.split(b"</head>", 1)[0].decode("utf-8")
                self.assertIn("https://fonts.googleapis.com/css2?family=IBM+Plex+Mono", head_html)
                self.assertIn('<link rel="stylesheet" href="/themes/benchwork.css">', head_html)
                self.assertIn('dataset.themeAdapter = "benchwork"', head_html)
                self.assertIn('localStorage.getItem("drivewell-theme")', head_html)

                # Base cached INDEX was not mutated by themed request
                st, _, raw_clean = self._req(port, "GET", "/")
                self.assertEqual(st, 200)
                self.assertEqual(raw_clean, base_html)

                # Env DRIVEWELL_THEME=benchwork applies to GET /, while ?theme=default and ?theme=none opt out
                with mock.patch.dict(os.environ, {"DRIVEWELL_THEME": "benchwork"}, clear=False):
                    st, _, raw_env = self._req(port, "GET", "/")
                    self.assertEqual(st, 200)
                    self.assertIn(b'/themes/benchwork.css', raw_env)

                    for opt_out in ("/?theme=default", "/?theme=none"):
                        st, _, raw_out = self._req(port, "GET", opt_out)
                        self.assertEqual(st, 200)
                        self.assertEqual(raw_out, base_html, opt_out)

                    st, _, raw_fallback = self._req(port, "GET", "/?theme=does-not-exist")
                    self.assertEqual(st, 200)
                    self.assertIn(b'/themes/benchwork.css', raw_fallback)
            finally:
                srv.shutdown()
                srv.server_close()

    def test_embed_color_params_and_frame_ancestors_csp(self):
        # 1. config.frame_ancestors() validation and injection protection
        with mock.patch.dict(os.environ, {"DRIVEWELL_FRAME_ANCESTORS": ""}, clear=False):
            self.assertEqual(config.frame_ancestors(), [])

        raw_mixed = (
            "'self', https://benchwork.ca https://www.benchwork.ca "
            "http://localhost:* http://127.0.0.1:4321 'self' "
            "https://evil.example;script-src 'unsafe-inline' "
            "javascript:alert(1) data:text/html * https://benchwork.ca/path "
            "https://bad..host https://bad.example:99999 'none'"
        )
        with mock.patch.dict(os.environ, {"DRIVEWELL_FRAME_ANCESTORS": raw_mixed}, clear=False):
            self.assertEqual(
                config.frame_ancestors(),
                [
                    "'self'",
                    "https://benchwork.ca",
                    "https://www.benchwork.ca",
                    "http://localhost:*",
                    "http://127.0.0.1:4321",
                    "'none'",
                ],
            )

        # 2. HTTP GET / behavior for ?embed=1, ?color=light|dark, and CSP frame-ancestors header
        web._page.cache_clear()
        base_html = web.INDEX.read_bytes()
        with mock.patch.dict(
            os.environ,
            {"DRIVEWELL_THEME": "", "DRIVEWELL_PUBLIC": "", "DRIVEWELL_FRAME_ANCESTORS": ""},
            clear=False,
        ):
            srv = web.make_server("127.0.0.1", 0)
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            try:
                port = srv.server_port

                # Default local GET / has no CSP header and serves base HTML
                st, hdrs, raw = self._req(port, "GET", "/")
                self.assertEqual(st, 200)
                self.assertEqual(raw, base_html)
                self.assertNotIn("content-security-policy", hdrs)

                # GET /?theme=benchwork&embed=1&color=dark injects data-embed="1" and data-theme="dark"
                st, _, raw = self._req(port, "GET", "/?theme=benchwork&embed=1&color=dark")
                self.assertEqual(st, 200)
                head = raw.split(b"</head>", 1)[0].decode("utf-8")
                self.assertIn('/themes/benchwork.css', head)
                self.assertIn('dataset.themeAdapter = "benchwork"', head)
                self.assertIn('setAttribute("data-embed", "1")', head)
                self.assertIn('setAttribute("data-theme", "dark")', head)
                # Explicit ?color=dark wins on first paint over localStorage
                self.assertNotIn('localStorage.getItem("drivewell-theme")', head)

                # GET /?embed=1 without theme injects data-embed="1" only
                st, _, raw = self._req(port, "GET", "/?embed=1")
                self.assertEqual(st, 200)
                head = raw.split(b"</head>", 1)[0].decode("utf-8")
                self.assertIn('setAttribute("data-embed", "1")', head)
                self.assertNotIn('/themes/benchwork.css', head)

                # GET /?color=light without theme injects data-theme="light"
                st, _, raw = self._req(port, "GET", "/?color=light")
                self.assertEqual(st, 200)
                head = raw.split(b"</head>", 1)[0].decode("utf-8")
                self.assertIn('setAttribute("data-theme", "light")', head)

                # Invalid ?color= value is ignored
                st, _, raw = self._req(port, "GET", "/?color=blue;alert(1)")
                self.assertEqual(st, 200)
                self.assertEqual(raw, base_html)

                # Configured DRIVEWELL_FRAME_ANCESTORS emits sanitized CSP header on GET /
                with mock.patch.dict(
                    os.environ,
                    {
                        "DRIVEWELL_FRAME_ANCESTORS": (
                            "'self' https://benchwork.ca http://localhost:* "
                            "https://evil.example;default-src *"
                        )
                    },
                    clear=False,
                ):
                    st, hdrs, _ = self._req(port, "GET", "/?theme=benchwork&embed=1&color=light")
                    self.assertEqual(st, 200)
                    self.assertEqual(
                        hdrs.get("content-security-policy"),
                        "frame-ancestors 'self' https://benchwork.ca http://localhost:*",
                    )

                # Benchwork CSS defines .fs-btn and embedded header compact rule
                st, _, css_raw = self._req(port, "GET", "/themes/benchwork.css")
                self.assertEqual(st, 200)
                css_text = css_raw.decode("utf-8")
                self.assertIn(".fs-btn", css_text)
                self.assertIn('html[data-embed="1"] header', css_text)
            finally:
                srv.shutdown()
                srv.server_close()

    def test_proxy_secret_origin_protection(self):
        with mock.patch.dict(
            os.environ,
            {"DRIVEWELL_PROXY_SECRET": "top-secret-origin-token", "DRIVEWELL_PUBLIC": "1"},
            clear=False,
        ):
            srv = web.make_server("127.0.0.1", 0)
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            try:
                port = srv.server_port

                # /healthz always returns 200 even without X-DriveWell-Proxy-Secret
                st, _, raw = self._req(port, "GET", "/healthz", host="10.0.0.5:8080")
                self.assertEqual(st, 200)
                self.assertTrue(json.loads(raw)["ok"])

                # GET / without header -> 403
                st, _, raw = self._req(port, "GET", "/")
                self.assertEqual(st, 403)
                self.assertEqual(json.loads(raw), {"error": "forbidden"})

                # GET / with wrong header -> 403
                st, _, raw = self._req(port, "GET", "/", headers={"X-DriveWell-Proxy-Secret": "wrong-token"})
                self.assertEqual(st, 403)
                self.assertEqual(json.loads(raw), {"error": "forbidden"})

                # GET / with matching header -> 200
                st, _, _ = self._req(port, "GET", "/", headers={"X-DriveWell-Proxy-Secret": "top-secret-origin-token"})
                self.assertEqual(st, 200)

                # POST without header -> 403; with matching header -> 200
                st, _, _ = self._req(port, "POST", "/api/explore", body={"lab": "speed"})
                self.assertEqual(st, 403)
                st, _, _ = self._req(
                    port,
                    "POST",
                    "/api/explore",
                    body={"lab": "speed"},
                    headers={"X-DriveWell-Proxy-Secret": "top-secret-origin-token"},
                )
                self.assertEqual(st, 200)
            finally:
                srv.shutdown()
                srv.server_close()

        # When DRIVEWELL_PROXY_SECRET is unset, GET / returns 200 with no header
        with mock.patch.dict(os.environ, {"DRIVEWELL_PROXY_SECRET": ""}, clear=False):
            srv = web.make_server("127.0.0.1", 0)
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            try:
                st, _, _ = self._req(srv.server_port, "GET", "/")
                self.assertEqual(st, 200)
            finally:
                srv.shutdown()
                srv.server_close()

    def test_serve_port_env_fallback(self):
        # Default when neither DRIVEWELL_PORT nor PORT is set
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(web._default_port(None), 8000)

        # Cloud Run standard PORT env var fallback when DRIVEWELL_PORT is unset
        with mock.patch.dict(os.environ, {"PORT": "8080"}, clear=True):
            self.assertEqual(web._default_port(None), 8080)
            seen_ports: list[int] = []

            class _FakeSrv:
                server_port = 8080

                def serve_forever(self):
                    raise KeyboardInterrupt

                def server_close(self):
                    pass

            def _fake_make_server(host, port):
                seen_ports.append(port)
                return _FakeSrv()

            with (
                mock.patch("drivewell.config.load_env_file"),
                mock.patch("drivewell.web.make_server", _fake_make_server),
                contextlib.redirect_stderr(io.StringIO()),
            ):
                rc = cli.main(["serve", "--no-open"])
                self.assertEqual(rc, 0)
                self.assertEqual(seen_ports, [8080])

                # Explicit --port flag overrides PORT env var
                rc = cli.main(["serve", "--port", "9090", "--no-open"])
                self.assertEqual(rc, 0)
                self.assertEqual(seen_ports, [8080, 9090])

        # DRIVEWELL_PORT takes precedence over PORT, explicit port still wins
        with mock.patch.dict(os.environ, {"DRIVEWELL_PORT": "8081", "PORT": "8080"}, clear=True):
            self.assertEqual(web._default_port(None), 8081)
            self.assertEqual(web._default_port(9001), 9001)

        # Invalid PORT value raises clear ValueError
        with mock.patch.dict(os.environ, {"PORT": "not-a-port"}, clear=True):
            with self.assertRaisesRegex(ValueError, "PORT must be an integer"):
                web._default_port(None)
        with mock.patch.dict(os.environ, {"PORT": "70000"}, clear=True):
            with self.assertRaisesRegex(ValueError, "PORT must be between 1 and 65535"):
                web._default_port(None)


if __name__ == "__main__":
    unittest.main()
