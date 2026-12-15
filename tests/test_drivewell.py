import contextlib
import io
import tempfile
import shutil
import json
import os
import subprocess
import sys
import threading
import time
import unittest
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path
from unittest import mock

from tests.fakes import FakeWeb, patch_web
from drivewell import (api, cli, economy, fuels, http, model, prices, references, refuel, stations, towing, traffic, trip, update,
                      vehicles, volume, web)
from drivewell.model import Conditions, Economy
from drivewell.routing import polyline
from drivewell.routing.base import Segment
from drivewell.units import L_PER_GAL, l100km_to_mpg, money, mpg_to_l100km, parse_quantity

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def civic() -> Economy:
    return economy.from_vehicle(vehicles.Vehicle("100", 2020, "Honda", "Civic", "", "Regular Gasoline", "",
                                                 20.0, 30.0, 25.0, vclass="Compact Cars"))


class UnitsTest(unittest.TestCase):
    def test_mpg_l100km(self):
        self.assertAlmostEqual(mpg_to_l100km(23.5214583), 10.0, places=5)
        self.assertAlmostEqual(l100km_to_mpg(mpg_to_l100km(31.0)), 31.0)

    def test_money(self):
        self.assertEqual(money(1234.5, "USD"), "$1,234.50")
        self.assertEqual(money(10, "NOK"), "10.00 NOK")

    def test_quantities(self):
        self.assertAlmostEqual(parse_quantity("412mi", "distance"), 412 * 1.609344)
        self.assertAlmostEqual(parse_quantity("65 mph", "speed"), 104.60736)
        self.assertAlmostEqual(parse_quantity("3500lb", "weight"), 1587.573295)
        self.assertAlmostEqual(parse_quantity("100", "speed", "metric"), 100)
        self.assertAlmostEqual(parse_quantity("13.5ft", "size"), 4.1148)
        with self.assertRaises(ValueError):
            parse_quantity("100", "speed")  # bare number, units unknown

    def test_volumes(self):
        self.assertEqual(volume.parse("full").resolve(50), 50)
        self.assertTrue(volume.parse("full").to_level)
        self.assertEqual(volume.parse("3/4 tank").resolve(60), 45)
        a = volume.parse("to 1/2")
        self.assertTrue(a.to_level)
        self.assertEqual(a.resolve(60), 30)
        self.assertEqual(volume.parse("50%").resolve(40), 20)
        self.assertAlmostEqual(volume.parse("10gal").resolve(0), 10 * L_PER_GAL)
        self.assertAlmostEqual(volume.parse("8 impgal").resolve(0), 8 * 4.54609)
        self.assertAlmostEqual(volume.parse("8 imperial gallons").resolve(0), 8 * 4.54609)
        self.assertEqual(volume.parse("40L").resolve(0), 40)
        self.assertEqual(volume.parse("30 kWh").resolve(0), 30)
        self.assertEqual(volume.parse("reserve").resolve(80), 10)
        for bad in ("lots", "5/4", "40 furlongs"):
            with self.assertRaises(ValueError):
                volume.parse(bad)

    def test_polyline_round_trip(self):
        pts = [[-71.0589, 42.3601], [-72.6734, 41.7658], [-74.006, 40.7128]]
        back = polyline.decode(polyline.encode(pts))
        for a, b in zip(pts, back):
            self.assertAlmostEqual(a[0], b[0], places=6)
            self.assertAlmostEqual(a[1], b[1], places=6)


class FuelGradeTest(unittest.TestCase):
    def test_aki_to_ron(self):
        self.assertEqual(fuels.aki_to_ron(87), 91.5)

    def test_premium_car_abroad(self):
        premium = fuels.requirement("premium")
        self.assertEqual(fuels.pick("US", premium).id, "US-premium")
        self.assertEqual(fuels.pick("DE", premium).octane_ron, 95)
        self.assertEqual(fuels.pick("JP", premium).id, "JP-highoctane")
        self.assertEqual(fuels.pick("JP", fuels.requirement("regular")).id, "JP-regular")
        kr = fuels.pick("KR", premium)  # nothing reaches 95 RON: best available, caller warns
        self.assertEqual(kr.id, "KR-premium")
        self.assertFalse(premium.accepts(kr))

    def test_named_grade_and_diesel(self):
        self.assertEqual(fuels.pick("DE", fuels.requirement("premium"), "Super Plus").id, "DE-plus")
        self.assertEqual(fuels.pick("FR", fuels.requirement("diesel")).id, "FR-gazole")
        self.assertIn("EN 590", fuels.by_id("DE-diesel").describe())

    def test_every_eu_country_has_grades(self):
        for c in "AT BE BG HR CY CZ DK EE FI FR DE GR HU IE IT LV LT LU MT NL PL PT RO SK SI ES SE".split():
            self.assertTrue(fuels.grades(c), c)


class ModelTest(unittest.TestCase):
    def test_anchors_give_back_the_ratings(self):
        e = civic()
        self.assertAlmostEqual(e.per_100km(model.CITY_ANCHOR_MPH), e.city)
        self.assertAlmostEqual(e.per_100km(model.HWY_ANCHOR_MPH), e.highway)

    def test_speed_costs_fuel(self):
        e = civic()
        self.assertGreater(e.per_100km(80), e.per_100km(70))
        self.assertAlmostEqual(e.per_100km(70) / e.per_100km(60), 27.93 / 24.12, places=3)  # ORNL
        self.assertGreater(e.per_100km(5), e.per_100km(20))  # stop-and-go

    def test_hybrid_suffers_less_in_traffic(self):
        from dataclasses import replace
        e = civic()
        h = replace(e, hybrid=True)
        self.assertLess(h.per_100km(5) / h.city, e.per_100km(5) / e.city)

    def test_heavy_truck_rule(self):
        semi = economy.from_preset(__import__("drivewell.presets", fromlist=["x"]).get("semi"))
        self.assertAlmostEqual(l100km_to_mpg(semi.per_100km(65)), 6.4 - 1.0)  # 0.1 MPG per mph over 55
        self.assertAlmostEqual(l100km_to_mpg(semi.per_100km(55)), 6.4)

    def test_towing_matches_ornl(self):
        t = towing.Trailer("enclosed", 1588)  # 3,500 lb behind a ~4,500 lb SUV
        self.assertAlmostEqual(t.factor(2041, 80), 2.0, delta=0.05)  # ~50% MPG loss at 80 mph
        self.assertAlmostEqual(t.factor(2041, 20), 1.43, delta=0.05)  # ~30% loss in the city

    def test_towing_limits(self):
        self.assertAlmostEqual(towing.limit_kmh("US", "CA"), 88.5)
        self.assertIsNone(towing.limit_kmh("US", "OR"))
        self.assertEqual(towing.limit_kmh("GB", None, motorway=False), 80.5)
        seg = Segment(10, 105, 105, "motorway", country="US", region="CA")
        cond = Conditions(trailer=towing.Trailer("camper", 2000))
        self.assertAlmostEqual(model.cruise_kmh(seg, civic(), cond), 88.5)

    def test_traffic_by_time(self):
        self.assertEqual(traffic.level_at(datetime(2026, 12, 14, 8, 0)), "heavy")  # Monday
        self.assertEqual(traffic.level_at(datetime(2026, 12, 13, 3, 0)), "none")   # Sunday
        urban = [Segment(10, 50, 50, "primary", urban=True)]
        e = civic()
        quiet = model.run(urban, e, Conditions(traffic="none")).fuel
        jam = model.run(urban, e, Conditions(traffic="heavy")).fuel
        self.assertGreater(jam, quiet * 1.5)

    def test_economy_overrides(self):
        e = civic()
        mine = economy.override(e, economy.manual(mpg=31))
        self.assertAlmostEqual(l100km_to_mpg(mine.combined), 31)
        self.assertAlmostEqual(mine.city / mine.highway, e.city / e.highway)
        worse = e.adjusted(-10)
        self.assertAlmostEqual(worse.combined, e.combined / 0.9)
        self.assertAlmostEqual(economy.manual(mpg_imp=50).combined, 282.480936 / 50)


class CarSearchTest(unittest.TestCase):
    def test_part_of_a_name_is_enough(self):
        for text, want in {"330i": "BMW 330i", "f-150": "Ford F150", "civic 2020": "Honda Civic", "chevy bolt": "Chevrolet B", "vw golf": "Volkswagen Golf",
                           "cx5": "Mazda CX-5", "tesla model3": "Tesla Model 3", "land rover def": "Land Rover Defender"}.items():
            hits = vehicles.search(text)
            self.assertTrue(hits and f"{hits[0]['make']} {hits[0]['model']}".startswith(want), (text, hits[:1]))
        self.assertEqual({h["year"] for h in vehicles.search("2020 civic")}, {"2020"})
        self.assertEqual(vehicles.search("qqq") + vehicles.search("2020") + vehicles.search(""), [])

    def test_every_hit_is_in_the_lists(self):
        for h in vehicles.search("1995 toyota") + vehicles.search("ram 1500"):
            self.assertIn(h["model"], vehicles.menu(h["year"], h["make"]))
            self.assertTrue(vehicles.menu(h["year"], h["make"], h["model"]))


class EpaCopyTest(unittest.TestCase):
    """The built-in copy of EPA's data: used when fueleconomy.gov is down, and for 1978-1983."""

    def down(self):
        from drivewell import http as tfhttp
        fake = FakeWeb()
        real, self.epa_calls = fake.get_json, []

        def get_json(url, params=None, **k):
            if "/ws/rest/" in url:
                self.epa_calls.append(url)
                raise tfhttp.FetchError("www.fueleconomy.gov dropped the connection")
            return real(url, params, **k)
        fake.get_json = get_json
        return patch_web(fake)

    def test_falls_back_when_the_site_is_down(self):
        with self.down():
            v, _ = vehicles.find_vehicle(2020, "Honda", "Civic 4Dr", "Automatic (AV-S7), 4 cyl, 2.0 L")
            self.assertEqual((v.mpg_city, v.mpg_highway, v.mpg_combined, v.fuel_type), (29, 37, 32, "Regular Gasoline"))
            self.assertEqual(len(self.epa_calls), 1)  # one failure, then straight to the copy
            r = trip.plan_trip(cli.build_request(cli._parser().parse_args(
                ["estimate", "Boston, MA", "New York, NY", "--car", "2020 Honda Civic 4Dr", "--option", "Automatic (AV-S7), 4 cyl, 2.0 L", "--units", "us"])))
        c = r["consumption"]
        self.assertEqual((c["city"], c["highway"], c["rated"], c["split"]), (29, 37, 32, "rated"))
        self.assertIn("copy of EPA's data dated 2025-01-27", c["details"])
        self.assertTrue(any("can't be reached" in n for n in r["notes"]))
        self.assertIn("epa-copy-full", {x["id"] for x in r["references"]})

    def test_old_ratings_are_on_todays_method(self):
        with patch_web(FakeWeb()):
            make, model = vehicles.split_make(1978, "Chevy Camaro")
            opts = vehicles.options(1978, make, model)
            self.assertEqual(len({o["text"] for o in opts}), len(opts))
            # lab results 16.6151 city / 23.7318 highway in EPA's 78FG.DAT; 17/24 would be the old, higher numbers
            v = next(v for v in (vehicles.get_vehicle(o["value"]) for o in opts) if v.variant.startswith("Automatic") and v.mpg_city == 13)
            self.assertEqual(round(1 / (0.003259 + 1.1805 / 16.6151)), 13)
            self.assertEqual(round(1 / (0.001376 + 1.3466 / 23.7318)), 17)
            self.assertEqual(v.year, 1978)
            econ = economy.from_vehicle(v)
        self.assertIn("converted", econ.source)
        self.assertIn("epa-label-method", econ.references)

    def test_1984_to_2007_say_they_are_restated(self):
        self.assertIn("restated by EPA", economy.rating_source(1995))
        self.assertEqual(economy.rating_source(2015), "EPA rating")

    def test_variants_are_distinguishable(self):
        with self.down():
            for year, make in ((2026, "Ford"), (1985, "Ford"), (1980, "Chevrolet")):
                for m in vehicles.models(year, make):
                    texts = [o["text"] for o in vehicles.options(year, make, m)]
                    self.assertEqual(len(set(texts)), len(texts), (year, make, m))

    def test_old_make_names(self):
        with self.down():
            self.assertEqual(vehicles.split_make(1979, "Mercury Cougar")[0], "Lincoln-Mercury")
            self.assertEqual(vehicles.split_make(1980, "Nissan 280ZX")[0], "Datsun")
            self.assertEqual(vehicles.split_make(1984, "AMC Eagle")[0], "American Motors Corporation")
            self.assertEqual(vehicles.split_make(2020, "Nissan Altima")[0], "Nissan")

    def test_hydrogen_cars_are_refused(self):
        with self.assertRaises(ValueError):
            economy.from_vehicle(vehicles.Vehicle("1", 2022, "Toyota", "Mirai", "", "Hydrogen", "FCV", 76, 71, 74))


class EconomyTextTest(unittest.TestCase):
    def plan(self, *extra):
        with patch_web(FakeWeb()), mock.patch("sys.stdin.isatty", return_value=False):
            return trip.plan_trip(cli.build_request(cli._parser().parse_args(["estimate", "Boston, MA", "New York, NY", *extra])))

    def test_says_which_figure_is_used(self):
        c_metric = self.plan("--car", "2020 Honda Civic 4Dr")["consumption"]
        self.assertEqual(c_metric["unit"], "L/100 km")
        self.assertIn("L/100 km", c_metric["figures"])
        c = self.plan("--car", "2020 Honda Civic 4Dr", "--units", "us")["consumption"]
        self.assertEqual(c["figures"], "20 city / 30 highway / 25 combined MPG")
        self.assertTrue(self.plan("--car", "2020 Honda Civic 4Dr")["tank"]["capacity_assumed"])
        self.assertEqual(c["details"], "EPA rating")
        self.assertIn(f"{c['value']:g} MPG on this trip", c["used"])

    def test_user_figure_names_what_it_replaces(self):
        c = self.plan("--car", "2020 Honda Civic 4Dr", "--mpg", "28", "--units", "us")["consumption"]
        self.assertEqual(c["rated"], 28)
        self.assertIn("replaces 25 MPG, EPA rating", c["details"])
        self.assertIn("estimated from the combined figure", c["details"])

    def test_electric_cars_do_better_in_the_city(self):
        e = economy.manual(kwh100km=18)
        self.assertLess(e.city, e.combined)
        self.assertGreater(e.highway, e.combined)
        with self.assertRaises(ValueError):
            economy.override(e, economy.manual(mpg=30))


class TemperatureTest(unittest.TestCase):
    """Cold weather and short trips."""

    @staticmethod
    def use(econ, km, temp_f=None, mph=19.6, starts=(0.0,), exact=False):
        temp = None if temp_f is None else (temp_f - 32) / 1.8
        seg = Segment(km, mph * 1.609344, road_class="residential")
        return model.run([seg], econ, Conditions(traffic="none", temp_c=temp, starts_km=starts, exact_starts=exact)).fuel

    def test_gasoline_cold_loss_matches_doe(self):
        # DOE: about 15% lower MPG at 20 F than at 77 F in city driving; a city test drive is 7.5 miles
        loss = 1 - self.use(civic(), 12.07, 77) / self.use(civic(), 12.07, 20)
        self.assertGreater(loss, 0.10)
        self.assertLess(loss, 0.20)

    def test_short_trips_cost_more_per_mile(self):
        per_km = [round(self.use(civic(), km, 20) / km, 9) for km in (3, 8, 15, 50, 300)]
        self.assertEqual(per_km, sorted(per_km, reverse=True))
        self.assertGreater(per_km[1] / per_km[-1], 1.15)

    def test_long_highway_trips_barely_change(self):
        cold, mild = self.use(civic(), 500, 20, mph=65), self.use(civic(), 500, None, mph=65)
        self.assertLess(cold / mild - 1, 0.02)

    def test_the_rating_survives_typical_starts(self):
        # With the starts EPA assumes (0.33 per 4.1 miles, 76% at 75 F and 24% at 20 F) the city rating comes back.
        from drivewell import temperature
        start = 0.76 * temperature.warmup_km(1e3, temperature.F(75)) + 0.24 * temperature.warmup_km(1e3, temperature.F(20))
        self.assertAlmostEqual(temperature.rating_allowance()[0], 0.33 / (4.1 * 1.609344) * start)
        warm = self.use(civic(), 100, starts=(), exact=True)
        self.assertAlmostEqual(warm * (1 + temperature.rating_allowance()[0]), self.use_rated(civic(), 100), delta=0.01 * warm)

    @staticmethod
    def use_rated(econ, km):
        return econ.per_100km(19.6) * km / 100

    def test_hybrid_and_ev_follow_aaa(self):
        from dataclasses import replace
        from drivewell import temperature
        ev = economy.manual(kwh100km=18)
        for econ, city, highway in ((ev, 0.425, 0.254), (replace(civic(), hybrid=True), 0.326, 0.052)):
            cold = temperature.at_temperature(econ, temperature.F(20))
            self.assertAlmostEqual(1 - econ.city / cold.city, city)
            self.assertAlmostEqual(1 - econ.highway / cold.highway, highway)
            self.assertAlmostEqual(temperature.at_temperature(econ, temperature.F(75)).city, econ.city)
        self.assertFalse(temperature.has_warmup(ev))

    def test_warmup_never_shrinks_with_distance(self):
        from drivewell import temperature
        for t in (-10, 0, 20, 30):
            xs = [temperature.warmup_km(km, t) for km in range(0, 60)]
            self.assertEqual(xs, sorted(xs))
        self.assertGreater(temperature.warmup_km(8, -10), temperature.warmup_km(8, 20))

    def plan(self, *argv):
        with patch_web(FakeWeb()):
            return trip.plan_trip(cli.build_request(cli._parser().parse_args(["estimate", *argv])))

    def test_many_short_trips(self):
        base = ["--mpg", "30", "--country", "US-MA", "--price", "3", "--distance", "100mi", "--temp", "20F"]
        one, twenty = self.plan(*base), self.plan(*base, "--cold-starts", "20")
        self.assertGreater(twenty["cost"]["estimate"], one["cost"]["estimate"] * 1.1)
        self.assertEqual(twenty["conditions"]["cold_starts"], 20)
        self.assertEqual(twenty["conditions"]["temperature"], "-7°C")
        self.assertTrue(any("rough estimate" in n for n in self.plan(*base[:-4], "--distance", "2mi")["notes"]))

    def test_round_trip_has_two_cold_starts(self):
        r = self.plan("Boston, MA", "New York, NY", "--mpg", "30", "--round-trip", "--cold-starts", "2")
        self.assertEqual(self.plan("Boston, MA", "New York, NY", "--mpg", "30", "--round-trip")["conditions"]["cold_starts"], 2)
        self.assertEqual(r["conditions"]["cold_starts"], 2)
        self.assertIn("emep-cold-start", {x["id"] for x in r["references"]})

    def test_parse_temperature(self):
        from drivewell.units import parse_temperature
        self.assertAlmostEqual(parse_temperature("14F"), -10)
        self.assertEqual(parse_temperature("-5C"), -5)
        self.assertAlmostEqual(parse_temperature("50", "us"), 10)
        for bad in ("cold", "20", "500F"):
            with self.assertRaises(ValueError):
                parse_temperature(bad)

    def test_negative_temperature_on_the_command_line(self):
        out = io.StringIO()
        with patch_web(FakeWeb()), contextlib.redirect_stdout(out):
            self.assertEqual(cli.main(["--distance", "10km", "--country", "DE", "--l100km", "6", "--price", "1.8", "--temp", "-5C"]), 0)
        self.assertIn("-5°C", out.getvalue())


class WeatherTest(unittest.TestCase):
    """Temperatures looked up along the way, and the switch that turns the whole adjustment off."""
    TRIP = ["Boston, MA", "New York, NY", "--price", "3"]
    EV = ["--kwh100km", "18"]

    def plan(self, *argv, web=None):
        with patch_web(web or FakeWeb()):
            return trip.plan_trip(cli.build_request(cli._parser().parse_args(["estimate", *argv])))

    @staticmethod
    def day(n, clock="07:00"):
        from datetime import date, timedelta
        return f"{date.today() + timedelta(days=n)} {clock}"

    def test_hour_by_hour_from_the_start_time(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo
        when = self.day(2)
        r = self.plan(*self.TRIP, "--mpg", "30", "--depart", when, "--temp", "weather", "--units", "metric")
        utc = datetime.fromisoformat(when).replace(tzinfo=ZoneInfo("America/New_York")).astimezone(ZoneInfo("UTC")).hour
        rows = r["weather"]
        self.assertEqual(rows[0]["time"], when.replace(" ", "T"))
        self.assertEqual([x["temperature"] for x in rows[:3]], [f"{utc - 10 + i}°C" for i in range(3)])
        self.assertEqual(rows[0]["distance"], 0)
        self.assertEqual(rows[-1]["distance"], r["distance"])
        self.assertEqual([x["distance"] for x in rows], sorted(x["distance"] for x in rows))
        self.assertIn("forecast", r["conditions"]["weather"])
        self.assertIn("open-meteo", {x["id"] for x in r["references"]})

    def test_places_come_in_travel_order(self):
        r = self.plan("Chicago, IL", "Denver, CO", "--mpg", "30", "--price", "3", "--depart", self.day(1), "--temp", "weather")
        seen = list(dict.fromkeys(x["where"] for x in r["weather"]))
        self.assertEqual(seen, ["US-IL", "US-IA", "US-NE", "US-CO"])
        self.assertEqual([g["region"] for g in r["regions"]], ["IL", "IA", "NE", "CO"])

    def test_leaving_in_the_cold_hours_uses_more(self):
        cold = self.plan(*self.TRIP, *self.EV, "--traffic", "light", "--depart", self.day(2, "19:00"), "--temp", "weather")
        warm = self.plan(*self.TRIP, *self.EV, "--traffic", "light", "--depart", self.day(2, "14:00"), "--temp", "weather")
        self.assertGreater(cold["energy"]["amount"], warm["energy"]["amount"] * 1.05)

    def test_without_a_start_time_uses_todays_average(self):
        r = self.plan(*self.TRIP, *self.EV, "--temp", "weather", "--units", "metric")
        self.assertEqual({x["temperature"] for x in r["weather"]}, {"2°C"})   # the mean, 1.5
        self.assertIsNone(r["weather"][0]["clock"])
        self.assertTrue(any("--depart" in n for n in r["notes"]))

    def test_far_ahead_uses_typical_weather(self):
        web = FakeWeb()
        r = self.plan(*self.TRIP, *self.EV, "--depart", self.day(60), "--temp", "weather", web=web)
        asked = [p for u, p in web.calls if "archive" in u]
        self.assertEqual(len(asked), 5)
        self.assertEqual(len({p["start_date"][:4] for p in asked}), 5)
        self.assertTrue(any("too far ahead" in n for n in r["notes"]))
        self.assertIn("era5", {x["id"] for x in r["references"]})

    def test_past_trips(self):
        web = FakeWeb()
        self.assertIn("that day", self.plan(*self.TRIP, *self.EV, "--depart", self.day(-400), "--temp", "weather", web=web)["conditions"]["weather"])
        self.assertEqual(sum("archive" in u for u, _ in web.calls), 1)

    def test_only_rough_places_are_sent(self):
        web = FakeWeb()
        self.plan(*self.TRIP, *self.EV, "--round-trip", "--depart", self.day(1), "--temp", "weather", web=web)
        (params,) = [p for u, p in web.calls if "open-meteo" in u]
        spots = list(zip(params["latitude"].split(","), params["longitude"].split(",")))
        self.assertEqual(len(spots), len(set(spots)))
        self.assertTrue(all(len(x.partition(".")[2]) <= 2 for s in spots for x in s))

    def test_looked_up_unless_told_otherwise(self):
        usual = self.plan(*self.TRIP, *self.EV)
        self.assertTrue(usual["weather"])
        self.assertEqual(usual["energy"], self.plan(*self.TRIP, *self.EV, "--temp", "weather")["energy"])
        self.assertFalse(self.plan(*self.TRIP, *self.EV, "--temp", "mild")["weather"])
        # with no place to look up, or no use for it, it's left out without a fuss
        nowhere = self.plan("--distance", "50mi", "--country", "US-MA", "--mpg", "30", "--price", "3")
        self.assertIsNone(nowhere["conditions"]["temperature"])
        off = self.plan(*self.TRIP, *self.EV, "--temp-model", "off")
        self.assertFalse(off["weather"] or any("aren't used" in n for n in off["notes"]))

    def test_service_down_falls_back_to_mild(self):
        from drivewell import http as tfhttp

        class Down(FakeWeb):
            def weather(self, url, params):
                raise tfhttp.FetchError("api.open-meteo.com did not answer")
        r = self.plan(*self.TRIP, *self.EV, "--temp", "weather", web=Down())
        self.assertEqual(r["energy"], self.plan(*self.TRIP, *self.EV, "--temp", "mild")["energy"])
        self.assertTrue(any("couldn't look up the weather" in n for n in r["notes"]))
        self.assertEqual(r["weather"], [])

    def test_driving_around_one_place(self):
        r = self.plan("Boston, MA", "--distance", "50mi", "--cold-starts", "10", "--mpg", "30", "--price", "3",
                      "--depart", self.day(1), "--temp", "weather")
        self.assertEqual(r["regions"][0]["region"], "MA")
        self.assertTrue(r["weather"])
        with self.assertRaisesRegex(ValueError, "needs a place"):
            self.plan("--distance", "50mi", "--country", "US-MA", "--mpg", "30", "--price", "3", "--temp", "weather")

    def test_switch_turns_everything_off(self):
        base = ["Boston, MA", "--distance", "5mi", "--mpg", "30", "--price", "3", "--units", "us"]
        off = self.plan(*base, "--temp-model", "off")
        self.assertEqual(off["conditions"]["warmup_fuel"], 0)
        self.assertAlmostEqual(off["consumption"]["value"], 30, places=1)
        self.assertLess(off["energy"]["amount"], self.plan(*base)["energy"]["amount"])
        web = FakeWeb()
        ignored = self.plan(*self.TRIP, *self.EV, "--temp", "weather", "--temp-model", "off", web=web)
        self.assertFalse(any("open-meteo" in u for u, _ in web.calls))
        self.assertFalse(ignored["conditions"]["temp_model"])
        self.assertTrue(any("adjustment is off" in n for n in ignored["notes"]))
        self.assertFalse(any("mild weather" in n for n in ignored["notes"]))

    def test_constant_weather_matches_a_typed_temperature(self):
        class Steady(FakeWeb):
            def weather(self, url, params):
                data = super().weather(url, params)
                for row in data if isinstance(data, list) else [data]:
                    row["hourly"]["temperature_2m"] = [-5.0] * len(row["hourly"]["time"])
                return data
        for car in (self.EV, ["--mpg", "30"]):
            base = [*self.TRIP, *car, "--depart", self.day(1)]
            self.assertEqual(self.plan(*base, "--temp", "weather", web=Steady())["energy"], self.plan(*base, "--temp", "23F")["energy"])

    def test_printed_table(self):
        out = io.StringIO()
        with patch_web(FakeWeb()), contextlib.redirect_stdout(out):
            self.assertEqual(cli.main([*self.TRIP, "--mpg", "30", "--depart", self.day(1), "--temp", "weather"]), 0)
        self.assertIn("Weather data by Open-Meteo.com", out.getvalue())
        self.assertRegex(out.getvalue(), r"07:00 +0 km +US-MA")


class EmissionsTest(unittest.TestCase):
    def plan(self, *argv):
        with patch_web(FakeWeb()):
            return trip.plan_trip(cli.build_request(cli._parser().parse_args(["estimate", *argv])))

    def test_fuel_factors_agree_with_epa(self):
        from drivewell import emissions
        for kind, grams in (("gasoline", 8887), ("diesel", 10180)):
            self.assertAlmostEqual(emissions.FUELS[kind][0] * 3785.411784 / grams, 1, delta=0.025)
        for exhaust, total in (emissions.FUELS[k] for k in ("gasoline", "diesel", "lpg", "cng")):
            self.assertTrue(1.05 < total / exhaust < 1.35)

    def test_gasoline_trip(self):
        r_metric = self.plan("--distance", "100mi", "--country", "US-MA", "--mpg", "25", "--price", "3", "--temp-model", "off")
        self.assertAlmostEqual(r_metric["emissions"]["exhaust_per_distance"], 220, delta=2)
        r = self.plan("--distance", "100mi", "--country", "US-MA", "--mpg", "25", "--price", "3", "--temp-model", "off", "--units", "us")
        self.assertAlmostEqual(r["emissions"]["exhaust_kg"], 4 * 3.785411784 * 2.33955, places=1)   # 4 gallons
        self.assertAlmostEqual(r["emissions"]["exhaust_per_distance"], 354, delta=2)
        self.assertGreater(r["emissions"]["total_kg"], r["emissions"]["exhaust_kg"])
        self.assertIn("desnz-2026", {x["id"] for x in r["references"]})

    def test_electricity_depends_on_the_place(self):
        base = ["--distance", "100km", "--kwh100km", "20", "--price", "0.3", "--temp-model", "off", "--country"]
        co2 = {c: self.plan(*base, c)["emissions"] for c in ("US-WA", "US-WV", "FR", "IN", "ZZ")}
        self.assertEqual(co2["FR"]["exhaust_kg"], 0)
        self.assertLess(co2["FR"]["total_kg"], co2["IN"]["total_kg"] / 5)
        self.assertLess(co2["US-WA"]["total_kg"], co2["US-WV"]["total_kg"] / 3)
        self.assertAlmostEqual(co2["US-WV"]["total_kg"], 20 * 0.9363 / (1 - 0.042), places=1)
        self.assertIn("world average", co2["ZZ"]["grids"][0]["what"])

    def test_every_state_and_the_route_split(self):
        from drivewell import emissions, prices
        states = {s for names in prices._REGIONS.values() for s in names.split()}
        for s in states:
            self.assertNotIn("average", emissions.grid("US", s).what, s)
        r = self.plan("Boston, MA", "New York, NY", "--kwh100km", "18", "--price", "0.3")
        self.assertEqual([g["where"] for g in r["emissions"]["grids"]], ["US-MA", "US-CT", "US-NY"])

    def test_renewable_diesel(self):
        from drivewell import emissions, fuels
        hvo, plain = fuels.by_id("DE-xtl"), fuels.by_id("DE-diesel")
        self.assertLess(emissions.fuel_factors("diesel", hvo)[1], emissions.fuel_factors("diesel", plain)[1] / 4)


class ElectricRangeTest(unittest.TestCase):
    TRIP = ["Chicago, IL", "Denver, CO", "--car", "2020 Tesla Model 3", "--price", "0.3", "--no-stations"]
    plan = EmissionsTest.plan

    def test_range_falls_in_the_cold_more_than_efficiency(self):
        mild, cold = self.plan(*self.TRIP, "--temp", "75F", "--units", "us"), self.plan(*self.TRIP, "--temp", "20F", "--units", "us")
        self.assertEqual(mild["tank"]["range"]["rated"], 250)
        drop = 1 - cold["tank"]["range"]["here"] / mild["tank"]["range"]["here"]
        use = 1 - mild["energy"]["amount"] / cold["energy"]["amount"]
        self.assertGreater(drop, use + 0.02)
        self.assertGreater(len(cold["fills"]), len(mild["fills"]))
        self.assertTrue(any("less usable charge" in n for n in cold["notes"]))

    def test_old_battery_and_charging_limit(self):
        new = self.plan(*self.TRIP)
        old = self.plan(*self.TRIP, "--battery-health", "80%")
        self.assertAlmostEqual(old["tank"]["range"]["here"] / new["tank"]["range"]["here"], 0.8, places=2)
        limited = self.plan(*self.TRIP, "--charge-to", "80%")
        self.assertTrue(limited["fills"])
        self.assertTrue(all(f["level_after_share"] <= 0.801 for f in limited["fills"]))
        self.assertGreaterEqual(min(f["level_before_share"] for f in limited["fills"]), 0.124)
        self.assertFalse(limited["tank"]["warnings"])
        for bad in (["--battery-health", "5"], ["--battery-health", "x"], ["--charge-to", "10%"]):
            with self.assertRaises(ValueError):
                self.plan(*self.TRIP, *bad)

    def test_fuel_cars_have_no_battery(self):
        r = self.plan("Boston, MA", "New York, NY", "--mpg", "30", "--price", "3", "--battery-health", "90")
        self.assertIsNone(r["tank"]["range"])
        self.assertTrue(any("only apply to electric" in n for n in r["notes"]))

    def test_wording(self):
        out = io.StringIO()
        with patch_web(FakeWeb()), contextlib.redirect_stdout(out):
            cli.main([*self.TRIP, "--start-fuel", "1/8"])
        text = out.getvalue()
        self.assertIn("Battery ", text)
        self.assertIn("none from the car", text)
        self.assertNotRegex(text, "fuel station|tank runs|fuel burned|at the pump")


@unittest.skipUnless(shutil.which("node"), "needs node")
class PageScriptTest(unittest.TestCase):
    """Runs the web page's script, so mistakes a syntax check can't see are caught."""

    def test_results_render(self):
        import subprocess
        from datetime import date, timedelta
        when = f"{date.today() + timedelta(days=2)}T07:30"
        ev = {"stops": ["Chicago, IL", "Denver, CO"], "vehicle_id": "200", "price": 0.3, "depart": when, "temp": "weather",
              "battery_health": "90", "charge_to": "80%", "no_stations": True}
        gas = {"stops": ["Boston, MA", "New York, NY"], "mpg": 30, "temp_model": "off"}
        with tempfile.TemporaryDirectory() as tmp:
            files = []
            spots = [(41.8781 - 2.1389 * i / 30, -87.6298 - 17.3605 * i / 30, {"name": f"C{i}", "socket:type2_combo:output": "150 kW"}) for i in range(1, 30)]
            for i, body in enumerate((ev, gas, {**ev, "no_stations": False, "stations": "all"})):
                with patch_web(FakeWeb(stations=spots if i == 2 else None)):
                    answer = api.estimate(body)
                files.append(Path(tmp) / f"{i}.json")
                files[-1].write_text(json.dumps(answer))
            here = Path(__file__).parent
            page = here.parent / "drivewell" / "static" / "index.html"
            done = subprocess.run(["node", here / "page_check.js", page, *files[:2]], capture_output=True, text=True, timeout=60)
            on_map = subprocess.run(["node", here / "page_check.js", "--map", page, files[2]], capture_output=True, text=True, timeout=60)
        self.assertEqual((on_map.returncode, on_map.stdout), (0, "map ok\n"), on_map.stderr)
        alone = subprocess.run(["node", here / "page_check.js", "--offline", page], capture_output=True, text=True, timeout=60)
        self.assertEqual((alone.returncode, alone.stdout), (0, "offline ok\n"), alone.stderr)
        self.assertEqual(done.returncode, 0, done.stderr)
        shown_ev, shown_gas, sent = done.stdout.split("-----\n")
        for text in ("Charging stops", "suggested", "Charger speed", "Your car's top charging speed", "Weather along the way", "Charging", "Wind and rain", "Speeds driven", "on a full charge", "none from the car", "Battery"):
            self.assertIn(text, shown_ev)
        self.assertIn("from the exhaust", shown_gas)
        for text in ("Which fuel to buy", "87 AKI, the octane number on US", "87 AKI = 91 RON", "up to 10% ethanol", "without a fill-up", "Add a fill-up"):
            self.assertIn(text, shown_gas)
        self.assertNotRegex(done.stdout, r"\[object|undefined|NaN|\bnull\b")
        self.assertEqual(json.loads(sent)["charge_to"], "80%")


class ResistanceTest(unittest.TestCase):
    """Hills, wind, rain and air density."""
    EV = ["Chicago, IL", "Denver, CO", "--car", "2020 Tesla Model 3", "--price", "0.3", "--no-stations"]
    GAS = ["Chicago, IL", "Denver, CO", "--mpg", "30", "--price", "3"]

    def plan(self, *argv, **web):
        with patch_web(FakeWeb(**web)):
            return trip.plan_trip(cli.build_request(cli._parser().parse_args(["estimate", *argv])))

    def shares(self, r):
        return {row["cause"].split(" ")[0]: row["share"] for row in r["effects"]["rows"]}

    def test_level_road_changes_nothing(self):
        for trip_args in (self.EV, self.GAS):
            flat, off = self.plan(*trip_args, "--temp", "mild"), self.plan(*trip_args, "--temp", "mild", "--hills", "off")
            self.assertAlmostEqual(flat["energy"]["amount"], off["energy"]["amount"], places=2)
            self.assertEqual(flat["effects"]["rows"], [])
            self.assertIsNone(off["effects"])

    def test_net_climb_costs_its_energy(self):
        up = self.plan(*self.EV, height=lambda km, total: 500 * km / total)
        level = self.plan(*self.EV)
        from drivewell import resistance
        joules = resistance.LOADS[("car", "electric")][0] * 9.81 * 500
        self.assertAlmostEqual(self.shares(up)["hills"] * level["energy"]["amount"], joules / 1e6 * resistance.KWH_PER_MJ, delta=0.4)
        self.assertEqual(up["effects"]["climb"], "500 m")

    def test_up_and_down_costs_something_but_less_than_the_climb(self):
        import math
        hills = lambda km, total: 300 * (1 - math.cos(km / 8 * 2 * math.pi)) / 2      # 300 m up and down every 8 km
        for args in (self.EV, self.GAS):
            share = self.shares(self.plan(*args, height=hills))["hills"]
            self.assertTrue(0.02 < share < 0.6, share)

    def test_thin_air_saves_fuel(self):
        high = self.shares(self.plan(*self.GAS, height=lambda km, total: 2000.0))
        self.assertTrue(-0.15 < high["air"] < -0.05, high)     # JRC: up to 6.7% on a slower cycle

    def test_headwind_tailwind_and_rain(self):
        base = [*self.EV, "--temp", "weather", "--depart", "2026-12-14 08:00"]   # driving west
        west, east = self.shares(self.plan(*base, wind=(10, 270))), self.shares(self.plan(*base, wind=(10, 90)))
        self.assertGreater(west["wind"], 0.1)
        self.assertLess(east["wind"], -0.08)
        self.assertGreater(west["wind"], -east["wind"])   # a headwind costs more than the same tailwind saves
        north = self.shares(self.plan(*base, wind=(10, 0)))
        self.assertLess(abs(north.get("wind", 0)), 0.06)
        wet = self.plan(*base, rain=5.0)
        self.assertTrue(0.02 < self.shares(wet)["wet"] < 0.12)
        self.assertIn("rain", wet["weather"][0]["sky"])

    def test_bridges_are_not_valleys(self):
        from drivewell import resistance
        line, cum = [[0.0, 0.0], [0.09, 0.0]], [0.0, 10.0]
        valley = [(i / 4, 0.0 if 4 < i / 4 < 6 else 200.0) for i in range(41)]
        self.assertGreater(resistance.build_path(line, cum, 10.0, valley).climb_m, 80)
        self.assertLess(resistance.build_path(line, cum, 10.0, valley, [(4.0, 6.0)]).climb_m, 5)

    def test_no_heights(self):
        from drivewell.http import FetchError
        def down(km, total):
            raise FetchError("down")
        r = self.plan(*self.GAS, height=down)
        self.assertTrue(any("level road is assumed" in n for n in r["notes"]))


class ChargingTest(unittest.TestCase):
    EV = ResistanceTest.EV
    plan = ResistanceTest.plan
    LINE = lambda self, share, **tags: (41.8781 + (39.7392 - 41.8781) * share, -87.6298 + (-104.9903 + 87.6298) * share, tags)

    def test_time_on_the_plug(self):
        from drivewell import charging
        slow, fast = charging.minutes(10, 64, 80, 250, 50), charging.minutes(10, 64, 80, 250, 350)
        self.assertGreater(slow, 2 * fast)
        self.assertAlmostEqual(slow, 54 / 50 * 60, delta=1)
        self.assertGreater(charging.minutes(64, 80, 80, 250, 350), 0.5 * fast)   # the last fifth is slow
        self.assertEqual(charging.peak_kw(2023, "Chevrolet", "Bolt EV"), 55)
        self.assertIsNone(charging.peak_kw(2023, "Nobody", "Nothing"))

    def test_trip_time_price_and_limit(self):
        r = self.plan(*self.EV)
        ch = r["charging"]
        self.assertEqual(ch["minutes"], sum(f["minutes"] for f in r["fills"]))
        self.assertGreater(ch["total_s"], r["duration_s"] + ch["minutes"] * 60)
        self.assertTrue(all(f["level_after_share"] <= 0.801 for f in r["fills"]))
        self.assertTrue(all(f["unit_price"] == 0.54 for f in r["fills"]))
        self.assertAlmostEqual(r["cost"]["estimate"], r["energy"]["amount"] * 0.3 + sum(f["bought"] for f in r["fills"]) * 0.24, delta=0.1)
        self.assertIn("paren-2026", {x["id"] for x in r["references"]})
        own = self.plan(*self.EV, "--charge-price", "0.40", "--charge-kw", "60")
        self.assertTrue(all(f["unit_price"] == 0.40 for f in own["fills"]))
        self.assertGreater(own["charging"]["minutes"], 2 * ch["minutes"])

    def test_public_prices(self):
        for c in "US CA GB AU NZ DE FR NL CH NO".split():
            self.assertIn(prices.public_charging(c).reference, references.REFERENCES, c)
        self.assertIsNone(prices.public_charging("ZZ"))

    def test_charger_speed_from_the_map(self):
        st = lambda **t: stations.Station("n/1", "x", 0, 0, 0, 0, {k.replace("__", ":"): v for k, v in t.items()})
        self.assertEqual(st(socket__type2_combo="4", socket__type2_combo__output="150 kW").dc_kw, 150)
        self.assertEqual(st(socket__chademo="1").dc_kw, 150)
        self.assertEqual(st(socket__type2="2", socket__type2__output="22 kW").dc_kw, 0)
        self.assertEqual(st(socket__type1="2").dc_kw, 0)
        self.assertEqual(st(socket__nacs__output="250000 W").dc_kw, 250)
        self.assertIsNone(st(name="somewhere").dc_kw)
        self.assertFalse(st(access="private").sells(fuels.requirement("electricity")))

    def test_slow_and_other_makes_chargers_are_skipped(self):
        fast = {"socket:type2_combo": "4", "socket:type2_combo:output": "150 kW"}
        every = [i / 40 for i in range(1, 40)]
        mixed = [self.LINE(s, name="Slow", **{"socket:type2": "2"}) for s in every] + [self.LINE(s + 0.004, name="Fast", **fast) for s in every]
        args = [a for a in self.EV if a != "--no-stations"]
        r = self.plan(*args, stations=mixed)
        self.assertEqual({f["at"] for f in r["fills"]}, {"Fast"})
        bmw = ["Chicago, IL", "Denver, CO", "--kwh100km", "16", "--tank", "60kWh", "--price", "0.3"]
        tesla_only = [self.LINE(s, name="Tesla Supercharger") for s in every]
        both = self.plan(*bmw, stations=tesla_only + [self.LINE(s + 0.004, name="Fast", **fast) for s in every])
        self.assertEqual({f["at"] for f in both["fills"]}, {"Fast"})
        only = self.plan(*bmw, stations=tesla_only)
        self.assertTrue(only["fills"])
        self.assertTrue(any("adapter" in n for n in only["notes"]))

    def test_battery_gains_charge_downhill(self):
        prof = refuel.Profile([0, 10, 20, 30], [0, 8, 3, 6])
        self.assertEqual(prof.between(0, 30), 6)
        self.assertEqual(prof.need(0, 30), 8)
        self.assertEqual(prof.need(10, 30), 0)
        plan = refuel.simulate(prof, 10, 7, 0, [], lambda km: (None, {}), str)
        self.assertTrue(any("runs dry" in w for w in plan.warnings))


class OwnStopsTest(unittest.TestCase):
    """Stops you choose, with the rest of the trip planned around them."""
    EV = ["Chicago, IL", "Denver, CO", "--car", "2020 Tesla Model 3", "--price", "0.3"]
    LINE = ChargingTest.LINE
    plan = ResistanceTest.plan

    def chargers(self):
        tag = lambda kw: {"socket:type2_combo": "4", "socket:type2_combo:output": f"{kw} kW"}
        return ([self.LINE(i / 40, name=f"Quick {i}", **tag(150)) for i in range(1, 40)]
                + [self.LINE(i / 40 + 0.006, name=f"Ultra {i}", **tag(300)) for i in range(1, 40, 2)])

    def test_your_stop_stays_and_the_rest_is_planned_around_it(self):
        every = self.plan(*self.EV, "--stations", "all", stations=self.chargers())
        self.assertEqual([s["n"] for s in every["stations"]], list(range(1, len(every["stations"]) + 1)))
        choice = next(s for s in every["stations"] if s["name"] == "Quick 5")
        for where in (f"station {choice['n']}", choice["id"]):
            r = self.plan(*self.EV, "--fill", f"{where}=to 70%;50kW", stations=self.chargers())
            mine = [f for f in r["fills"] if not f["suggested"]]
            self.assertEqual([(f["at"], f["yours"], f["charger_kw"], f["charger_kw_source"]) for f in mine], [("Quick 5", 0, 50, "yours")])
            self.assertAlmostEqual(mine[0]["level_after_share"], 0.7, places=2)
            self.assertTrue(any(f["suggested"] for f in r["fills"]))
            self.assertEqual(r["tank"]["warnings"], [])
            self.assertEqual([f["distance"] for f in r["fills"]], sorted(f["distance"] for f in r["fills"]))
        only = self.plan(*self.EV, "--fill", "station 5", "--no-suggest", stations=self.chargers())
        self.assertEqual(len(only["fills"]), 1)
        self.assertTrue(only["tank"]["warnings"])

    def test_automatic_amount(self):
        r = self.plan("Chicago, IL", "Denver, CO", "--mpg", "30", "--price", "3", "--tank", "14gal", "--no-stations", "--fill", "800mi")
        mine = next(f for f in r["fills"] if not f["suggested"])
        self.assertAlmostEqual(mine["level_before_share"] + mine["bought_share"], mine["level_after_share"], places=2)
        self.assertEqual((r["fills"][-1]["yours"], r["tank"]["warnings"]), (0, []))
        short = self.plan("Boston, MA", "New York, NY", "--mpg", "30", "--price", "3", "--no-stations", "--charge-at", "100mi", "--units", "us")
        self.assertEqual([(f["where"], f["level_after_share"]) for f in short["fills"]], [("100 mi", 1.0)])

    def test_charger_speed_changes_the_time_and_the_suggestions(self):
        fast = self.plan(*self.EV, "--min-charger-kw", "250", stations=self.chargers())
        self.assertTrue(fast["fills"] and all(f["charger_kw"] == 300 for f in fast["fills"]))
        none = self.plan(*self.EV, "--min-charger-kw", "350", stations=self.chargers())
        self.assertTrue(none["fills"] and any("aren't enough chargers of 350 kW" in n for n in none["notes"]))
        times = [next(f for f in self.plan(*self.EV, "--no-stations", "--fill", f"150mi=to 80%;{kw}kW")["fills"] if not f["suggested"])["minutes"]
                 for kw in (11, 50, 250)]
        self.assertEqual(times, sorted(times, reverse=True))
        self.assertGreater(times[0], 4 * times[1])

    def test_bad_stops_are_explained(self):
        for text, why in (("station 999", "--stations all"), ("node/424242", "isn't on this route"), ("300mi=full;fast", "e.g. 150kW"), ("=full", "say where")):
            with self.assertRaises((ValueError, LookupError), msg=text) as caught:
                self.plan(*self.EV, "--fill", text, stations=self.chargers())
            self.assertIn(why, str(caught.exception))

    def test_trying_other_stops_does_not_ask_the_router_again(self):
        from tests.fakes import FakeWeb as Web
        fake = Web(stations=self.chargers())
        with patch_web(fake):
            ask = lambda *more: trip.plan_trip(cli.build_request(cli._parser().parse_args(["estimate", *self.EV, *more])))
            ask()
            before = len(fake.calls)
            ask("--fill", "station 3=full")
            self.assertEqual([u for u, _ in fake.calls[before:] if "openstreetmap" in u or "overpass" in u], [])


class GradeWordsTest(unittest.TestCase):
    def test_both_octane_scales_and_comparison(self):
        rows = {r["id"]: r for r in fuels.compare("DE", fuels.requirement("premium"), "US", "DE-e10")}
        self.assertEqual(rows["DE-e10"]["octane"], "95 RON, about 91 AKI")
        self.assertEqual(rows["DE-e10"]["blend"], "E10: up to 10% ethanol")
        self.assertEqual((rows["DE-e10"]["like"], rows["DE-e10"]["chosen"]), ("like Premium in US", True))
        self.assertIn("more octane", rows["DE-plus"]["advice"])
        low = next(r for r in fuels.compare("AU", fuels.requirement("premium"), "US") if r["id"] == "AU-ulp91")
        self.assertEqual((low["fits"], low["like"]), (False, "like Regular in US"))
        self.assertTrue(all(r["like"] is None for r in fuels.compare("US", fuels.requirement("regular"), "US")))

    def test_regular_is_87_on_us_pumps(self):
        text = fuels.need_text(fuels.requirement("regular"))
        self.assertIn("87 AKI", text)
        self.assertNotIn("85", text)
        self.assertIn("91 AKI", fuels.need_text(fuels.requirement("premium")))
        japan = next(r for r in fuels.compare("JP", fuels.requirement("regular"), "US") if r["id"] == "JP-regular")
        self.assertEqual((japan["fits"], japan["like"]), (True, "lower octane than Regular in US"))
        self.assertIn("manual", japan["advice"])

    def test_every_grade_can_be_explained(self):
        for country, rows in fuels._table().items():
            for g in rows:
                self.assertTrue(fuels.blend_text(g) or not (g.ethanol or g.biodiesel), g.id)
                self.assertEqual(bool(fuels.octane_text(g)), bool(g.ron or g.aki), g.id)
                fuels.fit(g, fuels.Requirement(g.kind)), fuels.like(g, "US")

    def test_one_grade_per_country(self):
        need = fuels.requirement("regular")
        for country, want in (("DE", "DE-plus"), ("FR", "FR-sp98"), ("GB", "GB-e10")):
            self.assertEqual(fuels.pick(country, need, "DE-plus, SP98").id, want)
        self.assertEqual(fuels.pick("DE", fuels.requirement("diesel"), "DE-plus").id, "DE-diesel")
        self.assertEqual(fuels.unknown_names("DE-plus, nonsense"), ["nonsense"])

    def test_choice_in_the_result(self):
        with patch_web(FakeWeb()):
            ask = lambda *a: trip.plan_trip(cli.build_request(cli._parser().parse_args(["estimate", "Berlin", "Paris", "--l100km", "6", "--price", "1.8", "--no-stations", *a])))
            r = ask("--fuel", "premium", "--grade", "DE-plus", "--grade", "FR-sp98", "--home", "US")
            self.assertEqual([(g["country"], g["chosen"], g["home"]) for g in r["grades"]], [("DE", "DE-plus", "US"), ("FR", "FR-sp98", "US")])
            low = trip.plan_trip(cli.build_request(cli._parser().parse_args(
                ["estimate", "Boston, MA", "New York, NY", "--mpg", "30", "--fuel", "premium", "--grade", "US-regular", "--price", "3"])))
        self.assertTrue(any("below what your car needs" in n for n in low["notes"]))


class PlugInHybridTest(unittest.TestCase):
    CAR = ["--car", "2020 Toyota Prius Prime", "--price", "3", "--charge-price", "0.20"]
    plan = ResistanceTest.plan

    def test_battery_first_then_gasoline(self):
        full = self.plan("Boston, MA", "New York, NY", *self.CAR, "--temp", "mild")
        empty = self.plan("Boston, MA", "New York, NY", *self.CAR, "--temp", "mild", "--start-charge", "0")
        p = full["plug_in"]
        self.assertAlmostEqual(p["kwh"], 6.25, delta=0.1)          # 25 mi at 25 kWh/100 mi
        self.assertTrue(25 < p["distance"] < 50)
        self.assertAlmostEqual(p["cost"], 6.25 * 0.20, delta=0.02)
        self.assertEqual(empty["plug_in"]["kwh"], 0)
        self.assertLess(full["energy"]["amount"], empty["energy"]["amount"])
        self.assertLess(full["cost"]["estimate"], empty["cost"]["estimate"])
        self.assertLess(full["emissions"]["exhaust_kg"], empty["emissions"]["exhaust_kg"])
        self.assertGreater(len(full["emissions"]["grids"]), 0)
        self.assertAlmostEqual(full["distance"], empty["distance"], places=1)

    def test_short_trip_on_the_battery_alone(self):
        r = self.plan("--distance", "10mi", "--country", "US-MA", *self.CAR)
        self.assertEqual((r["energy"]["amount"], r["emissions"]["exhaust_kg"]), (0, 0))
        self.assertIn("no fuel", r["consumption"]["used"])
        out = io.StringIO()
        with patch_web(FakeWeb()), contextlib.redirect_stdout(out):
            self.assertEqual(cli.main(["--distance", "10mi", "--country", "US-MA", *self.CAR]), 0)
        self.assertIn("from the battery", out.getvalue())

    def test_home_electricity_price_is_looked_up(self):
        r = self.plan("Boston, MA", "New York, NY", "--car", "2020 Toyota Prius Prime")
        self.assertAlmostEqual(r["plug_in"]["price"], 0.31, places=2)

    def test_copy_of_epas_data_has_the_battery_range(self):
        rows = [r for r in vehicles._copy().values() if r["atvType"] == "Plug-in Hybrid" and r["ev_range"]]
        self.assertGreater(len(rows), 400)
        v = vehicles._copy_vehicle(next(r["id"] for r in rows if r["model"].startswith("RAV4 Prime")), "")
        self.assertEqual((v.range_mi, v.kwh_per_100mi_combined), (42, 36))


class WorldPricesTest(unittest.TestCase):
    """Fuel and electricity prices outside the US."""

    def setUp(self):
        self.web = FakeWeb()
        self.enterContext(patch_web(self.web))

    def price(self, country, region=None, fuel="regular", grade=None):
        return prices.lookup(country, region, fuels.requirement(fuel), preferred=grade)

    def trip(self, *argv):
        return trip.plan_trip(cli.build_request(cli._parser().parse_args(["estimate", *argv])))

    def test_eu_bulletin(self):
        p = self.price("DE")
        self.assertEqual((p.amount, p.currency, p.unit, p.as_of, p.grade.id), (1.9, "EUR", "L", "2026-12-07", "DE-e10"))
        self.assertEqual(self.price("FR", fuel="diesel").amount, 2.1)
        self.assertEqual(self.price("IT", fuel="lpg").amount, 1.0)
        self.assertIsNone(self.price("MT", fuel="lpg"))
        plus = self.price("DE", grade="Super Plus")
        self.assertEqual(plus.amount, 1.9)
        self.assertIn("costs more", plus.source)      # says it isn't the 98 price
        from drivewell import world_prices
        for country in world_prices.EU.values():
            for fuel in ("regular", "premium", "diesel"):
                self.assertIsNotNone(self.price(country, fuel=fuel), (country, fuel))

    def test_uk(self):
        p = self.price("GB")
        self.assertEqual((p.amount, p.currency, p.as_of, p.grade.id), (1.5362, "GBP", "2026-12-07", "GB-e10"))
        self.assertAlmostEqual(self.price("GB", fuel="diesel").amount, 1.8744)

    def test_canada_by_province(self):
        on = self.price("CA", "ON")
        self.assertEqual((on.amount, on.currency, on.as_of), (1.6, "CAD", "2026-10"))      # two cities averaged, latest month with data
        self.assertEqual(self.price("CA", "BC").amount, 2.0)                               # full service where there's no self service
        self.assertEqual(self.price("CA", "ON", "diesel").amount, 1.8)
        self.assertIn("Canada", self.price("CA", "NU").source)
        mid = self.price("CA", "ON", "midgrade")
        self.assertEqual((mid.amount, mid.grade.id), (1.9, "CA-premium"))
        self.assertIn("next grade up", mid.source)

    def test_australia_and_new_zealand(self):
        wa = self.price("AU", "WA")
        self.assertEqual((wa.amount, wa.currency, wa.as_of), (1.9, "AUD", "2026-12-12"))     # the middle station, not the mean
        self.assertEqual(self.price("AU", "WA", "premium").amount, 2.05)
        self.assertEqual(self.price("AU", "NSW").amount, 1.971)
        self.assertEqual(self.price("AU", None, "diesel").amount, 2.494)
        self.assertEqual(self.price("NZ", "AUK").amount, 3.1)
        self.assertEqual(self.price("NZ", "AUK", "premium").grade.id, "NZ-95")

    def test_household_electricity(self):
        from drivewell import world_prices
        self.assertEqual((self.price("DE", fuel="electricity").amount, self.price("DE", fuel="electricity").as_of), (0.38, "2026-S1"))
        self.assertEqual(self.price("GR", fuel="electricity").amount, 0.25)      # Eurostat calls Greece EL; latest figure missing
        self.assertEqual(self.price("CA", "QC", "electricity").amount, 0.0953)
        self.assertIsNone(self.price("CA", "NU", "electricity"))                 # a known gap isn't filled with another place's price
        self.assertEqual(self.price("NZ", None, "electricity").currency, "NZD")
        from datetime import date
        cap = lambda *d: world_prices._built_in("electricity", "GB", None, date(*d))["amount"]
        self.assertEqual((cap(2026, 12, 31), cap(2027, 1, 1), cap(2028, 1, 1)), (0.2632, 0.3269, 0.3269))

    def test_every_built_in_price_is_sourced_and_belongs_to_a_grade(self):
        from drivewell import world_prices
        table = world_prices._defaults()
        for place, row in table["fuel"].items():
            self.assertIn(row["reference"], references.REFERENCES)
            for gid in row["prices"]:
                self.assertEqual(fuels.by_id(gid).country, place[:2])
        for row in table["electricity"].values():
            for r in (row if isinstance(row, list) else [row]):
                self.assertTrue(r is None or r["reference"] in references.REFERENCES)

    def test_trip_across_a_border_prices_each_country(self):
        r = self.trip("Berlin", "Paris", "--l100km", "6")
        by = {g["country"]: g["price"]["amount"] for g in r["regions"]}
        self.assertEqual(by, {"DE": 1.9, "FR": 2.0})
        self.assertEqual(r["cost"]["currency"], "EUR")
        self.assertIn("eu-oil-bulletin", {x["id"] for x in r["references"]})

    def test_one_row_per_country_when_the_price_is_national(self):
        r = self.trip("Berlin", "Hamburg", "--l100km", "6")      # crosses three German states
        self.assertEqual([(g["country"], g["region"]) for g in r["regions"]], [("DE", None)])
        self.assertAlmostEqual(r["regions"][0]["distance"], r["distance"], delta=0.2)
        self.assertAlmostEqual(r["regions"][0]["cost"], r["cost"]["estimate"], delta=0.03)

    def test_new_zealand_road_user_charges(self):
        ev = self.trip("--distance", "100km", "--country", "NZ", "--kwh100km", "16")
        self.assertEqual(ev["road_charges"][0]["amount"], 7.6)
        self.assertAlmostEqual(ev["cost"]["estimate"], ev["energy"]["amount"] * 0.393, delta=0.02)   # shown apart, not added
        self.assertEqual(self.trip("--distance", "100km", "--country", "NZ", "--l100km", "6")["road_charges"], [])
        self.assertEqual(self.trip("--distance", "100km", "--country", "NZ", "--l100km", "6", "--fuel", "diesel")["road_charges"][0]["per_1000_km"], 76)
        plug = self.trip("--distance", "100km", "--country", "NZ", "--car", "2020 Toyota Prius Prime")
        self.assertEqual(plug["road_charges"][0]["per_1000_km"], 38)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            cli.main(["--distance", "100km", "--country", "NZ", "--kwh100km", "16"])
        self.assertIn("road user charges", out.getvalue())

    def test_old_prices_are_flagged(self):
        from datetime import date
        from drivewell import world_prices
        self.assertEqual(world_prices.age_days("2026-12-07", date(2026, 12, 11)), 4)
        self.assertEqual(world_prices.age_days("2026-10", date(2026, 12, 11)), 41)
        self.assertEqual(world_prices.age_days("2026-12", date(2027, 1, 1)), 1)
        self.assertIsNone(world_prices.age_days("2026-S1"))
        with mock.patch("drivewell.world_prices.age_days", lambda *a: 90):
            notes = self.trip("--distance", "100km", "--country", "NZ", "--l100km", "6")["notes"]
        self.assertTrue(any("fuel price is from 2026-11-27" in n for n in notes))

    def test_broken_feeds_fail_cleanly(self):
        from drivewell import world_prices, xlsx
        from drivewell.http import FetchError
        for bad in (b"", b"<html>", b"PK-not-really"):
            with self.assertRaises(ValueError):
                xlsx.rows(bad)
            with self.assertRaises(FetchError):
                world_prices._bulletin(bad)
        with mock.patch("drivewell.http.get_bytes", lambda *a, **k: b"<html>blocked</html>"):
            for feed in (world_prices.oil_bulletin, world_prices.uk_pump, lambda: world_prices.western_australia("AU-ulp91")):
                with self.assertRaises(FetchError):
                    feed()
            with self.assertRaises(trip.NeedsPrice) as ctx:
                self.trip("Berlin", "Hamburg", "--l100km", "6")
            self.assertIn("price source failed", str(ctx.exception))


class HttpTest(unittest.TestCase):
    def test_retries_truncated_responses(self):
        import http.client
        from drivewell import http as tfhttp
        calls = []

        class Resp:
            def __init__(self, ok): self.ok = ok
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self):
                if not self.ok:
                    raise http.client.IncompleteRead(b"{", 10)
                return b'{"a": 1}'

        def fake_urlopen(req, timeout):
            calls.append(1)
            return Resp(len(calls) >= 2)
        with mock.patch("urllib.request.urlopen", fake_urlopen), mock.patch.object(tfhttp, "RETRY_PAUSE_S", 0):
            self.assertEqual(tfhttp.get_json("https://example.test/x"), {"a": 1})
        self.assertEqual(len(calls), 2)
        calls.clear()
        with mock.patch("urllib.request.urlopen", lambda r, timeout: (calls.append(1), Resp(False))[1]), \
                mock.patch.object(tfhttp, "RETRY_PAUSE_S", 0), self.assertRaises(tfhttp.FetchError):
            tfhttp.get_json("https://example.test/x")
        self.assertEqual(len(calls), tfhttp.RETRIES)

    def test_overpass_falls_back_on_ban(self):
        from drivewell import stations, http as tfhttp
        answers = iter([{"error": "Your queries are permanently banned"}, {"elements": []}])
        seen = []
        with mock.patch.object(tfhttp, "post_form", lambda url, fields, **k: (seen.append(url), next(answers))[1]), \
                mock.patch.dict(os.environ, {"DRIVEWELL_OVERPASS_URL": "https://a.test/i,https://b.test/i"}):
            self.assertEqual(stations._query("q"), {"elements": []})
        self.assertEqual(len(seen), 2)


class OsmPolicyTest(unittest.TestCase):
    """The rules of the volunteer-run OpenStreetMap services (see "OpenStreetMap's rules" in the README)."""

    def test_one_request_per_second_retries_included(self):
        import email.message
        from drivewell import http as tfhttp
        sent = []

        def refuse(code):
            def urlopen(req, timeout):
                sent.append((time.time(), dict(req.header_items())))
                raise errors.setdefault(len(errors), urllib.error.HTTPError(req.full_url, code, "x", email.message.Message(), io.BytesIO()))
            errors: dict = {}
            self.addCleanup(lambda: [e.close() for e in errors.values()])
            return urlopen
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"DRIVEWELL_CACHE_DIR": tmp}), \
                mock.patch.object(tfhttp, "SHARED_INTERVAL_S", 0.15), mock.patch.object(tfhttp, "RETRY_PAUSE_S", 0):
            for code, attempts in ((503, tfhttp.RETRIES), (429, 1)):      # "too many requests" is never retried
                sent.clear()
                with mock.patch("urllib.request.urlopen", refuse(code)), self.assertRaises(tfhttp.FetchError):
                    tfhttp.get_json("https://valhalla1.openstreetmap.de/route")
                self.assertEqual(len(sent), attempts)
                for (a, _), (b, _) in zip(sent, sent[1:]):
                    self.assertGreaterEqual(b - a, 0.14)
        headers = {k.lower(): v for k, v in sent[0][1].items()}
        self.assertEqual(headers["x-client-id"], "drivewell")
        self.assertTrue(headers["user-agent"].startswith("drivewell/"))

    def test_addresses_are_kept_between_runs(self):
        from drivewell import cache, geo
        fake = FakeWeb()
        with patch_web(fake):
            geo.geocode("Boston, MA")
            geo._cache.clear(), cache.clear_memory()      # as if started again
            self.assertEqual(geo.geocode("Boston, MA").region_code, "MA")
        self.assertEqual(len(fake.calls), 1)

    def test_only_servers_open_to_apps_and_suggestions_never_use_nominatim(self):
        from drivewell import geo, stations
        self.assertFalse([u for u in stations.DEFAULT_SERVERS if "overpass-api.de" in u])
        fake = FakeWeb()
        with patch_web(fake):
            geo.suggest("10 downing")
        self.assertFalse([u for u, _ in fake.calls if "nominatim" in u])


class ValhallaChunkTest(unittest.TestCase):
    def test_chunks_stay_under_limit(self):
        from drivewell.routing import valhalla
        from drivewell.stations import cumulative_km
        line = [[2.35 + 11.05 * i / 400, 48.85 + 3.67 * i / 400] for i in range(401)]  # Paris -> Berlin, ~880 km
        chunks = valhalla._chunks(line)
        self.assertGreaterEqual(len(chunks), 5)
        for c in chunks:
            self.assertLessEqual(cumulative_km(c)[-1], valhalla.CHUNK_KM + 1e-6)
        for a, b in zip(chunks, chunks[1:]):
            self.assertEqual(a[-1], b[0])
        self.assertEqual(sum(len(c) for c in chunks) - (len(chunks) - 1), len(line))


class FewRequestsTest(unittest.TestCase):
    """Nearly all the waiting is for shared servers, so the same question is never asked twice."""
    STOPS = ["Boston, MA", "Hartford, CT", "New York, NY"]

    def ask(self, *stops, **kw):
        return trip.plan_trip(trip.TripRequest(stops=list(stops), economy=economy.manual(mpg=30), price=3.0, **kw))

    def test_roads_are_matched_leg_by_leg(self):
        from drivewell.routing import polyline
        fake = FakeWeb()
        with patch_web(fake):
            self.ask(*self.STOPS)
        traced = [p for u, p in fake.calls if u.endswith("/trace_attributes")]
        self.assertEqual({p["shape_match"] for p in traced}, {"walk_or_snap"})      # exact first, and the server falls back by itself
        stop = next(p for u, p in fake.calls if u.endswith("/route"))["locations"][1]
        for p in traced:      # no piece runs through the stop: the real server's exact match fails on those
            inside = polyline.decode(p["encoded_polyline"])[1:-1]
            self.assertFalse([x for x in inside if abs(x[0] - stop["lon"]) < 1e-5 and abs(x[1] - stop["lat"]) < 1e-5])

    def test_refusals_and_failed_look_ups_are_remembered(self):
        class Refused(Exception):
            code = 400
        fake = FakeWeb()
        real_post = fake.post_json

        def refuse(url, payload, **kw):
            if url.endswith("/height"):
                fake.calls.append((url, payload))
                e = http.FetchError("answered HTTP 400: too long")
                e.__cause__ = Refused()
                raise e
            return real_post(url, payload, **kw)

        def down(url, fields, **kw):
            fake.calls.append((url, fields))
            raise http.FetchError("no answer")
        fake.post_json, fake.post_form = refuse, down
        with patch_web(fake):
            first = self.ask("Boston, MA", "New York, NY", list_stations=True)
            before = len(fake.calls)
            again = self.ask("Boston, MA", "New York, NY", list_stations=True)
            self.assertEqual([u for u, _ in fake.calls[before:]], [])
            self.assertEqual(again["notes"], first["notes"])
            self.assertTrue(any("level road is assumed" in n for n in again["notes"]))
            from drivewell import stations
            with mock.patch.object(stations, "RETRY_AFTER_S", 0):
                self.ask("Boston, MA", "New York, NY", list_stations=True)
            self.assertTrue([u for u, _ in fake.calls[before:] if "overpass" in u])


class LongTripPlacesTest(unittest.TestCase):
    """Trips too long for Valhalla's public server still get each province's and state's own prices."""

    def too_long(self, fake, whole_trip_only):
        real = fake.post_json

        def post(url, payload, **kw):
            if url.endswith("/route") and (len(payload["locations"]) > 2 or not whole_trip_only):
                fake.calls.append((url, payload))
                raise http.FetchError("valhalla1.openstreetmap.de answered HTTP 400: Path distance exceeds the max distance limit")
            if url.endswith("/trace_attributes"):
                fake._legs_seen = [("boston", "hartford"), ("hartford", "new york")]
            return real(url, payload, **kw)
        fake.post_json = post
        return fake

    def test_routed_leg_by_leg(self):
        ask = lambda: trip.plan_trip(trip.TripRequest(stops=["Boston, MA", "Hartford, CT", "New York, NY"], economy=economy.manual(mpg=30)))
        with patch_web(FakeWeb()):
            whole = ask()
        with patch_web(self.too_long(FakeWeb(), True)):
            split = ask()
        self.assertEqual(split["router"], "valhalla")
        self.assertAlmostEqual(split["distance"], whole["distance"], places=1)
        places = lambda r: [(g["country"], g["region"]) for g in r["regions"]]
        self.assertEqual(places(split), places(whole))
        self.assertIn(("US", "CT"), places(split))

    def test_suggested_place_gets_its_province_with_the_fallback_router(self):
        from drivewell import geo
        spots = {"49.260000,-123.110000": ("BC", "ca"), "51.040000,-114.070000": ("AB", "ca"), "43.610000,-116.200000": ("ID", "us")}
        fake = self.too_long(FakeWeb(), False)
        real = fake.get_json

        def get(url, params=None, **kw):
            params = params or {}
            if url.endswith("/reverse"):
                fake.calls.append((url, params))
                region, country = spots[f"{float(params['lat']):.6f},{float(params['lon']):.6f}"]
                return {"display_name": region, "address": {"country_code": country, "ISO3166-2-lvl4": f"{country.upper()}-{region}"}}
            if "/route/v1/driving/" in url:
                leg = {"distance": 1000000.0, "duration": 36000.0}
                return {"code": "Ok", "routes": [{"distance": 2000000.0, "duration": 72000.0, "legs": [leg, leg],
                                                  "geometry": {"coordinates": [[-123.11, 49.26], [-114.07, 51.04], [-116.2, 43.61]]}}]}
            return real(url, params, **kw)
        fake.get_json = get
        with patch_web(fake), mock.patch.dict(os.environ, {"DRIVEWELL_ROUTER": "valhalla,osrm"}):
            for key, (_, country) in spots.items():      # as geo.suggest() leaves them: a country but no province code
                lat, lon = (float(x) for x in key.split(","))
                geo._remember(key, geo.Place(key, key, key, lat, lon, country_code=country))
            r = trip.plan_trip(trip.TripRequest(stops=list(spots), economy=economy.manual(kwh100km=18), find_stations=False))
        self.assertEqual(r["router"], "osrm")
        self.assertEqual([(g["country"], g["region"], round(g["price"]["amount"], 3)) for g in r["regions"]], [("CA", "BC", 0.134), ("CA", "AB", 0.236)])
        self.assertEqual(r["cost"]["currency"], "CAD")

    def test_unknown_provinces(self):
        from drivewell import world_prices
        need = fuels.requirement("electricity")
        self.assertIn("plain average of 10 regions", world_prices.lookup("CA", None, need).source)
        self.assertIsNone(world_prices.lookup("CA", "NU", need))
        rows = [Segment(1, 90, country="US", region="ID"), Segment(1, 90, country="CA"), Segment(1, 90, country="CA", region="BC"), Segment(1, 90)]
        self.assertEqual([(s.country, s.region) for s in trip._fill_places(rows, "US", "ID")], [("US", "ID"), ("CA", "BC"), ("CA", "BC"), ("CA", "BC")])


class NextGisTest(unittest.TestCase):
    def setUp(self):
        from drivewell import stations
        stations._nextgis_key.clear()
        self.addCleanup(stations._nextgis_key.clear)

    def test_key_server_comes_first_and_key_never_leaks(self):
        from drivewell import http as tfhttp, stations
        seen = []

        def post_form(url, fields, **k):
            seen.append(url)
            raise tfhttp.FetchError(f"bad request for {url}")
        with mock.patch.dict(os.environ, {"NEXTGIS_OVERPASS_KEY": "s3cret/key"}), mock.patch.object(tfhttp, "post_form", post_form):
            with self.assertRaises(tfhttp.FetchError) as caught:
                stations._query("q")
        self.assertEqual(seen[0], "https://overpass.nextgis.com/s3cret%2Fkey/api/interpreter")
        self.assertEqual(len(seen), 1 + len(stations.DEFAULT_SERVERS))
        self.assertNotIn("s3cret", str(caught.exception))

    def test_check_hides_keys(self):
        from drivewell import check, http as tfhttp
        out = io.StringIO()
        with patch_web(FakeWeb()), mock.patch.dict(os.environ, {"NEXTGIS_OVERPASS_KEY": "s3cret", "EIA_API_KEY": "hidden1"}), \
                mock.patch.object(tfhttp, "post_form", mock.Mock(side_effect=tfhttp.FetchError("no answer for s3cret"))), \
                contextlib.redirect_stdout(out):
            check.run()
        self.assertIn("overpass.nextgis.com", out.getvalue())
        self.assertIn("your key from EIA_API_KEY", out.getvalue())
        self.assertNotIn("s3cret", out.getvalue())
        self.assertNotIn("hidden1", out.getvalue())

    def test_keychain_says_why(self):
        import subprocess
        from drivewell import config
        real = getattr(config.keychain, "__wrapped__", config.keychain)
        for result, want in ((subprocess.CompletedProcess([], 44, "", ""), "no keychain item"),
                             (subprocess.CompletedProcess([], 128, "", ""), "refused"),
                             (subprocess.CompletedProcess([], 0, "\n", ""), "empty"),
                             (subprocess.TimeoutExpired("security", 1), "didn't grant")):
            how = {"side_effect": result} if isinstance(result, Exception) else {"return_value": result}
            with mock.patch("sys.platform", "darwin"), mock.patch("subprocess.run", **how):
                self.assertIsNone(real("item.x"))
            self.assertIn(want, config.keychain_problems.pop("item.x"))

    def test_simplified_line_stays_close(self):
        from drivewell import stations
        import math
        line = [[-90 + i / 400, 40 + 0.05 * math.sin(i / 40)] for i in range(1200)]
        thin = stations.simplify(line)
        self.assertLess(len(thin), len(line) / 5)
        cum = stations.cumulative_km(thin)
        self.assertLess(max(stations.project(thin, cum, lat, lon)[1] for lon, lat in line), 151)


class StationTest(unittest.TestCase):
    def test_projection_between_sparse_vertices(self):
        from drivewell import stations
        line = [[-90.0, 40.0], [-89.0, 40.0]]  # ~85 km with no vertices in between
        cum = stations.cumulative_km(line)
        km, off = stations.project(line, cum, 40.003, -89.5)
        self.assertAlmostEqual(km, cum[-1] / 2, delta=0.5)
        self.assertAlmostEqual(off, 333, delta=10)
        km, off = stations.project(line, cum, 40.3, -89.2)  # ~33 km away: found by the fallback scan
        self.assertAlmostEqual(off / 1000, 33.4, delta=1)


class RefuelTest(unittest.TestCase):
    def flat(self, km=800, per100=7.0):
        return refuel.Profile([0, km], [0, km * per100 / 100])

    def test_short_trip_needs_nothing(self):
        plan = refuel.suggest(self.flat(300), 50, 50, 6.25, [], str)
        self.assertEqual(plan.fills, [])
        self.assertAlmostEqual(plan.arrive, 29)

    def test_buys_just_enough_at_cheapest(self):
        cands = [refuel.Candidate(300, "A", 2.0), refuel.Candidate(450, "B", 1.5)]
        plan = refuel.suggest(self.flat(), 50, 50, 6.25, cands, str)
        self.assertEqual([f.label for f in plan.fills], ["B"])
        self.assertAlmostEqual(plan.fills[0].bought, 12.25)
        self.assertAlmostEqual(plan.arrive, 6.25)

    def test_fills_before_expensive_stretch(self):
        cands = [refuel.Candidate(200, "cheap", 1.0), refuel.Candidate(500, "dear", 3.0), refuel.Candidate(600, "dear2", 3.0)]
        plan = refuel.suggest(self.flat(1000), 50, 50, 5, cands, str)
        self.assertEqual(plan.fills[0].label, "cheap")
        self.assertAlmostEqual(plan.fills[0].after, 50)  # nothing cheaper ahead: fill up
        self.assertGreaterEqual(plan.arrive, 5 - 1e-9)

    def test_no_station_in_reach_warns(self):
        plan = refuel.suggest(self.flat(2000), 50, 50, 5, [refuel.Candidate(1500, "far", 1.0)], lambda k: f"{k:.0f} km")
        self.assertTrue(plan.warnings)

    def test_user_fills(self):
        price = lambda km: (2.0, {})
        plan = refuel.simulate(self.flat(), 50, 25, 6.25, [(300, volume.parse("to 3/4"), "X")], price, str)
        f = plan.fills[0]
        self.assertAlmostEqual(f.before, 4)        # 25 - 21
        self.assertAlmostEqual(f.after, 37.5)
        self.assertAlmostEqual(f.cost, 33.5 * 2.0)
        self.assertTrue(any("reserve" in w for w in plan.warnings))
        plan = refuel.simulate(self.flat(), 50, 10, 6.25, [], price, lambda k: f"{k:.0f} km")
        self.assertTrue(any("runs dry" in w for w in plan.warnings))


class PriceTest(unittest.TestCase):
    def test_areas(self):
        self.assertEqual(prices.eia_areas("MA"), ["SMA", "R1X", "R10", "NUS"])
        self.assertEqual(prices.eia_areas("NV"), ["R50", "NUS"])

    def test_bulk_table_and_grades(self):
        fake = FakeWeb()
        with patch_web(fake):
            p = prices.lookup("US", "CT", fuels.requirement("regular"))
            self.assertEqual((p.amount, p.unit, p.grade.id), (4.10, "gal", "US-regular"))
            p = prices.lookup("US", "MA", fuels.requirement("premium"))
            self.assertEqual((p.amount, p.grade.id), (4.80, "US-premium"))
            p = prices.lookup("US", "MA", fuels.requirement("electricity"))
            self.assertAlmostEqual(p.amount, 0.3097)
            self.assertIsNone(prices.lookup("JP", None, fuels.requirement("regular")))
        eia_calls = [c for c in fake.calls if "petroleum" in c[0]]
        self.assertEqual(len(eia_calls), 1)  # one cached request covers every area and grade
        self.assertEqual(eia_calls[0][1]["api_key"], os.environ.get("EIA_API_KEY") or "DEMO_KEY")

    def test_key_from_keychain(self):
        from drivewell import config
        prices._eia_key_cache.clear()
        with mock.patch.dict(os.environ, {}, clear=True), mock.patch.object(config, "keychain", lambda item: "K-" + item):
            self.assertEqual(prices.eia_key(), "K-api-key.EIA")
        prices._eia_key_cache.clear()
        with mock.patch.dict(os.environ, {"EIA_API_KEY": "from-env"}):
            self.assertEqual(prices.eia_key(), "from-env")
        prices._eia_key_cache.clear()


class TripTest(unittest.TestCase):
    def setUp(self):
        self.web = FakeWeb()
        self.enterContext(patch_web(self.web))

    def plan(self, stops, **kw):
        kw.setdefault("economy", civic())
        return trip.plan_trip(trip.TripRequest(stops=stops, **kw))

    def test_us_trip_priced_by_state(self):
        r_metric = self.plan(["Boston, MA", "New York, NY"], find_stations=False)
        self.assertEqual((r_metric["units"], r_metric["distance_unit"], r_metric["router"]), ("metric", "km", "valhalla"))
        self.assertAlmostEqual(r_metric["distance"], 321.9, places=0)
        r = self.plan(["Boston, MA", "New York, NY"], find_stations=False, units="us")
        self.assertEqual((r["units"], r["distance_unit"], r["router"]), ("us", "mi", "valhalla"))
        self.assertAlmostEqual(r["distance"], 200.0, places=0)
        regions = {(g["country"], g["region"]): g for g in r["regions"]}
        self.assertEqual(set(regions), {("US", "MA"), ("US", "CT"), ("US", "NY")})
        self.assertEqual(regions[("US", "CT")]["price"]["amount"], 4.10)
        self.assertAlmostEqual(r["cost"]["estimate"], sum(g["cost"] for g in r["regions"]), delta=0.02)
        self.assertLessEqual(r["cost"]["low"], r["cost"]["estimate"])
        self.assertLess(r["cost"]["estimate"], r["cost"]["high"])
        self.assertEqual(r["fills"], [])  # 200 mi fits in a 50 L tank
        ids = {x["id"] for x in r["references"]}
        self.assertTrue({"valhalla", "eia-gasdiesel", "ornl-speed-2013", "barth-2008", "epa-fueleconomy"} <= ids)

    def test_speed_and_traffic_change_fuel(self):
        base = self.plan(["Boston, MA", "New York, NY"], find_stations=False)
        slow = self.plan(["Boston, MA", "New York, NY"], find_stations=False,
                         conditions=Conditions(max_speed_kmh=88))
        jam = self.plan(["Boston, MA", "New York, NY"], find_stations=False, conditions=Conditions(traffic="heavy"))
        self.assertLess(slow["energy"]["amount"], base["energy"]["amount"])
        self.assertGreater(jam["energy"]["amount"], base["energy"]["amount"])
        self.assertGreater(jam["duration_s"], base["duration_s"])
        rush = self.plan(["Boston, MA", "New York, NY"], find_stations=False,
                         conditions=Conditions(depart=datetime(2026, 12, 14, 7, 30)))
        night = self.plan(["Boston, MA", "New York, NY"], find_stations=False,
                          conditions=Conditions(depart=datetime(2026, 12, 14, 2, 0)))
        self.assertGreater(rush["energy"]["amount"], night["energy"]["amount"])

    def test_long_trip_suggests_real_stations(self):
        # five stations spread along the straight fake Chicago-Denver line
        self.web.stations = [(41.8781 - 2.1389 * i / 6, -87.6298 - 17.3605 * i / 6, {"name": f"S{i}"}) for i in range(1, 6)]
        r = self.plan(["Chicago, IL", "Denver, CO"])
        self.assertTrue(r["tank"]["needs_refuel"])
        self.assertTrue(r["fills"])
        self.assertTrue(all(f["suggested"] for f in r["fills"]))
        self.assertGreaterEqual(r["tank"]["arrive"], r["tank"]["reserve"] - 0.01)
        self.assertIn("overpass", {x["id"] for x in r["references"]})
        self.assertIsNotNone(r["pump_cost"])

    def test_user_fills_by_place_and_distance(self):
        r = self.plan(["Chicago, IL", "Denver, CO"],
                      fills=[("300mi", volume.parse("full")), ("700mi", volume.parse("to 3/4"))],
                      start_fuel=volume.parse("1/2"), tank=60.0, suggest_stops=False)
        self.assertEqual([f["suggested"] for f in r["fills"]], [False, False])
        self.assertTrue(r["tank"]["warnings"])  # half a 60 L tank doesn't reach 300 mi

    def test_stop_fill(self):
        r = self.plan(["Boston, MA", "Hartford, CT", "New York, NY"], fills=[("stop 2", volume.parse("10gal"))],
                      start_fuel=volume.parse("1/4"), suggest_stops=False, units="us")
        f = r["fills"][0]
        self.assertEqual(f["at"], "Hartford, Connecticut")
        self.assertAlmostEqual(f["bought"], 10.0, places=1)
        self.assertEqual(f["unit_price"], 4.10)

    def test_metric_abroad_and_currency(self):
        e = economy.manual(l100km=6.0)
        r = trip.plan_trip(trip.TripRequest(stops=["Berlin", "Hamburg"], economy=e, price=1.8, find_stations=False))
        self.assertEqual((r["units"], r["cost"]["currency"]), ("metric", "EUR"))
        self.assertAlmostEqual(r["distance"], 300.0, places=0)
        r2 = trip.plan_trip(trip.TripRequest(stops=["Berlin", "Paris"], economy=e, find_stations=False,
                                             region_prices={"DE": 1.8, "FR": 1.9}, currency="USD"))
        self.assertEqual(r2["cost"]["currency"], "USD")
        self.assertIn("frankfurter", {x["id"] for x in r2["references"]})
        de = next(g for g in r2["regions"] if g["country"] == "DE")
        self.assertAlmostEqual(de["cost"], de["cost_local"] / 0.92421, delta=0.05)

    def test_abroad_without_price_asks_for_one(self):
        with self.assertRaises(trip.NeedsPrice) as ctx:
            trip.plan_trip(trip.TripRequest(distance_km=100, country="JP", economy=economy.manual(l100km=6.0)))
        self.assertIn("--price-for", str(ctx.exception))

    def test_ev_gets_electricity_price(self):
        tesla = economy.from_vehicle(vehicles.get_vehicle("200"))
        self.assertAlmostEqual(tesla.tank, 62.5)  # 250 mi x 25 kWh/100 mi
        r = self.plan(["Boston, MA", "New York, NY"], economy=tesla, find_stations=False)
        self.assertEqual(r["energy"]["unit"], "kWh")
        self.assertIn("eia-electricity", {x["id"] for x in r["references"]})

    def test_truck_routing_for_heavy_preset(self):
        from drivewell import presets
        from drivewell.routing.base import TruckSpec
        p = presets.get("semi")
        r = self.plan(["Chicago, IL", "Denver, CO"], economy=economy.from_preset(p), find_stations=False,
                      truck=TruckSpec(p.height_m, p.width_m, p.length_m, p.weight_kg / 1000, p.axles))
        route_call = next(c for c in self.web.calls if c[0].endswith("/route"))
        self.assertEqual(route_call[1]["costing"], "truck")
        self.assertEqual(route_call[1]["costing_options"]["truck"]["axle_count"], 5)
        self.assertTrue(r["regions"][0]["grade"].startswith("Diesel (#2 ULSD)"))
        self.assertIn("nacfe-run-on-less", {x["id"] for x in r["references"]})
        self.assertFalse(any("rough typical" in n for n in r["notes"]))  # semi's figure has a verified source

    def test_distance_only(self):
        r = trip.plan_trip(trip.TripRequest(economy=civic(), distance_km=100 * 1.609344, country="US", region="MA",
                                            price=4.0, units="us"))
        self.assertAlmostEqual(r["energy"]["amount"], 4.0, places=2)  # 100 mi / 25 MPG (minus tiny fuel burn-down weight savings)
        self.assertAlmostEqual(r["cost"]["estimate"], 16.0, delta=0.05)


class ReferencesTest(unittest.TestCase):
    def test_ids_used_in_code_exist(self):
        from drivewell import presets
        for p in presets.PRESETS.values():
            self.assertIn(p.reference, references.REFERENCES)
        for rid in ("epa-fueleconomy", "nominatim", "osm", "valhalla", "osrm", "overpass", "eia-gasdiesel",
                    "eia-electricity", "frankfurter", "ornl-speed-2013", "barth-2008", "epa-test-cycles",
                    "truck-speed-rule", "ornl-towing", "towing-limits", "fuel-grades"):
            self.assertIn(rid, references.REFERENCES)
        md = references.markdown()
        self.assertIn("## Methods", md)
        self.assertIn("US-CA", md)


class CliTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch_web(FakeWeb()))

    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), \
                mock.patch("sys.stdin.isatty", return_value=False):
            code = cli.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_car_lookup_text(self):
        code, out, err = self.run_cli("Boston, MA", "New York, NY", "--car", "2020 Honda Civic 4Dr", "--no-stations")
        self.assertEqual(code, 0, err)
        for text in ("Route", "US-CT", "Cost", "Tank", "Sources", "2 variants"):
            self.assertIn(text, out)

    def test_json_with_fill_and_trailer(self):
        code, out, err = self.run_cli("Boston, MA", "New York, NY", "--mpg", "25", "--price", "4", "--json",
                                      "--start-fuel", "1/4", "--fill", "100mi=full", "--no-suggest", "--trailer", "boat",
                                      "--trailer-weight", "2000lb")
        self.assertEqual(code, 0, err)
        r = json.loads(out)
        self.assertEqual(r["fills"][0]["level_after_share"], 1.0)
        self.assertEqual(r["conditions"]["trailer"]["type"], "boat")

    def test_ambiguous_model(self):
        code, _, err = self.run_cli("Boston, MA", "New York, NY", "--car", "2020 Honda Civic", "--price", "4")
        self.assertEqual(code, 2)
        self.assertIn("Civic Type R", err)

    def test_stations_and_stops(self):
        tags = {"socket:type2_combo:output": "150 kW"}
        spots = [(41.8781 - 2.1389 * i / 30, -87.6298 - 17.3605 * i / 30, {"name": f"Charger {i}", **tags}) for i in range(1, 30)]
        with patch_web(FakeWeb(stations=spots)):
            run = lambda *a: self.run_cli("Chicago, IL", "Denver, CO", "--car", "2020 Tesla Model 3", "--price", "0.3", *a)
            code, out, err = run("--stations", "120mi")
            self.assertEqual(code, 0, err)
            listed = [l for l in out.split("Stations along the route")[1].splitlines() if "150 kW" in l]
            self.assertTrue(0 < len(listed) < 8, listed)
            number = listed[0].split()[0]
            code, out, err = run("--fill", f"station {number}=to 80%;250kW")
            self.assertEqual(code, 0, err)
            self.assertRegex(out, r"your stop .*at 250 kW")
            self.assertIn("suggested", out)

    def test_bad_inputs(self):
        code, _, err = self.run_cli("Boston, MA", "New York, NY", "--mpg", "25", "--max-speed", "65")
        self.assertEqual(code, 1)
        self.assertIn("add a unit", err)
        code, _, err = self.run_cli("Boston, MA", "New York, NY", "--mpg", "25", "--fill", "nowhere")
        self.assertEqual(code, 1)

    def test_listings(self):
        self.assertEqual(self.run_cli("vehicles", "2020", "Honda", "Civic 4Dr")[1].splitlines()[0], "1. Auto (AV), 4 cyl, 2.0 L  [id: 100]")
        self.assertIn("semi", self.run_cli("presets")[1])
        self.assertIn("SP98", self.run_cli("fuels", "FR")[1])
        out = self.run_cli("fuels", "JP", "--fuel", "premium", "--home", "US")[1]
        for text in ("too low", "96 RON, about 92 AKI", "like Premium in US", "Your car needs premium"):
            self.assertIn(text, out)
        self.assertIn("ornl-speed-2013", self.run_cli("sources")[1])

    def test_data_update_and_status(self):
        code, out, _ = self.run_cli("data", "update")
        self.assertEqual(code, 0, out)
        self.assertEqual(out.count("updated"), len(update.SOURCES))
        code, out, _ = self.run_cli("data", "update")
        self.assertEqual(out.count("fresh"), len(update.SOURCES))
        self.assertIn("eia-fuel", self.run_cli("data", "status")[1])


class ScriptsTest(unittest.TestCase):
    def test_auto_update_dry_run(self):
        out = subprocess.run([sys.executable, os.path.join(ROOT, "scripts", "install_auto_update.py"), "--dry-run",
                              "--time", "05:10"], capture_output=True, text=True, check=True).stdout
        self.assertIn("data", out)
        self.assertIn("drivewell", out)


class AddressTest(unittest.TestCase):
    def setUp(self):
        self.web = FakeWeb()
        self.enterContext(patch_web(self.web))

    def test_search_lists_every_match_once(self):
        from drivewell import geo
        hits = geo.search("12 Main St", box=(-72, 41, -70, 43))
        self.assertEqual([p.name for p in hits], ["12 Main Street, Concord", "12 Main Street, Salem"])
        self.assertEqual(hits[0].precision, "address")
        self.assertEqual(self.web.calls[0][1]["viewbox"], "-72.0000,41.0000,-70.0000,43.0000")
        # choosing one sends its coordinates back: same place, no second look-up
        self.assertEqual(geo.geocode("43.000000,-71.000000").name, "12 Main Street, Salem")
        self.assertEqual(len(self.web.calls), 1)
        self.assertEqual(geo.search("  "), [])

    def test_suggestions_while_typing(self):
        from drivewell import geo, http
        hits = geo.suggest("10 downing", near=(51.5012, -0.1419))
        self.assertEqual([p.name for p in hits], ["10 Downing Street, London", "Hauptstraße 10, Berlin", "Downing Street, Boston"])
        self.assertEqual([p.precision for p in hits], ["address", "address", "street"])
        self.assertIn("house number", hits[2].note)
        self.assertEqual((self.web.calls[0][1]["lat"], self.web.calls[0][1]["lon"]), ("51.5", "-0.1"))      # only a rough position is sent
        geo.suggest("10  Downing", near=(51.52, -0.12))
        self.assertEqual(geo.suggest("10") + geo.suggest("42.1,-71.2"), [])
        self.assertEqual(geo.geocode("51.503488,-0.127696").name, "10 Downing Street, London")
        self.assertEqual(len(self.web.calls), 1)      # the repeat, the short text and the chosen point needed no look-up
        for _ in range(2):      # after a failure it pauses instead of asking again
            with self.assertRaises(http.FetchError):
                geo.suggest("broken street")
        self.assertEqual(len(self.web.calls), 2)

    def test_clicked_point_gets_an_address_and_country(self):
        from drivewell import geo
        p = geo.geocode("40.748400,-73.985700")
        self.assertEqual((p.name, p.lat, p.lon), ("350 5th Avenue, New York", 40.7484, -73.9857))
        self.assertEqual((p.country_code, p.region_code), ("us", "NY"))      # so prices and units are right
        sea = geo.geocode("-70,10")
        self.assertEqual((sea.lat, sea.lon, sea.country_code, sea.precision), (-70, 10, None, "point"))
        with self.assertRaises(geo.GeoError):
            geo.geocode("95,10")

    def test_point_still_works_when_the_address_service_is_down(self):
        from drivewell import geo
        from drivewell.http import FetchError
        with mock.patch("drivewell.http.get_json", side_effect=FetchError("down")):
            self.assertEqual(geo.reverse(1.5, 2.5).address, "1.500000, 2.500000")
        self.assertIn("5th Avenue", geo.reverse(1.5, 2.5).name)      # the failure isn't remembered

    def test_missing_house_number_is_reported(self):
        from drivewell import geo
        p = geo.geocode("999 Elm Street, Salem")
        self.assertEqual(p.precision, "street")
        self.assertIn("doesn't have the house number", p.note)
        self.assertIsNone(geo.geocode("Boston, MA").note)


class WebTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch_web(FakeWeb()))
        self.server = web.make_server("127.0.0.1", 0)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.base = f"http://127.0.0.1:{self.server.server_port}"

    def call(self, path, body=None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req) as r:
                return r.status, json.loads(r.read()) if path.startswith("/api") else r.read()
        except urllib.error.HTTPError as e:
            with e:
                return e.code, json.loads(e.read())

    def test_page_and_lists(self):
        status, page = self.call("/")
        self.assertEqual(status, 200)
        self.assertIn(b"Drive Well", page)
        years = self.call("/api/years")[1]
        self.assertEqual((years[-1], years == sorted(years, reverse=True)), ("1978", True))
        self.assertIn("Honda", self.call("/api/makes?year=2020")[1])
        self.assertIn("Civic 4Dr", self.call("/api/models?year=2020&make=Honda")[1])
        options = self.call("/api/options?year=2020&make=Honda&model=Civic%204Dr")[1]
        self.assertTrue(len(options) > 1 and all(o["value"].isdigit() for o in options))
        self.assertIn("semi", [p["id"] for p in self.call("/api/presets")[1]])
        self.assertIn("JP-highoctane", [g["id"] for g in self.call("/api/fuels?country=JP")[1]])

    def test_estimate(self):
        status, r_m = self.call("/api/estimate", {"stops": ["Boston, MA", "New York, NY"], "vehicle_id": "150",
                                                  "no_stations": True, "fill": ["stop 1=full"]})
        self.assertEqual(status, 200, r_m)
        self.assertEqual(r_m["units"], "metric")
        status, r = self.call("/api/estimate", {"stops": ["Boston, MA", "New York, NY"], "vehicle_id": "150",
                                                "no_stations": True, "fill": ["stop 1=full"], "units": "us"})
        self.assertEqual(status, 200, r)
        self.assertTrue(r["geometry"])
        self.assertIn("premium", r["fuel"]["needs"])
        self.assertEqual(r["regions"][0]["price"]["amount"], 4.80)

    def test_quick_search(self):
        status, cars = self.call("/api/cars?q=2020%20civic")
        self.assertEqual((status, cars[0]["year"], cars[0]["make"], cars[0]["model"]), (200, "2020", "Honda", "Civic 4Dr"))
        status, places = self.call("/api/suggest?q=10%20downing&near=51.5,-0.1")
        self.assertEqual((status, places[0]["name"], places[0]["precision"]), (200, "10 Downing Street, London", "address"))
        for bad in ("/api/cars", "/api/suggest", "/api/suggest?q=abc&near=1", "/api/suggest?q=abc&near=nan,1"):
            self.assertEqual(self.call(bad)[0], 400, bad)

    def test_address_search_and_map_click(self):
        status, hits = self.call("/api/search?q=12%20Main%20St&box=-72,41,-70,43")
        self.assertEqual((status, len(hits), hits[0]["address"]), (200, 2, "12, Main Street, Concord, Massachusetts, United States"))
        status, spot = self.call("/api/reverse?lat=40.7484&lon=-73.9857")
        self.assertEqual((status, spot["name"]), (200, "350 5th Avenue, New York"))
        for bad in ("/api/search", "/api/search?q=x&box=1,2", "/api/search?q=x&box=nan,1,2,3", "/api/reverse?lat=abc&lon=1", "/api/reverse?lat=nan&lon=1", "/api/reverse?lat=99&lon=1"):
            self.assertEqual(self.call(bad)[0], 400, bad)

    def test_needs_price_and_bad_field(self):
        status, r = self.call("/api/estimate", {"distance": "100km", "country": "JP", "l100km": 6})
        self.assertEqual(status, 400)
        self.assertTrue(r["needs_price"])
        status, r = self.call("/api/estimate", {"stops": ["Berlin", "Hamburg"], "bogus": 1})
        self.assertEqual(status, 400)
        status, r = self.call("/api/estimate", {"stops": ["Berlin", "Hamburg"], "vehicle_id": "../x"})
        self.assertEqual(status, 400)


class RenameCompatibilityTest(unittest.TestCase):
    def test_env_prefers_drivewell_and_falls_back_to_tripfuel(self):
        from drivewell import cache, config, geo, prices as dw_prices, stations as dw_stations
        from drivewell.routing import valhalla
        with mock.patch.dict(os.environ, {"TRIPFUEL_VALHALLA_URL": "http://legacy.test", "TRIPFUEL_CACHE_DIR": "/tmp/legacy-cache",
                                          "TRIPFUEL_NOMINATIM_URL": "http://nom-legacy.test"}, clear=True):
            self.assertEqual(config.env("VALHALLA_URL", "http://default.test"), "http://legacy.test")
            self.assertEqual(valhalla._base(), "http://legacy.test")
            self.assertEqual(cache.cache_dir(), Path("/tmp/legacy-cache"))
            self.assertEqual(geo._nominatim(), "http://nom-legacy.test")
        with mock.patch.dict(os.environ, {"DRIVEWELL_VALHALLA_URL": "http://new.test", "TRIPFUEL_VALHALLA_URL": "http://legacy.test",
                                          "DRIVEWELL_CACHE_DIR": "/tmp/new-cache", "TRIPFUEL_CACHE_DIR": "/tmp/legacy-cache"}, clear=True):
            self.assertEqual(valhalla._base(), "http://new.test")
            self.assertEqual(cache.cache_dir(), Path("/tmp/new-cache"))
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(config.env("MISSING", "fallback"), "fallback")
            self.assertEqual(cache.cache_dir().name, "drivewell")
        # macOS Keychain item names must remain untouched
        self.assertEqual(dw_prices.EIA_KEYCHAIN_ITEM, "api-key.EIA")
        self.assertEqual(dw_stations.NEXTGIS_KEYCHAIN_ITEM, "api-key.nextGISoverpass")

    def test_load_env_file_falls_back_to_legacy_tripfuel_dir(self):
        from drivewell import config
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "drivewell").mkdir()
            (root / "tripfuel").mkdir()
            (root / "drivewell" / "env").write_text("SHARED=from-drivewell\nNEW_ONLY=1\n", encoding="utf-8")
            (root / "tripfuel" / "env").write_text("SHARED=from-tripfuel\nLEGACY_ONLY=2\n", encoding="utf-8")
            with mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": tmp, "EXISTING": "keep"}, clear=True):
                config.load_env_file()
                self.assertEqual(os.environ["SHARED"], "from-drivewell")
                self.assertEqual(os.environ["NEW_ONLY"], "1")
                self.assertEqual(os.environ["LEGACY_ONLY"], "2")
                self.assertEqual(os.environ["EXISTING"], "keep")

    def test_trip_files_write_drivewell_and_accept_legacy_tripfuel(self):
        from drivewell import files
        legacy = files.read('tripfuel = 1\nmpg = 30\n[[stops]]\nplace = "Boston, MA"\n[[stops]]\nplace = "New York, NY"\n', "old.toml")
        self.assertEqual(legacy["kind"], "trip")
        self.assertEqual(legacy["trip"]["cars"][0]["mpg"], 30)
        dumped = files.dump(legacy["trip"], "toml")
        self.assertIn("drivewell = 1", dumped)
        self.assertIn("Drive Well", dumped)
        self.assertNotIn("tripfuel", dumped)


class ReviewFollowupRegressionTest(unittest.TestCase):
    def test_prices_own_three_decimal_eur_vs_krw_thousands(self):
        eur = prices.own("1,799 EUR/L")
        self.assertEqual((eur.amount, eur.currency, eur.unit), (1.799, "EUR", "L"))
        kwh = prices.own("0,599 EUR/kWh")
        self.assertEqual((kwh.amount, kwh.currency, kwh.unit), (0.599, "EUR", "kWh"))
        krw = prices.own("1,650 KRW/L")
        self.assertEqual((krw.amount, krw.currency, krw.unit), (1650.0, "KRW", "L"))
        big = prices.own("1,234,567 VND/L")
        self.assertEqual((big.amount, big.currency, big.unit), (1234567.0, "VND", "L"))

    def test_downhill_warmup_never_goes_negative_and_phev_zero_kwh_leg(self):
        from drivewell.resistance import Path as ElevPath
        seg = Segment(30.0, 30.0, 30.0, "primary", country="US", region="CO")
        hybrid = Economy("fuel", 4.3, 4.3, 4.3, "regular", hybrid=True)
        path = ElevPath([i * 0.25 for i in range(121)], [-0.06] * 121, [1800.0 - 15.0 * i for i in range(121)], [0.0] * 121)
        cond = Conditions(depart=None, traffic="none", temp_c=10.0, temp_model=True,
                          starts_km=(), exact_starts=True, path=path)
        run = model.run([seg], hybrid, cond)
        self.assertGreaterEqual(run.fuel, 0.0)
        self.assertTrue(all(leg.fuel >= 0.0 for leg in run.legs))
        # PHEV with zero-net-kWh electric downhill leg must not get negative fuel from _add_warmup
        phev = Economy("fuel", 5.0, 5.0, 5.0, "regular", hybrid=True,
                       plug=Economy("electric", 15.0, 15.0, 15.0, "electricity", tank=10.0))
        flat = Segment(10.0, 60.0, 60.0, "primary", country="US", region="CO")
        phev_cond = Conditions(depart=None, traffic="none", temp_c=0.0, temp_model=True, starts_km=(0.0,))
        phev_run = model.run_plug_in([seg, flat], phev, phev_cond, charge_kwh=5.0)
        self.assertTrue(all(leg.fuel >= 0.0 for leg in phev_run.legs))

    def test_world_prices_and_fx_malformed_payloads_raise_fetch_error(self):
        from drivewell import fx, world_prices
        with patch_web(FakeWeb()):
            with mock.patch("drivewell.http.post_json", return_value=[{"status": "SUCCESS", "object": {"coordinate": "1.1", "vectorDataPoint": [{"refPer": "2026-01", "value": ".."}]}}]):
                with self.assertRaises(http.FetchError):
                    world_prices.canada_pump(force=True)
            with mock.patch("drivewell.http.get_json", return_value={"dimension": {"geo": {"category": {"index": {"DE": 0}}}, "time": {"category": {"index": {"2026": 0}}}},
                                                                      "id": ["geo", "time"], "size": [1, 1], "value": {"0": ":"}}):
                with self.assertRaises(http.FetchError):
                    world_prices.household_power(force=True)
            with mock.patch("drivewell.http.get_json", return_value={"rates": {"EUR": "bad"}}):
                with self.assertRaises(http.FetchError):
                    fx.rates(force=True)
            with mock.patch("drivewell.http.get_json", return_value=[{"quote": "MAD", "rate": "bad"}]):
                with self.assertRaises(http.FetchError):
                    fx.wide_rates(force=True)

    def test_web_origin_port_utf8_and_export_names_validation(self):
        self.assertTrue(web._valid_origin("http://127.0.0.1:8000", {"127.0.0.1", "localhost"}, 8000))
        self.assertFalse(web._valid_origin("http://localhost:3000", {"127.0.0.1", "localhost"}, 8000))
        self.assertFalse(web._valid_host("127.0.0.1:3000", {"127.0.0.1", "localhost"}, 8000))
        with patch_web(FakeWeb()):
            srv = web.make_server("127.0.0.1", 0)
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            try:
                base = f"http://127.0.0.1:{srv.server_port}"
                req = urllib.request.Request(base + "/api/export", data=b"\x80\x81",
                                             headers={"Content-Type": "application/json"})
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(req)
                self.assertEqual(ctx.exception.code, 400)
                ctx.exception.close()
                req2 = urllib.request.Request(base + "/api/export", data=json.dumps({"format": "toml", "names": [123]}).encode(),
                                              headers={"Content-Type": "application/json"})
                with self.assertRaises(urllib.error.HTTPError) as ctx2:
                    urllib.request.urlopen(req2)
                self.assertEqual(ctx2.exception.code, 400)
                ctx2.exception.close()
            finally:
                srv.shutdown()
                srv.server_close()

    def test_http_trailing_dot_and_files_preserves_first_car_name(self):
        from drivewell import files
        self.assertEqual(http._host("https://valhalla1.openstreetmap.de./route"), "valhalla1.openstreetmap.de")
        self.assertIn(http._host("https://VALHALLA1.OPENSTREETMAP.DE.:443/route"), http.SHARED_HOSTS)
        t = files.from_body({"stops": ["Boston, MA", "New York, NY"], "mpg": 30, "name": "My Sedan"})
        self.assertEqual(t["cars"][0]["name"], "My Sedan")

    def test_100pct_battery_phev_consumption(self):
        with patch_web(FakeWeb()):
            r = api.estimate({"distance": "10mi", "country": "US-MA", "car": "2024 Toyota Prius Prime"})
            self.assertEqual(r["energy"]["amount"], 0.0)
            self.assertIn("kWh", r["consumption"]["unit"])
            self.assertIn("kWh", r["consumption"]["figures"])
            self.assertNotIn("MPG", r["consumption"]["figures"])


if __name__ == "__main__":
    unittest.main()
