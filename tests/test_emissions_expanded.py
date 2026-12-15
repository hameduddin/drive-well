"""Offline unit tests for expanded emissions features:
1. Per-passenger CO2e
2. Non-exhaust particulate matter (tyre, brake, road PM2.5 / PM10)
3. Tailpipe air pollutants (NOx, exhaust PM2.5, CO, NMVOC)
4. Amortized vehicle & battery manufacturing CO2e (lifecycle)
5. Canadian provincial/territorial electricity grid intensities (ECCC NIR)
"""

from __future__ import annotations

import contextlib
import io
import types
import unittest
from dataclasses import replace

from drivewell import cli, commute, economy, emissions, load as vload, presets, trip
from drivewell.routing.base import Route, Segment
from tests.fakes import FakeWeb, patch_web


def _fake_vehicle(year: int):
    return types.SimpleNamespace(year=year)


class ExpandedEmissionsTest(unittest.TestCase):
    def test_canadian_provincial_grids_and_citations(self):
        # Clean hydro vs fossil Canadian provinces
        qc = emissions.grid("CA", "QC")
        bc = emissions.grid("CA", "BC")
        on = emissions.grid("CA", "ON")
        ab = emissions.grid("CA", "AB")
        sk = emissions.grid("CA", "SK")
        self.assertEqual(qc.ref, "eccc-nir-ca-grid")
        self.assertLess(qc.g_per_kwh, 5.0)
        self.assertLess(bc.g_per_kwh, on.g_per_kwh)
        self.assertLess(on.g_per_kwh, ab.g_per_kwh)
        self.assertLess(ab.g_per_kwh, sk.g_per_kwh)
        self.assertIn("Quebec", qc.what)
        self.assertIn("Alberta", ab.what)

        # Unknown province or bare CA falls back to national average (grid-co2)
        ca_nat = emissions.grid("CA", None)
        self.assertEqual(ca_nat.ref, "grid-co2")
        self.assertGreater(ca_nat.g_per_kwh, qc.g_per_kwh)

        # User override still wins over built-in province
        own = emissions.grid("CA", "AB", {"CA-AB": 42.0})
        self.assertEqual(own.g_per_kwh, 42.0)
        self.assertEqual(own.what, "your figure")

        # Full trip across CA-QC vs CA-AB produces vastly different EV CO2e and cites eccc-nir-ca-grid
        with patch_web(FakeWeb()):
            r_qc = trip.plan_trip(trip.TripRequest(
                distance_km=200.0, country="CA", region="QC",
                economy=economy.manual(kwh100km=18.0), price=0.10, weather=False, hills=False,
            ))
            r_ab = trip.plan_trip(trip.TripRequest(
                distance_km=200.0, country="CA", region="AB",
                economy=economy.manual(kwh100km=18.0), price=0.18, weather=False, hills=False,
            ))
        self.assertEqual(r_qc["emissions"]["grids"][0]["where"], "CA-QC")
        self.assertEqual(r_ab["emissions"]["grids"][0]["where"], "CA-AB")
        self.assertGreater(r_ab["emissions"]["total_kg"], r_qc["emissions"]["total_kg"] * 100)
        self.assertIn("eccc-nir-ca-grid", {ref["id"] for ref in r_qc["references"]})

    def test_per_passenger_co2_trip_and_commute(self):
        with patch_web(FakeWeb()):
            r1 = trip.plan_trip(trip.TripRequest(
                distance_km=100.0, country="US", region="CA",
                economy=economy.manual(mpg=30.0), price=4.0, weather=False, hills=False,
                load=vload.VehicleLoad(mode="people", passengers=1),
            ))
            r4 = trip.plan_trip(trip.TripRequest(
                distance_km=100.0, country="US", region="CA",
                economy=economy.manual(mpg=30.0), price=4.0, weather=False, hills=False,
                load=vload.VehicleLoad(mode="people", passengers=4),
                commute=commute.CommuteSpec(mode="weekly", trips=5, seasonal=False),
            ))
        self.assertEqual(r1["emissions"]["passengers"], 1)
        self.assertEqual(r1["emissions"]["per_passenger_kg"], r1["emissions"]["total_kg"])
        self.assertEqual(r4["emissions"]["passengers"], 4)
        # 4 passengers adds mass so total CO2 rises slightly, while per-passenger CO2 drops ~74%
        self.assertGreater(r4["emissions"]["total_kg"], r1["emissions"]["total_kg"])
        self.assertLess(r4["emissions"]["per_passenger_kg"], r1["emissions"]["total_kg"] * 0.30)
        self.assertAlmostEqual(r4["emissions"]["per_passenger_kg"], r4["emissions"]["total_kg"] / 4.0, delta=0.05)

        # Commute period totals include per_passenger_co2_kg
        cm = r4["commute"]
        self.assertEqual(cm["passengers"], 4)
        wk = cm["periods"]["weekly"]
        self.assertAlmostEqual(wk["per_passenger_co2_kg"], wk["co2_kg"] / 4.0, delta=0.2)

    def test_non_exhaust_pm_scales_with_regen_mass_and_bicycle(self):
        segs = [
            Segment(30.0, 45.0, 45.0, "residential", urban=True, country="US", region="CA"),
            Segment(70.0, 105.0, 105.0, "motorway", country="US", region="CA"),
        ]
        rt = Route(100_000, 4800, [(100_000, 4800)], segs, [[-122.4, 37.7], [-121.9, 37.3]], "valhalla", detailed=True)
        pa = trip.geo.Place("A", "A", "A", 37.7, -122.4, country_code="US", region_code="CA")
        pb = trip.geo.Place("B", "B", "B", 37.3, -121.9, country_code="US", region_code="CA")

        ice_light = replace(economy.manual(mpg=32.0), weight_kg=1500.0)
        ice_heavy = replace(economy.manual(mpg=32.0), weight_kg=2400.0)
        ev_same = replace(economy.manual(kwh100km=17.0), weight_kg=1500.0)
        bike_e = economy.from_preset(presets.get("bicycle"))

        with patch_web(FakeWeb()):
            r_ice = trip.plan_trip(trip.TripRequest(stops=["A", "B"], economy=ice_light, price=4.0, find_stations=False, weather=False, hills=False), places=[pa, pb], route=rt)
            r_heavy = trip.plan_trip(trip.TripRequest(stops=["A", "B"], economy=ice_heavy, price=4.0, find_stations=False, weather=False, hills=False), places=[pa, pb], route=rt)
            r_ev = trip.plan_trip(trip.TripRequest(stops=["A", "B"], economy=ev_same, price=0.25, find_stations=False, weather=False, hills=False), places=[pa, pb], route=rt)
            r_bike = trip.plan_trip(trip.TripRequest(stops=["A", "B"], economy=bike_e, find_stations=False, weather=False, hills=False), places=[pa, pb], route=rt)

        ne_ice = r_ice["emissions"]["non_exhaust"]
        ne_heavy = r_heavy["emissions"]["non_exhaust"]
        ne_ev = r_ev["emissions"]["non_exhaust"]
        ne_bike = r_bike["emissions"]["non_exhaust"]

        # Same weight: EV has 75% less brake wear than ICE
        self.assertEqual(ne_ev["regen_brake_reduction_pct"], 75)
        self.assertAlmostEqual(ne_ev["brake_pm25_g"], ne_ice["brake_pm25_g"] * 0.25, delta=0.01)
        self.assertLess(ne_ev["pm10_g"], ne_ice["pm10_g"])

        # Heavier vehicle produces more tire, brake, and road PM
        self.assertGreater(ne_heavy["tire_pm25_g"], ne_ice["tire_pm25_g"])
        self.assertGreater(ne_heavy["road_pm10_g"], ne_ice["road_pm10_g"])

        # Bicycle non-exhaust PM is negligible compared to a car
        self.assertLess(ne_bike["pm10_g"], ne_ice["pm10_g"] * 0.1)
        self.assertIn("emep-non-exhaust", {ref["id"] for ref in r_ice["references"]})

    def test_tailpipe_pollutants_by_fuel_era_cold_starts_and_heavy(self):
        with patch_web(FakeWeb()):
            # Modern vs older gasoline
            r_new = trip.plan_trip(trip.TripRequest(
                distance_km=100.0, country="US", region="CA",
                economy=economy.manual(mpg=30.0), vehicle=_fake_vehicle(2024),
                price=4.0, weather=False, hills=False, cold_starts=0,
            ))
            r_old = trip.plan_trip(trip.TripRequest(
                distance_km=100.0, country="US", region="CA",
                economy=economy.manual(mpg=30.0), vehicle=_fake_vehicle(2005),
                price=4.0, weather=False, hills=False, cold_starts=0,
            ))
            # Cold starts at 0 C elevate NOx, CO, VOC
            r_cold = trip.plan_trip(trip.TripRequest(
                distance_km=100.0, country="US", region="CA",
                economy=economy.manual(mpg=30.0), vehicle=_fake_vehicle(2024),
                price=4.0, weather=False, hills=False, cold_starts=2,
                conditions=trip.Conditions(temp_c=0.0, temp_model=True),
            ))
            # Diesel has higher NOx than petrol of the same era
            r_diesel = trip.plan_trip(trip.TripRequest(
                distance_km=100.0, country="US", region="CA",
                economy=economy.manual(mpg=35.0, fuel="diesel"), vehicle=_fake_vehicle(2015),
                price=4.5, weather=False, hills=False, cold_starts=0,
            ))
            # EV and bicycle have zero tailpipe pollutants
            r_ev = trip.plan_trip(trip.TripRequest(
                distance_km=100.0, country="US", region="CA",
                economy=economy.manual(kwh100km=17.0), price=0.25, weather=False, hills=False,
            ))
            # Heavy diesel preset works cleanly
            r_semi = trip.plan_trip(trip.TripRequest(
                distance_km=100.0, country="US", region="CA",
                economy=economy.from_preset(presets.get("semi")), price=4.5, weather=False, hills=False,
            ))

        p_new = r_new["emissions"]["pollutants"]
        p_old = r_old["emissions"]["pollutants"]
        p_cold = r_cold["emissions"]["pollutants"]
        p_diesel = r_diesel["emissions"]["pollutants"]
        p_ev = r_ev["emissions"]["pollutants"]
        p_semi = r_semi["emissions"]["pollutants"]

        self.assertGreater(p_old["nox_g"], p_new["nox_g"] * 2.5)
        self.assertGreater(p_old["co_g"], p_new["co_g"] * 2.0)
        self.assertGreater(p_cold["nox_g"], p_new["nox_g"])
        self.assertGreater(p_cold["cold_start_nox_g"], 0.0)
        self.assertGreater(p_cold["co_g"], p_new["co_g"])
        self.assertGreater(p_diesel["nox_g"], p_new["nox_g"] * 5.0)
        self.assertEqual(p_ev["nox_g"], 0.0)
        self.assertEqual(p_ev["pm25_g"], 0.0)
        self.assertEqual(p_ev["standard"], "zero tailpipe")
        self.assertGreater(p_semi["nox_g"], 0.0)
        self.assertIn("heavy-duty", p_semi["standard"])
        self.assertIn("emep-exhaust", {ref["id"] for ref in r_new["references"]})
        self.assertNotIn("emep-exhaust", {ref["id"] for ref in r_ev["references"]})

    def test_manufacturing_and_lifecycle_co2(self):
        with patch_web(FakeWeb()):
            r_ice = trip.plan_trip(trip.TripRequest(
                distance_km=200.0, country="CA", region="QC",
                economy=economy.manual(l100km=7.5), price=1.60, weather=False, hills=False,
            ))
            r_ev = trip.plan_trip(trip.TripRequest(
                distance_km=200.0, country="CA", region="QC",
                economy=economy.manual(kwh100km=17.0), tank=75.0, price=0.08, weather=False, hills=False,
            ))
            r_bike = trip.plan_trip(trip.TripRequest(
                distance_km=200.0, country="CA", region="QC",
                economy=economy.from_preset(presets.get("bicycle")), weather=False, hills=False,
            ))

        m_ice = r_ice["emissions"]["manufacturing"]
        m_ev = r_ev["emissions"]["manufacturing"]
        m_bike = r_bike["emissions"]["manufacturing"]

        # EV has higher amortized manufacturing CO2e due to 75 kWh battery...
        self.assertGreater(m_ev["battery_kg"], 5000)
        self.assertGreater(m_ev["kg"], m_ice["kg"])
        # ...yet still far lower cradle-to-grave lifecycle CO2e on Quebec's clean grid
        self.assertLess(r_ev["emissions"]["lifecycle_kg"], r_ice["emissions"]["lifecycle_kg"])
        self.assertAlmostEqual(
            r_ev["emissions"]["lifecycle_kg"],
            r_ev["emissions"]["total_kg"] + m_ev["kg"],
            delta=0.05,
        )
        # Bicycle manufacturing is tiny
        self.assertLess(m_bike["kg"], m_ice["kg"] * 0.35)
        self.assertIn("icct-lca-2021", {ref["id"] for ref in r_ev["references"]})

    def test_cli_output_prints_expanded_emissions(self):
        with patch_web(FakeWeb()):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                code = cli.main([
                    "estimate", "--distance", "100km", "--country", "CA-QC",
                    "--l100km", "7.5", "--price", "1.60", "--passengers", "3", "--temp", "15C",
                ])
        self.assertEqual(code, 0)
        out = buf.getvalue()
        self.assertIn("per person (3 people):", out)
        self.assertIn("lifecycle:", out)
        self.assertIn("Air      ", out)
        self.assertIn("NOx", out)
        self.assertIn("PM2.5", out)

    def test_audit_regressions_rv_mfg_and_phev_cold_starts(self):
        from drivewell.model import Economy

        # 1. Preset IDs rv-class-a, rv-class-c, cargo-van-diesel use their own glider/lifetime (not car fallback)
        m_car = emissions.manufacturing_co2(economy.manual(mpg=30.0), 100.0)
        m_rva = emissions.manufacturing_co2(economy.from_preset(presets.get("rv-class-a")), 100.0)
        m_rvc = emissions.manufacturing_co2(economy.from_preset(presets.get("rv-class-c")), 100.0)
        m_van = emissions.manufacturing_co2(economy.from_preset(presets.get("cargo-van-diesel")), 100.0)
        self.assertEqual(m_rva["vehicle_kg"], 22000)
        self.assertEqual(m_rvc["vehicle_kg"], 16000)
        self.assertEqual(m_van["vehicle_kg"], 10500)
        self.assertGreater(m_rva["g_per_km"], m_car["g_per_km"] * 3.5)

        # 2. PHEV mixed-leg cold starts count only engine starts after electric_km (not battery-only start at 0 km)
        phev = replace(
            economy.manual(l100km=5.0), hybrid=True,
            plug=Economy("electric", 16.0, 18.0, 17.0, "electricity", tank=10.0),
        )
        with patch_web(FakeWeb()):
            r_phev = trip.plan_trip(trip.TripRequest(
                distance_km=100.0, country="US", region="CA", economy=phev,
                price=4.0, charge_price=0.25, weather=False, hills=False,
                conditions=trip.Conditions(temp_c=10.0, temp_model=True, starts_km=(0.0, 50.0)),
                cold_starts=None,
            ))
            # Compare against a pure ICE car with 2 starts vs 1 start
            r_ice_1 = trip.plan_trip(trip.TripRequest(
                distance_km=100.0, country="US", region="CA", economy=economy.manual(l100km=5.0),
                price=4.0, weather=False, hills=False, cold_starts=1,
                conditions=trip.Conditions(temp_c=10.0, temp_model=True),
            ))
        self.assertAlmostEqual(
            r_phev["emissions"]["pollutants"]["cold_start_nox_g"],
            r_ice_1["emissions"]["pollutants"]["cold_start_nox_g"],
            delta=0.05,
        )


if __name__ == "__main__":
    unittest.main()
