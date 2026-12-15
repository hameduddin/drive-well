"""Offline unit tests for motorcycle & scooter support:
- 6 presets (scooter-50, scooter-125, motorcycle-commuter, motorcycle-touring, e-scooter, e-motorcycle)
- Natural --car aliases & passenger cap validation (<= 2)
- Valhalla native 'motorcycle' & 'motor_scooter' costing (+ ORS avoid highways, compare route isolation)
- Aerodynamic highway drag, top-speed caps, high weight sensitivity, fractional AC charging kW
- EMEP/EEA COPERT L-category tailpipe pollutants, 2-wheel non-exhaust PM, and lifecycle manufacturing CO2e
"""

from __future__ import annotations

import contextlib
import io
import unittest

from drivewell import api, cli, economy, load as vload, presets, trip
from drivewell.routing import ors
from drivewell.routing.base import Route, Segment
from tests.fakes import FakeWeb, patch_web


class MotorcycleAndScooterTest(unittest.TestCase):
    def test_all_six_presets_and_aliases(self):
        expected = (
            "scooter-50", "scooter-125", "motorcycle-commuter",
            "motorcycle-touring", "e-scooter", "e-motorcycle",
        )
        for pid in expected:
            p = presets.get(pid)
            self.assertTrue(p.two_wheeler)
            e = economy.from_preset(p)
            self.assertTrue(e.two_wheeler)
            self.assertEqual(e.vehicle_class, pid)
            if pid.startswith("e-"):
                self.assertEqual(e.kind, "electric")
                self.assertEqual(e.fuel, "electricity")
                self.assertGreater(e.dc_kw or 0.0, 0.0)
            else:
                self.assertEqual(e.kind, "fuel")
                self.assertEqual(e.fuel, "regular")

        self.assertEqual(presets.match_two_wheeler("50cc scooter"), "scooter-50")
        self.assertEqual(presets.match_two_wheeler("moped"), "scooter-50")
        self.assertEqual(presets.match_two_wheeler("scooter"), "scooter-125")
        self.assertEqual(presets.match_two_wheeler("motorcycle"), "motorcycle-commuter")
        self.assertEqual(presets.match_two_wheeler("touring motorcycle"), "motorcycle-touring")
        self.assertEqual(presets.match_two_wheeler("e-scooter"), "e-scooter")
        self.assertEqual(presets.match_two_wheeler("electric motorcycle"), "e-motorcycle")
        # Must never hijack ordinary car queries
        self.assertIsNone(presets.match_two_wheeler("2020 Honda Civic"))
        self.assertIsNone(presets.match_two_wheeler("Tesla Model 3"))

    def test_cli_alias_and_passenger_cap(self):
        req = cli.build_request(cli._parser().parse_args([
            "estimate", "--distance", "50km", "--country", "DE",
            "--car", "electric scooter", "--passengers", "2", "--cargo", "10kg",
        ]))
        self.assertEqual(req.economy.vehicle_class, "e-scooter")
        self.assertEqual(req.economy.kind, "electric")
        self.assertEqual(req.load.passengers, 2)
        self.assertEqual(req.load.cargo_kg, 10.0)

        with self.assertRaises(ValueError) as ctx:
            cli.build_request(cli._parser().parse_args([
                "estimate", "--distance", "50km", "--country", "DE",
                "--preset", "motorcycle-commuter", "--passengers", "3",
            ]))
        self.assertIn("at most 2 people", str(ctx.exception))

    def test_valhalla_costing_and_compare_isolation(self):
        web = FakeWeb()
        with patch_web(web):
            r_moped = trip.plan_trip(trip.TripRequest(
                stops=["Boston, MA", "New York, NY"],
                economy=economy.from_preset(presets.get("scooter-50")),
                find_stations=False, weather=False, hills=False,
            ))
            r_moto = trip.plan_trip(trip.TripRequest(
                stops=["Boston, MA", "New York, NY"],
                economy=economy.from_preset(presets.get("motorcycle-touring")),
                find_stations=False, weather=False, hills=False,
            ))
        route_calls = [payload for url, payload in web.calls if url.endswith("/route")]
        self.assertEqual(len(route_calls), 2)
        self.assertEqual(route_calls[0]["costing"], "motor_scooter")
        self.assertEqual(route_calls[0]["costing_options"]["motor_scooter"]["use_highways"], 0.0)
        self.assertEqual(route_calls[0]["costing_options"]["motor_scooter"]["top_speed"], 50)
        self.assertEqual(route_calls[1]["costing"], "motorcycle")
        # 50 cc scooter is capped at 50 km/h, so it takes far longer than touring motorcycle
        self.assertGreater(r_moped["duration_s"], r_moto["duration_s"] * 1.4)

        # Comparing a motorway-avoiding scooter with a car must route each with its own costing
        web2 = FakeWeb()
        with patch_web(web2):
            cmp = api.compare({
                "stops": ["Boston, MA", "New York, NY"],
                "hills": "off", "temp": "mild",
                "cars": [{"preset": "scooter-50"}, {"mpg": 30}],
            })
        cmp_routes = [payload["costing"] for url, payload in web2.calls if url.endswith("/route")]
        self.assertIn("motor_scooter", cmp_routes)
        self.assertIn("auto", cmp_routes)
        self.assertEqual(len(cmp["cars"]), 2)

    def test_ors_motor_scooter_avoids_highways(self):
        captured = {}

        def fake_post(profile, body, key):
            captured["profile"] = profile
            captured["body"] = body
            return {
                "features": [{
                    "geometry": {"coordinates": [[-71.06, 42.36, 10.0], [-71.00, 42.40, 15.0]]},
                    "properties": {
                        "summary": {"distance": 10_000, "duration": 900},
                        "segments": [{"distance": 10_000, "duration": 900}],
                        "way_points": [0, 1],
                        "extras": {"waycategory": {"values": [[0, 1, 0]]}, "tollways": {"values": [[0, 1, 0]]}},
                    },
                }]
            }

        pa = trip.geo.Place("A", "A", "A", 42.36, -71.06, country_code="US", region_code="MA")
        pb = trip.geo.Place("B", "B", "B", 42.40, -71.00, country_code="US", region_code="MA")
        orig_post, orig_key = ors._post, ors.config.ors_key
        try:
            ors._post = fake_post
            ors.config.ors_key = lambda: "test-key"
            ors.route([pa, pb], ferries=False, motorcycle="motor_scooter")
        finally:
            ors._post, ors.config.ors_key = orig_post, orig_key
        self.assertEqual(captured["profile"], "driving-car")
        self.assertIn("highways", captured["body"]["options"]["avoid_features"])
        self.assertIn("ferries", captured["body"]["options"]["avoid_features"])

    def test_aerodynamic_highway_penalty_and_weight_sensitivity(self):
        # High highway speed penalizes a motorcycle more sharply than a car of identical combined MPG
        moto = economy.from_preset(presets.get("motorcycle-commuter"))
        car = economy.manual(mpg=presets.get("motorcycle-commuter").mpg)
        self.assertGreater(moto.per_100km(75.0) / moto.per_100km(60.0), car.per_100km(75.0) / car.per_100km(60.0))

        # Adding a 2nd rider + 20 kg luggage moves energy share significantly more on a 175 kg bike than a car
        segs = [Segment(40.0, 45.0, 45.0, "residential", urban=True, country="US", region="CA"),
                Segment(40.0, 90.0, 90.0, "primary", country="US", region="CA")]
        rt = Route(80_000, 4400, [(80_000, 4400)], segs, [[-122.4, 37.7], [-122.0, 37.4]], "valhalla", detailed=True)
        pa = trip.geo.Place("A", "A", "A", 37.7, -122.4, country_code="US", region_code="CA")
        pb = trip.geo.Place("B", "B", "B", 37.4, -122.0, country_code="US", region_code="CA")
        heavy_load = vload.VehicleLoad(mode="people", passengers=2, passenger_kg=75.0, cargo_kg=20.0)
        with patch_web(FakeWeb()):
            m1 = trip.plan_trip(trip.TripRequest(stops=["A", "B"], economy=moto, price=4.0, find_stations=False, weather=False, hills=False), places=[pa, pb], route=rt)
            m2 = trip.plan_trip(trip.TripRequest(stops=["A", "B"], economy=moto, price=4.0, load=heavy_load, find_stations=False, weather=False, hills=False), places=[pa, pb], route=rt)
            c1 = trip.plan_trip(trip.TripRequest(stops=["A", "B"], economy=car, price=4.0, find_stations=False, weather=False, hills=False), places=[pa, pb], route=rt)
            c2 = trip.plan_trip(trip.TripRequest(stops=["A", "B"], economy=car, price=4.0, load=heavy_load, find_stations=False, weather=False, hills=False), places=[pa, pb], route=rt)
        moto_pct = (m2["energy"]["amount"] - m1["energy"]["amount"]) / m1["energy"]["amount"]
        car_pct = (c2["energy"]["amount"] - c1["energy"]["amount"]) / c1["energy"]["amount"]
        self.assertGreater(moto_pct, car_pct * 2.5)
        self.assertGreater(moto_pct, 0.08)

    def test_l_category_emissions_and_electric_charging(self):
        with patch_web(FakeWeb()):
            r_car = trip.plan_trip(trip.TripRequest(
                distance_km=100.0, country="CA", region="QC",
                economy=economy.manual(l100km=7.5), price=1.60, weather=False, hills=False, cold_starts=0,
            ))
            r_moto = trip.plan_trip(trip.TripRequest(
                distance_km=100.0, country="CA", region="QC",
                economy=economy.from_preset(presets.get("motorcycle-commuter")), price=1.60, weather=False, hills=False, cold_starts=0,
            ))
            r_escoot = trip.plan_trip(trip.TripRequest(
                distance_km=100.0, country="CA", region="QC",
                economy=economy.from_preset(presets.get("e-scooter")), price=0.08, weather=False, hills=False,
            ))

        # Petrol motorcycle: lower CO2 & lower non-exhaust PM & smaller manufacturing CO2e than car,
        # but higher tailpipe CO & VOC per km (COPERT L-category)
        self.assertLess(r_moto["emissions"]["total_kg"], r_car["emissions"]["total_kg"])
        self.assertLess(r_moto["emissions"]["non_exhaust"]["pm10_g"], r_car["emissions"]["non_exhaust"]["pm10_g"] * 0.6)
        self.assertLess(r_moto["emissions"]["manufacturing"]["vehicle_kg"], 1500)
        self.assertGreater(r_moto["emissions"]["pollutants"]["co_g"], r_car["emissions"]["pollutants"]["co_g"] * 1.5)
        self.assertGreater(r_moto["emissions"]["pollutants"]["voc_g"], r_car["emissions"]["pollutants"]["voc_g"] * 2.5)
        self.assertIn("L-category", r_moto["emissions"]["pollutants"]["standard"])

        # Electric scooter: zero tailpipe, 50% regen brake cut, 1.5 kW AC charging preserved
        self.assertEqual(r_escoot["emissions"]["pollutants"]["nox_g"], 0.0)
        self.assertEqual(r_escoot["emissions"]["non_exhaust"]["regen_brake_reduction_pct"], 50)
        self.assertIsNotNone(r_escoot["charging"])
        self.assertEqual(r_escoot["charging"]["car_kw"], 1.5)
        self.assertLess(r_escoot["emissions"]["lifecycle_kg"], r_moto["emissions"]["lifecycle_kg"] * 0.4)

    def test_cli_presets_lists_motorcycles_and_scooters(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = cli.main(["presets"])
        self.assertEqual(code, 0)
        out = buf.getvalue()
        for pid in ("scooter-50", "scooter-125", "motorcycle-commuter", "motorcycle-touring", "e-scooter", "e-motorcycle"):
            self.assertIn(pid, out)
        self.assertIn("no motorways", out)
        self.assertIn("kWh/100 km", out)

    def test_audit_regressions_moto_duration_factors_ac_charging_and_search(self):
        from drivewell import charging, vehicles

        # 1. scooter-50 with --traffic none has duration_free_s == duration_s and skips "Your car" factor
        with patch_web(FakeWeb()):
            r_moped = trip.plan_trip(trip.TripRequest(
                stops=["Boston, MA", "New York, NY"],
                economy=economy.from_preset(presets.get("scooter-50")),
                conditions=trip.Conditions(traffic="none"),
                explain=True, find_stations=False, weather=False, hills=False,
            ))
        self.assertEqual(r_moped["duration_s"], r_moped["duration_free_s"])
        self.assertNotIn("car", [row["id"] for row in r_moped["factors"]["rows"]])

        # 2. Low-power AC charging (1.5 kW e-scooter) uses flat AC curve instead of DC taper (~112-120 min, not ~228 min)
        mins_ac = charging.minutes(0.7, 3.5, 3.5, 1.5, 11.0)
        self.assertLess(mins_ac, 140.0)
        self.assertGreater(mins_ac, 105.0)

        # 3. Year-prefixed alias and vehicle search surface two-wheeler presets
        self.assertEqual(presets.match_two_wheeler("2024 motorcycle"), "motorcycle-commuter")
        hits = vehicles.search("motorcycle")
        self.assertTrue(any(h.get("preset") == "motorcycle-commuter" for h in hits))


if __name__ == "__main__":
    unittest.main()
