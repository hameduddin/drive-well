"""Errors and notes as the web page gets them: in plain words, with the field they belong to."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from tests.fakes import FakeWeb, patch_web
from drivewell import api, http, prices, trip, trouble, units, web
from drivewell.geo import GeoError

HERE = Path(__file__).parent
TRIP = {"stops": ["Boston, MA", "New York, NY"], "mpg": 30}
JAPAN = {"distance": "500km", "country": "JP", "l100km": 6}


def problem(body: dict, fake: FakeWeb | None = None, work=api.estimate) -> dict:
    """What the page is told when this goes wrong."""
    with patch_web(fake or FakeWeb()):
        try:
            work(body)
        except Exception as e:
            return web._problem(e)[1]
    raise AssertionError(f"no error for {body}")


class FieldsTest(unittest.TestCase):
    def test_each_error_names_its_field(self):
        for change, field in (({"tank": "1/0"}, "tank"), ({"tank": "50%"}, "tank"), ({"tank": "0L"}, "tank"), ({"tank": "full"}, "tank"), ({"tank": "75kWh"}, "tank"),
                              ({"max_speed": "0mph"}, "max_speed"), ({"max_speed": "90"}, "max_speed"), ({"distance": "0km"}, "distance"), ({"distance": "far"}, "distance"),
                              ({"vehicle_weight": "0kg"}, "vehicle_weight"), ({"trailer": "camper"}, "trailer_weight"), ({"trailer": "camper", "trailer_weight": "900000kg"}, "trailer_weight"),
                              ({"trailer_weight": "900kg"}, "trailer"), ({"depart": "soon"}, "depart"), ({"depart": "9999-01-01T10:00"}, "depart"), ({"depart": "0001-01-01T10:00"}, "depart"),
                              ({"temp": "warm"}, "temp"), ({"tolls": "x"}, "tolls"), ({"ferry_wait": "x"}, "ferry_wait"), ({"battery_health": "900"}, "battery_health"),
                              ({"mpg": -3}, "mpg"), ({"mpg": 9000}, "mpg"), ({"price_for": ["US=abc"]}, "price_for"), ({"price_for": ["US=900 USD/gal"]}, "price_for"), ({"cold_starts": -1}, "cold_starts"),
                              ({"stop_time": ["2=x"]}, "stop_time"), ({"reserve": "x"}, "reserve"), ({"start_fuel": "x"}, "start_fuel"),
                              ({"preset": "spaceship"}, "car")):
            got = problem({**TRIP, **change})
            self.assertEqual((got.get("field"), got["kind"]), (field, "input"), f"{change}: {got}")
            self.assertNotIn("--", got["error"], change)
            self.assertNotIn("drivewell", got["error"].lower(), change)

    def test_which_stop_place_fill_up_or_car(self):
        fake = FakeWeb()
        real = fake.get_json
        fake.get_json = lambda url, params=None, **k: [] if "nominatim" in url and "Nowhere" in str(params) else real(url, params, **k)
        got = problem({**TRIP, "stops": ["Boston, MA", "Nowhere at all"]}, fake)
        self.assertEqual((got["field"], got["stop"]), ("stops", 1), got)
        self.assertEqual(problem({**TRIP, "price_for": ["CA=1.5 CAD/L", "US=oops"]})["place"], "US")
        got = problem({**TRIP, "fill": ["100mi", "9999km"]})
        self.assertEqual(got["fill"], 1, got)
        self.assertIn("past the end", got["error"])
        got = problem({"stops": TRIP["stops"], "cars": [{"mpg": 30}, {"mpg": 25, "tank": "50%"}]}, work=api.compare)
        self.assertEqual((got["car"], got["field"]), (1, "tank"))

    def test_commas_and_units(self):
        self.assertAlmostEqual(units.parse_quantity("1,200km", "distance"), 1200)
        self.assertAlmostEqual(units.parse_temperature("20,5C", None), 20.5)

    def test_a_distance_alone_needs_no_weather(self):
        with patch_web(FakeWeb()):
            got = api.estimate({"distance": "300mi", "country": "US", "mpg": 30})
        self.assertIsNone(got["conditions"]["weather"])
        self.assertEqual(problem({"distance": "300mi", "country": "US", "mpg": 30, "temp": "weather"})["field"], "temp")      # asked for, so it says why not


class OutageTest(unittest.TestCase):
    def test_a_service_that_is_down_is_not_your_mistake(self):
        got = trouble.describe(http.FetchError("could not reach nominatim.openstreetmap.org: [Errno 8] nodename nor servname provided"))
        self.assertEqual(got["kind"], "retry")
        self.assertIn("address search isn't answering", got["error"])
        self.assertNotIn("Errno", got["error"])

    def test_no_road_and_no_answer_differ(self):
        from drivewell import routing
        from unittest import mock
        ends = [trip.geo.Place(x, x, x, n, n) for n, x in enumerate("AB")]
        for error, kind in ((GeoError("no driving route found (NoRoute)"), "no_route"), (http.FetchError("router.project-osrm.org answered HTTP 400: Impossible route between points"), "no_route"), (http.FetchError("valhalla1.openstreetmap.de did not answer within 20 s"), "retry")):
            with mock.patch.object(routing.valhalla, "route", side_effect=error), mock.patch.object(routing.osrm, "route", side_effect=error):
                with self.assertRaises(GeoError) as ctx:
                    routing.route(ends)
            self.assertEqual(trouble.describe(ctx.exception)["kind"], kind)

    def test_a_bug_is_not_a_missing_parameter(self):
        from contextlib import redirect_stderr
        from io import StringIO
        with redirect_stderr(StringIO()):
            self.assertEqual(web._problem(KeyError("x"))[1]["kind"], "internal")


class PlainTest(unittest.TestCase):
    def test_no_options_in_the_page(self):
        for text, want in (("the charger is slow (set it with --charge-kw)", "The charger is slow"), ("--tolls 'x': give a number, 0 or more", "'x': give a number, 0 or more"),
                           ("price from May (EU Oil Bulletin (with taxes)) is old", "Price from May (EU Oil Bulletin (with taxes)) is old"),
                           ("unknown preset 'spaceship' (see 'drivewell presets')", "Unknown preset 'spaceship'"),
                           ("unknown preset 'spaceship'; see 'drivewell presets'", "Unknown preset 'spaceship'")):
            self.assertEqual(trouble.plain(text), want)

    def test_notes_to_act_on_come_apart(self):
        with patch_web(FakeWeb()):
            raw = api.estimate({**TRIP, "price_for": ["US=0.2 USD/kWh"]})
        page = api.for_page(raw)
        self.assertEqual([(a["field"], a["retry"]) for a in page["attention"]], [("price_for", False)])
        self.assertEqual(len(page["attention"]) + len(page["notes"]), len(raw["notes"]))
        self.assertNotRegex(json.dumps([page["attention"], page["notes"]]), r"--[a-z]")


class MissingPricesTest(unittest.TestCase):
    def test_each_place_has_its_own_currency_and_unit(self):
        from drivewell.trip import _lacking
        self.assertEqual((_lacking(("US", "TX"), "gasoline")["unit"], _lacking(("MX", None), "gasoline")["unit"], _lacking(("MA", "06"), "diesel")["currency"]), ("gal", "L", "MAD"))

    def test_local_currency_is_the_countrys_own(self):
        with patch_web(FakeWeb()):
            got = api.estimate({**JAPAN, "country": "MA", "price_for": ["MA=13"], "currency": "USD"})
        self.assertEqual(got["regions"][0]["price"]["currency"], "MAD")
        self.assertAlmostEqual(got["cost"]["estimate"], got["energy"]["amount"] * 13 / 10.1687, delta=0.05)
        self.assertIn("frankfurter-wide", {r["id"] for r in got["references"]})

    def test_every_country_has_a_currency(self):
        from drivewell import emissions
        self.assertEqual([c for c in emissions.countries() if not units.currency_for(c)], [])

    def test_petrol_and_diesel_compared(self):
        cars = {"distance": "500km", "country": "JP", "cars": [{"l100km": 6}, {"l100km": 5, "fuel": "diesel"}]}
        with patch_web(FakeWeb()):
            part = api.compare({**cars, "price_for": ["JP=170 JPY/L"]})
            both = api.compare({**cars, "price_for": ["JP=170 JPY/L", "JP=150 JPY/L diesel"]})
        self.assertEqual([(n["country"], n["fuel"]) for n in part["needs"]], [("JP", "diesel")])
        self.assertEqual([bool(c["error"]) for c in part["cars"]], [False, True])
        self.assertEqual([[p["amount"] for p in c["prices"]] for c in both["cars"]], [[170], [150]])
        self.assertEqual({n["fuel"] for n in problem(cars, work=api.compare)["places"]}, {"gasoline", "diesel"})

    def test_electric_car_uses_the_fast_price_if_that_is_all_there_is(self):
        with patch_web(FakeWeb()):
            got = api.estimate({"distance": "100km", "country": "JP", "kwh100km": 16, "charge_price_for": ["JP=45 JPY/kWh"]})
        self.assertEqual(got["regions"][0]["price"]["amount"], 45)

    def test_plausible_prices_pass(self):
        with patch_web(FakeWeb()):
            api.estimate({**JAPAN, "price_for": ["JP=170 JPY/L"]})
        self.assertEqual(prices.own("60 UAH/L").currency, "UAH")


@unittest.skipUnless(shutil.which("node"), "needs node")
class PageTest(unittest.TestCase):
    """The page goes to the field, marks it and says what it needs."""

    def test_page(self):
        with patch_web(FakeWeb()):
            result = api.for_page(api.estimate(TRIP))
            compared = api.for_page(api.compare({"distance": "500km", "country": "JP", "price_for": ["JP=170 JPY/L"], "cars": [{"l100km": 6}, {"l100km": 5, "fuel": "diesel"}]}))
        result["attention"].append({"text": "Part of this route charges a toll.", "field": "tolls", "retry": False, "place": None})
        said = {"price": problem(JAPAN), "down": trouble.describe(http.FetchError("could not reach nominatim.openstreetmap.org: x")), "tank": problem({**TRIP, "tank": "50%"}),
                "trailer_weight": problem({**TRIP, "trailer": "boat"}), "max_speed": problem({**TRIP, "max_speed": "fast"}), "depart": problem({**TRIP, "depart": "9999-01-01T10:00"}),
                "stop": {"error": "Couldn't find it.", "kind": "input", "field": "stops", "stop": 1}, "no_route": {"error": "There's no road.", "kind": "no_route", "field": "stops"},
                "fill": problem({**TRIP, "fill": ["9999km"]})}
        with tempfile.TemporaryDirectory() as tmp:
            names = []
            for name, data in (("one", result), ("many", compared), ("said", said)):
                names.append(Path(tmp, name + ".json"))
                names[-1].write_text(json.dumps(data))
            done = subprocess.run(["node", HERE / "page_check.js", "--problems", HERE.parent / "drivewell" / "static" / "index.html", *names], capture_output=True, text=True, timeout=60)
        self.assertEqual((done.returncode, done.stdout), (0, "problems ok\n"), done.stderr)

    def test_page_and_server_are_the_same_version(self):
        page = (HERE.parent / "drivewell" / "static" / "index.html").read_text(encoding="utf-8")
        self.assertEqual(int(re.search(r"const VERSION = (\d+);", page)[1]), api.PAGE)


class TripAndFormattingRegressionTest(unittest.TestCase):
    def test_negative_money_and_negative_zero(self):
        self.assertEqual(units.money(-5.2, "USD"), "-$5.20")
        self.assertEqual(units.money(-5.2, "CAD"), "-CA$5.20")
        self.assertEqual(units.money(-5.2, "NZD"), "-NZ$5.20")
        self.assertEqual(units.money(-5.2, "AUD"), "-A$5.20")
        self.assertEqual(units.money(-5.2, "EUR"), "-€5.20")
        self.assertEqual(units.money(-5.2, "GBP"), "-£5.20")
        self.assertEqual(units.money(-5.2, "NOK"), "-5.20 NOK")
        self.assertEqual(units.money(-5.2, None), "-5.20")
        self.assertEqual(units.money(-0.001, "USD"), "$0.00")
        self.assertEqual(units.money(-0.0, "EUR"), "€0.00")
        self.assertEqual(units.money(-0.0001, "NOK"), "0.00 NOK")

    def test_trouble_words_technical_and_trailing_period(self):
        self.assertEqual(trouble.WORDS["price"], "your own price")
        self.assertEqual(trouble.plain("give --price"), "Give your own price")
        self.assertEqual(trouble.service("NextGIS returned 403"), "station map")
        for msg in ("couldn't look up fuel stations (no Overpass server answered); suggesting stops by distance instead",
                    "couldn't look up fuel stations (no elements in the answer); suggesting stops by distance instead",
                    "couldn't look up fuel stations (NextGIS answered 403); suggesting stops by distance instead"):
            cleaned = trouble.plain(msg)
            self.assertNotIn("Overpass", cleaned)
            self.assertNotIn("elements", cleaned)
            self.assertNotIn("NextGIS", cleaned)
            self.assertEqual(cleaned, "Couldn't look up fuel stations; suggesting stops by distance instead")
        self.assertEqual(trouble.plain("no automatic price (--price.)"), "No automatic price.")
        self.assertEqual(trouble.plain("no automatic price (--price)."), "No automatic price.")
        self.assertEqual(trouble.plain("no automatic price. (--price.)"), "No automatic price.")

    def test_charge_price_for_unused_place_reserve_and_home_sentinel(self):
        # Implausible fast-charger price tags charge_price_for (both EV fallback and public charging)
        got = problem({"distance": "100km", "country": "JP", "kwh100km": 16, "charge_price_for": ["JP=900 USD/kWh"]})
        self.assertEqual((got.get("field"), got.get("place")), ("charge_price_for", "JP"))
        got_pub = problem({"stops": ["Chicago, IL", "Denver, CO"], "kwh100km": 18, "price": 0.3, "no_stations": True,
                           "charge_price_for": ["US=900 USD/kWh"]})
        self.assertEqual((got_pub.get("field"), got_pub.get("place")), ("charge_price_for", "US"))

        # Unused-price Note includes actual place (never None)
        with patch_web(FakeWeb()):
            raw = api.estimate({**TRIP, "price_for": ["US=0.2 USD/kWh"]})
        page = api.for_page(raw)
        self.assertEqual(page["attention"][0]["place"], "US")

        # reserve >= tank rejected even without charge_to
        got_res = problem({**TRIP, "tank": "40L", "reserve": "40L"})
        self.assertEqual(got_res.get("field"), "reserve")
        got_ev_res = problem({"distance": "100km", "country": "US", "kwh100km": 18, "tank": "50kWh", "reserve": "100%", "price": 0.2})
        self.assertEqual(got_ev_res.get("field"), "reserve")

        # home == "start" sentinel uses start_country
        with patch_web(FakeWeb()):
            r = trip.plan_trip(trip.TripRequest(stops=["Berlin", "Paris"], economy=trip.economies.manual(l100km=6),
                                                price=1.8, home="start", find_stations=False, weather=False))
        self.assertEqual(r["grades"][0]["home"], "DE")

    def test_phev_mild_baseline_100pct_battery_and_region_reconcile(self):
        from dataclasses import replace
        from drivewell.model import Conditions, Economy
        phev = replace(trip.economies.manual(mpg=50), hybrid=True, plug=Economy("electric", 15.0, 18.0, 16.5, "electricity", tank=12.0))
        with patch_web(FakeWeb()):
            # 100%-battery PHEV: consumption reports electric economy, region cost matches estimate
            short = trip.plan_trip(trip.TripRequest(distance_km=16.0, country="US", region="MA", economy=phev,
                                                    price=3.0, charge_price=0.2, weather=False))
            self.assertEqual(short["energy"]["amount"], 0.0)
            self.assertEqual(short["consumption"]["unit"], "kWh/100 km")
            self.assertAlmostEqual(sum(g["cost"] for g in short["regions"]), short["cost"]["estimate"], delta=0.02)

            # Cold-weather PHEV: mild baseline in factors uses full mild-weather battery charge
            cold = trip.plan_trip(trip.TripRequest(distance_km=120.0, country="US", region="MA", economy=phev,
                                                   price=4.0, charge_price=0.1, conditions=Conditions(temp_c=-7.0),
                                                   explain=True, weather=False))
            temp_factor = next((f for f in cold["factors"]["rows"] if f["id"] == "temperature"), None)
            self.assertIsNotNone(temp_factor)
            self.assertGreater(temp_factor["cost_share"], 0.05)

    def test_cross_border_ev_premium_negative_premium_and_regions(self):
        from drivewell.routing.base import Route, Segment
        ev = trip.economies.manual(kwh100km=20.0)
        segs = [Segment(200.0, 100.0, 100.0, "motorway", country="DE", region="BY"),
                Segment(200.0, 100.0, 100.0, "motorway", country="FR", region="GE")]
        rt = Route(400_000, 14400, [(400_000, 14400)], segs, [[11.0, 48.0], [7.0, 48.5]], "valhalla", detailed=True)
        p_a = trip.geo.Place("A", "A", "A", 48.0, 11.0, country_code="DE", region_code="BY")
        p_b = trip.geo.Place("B", "B", "B", 48.5, 7.0, country_code="FR", region_code="GE")
        # Same charger price (0.50 EUR) right before border vs right after border must produce the same cost (no double-spread!)
        with patch_web(FakeWeb()):
            r_de = trip.plan_trip(trip.TripRequest(stops=["A", "B"], economy=ev, tank=60.0, find_stations=False, weather=False, hills=False,
                                                   power_prices={"DE": prices.own("0.40 EUR/kWh"), "FR": prices.own("0.20 EUR/kWh")},
                                                   charge_price=prices.own("0.50 EUR/kWh"), fills=[("195km", None)]),
                                  places=[p_a, p_b], route=rt)
            r_fr = trip.plan_trip(trip.TripRequest(stops=["A", "B"], economy=ev, tank=60.0, find_stations=False, weather=False, hills=False,
                                                   power_prices={"DE": prices.own("0.40 EUR/kWh"), "FR": prices.own("0.20 EUR/kWh")},
                                                   charge_price=prices.own("0.50 EUR/kWh"), fills=[("205km", None)]),
                                  places=[p_a, p_b], route=rt)
            self.assertAlmostEqual(r_de["cost"]["estimate"], r_fr["cost"]["estimate"], delta=0.1)
            self.assertAlmostEqual(sum(g["cost"] for g in r_de["regions"]), r_de["cost"]["estimate"], delta=0.05)

            # Negative premium emits an explanatory note
            cheap = trip.plan_trip(trip.TripRequest(stops=["A", "B"], economy=ev, tank=60.0, find_stations=False, weather=False, hills=False,
                                                    price=prices.own("0.40 EUR/kWh"), charge_price=prices.own("0.20 EUR/kWh"),
                                                    fills=[("200km", None)]),
                                   places=[p_a, p_b], route=rt)
            self.assertLess(cheap["charging"]["premium"], -0.01)
            self.assertTrue(any("less than the home electricity price" in n for n in cheap["notes"]))

    def test_nz_ruc_excludes_ferry_and_converts_currency(self):
        from drivewell.routing.base import Route, Segment
        ev = trip.economies.manual(kwh100km=16.0)
        segs = [Segment(100.0, 90.0, 90.0, "primary", country="NZ"),
                Segment(90.0, 30.0, road_class="ferry", ferry=True, country="NZ")]
        rt = Route(190_000, 14800, [(190_000, 14800)], segs, [[174.7, -41.3], [174.0, -41.2]], "valhalla", detailed=True)
        p_a = trip.geo.Place("Wellington", "Wellington", "Wellington", -41.3, 174.7, country_code="NZ")
        p_b = trip.geo.Place("Picton", "Picton", "Picton", -41.2, 174.0, country_code="NZ")
        with patch_web(FakeWeb()):
            r = trip.plan_trip(trip.TripRequest(stops=["Wellington", "Picton"], economy=ev, currency="USD",
                                                find_stations=False, weather=False, hills=False),
                               places=[p_a, p_b], route=rt)
        ruc = r["road_charges"][0]
        self.assertAlmostEqual(ruc["km"], 100.0, places=1)
        self.assertEqual(ruc["amount"], 7.6)
        self.assertEqual((ruc["currency"], ruc["display_currency"]), ("NZD", "USD"))
        self.assertEqual(ruc["converted"], ruc["display_cost"])
        self.assertLess(ruc["display_cost"], ruc["amount"])

    def test_compare_does_not_leak_car0_refs_and_grid_co2_region_label(self):
        from drivewell.routing.base import Route, Segment
        with patch_web(FakeWeb()):
            # Car 0 is a preset ("rough-typical"), Car 1 is an EPA vehicle; Car 1 must not get "rough-typical"
            kept = {}
            r0 = trip.plan_trip(trip.TripRequest(stops=["Boston, MA", "New York, NY"], economy=trip.economies.from_preset(
                __import__("drivewell.presets", fromlist=["get"]).get("hd-pickup-gas")), find_stations=False, weather=False), kept=kept)
            r1 = trip.plan_trip(trip.TripRequest(stops=["Boston, MA", "New York, NY"], economy=trip.economies.manual(mpg=30),
                                                 find_stations=False, weather=False), kept=kept)
            self.assertIn("rough-typical", {x["id"] for x in r0["references"]})
            self.assertNotIn("rough-typical", {x["id"] for x in r1["references"]})

            # Canadian provinces show CA-BC and CA-AB separately (ECCC NIR provincial grids)
            segs = [Segment(50.0, 90.0, 90.0, "motorway", country="CA", region="BC"),
                    Segment(50.0, 90.0, 90.0, "motorway", country="CA", region="AB")]
            rt = Route(100_000, 4000, [(100_000, 4000)], segs, [[-123.1, 49.2], [-114.1, 51.0]], "valhalla", detailed=True)
            p_a = trip.geo.Place("A", "A", "A", 49.2, -123.1, country_code="CA", region_code="BC")
            p_b = trip.geo.Place("B", "B", "B", 51.0, -114.1, country_code="CA", region_code="AB")
            r_ca = trip.plan_trip(trip.TripRequest(stops=["A", "B"], economy=trip.economies.manual(kwh100km=18),
                                                   grid_co2={"CA-BC": 15.0}, find_stations=False, weather=False, hills=False),
                                  places=[p_a, p_b], route=rt)
            self.assertEqual([g["where"] for g in r_ca["emissions"]["grids"]], ["CA-BC", "CA-AB"])

            # Non-US/CA --grid-co2 DE-BY=200 prints DE-BY (not duplicate DE)
            segs_de = [Segment(50.0, 90.0, 90.0, "motorway", country="DE", region="BY"),
                       Segment(50.0, 90.0, 90.0, "motorway", country="DE", region="BE")]
            rt_de = Route(100_000, 4000, [(100_000, 4000)], segs_de, [[11.5, 48.1], [13.4, 52.5]], "valhalla", detailed=True)
            p_de1 = trip.geo.Place("A", "A", "A", 48.1, 11.5, country_code="DE", region_code="BY")
            p_de2 = trip.geo.Place("B", "B", "B", 52.5, 13.4, country_code="DE", region_code="BE")
            r_de = trip.plan_trip(trip.TripRequest(stops=["A", "B"], economy=trip.economies.manual(kwh100km=18),
                                                   grid_co2={"DE-BY": 200.0}, find_stations=False, weather=False, hills=False),
                                  places=[p_de1, p_de2], route=rt_de)
            self.assertEqual([g["where"] for g in r_de["emissions"]["grids"]], ["DE-BY", "DE"])

    def test_price_failures_stale_prices_rain_cold_starts_snow_and_locate(self):
        from dataclasses import replace
        from datetime import datetime, timezone
        from unittest import mock
        from drivewell import weather
        from drivewell.model import Conditions, Economy

        # 1. _battery_price FetchError sets retry=True on NeedsPrice and appends retry Note
        phev = replace(trip.economies.manual(mpg=50), hybrid=True, plug=Economy("electric", 15.0, 18.0, 16.5, "electricity", tank=12.0))
        notes = []
        with mock.patch.object(prices, "lookup", side_effect=http.FetchError("api.eia.gov did not answer")):
            with self.assertRaises(trip.NeedsPrice) as ctx:
                trip._battery_price(trip.TripRequest(economy=phev), {("US", "MA"): {"km": 50, "fuel": 2, "kwh": 5}},
                                    None, "USD", set(), notes)
        self.assertTrue(ctx.exception.retry)
        self.assertTrue(any(isinstance(n, trouble.Note) and n.retry for n in notes))

        # 2. _price FetchError with EV charge_price fallback appends clean retry Note (no raw exception)
        with patch_web(FakeWeb()), mock.patch.object(prices, "lookup", side_effect=http.FetchError("api.eia.gov answered HTTP 429: rate limit")):
            r_fb = trip.plan_trip(trip.TripRequest(distance_km=50.0, country="US", region="MA", economy=trip.economies.manual(kwh100km=18),
                                                   charge_price=0.5, weather=False))
        retry_notes = [n for n in r_fb["notes"] if isinstance(n, trouble.Note) and n.retry]
        self.assertTrue(retry_notes)
        self.assertNotIn("HTTP 429", retry_notes[0])

        # 3. Stale prices include country names, don't drop second country with same as_of, and cover electricity
        with patch_web(FakeWeb()), mock.patch("drivewell.world_prices.age_days", lambda *a: 250):
            r_eu = trip.plan_trip(trip.TripRequest(stops=["Berlin", "Paris"], economy=trip.economies.manual(l100km=6),
                                                   find_stations=False, weather=False))
            stale = [n for n in r_eu["notes"] if "fuel price is from" in n]
            self.assertEqual(len(stale), 2)
            self.assertEqual({n.place for n in stale}, {"DE", "FR"})
            r_ev_ca = trip.plan_trip(trip.TripRequest(distance_km=100.0, country="CA", region="QC",
                                                      economy=trip.economies.manual(kwh100km=18), weather=False))
            self.assertTrue(any("CA electricity price is from" in n for n in r_ev_ca["notes"]))

        # 4. Light precipitation in US units never prints 0.00 in/h
        sky_light = weather.Sky(0.0, 0.0, 0.08)
        text_us = trip._sky_text(sky_light, trip.Display(True, False))
        self.assertIn("< 0.01 in/h", text_us)
        self.assertNotIn("0.00 in/h", text_us)

        # 5. --cold-starts 0 suppresses -10C warm-up warning; out-of-window rain does not trigger snow warning
        with patch_web(FakeWeb()):
            r_zero = trip.plan_trip(trip.TripRequest(distance_km=100.0, country="US", region="MA", economy=trip.economies.manual(mpg=30),
                                                     price=3.0, conditions=Conditions(temp_c=-15.0), cold_starts=0, weather=False))
            self.assertFalse(any("warm-up formula stops" in n for n in r_zero["notes"]))

        start_ts = int(datetime(2026, 12, 14, 10, 0, tzinfo=timezone.utc).timestamp())
        # Freezing and dry during the trip (10:00-11:00), rainy and warm 12 hours later
        p0 = weather.Place(0.0, 42.0, -71.0,
                           {start_ts: -2.0, start_ts + 3600: -2.0, start_ts + 12 * 3600: 10.0},
                           timezone.utc,
                           {start_ts: (0.0, 0.0, 0.0), start_ts + 3600: (0.0, 0.0, 0.0), start_ts + 12 * 3600: (0.0, 0.0, 5.0)})
        w_dry = weather.Weather([p0], float(start_ts), "forecast")
        run_dry = trip.run_model([trip.Segment(50.0, 50.0, 50.0, "primary")], trip.economies.manual(mpg=30),
                                 Conditions(depart=datetime(2026, 12, 14, 10, 0), weather=w_dry))
        t_notes = trip._temperature_notes(trip.economies.manual(mpg=30), Conditions(depart=datetime(2026, 12, 14, 10, 0), weather=w_dry),
                                          run_dry, trip.Display(False, False))
        self.assertFalse(any("may snow" in n for n in t_notes))

        # 6. _locate EV wording & singular/plural, and _for_battery preserves Note metadata
        prof = trip.refuel.Profile([0.0, 100.0], [0.0, 20.0])
        one = [trip.refuel.Candidate(50.0, "C1", 0.5, {"osm": "node/1"})]
        with self.assertRaisesRegex(ValueError, "there is 1 charger on this route"):
            trip._locate("station 2", [], None, prof, 1.0, trip.Display(False, True), lambda: one)
        with self.assertRaisesRegex(ValueError, "charger node/99 isn't on this route"):
            trip._locate("node/99", [], None, prof, 1.0, trip.Display(False, True), lambda: one)
        with self.assertRaisesRegex(ValueError, "the chargers along the route"):
            trip._locate("station 1", [], None, prof, 1.0, trip.Display(False, True), lambda: [])
        note_in = trouble.Note("couldn't look up fuel stations (x)", retry=True)
        note_out = trip._for_battery(note_in)
        self.assertIsInstance(note_out, trouble.Note)
        self.assertTrue(note_out.retry)
        self.assertIn("charging stations", note_out)

    def test_charge_to_charger_notes_simulate_electric_and_rated_capacity(self):
        from dataclasses import replace
        from drivewell import fuels
        from drivewell.model import Economy
        from drivewell.volume import Amount

        phev = replace(trip.economies.manual(mpg=30), hybrid=True, tank=30.0,
                       plug=Economy("electric", 15.0, 18.0, 16.5, "electricity", tank=6.0))
        with patch_web(FakeWeb()):
            # 1. --charge-to must NOT cap PHEV gasoline tank fills, and emits the EV-only note
            r_phev = trip.plan_trip(trip.TripRequest(distance_km=700.0, country="DE", economy=phev, price=1.8, charge_price=0.3,
                                                     charge_to=Amount(share=0.5, to_level=True, text="50%"),
                                                     find_stations=False, weather=False))
            self.assertTrue(any("charging limit only applies to electric" in n for n in r_phev["notes"]), r_phev["notes"])
            self.assertFalse(any("battery health" in n for n in r_phev["notes"]), r_phev["notes"])
            self.assertTrue(r_phev["fills"])
            self.assertGreater(r_phev["fills"][0]["level_after_share"], 0.6)

            # 2. Petrol car with --charge-to below reserve doesn't error and doesn't cap tank
            r_gas = trip.plan_trip(trip.TripRequest(distance_km=800.0, country="DE", economy=trip.economies.manual(l100km=7),
                                                    tank=40.0, price=1.8, charge_to=Amount(share=0.1, to_level=True, text="10%"),
                                                    find_stations=False, weather=False))
            self.assertTrue(any("charging limit only applies to electric" in n for n in r_gas["notes"]))
            self.assertTrue(r_gas["fills"])
            self.assertGreater(r_gas["fills"][0]["level_after_share"], 0.5)

            # 3. PHEV with battery_health alone emits no unused-option note; petrol with battery_health alone does
            r_bh_phev = trip.plan_trip(trip.TripRequest(distance_km=100.0, country="DE", economy=phev, price=1.8, charge_price=0.3,
                                                        battery_health=0.85, weather=False))
            self.assertFalse(any("battery health" in n for n in r_bh_phev["notes"]))
            r_bh_gas = trip.plan_trip(trip.TripRequest(distance_km=100.0, country="DE", economy=trip.economies.manual(l100km=7),
                                                       price=1.8, battery_health=0.85, weather=False))
            self.assertTrue(any("only apply to electric" in n for n in r_bh_gas["notes"]))

            # 4. Charger speed note is deduplicated even with min_charger_kw + multiple ;150kW fills
            r_dup = trip.plan_trip(trip.TripRequest(distance_km=400.0, country="DE", economy=trip.economies.manual(l100km=7),
                                                    price=1.8, min_charger_kw=150.0,
                                                    fills=[("100km", None, 150.0), ("200km", None, 250.0)],
                                                    find_stations=False, weather=False))
            speed_notes = [n for n in r_dup["notes"] if "charger speeds only apply" in n]
            self.assertEqual(len(speed_notes), 1, speed_notes)

            # 5. refuel.simulate receives electric=True on EV with suggest_stops=False
            r_ev_nosug = trip.plan_trip(trip.TripRequest(distance_km=600.0, country="DE", economy=trip.economies.manual(kwh100km=20),
                                                         tank=50.0, price=0.35, suggest_stops=False, find_stations=False, weather=False))
            self.assertTrue(any("the charge drops below your reserve" in w for w in r_ev_nosug["tank"]["warnings"]), r_ev_nosug["tank"]["warnings"])
            self.assertTrue(any("the battery runs flat" in w for w in r_ev_nosug["tank"]["warnings"]), r_ev_nosug["tank"]["warnings"])

            # 6. EV tank includes rated_capacity only when usable capacity is reduced by health or cold
            r_ev_warm = trip.plan_trip(trip.TripRequest(distance_km=100.0, country="DE", economy=trip.economies.manual(kwh100km=18),
                                                        tank=60.0, price=0.35, weather=False))
            self.assertNotIn("rated_capacity", r_ev_warm["tank"])
            r_ev_deg = trip.plan_trip(trip.TripRequest(distance_km=100.0, country="DE", economy=trip.economies.manual(kwh100km=18),
                                                       tank=60.0, battery_health=0.8, price=0.35, weather=False))
            self.assertEqual(r_ev_deg["tank"]["rated_capacity"], 60.0)
            self.assertEqual(r_ev_deg["tank"]["capacity"], 48.0)

        # 7. Requirement.describe() uses clean user-facing text (no "89+ RON")
        self.assertEqual(fuels.requirement("regular").describe(), "regular gasoline")
        self.assertEqual(fuels.requirement("midgrade").describe(), "midgrade gasoline (89 AKI / 93 RON)")
        self.assertEqual(fuels.requirement("premium").describe(), "premium gasoline (91 AKI / 95 RON)")
        self.assertEqual(fuels.requirement("diesel").describe(), "diesel")
        self.assertEqual(fuels.requirement("cng").describe(), "CNG")
        self.assertEqual(fuels.requirement("e85").describe(), "E85")
        self.assertEqual(fuels.requirement("electricity").describe(), "electricity")

    def test_100pct_phev_details_double_and_and_grid_co2_note(self):
        from drivewell import resistance, towing, weather
        from drivewell.model import Conditions

        # 1. 100%-battery PHEV with fuel override does not leak fuel-side details into kWh consumption.details
        with patch_web(FakeWeb()):
            r = api.estimate({"distance": "10km", "country": "US", "vehicle_id": "250",
                              "mpg": 40, "price": 3.5, "charge_price": 0.2, "temp": "mild"})
        self.assertEqual(r["energy"]["amount"], 0.0)
        self.assertEqual(r["consumption"]["unit"], "kWh/100 km")
        self.assertEqual(r["consumption"]["details"], "EPA rating")
        self.assertNotIn("replaces", r["consumption"]["details"])
        self.assertNotIn("MPG", r["consumption"]["details"])

        # 1b. UK PHEV on a 100%-battery trip doesn't leak fuel-side L/100 km rating into consumption.details
        with patch_web(FakeWeb()):
            r_uk = api.estimate({"distance": "10km", "country": "GB", "vehicle_id": "uk-09c0c87e",
                                 "charge_price": 0.25, "temp": "mild"})
        self.assertEqual(r_uk["energy"]["amount"], 0.0)
        self.assertEqual(r_uk["consumption"]["unit"], "kWh/100 km")
        self.assertIn("UK government electric rating", r_uk["consumption"]["details"])
        self.assertNotIn("L/100 km", r_uk["consumption"]["details"])

        # 1c. Factors: mixed PHEV _warmup counts only fuel starts; unpriced $0 baseline keeps cost_change=0; XK label
        from drivewell import factors
        with patch_web(FakeWeb()):
            r_mix = api.estimate({"distance": "60km", "country": "US", "vehicle_id": "250",
                                  "cold_starts": 2, "temp": "mild", "price": 3.5, "charge_price": 0.2})
            warm = next(row for row in r_mix["factors"]["rows"] if row["id"] == "warmup")
            self.assertTrue(warm["value"].startswith("1 cold start,"), warm["value"])
            r_jp = api.estimate({"distance": "10km", "country": "JP", "vehicle_id": "250",
                                 "charge_price": 0.2, "temp": "mild"})
            car_row = next(row for row in r_jp["factors"]["rows"] if row["id"] == "car")
            self.assertEqual(car_row["cost_change"], 0.0)
            self.assertEqual(car_row["cost_share"], 0.0)
        self.assertEqual(factors.PRICE_LABEL["XK"], "Kosovo")

        # 2. describe_economy never produces double "and" ("and wind and rain")
        econ = trip.economies.manual(mpg=30)
        path = resistance.build_path([[0.0, 0.0], [1.0, 0.0]], [0.0, 100.0], 100.0, [(0.0, 0.0), (100.0, 500.0)])
        w = weather.Weather([weather.Place(0.0, 0.0, 0.0, {0: 20.0})], None, "today")
        c_no_trailer = trip.describe_economy(econ, Conditions(path=path, weather=w), trip.Display(True, False), econ.combined)
        self.assertNotIn("and wind and rain", c_no_trailer["used"])
        self.assertIn("hills, wind and rain", c_no_trailer["used"])
        c_trailer = trip.describe_economy(econ, Conditions(path=path, weather=w, trailer=towing.Trailer("camper", 1000.0)),
                                          trip.Display(True, False), econ.combined)
        self.assertIn("hills, wind, rain and the trailer", c_trailer["used"])

        # 3. Missing grid CO2 emits an actionable Note(..., "grid_co2", place=country) surfaced by api.for_page()
        with patch_web(FakeWeb()):
            raw = trip.plan_trip(trip.TripRequest(distance_km=100.0, country="ZZ", economy=trip.economies.manual(kwh100km=18),
                                                  price=0.25, weather=False))
        grid_notes = [n for n in raw["notes"] if isinstance(n, trouble.Note) and n.field == "grid_co2"]
        self.assertEqual(len(grid_notes), 1, raw["notes"])
        self.assertEqual(grid_notes[0].place, "ZZ")
        page = api.for_page(raw)
        att = [a for a in page["attention"] if a["field"] == "grid_co2"]
        self.assertEqual(len(att), 1, page["attention"])
        self.assertEqual(att[0]["place"], "ZZ")
        self.assertNotIn("--grid-co2", att[0]["text"])


if __name__ == "__main__":
    unittest.main()
