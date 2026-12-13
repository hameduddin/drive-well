"""Offline unit tests for Drive Well's Road Trips Library (`drivewell/roadtrips.py` and `scripts/build_roadtrips.py`)."""

from __future__ import annotations

import copy
import gzip
import io
import json
import re
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import date
from pathlib import Path
from unittest import mock

from drivewell import api, files, references, roadtrips

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts import build_roadtrips

CLI_FLAG_RE = re.compile(r"(?<!\w)--[a-z][a-z0-9-]+")


def _forbid_network(*args, **kwargs):
    raise AssertionError(f"unexpected network call: {args} {kwargs}")


def _sample_trips() -> list[dict]:
    """Diverse synthetic fixture trips using real `drivewell.references.REFERENCES` IDs."""
    return [
        {
            "id": "us-big-sur-pch",
            "title": "Pacific Coast Highway: Monterey to Morro Bay",
            "mode": "driving",
            "region": "north-america",
            "countries": ["US"],
            "stops": [
                {"place": "Monterey, California, United States", "at": "36.6002,-121.8947"},
                {"place": "Big Sur, California, United States", "at": "36.2704,-121.8081"},
                {"place": "Morro Bay, California, United States", "at": "35.3658,-120.8499"},
            ],
            "round_trip": False,
            "distance_km": 195,
            "days": [1, 2],
            "best_seasons": ["spring", "autumn"],
            "suggested_month": 5,
            "seasonal_notes": "Check Highway 1 landslide closures; summer brings marine fog.",
            "themes": ["coastal"],
            "ev_readiness": "high",
            "rating": 5.0,
            "designation": "FHWA All-American Road",
            "summary": "Clifftop Pacific views, Bixby Creek Bridge, and coastal redwoods along California Route 1.",
            "photo_query": "Pacific Coast Highway Big Sur",
            "source_ref": ["osm"],
            "default_prices": None,
            "special_links": [
                {"label": "Caltrans QuickMap", "url": "https://quickmap.dot.ca.gov/"},
            ],
        },
        {
            "id": "ro-transfagarasan",
            "title": "Transfăgărășan Alpine Highway",
            "mode": "driving",
            "region": "europe",
            "countries": ["RO"],
            "stops": [
                {"place": "Pitești, Romania", "at": "44.8565,24.8692"},
                {"place": "Bâlea Lake, Romania", "at": "45.6036,24.6172"},
                {"place": "Sibiu, Romania", "at": "45.7983,24.1256"},
            ],
            "round_trip": False,
            "distance_km": 152,
            "days": [1, 1],
            "best_seasons": ["summer", "autumn"],
            "suggested_month": 8,
            "seasonal_notes": "High pass closed by snow from roughly late October to late June.",
            "themes": ["mountain"],
            "ev_readiness": "medium",
            "rating": 5.0,
            "designation": "National Signature Mountain Route",
            "summary": "Dramatic Carpathian switchbacks climbing past Poenari Citadel to glacier-fed Bâlea Lake.",
            "photo_query": "Transfagarasan Highway",
            "source_ref": ["osm", "valhalla"],
            "default_prices": None,
        },
        {
            "id": "ae-om-dubai-muscat",
            "title": "Dubai to Muscat Desert & Hajar Highway",
            "mode": "driving",
            "region": "middle-east",
            "countries": ["AE", "OM"],
            "stops": [
                {"place": "Dubai, United Arab Emirates", "at": "25.2048,55.2708"},
                {"place": "Hatta, United Arab Emirates", "at": "24.8017,56.1270", "time": "1h"},
                {"place": "Muscat, Oman", "at": "23.5880,58.3829"},
            ],
            "round_trip": False,
            "distance_km": 465,
            "days": [2, 3],
            "best_seasons": ["autumn", "winter", "spring"],
            "suggested_month": 11,
            "seasonal_notes": "Best Oct-Apr; summer desert temperatures regularly exceed 42 C.",
            "themes": ["desert", "mountain"],
            "ev_readiness": "sparse",
            "rating": 4.5,
            "designation": "Cross-Border Desert Corridor",
            "summary": "Cross the rugged Hajar Mountains between Dubai and Oman's Gulf of Oman capital.",
            "photo_query": "Hajar Mountains Oman",
            "source_ref": ["osm"],
            "default_prices": {
                "OM": {"price": 0.239, "unit": "L", "currency": "OMR"},
                "AE": {"price": 2.95, "unit": "L", "currency": "AED"},
            },
        },
        {
            "id": "is-ring-road",
            "title": "Iceland Ring Road (Route 1)",
            "mode": "driving",
            "region": "europe",
            "countries": ["IS"],
            "stops": [
                {"place": "Reykjavík, Iceland", "at": "64.1466,-21.9426"},
                {"place": "Vík, Iceland", "at": "63.4186,-19.0060"},
                {"place": "Akureyri, Iceland", "at": "65.6885,-18.1262"},
                {"place": "Reykjavík, Iceland", "at": "64.1466,-21.9426"},
            ],
            "round_trip": True,
            "distance_km": 1332,
            "days": [7, 10],
            "best_seasons": ["summer", "autumn"],
            "suggested_month": 7,
            "seasonal_notes": "Midnight sun in June-July; winter storms can close mountain passes quickly.",
            "themes": ["coastal", "mountain"],
            "ev_readiness": "high",
            "rating": 5.0,
            "designation": "National Tourism Signature Route",
            "summary": "Full-island circuit linking black-sand beaches, glacier lagoons, fjords, and geothermal fields.",
            "photo_query": "Jokulsarlon Iceland",
            "source_ref": ["osm"],
            "default_prices": None,
        },
        {
            "id": "gb-cotswolds-day",
            "title": "Cotswolds & Bath Heritage Loop",
            "mode": "driving",
            "region": "europe",
            "countries": ["GB"],
            "stops": [
                {"place": "Bath, England, United Kingdom", "at": "51.3758,-2.3599"},
                {"place": "Bourton-on-the-Water, England, United Kingdom", "at": "51.8842,-1.7582"},
                {"place": "Bath, England, United Kingdom", "at": "51.3758,-2.3599"},
            ],
            "round_trip": True,
            "distance_km": 165,
            "days": [1, 1],
            "best_seasons": ["spring", "summer", "autumn"],
            "suggested_month": 6,
            "seasonal_notes": "Narrow honey-stone village lanes get busy on bank-holiday weekends.",
            "themes": ["urban", "historic"],
            "ev_readiness": "high",
            "rating": 4.0,
            "designation": "Regional Scenic Drive",
            "summary": "Honey-colored limestone villages, rolling hills, and Georgian architecture near Bath.",
            "photo_query": "Bourton on the Water Cotswolds",
            "source_ref": ["osm"],
            "default_prices": None,
        },
        {
            "id": "vn-ha-giang-loop",
            "title": "Ha Giang Karst Loop",
            "mode": "driving",
            "region": "asia",
            "countries": ["VN"],
            "stops": [
                {"place": "Ha Giang, Vietnam", "at": "22.8233,104.9836"},
                {"place": "Dong Van, Vietnam", "at": "23.2775,105.3636"},
                {"place": "Meo Vac, Vietnam", "at": "23.1667,105.4167"},
                {"place": "Ha Giang, Vietnam", "at": "22.8233,104.9836"},
            ],
            "round_trip": True,
            "distance_km": 350,
            "days": [4, 5],
            "best_seasons": ["spring", "autumn"],
            "suggested_month": 10,
            "seasonal_notes": "Clear mountain skies in Oct-Nov; heavy monsoon rain in July-August.",
            "themes": ["mountain", "forest"],
            "ev_readiness": "sparse",
            "rating": 4.5,
            "designation": "National Tourism Signature Route",
            "summary": "Limestone karst passes, Ma Pi Leng canyon, and highland ethnic markets in northern Vietnam.",
            "photo_query": "Ma Pi Leng Pass",
            "source_ref": ["osm"],
            "default_prices": {
                "VN": {"price": 23500, "unit": "L", "currency": "VND"},
            },
        },
        {
            "id": "bike-shimanami-kaido",
            "title": "Shimanami Kaido Island Cycling Route",
            "mode": "cycling",
            "region": "asia",
            "countries": ["JP"],
            "stops": [
                {"place": "Onomichi, Hiroshima, Japan", "at": "34.4089,133.2050"},
                {"place": "Setoda, Hiroshima, Japan", "at": "34.3075,133.0894"},
                {"place": "Imabari, Ehime, Japan", "at": "34.0662,132.9977"},
            ],
            "round_trip": False,
            "distance_km": 70,
            "days": [1, 2],
            "best_seasons": ["spring", "autumn"],
            "suggested_month": 4,
            "seasonal_notes": "Blue cycle lane runs across six Seto Inland Sea suspension bridges.",
            "themes": ["coastal"],
            "ev_readiness": "high",
            "rating": 5.0,
            "designation": "National Cycle Route",
            "summary": "Dedicated island-hopping cycling route linking Honshu and Shikoku across six bridges.",
            "photo_query": "Shimanami Kaido bridge",
            "source_ref": ["osm"],
            "default_prices": None,
        },
    ]


class RoadTripsCoreTest(unittest.TestCase):
    def setUp(self):
        roadtrips.clear_cache()
        self.trips = _sample_trips()

    def tearDown(self):
        roadtrips.clear_cache()

    def test_exported_constants(self):
        self.assertEqual(
            set(roadtrips.REGIONS),
            {"north-america", "europe", "middle-east", "asia", "oceania", "south-america", "africa"},
        )
        self.assertEqual(set(roadtrips.SEASONS), {"spring", "summer", "autumn", "winter"})
        self.assertEqual(
            set(roadtrips.THEMES),
            {"coastal", "mountain", "desert", "forest", "historic", "urban"},
        )
        self.assertEqual(set(roadtrips.MODES), {"driving", "cycling"})
        self.assertEqual(set(roadtrips.EV_LEVELS), {"high", "medium", "sparse"})
        self.assertEqual(set(roadtrips.LENGTH_BUCKETS), {"day", "weekend", "week", "epic"})
        self.assertEqual(roadtrips.LENGTH_BUCKETS["epic"], "8+ days")

    def test_search_multi_token_and_diacritics(self):
        # Matches across stop place + title, case-insensitive
        res = roadtrips.search_trips(query="bixby MORRO", trips=self.trips)
        self.assertEqual([t["id"] for t in res["trips"]], ["us-big-sur-pch"])
        self.assertEqual(res["total"], 1)
        self.assertEqual(res["catalog_total"], len(self.trips))

        # Diacritic-insensitive match against Transfăgărășan / Bâlea / Pitești
        res = roadtrips.search_trips(query="transfagarasan balea", trips=self.trips)
        self.assertEqual([t["id"] for t in res["trips"]], ["ro-transfagarasan"])

        # Matches across designation + seasonal notes
        res = roadtrips.search_trips(query="all-american landslide", trips=self.trips)
        self.assertEqual([t["id"] for t in res["trips"]], ["us-big-sur-pch"])

        # Matches across countries and region label
        res = roadtrips.search_trips(query="middle east OM", trips=self.trips)
        self.assertEqual([t["id"] for t in res["trips"]], ["ae-om-dubai-muscat"])

        # No match
        res = roadtrips.search_trips(query="antarctica penguins", trips=self.trips)
        self.assertEqual(res["total"], 0)
        self.assertEqual(res["trips"], [])
        self.assertEqual(res["catalog_total"], len(self.trips))

    def test_facet_filters_and_days_buckets(self):
        # Region
        res = roadtrips.search_trips(region="europe", trips=self.trips)
        self.assertEqual({t["id"] for t in res["trips"]}, {"ro-transfagarasan", "is-ring-road", "gb-cotswolds-day"})

        # Season + EV
        res = roadtrips.search_trips(season="winter", ev="sparse", trips=self.trips)
        self.assertEqual([t["id"] for t in res["trips"]], ["ae-om-dubai-muscat"])

        # Theme & Mode
        res = roadtrips.search_trips(theme="desert", trips=self.trips)
        self.assertEqual([t["id"] for t in res["trips"]], ["ae-om-dubai-muscat"])
        res_bike = roadtrips.search_trips(mode="cycling", trips=self.trips)
        self.assertEqual([t["id"] for t in res_bike["trips"]], ["bike-shimanami-kaido"])
        res_drive = roadtrips.search_trips(mode="driving", trips=self.trips)
        self.assertEqual(res_drive["total"], 6)

        # Country (case-insensitive + UK->GB alias)
        res = roadtrips.search_trips(country="uk", trips=self.trips)
        self.assertEqual([t["id"] for t in res["trips"]], ["gb-cotswolds-day"])
        res = roadtrips.search_trips(country="om", trips=self.trips)
        self.assertEqual([t["id"] for t in res["trips"]], ["ae-om-dubai-muscat"])

        # min_rating
        res = roadtrips.search_trips(min_rating=5.0, trips=self.trips)
        self.assertEqual({t["id"] for t in res["trips"]}, {"us-big-sur-pch", "ro-transfagarasan", "is-ring-road", "bike-shimanami-kaido"})

        # Days buckets: day (max <= 1), weekend (min <= 3 and max >= 2), week (min <= 7 and max >= 4),
        # epic (max >= 8), week+ (max >= 4)
        self.assertEqual(
            {t["id"] for t in roadtrips.search_trips(days="day", trips=self.trips)["trips"]},
            {"ro-transfagarasan", "gb-cotswolds-day"},
        )
        self.assertEqual(
            {t["id"] for t in roadtrips.search_trips(days="weekend", trips=self.trips)["trips"]},
            {"us-big-sur-pch", "ae-om-dubai-muscat", "bike-shimanami-kaido"},
        )
        self.assertEqual(
            {t["id"] for t in roadtrips.search_trips(days="week", trips=self.trips)["trips"]},
            {"vn-ha-giang-loop", "is-ring-road"},
        )
        self.assertEqual(
            {t["id"] for t in roadtrips.search_trips(days="epic", trips=self.trips)["trips"]},
            {"is-ring-road"},
        )
        self.assertEqual(
            {t["id"] for t in roadtrips.search_trips(days="week+", trips=self.trips)["trips"]},
            {"vn-ha-giang-loop", "is-ring-road"},
        )

        # Catalog facets remain full catalog counts even when filtered
        filtered = roadtrips.search_trips(region="asia", trips=self.trips)
        self.assertEqual(filtered["total"], 2)
        self.assertEqual(filtered["facets"]["regions"]["europe"], 3)
        self.assertEqual(filtered["facets"]["regions"]["asia"], 2)
        self.assertEqual(filtered["facets"]["seasons"]["spring"], 5)
        self.assertEqual(filtered["facets"]["themes"]["mountain"], 4)
        self.assertEqual(filtered["facets"]["modes"], {"driving": 6, "cycling": 1})

    def test_sorting_and_pagination(self):
        # Default sort: rating desc, title asc
        ids = [t["id"] for t in roadtrips.search_trips(trips=self.trips)["trips"]]
        self.assertEqual(
            ids,
            [
                "is-ring-road",
                "us-big-sur-pch",
                "bike-shimanami-kaido",
                "ro-transfagarasan",
                "ae-om-dubai-muscat",
                "vn-ha-giang-loop",
                "gb-cotswolds-day",
            ],
        )

        # Distance ascending & descending
        asc = [t["id"] for t in roadtrips.search_trips(sort="distance", trips=self.trips)["trips"]]
        self.assertEqual(asc[0], "bike-shimanami-kaido")
        self.assertEqual(asc[-1], "is-ring-road")

        desc = [t["id"] for t in roadtrips.search_trips(sort="distance_desc", trips=self.trips)["trips"]]
        self.assertEqual(desc[0], "is-ring-road")
        self.assertEqual(desc[-1], "bike-shimanami-kaido")

        # Days ascending
        by_days = [t["id"] for t in roadtrips.search_trips(sort="days", trips=self.trips)["trips"]]
        self.assertEqual(by_days[:2], ["gb-cotswolds-day", "ro-transfagarasan"])
        self.assertEqual(by_days[-1], "is-ring-road")

        # Title ascending
        by_title = [t["id"] for t in roadtrips.search_trips(sort="title", trips=self.trips)["trips"]]
        self.assertEqual(by_title[0], "gb-cotswolds-day")
        self.assertEqual(by_title[-1], "ro-transfagarasan")

        # Pagination
        p1 = roadtrips.search_trips(limit=2, offset=0, trips=self.trips)
        p2 = roadtrips.search_trips(limit=2, offset=2, trips=self.trips)
        p3 = roadtrips.search_trips(limit=3, offset=4, trips=self.trips)
        p4 = roadtrips.search_trips(limit=2, offset=7, trips=self.trips)
        self.assertEqual(p1["total"], 7)
        self.assertEqual(
            [t["id"] for t in p1["trips"] + p2["trips"] + p3["trips"]],
            ids,
        )
        self.assertEqual(p4["trips"], [])
        self.assertEqual(p4["total"], 7)

        # limit=0 returns facets & totals with empty slice
        zero = roadtrips.search_trips(limit=0, trips=self.trips)
        self.assertEqual(zero["trips"], [])
        self.assertEqual(zero["total"], 7)

    def test_search_validation_errors(self):
        with self.assertRaises(ValueError):
            roadtrips.search_trips(region="antarctica", trips=self.trips)
        with self.assertRaises(ValueError):
            roadtrips.search_trips(season="monsoon", trips=self.trips)
        with self.assertRaises(ValueError):
            roadtrips.search_trips(theme="shopping", trips=self.trips)
        with self.assertRaises(ValueError):
            roadtrips.search_trips(mode="flying", trips=self.trips)
        with self.assertRaises(ValueError):
            roadtrips.search_trips(days="month", trips=self.trips)
        with self.assertRaises(ValueError):
            roadtrips.search_trips(ev="ultra", trips=self.trips)
        with self.assertRaises(ValueError):
            roadtrips.search_trips(sort="random", trips=self.trips)
        with self.assertRaises(ValueError):
            roadtrips.search_trips(min_rating=6.0, trips=self.trips)
        with self.assertRaises(ValueError):
            roadtrips.search_trips(offset=-1, trips=self.trips)
        with self.assertRaises(ValueError):
            roadtrips.search_trips(limit=-5, trips=self.trips)

    def test_get_trip_and_defensive_copy(self):
        trip = roadtrips.get_trip("us_big_sur_pch", trips=self.trips)
        self.assertEqual(trip["id"], "us-big-sur-pch")
        trip["title"] = "MUTATED"
        trip["stops"][0]["place"] = "MUTATED"
        fresh = roadtrips.get_trip("us-big-sur-pch", trips=self.trips)
        self.assertNotEqual(fresh["title"], "MUTATED")
        self.assertNotEqual(fresh["stops"][0]["place"], "MUTATED")

        with self.assertRaises(ValueError) as ctx:
            roadtrips.get_trip("us-big-sur-pchh", trips=self.trips)
        msg = str(ctx.exception)
        self.assertIn("unknown road trip", msg)
        self.assertIn("us-big-sur-pch", msg)
        self.assertIsNone(CLI_FLAG_RE.search(msg))

    def test_next_season_date_edge_cases(self):
        # Current month before 15th -> this month's 15th
        self.assertEqual(roadtrips.next_season_date(5, today=date(2026, 5, 1)), "2026-05-15T08:00")
        self.assertEqual(roadtrips.next_season_date(5, today=date(2026, 5, 14)), "2026-05-15T08:00")
        # Current month ON 15th -> next year
        self.assertEqual(roadtrips.next_season_date(5, today=date(2026, 5, 15)), "2027-05-15T08:00")
        # Current month AFTER 15th -> next year
        self.assertEqual(roadtrips.next_season_date(5, today=date(2026, 5, 16)), "2027-05-15T08:00")
        # Future month in same year
        self.assertEqual(roadtrips.next_season_date(11, today=date(2026, 5, 20)), "2026-11-15T08:00")
        # Earlier month in same year -> next year
        self.assertEqual(roadtrips.next_season_date(3, today=date(2026, 5, 1)), "2027-03-15T08:00")
        # Year boundaries & leap day
        self.assertEqual(roadtrips.next_season_date(12, today=date(2026, 12, 14)), "2026-12-15T08:00")
        self.assertEqual(roadtrips.next_season_date(12, today=date(2026, 12, 15)), "2027-12-15T08:00")
        self.assertEqual(roadtrips.next_season_date(1, today=date(2026, 12, 31)), "2027-01-15T08:00")
        self.assertEqual(roadtrips.next_season_date(2, today=date(2024, 2, 29)), "2025-02-15T08:00")

        for bad in (0, 13, -1, True, "5"):
            with self.assertRaises(ValueError):
                roadtrips.next_season_date(bad)  # type: ignore[arg-type]

    def test_to_trip_state_and_pipeline_compatibility(self):
        with (
            mock.patch("drivewell.http.get_json", _forbid_network),
            mock.patch("drivewell.http.get_bytes", _forbid_network),
            mock.patch("drivewell.http.post_json", _forbid_network),
            mock.patch("drivewell.http.post_form", _forbid_network),
        ):
            # Trip without default_prices, use_season_date=False
            pch = self.trips[0]
            state = roadtrips.to_trip_state(pch, use_season_date=False)
            self.assertEqual(len(state["stops"]), 3)
            self.assertEqual(state["stops"][0], {"place": "Monterey, California, United States", "at": "36.6002,-121.8947"})
            self.assertFalse(state["round_trip"])
            self.assertNotIn("depart", state)
            self.assertNotIn("price_for", state)
            self.assertEqual(state["trip_meta"]["id"], "us-big-sur-pch")
            self.assertEqual(state["trip_meta"]["rating"], 5.0)
            self.assertEqual(state["trip_meta"]["sources"][0]["id"], "osm")
            self.assertTrue(state["trip_meta"]["sources"][0]["url"])

            # Trip WITH default_prices + stop time + use_season_date=True
            om_trip = self.trips[2]
            state2 = roadtrips.to_trip_state(om_trip, use_season_date=True, today=date(2026, 12, 12))
            self.assertEqual(state2["depart"], "2027-11-15T08:00")
            self.assertEqual(state2["price_for"], ["AE=2.95 AED/L", "OM=0.239 OMR/L"])
            self.assertEqual(state2["stops"][1]["time"], "1h")

            # Large price (VND) never uses scientific notation
            vn_state = roadtrips.to_trip_state(self.trips[5])
            self.assertEqual(vn_state["price_for"], ["VN=23500 VND/L"])

            # Cycling trip automatically sets preset="bicycle"
            bike_state = roadtrips.to_trip_state(self.trips[6])
            self.assertEqual(bike_state["preset"], "bicycle")
            self.assertEqual(bike_state["trip_meta"]["mode"], "cycling")
            self.assertNotIn("preset", state)

            # Every state (minus trip_meta) passes Drive Well's files.check() & api.request()
            for trip in self.trips:
                st = roadtrips.to_trip_state(trip, use_season_date=True, today=date(2026, 12, 12))
                trip_cfg = {k: v for k, v in st.items() if k != "trip_meta"}
                checked, notes = files.check(trip_cfg)
                self.assertEqual(notes, [])
                self.assertGreaterEqual(len(checked["stops"]), 2)
                body = files.to_body(checked)
                if trip.get("mode") != "cycling":
                    body |= {"mpg": 30}
                req = api.request(body)
                self.assertEqual(req.round_trip, trip["round_trip"])
                self.assertEqual(len(req.stops), len(trip["stops"]))
                if trip.get("mode") == "cycling":
                    self.assertEqual(req.economy.kind, "bicycle")

    def test_format_cli_and_format_trip_cli(self):
        res = roadtrips.search_trips(region="middle-east", trips=self.trips)
        default_out = roadtrips.format_cli(res)
        us_out = roadtrips.format_cli(res, units="us")
        metric_out = roadtrips.format_cli(res, units="metric")

        self.assertEqual(default_out, metric_out)
        self.assertIn("Dubai to Muscat Desert & Hajar Highway", us_out)
        self.assertIn("[4.5]", us_out)
        self.assertIn("289 mi", us_out)
        self.assertIn("465 km", metric_out)
        self.assertIn("2-3 days", us_out)
        self.assertIn("Autumn, Winter, Spring", us_out)
        self.assertIn("EV: Sparse", us_out)
        self.assertIn("Cross-Border Desert Corridor", us_out)
        self.assertIn("summer desert temperatures", us_out)

        empty_out = roadtrips.format_cli(roadtrips.search_trips(query="no-match-xyz", trips=self.trips))
        self.assertIn("No road trips matched", empty_out)

        detail_default = roadtrips.format_trip_cli(self.trips[2])
        detail_us = roadtrips.format_trip_cli(self.trips[2], units="us")
        detail_metric = roadtrips.format_trip_cli(self.trips[2], units="metric")
        self.assertEqual(detail_default, detail_metric)
        self.assertNotIn("\u2014", detail_default)
        self.assertIn("4.5/5", detail_us)
        self.assertIn("Mode:         Driving", detail_us)
        self.assertIn("289 mi (one-way)", detail_us)
        self.assertIn("465 km (one-way)", detail_metric)
        self.assertIn("November", detail_us)
        self.assertIn("Stops (3):", detail_us)
        self.assertIn("OM: 0.239 OMR/L", detail_us)
        self.assertIn("Sources:", detail_us)
        self.assertIn("Links:", detail_us)
        self.assertIn("Google Maps:", detail_us)
        self.assertIn("Wikimedia Commons", detail_us)
        self.assertIn("OpenStreetMap:", detail_us)

        pch_detail = roadtrips.format_trip_cli(self.trips[0])
        self.assertIn("Caltrans QuickMap: https://quickmap.dot.ca.gov/", pch_detail)

        with self.assertRaises(ValueError):
            roadtrips.format_cli(res, units="imperial")
        with self.assertRaises(ValueError):
            roadtrips.format_trip_cli(self.trips[0], units="imperial")

    def test_enrich_trip_sources_and_links(self):
        # One-way driving trip with 3 stops + special_links
        pch = self.trips[0]
        snap = copy.deepcopy(pch)
        enriched = roadtrips.enrich_trip(pch)
        self.assertEqual(pch, snap, "enrich_trip must not mutate its input")
        self.assertIn("sources", enriched)
        self.assertEqual(len(enriched["sources"]), 1)
        src = enriched["sources"][0]
        self.assertEqual(src["id"], "osm")
        self.assertTrue(src["title"])
        self.assertTrue(src["url"])
        self.assertTrue(src["note"])
        self.assertEqual(enriched["special_links"], [{"label": "Caltrans QuickMap", "url": "https://quickmap.dot.ca.gov/"}])
        links = enriched["links"]
        self.assertEqual(set(links), {"google_maps", "photos", "osm"})
        self.assertIn("https://www.google.com/maps/dir/?api=1", links["google_maps"])
        self.assertIn("origin=36.600200%2C-121.894700", links["google_maps"])
        self.assertIn("destination=35.365800%2C-120.849900", links["google_maps"])
        self.assertIn("waypoints=36.270400%2C-121.808100", links["google_maps"])
        self.assertIn("travelmode=driving", links["google_maps"])
        self.assertIn("commons.wikimedia.org/w/index.php?", links["photos"])
        self.assertIn("search=Pacific+Coast+Highway+Big+Sur", links["photos"])
        self.assertIn("Special%3AMediaSearch", links["photos"])
        self.assertIn("type=image", links["photos"])
        self.assertEqual(
            links["osm"],
            "https://www.openstreetmap.org/directions?engine=fossgis_osrm_car&route=36.60020,-121.89470;35.36580,-120.84990",
        )

        # Cycling trip uses bicycling travelmode & fossgis_osrm_bike engine, and defaults special_links to []
        bike_enriched = roadtrips.enrich_trip(self.trips[6])
        self.assertEqual(bike_enriched["special_links"], [])
        self.assertIn("travelmode=bicycling", bike_enriched["links"]["google_maps"])
        self.assertIn("engine=fossgis_osrm_bike", bike_enriched["links"]["osm"])
        self.assertIn("search=Shimanami+Kaido+bridge", bike_enriched["links"]["photos"])

        # Round-trip whose last stop != first stop appends origin as destination on Google Maps
        # and uses farthest stop on OSM directions
        loop = copy.deepcopy(self.trips[0])
        loop["round_trip"] = True
        loop_links = roadtrips.enrich_trip(loop)["links"]
        self.assertIn("origin=36.600200%2C-121.894700", loop_links["google_maps"])
        self.assertIn("destination=36.600200%2C-121.894700", loop_links["google_maps"])
        self.assertIn("36.270400%2C-121.808100%7C35.365800%2C-120.849900", loop_links["google_maps"])
        self.assertIn("route=36.60020,-121.89470;35.36580,-120.84990", loop_links["osm"])

        # Round-trip that already repeats origin at the end does not duplicate it on Google Maps
        # and picks Akureyri (farthest stop, ~250 km) instead of repeated Reykjavik (0 km) on OSM
        ring_links = roadtrips.enrich_trip(self.trips[3])["links"]
        self.assertIn("origin=64.146600%2C-21.942600", ring_links["google_maps"])
        self.assertIn("destination=64.146600%2C-21.942600", ring_links["google_maps"])
        self.assertIn("waypoints=63.418600%2C-19.006000%7C65.688500%2C-18.126200", ring_links["google_maps"])
        self.assertEqual(
            ring_links["osm"],
            "https://www.openstreetmap.org/directions?engine=fossgis_osrm_car&route=64.14660,-21.94260;65.68850,-18.12620",
        )

    def test_scales_to_1000_plus_trips(self):
        base = self.trips[0]
        many = []
        regions = list(roadtrips.REGIONS)
        for i in range(1050):
            t = copy.deepcopy(base)
            t["id"] = f"route-{i:04d}"
            t["title"] = f"Scenic Corridor #{i:04d}"
            t["region"] = regions[i % len(regions)]
            t["distance_km"] = 100 + (i % 900)
            t["rating"] = roadtrips.RATINGS[i % len(roadtrips.RATINGS)]
            many.append(t)

        res = roadtrips.search_trips(query="corridor #0999", limit=10, trips=many)
        self.assertEqual(res["catalog_total"], 1050)
        self.assertEqual(res["total"], 1)
        self.assertEqual(res["trips"][0]["id"], "route-0999")

        page = roadtrips.search_trips(region="europe", sort="distance_desc", limit=25, offset=50, trips=many)
        self.assertEqual(page["total"], 150)
        self.assertEqual(len(page["trips"]), 25)
        self.assertGreaterEqual(page["trips"][0]["distance_km"], page["trips"][-1]["distance_km"])


class RoadTripsValidationAndBuilderTest(unittest.TestCase):
    def setUp(self):
        roadtrips.clear_cache()

    def tearDown(self):
        roadtrips.clear_cache()

    def test_validator_catches_schema_errors(self):
        valid = _sample_trips()[0]
        self.assertEqual(roadtrips.validate_trip(valid), [])

        cases = [
            ("bad id", {"id": "Bad_ID!"}, "id must match"),
            ("short id", {"id": "ab"}, "id must match"),
            ("empty title", {"title": "   "}, "title must be"),
            ("bad region", {"region": "mars"}, "region"),
            ("bad country", {"countries": ["usa"]}, "invalid country code"),
            ("dup country", {"countries": ["US", "US"]}, "duplicate country code"),
            ("too few stops", {"stops": [valid["stops"][0]]}, "2 to 8"),
            ("too many stops", {"stops": [valid["stops"][0]] * 9}, "2 to 8"),
            ("bad lat", {"stops": [{"place": "A", "at": "95.0,10.0"}, valid["stops"][1]]}, "latitude"),
            ("bad lon", {"stops": [{"place": "A", "at": "10.0,-185.0"}, valid["stops"][1]]}, "longitude"),
            ("bad coord format", {"stops": [{"place": "A", "at": "not-coords"}, valid["stops"][1]]}, "invalid coordinates"),
            ("non-bool round_trip", {"round_trip": "yes"}, "boolean"),
            ("zero distance", {"distance_km": 0}, "positive number"),
            ("bool distance", {"distance_km": True}, "positive number"),
            ("inverted days", {"days": [5, 2]}, "1 <= min_days <= max_days"),
            ("zero days", {"days": [0, 2]}, "1 <= min_days <= max_days"),
            ("bad season", {"best_seasons": ["monsoon"]}, "invalid season"),
            ("bad month", {"suggested_month": 13}, "1 to 12"),
            ("bad theme", {"themes": ["space"]}, "invalid theme"),
            ("bad ev", {"ev_readiness": "ultra"}, "ev_readiness"),
            ("bad rating", {"rating": 4.2}, "rating"),
            ("bool rating", {"rating": True}, "rating"),
            ("empty designation", {"designation": ""}, "designation"),
            ("empty summary", {"summary": ""}, "summary"),
            ("unknown ref", {"source_ref": ["nonexistent-ref-xyz"]}, "unknown source_ref"),
            ("bad default_prices key", {"default_prices": {"USA": {"price": 1.0, "unit": "L", "currency": "USD"}}}, "2-letter"),
            ("bad default_prices unit", {"default_prices": {"OM": {"price": 1.0, "unit": "kg", "currency": "OMR"}}}, "unit"),
            ("bad default_prices currency", {"default_prices": {"OM": {"price": 1.0, "unit": "L", "currency": "OM"}}}, "3-letter"),
            ("bad default_prices price", {"default_prices": {"OM": {"price": -1, "unit": "L", "currency": "OMR"}}}, "positive number"),
            ("bad mode", {"mode": "train"}, "mode"),
            ("empty photo_query", {"photo_query": "   "}, "photo_query"),
            ("bad special_links type", {"special_links": "https://example.com"}, "special_links must be a list"),
            ("bad special_links item", {"special_links": [{"label": "X"}]}, "exact keys label, url"),
            ("bad special_links url", {"special_links": [{"label": "X", "url": "ftp://x"}]}, "http(s) URL"),
            ("unexpected field", {"extra_bogus": 1}, "unexpected fields"),
        ]
        for name, patch, needle in cases:
            with self.subTest(case=name):
                broken = copy.deepcopy(valid)
                broken.update(patch)
                errs = roadtrips.validate_trip(broken)
                self.assertTrue(any(needle in e for e in errs), f"expected '{needle}' in {errs}")

        # skip ref check allows unregistered ref IDs
        custom_ref = copy.deepcopy(valid)
        custom_ref["source_ref"] = ["future-ref-id"]
        self.assertEqual(roadtrips.validate_trip(custom_ref, check_refs=False), [])

        # Duplicate trip IDs caught at catalog level
        dup_catalog = {
            "version": 1,
            "updated": "2026-12-12",
            "trips": [valid, copy.deepcopy(valid)],
        }
        cat_errs = roadtrips.validate_catalog(dup_catalog)
        self.assertTrue(any("duplicate trip id" in e for e in cat_errs))

    def test_builder_round_trip_and_reproducible_gzip(self):
        sample = _sample_trips()
        part1 = {"sources": [{"id": "osm", "title": "OSM"}], "trips": sample[:3]}
        part2 = {"sources": [{"id": "valhalla", "title": "Valhalla"}], "trips": sample[3:]}

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            p1 = root / "part1.json"
            p2 = root / "part2.json"
            p1.write_text(json.dumps(part1), encoding="utf-8")
            p2.write_text(json.dumps(part2), encoding="utf-8")

            out_a = root / "dir_a" / "roadtrips.json.gz"
            out_b = root / "dir_b" / "different_name.json.gz"
            cat_out = root / "catalog.json"

            # Build A via CLI main()
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = build_roadtrips.main([
                    "--inputs", str(p1), str(p2),
                    "--output", str(out_a),
                    "--write-catalog", str(cat_out),
                    "--updated", "2026-12-12",
                ])
            self.assertEqual(rc, 0)
            self.assertTrue(out_a.exists())
            self.assertTrue(cat_out.exists())

            # Build B from merged catalog to a different path -> must be byte-for-byte identical
            with redirect_stdout(io.StringIO()):
                rc2 = build_roadtrips.main([
                    "--inputs", str(cat_out),
                    "--output", str(out_b),
                ])
            self.assertEqual(rc2, 0)
            self.assertEqual(out_a.read_bytes(), out_b.read_bytes())

            # Verify deterministic sort order (-rating, region, id)
            with gzip.open(out_a, "rt", encoding="utf-8") as fh:
                built = json.load(fh)
            self.assertEqual(built["version"], 1)
            self.assertEqual(built["updated"], "2026-12-12")
            actual_order = [(t["rating"], t["region"], t["id"]) for t in built["trips"]]
            expected_order = sorted(actual_order, key=lambda x: (-x[0], x[1], x[2]))
            self.assertEqual(actual_order, expected_order)

            # Verify load_catalog(), search_trips(), get_trip() work against built .json.gz offline
            with (
                mock.patch.object(roadtrips, "DATA", out_a),
                mock.patch("drivewell.http.get_json", _forbid_network),
                mock.patch("drivewell.http.get_bytes", _forbid_network),
            ):
                roadtrips.clear_cache()
                loaded = roadtrips.load_catalog()
                self.assertEqual(loaded["updated"], "2026-12-12")
                self.assertEqual(len(loaded["trips"]), len(sample))
                res = roadtrips.search_trips(region="europe")
                self.assertEqual(res["total"], 3)
                self.assertEqual(res["updated"], "2026-12-12")
                got = roadtrips.get_trip("is-ring-road")
                self.assertEqual(got["title"], "Iceland Ring Road (Route 1)")

    def test_builder_check_only_and_skip_ref_check(self):
        trip = copy.deepcopy(_sample_trips()[0])
        trip["source_ref"] = ["unregistered-dry-run-ref"]

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            inp = root / "dry.json"
            out = root / "should_not_exist.json.gz"
            inp.write_text(json.dumps({"trips": [trip]}), encoding="utf-8")

            # Fails without --skip-ref-check
            err_buf = io.StringIO()
            with redirect_stderr(err_buf):
                rc_fail = build_roadtrips.main(["--inputs", str(inp), "--output", str(out)])
            self.assertEqual(rc_fail, 1)
            self.assertIn("unregistered-dry-run-ref", err_buf.getvalue())
            self.assertFalse(out.exists())

            # Succeeds with --skip-ref-check --check-only and does not write output
            out_buf = io.StringIO()
            with redirect_stdout(out_buf):
                rc_ok = build_roadtrips.main([
                    "--inputs", str(inp),
                    "--output", str(out),
                    "--skip-ref-check",
                    "--check-only",
                ])
            self.assertEqual(rc_ok, 0)
            self.assertIn("OK: validated 1 road trips", out_buf.getvalue())
            self.assertFalse(out.exists())


class BundledRoadTripsCatalogTest(unittest.TestCase):
    def setUp(self):
        roadtrips.clear_cache()

    def tearDown(self):
        roadtrips.clear_cache()

    def test_bundled_catalog_valid_when_present(self):
        if not roadtrips.DATA.exists():
            self.skipTest(f"{roadtrips.DATA} has not been built yet")

        with (
            mock.patch("drivewell.http.get_json", _forbid_network),
            mock.patch("drivewell.http.get_bytes", _forbid_network),
            mock.patch("drivewell.http.post_json", _forbid_network),
            mock.patch("drivewell.http.post_form", _forbid_network),
        ):
            catalog = roadtrips.load_catalog()
            errors = roadtrips.validate_catalog(catalog, known_refs=references.REFERENCES, check_refs=True)
            self.assertEqual(errors, [], f"catalog validation errors: {errors[:5]}")
            self.assertGreaterEqual(len(catalog["trips"]), 1100)

            res = roadtrips.search_trips()
            self.assertEqual(res["catalog_total"], len(catalog["trips"]))
            self.assertGreaterEqual(res["facets"]["modes"]["driving"], 1000)
            self.assertGreaterEqual(res["facets"]["modes"]["cycling"], 100)
            for region in roadtrips.REGIONS:
                self.assertGreater(res["facets"]["regions"][region], 0, f"no trips in region {region}")
            for theme in roadtrips.THEMES:
                self.assertGreater(res["facets"]["themes"][theme], 0, f"no trips in theme {theme}")

            buzz_re = re.compile(r"\b(hand[- ]?curated|iconic|legendary|bucket[- ]?list|breathtaking|magical|unforgettable)\b", re.IGNORECASE)
            for trip in catalog["trips"]:
                for field in ("title", "summary", "designation", "seasonal_notes", "photo_query"):
                    self.assertNotIn("\u2014", trip[field], f"{trip['id']}.{field} contains em dash")
                for field in ("title", "summary", "designation", "seasonal_notes"):
                    self.assertIsNone(buzz_re.search(trip[field]), f"{trip['id']}.{field}: {trip[field]}")
                st = roadtrips.to_trip_state(trip, use_season_date=True, today=date(2026, 12, 12))
                if trip["mode"] == "cycling":
                    self.assertEqual(st.get("preset"), "bicycle", trip["id"])
                trip_cfg = {k: v for k, v in st.items() if k != "trip_meta"}
                checked, notes = files.check(trip_cfg)
                self.assertEqual(notes, [], f"{trip['id']}: unexpected notes {notes}")
                self.assertGreaterEqual(len(checked["stops"]), 2)


if __name__ == "__main__":
    unittest.main()
