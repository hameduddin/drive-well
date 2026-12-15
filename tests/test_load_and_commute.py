"""Offline tests for vehicle weight dependence (fuel, passengers, cargo, flat payload, stone units)
and commuting cost projections (weekly, monthly, annual, specific calendar dates, weekends, times,
seasonal weather toggle, and opt-in summer price adjustment).
"""

from __future__ import annotations

import contextlib
import http.client
import io
import json
import threading
import unittest
from datetime import date

from drivewell import api, cli, commute, files, load as vload, mcp, trip, units, web
from tests.fakes import FakeWeb, patch_web


def _plan(*argv: str, web_fake: FakeWeb | None = None) -> dict:
    with patch_web(web_fake or FakeWeb()):
        req = cli.build_request(cli._parser().parse_args(["estimate", *argv]))
        req.explain = True
        return trip.plan_trip(req)


class MassUnitsAndLoadTest(unittest.TestCase):
    def test_stone_unit_parsing_and_formatting(self):
        self.assertAlmostEqual(units.parse_quantity("12st", "weight", "metric"), 12 * 6.35029318, places=4)
        self.assertAlmostEqual(units.parse_quantity("10 stone", "weight", "metric"), 10 * 6.35029318, places=4)
        self.assertAlmostEqual(units.parse_quantity("0kg", "weight", "metric", allow_zero=True), 0.0)
        self.assertEqual(units.format_mass(75.0, "kg"), "75 kg")
        self.assertEqual(units.format_mass(75.0, "lb"), "165 lb")
        self.assertEqual(units.format_mass(75.0, "st"), "11.8 st")

    def test_fuel_weight_depends_on_tank_settings(self):
        base = ["Boston, MA", "New York, NY", "--mpg", "30", "--price", "3.5", "--temp", "mild"]
        full = _plan(*base, "--start-fuel", "full", "--tank", "80L")
        quarter = _plan(*base, "--start-fuel", "1/4", "--tank", "80L")
        self.assertGreater(full["load"]["fuel_start_kg"], quarter["load"]["fuel_start_kg"])
        self.assertGreater(full["energy"]["amount"], quarter["energy"]["amount"])
        self.assertIn("afdc-fuel-properties", {r["id"] for r in full["references"]})

    def test_ev_has_zero_fuel_weight_change(self):
        r = _plan("Boston, MA", "New York, NY", "--car", "2020 Tesla Model 3", "--price", "0.25", "--temp", "mild", "--no-stations")
        self.assertEqual(r["load"]["fuel_start_kg"], 0.0)
        self.assertEqual(r["load"]["fuel_mean_kg"], 0.0)

    def test_passengers_cargo_and_flat_payload_equivalence(self):
        base = ["Boston, MA", "New York, NY", "--mpg", "30", "--price", "3.5", "--temp", "mild"]
        solo = _plan(*base)
        loaded_people = _plan(*base, "--passengers", "4", "--passenger-weight", "80kg", "--cargo", "80kg")
        loaded_flat = _plan(*base, "--payload", "400kg")
        # 4 * 80 + 80 = 400 kg flat payload -> identical energy and cost
        self.assertGreater(loaded_people["energy"]["amount"], solo["energy"]["amount"])
        self.assertAlmostEqual(loaded_people["energy"]["amount"], loaded_flat["energy"]["amount"], places=2)
        self.assertEqual(loaded_people["load"]["mode"], "people")
        self.assertEqual(loaded_flat["load"]["mode"], "flat")
        self.assertEqual(loaded_flat["load"]["payload_kg"], 400.0)
        # Load factor shows up in "What drives the cost"
        factor_ids = {row["id"] for row in loaded_people["factors"]["rows"]}
        self.assertIn("load", factor_ids)
        self.assertIn("jrc-in-use", {r["id"] for r in loaded_people["references"]})

    def test_stone_and_pounds_work_for_passengers_and_cargo(self):
        base = ["Boston, MA", "New York, NY", "--mpg", "30", "--price", "3.5", "--temp", "mild"]
        r_st = _plan(*base, "--passengers", "2", "--passenger-weight", "12st", "--cargo", "5st")
        r_lb = _plan(*base, "--passengers", "2", "--passenger-weight", "168lb", "--cargo", "70lb")
        self.assertAlmostEqual(r_st["energy"]["amount"], r_lb["energy"]["amount"], places=2)
        self.assertAlmostEqual(r_st["load"]["payload_kg"], r_lb["load"]["payload_kg"], places=1)

    def test_mutual_exclusivity_and_bicycle_validation(self):
        with self.assertRaises(ValueError) as ctx:
            cli.build_request(cli._parser().parse_args(
                ["estimate", "--distance", "50km", "--country", "DE", "--mpg", "30", "--passengers", "2", "--payload", "200kg"]
            ))
        self.assertEqual(getattr(ctx.exception, "about", {}).get("field"), "payload")

        with self.assertRaises(ValueError) as ctx2:
            cli.build_request(cli._parser().parse_args(
                ["estimate", "--distance", "30km", "--country", "DE", "--preset", "bicycle", "--passengers", "2"]
            ))
        self.assertEqual(getattr(ctx2.exception, "about", {}).get("field"), "passengers")

        # Bicycle cargo increases climbing / riding kcal
        light_bike = _plan("Boston, MA", "Hartford, CT", "--preset", "bicycle", "--temp", "mild",
                           web_fake=FakeWeb(height=lambda km, total: 300 * km / total))
        loaded_bike = _plan("Boston, MA", "Hartford, CT", "--preset", "bicycle", "--cargo", "25kg", "--temp", "mild",
                            web_fake=FakeWeb(height=lambda km, total: 300 * km / total))
        self.assertGreater(loaded_bike["energy"]["amount"], light_bike["energy"]["amount"])


class CommuteCostTest(unittest.TestCase):
    def test_schedule_and_weekend_bounds(self):
        self.assertEqual(commute.parse_schedule("5/week"), ("weekly", 5))
        self.assertEqual(commute.parse_schedule("20/month"), ("monthly", 20))
        self.assertEqual(commute.parse_schedule("240/year"), ("annual", 240))
        self.assertEqual(commute.weekend_bounds("weekly", 5), (0, 2))
        self.assertEqual(commute.weekend_bounds("weekly", 7), (2, 2))
        self.assertEqual(commute.weekend_bounds("monthly", 25), (3, 9))
        # Auto-minimum assigns 2 weekend trips for 7/week
        spec = commute.CommuteSpec(mode="weekly", trips=7)
        self.assertEqual((spec.effective_weekdays, spec.effective_weekends), (5, 2))
        # Explicitly requesting 0 weekends for 7/week fails with field="commute_weekends"
        with self.assertRaises(ValueError) as ctx:
            commute.CommuteSpec(mode="weekly", trips=7, weekends=0)
        self.assertEqual(getattr(ctx.exception, "about", {}).get("field"), "commute_weekends")

    def test_date_range_weekday_filter_and_exclusions(self):
        days = commute.parse_dates("2026-01-05..2026-01-18:mon,wed,fri", "2026-01-07")
        self.assertEqual([d.isoformat() for d in days], [
            "2026-01-05", "2026-01-09", "2026-01-12", "2026-01-14", "2026-01-16",
        ])

    def test_weekly_commute_seasonal_vs_non_seasonal_and_weekends(self):
        web_s = FakeWeb()
        r_seas = _plan(
            "Boston, MA", "Hartford, CT", "--mpg", "30", "--price", "3.5",
            "--commute", "6/week", "--commute-depart", "08:00", "--return-depart", "17:30",
            "--commute-weeks", "48", "--commute-seasonal", "on", web_fake=web_s,
        )
        cm = r_seas["commute"]
        self.assertIsNotNone(cm)
        self.assertEqual(cm["mode"], "weekly")
        self.assertEqual((cm["weekdays"], cm["weekends"]), (5, 1))
        self.assertEqual(cm["depart_time"], "08:00")
        self.assertEqual(cm["return_time"], "17:30")
        self.assertTrue(cm["seasonal_active"])
        self.assertEqual(len(cm["monthly"]), 12)
        self.assertAlmostEqual(cm["periods"]["annual"]["trips"], 6 * 48, places=1)
        self.assertIsNotNone(cm["per_trip"]["weekday_cost"])
        self.assertIsNotNone(cm["per_trip"]["weekend_cost"])
        self.assertIn("fill-up", cm["cadence"])

        # Seasonal off avoids ERA5 archive calls and uses single-day trip weather
        web_off = FakeWeb()
        r_off = _plan(
            "Boston, MA", "Hartford, CT", "--mpg", "30", "--price", "3.5",
            "--commute", "5/week", "--commute-seasonal", "off", "--temp", "mild", web_fake=web_off,
        )
        self.assertFalse(r_off["commute"]["seasonal_active"])
        self.assertFalse(any("archive-api.open-meteo.com" in u for u, _ in web_off.calls))

    def test_opt_in_summer_price_adjustment(self):
        base = ["Boston, MA", "Hartford, CT", "--mpg", "30", "--price", "3.5", "--commute", "240/year", "--temp", "mild", "--commute-seasonal", "off"]
        no_adj = _plan(*base)
        with_adj = _plan(*base, "--summer-price-adjust", "10")
        self.assertEqual(no_adj["commute"]["summer_price_adjust"], 0.0)
        self.assertGreater(with_adj["commute"]["periods"]["annual"]["cost"], no_adj["commute"]["periods"]["annual"]["cost"])
        self.assertEqual(with_adj["commute"]["summer_months"], "May-Sep")
        self.assertIn("eia-summer-gasoline", {r["id"] for r in with_adj["references"]})
        jul = next(m for m in with_adj["commute"]["monthly"] if m["month"] == 7)
        jan = next(m for m in with_adj["commute"]["monthly"] if m["month"] == 1)
        self.assertTrue(jul["summer_adjusted"])
        self.assertFalse(jan["summer_adjusted"])

    def test_specific_calendar_dates_and_ev_home_charging(self):
        # Short daily EV commute (25 km each way = 50 km/day) stays 100% on home charging
        r = _plan(
            "--distance", "25km", "--country", "US-MA", "--car", "2020 Tesla Model 3", "--price", "0.20", "--no-stations",
            "--commute-dates", "2026-12-16,2026-12-18,2026-12-19", "--commute-depart", "07:30", "--return-depart", "17:00",
        )
        cm = r["commute"]
        self.assertEqual(cm["mode"], "dates")
        self.assertEqual(cm["periods"]["dates"]["trips"], 3)
        self.assertEqual((cm["weekdays"], cm["weekends"]), (2, 1))
        self.assertIn("home charging", cm["cadence"])

        # Long cold EV round trip exceeds single-charge range and notes public fast charging
        r_long = _plan(
            "Boston, MA", "Hartford, CT", "--car", "2020 Tesla Model 3", "--price", "0.20", "--no-stations",
            "--commute-dates", "2026-12-16,2026-12-18", "--commute-depart", "07:30", "--return-depart", "17:00",
        )
        self.assertIn("public fast charging", r_long["commute"]["cadence"])

    def test_standalone_return_depart_controls_cold_start(self):
        # Short turnaround (arrives ~11:30, leaves 12:30 -> 1h gap < 4h) -> 1 cold start
        short_turn = _plan("Boston, MA", "New York, NY", "--mpg", "30", "--price", "3.5",
                           "--round-trip", "--depart", "2026-12-16 08:00", "--return-depart", "12:30", "--temp", "0C")
        # Full workday turnaround -> engine cools >= 4h (2 cold starts)
        workday = _plan("Boston, MA", "New York, NY", "--mpg", "30", "--price", "3.5",
                        "--round-trip", "--depart", "2026-12-16 08:00", "--return-depart", "19:30", "--temp", "0C")
        self.assertEqual(short_turn["conditions"]["cold_starts"], 1)
        self.assertEqual(workday["conditions"]["cold_starts"], 2)

    def test_http_api_commute_reuses_trip_id_without_rerouting(self):
        srv = web.make_server("127.0.0.1", 0)
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        port = srv.server_port
        try:
            wf = FakeWeb()
            with patch_web(wf):
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
                hdrs = {"Content-Type": "application/json", "Origin": f"http://127.0.0.1:{port}"}
                conn.request("POST", "/api/estimate", json.dumps({
                    "stops": ["Boston, MA", "Hartford, CT"], "mpg": 30, "price": 3.5, "temp": "mild",
                    "passengers": 3, "passenger_weight": "12st", "cargo": "25kg",
                }), hdrs)
                est = json.loads(conn.getresponse().read())
                route_calls_before = sum(1 for u, _ in wf.calls if u.endswith("/route"))
                self.assertIn("trip_id", est)
                self.assertEqual(est["load"]["passengers"], 3)

                conn.request("POST", "/api/commute", json.dumps({
                    "trip_id": est["trip_id"], "mode": "weekly", "trips": 5, "weekends": 1,
                    "depart_time": "08:00", "return_time": "17:30", "round_trip": True,
                    "seasonal": False, "summer_price_adjust": 8,
                }), hdrs)
                resp = conn.getresponse()
                body = json.loads(resp.read())
                conn.close()
                self.assertEqual(resp.status, 200)
                self.assertEqual(sum(1 for u, _ in wf.calls if u.endswith("/route")), route_calls_before)
                self.assertEqual(body["commute"]["weekends"], 1)
                self.assertEqual(body["commute"]["summer_price_adjust"], 8.0)
        finally:
            srv.shutdown()
            srv.server_close()

    def test_cli_output_trip_file_and_mcp_parity(self):
        # CLI text rendering prints Load and Commute sections cleanly
        out = io.StringIO()
        with patch_web(FakeWeb()), contextlib.redirect_stdout(out):
            rc = cli.main(["estimate", "Boston, MA", "Hartford, CT", "--mpg", "30", "--price", "3.5",
                           "--passengers", "2", "--cargo", "30kg", "--commute", "5/week", "--commute-seasonal", "off", "--temp", "mild"])
        self.assertEqual(rc, 0)
        text = out.getvalue()
        self.assertIn("load:", text)
        self.assertIn("Commute", text)

        # Trip file round-trip
        doc = files.read(
            'passengers = 3\npassenger_weight = "12st"\ncargo = "30kg"\ncommute = "5/week"\ncommute_weekends = 1\nsummer_price_adjust = 5\n'
            '[[stops]]\nplace = "Boston, MA"\n[[stops]]\nplace = "Hartford, CT"\n[[cars]]\nmpg = 30\n',
            "commute.toml",
        )
        self.assertEqual(doc["trip"]["passengers"], 3)
        self.assertEqual(doc["trip"]["commute"], "5/week")

        # MCP schema exposes load & commute fields
        by_name = {t["name"]: t for t in mcp.tools()}
        props = by_name["estimate_trip"]["inputSchema"]["properties"]
        for k in ("passengers", "passenger_weight", "cargo", "payload", "return_depart",
                  "commute", "commute_weekends", "commute_depart", "commute_dates", "commute_seasonal", "summer_price_adjust"):
            self.assertIn(k, props, k)

    def test_audit_regressions_load_and_commute(self):
        from datetime import date, timedelta
        from drivewell import api, economy, prices
        from drivewell.model import Leg
        from drivewell.routing.base import Segment

        # 1. Exact distance-weighted mid-leg refill midpoint (fill at km 99 of 100 km leg)
        seg = Segment(100.0, 90.0, 90.0, "motorway")
        leg = Leg(100.0, 10.0, 1.1, 90.0, seg, None)
        per_leg, start_kg, mean_kg, end_kg = vload.leg_fuel_profile([leg], 10.0, 50.0, [(99.0, 40.0)], "gasoline")
        # 0..99 km avg = 5.05 L; 99..100 km avg = 40.05 L -> weighted avg = 5.40 L * 0.745 = ~4.02 kg
        self.assertAlmostEqual(per_leg[0], 4.023, delta=0.05)
        self.assertAlmostEqual(mean_kg, 4.023, delta=0.05)

        # 2. EV commute with OwnPrice --charge-price (with currency and bare) does not crash
        with patch_web(FakeWeb()):
            r_ev_cp = trip.plan_trip(trip.TripRequest(
                distance_km=120.0, country="US", region="CA",
                economy=economy.manual(kwh100km=18.0), tank=30.0, price=0.25,
                charge_price=prices.OwnPrice(0.55, "USD", "kWh"),
                weather=False, hills=False,
                commute=commute.CommuteSpec(mode="weekly", trips=5, round_trip=True, seasonal=False),
            ))
        self.assertIn("commute", r_ev_cp)
        self.assertGreater(r_ev_cp["commute"]["per_trip"]["cost"], 0.0)

        # 3. --commute-seasonal off does NOT freeze traffic clock at base --depart
        with patch_web(FakeWeb()):
            req_cm = cli.build_request(cli._parser().parse_args([
                "estimate", "Boston, MA", "New York, NY", "--mpg", "30",
                "--depart", "2026-12-12 14:00", "--commute", "6/week",
                "--commute-depart", "08:00", "--commute-seasonal", "off", "--hills", "off",
            ]))
            r_cm = trip.plan_trip(req_cm)
        pt = r_cm["commute"]["per_trip"]
        self.assertIsNotNone(pt["weekday_cost"])
        self.assertIsNotNone(pt["weekend_cost"])
        self.assertGreater(pt["weekday_cost"], pt["weekend_cost"])

        # 4. Annual weekend validation message says "trips/year" (not "trips/annua")
        with self.assertRaises(ValueError) as ctx:
            commute.CommuteSpec(mode="annual", trips=270, weekends=0)
        self.assertIn("trips/year", str(ctx.exception))

        # 5. weeks_per_year=0 is rejected (not silently coerced to 52)
        with patch_web(FakeWeb()):
            base_r = api.estimate({"distance": "40km", "country": "US-CA", "mpg": 30, "price": "4", "temp": "mild", "hills": "off"})
            with self.assertRaises(ValueError):
                api.commute_cost({"trip_id": base_r["trip_id"], "mode": "weekly", "trips": 5, "weeks_per_year": 0, "seasonal": False})

        # 6. Compare mode propagates trip-level passengers & cargo to ALL cars (not just Car 1)
        with patch_web(FakeWeb()):
            cmp1 = api.compare({
                "distance": "100km", "country": "US-CA", "price": "4", "temp": "mild", "hills": "off",
                "passengers": 1, "cargo": "0kg",
                "cars": [{"mpg": 30}, {"mpg": 30}],
            })
            cmp4 = api.compare({
                "distance": "100km", "country": "US-CA", "price": "4", "temp": "mild", "hills": "off",
                "passengers": 4, "cargo": "80kg",
                "cars": [{"mpg": 30}, {"mpg": 30}],
            })
        self.assertEqual(cmp4["cars"][0]["cost"], cmp4["cars"][1]["cost"])
        self.assertGreater(cmp4["cars"][1]["cost"], cmp1["cars"][1]["cost"])


if __name__ == "__main__":
    unittest.main()
