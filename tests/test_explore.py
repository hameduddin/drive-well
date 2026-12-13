"""Tests for Drive Well Explore ('Drive Well Lab'): all 7 offline labs, LRU Basis cache, CLI formatting, and validation."""

from __future__ import annotations

import json
import math
import time
import unittest
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from unittest import mock

from drivewell import (
    api,
    charging,
    emissions,
    explore,
    http,
    references,
    temperature,
    trip,
)
from tests.fakes import FakeWeb, patch_web


@contextmanager
def block_network():
    """Ensure zero HTTP requests can occur during any Explore call."""
    boom = AssertionError("Explore must never make external network calls")
    with (
        mock.patch.object(urllib.request, "urlopen", side_effect=boom),
        mock.patch.object(http, "get_json", side_effect=boom),
        mock.patch.object(http, "post_json", side_effect=boom),
    ):
        yield


def _build_basis(body: dict) -> tuple[object, dict]:
    with patch_web(FakeWeb()):
        req = api.request(body)
        _result, _, basis = trip._plan(req, {"places": None, "route": None}, ())
    return basis, {"stops": body.get("stops", [])}


class SpeedLabTest(unittest.TestCase):
    def test_us_and_metric_sweeps(self):
        with block_network():
            us = explore.run("speed", {"speed": 75, "distance": 200, "vehicle": "gas", "price": 3.5, "units": "us"})
            eu = explore.run("speed", {"speed": 130, "distance": 300, "vehicle": "gas", "price": 1.7, "units": "metric"})

        self.assertEqual(us["lab"], "speed")
        self.assertEqual([p["speed"] for p in us["points"]], [45, 50, 55, 60, 65, 70, 75, 80, 85])
        self.assertEqual([p["speed"] for p in eu["points"]], [70, 80, 90, 100, 110, 120, 130, 140])
        self.assertEqual(us["baseline_speed"], 60.0)
        self.assertEqual(eu["baseline_speed"], 100.0)

        # Cost and CO2 rise with speed; driving time falls with speed
        costs = [p["cost"] for p in us["points"]]
        times = [p["minutes"] for p in us["points"]]
        co2s = [p["co2_kg"] for p in us["points"]]
        self.assertEqual(costs, sorted(costs))
        self.assertEqual(co2s, sorted(co2s))
        self.assertEqual(times, sorted(times, reverse=True))
        self.assertGreater(us["deltas"]["minutes_saved"], 0)
        self.assertGreater(us["deltas"]["cost"], 0)
        self.assertIsNotNone(us["deltas"]["baseline_cost_per_min_saved"])
        self.assertGreater(us["deltas"]["baseline_cost_per_min_saved"], 0)
        self.assertGreater(eu["deltas"]["marginal_cost_per_min_saved"], 0)

    def test_slower_than_baseline_saves_money(self):
        with block_network():
            slow = explore.run("speed", {"speed": 50, "distance": 200, "vehicle": "gas", "units": "us"})
        self.assertLess(slow["deltas"]["cost"], 0)
        self.assertLess(slow["deltas"]["minutes_saved"], 0)
        self.assertIsNone(slow["deltas"]["baseline_cost_per_min_saved"])

    def test_all_vehicle_presets(self):
        with block_network():
            results = {v: explore.run("speed", {"vehicle": v, "speed": 70, "units": "us"}) for v in ("gas", "hybrid", "ev", "truck")}
        self.assertEqual(results["ev"]["selected"]["exhaust_co2_kg"], 0.0)
        self.assertGreater(results["ev"]["selected"]["co2_kg"], 0.0)
        self.assertLess(results["hybrid"]["selected"]["cost"], results["gas"]["selected"]["cost"])
        # Heavy truck uses the truck-speed-rule reference and has flat economy 45..55 mph
        truck_refs = {r["id"] for r in results["truck"]["references"]}
        self.assertIn("truck-speed-rule", truck_refs)
        pts = {p["speed"]: p["economy"] for p in results["truck"]["points"]}
        self.assertAlmostEqual(pts[45], pts[55], places=1)
        self.assertLess(pts[75], pts[55])

    def test_metric_default_speed(self):
        with block_network():
            res = explore.run("speed", {})
        self.assertEqual(res["units"], "metric")
        self.assertEqual(res["params"]["speed_unit"], "km/h")
        self.assertEqual(res["params"]["distance_unit"], "km")
        self.assertEqual(res["baseline_speed"], 100.0)


class TempLabTest(unittest.TestCase):
    def test_short_cold_errands_vs_single_trip(self):
        with block_network():
            cold = explore.run("temp", {"temp": 20, "trip_distance": 3, "trips": 5, "units": "us"})
            metric = explore.run("temp", {"temp_c": -10, "trip_distance": 5, "trips": 5, "units": "metric"})

        self.assertEqual(cold["lab"], "temp")
        self.assertEqual(len(cold["points"]), 12)
        self.assertEqual(len(metric["points"]), 12)

        # At 20 F (-6.7 C), 5x3 mi errands burn more gas than 1x15 mi due to repeated cold starts
        err = cold["errands_comparison"]
        self.assertGreater(err["gas_extra_pct"], 10.0)
        self.assertGreater(cold["selected"]["gas_pct"], 15.0)
        self.assertGreater(cold["selected"]["hybrid_pct"], 15.0)
        self.assertGreater(cold["selected"]["ev_pct"], 40.0)

        # EV battery_share matches temperature.battery_share exactly
        expected_share = round(temperature.battery_share(cold["params"]["temp_c"]) * 100.0, 1)
        self.assertEqual(cold["selected"]["ev_battery_share_pct"], expected_share)
        self.assertLess(cold["selected"]["ev_effective_range_pct"], 70.0)

    def test_mild_temperature_near_neutral(self):
        with block_network():
            mild = explore.run("temp", {"temp": 75, "trip_distance": 20, "trips": 1, "units": "us"})
        self.assertAlmostEqual(mild["selected"]["ev_pct"], 0.0, places=1)
        self.assertAlmostEqual(mild["selected"]["ev_battery_share_pct"], 100.0, places=1)
        self.assertAlmostEqual(mild["selected"]["ev_effective_range_pct"], 100.0, places=1)


class ChargingLabTest(unittest.TestCase):
    def test_curve_window_and_strategy_comparison(self):
        with block_network():
            res = explore.run(
                "charging",
                {"start_pct": 10, "target_pct": 80, "car_kw": 200, "charger_kw": 150, "battery_kwh": 80, "units": "us"},
            )
            eu = explore.run(
                "charging",
                {"start_pct": 20, "target_pct": 90, "car_kw": 150, "charger_kw": 350, "battery_kwh": 75, "units": "metric"},
            )

        self.assertEqual(len(res["points"]), 21)  # 0..100 step 5
        self.assertEqual(res["points"][0]["soc_pct"], 0)
        self.assertEqual(res["points"][-1]["soc_pct"], 100)

        # Verify actual_kw is capped by min(charger_kw, car_kw * share_at)
        for pt in res["points"]:
            expected_car = 200.0 * charging.share_at(pt["soc_pct"] / 100.0)
            self.assertAlmostEqual(pt["actual_kw"], min(150.0, expected_car), places=1)
            self.assertEqual(pt["in_window"], 10 <= pt["soc_pct"] <= 80)

        # Window plug minutes match charging.minutes() directly, plus STOP_MINUTES
        expected_plug = charging.minutes(8.0, 64.0, 80.0, 200.0, 150.0)
        self.assertAlmostEqual(res["window"]["plug_minutes"], expected_plug, places=1)
        self.assertAlmostEqual(res["window"]["total_minutes"], expected_plug + charging.STOP_MINUTES, places=1)
        self.assertAlmostEqual(res["window"]["kwh_added"], 56.0, places=1)

        # 2x(10->80%) adds more kWh and is faster per 100 mi than 1x(10->100%)
        cmp_ = res["comparison"]
        self.assertEqual(cmp_["two_to_80"]["stop_overhead_minutes"], 2 * charging.STOP_MINUTES)
        self.assertEqual(cmp_["one_to_100"]["stop_overhead_minutes"], charging.STOP_MINUTES)
        self.assertGreater(cmp_["two_to_80"]["kwh_added"], cmp_["one_to_100"]["kwh_added"])
        self.assertLess(cmp_["two_to_80"]["minutes_per_100"], cmp_["one_to_100"]["minutes_per_100"])
        self.assertEqual(eu["window"]["minutes_per_100_unit"], "min/100 km")


class TowingLabTest(unittest.TestCase):
    def test_zero_conditions_give_zero_penalties(self):
        with block_network():
            flat = explore.run("towing", {"grade_pct": 0, "trailer": "none", "headwind": 0, "rain": False, "speed": 105})
        self.assertEqual(flat["units"], "metric")
        for vkey in ("gas", "hybrid", "ev"):
            v = flat["vehicles"][vkey]
            self.assertEqual(v["total_pct"], 0.0)
            for cause in ("hills", "wind", "rain", "towing"):
                self.assertEqual(v["breakdown"][cause]["pct"], 0.0)

    def test_hills_rain_wind_and_trailers(self):
        with block_network():
            camper = explore.run(
                "towing",
                {"grade_pct": 6, "trailer": "camper", "trailer_weight": 5000, "headwind": 20, "rain": True, "speed": 70, "units": "us"},
            )
            utility = explore.run(
                "towing",
                {"grade_pct": 6, "trailer": "utility", "trailer_weight": 1500, "headwind": 20, "rain": True, "speed": 70, "units": "us"},
            )
            metric = explore.run(
                "towing",
                {"grade_pct": 5, "trailer": "enclosed", "headwind": 25, "rain": True, "speed": 110, "units": "metric"},
            )

        self.assertEqual(camper["vehicles"]["gas"]["regen_pct"], 0)
        self.assertEqual(camper["vehicles"]["hybrid"]["regen_pct"], 65)
        self.assertEqual(camper["vehicles"]["ev"]["regen_pct"], 65)

        for vkey in ("gas", "hybrid", "ev"):
            b = camper["vehicles"][vkey]["breakdown"]
            self.assertGreater(b["hills"]["pct"], 0)
            self.assertGreater(b["wind"]["pct"], 0)
            self.assertGreater(b["rain"]["pct"], 0)
            self.assertGreater(b["towing"]["pct"], 0)
            # Breakdown sums cleanly to total_pct
            summed = sum(b[c]["pct"] for c in ("hills", "wind", "rain", "towing"))
            self.assertAlmostEqual(summed, camper["vehicles"][vkey]["total_pct"], delta=0.3)

        # Camper adds more towing drag than utility trailer
        self.assertGreater(
            camper["vehicles"]["gas"]["breakdown"]["towing"]["pct"],
            utility["vehicles"]["gas"]["breakdown"]["towing"]["pct"],
        )
        # On 6% hills with camper, EV hill cost is lower than Gas hill cost thanks to regen
        self.assertLess(
            camper["vehicles"]["ev"]["breakdown"]["hills"]["cost"],
            camper["vehicles"]["gas"]["breakdown"]["hills"]["cost"],
        )
        self.assertEqual(metric["params"]["speed_unit"], "km/h")
        self.assertEqual(metric["params"]["trailer_weight_unit"], "kg")


class GridLabTest(unittest.TestCase):
    def test_crossover_math_and_presets(self):
        with block_network():
            us = explore.run("grid", {"country": "US-CA", "gas_mpg": 30, "hybrid_mpg": 50, "ev_kwh_per_100mi": 30, "units": "us"})
            eu = explore.run(
                "grid",
                {"country": "US-CA", "gas_mpg": 30, "hybrid_mpg": 50, "ev_kwh_per_100mi": 30, "units": "metric"},
            )

        # Crossover g/kWh is invariant to US vs metric units
        self.assertAlmostEqual(
            us["crossovers"]["beats_hybrid_below_g_per_kwh"],
            eu["crossovers"]["beats_hybrid_below_g_per_kwh"],
            places=1,
        )
        self.assertAlmostEqual(
            us["crossovers"]["beats_gas_below_g_per_kwh"],
            eu["crossovers"]["beats_gas_below_g_per_kwh"],
            places=1,
        )

        # At exact crossover grid intensity, EV g/mi equals Hybrid g/mi (and Gas g/mi)
        cx_hyb = us["crossovers"]["beats_hybrid_below_g_per_kwh"]
        with block_network():
            at_cx = explore.run(
                "grid", {"grid_g_per_kwh": cx_hyb, "gas_mpg": 30, "hybrid_mpg": 50, "ev_kwh_per_100mi": 30, "units": "us"}
            )
        self.assertAlmostEqual(at_cx["selected"]["ev_g_per_dist"], at_cx["selected"]["hybrid_g_per_dist"], delta=0.5)

        # All 8 presets (including Canada) are present and match emissions.grid()
        by_code = {p["code"]: p for p in us["presets"]}
        for code in ("NO", "FR", "CA", "US-CA", "US", "DE", "PL", "AU"):
            self.assertIn(code, by_code)
            cc, reg = code.split("-") if "-" in code else (code, None)
            self.assertAlmostEqual(by_code[code]["g_per_kwh"], emissions.grid(cc, reg).g_per_kwh, places=1)
        self.assertTrue(by_code["NO"]["beats_hybrid"])
        self.assertTrue(by_code["FR"]["beats_hybrid"])
        self.assertTrue(by_code["CA"]["beats_hybrid"])

    def test_heavy_ev_flips_on_dirty_grid(self):
        with block_network():
            heavy_ev = explore.run("grid", {"country": "PL", "hybrid_mpg": 55, "ev_kwh_per_100mi": 45})
        self.assertFalse(heavy_ev["selected"]["ev_beats_hybrid"])
        self.assertLess(heavy_ev["crossovers"]["beats_hybrid_below_g_per_kwh"], heavy_ev["selected"]["grid_g_per_kwh"])


class CyclingLabTest(unittest.TestCase):
    def test_metric_default_and_climb_sweep(self):
        with block_network():
            res = explore.run("cycling", {})

        self.assertEqual(res["lab"], "cycling")
        self.assertEqual(res["units"], "metric")
        self.assertEqual(res["currency"], "EUR")
        p = res["params"]
        self.assertEqual(p["distance_km"], 50.0)
        self.assertEqual(p["climb_m"], 500.0)
        self.assertEqual(p["wind_kmh"], 0.0)
        self.assertEqual(p["rider_weight_kg"], 75.0)
        self.assertEqual(p["bike_weight_kg"], 9.5)
        self.assertEqual(p["total_weight_kg"], 84.5)
        self.assertEqual(p["weight_kg"], 84.5)
        self.assertEqual(p["bike_aero"], "road")
        self.assertEqual(p["position"], "hoods")
        self.assertEqual(p["clothing"], "fitted_kit")
        self.assertEqual(p["helmet"], "standard")
        self.assertEqual(p["vo2_max"], 48)
        self.assertEqual(p["resting_hr"], 58)
        self.assertEqual(p["max_hr"], 185)
        self.assertEqual(p["zone"], 2)
        self.assertEqual(p["carb_price"], 0.42)

        # Climb sweep covers 0..2500 m in 250 m steps, monotonically rising in kcal and saddle_min
        self.assertEqual([pt["climb_m"] for pt in res["series"]], list(range(0, 2750, 250)))
        kcals = [pt["kcal"] for pt in res["series"]]
        mins = [pt["saddle_min"] for pt in res["series"]]
        self.assertEqual(kcals, sorted(kcals))
        self.assertEqual(mins, sorted(mins))
        self.assertGreater(kcals[-1], kcals[0] + 1000)
        self.assertGreater(mins[-1], mins[0] + 100)

        # Breakdown matches physics and sums cleanly
        b = res["breakdown"]
        self.assertEqual(set(b.keys()), {"flat_kcal", "climb_kcal", "wind_kcal", "total_kcal"})
        self.assertGreater(b["flat_kcal"], 900)
        self.assertGreater(b["climb_kcal"], 250)
        self.assertEqual(b["wind_kcal"], 0)
        self.assertEqual(b["flat_kcal"] + b["climb_kcal"] + b["wind_kcal"], b["total_kcal"])

        # Aero block matches Martin et al. (1998) + Heil (2001) + Crouch et al. (2017)
        aero = res["aero"]
        self.assertAlmostEqual(aero["cda_m2"], 0.388, places=3)
        self.assertAlmostEqual(aero["crr"], 0.0045, places=4)
        self.assertGreater(aero["flat_speed"], 25.0)
        self.assertLess(aero["climb_speed"], aero["flat_speed"])
        self.assertEqual(aero["aero_w"] + aero["rolling_w"] + aero["gravity_w"], aero["total_w"])
        self.assertGreater(aero["drag_delta_w"], 20)

        # Physiology block matches ACSM + Coyle/Hawley + Karvonen/Swain + Weir/Peronnet + Coggan + Sawka
        ph = res["physiology"]
        self.assertEqual(ph["vo2_max"], 48)
        self.assertEqual(ph["vo2_class"], "Good")
        self.assertEqual(ph["ftp_w"], 216)
        self.assertAlmostEqual(ph["w_per_kg"], 2.89, delta=0.02)
        self.assertEqual(ph["zone"], 2)
        self.assertEqual(ph["zone_name"], "Endurance")
        self.assertEqual(ph["target_power_w"], aero["total_w"])
        self.assertEqual(ph["carb_pct"] + ph["fat_pct"], 100)
        self.assertEqual(ph["carbs_g"], res["selected"]["carbs_g"])
        self.assertGreater(ph["tss"], 80)
        self.assertGreaterEqual(ph["recovery_hours"], 6)
        self.assertGreaterEqual(ph["hydration_l"], 0.8)
        self.assertEqual(len(ph["zones"]), 5)
        self.assertEqual([z["zone"] for z in ph["zones"]], [1, 2, 3, 4, 5])
        self.assertEqual([z["power_w"] for z in ph["zones"]], sorted(z["power_w"] for z in ph["zones"]))
        self.assertEqual([z["carb_pct"] for z in ph["zones"]], sorted(z["carb_pct"] for z in ph["zones"]))
        self.assertEqual(ph["zones"][-1]["hr_high"], 185)

        # Dietary CO2e (0.73 g/kcal) vs 8.0 L/100 km gas car at DESNZ WTW kg CO2e/L
        sel = res["selected"]
        expected_gas = round(50.0 * 0.08 * emissions.fuel_factors("gasoline")[1], 2)
        self.assertAlmostEqual(sel["gas_car_co2_kg"], expected_gas, places=2)
        self.assertAlmostEqual(sel["dietary_co2_kg"], round(sel["kcal"] * 0.00073, 2), delta=0.02)
        self.assertGreater(sel["co2_saved_kg"], 10.0)
        self.assertGreater(sel["co2_less_pct"], 85.0)

        # KPIs & verified peer-reviewed references
        self.assertEqual([k["id"] for k in res["kpis"]], ["energy", "snacks", "cost", "time", "co2"])
        ref_ids = {r["id"] for r in res["references"]}
        self.assertTrue(
            {
                "martin-1998",
                "heil-2001",
                "crouch-2017",
                "acsm-cycling-eq",
                "coyle-1991",
                "hawley-noakes-1992",
                "karvonen-1957",
                "swain-leutholtz-1997",
                "weir-1949",
                "peronnet-massicotte-1991",
                "brooks-mercier-1994",
                "romijn-1993",
                "allen-coggan-tss",
                "sawka-2007",
                "ecf-cycling-co2",
                "brand-2021-cycling",
                "usda-fooddata",
            }.issubset(ref_ids)
        )

    def test_aero_weights_physiology_zones_and_legacy_weight(self):
        with block_network():
            race = explore.run(
                "cycling",
                {"bike_aero": "aero", "position": "aero_bars", "clothing": "skinsuit", "helmet": "tt_helmet", "bike_weight_kg": 7.0},
            )
            touring = explore.run(
                "cycling",
                {"bike_aero": "touring", "position": "upright", "clothing": "jacket", "helmet": "commuter", "bike_weight_kg": 18.0},
            )
            light_bike = explore.run("cycling", {"rider_weight_kg": 75, "bike_weight_kg": 7.0, "climb_m": 1500})
            heavy_bike = explore.run("cycling", {"rider_weight_kg": 75, "bike_weight_kg": 20.0, "climb_m": 1500})
            z1 = explore.run("cycling", {"zone": 1})
            z4 = explore.run("cycling", {"zone": 4})
            elite = explore.run("cycling", {"vo2_max": 75, "resting_hr": 44, "max_hr": 195})
            legacy = explore.run("cycling", {"weight_kg": 90.0})
            clamped_hr = explore.run("cycling", {"resting_hr": 90, "max_hr": 140})

        # Race aero vs touring
        self.assertEqual(race["aero"]["drag_delta_w"], 0)
        self.assertLess(race["aero"]["cda_m2"], touring["aero"]["cda_m2"] - 0.3)
        self.assertGreater(race["aero"]["flat_speed"], touring["aero"]["flat_speed"] + 7.0)
        self.assertLess(race["selected"]["kcal"], touring["selected"]["kcal"] - 300)

        # Heavier bike for same rider slows climbs and increases time & energy
        self.assertLess(heavy_bike["aero"]["climb_speed"], light_bike["aero"]["climb_speed"])
        self.assertGreater(heavy_bike["selected"]["saddle_min"], light_bike["selected"]["saddle_min"] + 15)
        self.assertGreater(heavy_bike["selected"]["kcal"], light_bike["selected"]["kcal"] + 150)

        # Higher zone increases power, HR, speed, IF, TSS, carb share, and hourly carbs
        self.assertGreater(z4["physiology"]["target_power_w"], z1["physiology"]["target_power_w"] + 80)
        self.assertGreater(z4["physiology"]["target_hr_bpm"], z1["physiology"]["target_hr_bpm"] + 30)
        self.assertGreater(z4["selected"]["avg_speed"], z1["selected"]["avg_speed"] + 4.0)
        self.assertGreater(z4["physiology"]["carb_pct"], z1["physiology"]["carb_pct"] + 40)
        self.assertGreater(z4["physiology"]["carbs_g_per_hr"], z1["physiology"]["carbs_g_per_hr"] + 100)
        self.assertGreater(z4["physiology"]["tss"], z1["physiology"]["tss"] + 50)
        self.assertLess(z4["selected"]["saddle_min"], z1["selected"]["saddle_min"])

        # Elite VO2 max classification and FTP
        self.assertEqual(elite["physiology"]["vo2_class"], "Superior")
        self.assertGreater(elite["physiology"]["ftp_w"], 340)
        self.assertGreater(elite["physiology"]["w_per_kg"], 4.5)

        # Legacy weight_kg backward compatibility & HR clamping
        self.assertAlmostEqual(legacy["params"]["rider_weight_kg"], 80.5, places=1)
        self.assertAlmostEqual(legacy["params"]["total_weight_kg"], 90.0, places=1)
        self.assertGreaterEqual(clamped_hr["physiology"]["max_hr"], clamped_hr["physiology"]["resting_hr"] + 40)

    def test_us_units_wind_weight_and_cli(self):
        import io
        from contextlib import redirect_stdout

        from drivewell import cli

        with block_network():
            us = explore.run("cycling", {"units": "us"})
            head = explore.run("cycling", {"distance_km": 50, "climb_m": 500, "wind_kmh": 25})
            tail = explore.run("cycling", {"distance_km": 50, "climb_m": 500, "wind_kmh": -20})
            light = explore.run("cycling", {"distance_km": 50, "climb_m": 1000, "rider_weight_kg": 55})
            heavy = explore.run("cycling", {"distance_km": 50, "climb_m": 1000, "rider_weight_kg": 110})

        self.assertEqual(us["units"], "us")
        self.assertEqual(us["params"]["distance_unit"], "mi")
        self.assertEqual(us["params"]["climb_unit"], "ft")
        self.assertEqual(us["params"]["wind_unit"], "mph")
        self.assertEqual(us["params"]["weight_unit"], "lb")
        self.assertEqual(us["aero"]["flat_speed_unit"], "mph")
        self.assertEqual(us["aero"]["climb_speed_unit"], "mph")
        self.assertEqual(us["series"][-1]["climb"], round(2500 / 0.3048))

        self.assertGreater(head["breakdown"]["wind_kcal"], 500)
        self.assertLess(tail["breakdown"]["wind_kcal"], -200)
        self.assertGreater(head["selected"]["kcal"], tail["selected"]["kcal"] + 800)
        self.assertGreater(heavy["selected"]["kcal"], light["selected"]["kcal"] + 800)

        # CLI `drivewell explore cycling` works with new aero/physiology flags, negative tailwind, and --json
        buf = io.StringIO()
        with block_network(), redirect_stdout(buf):
            code = cli.main([
                "explore",
                "cycling",
                "--distance",
                "60",
                "--climb",
                "800",
                "--wind",
                "-15",
                "--rider-weight",
                "72",
                "--bike-weight",
                "8.0",
                "--bike-type",
                "aero",
                "--position",
                "drops",
                "--clothing",
                "skinsuit",
                "--helmet",
                "aero_road",
                "--vo2-max",
                "56",
                "--resting-hr",
                "50",
                "--max-hr",
                "190",
                "--zone",
                "3",
                "--json",
            ])
        self.assertEqual(code, 0)
        parsed = json.loads(buf.getvalue())
        self.assertEqual(parsed["lab"], "cycling")
        self.assertEqual(parsed["units"], "metric")
        self.assertEqual(parsed["params"]["wind_kmh"], -15.0)
        self.assertEqual(parsed["params"]["rider_weight_kg"], 72.0)
        self.assertEqual(parsed["params"]["bike_weight_kg"], 8.0)
        self.assertEqual(parsed["params"]["bike_aero"], "aero")
        self.assertEqual(parsed["params"]["position"], "drops")
        self.assertEqual(parsed["params"]["clothing"], "skinsuit")
        self.assertEqual(parsed["params"]["helmet"], "aero_road")
        self.assertEqual(parsed["physiology"]["vo2_class"], "Superior")
        self.assertEqual(parsed["physiology"]["zone"], 3)

        # CLI plain text formatting includes aero and physiology sections
        plain_out = explore.format_cli("cycling", parsed)
        self.assertIn("Aerodynamics:", plain_out)
        self.assertIn("Physiology:", plain_out)
        self.assertIn("Environment:", plain_out)
        self.assertIn("Performance:", plain_out)
        self.assertIn("Fueling:", plain_out)
        self.assertIn("Vs. driving:", plain_out)
        self.assertIn("Z3 Tempo", plain_out)

    def test_altitude_performance_fueling_heat_comparison_and_4way_charts(self):
        import io
        from contextlib import redirect_stdout

        from drivewell import cli

        with block_network():
            sea = explore.run("cycling", {"distance_km": 60, "climb_m": 600, "altitude_m": 0, "temp_c": 20, "humidity_pct": 50})
            alt2k = explore.run("cycling", {"distance_km": 60, "climb_m": 600, "altitude_m": 2000})
            alt3k = explore.run("cycling", {"distance_km": 60, "climb_m": 600, "altitude_m": 3000})
            flat = explore.run("cycling", {"distance_km": 20, "climb_m": 0, "zone": 3, "max_grade_pct": 3})
            hot_long = explore.run(
                "cycling",
                {
                    "distance_km": 150,
                    "climb_m": 1500,
                    "zone": 4,
                    "temp_c": 35,
                    "humidity_pct": 85,
                    "intake_g_per_hr": 60,
                    "max_grade_pct": 14,
                    "clothing": "jacket",
                    "position": "drops",
                },
            )
            us_alt = explore.run(
                "cycling",
                {"units": "us", "altitude": 6560, "temp": 86, "humidity": 75, "intake": 45, "max_grade": 10},
            )

        # 1. Altitude air density & VO2 max retention (Bassett et al. 1999)
        self.assertAlmostEqual(sea["environment"]["air_density_kg_m3"], 1.204, places=3)
        self.assertAlmostEqual(sea["environment"]["altitude_retention_pct"], 100.0, places=1)
        self.assertEqual(sea["environment"]["ftp_alt_w"], sea["environment"]["ftp_sea_w"])
        self.assertEqual(sea["environment"]["altitude_power_loss_pct"], 0.0)
        self.assertAlmostEqual(alt2k["environment"]["altitude_retention_pct"], 87.6, delta=0.2)
        self.assertAlmostEqual(alt3k["environment"]["altitude_retention_pct"], 79.7, delta=0.2)
        self.assertLess(alt3k["environment"]["air_density_kg_m3"], alt2k["environment"]["air_density_kg_m3"])
        self.assertLess(alt3k["environment"]["ftp_alt_w"], alt2k["environment"]["ftp_alt_w"])
        self.assertGreater(alt3k["environment"]["altitude_power_loss_pct"], alt2k["environment"]["altitude_power_loss_pct"])
        self.assertGreater(alt3k["performance"]["aero_crossover_kmh"], sea["performance"]["aero_crossover_kmh"])

        # 2. VAM, exact aero crossover, marginal gains, and gearing
        self.assertEqual(flat["performance"]["vam_m_per_h"], 0)
        self.assertGreater(sea["performance"]["vam_m_per_h"], 400)
        self.assertEqual(us_alt["performance"]["vam_unit"], "ft/h")
        self.assertIn(sea["performance"]["vam_label"], ("Easy touring", "Recreational", "Strong club", "Racing", "Pro-level"))
        # Exact crossover speed check: 0.5 * rho * (CdA + F_w) * v^2 == Crr * m * g
        v_cx = sea["performance"]["aero_crossover_kmh"] / 3.6
        lhs = 0.5 * sea["environment"]["air_density_kg_m3"] * (sea["aero"]["cda_m2"] + 0.0044) * v_cx * v_cx
        rhs = sea["aero"]["crr"] * sea["params"]["total_weight_kg"] * 9.80665
        self.assertAlmostEqual(lhs, rhs, delta=0.15)
        self.assertEqual([m["id"] for m in sea["performance"]["marginal_gains"]], ["weight", "clothing", "position", "tires"])
        self.assertEqual(hot_long["performance"]["marginal_gains"][1]["label"], "Fitted kit vs. loose jacket")
        self.assertEqual(hot_long["performance"]["marginal_gains"][2]["label"], "Aero bars vs. drops")
        self.assertEqual(sea["performance"]["marginal_gains"][1]["label"], "Switch to aero skinsuit")
        self.assertEqual(sea["performance"]["marginal_gains"][2]["label"], "Ride in drops (vs. hoods)")
        for mg in sea["performance"]["marginal_gains"]:
            self.assertGreaterEqual(mg["time_saved_min"], 0.0)
        self.assertEqual(flat["performance"]["gearing"]["recommended_gear"], "34x28")
        self.assertGreaterEqual(flat["performance"]["gearing"]["cadence_34x28"], 75)
        self.assertLess(hot_long["performance"]["gearing"]["cadence_34x28"], 65)
        self.assertIn("Low cadence", hot_long["performance"]["gearing"]["note"])

        # 3. Fueling, glycogen, bonk, sweat, sodium, heat stress, HR drift & training effect
        self.assertEqual(flat["fueling"]["recommended_g_per_hr"], 0)
        self.assertEqual(flat["fueling"]["gut_mix"], "Water only (short ride)")
        self.assertEqual(hot_long["fueling"]["gut_mix"], "Dual-source glucose:fructose (60-90 g/h)")
        self.assertIsNotNone(hot_long["fueling"]["bonk_unfueled"])
        self.assertIsNotNone(hot_long["fueling"]["bonk_fueled"])
        self.assertGreater(hot_long["fueling"]["bonk_fueled"], hot_long["fueling"]["bonk_unfueled"])
        self.assertGreater(hot_long["fueling"]["sweat_l_per_hr"], sea["fueling"]["sweat_l_per_hr"])
        self.assertGreater(hot_long["fueling"]["total_sodium_mg"], sea["fueling"]["total_sodium_mg"])
        self.assertAlmostEqual(hot_long["fueling"]["bottles_750ml"], round(hot_long["fueling"]["hydration_l"] / 0.75, 1), places=1)
        self.assertAlmostEqual(hot_long["fueling"]["bottles_500ml"], round(hot_long["fueling"]["hydration_l"] / 0.5, 1), places=1)
        self.assertEqual(sea["environment"]["heat_stress"], "Low")
        self.assertIn(hot_long["environment"]["heat_stress"], ("High", "Very high", "Extreme"))
        self.assertGreater(hot_long["environment"]["apparent_temp_c"], hot_long["environment"]["temp_c"])
        self.assertGreater(hot_long["environment"]["hr_drift_bpm"], sea["environment"]["hr_drift_bpm"])
        self.assertLessEqual(hot_long["environment"]["hr_drift_bpm"], 25)
        self.assertGreaterEqual(hot_long["environment"]["training_effect"], sea["environment"]["training_effect"])
        self.assertLessEqual(hot_long["environment"]["training_effect"], 5.0)

        # 4. Comparison & annual impact
        vs = sea["comparison"]["vs_driving"]
        ann = sea["comparison"]["annual"]
        self.assertGreater(vs["car_fuel_cost"], 0)
        self.assertAlmostEqual(vs["co2_saved_kg"], sea["selected"]["co2_saved_kg"], places=2)
        self.assertEqual(ann["rides_per_year"], 52)
        self.assertIn("WHO HEAT", ann["health_note"])
        self.assertIn("Kelly et al. 2014", ann["health_note"])

        # 5. All 4 single-axis chart series
        charts = hot_long["charts"]
        self.assertEqual(set(charts.keys()), {"elevation", "power_speed", "glycogen", "altitude"})
        self.assertEqual(len(charts["elevation"]["points"]), 11)
        self.assertEqual(len(charts["power_speed"]["points"]), 15)
        self.assertEqual(len(charts["glycogen"]["points"]), 11)
        self.assertEqual(len(charts["altitude"]["points"]), 9)
        # Power vs speed: rolling > aero at 10 km/h, aero > rolling at 45 km/h
        self.assertGreater(charts["power_speed"]["points"][0]["rolling_w"], charts["power_speed"]["points"][0]["aero_w"])
        self.assertGreater(charts["power_speed"]["points"][-1]["aero_w"], charts["power_speed"]["points"][-1]["rolling_w"])
        # Glycogen: starts at 450 g, fueled >= unfueled at every step
        self.assertEqual(charts["glycogen"]["points"][0]["unfueled_g"], 450.0)
        self.assertEqual(charts["glycogen"]["points"][0]["fueled_g"], 450.0)
        for pt in charts["glycogen"]["points"]:
            self.assertGreaterEqual(pt["fueled_g"], pt["unfueled_g"])
        # Altitude: FTP and retention decrease monotonically 0..4000 m
        alt_ftps = [pt["ftp_w"] for pt in charts["altitude"]["points"]]
        alt_rets = [pt["retention_pct"] for pt in charts["altitude"]["points"]]
        self.assertEqual(alt_ftps, sorted(alt_ftps, reverse=True))
        self.assertEqual(alt_rets, sorted(alt_rets, reverse=True))

        # 6. Verified new literature citations present
        ref_ids = {r["id"] for r in sea["references"]}
        self.assertTrue({"bassett-1999", "jeukendrup-2014", "baker-2017", "kelly-2014-heat"}.issubset(ref_ids))

        # 7. New CLI flags work end-to-end
        buf = io.StringIO()
        with block_network(), redirect_stdout(buf):
            code = cli.main([
                "explore",
                "cycling",
                "--altitude-m",
                "2200",
                "--temp-c",
                "30",
                "--humidity",
                "75",
                "--intake",
                "60",
                "--max-grade",
                "12",
                "--json",
            ])
        self.assertEqual(code, 0)
        cli_data = json.loads(buf.getvalue())
        self.assertEqual(cli_data["params"]["altitude_m"], 2200.0)
        self.assertEqual(cli_data["params"]["temp_c"], 30.0)
        self.assertEqual(cli_data["params"]["humidity_pct"], 75.0)
        self.assertEqual(cli_data["params"]["intake_g_per_hr"], 60.0)
        self.assertEqual(cli_data["params"]["max_grade_pct"], 12.0)


class TripWhatIfLabTest(unittest.TestCase):
    def test_lru_store_bounds_and_thread_safety(self):
        # Fill store past MAX_BASES and verify LRU eviction + touch-to-refresh
        dummy = object()
        tokens = [explore.store_basis(dummy, {"idx": i}) for i in range(explore.MAX_BASES)]  # type: ignore[arg-type]
        # Touch the oldest token so it becomes most recently used
        self.assertIsNotNone(explore.get_basis(tokens[0]))
        # Add one more: should evict tokens[1], NOT tokens[0]
        extra = explore.store_basis(dummy, {"idx": 999})  # type: ignore[arg-type]
        self.assertIsNotNone(explore.get_basis(tokens[0]))
        self.assertIsNone(explore.get_basis(tokens[1]))
        self.assertIsNotNone(explore.get_basis(extra))

        # Concurrent store/get stress check
        def worker(tid: int) -> None:
            for j in range(25):
                tok = explore.store_basis(dummy, {"t": tid, "j": j})  # type: ignore[arg-type]
                explore.get_basis(tok)

        with ThreadPoolExecutor(max_workers=4) as pool:
            for fut in [pool.submit(worker, i) for i in range(4)]:
                fut.result()

    def test_explore_trip_gas_zero_network_and_fast(self):
        basis, summary = _build_basis({"stops": ["Boston, MA", "New York, NY"], "mpg": 31})
        token = explore.store_basis(basis, summary)

        with block_network():
            # Identity case: no overrides -> zero deltas
            same = explore.explore_trip(token)
            self.assertEqual(same["deltas"]["cost"], 0.0)
            self.assertEqual(same["deltas"]["co2_kg"], 0.0)
            self.assertEqual(same["deltas"]["minutes"], 0.0)
            self.assertEqual(same["deltas"]["energy"], 0.0)

            # Slower speed cap saves cost & CO2, adds driving time
            t0 = time.perf_counter()
            slower = explore.run("trip", {"token": token, "max_speed": 55})
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            self.assertLess(elapsed_ms, 100.0)  # typically 1-2 ms
            self.assertLess(slower["deltas"]["cost"], 0.0)
            self.assertLess(slower["deltas"]["co2_kg"], 0.0)
            self.assertGreater(slower["deltas"]["minutes"], 0.0)

            # Price scale changes cost only, not CO2 or time
            pricier = explore.explore_trip(token, price_scale=1.5)
            self.assertGreater(pricier["deltas"]["cost"], 0.0)
            self.assertEqual(pricier["deltas"]["co2_kg"], 0.0)
            self.assertEqual(pricier["deltas"]["minutes"], 0.0)

            # Trailer + cold weather increases fuel & CO2
            hard = explore.explore_trip(token, temp_c=-10, trailer="camper")
            self.assertGreater(hard["deltas"]["cost"], 0.0)
            self.assertGreater(hard["deltas"]["co2_kg"], 0.0)
            self.assertGreater(hard["deltas"]["energy"], 0.0)

    def test_explore_trip_ev_battery_health_and_temp(self):
        basis, summary = _build_basis(
            {"stops": ["Boston, MA", "New York, NY"], "kwh100km": 18, "tank": "55kWh", "temp": "70F"}
        )
        token = explore.store_basis(basis, summary)

        with block_network():
            cold_degraded = explore.explore_trip(token, temp_c=-10, battery_health=60)
        self.assertGreater(cold_degraded["deltas"]["energy"], 0.0)
        self.assertGreater(cold_degraded["deltas"]["cost"], 0.0)
        self.assertGreaterEqual(cold_degraded["deltas"]["stops"], 1)


class FormatAndContractTest(unittest.TestCase):
    def test_all_labs_json_clean_refs_verified_and_cli_formatted(self):
        basis, summary = _build_basis({"stops": ["Boston, MA", "New York, NY"], "mpg": 30})
        token = explore.store_basis(basis, summary)

        with block_network():
            for lab in explore.LABS:
                params = {"token": token, "max_speed": 60} if lab == "trip" else {}
                data = explore.run(lab, params)
                # Pure JSON serializable
                blob = json.dumps(data)
                # No CLI --flags or em dashes leaked into web-facing copy
                self.assertNotRegex(blob, r"--[a-z]", f"CLI flag leaked in lab '{lab}'")
                for field in ("title", "subtitle", "takeaway"):
                    self.assertNotIn("\u2014", data[field], f"em dash in {lab}.{field}")
                # Metric is the default for all standalone labs
                if lab != "trip":
                    self.assertEqual(data["units"], "metric", f"expected metric default for lab '{lab}'")
                # Every reference ID exists in drivewell.references.REFERENCES
                self.assertTrue(data["references"], f"lab '{lab}' has no references")
                for ref in data["references"]:
                    self.assertIn(ref["id"], references.REFERENCES)
                # CLI formatting produces header, takeaway, and sources
                cli_text = explore.format_cli(lab, data)
                self.assertIn(data["title"], cli_text)
                self.assertIn("Takeaway:", cli_text)
                self.assertIn("Sources:", cli_text)

    def test_invalid_inputs_raise_clean_value_errors(self):
        bad_calls = [
            ("unknown", {}),
            ("speed", {"units": "imperial"}),
            ("speed", {"vehicle": "rocket"}),
            ("speed", {"speed": 200}),
            ("speed", {"speed": True}),
            ("speed", {"distance": math.nan}),
            ("temp", {"trips": 0}),
            ("temp", {"trips": 2.5}),
            ("charging", {"start_pct": 80, "target_pct": 80}),
            ("charging", {"start_pct": 70, "target_pct": 50}),
            ("charging", {"car_kw": 10}),
            ("towing", {"trailer": "spaceship"}),
            ("towing", {"grade_pct": 15}),
            ("towing", {"rain": "maybe"}),
            ("grid", {"country": "ZZ"}),
            ("grid", {"grid_g_per_kwh": 2000}),
            ("cycling", {"distance_km": 5}),
            ("cycling", {"climb_m": 3000}),
            ("cycling", {"wind_kmh": 50}),
            ("cycling", {"weight_kg": 40}),
            ("cycling", {"rider_weight_kg": 35}),
            ("cycling", {"bike_weight_kg": 30}),
            ("cycling", {"bike_aero": "tandem"}),
            ("cycling", {"position": "superman"}),
            ("cycling", {"clothing": "tuxedo"}),
            ("cycling", {"helmet": "bucket"}),
            ("cycling", {"vo2_max": 100}),
            ("cycling", {"resting_hr": 20}),
            ("cycling", {"max_hr": 250}),
            ("cycling", {"zone": 6}),
            ("cycling", {"carb_price": 5.0}),
            ("cycling", {"altitude_m": 4500}),
            ("cycling", {"temp_c": 45}),
            ("cycling", {"humidity_pct": 10}),
            ("cycling", {"intake_g_per_hr": 120}),
            ("cycling", {"max_grade_pct": 25}),
            ("trip", {}),
            ("trip", {"token": "nonexistent-token"}),
        ]
        for lab, params in bad_calls:
            with self.assertRaises(ValueError, msg=f"expected ValueError for ({lab}, {params})") as ctx:
                explore.run(lab, params)
            self.assertNotRegex(str(ctx.exception), r"--[a-z]")

        # Bad trip overrides on a valid token
        basis, summary = _build_basis({"stops": ["Boston, MA", "New York, NY"], "mpg": 30})
        token = explore.store_basis(basis, summary)
        for kwargs in (
            {"price_scale": 0},
            {"price_scale": True},
            {"battery_health": 10},
            {"trailer": "rocket"},
            {"max_speed": -5},
            {"temp_c": 200},
            {"units": "kelvin"},
        ):
            with self.assertRaises(ValueError, msg=f"expected ValueError for {kwargs}") as ctx:
                explore.explore_trip(token, **kwargs)
            self.assertNotRegex(str(ctx.exception), r"--[a-z]")

        with self.assertRaises(ValueError):
            explore.format_cli("unknown", {})


class DeepPhysicsRegressionTest(unittest.TestCase):
    """Targeted regression tests for physics, conservation, currency, PHEV, bicycle, and hybrid invariants."""

    def test_explore_trip_bicycle_units_and_references(self):
        basis, summary = _build_basis({"distance": "50km", "country": "US", "units": "us", "preset": "bicycle", "temp": "mild"})
        token = explore.store_basis(basis, summary)
        with block_network():
            res = explore.explore_trip(token, temp_c=5.0)
        self.assertEqual(res["baseline"]["energy_unit"], "kcal")
        self.assertEqual(res["scenario"]["energy_unit"], "kcal")
        self.assertEqual(res["baseline"]["economy_unit"], "kcal/mi")
        self.assertEqual(res["scenario"]["economy_unit"], "kcal/mi")
        self.assertGreater(res["baseline"]["energy"], 1000)
        ref_ids = {r["id"] for r in res["references"]}
        self.assertTrue({"cycling-physics", "bicycle-performance", "ecf-cycling-co2", "poore-nemecek-2018"}.issubset(ref_ids))
        for fossil in ("desnz-2026", "emep-cold-start", "epa-5-cycle", "epa-test-cars"):
            self.assertNotIn(fossil, ref_ids)

    def test_explore_trip_phev_zero_start_charge_identity(self):
        # 2020 Toyota Prius Prime (PHEV) starting with empty battery (start_charge=0.0)
        basis, summary = _build_basis({
            "distance": "100km",
            "country": "US",
            "units": "metric",
            "car": "2020 Toyota Prius Prime",
            "start_charge": 0.0,
            "temp": "mild",
        })
        self.assertEqual(basis.main.kwh, 0.0)
        token = explore.store_basis(basis, summary)
        with block_network():
            same = explore.explore_trip(token, price_scale=1.0)
        self.assertEqual(same["deltas"]["cost"], 0.0)
        self.assertEqual(same["deltas"]["energy"], 0.0)
        self.assertEqual(same["deltas"]["co2_kg"], 0.0)

    def test_explore_trip_includes_road_charges_and_ferry_co2(self):
        with patch_web(FakeWeb()):
            nz_req = api.request({"distance": "200km", "country": "NZ", "currency": "NZD", "units": "metric", "kwh100km": 17, "temp": "mild"})
            nz_res, _, nz_basis = trip._plan(nz_req, {"places": None, "route": None}, ())
        self.assertGreater(nz_basis.road_total, 0.0)
        tok_nz = explore.store_basis(nz_basis, {})
        with block_network():
            what_if = explore.explore_trip(tok_nz)
        self.assertAlmostEqual(what_if["baseline"]["cost"], nz_res["total_cost"], places=2)
        self.assertAlmostEqual(what_if["scenario"]["cost"], nz_res["total_cost"], places=2)

        # Ferry CO2 carried on Basis matches trip emissions total_kg
        class FerryWeb(FakeWeb):
            def __init__(self):
                super().__init__()
                self._ferry_done = False

            def post_json(self, url: str, payload, **kw):
                out = super().post_json(url, payload, **kw)
                if url.endswith("/trace_attributes") and out.get("edges") and not self._ferry_done:
                    self._ferry_done = True
                    out["edges"][0]["use"] = "ferry"
                return out

        with patch_web(FerryWeb()):
            f_req = api.request({"stops": ["Boston, MA", "New York, NY"], "mpg": 30, "temp": "mild", "ferry_co2": 40.0})
            f_res, _, f_basis = trip._plan(f_req, {"places": None, "route": None}, ())
        self.assertAlmostEqual(f_basis.ferry_co2_kg, 40.0, places=2)
        tok_f = explore.store_basis(f_basis, {})
        with block_network():
            f_wi = explore.explore_trip(tok_f)
        self.assertAlmostEqual(f_wi["baseline"]["co2_kg"], f_res["emissions"]["total_kg"], delta=0.1)

    def test_cycling_currency_invariant_to_distance_units(self):
        base = {"distance_km": 50, "climb_m": 500, "rider_weight_kg": 75, "bike_weight_kg": 9.5}
        with block_network():
            us_usd = explore.run("cycling", {**base, "units": "us", "currency": "USD"})
            metric_usd = explore.run("cycling", {**base, "units": "metric", "currency": "USD"})
            us_eur = explore.run("cycling", {**base, "units": "us", "currency": "EUR"})
            metric_eur = explore.run("cycling", {**base, "units": "metric", "currency": "EUR"})
        self.assertEqual(us_usd["comparison"]["vs_driving"]["car_fuel_cost"], metric_usd["comparison"]["vs_driving"]["car_fuel_cost"])
        self.assertEqual(us_usd["selected"]["cost"], metric_usd["selected"]["cost"])
        self.assertEqual(us_usd["comparison"]["vs_driving"]["net_money_saved"], metric_usd["comparison"]["vs_driving"]["net_money_saved"])
        self.assertEqual(us_eur["comparison"]["vs_driving"]["car_fuel_cost"], metric_eur["comparison"]["vs_driving"]["car_fuel_cost"])
        self.assertEqual(us_eur["selected"]["cost"], metric_eur["selected"]["cost"])

    def test_cycling_first_law_energy_conservation_and_pedal_work(self):
        with block_network():
            extreme = explore.run("cycling", {
                "distance_km": 10,
                "climb_m": 2500,
                "vo2_max": 28,
                "zone": 1,
                "altitude_m": 4000,
                "rider_weight_kg": 130,
                "bike_weight_kg": 22,
            })
            normal = explore.run("cycling", {})
        aero = extreme["aero"]
        self.assertEqual(aero["aero_w"] + aero["rolling_w"] + aero["gravity_w"], aero["total_w"])
        mgh_kj = 152.0 * 9.80665 * 2500.0 / 1000.0
        self.assertGreaterEqual(extreme["selected"]["work_kj"], mgh_kj)
        # Pedal work_kj matches gross_efficiency_pct without double chain-efficiency penalty
        implied_eff = normal["selected"]["work_kj"] / (normal["selected"]["kcal"] * 4.184) * 100.0
        self.assertAlmostEqual(implied_eff, normal["physiology"]["gross_efficiency_pct"], delta=0.15)

    def test_rothfusz_ceiling_bassett_coefficients_and_jeukendrup_monotonic(self):
        with block_network():
            hot_extreme = explore.run("cycling", {"temp_c": 40, "humidity_pct": 95})
            humid_warm = explore.run("cycling", {"temp_c": 27, "humidity_pct": 90})
            alt4k = explore.run("cycling", {"altitude_m": 4000})
            isa15 = explore.run("cycling", {"altitude_m": 0, "temp_c": 15})
            cold0 = explore.run("cycling", {"altitude_m": 0, "temp_c": 0})
            hot40 = explore.run("cycling", {"altitude_m": 0, "temp_c": 40})
        # Rothfusz ceiling <= 60 C and Extreme label
        self.assertLessEqual(hot_extreme["environment"]["apparent_temp_c"], 60.0)
        self.assertEqual(hot_extreme["environment"]["heat_stress"], "Extreme")
        self.assertGreater(humid_warm["environment"]["apparent_temp_c"], 30.0)
        # Bassett et al. (1999) exact non-acclimatized retention at 4,000 m -> 72.2%
        self.assertAlmostEqual(alt4k["environment"]["altitude_retention_pct"], 72.2, delta=0.15)
        # Air density includes temperature (ISA 15 C = 1.225, cold > hot)
        self.assertAlmostEqual(isa15["environment"]["air_density_kg_m3"], 1.225, places=3)
        self.assertGreater(cold0["environment"]["air_density_kg_m3"], hot40["environment"]["air_density_kg_m3"] + 0.14)
        # Jeukendrup recommended_g_per_hr is monotonic across duration brackets (no drop at 150 min)
        for z, vo2 in ((1, 48), (2, 35), (3, 52)):
            recs = []
            with block_network():
                for d in (15, 30, 50, 60, 70, 90, 120):
                    r = explore.run("cycling", {"distance_km": d, "climb_m": 0, "zone": z, "vo2_max": vo2})
                    recs.append(r["fueling"]["recommended_g_per_hr"])
            self.assertEqual(recs, sorted(recs), f"non-monotonic Jeukendrup for zone={z}, vo2={vo2}: {recs}")

    def test_hybrid_hill_regen_beats_gas_on_hills(self):
        with block_network():
            for grade in (4.0, 8.0):
                res = explore.run("towing", {"units": "metric", "grade_pct": grade, "headwind": 0, "rain": False, "trailer": "none"})
                gas_h = res["vehicles"]["gas"]["breakdown"]["hills"]
                hyb_h = res["vehicles"]["hybrid"]["breakdown"]["hills"]
                self.assertLess(hyb_h["pct"], gas_h["pct"], f"grade={grade}: {hyb_h} vs {gas_h}")
                self.assertLess(hyb_h["cost"], gas_h["cost"], f"grade={grade}: {hyb_h} vs {gas_h}")

    def test_us_clamping_sync_labels_and_cross_lab_polish(self):
        from drivewell.units import KM_PER_MI

        with block_network():
            clamped = explore.run("cycling", {
                "units": "us",
                "distance": 6,
                "climb": 8205,
                "wind": -20,
                "rider_weight": 290,
                "bike_weight": 49,
            })
            casual_up = explore.run("cycling", {"climb_m": 0, "clothing": "casual", "position": "upright"})
            spd70_gas = explore.run("speed", {"units": "metric", "speed": 70, "vehicle": "gas"})
            spd70_truck = explore.run("speed", {"units": "metric", "speed": 70, "vehicle": "truck"})
            chg_slow = explore.run("charging", {"car_kw": 350, "charger_kw": 50, "battery_kwh": 25})
            grid_inv = explore.run("grid", {"gas_l100km": 4.0, "hybrid_l100km": 6.0, "grid_g_per_kwh": 500})

        # US boundary clamping keeps display params synced with SI values and charts
        self.assertAlmostEqual(clamped["params"]["distance"], round(clamped["params"]["distance_km"] / KM_PER_MI, 1), places=1)
        self.assertEqual(clamped["charts"]["glycogen"]["points"][-1]["distance"], clamped["params"]["distance"])
        self.assertEqual(clamped["params"]["climb_m"], 2500.0)
        self.assertEqual(clamped["params"]["climb"], round(2500.0 / 0.3048))

        # Marginal-gain labels and Flat VAM label
        self.assertEqual(casual_up["performance"]["vam_label"], "Flat")
        self.assertEqual(casual_up["performance"]["marginal_gains"][1]["label"], "Fitted kit vs. casual wear")
        self.assertEqual(casual_up["performance"]["marginal_gains"][2]["label"], "Ride in drops (vs. upright)")

        # Lab 1 non-negative marginal cost at 70 km/h cusp
        self.assertGreaterEqual(spd70_gas["deltas"]["marginal_cost_per_min_saved"], 0.0)
        self.assertGreaterEqual(spd70_truck["deltas"]["marginal_cost_per_min_saved"], 0.0)

        # Lab 3 no negative "% faster"
        pace_kpi = next(k for k in chg_slow["kpis"] if k["id"] == "pace")
        self.assertNotIn("-4% faster", pace_kpi["delta"])
        self.assertIn("slower", pace_kpi["delta"])

        # Lab 5 no negative "%" in takeaway when gas_l100km < hybrid_l100km
        self.assertNotIn("-", grid_inv["takeaway"].split("CO2e")[1].split("This EV")[0])

        # Lab 7 clean field errors on non-numeric strings
        basis, summary = _build_basis({"stops": ["Boston, MA", "New York, NY"], "mpg": 30})
        tok = explore.store_basis(basis, summary)
        for kwargs, field in (
            ({"temp_c": "abc"}, "temp_c"),
            ({"trailer": "camper", "trailer_weight_kg": "abc"}, "trailer_weight_kg"),
            ({"trailer": "camper", "trailer_weight": "abc"}, "trailer_weight"),
        ):
            with self.assertRaises(ValueError) as ctx:
                explore.explore_trip(tok, **kwargs)
            self.assertIn(field, str(ctx.exception))
            self.assertNotIn("could not convert", str(ctx.exception))

    def test_zero_em_dashes_in_core_physics_modules(self):
        for rel in ("drivewell/explore.py", "drivewell/trip.py", "drivewell/resistance.py", "drivewell/factors.py", "drivewell/explain.py"):
            with open(rel, encoding="utf-8") as fh:
                self.assertNotIn("\u2014", fh.read(), f"em dash found in {rel}")


if __name__ == "__main__":
    unittest.main()
