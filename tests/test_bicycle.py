"""Tests for the human-powered Bicycle vehicle option across Drive Well's backend."""

from __future__ import annotations

import io
import json
import re
import unittest
from contextlib import redirect_stdout

from drivewell import api, cli, emissions, fuels, mcp, presets, prices, references, vehicles
from tests.fakes import FakeWeb, patch_web

CLI_FLAG_RE = re.compile(r"(?<!\w)--[a-z][a-z0-9-]+")


def _run_cli(*argv: str) -> str:
    buf = io.StringIO()
    with redirect_stdout(buf):
        code = cli.main(list(argv))
    if code != 0:
        raise AssertionError(f"CLI exited with {code} for {argv}")
    return buf.getvalue()


class BicycleDiscoveryTest(unittest.TestCase):
    def test_preset_exists_with_sensible_defaults(self):
        p = presets.get("bicycle")
        self.assertEqual(p.id, "bicycle")
        self.assertEqual(p.kind, "bicycle")
        self.assertEqual(p.fuel, "carbs")
        self.assertEqual(p.weight_kg, 85.0)
        self.assertEqual(p.tank_l, 1500.0)
        self.assertEqual(p.kcal_per_km, 22.0)
        self.assertEqual(p.cruise_kmh, 21.0)
        self.assertFalse(p.heavy)

    def test_vehicle_search_discovers_bicycle_without_polluting_cars(self):
        for query in ("bicycle", "bike", "cycling", "pedal", "road bike", "touring bike"):
            hits = vehicles.search(query)
            self.assertTrue(hits, f"expected bicycle hit for {query!r}")
            self.assertEqual(hits[0].get("preset"), "bicycle", query)
            self.assertEqual(hits[0].get("kind"), "bicycle", query)
            self.assertEqual(hits[0]["model"], "Bicycle")

        for non_bike in ("2020 civic", "qqq", "2020", "", "camry"):
            hits = vehicles.search(non_bike)
            self.assertFalse(any(h.get("preset") == "bicycle" for h in hits), non_bike)

    def test_request_resolves_preset_and_car_aliases(self):
        with patch_web(FakeWeb()):
            for body in (
                {"distance": "20mi", "country": "US", "preset": "bicycle"},
                {"distance": "20mi", "country": "US", "car": "bicycle"},
                {"distance": "20mi", "country": "US", "car": "road bike"},
                {"distance": "20mi", "country": "US", "car": "cycling"},
                {"distance": "20mi", "country": "US", "vehicle_id": "bicycle"},
            ):
                req = api.request(body)
                self.assertEqual(req.economy.kind, "bicycle", body)
                self.assertEqual(req.economy.fuel, "carbs", body)


class BicyclePhysicsAndSnacksTest(unittest.TestCase):
    def test_flat_20_mile_ride_pace_and_snacks(self):
        with patch_web(FakeWeb()):
            res = api.estimate({"distance": "20mi", "country": "US", "units": "us", "preset": "bicycle", "temp": "mild"})
        self.assertEqual(res["vehicle_kind"], "bicycle")
        self.assertEqual(res["energy"]["unit"], "kcal")
        # 20 mi = 32.19 km at 21 km/h -> ~1.53 h (~92 min), definitely not 22 min at highway speed
        self.assertGreater(res["duration_s"], 4500)
        self.assertLess(res["duration_s"], 6500)
        # 32.19 km * 22 kcal/km = ~708 kcal
        self.assertGreater(res["energy"]["amount"], 650)
        self.assertLess(res["energy"]["amount"], 780)
        bike = res["bike"]
        self.assertIsInstance(bike, dict)
        self.assertEqual(bike["kcal"], round(res["energy"]["amount"]))
        z2_carb_frac = ((0.85 - 0.707) / (1.0 - 0.707)) * 5.047 / (3.941 + 1.106 * 0.85)
        self.assertAlmostEqual(bike["carbs_g"], round((res["energy"]["amount"] * z2_carb_frac) / 4.03), delta=1)
        self.assertAlmostEqual(bike["bananas"], round(bike["kcal"] / 105.0, 1), places=1)
        self.assertAlmostEqual(bike["gels"], round(bike["kcal"] / 100.0, 1), places=1)
        self.assertAlmostEqual(bike["burritos"], round(bike["kcal"] / 650.0, 1), places=1)
        self.assertAlmostEqual(bike["croissants"], round(bike["kcal"] / 270.0, 1), places=1)
        self.assertIn("bananas", bike["quip"])
        self.assertIn("Zero tailpipe CO₂", bike["quip"])
        self.assertNotIn("smugness", bike["quip"].lower())
        self.assertNotIn("pure leg power", bike["quip"].lower())
        # Enriched Planner bicycle fueling, hydration, VAM (None on flat), and CO2 saved vs gas car
        self.assertIsNone(bike["vam_m_per_h"])
        self.assertGreaterEqual(bike["hydration_l"], 0.4)
        self.assertAlmostEqual(bike["bottles_750ml"], round(bike["hydration_l"] / 0.75, 1), places=1)
        self.assertGreater(bike["total_sodium_mg"], 200)
        self.assertGreater(bike["carbs_g_per_hr"], 50)
        self.assertIn(bike["gut_mix"], ("Water only (short ride)", "Single-source carbs (up to 60 g/h)", "Dual-source glucose:fructose (60-90 g/h)"))
        self.assertGreater(bike["co2_saved_vs_car_kg"], 4.5)
        # Zero tailpipe CO2, positive dietary CO2e (~16 g/km = ~26 g/mi)
        self.assertEqual(res["emissions"]["exhaust_kg"], 0.0)
        self.assertGreater(res["emissions"]["total_kg"], 0.4)
        self.assertLess(res["emissions"]["total_kg"], 0.7)
        ref_ids = {r["id"] for r in res["references"]}
        self.assertTrue({
            "cycling-physics", "bicycle-performance", "ecf-cycling-co2", "poore-nemecek-2018",
            "brand-2021-cycling", "usda-fooddata", "jeukendrup-2014", "sawka-2007", "baker-2017",
        }.issubset(ref_ids))
        self.assertNotIn("desnz-2026", ref_ids)

    def test_hilly_route_burns_significantly_more_kcal_and_takes_longer(self):
        # Real 6% climbs and 6% descents (10 km up +600 m, 10 km down -600 m repeating): uphill burns full
        # m*g*dh/eta while steep descents coast with 0% regenerative braking.
        def steep_hills(km, total):
            phase = km % 20.0
            return 50.0 + (phase * 60.0 if phase <= 10.0 else (20.0 - phase) * 60.0)

        flat_web = FakeWeb(height=lambda km, total: 50.0)
        hilly_web = FakeWeb(height=steep_hills)
        body = {"stops": ["Boston, MA", "New York, NY"], "preset": "bicycle", "temp": "mild"}
        with patch_web(flat_web):
            flat = api.estimate(body)
        with patch_web(hilly_web):
            hilly = api.estimate(body)
        self.assertGreater(hilly["bike"]["kcal"], flat["bike"]["kcal"] + 4000)
        self.assertGreater(hilly["bike"]["climbing_kcal"], 4000)
        self.assertGreater(hilly["duration_s"], flat["duration_s"] * 1.2)
        self.assertIsNone(flat["bike"]["vam_m_per_h"])
        self.assertIsNotNone(hilly["bike"]["vam_m_per_h"])
        self.assertGreater(hilly["bike"]["vam_m_per_h"], 300)
        self.assertGreater(hilly["bike"]["hydration_l"], flat["bike"]["hydration_l"])
        self.assertGreater(hilly["bike"]["total_sodium_mg"], flat["bike"]["total_sodium_mg"])
        self.assertGreater(hilly["bike"]["co2_saved_vs_car_kg"], 40.0)
        # Zero gas-station / Overpass calls for bicycles
        self.assertIsNone(hilly["stations"])
        self.assertFalse(any("overpass" in url or "nextgis" in url for url, _ in hilly_web.calls))
        # Century-ride (> 150 km) and OSM road-routing notes present
        joined = " ".join(str(n) for n in hilly["notes"])
        self.assertIn("century-ride", joined.lower())
        self.assertIn("OpenStreetMap road routing", joined)

    def test_vehicle_weight_and_wind_affect_carb_burn(self):
        # Boston -> New York runs roughly SW (~235 deg). Wind from SW (235 deg) is a strong headwind; from NE (55 deg) is a tailwind.
        headwind_web = FakeWeb(height=lambda km, total: 50.0, wind=(9.0, 235.0))
        tailwind_web = FakeWeb(height=lambda km, total: 50.0, wind=(9.0, 55.0))
        base = {"stops": ["Boston, MA", "New York, NY"], "preset": "bicycle", "depart": "2026-12-14 08:00"}
        with patch_web(headwind_web):
            head = api.estimate(base)
        with patch_web(tailwind_web):
            tail = api.estimate(base)
        self.assertGreater(head["bike"]["kcal"], tail["bike"]["kcal"] + 500)
        self.assertGreater(head["bike"]["wind_kcal"], 0)
        self.assertLess(tail["bike"]["wind_kcal"], 0)

        def steep_hills(km, total):
            phase = km % 20.0
            return 50.0 + (phase * 60.0 if phase <= 10.0 else (20.0 - phase) * 60.0)

        hilly_web = FakeWeb(height=steep_hills)
        with patch_web(hilly_web):
            light = api.estimate({"stops": ["Boston, MA", "New York, NY"], "preset": "bicycle", "temp": "mild", "vehicle_weight": "75kg"})
            heavy = api.estimate({"stops": ["Boston, MA", "New York, NY"], "preset": "bicycle", "temp": "mild", "vehicle_weight": "115kg"})
        self.assertGreater(heavy["bike"]["kcal"], light["bike"]["kcal"] + 1500)

    def test_custom_carb_price_and_currency_conversion(self):
        with patch_web(FakeWeb()):
            default_usd = api.estimate({"distance": "100km", "country": "US", "units": "metric", "currency": "USD", "preset": "bicycle", "temp": "mild"})
            croissant_usd = api.estimate({"distance": "100km", "country": "US", "units": "metric", "currency": "USD", "preset": "bicycle", "temp": "mild", "price": "1.35"})
            explicit_kcal = api.estimate({"distance": "100km", "country": "US", "units": "metric", "currency": "USD", "preset": "bicycle", "temp": "mild", "price": "0.01 USD/kcal"})
            default_eur = api.estimate({"distance": "100km", "country": "DE", "units": "metric", "currency": "EUR", "preset": "bicycle", "temp": "mild"})
        # 100 km * 22 kcal/km = 2200 kcal
        self.assertAlmostEqual(default_usd["total_cost"], 22.0 * prices.CARB_USD_PER_100KCAL, places=2)
        self.assertAlmostEqual(croissant_usd["total_cost"], 22.0 * 1.35, places=2)
        self.assertAlmostEqual(explicit_kcal["total_cost"], 2200.0 * 0.01, places=2)
        self.assertEqual(default_eur["cost"]["currency"], "EUR")
        self.assertGreater(default_eur["total_cost"], 0)
        self.assertNotAlmostEqual(default_eur["total_cost"], default_usd["total_cost"], places=1)


class BicycleComparePageAndIntegrationsTest(unittest.TestCase):
    def test_compare_car_vs_bicycle(self):
        with patch_web(FakeWeb()):
            cmp = api.compare({
                "distance": "50mi",
                "country": "US",
                "units": "us",
                "temp": "mild",
                "price_for": ["US=3.80 USD/gal"],
                "cars": [
                    {"car": "2020 Honda Civic 4Dr", "id": "42153"},
                    {"preset": "bicycle"},
                ],
            })
        self.assertEqual(len(cmp["cars"]), 2)
        civic, bike_row = cmp["cars"]
        self.assertIsNone(civic["error"])
        self.assertIsNone(bike_row["error"])
        self.assertEqual(bike_row["vehicle_kind"], "bicycle")
        self.assertIsInstance(bike_row["bike"], dict)
        self.assertEqual(bike_row["exhaust_kg"], 0.0)
        self.assertEqual(cmp["lowest_co2"], 1)
        self.assertLess(bike_row["co2_kg"], civic["co2_kg"] / 5)
        self.assertGreater(bike_row["driving_s"], civic["driving_s"] * 2)

    def test_for_page_links_exports_and_mcp(self):
        with patch_web(FakeWeb()):
            raw = api.estimate({"stops": ["Boston, MA", "New York, NY"], "preset": "bicycle", "depart": "2026-12-14 08:00"})
            page = api.for_page(raw)
        self.assertEqual(page["vehicle_kind"], "bicycle")
        self.assertIsInstance(page["bike"], dict)
        # Clean page notes: no CLI flags leaked
        for note in page["notes"]:
            self.assertIsNone(CLI_FLAG_RE.search(note), note)
        for item in page["attention"]:
            self.assertIsNone(CLI_FLAG_RE.search(item["text"]), item["text"])
        # Cycling navigation deep links
        self.assertIn("travelmode=bicycling", page["links"]["google_maps"]["url"])
        self.assertIn("mode=cycling", page["links"]["apple_maps"]["url"])
        # All export formats succeed cleanly
        gpx = api.export_result(page, "gpx")["text"]
        kml = api.export_result(page, "kml")["text"]
        ics = api.export_result(page, "ics", depart="2026-12-14 08:00")["text"]
        summary = api.export_result(page, "summary")["text"]
        self.assertIn("<gpx", gpx)
        self.assertIn("<kml", kml)
        self.assertIn("SUMMARY:Ride:", ics)
        self.assertIn("cycling", summary)
        self.assertIn("**Snacks:**", summary)
        # MCP support
        with patch_web(FakeWeb()):
            mcp_presets = mcp.call("list_presets", {}, lambda _: None)
            self.assertTrue(any(p["id"] == "bicycle" and p["kind"] == "bicycle" for p in mcp_presets["presets"]))
            mcp_est = mcp.call("estimate_trip", {"distance": "25km", "country": "FR", "preset": "bicycle", "temp": "mild"}, lambda _: None)
            self.assertEqual(mcp_est["vehicle_kind"], "bicycle")
            self.assertEqual(mcp_est["energy"]["unit"], "kcal")

    def test_cli_preset_car_and_compare_outputs(self):
        with patch_web(FakeWeb()):
            out_preset = _run_cli("estimate", "--distance", "20mi", "--country", "US", "--preset", "bicycle", "--temp", "mild")
            out_car = _run_cli("estimate", "--distance", "20mi", "--country", "US", "--car", "bicycle", "--temp", "mild", "--json")
            out_cmp = _run_cli("compare", "--distance", "30mi", "--country", "US", "--car", "mpg=30", "--car", "preset=bicycle", "--temp", "mild")
            out_presets = _run_cli("presets")
        self.assertIn("Snacks", out_preset)
        self.assertIn("bananas", out_preset)
        self.assertIn("0 g tailpipe", out_preset)
        self.assertIn("Glycogen", out_preset)
        parsed = json.loads(out_car)
        self.assertEqual(parsed["vehicle_kind"], "bicycle")
        self.assertEqual(parsed["bike"]["kcal"], parsed["energy"]["amount"])
        self.assertIn("kcal", out_cmp)
        self.assertIn("bicycle", out_presets)

    def test_bicycle_pays_zero_road_tolls_vignettes_and_ruc_but_ferry_fares_apply(self):
        # 1. Countries with automatic road charges (NZ RUC) or highway vignettes (AT, CH): 0 road_charges for bicycles
        with patch_web(FakeWeb()):
            for cc, cur in (("NZ", "NZD"), ("AT", "EUR"), ("CH", "USD")):
                res = api.estimate({"distance": "100km", "country": cc, "currency": cur, "units": "metric", "preset": "bicycle", "temp": "mild"})
                self.assertEqual(res["road_charges"], [], cc)
                self.assertFalse(res["tolls"], cc)
                self.assertEqual(res["extras"], [], cc)
                self.assertAlmostEqual(res["total_cost"], res["cost"]["estimate"], places=2, msg=cc)

            # 2. Explicit tolls passed on a bicycle trip are ignored ($0 tolls)
            plain = api.estimate({"distance": "50km", "country": "US", "units": "metric", "preset": "bicycle", "temp": "mild"})
            with_tolls = api.estimate({"distance": "50km", "country": "US", "units": "metric", "preset": "bicycle", "temp": "mild", "tolls": 25.0})
            self.assertEqual(with_tolls["extras"], [])
            self.assertEqual(with_tolls["road_charges"], [])
            self.assertAlmostEqual(with_tolls["total_cost"], plain["total_cost"], places=2)
            self.assertTrue(any("toll" in str(n).lower() and "bicycle" in str(n).lower() for n in with_tolls["notes"]))

            # 3. Comparing car vs bicycle with tolls: car pays tolls, bicycle pays $0 tolls
            cmp = api.compare({
                "distance": "50mi",
                "country": "US",
                "units": "us",
                "temp": "mild",
                "tolls": 20.0,
                "price_for": ["US=3.80 USD/gal"],
                "cars": [{"mpg": 30}, {"preset": "bicycle"}],
            })
            car_row, bike_row = cmp["cars"]
            self.assertAlmostEqual(car_row["cost"] - car_row["energy_cost"], 20.0, places=2)
            self.assertAlmostEqual(bike_row["cost"], bike_row["energy_cost"], places=2)

        # 4. Routed trip with a tolled highway & ferry: tolls ignored for bicycle, ferry fare still included
        class TolledFerryWeb(FakeWeb):
            def __init__(self):
                super().__init__()
                self._ferry_done = False

            def post_json(self, url: str, payload, **kw):
                out = super().post_json(url, payload, **kw)
                if url.endswith("/route"):
                    for leg in out["trip"]["legs"]:
                        leg["summary"]["has_toll"] = True
                elif url.endswith("/trace_attributes") and out.get("edges") and not self._ferry_done:
                    self._ferry_done = True
                    out["edges"][0]["use"] = "ferry"
                return out

        with patch_web(TolledFerryWeb()):
            bike_ferry = api.estimate({
                "stops": ["Boston, MA", "New York, NY"],
                "preset": "bicycle",
                "temp": "mild",
                "ferry_fare": 12.50,
            })
            self.assertFalse(bike_ferry["tolls"])
            self.assertEqual(bike_ferry["road_charges"], [])
            self.assertEqual([e["name"] for e in bike_ferry["extras"]], ["ferry fare"])
            self.assertAlmostEqual(bike_ferry["extras"][0]["amount"], 12.50, places=2)
            self.assertAlmostEqual(bike_ferry["total_cost"], round(bike_ferry["cost"]["estimate"] + 12.50, 2), places=2)
            page = api.for_page(bike_ferry)
            self.assertFalse(any(a.get("field") == "tolls" for a in page["attention"]))

    def test_bicycle_references_are_all_verified(self):
        for ref_id in (
            "cycling-physics", "bicycle-performance", "ecf-cycling-co2", "poore-nemecek-2018",
            "brand-2021-cycling", "usda-fooddata", "jeukendrup-2014", "sawka-2007", "baker-2017",
            "bassett-1999", "kelly-2014-heat",
        ):
            ref = references.get(ref_id)
            self.assertTrue(ref.url, ref_id)
            self.assertTrue(ref.verified, ref_id)
        self.assertEqual(emissions.fuel_factors("carbs"), (0.0, emissions.CARB_CO2E_KG_PER_KCAL))
        self.assertEqual(fuels.requirement("carbs").kind, "carbs")

    def test_downhill_coasting_burns_only_bmr_and_planner_agrees_with_explore_carbs(self):
        from drivewell import model, resistance, trip
        from drivewell.routing.base import Segment

        # 25 km coasting descent at -5% grade should burn only resting BMR (~1.2 kcal/min, ~3 kcal/km), NOT 9.7 kcal/km
        bike_econ = model.Economy("bicycle", 2200.0, 2200.0, 2200.0, "carbs", vehicle_class="bicycle", weight_kg=85.0, tank=1500.0)
        seg = Segment(25.0, 21.0, 21.0, "primary")
        n = 100
        kms = [25.0 * i / n for i in range(n + 1)]
        grades = [-0.05] * n
        heights = [1250.0 - 12.5 * i for i in range(n + 1)]
        path = resistance.Path(kms, grades, heights, [0.0] * (n + 1))
        run = model.run([seg], bike_econ, model.Conditions(temp_model=False, path=path))
        kcal_per_km = run.fuel / 25.0
        self.assertGreater(kcal_per_km, 1.5)
        self.assertLess(kcal_per_km, 4.0)  # pure BMR ~2.98 kcal/km, far below old 9.7 kcal/km bug

        # Flat 60 km touring ride (> 2.5 h) uses Z2 carb oxidation (~50.5% kcal / 4.03) and does not falsely trigger dual-source
        with patch_web(FakeWeb()):
            ride = api.estimate({"distance": "60km", "country": "US", "units": "metric", "preset": "bicycle", "temp": "mild"})
        self.assertEqual(ride["bike"]["gut_mix"], "Single-source carbs (up to 60 g/h)")
        self.assertLess(ride["bike"]["carbs_g_per_hr"], 70)
        # CO2 saved vs gas car uses DESNZ WTW gasoline factor (2.96036 kg/L)
        expected_car_co2 = 60.0 * 0.08 * emissions.fuel_factors("gasoline")[1]
        self.assertAlmostEqual(
            ride["bike"]["co2_saved_vs_car_kg"],
            round(expected_car_co2 - ride["emissions"]["total_kg"], 2),
            places=1,
        )

        # Distance-weighted mean_temp_c in _bike_summary: 1 km @ 0 C + 100 km @ 35 C matches ~35 C hydration
        hot_legs = [
            model.Leg(1.0, 22.0, 1.0 / 21.0, 21.0, Segment(1.0, 21.0, 21.0, "primary"), temp_c=0.0),
            model.Leg(100.0, 2200.0, 100.0 / 21.0, 21.0, Segment(100.0, 21.0, 21.0, "primary"), temp_c=35.0),
        ]
        all_hot_legs = [
            model.Leg(101.0, 2222.0, 101.0 / 21.0, 21.0, Segment(101.0, 21.0, 21.0, "primary"), temp_c=35.0),
        ]
        disp = trip.Display(us=False, electric=False, bicycle=True)
        plan = trip.refuel.TankPlan([], 1000.0, False, [])
        s_mixed = trip._bike_summary(model.Run(legs=hot_legs), 1500.0, [], plan, disp, {}, {})
        s_hot = trip._bike_summary(model.Run(legs=all_hot_legs), 1500.0, [], plan, disp, {}, {})
        self.assertAlmostEqual(s_mixed["hydration_l"], s_hot["hydration_l"], delta=0.1)
        self.assertAlmostEqual(s_mixed["total_sodium_mg"], s_hot["total_sodium_mg"], delta=40)


if __name__ == "__main__":
    unittest.main()
