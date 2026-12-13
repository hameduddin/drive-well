"""Trip files, stop lists, comparing cars, what drives the cost, world cars, and the MCP server. All offline."""
import base64
import contextlib
import http.client
import io
import json
import os
import shutil
import subprocess
import tempfile
import threading
import unittest
import zipfile
from datetime import date, timedelta
from pathlib import Path
from unittest import mock

from tests.fakes import FakeWeb, patch_web
from drivewell import api, cli, demos, explain, files, integrations, mcp, prices, trip, vehicles, web, yamlite

HERE = Path(__file__).parent
TRIP = {"round_trip": True, "no_ferries": True, "depart": "2030-01-04 17:00", "temp": "-5C", "truck_height": "3.5m", "price_for": ["US-MA=3.49", "CA=1.65 CAD/L"], "fill": ["Hartford, CT=to 3/4"],
        "stops": [{"place": "Boston, MA"}, {"place": "Hartford, CT", "time": "45min"}, {"place": "New York, NY", "at": "40.7128,-74.006"}],
        "cars": [{"car": "2020 Honda Civic 4Dr", "option": "1", "adjust": -8, "tank": "47L"}, {"name": "My EV", "kwh100km": 17}]}
SOON = f"{date.today() + timedelta(days=3)} 17:00"


def run(*args: str, web: FakeWeb | None = None) -> str:
    out = io.StringIO()
    with patch_web(web or FakeWeb()), contextlib.redirect_stdout(out), contextlib.redirect_stderr(out), \
            mock.patch("sys.stdin.isatty", return_value=False):
        code = cli.main(list(args))
    assert not code, out.getvalue()
    return out.getvalue()


@unittest.skipUnless(shutil.which("node"), "needs node")
class PageTest(unittest.TestCase):
    def test_files_dragging_and_comparing(self):
        with tempfile.TemporaryDirectory() as tmp, patch_web(FakeWeb()):
            answers = {"estimate": api.estimate({"stops": ["Boston, MA", "Hartford, CT", "New York, NY"], "vehicle_id": "100", "depart": SOON, "temp": "-5C", "units": "us"}),
                       "compare": api.compare({"stops": ["Boston, MA", "New York, NY"], "cars": TRIP["cars"]}),
                       "opened": api.read_file(files.dump(TRIP, "json"), "trip.json")}
            for name, answer in answers.items():
                Path(tmp, name).write_text(json.dumps(answer))
            page = HERE.parent / "drivewell" / "static" / "index.html"
            done = subprocess.run(["node", HERE / "page_check.js", "--files", page, *(Path(tmp, n) for n in answers)], capture_output=True, text=True, timeout=60)
            self.assertEqual(done.returncode, 0, done.stderr)
            shown, sent = done.stdout.split("-----\n")
            for text in ("2020 Honda Civic 4Dr", "My EV", "lowest CO₂e", "cheapest", "Full estimate", "Ratings and prices used"):
                self.assertIn(text, shown)
            self.assertNotRegex(shown, r"\[object|undefined|NaN|\bnull\b")
            # what the page saves opens as the same trip
            sent = json.loads(sent)
            again = files.read(api.write_file(sent["trip"], "yaml", sent["names"], sent["cars"]), "trip.yaml")["trip"]
        self.assertEqual([s["place"].split(",")[0] for s in again["stops"]], ["Boston", "Hartford", "New York"])
        self.assertEqual((again["stops"][1]["time"], again["stops"][2]["at"], again["truck_height"]), ("45min", "40.712800,-74.006000", "3.5m"))
        self.assertEqual([c.get("car") or c.get("name") for c in again["cars"]], ["2020 Honda Civic 4Dr", "My EV"])
        self.assertEqual((again["price_for"], again["charge_price_for"]), (["US-MA=3.49", "CA=1.65 CAD/L"], ["DE=0.59 EUR/kWh"]))

    def test_no_empty_card_or_disclaimer(self):
        page = (HERE.parent / "drivewell" / "static" / "index.html").read_text()
        self.assertNotIn("private details", page)
        self.assertIn('<main id="page" class="blank">', page)      # no result card until there is a result


class FilesTest(unittest.TestCase):
    def test_round_trips(self):
        checked = files.check(TRIP)[0]
        for fmt in files.FORMATS:
            with self.subTest(fmt):
                got = files.read(files.dump(checked, fmt), f"trip.{fmt}")
                self.assertEqual((got["kind"], got["trip"], got["notes"]), ("trip", checked, []))
                self.assertEqual(files.format_of("", files.dump(checked, fmt)), fmt)

    def test_awkward_text_survives(self):
        trip = {"stops": [{"place": 'Café "Zoë": #1, 北京 \\ back'}, {"place": "yes"}, {"place": "- 5 [a] {b}"}], "price_for": ["DE=1.79"]}
        for fmt in files.FORMATS:
            self.assertEqual(files.read(files.dump(trip, fmt), f"x.{fmt}")["trip"], trip, fmt)

    def test_stop_lists(self):
        want = ["Boston, MA", "New York, NY"]
        lists = {"a.csv": "Name,Address,Notes\nHome,\"Boston, MA\",x\nWork,\"New York, NY\",\n", "b.csv": "address;county\nBoston, MA;Suffolk\nNew York, NY;Kings\n",
                 "c.txt": "# my stops\nBoston, MA\n\nNew York, NY\n", "d.yaml": "- Boston, MA\n- New York, NY\n", "e.json": json.dumps(want),
                 "f.toml": 'stops = ["Boston, MA", "New York, NY"]\n', "g.json": json.dumps({"destinations": [{"address": x} for x in want]})}
        for name, text in lists.items():
            with self.subTest(name):
                got = files.read(text, name)
                self.assertEqual((got["kind"], [s["place"] for s in got["trip"]["stops"]]), ("stops", want))

    def test_refused(self):
        for text, name, why in (("", "a.csv", "empty"), ('{"stops": ', "a.json", "line 1"), ("wheels = 4", "a.toml", "unknown setting"), ("a: &x 1", "a.yaml", ""),
                                (json.dumps([f"Town {i}" for i in range(60)]), "a.json", "50"), (json.dumps({"cars": [{"mpg": 1}] * 9}), "a.json", "8 cars")):
            with self.subTest(text[:20]), self.assertRaisesRegex(ValueError, why):
                files.read(text, name)

    def test_keys_are_never_written(self):
        self.assertNotIn("SECRET", files.dump(files.from_body({"stops": ["A", "B"], "mpg": 30, "eia_key": "SECRET"}), "toml"))
        trip, notes = files.check({"eia_key": "SECRET", "stops": ["A", "B"]})
        self.assertNotIn("eia_key", trip)
        self.assertIn("API key", notes[0])

    def test_yaml(self):
        self.assertEqual(yamlite.loads("a: 1\nb:\n  - x: 'it''s'\n    y: [1, two]\n  - z\nc: true # no\nd: null\n"), {"a": 1, "b": [{"x": "it's", "y": [1, "two"]}, "z"], "c": True, "d": None})


class CommandLineTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def test_trip_file(self):
        trip = self.dir / "trip.toml"
        run("Boston, MA", "New York, NY", "--car", "2020 Honda Civic 4Dr", "--option", "1", "--max-speed", "65mph", "--save-config", str(trip))
        text = run("--config", str(trip))
        self.assertIn("2020 Honda Civic 4Dr", text)
        self.assertIn("max 105 km/h", text)
        self.assertIn("My", run("compare", "--config", str(trip), "--car", "2020 Honda Civic 4Dr", "--car", "mpg=20; name=My old one"))
        yaml = self.dir / "trip.yaml"
        run("config", str(trip), "-o", str(yaml))
        self.assertEqual(files.read(yaml.read_text(), "trip.yaml"), files.read(trip.read_text(), "trip.toml"))
        self.assertEqual(json.loads(run("config", str(trip), "--to", "json"))["max_speed"], "65mph")

    def test_options_go_over_the_file(self):
        trip = self.dir / "trip.json"
        trip.write_text(json.dumps({"stops": ["Boston, MA", "New York, NY"], "max_speed": "65mph", "mpg": 30}))
        text = run("--config", str(trip), "--max-speed", "55mph")
        self.assertIn("max 89 km/h", text)

    def test_stops_file(self):
        stops = self.dir / "stops.csv"
        stops.write_text("place\n\"Boston, MA\"\n\"Hartford, CT\"\n\"New York, NY\"\n")
        self.assertRegex(run("--stops-file", str(stops), "--mpg", "30"), "Boston.*Hartford.*New York")

    def test_compare(self):
        web = FakeWeb()
        out = json.loads(run("compare", "Boston, MA", "New York, NY", "--car", "2020 Honda Civic 4Dr; option=1", "--car", "kwh100km=17; name=My EV", "--json", web=web))
        self.assertEqual([c["name"] for c in out["cars"]][1], "My EV")
        one = json.loads(run("Boston, MA", "New York, NY", "--car", "2020 Honda Civic 4Dr", "--option", "1", "--json"))
        self.assertAlmostEqual(out["cars"][0]["cost"], one["total_cost"], places=2)      # the same as by itself
        self.assertEqual(out["lowest_co2"], 1)
        self.assertEqual(sum(u.endswith("/route") for u, _ in web.calls), 1)      # the route is asked for once

    def test_compare_needs_two(self):
        with patch_web(FakeWeb()), self.assertRaisesRegex(ValueError, "at least two"):
            api.compare({"stops": ["Boston, MA", "New York, NY"], "cars": [{"mpg": 30}]})


class FactorsTest(unittest.TestCase):
    def rows(self, **body):
        with patch_web(FakeWeb()):
            f = api.estimate({"stops": ["Boston, MA", "New York, NY"], "units": "us", **body})["factors"]
        return f, {r["id"]: r for r in f["rows"]}

    def test_car_and_speed(self):
        f, rows = self.rows(mpg=12, price=3.5)
        self.assertEqual((f["cost"], f["co2"]), ("car", "car"))
        self.assertIn(rows["car"]["rarity"], ("unusual", "very unusual"))
        self.assertGreater(rows["speed"]["cost_share"], 0)
        self.assertLess(self.rows(mpg=45)[1]["car"]["cost_share"], 0)
        self.assertNotIn("speed", self.rows(mpg=45, max_speed="55mph")[1])

    def test_cold_and_towing(self):
        _, rows = self.rows(mpg=30, temp="0F", trailer="camper", trailer_weight="3000lb")
        self.assertGreater(rows["temperature"]["cost_share"], 0.02)
        self.assertGreater(rows["towing"]["cost_share"], 0.2)
        self.assertNotIn("temperature", self.rows(mpg=30, temp="mild")[1])

    def test_price_moves_cost_only(self):
        _, rows = self.rows(mpg=25, price=7)
        self.assertAlmostEqual(rows["price"]["cost_share"], 1.0, delta=0.05)
        self.assertEqual(rows["price"]["co2_share"], 0)

    def test_printed(self):
        text = run("Boston, MA", "New York, NY", "--mpg", "12")
        self.assertRegex(text, r"Factors .*\n  Your car: cost and CO2e \+\d+%.*UNUSUAL")


class OwnPricesTest(unittest.TestCase):
    """Prices you enter, in any currency and unit, for the whole trip or by country."""
    BERLIN = {"stops": ["Berlin", "Paris"], "no_stations": True, "currency": "USD"}

    def plan(self, **body):
        with patch_web(FakeWeb()):
            return api.estimate({**self.BERLIN, **body})

    def test_reading(self):
        for text, want in (("1.79", (1.79, None, None)), (3, (3, None, None)), ("1.79 EUR/L", (1.79, "EUR", "L")), ("3.49usd/gal", (3.49, "USD", "gal")),
                           ("6.9 GBP / impgal", (6.9, "GBP", "impgal")), ("0.3 per kWh", (0.3, None, "kWh")), ("0.59 EUR", (0.59, "EUR", None))):
            p = prices.own(text)
            self.assertEqual((p.amount, p.currency, p.unit), want, text)
        self.assertEqual((prices.own("1,79 EUR/L").amount, prices.own("1.69 EUR/L diesel").fuel, prices.own("2 petrol").fuel), (1.79, "diesel", "gasoline"))
        for text in ("", "abc", "-1", "0", "1,7900", "1.79L", "5gal", "1.2 EUR/foo", "$3.49/gal"):
            with self.assertRaises(ValueError, msg=text):
                prices.own(text)
        self.assertEqual(list(prices.own_by_place(["uk=1.5", "us-ca=4", "all=2"], "x")), ["GB", "US-CA", "ALL"])
        for item in ("DE", "Germany=1.8", "=2"):
            with self.assertRaises(ValueError, msg=item):
                prices.own_by_place([item], "x")

    def test_each_country_in_its_own_currency_and_unit(self):
        r = self.plan(l100km=6, price_for=["DE=1.80 EUR/L", "FR=8.00 USD/gal"])
        by = {g["country"]: g for g in r["regions"]}
        self.assertEqual({c: (g["price"]["amount"], g["price"]["currency"], g["price"]["unit"]) for c, g in by.items()}, {"DE": (1.8, "EUR", "L"), "FR": (8.0, "USD", "gal")})
        self.assertAlmostEqual(by["DE"]["cost"], by["DE"]["energy"] * 1.8 / 0.92421, delta=0.05)
        self.assertAlmostEqual(by["FR"]["cost"], by["FR"]["energy"] / 3.785411784 * 8, delta=0.05)
        imperial = self.plan(l100km=6, price="6.82 GBP/impgal")
        self.assertAlmostEqual(imperial["cost"]["estimate"], imperial["energy"]["amount"] / 4.54609 * 6.82 / 0.77177, delta=0.1)

    def test_a_bare_price_is_as_the_country_sells_it(self):
        with patch_web(FakeWeb()):
            us = api.estimate({"stops": ["Boston, MA", "New York, NY"], "mpg": 30, "units": "metric", "price_for": ["US=3.5"]})
        self.assertEqual({(g["price"]["amount"], g["price"]["unit"]) for g in us["regions"]}, {(3.5, "gal")})
        self.assertAlmostEqual(us["cost"]["estimate"], us["energy"]["amount"] / 3.785411784 * 3.5, delta=0.05)

    def test_electricity_at_home_and_on_the_road(self):
        r = self.plan(kwh100km=18, tank="60kWh", price_for=["DE=0.40 EUR/kWh", "FR=0.25 EUR/kWh", "ALL=1.80 EUR/L"], charge_price_for=["ALL=0.70 EUR", "FR=0.50 EUR/kWh"])
        self.assertEqual({g["country"]: g["price"]["amount"] for g in r["regions"]}, {"DE": 0.4, "FR": 0.25})
        self.assertEqual({f["country"]: round(f["unit_price"], 2) for f in r["fills"]}, {"DE": round(0.7 / 0.92421, 2), "FR": round(0.5 / 0.92421, 2)})
        self.assertTrue(any("per litre or gallon isn't used" in n for n in r["notes"]))
        with self.assertRaisesRegex(ValueError, "per kWh"):
            self.plan(kwh100km=18, charge_price="2 EUR/L")

    def test_plug_in_hybrid_uses_both(self):
        with patch_web(FakeWeb()):
            r = api.estimate({"stops": ["Boston, MA", "New York, NY"], "car": "2020 Toyota Prius Prime", "price_for": ["US=3.5 USD/gal", "US=0.2 USD/kWh"]})
        self.assertEqual((r["regions"][0]["price"]["amount"], r["plug_in"]["price"]), (3.5, 0.2))

    def test_comparing_gives_each_car_the_price_that_fits(self):
        with patch_web(FakeWeb()):
            r = api.compare({"stops": ["Boston, MA", "New York, NY"], "no_stations": True, "price_for": ["US=3.5 USD/gal", "US=0.2 USD/kWh"],
                             "cars": [{"kwh100km": 17}, {"mpg": 30}, {"mpg": 30, "fuel": "diesel"}]})
        self.assertEqual([{p["amount"] for p in c["prices"]} for c in r["cars"][:2]], [{0.2}, {3.5}])
        self.assertNotIn(3.5, {p["amount"] for p in r["cars"][2]["prices"]})
        self.assertTrue(any("automatic prices" in n for n in r["notes"]))

    def test_asks_for_the_missing_country(self):
        with self.assertRaises(trip.NeedsPrice) as ctx, patch_web(FakeWeb()):
            api.estimate({"distance": "100km", "country": "JP", "l100km": 6})
        self.assertEqual(ctx.exception.places, [{"country": "JP", "region": None, "unit": "L", "currency": "JPY", "fuel": "gasoline"}])
        self.assertIn("JP=1.50 JPY/L", str(ctx.exception))
        self.assertNotIn("--", ctx.exception.short)

    def test_saved_and_opened(self):
        body = {"stops": ["A", "B"], "l100km": 6, "price_for": ["DE=1.80 EUR/L"], "charge_price_for": ["FR=0.5 EUR/kWh"], "price": "1.65 CAD/L"}
        for fmt in files.FORMATS:
            got = files.read(files.dump(files.from_body(body), fmt), "trip." + fmt)["trip"]
            self.assertEqual({k: got[k] for k in ("price", "price_for", "charge_price_for")}, {k: body[k] for k in ("price", "price_for", "charge_price_for")})


class WorldCarsTest(unittest.TestCase):
    def test_found_and_converted(self):
        with patch_web(FakeWeb()):
            hit = vehicles.search("octavia", 5)[0]
            self.assertEqual((hit["make"], hit["markets"]), ("Skoda", ["Europe"]))
            option = vehicles.menu(hit["last"], hit["make"], hit["model"])[0]
            car = vehicles.get_vehicle(option["value"])
        self.assertEqual((car.market, car.test), ("Europe", "NEDC"))
        self.assertGreater(car.converted, car.rated * 1.2)      # that test was much gentler than EPA's

    def test_us_cars_keep_their_own_rating(self):
        with patch_web(FakeWeb()):
            menu = vehicles.menu("2020", "Honda", "Civic 4Dr")
        self.assertEqual({o["market"] for o in menu}, {"US"})

    def test_estimate_says_where_the_rating_is_from(self):
        text = run("Berlin", "Paris", "--car", "2018 Skoda Octavia", "--option", "1")
        self.assertRegex(text, r"average European rating of the cars sold, [\d.]+ L/100 km \(NEDC test\), multiplied by 1\.\d+ to match EPA's")
        self.assertIn("European Environment Agency", text)


class CountyTest(unittest.TestCase):
    def test_counties_are_left_out(self):
        from drivewell import geo
        with patch_web(FakeWeb()):
            self.assertEqual(geo.geocode("Boston, MA").address, "Boston, Massachusetts, United States")
        addr = {"county": "Orange County", "state": "California", "country": "United States"}
        self.assertEqual(geo._without_county("1 Main Street, Irvine, Orange County, California, United States", addr), "1 Main Street, Irvine, California, United States")
        self.assertEqual(geo._without_county("Orange County, California, United States", addr), "Orange County, California, United States")      # asked for by name
        self.assertEqual(geo._without_county("Utrecht, Utrecht, Netherlands", {"city": "Utrecht", "state": "Utrecht", "county": "Utrecht"}), "Utrecht, Utrecht, Netherlands")

    def test_suggestions_too(self):
        from drivewell import geo
        p = geo._suggested("main", {"geometry": {"coordinates": [-117.8, 33.7]}, "properties": {"name": "Main Street", "type": "street", "city": "Irvine", "county": "Orange", "state": "California", "country": "United States", "countrycode": "US"}})
        self.assertEqual(p.address, "Main Street, Irvine, California, United States")


class WebTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch_web(FakeWeb()))
        self.server = web.make_server("127.0.0.1", 0)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def get(self, path: str) -> tuple[int, object]:
        ask = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=30)
        self.addCleanup(ask.close)
        ask.request("GET", path)
        answer = ask.getresponse()
        return answer.status, json.loads(answer.read())

    def post(self, path: str, body: dict) -> tuple[int, dict]:
        ask = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=30)
        self.addCleanup(ask.close)
        ask.request("POST", path, json.dumps(body), headers={"Content-Type": "application/json"})
        answer = ask.getresponse()
        return answer.status, json.loads(answer.read())

    def test_compare_open_and_save(self):
        status, got = self.post("/api/compare", {"stops": ["Boston, MA", "New York, NY"], "cars": [{"mpg": 30}, {"mpg": 20}]})
        self.assertEqual((status, got["cheapest"]), (200, 0))
        status, got = self.post("/api/import", {"text": files.dump(TRIP, "toml"), "name": "trip.toml"})
        self.assertEqual((status, got["trip"]["cars"][0]["found"]["model"]), (200, "Civic 4Dr"))
        status, got = self.post("/api/export", {"trip": {"stops": ["A", "B"], "mpg": 30}, "format": "toml"})
        self.assertEqual((status, files.read(got["text"], "x.toml")["trip"]), (200, {"stops": [{"place": "A"}, {"place": "B"}], "cars": [{"mpg": 30}]}))
        for path, body in (("/api/import", {"text": "", "name": "a.csv"}), ("/api/export", {"trip": {}, "format": "exe"}), ("/api/compare", {"stops": ["A", "B"], "cars": [{"mpg": 30}]})):
            status, got = self.post(path, body)
            self.assertEqual((status, got["kind"]), (400, "input"), path)
            self.assertTrue(got["error"], path)

    def test_demos_explain_explore_import_export_endpoints(self):
        # GET /api/demos & /api/demo
        status, demo_list = self.get("/api/demos")
        self.assertEqual(status, 200)
        self.assertEqual(len(demo_list), len(demos.demo_ids()))
        self.assertTrue(all("id" in d and "region" in d and "cli" in d for d in demo_list))

        status, demo = self.get("/api/demo?id=us-ev")
        self.assertEqual(status, 200)
        self.assertEqual(demo["id"], "us-ev")
        self.assertIn("found", demo["trip"]["cars"][0])
        self.assertIn("links", demo["result"])
        self.assertIn("google_maps", demo["result"]["links"])

        status, bad_demo = self.get("/api/demo?id=not-a-demo")
        self.assertEqual((status, bad_demo["kind"]), (400, "input"))

        # GET /api/explain
        status, glossary = self.get("/api/explain")
        self.assertEqual(status, 200)
        self.assertIn("charging-taper", glossary)
        self.assertIn("refs", glossary["charging-taper"])
        self.assertEqual(len(glossary), len(explain.TOPICS))

        # POST /api/estimate -> trip_id + links, then POST /api/explore (speed, flat grid, and trip What-If)
        status, est = self.post("/api/estimate", {"stops": ["Boston, MA", "New York, NY"], "mpg": 30, "depart": SOON})
        self.assertEqual(status, 200)
        self.assertTrue(est.get("trip_id"))
        self.assertIn("links", est)
        self.assertTrue(est["links"]["google_maps"]["url"].startswith("https://www.google.com/maps/dir/"))

        status, spd = self.post("/api/explore", {"lab": "speed", "params": {"speed": 75, "units": "us"}})
        self.assertEqual((status, spd["lab"]), (200, "speed"))
        status, grd = self.post("/api/explore", {"lab": "grid", "country": "NO"})
        self.assertEqual((status, grd["lab"], grd["selected"]["country"]), (200, "grid", "NO"))
        status, whatif = self.post("/api/explore", {"lab": "trip", "params": {"trip_id": est["trip_id"], "max_speed": 55}})
        self.assertEqual((status, whatif["lab"]), (200, "trip"))
        self.assertIn("deltas", whatif)
        self.assertLess(whatif["deltas"]["cost"], 0)
        self.assertEqual(whatif["trip_summary"]["currency"], "USD")

        for bad_body in ({}, {"lab": "nope"}, {"lab": "speed", "params": "bad"}):
            st, err = self.post("/api/explore", bad_body)
            self.assertEqual((st, err["kind"]), (400, "input"), bad_body)

        # POST /api/export for gpx, kml, ics, summary
        for fmt, ext, needle in (
            ("gpx", "gpx", "<gpx "),
            ("kml", "kml", "<kml "),
            ("ics", "ics", "BEGIN:VCALENDAR"),
            ("summary", "md", "# Boston"),
        ):
            status, exp = self.post("/api/export", {"result": est, "format": fmt})
            self.assertEqual((status, exp["ext"]), (200, ext), fmt)
            self.assertIn(needle, exp["text"], fmt)
        status, exp_ics = self.post("/api/export", {"result": {**est, "weather": []}, "format": "ics", "depart": "2026-12-25T09:15"})
        self.assertEqual((status, exp_ics["ext"]), (200, "ics"))
        self.assertIn("DTSTART:20261225T091500", exp_ics["text"].replace("\r\n ", ""))
        status, err_dep = self.post("/api/export", {"result": est, "format": "ics", "depart": 12345})
        self.assertEqual((status, err_dep["kind"]), (400, "input"))
        status, err = self.post("/api/export", {"result": "not-a-dict", "format": "gpx"})
        self.assertEqual((status, err["kind"]), (400, "input"))

        # POST /api/import for GPX, binary KMZ (via bytes_b64), and Google Maps URL
        gpx_text = integrations.to_gpx(est)
        status, imp_gpx = self.post("/api/import", {"text": gpx_text, "name": "route.gpx"})
        self.assertEqual((status, imp_gpx["kind"]), (200, "stops"))
        self.assertGreaterEqual(len(imp_gpx["trip"]["stops"]), 2)

        kml_text = integrations.to_kml(est)
        kmz_buf = io.BytesIO()
        with zipfile.ZipFile(kmz_buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("doc.kml", kml_text.encode("utf-8"))
        kmz_b64 = base64.b64encode(kmz_buf.getvalue()).decode("ascii")
        status, imp_kmz = self.post("/api/import", {"name": "route.kmz", "bytes_b64": kmz_b64})
        self.assertEqual((status, imp_kmz["kind"]), (200, "stops"))
        self.assertGreaterEqual(len(imp_kmz["trip"]["stops"]), 2)

        status, bad_b64 = self.post("/api/import", {"name": "route.kmz", "bytes_b64": "!!!not-base64!!!"})
        self.assertEqual((status, bad_b64["kind"]), (400, "input"))

        status, imp_url = self.post("/api/import", {"text": "https://www.google.com/maps/dir/Boston,+MA/New+York,+NY", "name": ""})
        self.assertEqual((status, imp_url["kind"]), (200, "stops"))
        self.assertEqual([s["place"] for s in imp_url["trip"]["stops"]], ["Boston, MA", "New York, NY"])

    def test_deep_backend_hardening_endpoints(self):
        # P1 #3: /api/demo strips dead build-time trip_id
        status, demo_us = self.get("/api/demo?id=us-ev")
        self.assertEqual(status, 200)
        self.assertNotIn("trip_id", demo_us["result"])

        # P1 #4: Malformed JSON shapes on /api/export return 400 (never 500)
        for payload in (
            {"format": "gpx", "result": {"fills": [{"lat": 40, "lon": -70}], "energy": "bad"}},
            {"format": "kml", "result": {"cost": "bad"}},
            {"format": "ics", "depart": "2026-12-20 08:00", "result": {"legs": ["bad"]}},
            {"format": "toml", "trip": {"stop_time": [123]}},
        ):
            status, body = self.post("/api/export", payload)
            self.assertEqual((status, body["kind"]), (400, "input"), payload)
        status, partial_bike = self.post("/api/export", {"format": "summary", "result": {"bike": {"kcal": 100}}})
        self.assertEqual(status, 200)
        self.assertIn("text", partial_bike)

        # P1 #2: Encrypted / unsupported KMZ returns 400 (never 500)
        kmz_buf = io.BytesIO()
        with zipfile.ZipFile(kmz_buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("doc.kml", "<kml/>")
        kmz_b64 = base64.b64encode(kmz_buf.getvalue()).decode("ascii")
        with mock.patch("zipfile.ZipFile.open", side_effect=RuntimeError("File 'doc.kml' is encrypted")):
            status, enc_err = self.post("/api/import", {"name": "enc.kmz", "bytes_b64": kmz_b64})
        self.assertEqual((status, enc_err["kind"]), (400, "input"))

        # P1 #1: Control char / tab in short URL never triggers 500 or network fetch
        status, tab_res = self.post("/api/import", {"text": "https://maps.app.goo.gl/foo\tbar", "name": ""})
        self.assertNotEqual(status, 500)

        # P2 #8: Deeply nested JSON returns 400 (RecursionError guard)
        deep = b"[" * 1200 + b"]" * 1200
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=10)
        conn.request("POST", "/api/estimate", deep, {"Content-Type": "application/json", "Origin": f"http://127.0.0.1:{self.server.server_port}"})
        resp = conn.getresponse()
        body_raw = resp.read()
        conn.close()
        self.assertEqual(resp.status, 400)
        self.assertIn("JSON", json.loads(body_raw)["error"])

        # P2 #5: Bicycle trip file stand-in validates 15km/h and 1800kcal cleanly
        bike_toml = 'max_speed = "15km/h"\ntank = "1800kcal"\n\n[[stops]]\nplace = "Boston, MA"\n[[stops]]\nplace = "New York, NY"\n\n[[cars]]\npreset = "bicycle"\n'
        status, bike_imp = self.post("/api/import", {"text": bike_toml, "name": "ride.toml"})
        self.assertEqual(status, 200)
        self.assertIsNone(bike_imp["problem"])
        self.assertEqual(bike_imp["trip"]["cars"][0]["kind"], "bicycle")

        # P2 #6: Invalid preset names field="car" and never leaks 'drivewell presets'
        status, bad_preset = self.post("/api/estimate", {"stops": ["Boston, MA", "New York, NY"], "preset": "spaceship"})
        self.assertEqual((status, bad_preset["kind"], bad_preset.get("field")), (400, "input", "car"))
        self.assertNotIn("drivewell", bad_preset["error"].lower())


class McpTest(unittest.TestCase):
    def talk(self, *messages: dict) -> list[dict]:
        out = io.StringIO()
        with patch_web(FakeWeb()):
            mcp.Server(io.StringIO("".join((m if isinstance(m, str) else json.dumps({"jsonrpc": "2.0", **m})) + "\n" for m in messages)), out).run()
        return [json.loads(line) for line in out.getvalue().splitlines()]

    def use(self, name: str, **args) -> dict:
        return self.talk({"id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}})[-1]["result"]

    def test_earlier_protocol(self):
        hello, tools = self.talk({"id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "x", "version": "1"}}},
                                 {"method": "notifications/initialized"}, {"id": 2, "method": "tools/list"})
        self.assertEqual(hello["result"]["protocolVersion"], "2025-06-18")
        self.assertEqual({t["name"] for t in tools["result"]["tools"]},
                         {"estimate_trip", "compare_cars", "order_stops", "find_cars", "find_road_trips", "list_presets", "list_fuel_grades", "explain_concept", "read_trip_file", "write_trip_file"})
        self.assertNotIn("resultType", tools["result"])
        self.assertNotIn("eia_key", json.dumps(tools))

    def test_current_protocol(self):
        meta = lambda v: {"_meta": {"io.modelcontextprotocol/protocolVersion": v}}
        found, tools, old = self.talk({"id": 1, "method": "server/discover", "params": meta("2026-07-28")}, {"id": 2, "method": "tools/list", "params": meta("2026-07-28")},
                                      {"id": 3, "method": "tools/list", "params": meta("1999-01-01")})
        self.assertIn("2026-07-28", found["result"]["supportedVersions"])
        self.assertEqual((tools["result"]["resultType"], tools["result"]["cacheScope"]), ("complete", "public"))
        self.assertEqual((old["error"]["code"], old["error"]["data"]["requested"]), (-32022, "1999-01-01"))

    def test_bad_messages(self):
        out = self.talk("{", "[]", {"id": {}, "method": "ping"}, {"id": 1, "method": "nope"}, {"id": 2, "method": "tools/call", "params": {"name": "nope"}}, {"id": 3, "method": "ping"})
        self.assertEqual([m.get("error", {}).get("code") for m in out], [-32700, -32600, -32600, -32601, -32602, None])

    def test_tools(self):
        trip = {"stops": ["Boston, MA", "New York, NY"]}
        got = self.use("estimate_trip", car="2020 Honda Civic 4Dr", option="1", **trip)
        self.assertFalse(got["isError"])
        self.assertGreater(got["structuredContent"]["total_cost"], 5)
        self.assertNotIn("geometry", got["structuredContent"])
        self.assertNotIn("trip_id", got["structuredContent"])
        both = self.use("compare_cars", cars=[{"mpg": 30}, {"mpg": 20}], **trip)["structuredContent"]
        self.assertEqual(both["cheapest"], 0)
        text = self.use("write_trip_file", format="yaml", cars=[{"mpg": 30}], **trip)["structuredContent"]["text"]
        opened = self.use("read_trip_file", text=text, filename="trip.yaml")["structuredContent"]["trip"]
        self.assertAlmostEqual(self.use("estimate_trip", trip=opened)["structuredContent"]["total_cost"], both["cars"][0]["cost"], places=2)
        self.assertEqual(self.use("find_cars", query="octavia")["structuredContent"]["cars"][0]["make"], "Skoda")

    def test_errors_are_explained(self):
        got = self.use("estimate_trip", car="2020 Honda Civic", stops=["Boston, MA", "New York, NY"])
        self.assertTrue(got["isError"])
        self.assertIn("Civic 4Dr", got["content"][0]["text"])
        self.assertIn("unknown field", self.use("estimate_trip", mpg=30, eia_key="x", stops=["Boston, MA", "New York, NY"])["content"][0]["text"])

    def test_progress_and_cancel(self):
        out = self.talk({"id": 1, "method": "tools/call", "params": {"name": "estimate_trip", "arguments": {"mpg": 30, "stops": ["Boston, MA", "New York, NY"]}, "_meta": {"progressToken": "t"}}})
        steps = [m["params"] for m in out if m.get("method") == "notifications/progress"]
        self.assertTrue(steps and all(s["progressToken"] == "t" for s in steps))
        self.assertEqual([s["progress"] for s in steps], sorted({s["progress"] for s in steps}))

        def slow(body, say):
            for _ in range(1000):
                say("working")
                mcp.threading.Event().wait(0.005)
            raise AssertionError("went on after it was cancelled")
        with mock.patch.object(api, "estimate", slow):
            out = self.talk({"id": 1, "method": "tools/call", "params": {"name": "estimate_trip", "arguments": {"mpg": 30}}}, {"method": "notifications/cancelled", "params": {"requestId": 1}})
        self.assertEqual(out, [])      # a cancelled request gets no answer

    def test_as_a_program(self):
        done = subprocess.run(["python3", "-m", "drivewell", "mcp"], input='{"jsonrpc":"2.0","id":1,"method":"ping"}\n', capture_output=True, text=True, timeout=30, cwd=HERE.parent, env={**os.environ})
        self.assertEqual(json.loads(done.stdout), {"jsonrpc": "2.0", "id": 1, "result": {}})

    def test_schemas_clean_and_flexible(self):
        ts = {t["name"]: t for t in mcp.tools()}
        dump = json.dumps(list(ts.values()))
        self.assertNotRegex(dump, r"--[a-z][\w-]*")
        self.assertIn("stations", ts["estimate_trip"]["inputSchema"]["properties"])
        self.assertNotIn("stations", ts["compare_cars"]["inputSchema"]["properties"])
        self.assertNotIn("stations", ts["order_stops"]["inputSchema"]["properties"])
        est_props = ts["estimate_trip"]["inputSchema"]["properties"]
        self.assertNotIn("TEMP", est_props["temp"]["description"])
        self.assertIn("in the display currency", est_props["price"]["description"])
        car_props = ts["compare_cars"]["inputSchema"]["properties"]["cars"]["items"]["properties"]
        self.assertEqual(car_props["tank"]["type"], "string")
        self.assertEqual(car_props["charge_kw"]["type"], "number")
        for k in ("battery_health", "start_charge", "vehicle_weight", "price", "charge_price"):
            self.assertEqual(car_props[k]["type"], ["string", "number"], k)
        for k, prop in car_props.items():
            self.assertTrue(prop.get("description"), k)
        for k, prop in ts["find_cars"]["inputSchema"]["properties"].items():
            self.assertTrue(prop.get("description"), k)
        self.assertEqual(ts["find_cars"]["inputSchema"]["properties"]["year"]["type"], ["string", "integer"])
        for tool_name in ts:
            self.assertIn(tool_name, mcp.INSTRUCTIONS)

    def test_find_cars_browsing_and_new_tools(self):
        makes = self.use("find_cars", year=2020)
        self.assertFalse(makes["isError"])
        self.assertIn("Honda", makes["structuredContent"]["makes"])
        models = self.use("find_cars", year=2020, make="Honda")
        self.assertIn("Civic 4Dr", models["structuredContent"]["models"])
        variants = self.use("find_cars", year=2020, make="Honda", model="Civic 4Dr")
        self.assertTrue(variants["structuredContent"]["variants"][0]["id"])
        self.assertTrue(all(v.get("fuel") for v in variants["structuredContent"]["variants"]))
        octavia_variants = self.use("find_cars", year=2018, make="Skoda", model="Octavia")["structuredContent"]["variants"]
        self.assertTrue(all(v.get("fuel") for v in octavia_variants))
        self.assertTrue(self.use("find_cars", year=True)["isError"])

        presets_res = self.use("list_presets")
        self.assertFalse(presets_res["isError"])
        self.assertTrue(any(p["id"] == "semi" for p in presets_res["structuredContent"]["presets"]))

        countries = self.use("list_fuel_grades")["structuredContent"]["countries"]
        self.assertIn("GB", countries)
        uk = self.use("list_fuel_grades", country="UK", fuel="premium", home="US")["structuredContent"]
        self.assertEqual(uk["country"], "GB")
        self.assertTrue(uk["grades"])

        topics_res = self.use("explain_concept")
        self.assertFalse(topics_res["isError"])
        self.assertEqual(len(topics_res["structuredContent"]["topics"]), len(explain.TOPICS))
        topic_res = self.use("explain_concept", topic="charging-taper")
        self.assertFalse(topic_res["isError"])
        self.assertEqual(topic_res["structuredContent"]["id"], "charging-taper")
        self.assertTrue(topic_res["structuredContent"]["refs"])
        self.assertTrue(self.use("explain_concept", topic="not-a-topic")["isError"])

    def test_trip_override_and_preserve_stop_names(self):
        opened = self.use("read_trip_file", text=files.dump(TRIP, "toml"), filename="trip.toml")["structuredContent"]["trip"]
        # Overriding manual figure on a trip with a different figure unit works cleanly
        manual_trip = {"stops": ["Boston, MA", "New York, NY"], "cars": [{"mpg": 30}]}
        got = self.use("estimate_trip", trip=manual_trip, l100km=7)
        self.assertFalse(got["isError"], got)
        self.assertNotRegex(json.dumps(got["structuredContent"]["notes"]), r"--[a-z]")
        # write_trip_file preserves place name alongside at coords
        dumped = self.use("write_trip_file", format="toml", trip=opened)["structuredContent"]["text"]
        reloaded = files.read(dumped, "trip.toml")["trip"]
        self.assertEqual(reloaded["stops"][2]["place"], "New York, NY")
        self.assertEqual(reloaded["stops"][2]["at"], "40.712800,-74.006000")

    def test_protocol_hardening_and_keyerror_not_masked(self):
        # Boolean id and non-dict arguments rejected with JSON-RPC errors
        out = self.talk({"id": True, "method": "ping"},
                        {"id": False, "method": "ping"},
                        {"id": 1, "method": "tools/call", "params": {"name": "list_presets", "arguments": [1, 2]}},
                        {"id": 2, "method": "ping"})
        self.assertEqual([m.get("error", {}).get("code") for m in out], [-32600, -32600, -32602, None])

        # Oversized line is drained cleanly and next request still works
        with mock.patch.object(mcp, "MAX_LINE", 64):
            big = '{"jsonrpc":"2.0","id":1,"method":"ping","pad":"' + ("x" * 200) + '"}'
            out = self.talk(big, {"id": 2, "method": "ping"})
        self.assertEqual(len(out), 2)
        self.assertEqual(out[0]["error"]["code"], -32600)
        self.assertEqual(out[1]["id"], 2)
        self.assertEqual(out[1]["result"], {})

        # Unexpected KeyError becomes internal error (not "missing ...")
        err_buf = io.StringIO()
        with mock.patch.object(mcp, "call", side_effect=KeyError("boom")), contextlib.redirect_stderr(err_buf):
            got = self.use("list_presets")
        self.assertTrue(got["isError"])
        self.assertIn("internal error", got["content"][0]["text"])
        self.assertNotIn("missing", got["content"][0]["text"])

        # P2 #9: list_presets includes bicycle fields & description, read_trip_file sets openWorldHint=True
        by_name = {t["name"]: t for t in mcp.tools()}
        self.assertIn("bicycle", by_name["list_presets"]["description"].lower())
        self.assertTrue(by_name["read_trip_file"]["annotations"]["openWorldHint"])
        presets_res = self.use("list_presets")["structuredContent"]["presets"]
        bike_preset = next(p for p in presets_res if p["id"] == "bicycle")
        self.assertGreater(bike_preset["kcal_per_km"], 0)
        self.assertGreater(bike_preset["cruise_kmh"], 0)

        # P1 #4: unhashable goal in order_stops returns input error (not internal error)
        bad_goal = self.use("order_stops", stops=["Boston, MA", "Hartford, CT", "New York, NY", "Newark, NJ"], mpg=30, goal=["cost"])
        self.assertTrue(bad_goal["isError"])
        self.assertNotIn("internal error", bad_goal["content"][0]["text"].lower())


class ReviewFixesTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def run_raw(self, *args: str, web: FakeWeb | None = None, env: dict | None = None):
        out, err = io.StringIO(), io.StringIO()
        with patch_web(web or FakeWeb()), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), \
                mock.patch("sys.stdin.isatty", return_value=False), \
                mock.patch("sys.stderr.isatty", return_value=False), \
                mock.patch.dict(os.environ, env or {}, clear=False):
            code = cli.main(list(args))
        return code, out.getvalue(), err.getvalue()

    def test_api_typed_rlock_and_read_file_kind(self):
        # optimizing is an RLock (same thread can re-acquire)
        self.assertTrue(api.optimizing.acquire(blocking=False))
        try:
            self.assertTrue(api.optimizing.acquire(blocking=False))
            api.optimizing.release()
        finally:
            api.optimizing.release()

        # typed rejects booleans for NUMBERS and WHOLE, and rejects non-integral floats for WHOLE
        for bad in ({"mpg": True}, {"mpg": False}, {"year": True}, {"cold_starts": False}, {"cold_starts": 1.5}, {"axles": 2.3}, {"cold_starts": float("inf")}):
            with self.assertRaises(ValueError, msg=str(bad)):
                api.typed(bad)
        self.assertEqual(api.typed({"cold_starts": 2.0, "axles": "5"}), {"cold_starts": 2, "axles": 5})

        # read_file attaches kind ("EV", "PHEV", "fuel")
        doc = {"stops": ["Boston, MA", "New York, NY"],
               "cars": [{"car": "2020 Honda Civic 4Dr", "option": "1"},
                        {"car": "2020 Tesla Model 3"},
                        {"car": "2020 Toyota Prius Prime"},
                        {"kwh100km": 17},
                        {"mpg": 30},
                        {"preset": "semi"}]}
        with patch_web(FakeWeb()):
            got = api.read_file(files.dump(doc, "json"), "trip.json")
        self.assertEqual([c["kind"] for c in got["trip"]["cars"]], ["fuel", "EV", "PHEV", "EV", "fuel", "fuel"])

    def test_compare_eia_key_and_save_config_validation_order(self):
        out = json.loads(run("compare", "Boston, MA", "New York, NY", "--car", "mpg=30", "--car", "mpg=20", "--eia-key", "TESTKEY", "--json"))
        self.assertEqual(len(out["cars"]), 2)
        with patch_web(FakeWeb()), self.assertRaisesRegex(ValueError, "unknown field 'eia_key'"):
            api.compare({"stops": ["Boston, MA", "New York, NY"], "cars": [{"mpg": 30}, {"mpg": 20}], "eia_key": "NO"})

        # compare --save-config must validate before writing
        target = self.dir / "should_not_exist.toml"
        code, _, err = self.run_raw("compare", "Boston, MA", "New York, NY", "--car", "mpg=30", "--car", "mpg=20", "--max-speed", "fast", "--save-config", str(target))
        self.assertNotEqual(code, 0)
        self.assertFalse(target.exists(), err)

    def test_config_list_override_economy_override_stop_override_and_booleans(self):
        cfg = self.dir / "trip.toml"
        cfg.write_text(files.dump(TRIP, "toml"))

        # compare --config trip.toml --car A --car B compares 2 cars, not 4
        cmp = json.loads(run("compare", "--config", str(cfg), "--car", "mpg=30; name=A", "--car", "mpg=20; name=B", "--json"))
        self.assertEqual([c["name"] for c in cmp["cars"]], ["A", "B"])

        # CLI --price-for replaces config's price_for rather than appending
        code, out, err = self.run_raw("--config", str(cfg), "--price-for", "US=4.50", "--json")
        self.assertEqual(code, 0, err)
        est = json.loads(out)
        self.assertTrue(all(g["price"]["amount"] == 4.5 for g in est["regions"]))

        # Overriding manual economy unit from config doesn't crash
        manual_cfg = self.dir / "manual.toml"
        manual_cfg.write_text(files.dump({"stops": [{"place": "Boston, MA"}, {"place": "New York, NY"}], "cars": [{"mpg": 30}]}, "toml"))
        est2 = json.loads(run("--config", str(manual_cfg), "--l100km", "7", "--json"))
        self.assertGreater(est2["total_cost"], 0)
        est3 = json.loads(run("--config", str(manual_cfg), "--vehicle-id", "100", "--json"))
        self.assertIn("Civic", est3["vehicle"])

        # Overriding --config stops clears stale stop_time
        code, out, err = self.run_raw("--config", str(cfg), "Boston, MA", "New York, NY", "--fill", "100mi=full", "--json")
        self.assertEqual(code, 0, err)
        est4 = json.loads(out)
        self.assertEqual(est4["time"]["stops_s"], 0)

        # Boolean negation flags override config booleans
        code, out, err = self.run_raw("--config", str(cfg), "--no-round-trip", "--ferries", "--suggest", "--json")
        self.assertEqual(code, 0, err)
        est5 = json.loads(out)
        self.assertFalse(est5["round_trip"])
        self.assertTrue(est5["ferries"]["allowed"])
        code, out, err = self.run_raw("--config", str(cfg), "--one-way", "--json")
        self.assertEqual(code, 0, err)
        est6 = json.loads(out)
        self.assertFalse(est6["round_trip"])

        # --save-config preserves stop place names alongside at coords
        saved = self.dir / "saved.toml"
        run("--config", str(cfg), "--save-config", str(saved))
        reloaded = files.read(saved.read_text(), "saved.toml")["trip"]
        self.assertEqual(reloaded["stops"][2]["place"], "New York, NY")
        self.assertEqual(reloaded["stops"][2]["at"], "40.712800,-74.006000")

    def test_config_command_validates_values_and_cars(self):
        bad_speed = self.dir / "bad_speed.toml"
        bad_speed.write_text('max_speed = "fast"\n[[stops]]\nplace = "Boston, MA"\n[[stops]]\nplace = "New York, NY"\n')
        self.assertNotEqual(self.run_raw("config", str(bad_speed))[0], 0)

        bad_car = self.dir / "bad_car.toml"
        bad_car.write_text('[[stops]]\nplace = "Boston, MA"\n[[stops]]\nplace = "New York, NY"\n[[cars]]\nmpg = -5\n')
        self.assertNotEqual(self.run_raw("config", str(bad_car))[0], 0)

    def test_cli_ergonomics_uk_home_start_neg_coords_help_and_errors(self):
        # No args prints help and exits 0
        code, out, err = self.run_raw()
        self.assertEqual(code, 0, err)
        self.assertIn("usage: drivewell", out)

        # UK -> GB normalization
        code, out, err = self.run_raw("fuels", "UK")
        self.assertEqual(code, 0, err)
        self.assertIn("E10", out)
        req_uk = cli.build_request(cli._parser().parse_args(["estimate", "--distance", "100km", "--country", "UK", "--grid-co2", "UK=120", "--home", "UK", "--kwh100km", "17"]))
        self.assertEqual((req_uk.country, req_uk.grid_co2, req_uk.home), ("GB", {"GB": 120.0}, "GB"))

        # home == "start" sentinel leaves req.home = None even with US locale
        with mock.patch.dict(os.environ, {"LANG": "en_US.UTF-8", "LC_ALL": ""}):
            req_start = cli.build_request(cli._parser().parse_args(["estimate", "--distance", "100km", "--country", "FR", "--home", "start", "--l100km", "6"]))
            self.assertIsNone(req_start.home)

        # --year or --model without --make errors clearly
        code, _, err = self.run_raw("Boston, MA", "New York, NY", "--year", "2020", "--mpg", "30")
        self.assertNotEqual(code, 0)
        self.assertIn("--make", err)
        code, _, err = self.run_raw("Boston, MA", "New York, NY", "--model", "Civic")
        self.assertNotEqual(code, 0)
        self.assertIn("--make", err)

        # --vehicle-id on CLI and IDs in drivewell vehicles
        code, out, err = self.run_raw("vehicles", "2020", "Honda", "Civic 4Dr")
        self.assertEqual(code, 0, err)
        self.assertIn("[id: 100]", out)
        est = json.loads(run("Boston, MA", "New York, NY", "--vehicle-id", "100", "--json"))
        self.assertIn("2020 Honda Civic 4Dr", est["vehicle"])

        # Negative-latitude stops work without '--'
        argv = cli._prepare_argv(["estimate", "-33.8,151.2", "-37.8,144.9", "--l100km", "7", "--fill", "-35.0,149.0"], cli._parser())
        parsed = cli._parser().parse_args(argv)
        self.assertEqual([s.strip() for s in parsed.stops], ["-33.8,151.2", "-37.8,144.9"])
        self.assertEqual(parsed.fill, ["-35.0,149.0"])

        # _stop_hours errors have field='stop_time' and reject empty selector '=2h'
        for bad in ("=2h", "nowhere=2h"):
            args = cli._parser().parse_args(["estimate", "Boston, MA", "Hartford, CT", "New York, NY", "--mpg", "30", "--stop-time", bad])
            with self.assertRaises(ValueError) as ctx:
                cli._stop_hours(args)
            self.assertEqual(getattr(ctx.exception, "about", {}).get("field"), "stop_time", bad)

    def test_output_formatting_and_command_stripping(self):
        # Negative money formatting in _print_comparison across currencies + zero-distance cost_per_distance=None + no trailing semicolon
        base_car = {"name": "A", "error": None, "cost": 20.0, "cost_per_distance": None, "co2": "10 kg",
                    "energy": {"amount": 0.0, "unit": "gal"}, "battery_kwh": 5.0, "fuel": "gasoline, 89+ RON (regular)",
                    "economy": {"rated": 25.0, "value": 24.0, "unit": "kWh/100 mi", "source": "EPA"},
                    "total_s": 1800, "stops": 0, "charging": False, "prices": [], "notes": []}
        other_car = {**base_car, "name": "B", "cost": 14.8, "battery_kwh": None, "energy": {"amount": 4.0, "unit": "gal"}}
        for cur, want in (("CAD", "-CA$5.20"), ("NZD", "-NZ$5.20"), ("AUD", "-A$5.20"), ("EUR", "-€5.20"), ("GBP", "-£5.20"), ("USD", "-$5.20"), ("CHF", "-5.20 CHF")):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                cli._print_comparison({"currency": cur, "distance": 0.0, "distance_unit": "mi", "round_trip": False, "router": None,
                                       "stops": [], "conditions": {"traffic": "light", "temperature": None},
                                       "cars": [base_car, other_car], "cheapest": 1, "lowest_co2": 0, "notes": [], "references": []})
            text = buf.getvalue()
            self.assertIn(f"({want})", text, cur)
            self.assertNotIn("needs gasoline, 89+ RON (regular);", text)
            self.assertIn("5.0 kWh", text)
            self.assertNotIn("0.0 gal + 5.0 kWh", text)

        # _print_factors: no +0% and no orphan money after CO2e
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            cli._print_factors({"rows": [
                {"name": "Grid", "cost_share": 0.001, "co2_share": 0.15, "cost_change": 0.01, "rarity": "usual", "value": "x", "usual": "y", "detail": ""},
                {"name": "Tiny", "cost_share": 0.002, "co2_share": 0.003, "cost_change": 0.01, "rarity": "usual", "value": "x", "usual": "y", "detail": ""},
            ], "small": []}, "USD")
        ftext = buf.getvalue()
        self.assertNotIn("+0%", ftext)
        self.assertIn("Grid: CO2e +15%\n", ftext)
        self.assertNotIn("CO2e +15% (+$0.01)", ftext)

        # Trailer weight in lb under US units, reserve shown, no trailing 'US Diesel: ', singular 'for the stop'
        text_us = run("Boston, MA", "New York, NY", "--mpg", "25", "--fuel", "diesel", "--trailer", "boat", "--trailer-weight", "2000lb", "--no-stations", "--units", "us")
        self.assertIn("towing a boat trailer (2,000 lb)", text_us)
        self.assertIn("reserve ", text_us)

        # Direct check for empty grade facts (no trailing ': ') and singular 1 charging stop ('for the stop')
        with patch_web(FakeWeb()):
            sample = api.estimate({"stops": ["Boston, MA", "New York, NY"], "kwh100km": 18, "tank": "50kWh", "no_stations": True})
        sample["grades"] = [{"country": "US", "rows": [{"chosen": True, "name": "Diesel", "id": "US-diesel", "octane": "", "blend": "", "like": "", "fits": True, "advice": ""}]}]
        sample["fills"] = [{"suggested": True, "where": "100 mi", "at": "100 mi", "bought": 20.0, "unit_price": 0.4, "cost": 8.0,
                            "level_before_share": 0.2, "level_after_share": 0.8, "minutes": 15, "charger_kw": 150, "charger_kw_source": "map"}]
        sample["charging"] = {"minutes": 15, "stop_minutes": 5, "car_kw": 150, "car_kw_source": "car", "total_s": 14400, "price_sources": [], "premium": 0.0}
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            cli._print_result(sample)
        rtext = buf.getvalue()
        self.assertIn("  US     Diesel\n", rtext)
        self.assertIn("plus 5 min for the stop\n", rtext)
        self.assertIn("list chargers with --stations all", rtext)

        # 100%-battery PHEV in compare uses kWh economy, not misleading gasoline MPG
        with patch_web(FakeWeb()):
            phev_cmp = api.compare({"distance": "10mi", "country": "US", "units": "us",
                                    "cars": [{"car": "2020 Toyota Prius Prime"}, {"mpg": 30}]})
        self.assertEqual(phev_cmp["cars"][0]["economy"]["unit"], "kWh/100 mi")
        self.assertTrue(phev_cmp["cars"][0]["prices"])

        # _command strips --config, --stops-file, --save-config, --tolls, and dropped --fill
        args = cli._parser().parse_args(["estimate", "--config", "a.toml", "--stops-file", "s.csv", "--save-config", "out.toml",
                                         "--tolls", "10", "--fill", "stop 2", "--mpg", "30"])
        cmd = cli._command(args, {"best": {"stops": ["A", "C", "B"], "stop_hours": {}}, "fills_kept": []})
        for forbidden in ("--config", "--stops-file", "--save-config", "--tolls", "--fill"):
            self.assertNotIn(forbidden, cmd)

        # _print_order uses EV wording when electric=True
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            cli._print_order({"goal_text": "lowest cost", "electric": True, "currency": "USD", "distance_unit": "mi", "round_trip": False,
                              "yours": {"cost": 10.0, "co2": "5 kg", "driving_s": 3600, "total_s": 3600, "distance": 100.0},
                              "best": {"cost": 10.0, "co2": "5 kg", "driving_s": 3600, "total_s": 3600, "distance": 100.0, "names": ["A", "B"], "order": [0, 1]},
                              "better": False, "gain": 0.0, "checked_all": True, "limit": 60, "fills_dropped": 1, "notes": [], "command": None})
        self.assertIn("1 of your charging stops doesn't fit", buf.getvalue())

        # Road charges show converted currency and US per 1,000 mi
        with patch_web(FakeWeb()):
            nz = run("--distance", "100mi", "--country", "NZ", "--units", "us", "--currency", "USD", "--mpg", "30", "--fuel", "diesel")
        self.assertIn("per 1,000 mi", nz)
        self.assertRegex(nz, r"\$\d+\.\d+ \(NZ\$\d+\.\d+\)")

    def test_config_option_with_saved_id_and_one_way_final_stop_time(self):
        # --config + --option against a saved id selects the requested variant (both with and without car name)
        with_both = self.dir / "octavia_both.toml"
        with_both.write_text('[[stops]]\nplace = "Berlin"\n[[stops]]\nplace = "Paris"\n[[cars]]\nid = "eu-4357b23e"\ncar = "2018 Skoda Octavia"\n')
        est_both = json.loads(run("--config", str(with_both), "--option", "2", "--json"))
        self.assertIn("Petrol", est_both["vehicle"])

        id_only = self.dir / "octavia_id.toml"
        id_only.write_text('[[stops]]\nplace = "Berlin"\n[[stops]]\nplace = "Paris"\n[[cars]]\nid = "eu-4357b23e"\n')
        est_id = json.loads(run("--config", str(id_only), "--option", "2", "--json"))
        self.assertIn("Petrol", est_id["vehicle"])

        # --config roundtrip.toml --one-way / --no-round-trip with time on the final stop doesn't crash
        rt_cfg = self.dir / "rt_time.toml"
        rt_cfg.write_text('round_trip = true\n[[stops]]\nplace = "Boston, MA"\n[[stops]]\nplace = "New York, NY"\ntime = "2h"\n[[cars]]\nmpg = 30\n')
        for flag in ("--one-way", "--no-round-trip"):
            code, out, err = self.run_raw("--config", str(rt_cfg), flag, "--json")
            self.assertEqual(code, 0, err)
            est = json.loads(out)
            self.assertFalse(est["round_trip"])
            self.assertEqual(est["time"]["stops_s"], 0)

    def test_help_flags_and_vehicles_ergonomics(self):
        # Estimate help has 50% (not 50%%), help text for --year/--make/--model/--basis/--truck-length/--axles, no --distance-only
        est_help = io.StringIO()
        with contextlib.redirect_stdout(est_help):
            with self.assertRaises(SystemExit):
                cli._parser().parse_args(["estimate", "--help"])
        eh = est_help.getvalue()
        self.assertIn("50%", eh)
        self.assertNotIn("50%%", eh)
        self.assertNotIn("--distance-only", eh)
        for phrase in ("model year", "vehicle make", "vehicle model", "when --speed-model is off", "16.5m", "number of axles"):
            self.assertIn(phrase, eh)

        # Compare help drops dead flags and documents id=
        cmp_help = io.StringIO()
        with contextlib.redirect_stdout(cmp_help):
            with self.assertRaises(SystemExit):
                cli._parser().parse_args(["compare", "--help"])
        ch = cmp_help.getvalue()
        for dead in ("--stations", "--no-suggest", "--suggest", "--fill"):
            self.assertNotIn(dead, ch)
        self.assertIn("Settings: id,", ch)

        # drivewell vehicles: no args lists years, unquoted '2020 octavia' searches, unquoted multi-word model works
        code, out, err = self.run_raw("vehicles")
        self.assertEqual(code, 0, err)
        self.assertIn("2020", out.split())
        code, out, err = self.run_raw("vehicles", "2020", "octavia")
        self.assertEqual(code, 0, err)
        self.assertIn("Skoda Octavia", out)
        code, out, err = self.run_raw("vehicles", "2020", "Honda", "Civic", "4Dr")
        self.assertEqual(code, 0, err)
        self.assertIn("[id: 100]", out)

    def test_phev_cli_outputs_and_compare_ratings_and_formatting(self):
        # 100%-battery PHEV: Energy header, regional kWh, electric CO2 + grids, energy Effects wording
        short_out = run("--distance", "10mi", "--country", "US-MA", "--units", "us", "--car", "2020 Toyota Prius Prime", "--temp", "mild")
        self.assertIn("Energy   ", short_out)
        self.assertIn("from the battery (no fuel burned)", short_out)
        self.assertNotIn("Fuel     0.0 gal", short_out)
        self.assertRegex(short_out, r"US-MA\s+10 mi\s+[\d.]+ kWh")
        self.assertIn("none from the car;", short_out)
        self.assertIn("from producing the electricity", short_out)
        self.assertIn("electricity: US-MA", short_out)

        # Mixed PHEV: CO2 mentions fuel and electricity and prints grids
        mixed_out = run("Boston, MA", "New York, NY", "--car", "2020 Toyota Prius Prime", "--temp", "mild")
        self.assertIn("including producing the fuel and electricity", mixed_out)
        self.assertIn("electricity: ", mixed_out)

        # --start-charge 0 suppresses '--start-charge 0 if it's empty' note
        zero_out = run("Boston, MA", "New York, NY", "--car", "2020 Toyota Prius Prime", "--start-charge", "0", "--temp", "mild")
        self.assertNotIn("--start-charge 0 if it's empty", zero_out)

        # CLI compare Ratings never hides PHEV battery kWh price behind ', ...' when >3 fuel prices exist
        phev_car = {"name": "Prius Prime", "error": None, "cost": 12.0, "cost_per_distance": 0.06, "co2": "20 kg",
                    "energy": {"amount": 3.0, "unit": "gal"}, "battery_kwh": 6.0, "fuel": "gasoline",
                    "economy": {"rated": 54.0, "value": 52.0, "unit": "MPG", "source": "EPA"},
                    "total_s": 7200, "stops": 0, "charging": False, "notes": [],
                    "prices": [{"amount": 3.8, "currency": "USD", "unit": "gal", "grade": "Regular"},
                               {"amount": 3.9, "currency": "USD", "unit": "gal", "grade": "Regular"},
                               {"amount": 4.0, "currency": "USD", "unit": "gal", "grade": "Regular"},
                               {"amount": 4.1, "currency": "USD", "unit": "gal", "grade": "Regular"},
                               {"amount": 0.25, "currency": "USD", "unit": "kWh", "grade": None}]}
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            cli._print_comparison({"currency": "USD", "distance": 200.0, "distance_unit": "mi", "round_trip": False, "router": "valhalla",
                                   "stops": ["A", "B"], "conditions": {"traffic": "light", "temperature": None},
                                   "cars": [phev_car, {**phev_car, "name": "Other"}], "cheapest": 0, "lowest_co2": 0, "notes": [], "references": []})
        self.assertIn("$0.250/kWh", buf.getvalue())

        # Multi-leg CLI output includes per-leg duration; Weather without --depart omits 9-space clock indent
        legs_out = run("Boston, MA", "Hartford, CT", "New York, NY", "--mpg", "30")
        self.assertRegex(legs_out, r"Boston, Massachusetts → Hartford, Connecticut: [\d,.]+ km · (?:\d+ h \d+ min|\d+ min)")
        weather_lines = [line for line in legs_out.splitlines() if "US-MA" in line and "°C" in line]
        self.assertTrue(weather_lines)
        self.assertFalse(weather_lines[0].startswith(" " * 12), weather_lines[0])

        # --optimize-stops TTY progress uses single-line \r\033[K with (N/60) counter
        out, err = io.StringIO(), io.StringIO()
        fake_order = {"goal_text": "lowest cost", "electric": False, "currency": "USD", "distance_unit": "mi", "round_trip": False,
                      "yours": {"cost": 10.0, "co2": "5 kg", "driving_s": 3600, "total_s": 3600, "distance": 100.0},
                      "best": {"cost": 10.0, "co2": "5 kg", "driving_s": 3600, "total_s": 3600, "distance": 100.0,
                               "names": ["Boston", "Hartford", "New York"], "stops": ["Boston, MA", "Hartford, CT", "New York, NY"],
                               "order": [0, 1, 2], "stop_hours": {}},
                      "better": False, "gain": 0.0, "checked_all": True, "limit": 60, "fills_dropped": 0, "fills_kept": [], "notes": []}
        def fake_opt(req, goal, say):
            say("Checking orders", 3)
            return dict(fake_order)
        with patch_web(FakeWeb()), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), \
                mock.patch("sys.stderr.isatty", return_value=True), mock.patch("sys.stdin.isatty", return_value=False), \
                mock.patch.object(cli.optimize, "optimize", side_effect=fake_opt):
            code = cli.main(["Boston, MA", "Hartford, CT", "New York, NY", "--round-trip", "--mpg", "30", "--optimize-stops", "cost"])
        self.assertEqual(code, 0, err.getvalue())
        self.assertIn("\r\033[K  … Checking orders (3/60)", err.getvalue())

    def test_validation_save_config_json_no_prompt_for_page_and_compare_coords(self):
        # api.for_page never produces double period '..'
        page = api.for_page({"notes": [cli.Note("No public price available.", "charge_price_for"),
                                       cli.Note("Part of this route charges a toll; enter it with --tolls", "tolls")]})
        self.assertEqual([a["text"] for a in page["attention"]],
                         ["No public price available.", "Part of this route charges a toll."])

        # files.check gives accurate error for dict on list setting; from_body folds named stop_time
        with self.assertRaisesRegex(ValueError, "must be a list"):
            files.check({"stops": ["A", "B"], "price_for": {"DE": 1.8}})
        folded = files.from_body({"stops": ["Boston, MA", "Hartford, CT", "New York, NY"], "stop_time": ["Hartford=30min"], "mpg": 30})
        self.assertEqual(folded["stops"][1]["time"], "30min")
        self.assertNotIn("stop_time", folded)

        # files.to_body catches invalid time even on stop 1 / final one-way stop
        with self.assertRaises(ValueError) as ctx:
            files.to_body({"stops": [{"place": "A", "time": "banana"}, {"place": "B"}]})
        self.assertEqual(getattr(ctx.exception, "about", {}).get("field"), "stop_time")

        # drivewell config validates tank/battery_health/vehicle_weight without cars, stop count, and stop time
        for name, content in (
            ("bad_tank.toml", 'tank = "50%"\n[[stops]]\nplace = "A"\n[[stops]]\nplace = "B"\n'),
            ("bad_bh.toml", 'battery_health = "900%"\n[[stops]]\nplace = "A"\n[[stops]]\nplace = "B"\n'),
            ("bad_wt.toml", 'vehicle_weight = "999999kg"\n[[stops]]\nplace = "A"\n[[stops]]\nplace = "B"\n'),
            ("one_stop.toml", 'max_speed = "65mph"\n[[stops]]\nplace = "A"\n'),
            ("bad_time.toml", 'max_speed = "65mph"\n[[stops]]\nplace = "A"\ntime = "nope"\n[[stops]]\nplace = "B"\n'),
        ):
            p = self.dir / name
            p.write_text(content)
            self.assertNotEqual(self.run_raw("config", str(p))[0], 0, name)
        good_ev_tank = self.dir / "ev_tank.toml"
        good_ev_tank.write_text('tank = "75kWh"\n[[stops]]\nplace = "A"\n[[stops]]\nplace = "B"\n')
        self.assertEqual(self.run_raw("config", str(good_ev_tank))[0], 0)
        # Reusable 0-stop car/settings trip file is valid; 1-stop stops-only files are rejected
        reusable = self.dir / "reusable.toml"
        reusable.write_text('[[cars]]\ncar = "2020 Honda Civic 4Dr"\n')
        self.assertEqual(self.run_raw("config", str(reusable))[0], 0)
        for name, content in (("one_stop_only.toml", '[[stops]]\nplace = "A"\n'), ("one_stop.txt", "Boston, MA\n")):
            p = self.dir / name
            p.write_text(content)
            self.assertNotEqual(self.run_raw("config", str(p))[0], 0, name)
        # CLI _print_result displays usable of rated_capacity when battery health reduces EV capacity
        deg_out = run("--distance", "100km", "--country", "DE", "--kwh100km", "18", "--tank", "60kWh",
                      "--battery-health", "80%", "--price", "0.35", "--temp", "mild")
        self.assertIn("Battery  48 kWh usable of 60 kWh", deg_out)

        # Bare --stop-time on a 2-stop one-way trip emits a note instead of silently ignoring
        est_st = json.loads(run("Boston, MA", "New York, NY", "--mpg", "30", "--stop-time", "45min", "--json"))
        self.assertTrue(any("intermediate stops" in n for n in est_st["notes"]))

        # --save-config does not write before validating stop count, and preserves cars 2..N on multi-car config
        bad_out = self.dir / "no_stops.toml"
        self.assertNotEqual(self.run_raw("--mpg", "30", "--save-config", str(bad_out))[0], 0)
        self.assertFalse(bad_out.exists())
        multi = self.dir / "multi.toml"
        multi.write_text(files.dump(TRIP, "toml"))
        saved = self.dir / "multi_saved.toml"
        run("--config", str(multi), "--save-config", str(saved))
        reloaded = files.read(saved.read_text(), "multi_saved.toml")["trip"]
        self.assertEqual(len(reloaded["cars"]), 2)
        self.assertEqual(reloaded["cars"][1]["name"], "My EV")

        # --json never invokes _prompt_choice even when stdin is a TTY
        out, err = io.StringIO(), io.StringIO()
        with patch_web(FakeWeb()), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), \
                mock.patch("sys.stdin.isatty", return_value=True), \
                mock.patch.object(cli, "_prompt_choice", side_effect=AssertionError("must not prompt in --json")):
            code = cli.main(["Boston, MA", "New York, NY", "--car", "2020 Honda Civic", "--json"])
        self.assertEqual(code, 2)

        # api.compare returns stop_points and geometry for map rendering (while CLI --json strips geometry)
        with patch_web(FakeWeb()):
            cmp_api = api.compare({"stops": ["Boston, MA", "New York, NY"], "cars": [{"mpg": 30}, {"mpg": 20}]})
        self.assertEqual(cmp_api["stops"], ["Boston, Massachusetts", "New York"])
        self.assertEqual(len(cmp_api["stop_points"]), 2)
        self.assertTrue(all(k in cmp_api["stop_points"][0] for k in ("name", "address", "lat", "lon")))
        self.assertTrue(cmp_api.get("geometry"))
        cmp_cli = json.loads(run("compare", "Boston, MA", "New York, NY", "--car", "mpg=30", "--car", "mpg=20", "--json"))
        self.assertNotIn("geometry", cmp_cli)

    def test_mcp_wrapper_unwrap_needs_price_option_validation_and_stations(self):
        def call_mcp(name: str, web: FakeWeb | None = None, **args) -> dict:
            out = io.StringIO()
            msg = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}}) + "\n"
            with patch_web(web or FakeWeb()):
                mcp.Server(io.StringIO(msg), out).run()
            return json.loads(out.getvalue().splitlines()[-1])["result"]

        # read_trip_file full wrapper works directly in estimate_trip, and round_trip=False handles final-stop time
        rt_toml = 'round_trip = true\n[[stops]]\nplace = "Boston, MA"\n[[stops]]\nplace = "New York, NY"\ntime = "2h"\n[[cars]]\nmpg = 30\n'
        wrapped = call_mcp("read_trip_file", text=rt_toml, filename="trip.toml")["structuredContent"]
        res = call_mcp("estimate_trip", trip=wrapped, round_trip=False)
        self.assertFalse(res["isError"], res)
        self.assertFalse(res["structuredContent"]["round_trip"])
        self.assertEqual(res["structuredContent"]["time"]["stops_s"], 0)

        # option overrides saved id in MCP estimate_trip
        oct_trip = {"stops": ["Berlin", "Paris"], "cars": [{"id": "eu-4357b23e", "car": "2018 Skoda Octavia"}]}
        res_opt = call_mcp("estimate_trip", trip=oct_trip, option="2")
        self.assertFalse(res_opt["isError"], res_opt)
        self.assertIn("Petrol", res_opt["structuredContent"]["vehicle"])

        # NeedsPrice returns structured places + retry in structuredContent
        need = call_mcp("estimate_trip", distance="100km", country="JP", l100km=6)
        self.assertTrue(need["isError"])
        self.assertEqual(need["structuredContent"]["kind"], "price")
        self.assertEqual(need["structuredContent"]["places"], [{"country": "JP", "region": None, "unit": "L", "currency": "JPY", "fuel": "gasoline"}])
        self.assertFalse(need["structuredContent"]["retry"])

        # write_trip_file validates settings, unknown fields, and MAX_CARS
        self.assertTrue(call_mcp("write_trip_file", format="toml", stops=["A", "B"], max_speed="fast")["isError"])
        self.assertTrue(call_mcp("write_trip_file", format="toml", stops=["A", "B"], mpg=-5)["isError"])
        self.assertTrue(call_mcp("write_trip_file", format="toml", stops=["A", "B"], car="2020 Honda Civic 4Dr",
                                 cars=[{"mpg": 20 + i} for i in range(files.MAX_CARS)])["isError"])

        # compare_cars strips geometry in MCP
        cmp_res = call_mcp("compare_cars", stops=["Boston, MA", "New York, NY"], cars=[{"mpg": 30}, {"mpg": 20}])
        self.assertFalse(cmp_res["isError"], cmp_res)
        self.assertNotIn("geometry", cmp_res["structuredContent"])
        self.assertEqual(len(cmp_res["structuredContent"]["stop_points"]), 2)

        # estimate_trip omits stations by default, and returns compact numbered stations when stations="all" or distance is passed
        st_web = lambda: FakeWeb(stations=[
            (41.9483, -71.7957, {"name": "Shell Pike", "amenity": "fuel"}),
            (41.1246, -73.2692, {"name": "Exxon Exit 9", "amenity": "fuel"}),
        ])
        default_est = call_mcp("estimate_trip", web=st_web(), stops=["Boston, MA", "New York, NY"], mpg=30)
        self.assertFalse(default_est["isError"], default_est)
        self.assertNotIn("stations", default_est["structuredContent"])

        all_st = call_mcp("estimate_trip", web=st_web(), stops=["Boston, MA", "New York, NY"], mpg=30, stations="all")
        self.assertFalse(all_st["isError"], all_st)
        rows = all_st["structuredContent"]["stations"]
        self.assertEqual(len(rows), 2)
        self.assertEqual([s["n"] for s in rows], [1, 2])
        self.assertEqual([s["name"] for s in rows], ["Shell Pike", "Exxon Exit 9"])

        near_st = call_mcp("estimate_trip", web=st_web(), stops=["Boston, MA", "New York, NY"], mpg=30, stations="50mi")
        self.assertFalse(near_st["isError"], near_st)
        self.assertEqual([s["n"] for s in near_st["structuredContent"]["stations"]], [1])

        # Whitespace-only stations in MCP estimate_trip is treated as omitted (no lookup, no error)
        ws_web = st_web()
        ws_est = call_mcp("estimate_trip", web=ws_web, stops=["Boston, MA", "New York, NY"], mpg=30, stations="   ")
        self.assertFalse(ws_est["isError"], ws_est)
        self.assertNotIn("stations", ws_est["structuredContent"])

        # compare_cars schema excludes fill and no_suggest (matching CLI compare)
        cmp_tool = next(t for t in mcp.tools() if t["name"] == "compare_cars")
        cmp_props = cmp_tool["inputSchema"]["properties"]
        self.assertNotIn("fill", cmp_props)
        self.assertNotIn("no_suggest", cmp_props)

    def test_wave2_cli_demo_explain_explore_links_url_and_exports(self):
        # 1. drivewell demo (list, json, snapshot, compare snapshot, save-config, live)
        demo_list = run("demo")
        self.assertIn("North America", demo_list)
        self.assertIn("us-ev", demo_list)
        self.assertIn("python3 -m drivewell", demo_list)
        self.assertEqual(len(json.loads(run("demo", "--json"))), len(demos.demo_ids()))

        snap = run("demo", "us-ev", "--snapshot")
        self.assertIn("Example snapshot:", snap)
        self.assertIn("Tesla Model Y", snap)
        snap_json = json.loads(run("demo", "us-ev", "--snapshot", "--json"))
        self.assertNotIn("geometry", snap_json)
        self.assertGreater(snap_json["total_cost"], 0)

        cmp_snap = run("demo", "compare-powertrains", "--snapshot")
        self.assertIn("Prius Prime", cmp_snap)

        saved_demo = self.dir / "demo_us_ev.toml"
        run("demo", "us-ev", "--save-config", str(saved_demo))
        self.assertEqual(files.read(saved_demo.read_text(), "demo_us_ev.toml")["kind"], "trip")

        live_demo = json.loads(run("demo", "eu-cross-border", "--json"))
        self.assertGreater(live_demo["total_cost"], 0)

        # 2. drivewell explain (list, topic, markdown, json, unknown)
        self.assertIn("charging-taper", run("explain"))
        self.assertIn("What it is:", run("explain", "charging-taper"))
        self.assertIn("## Fast-charging stops", run("explain", "charging-taper", "--markdown"))
        self.assertEqual(json.loads(run("explain", "charging-taper", "--json"))["id"], "charging-taper")
        self.assertEqual(len(json.loads(run("explain", "--json"))), len(explain.TOPICS))
        self.assertNotEqual(self.run_raw("explain", "no-such-topic")[0], 0)
        err_buf = io.StringIO()
        with contextlib.redirect_stderr(err_buf), self.assertRaises(SystemExit) as ctx:
            cli.main(["explain", "charging-taper", "--json", "--markdown"])
        self.assertEqual(ctx.exception.code, 2)
        self.assertIn("not allowed with argument", err_buf.getvalue())

        # 3. drivewell explore (all 5 CLI labs + negative temp/headwind + metric + json)
        spd_json = json.loads(run("explore", "speed", "--vehicle", "ev", "--speed", "75", "--json"))
        self.assertEqual((spd_json["lab"], spd_json["params"]["vehicle"]), ("speed", "ev"))
        self.assertIn("Cruising Speed", run("explore", "speed", "--units", "metric"))
        self.assertIn("Errands check", run("explore", "temp", "--temp", "-5", "--units", "metric"))
        self.assertIn("2x (10->80%)", run("explore", "charging", "--start-pct", "15", "--target-pct", "85"))
        self.assertIn("Hills", run("explore", "towing", "--grade", "5", "--trailer", "enclosed", "--headwind", "-10", "--rain"))
        grid_json = json.loads(run("explore", "--units", "metric", "grid", "--country", "NO", "--json"))
        self.assertEqual((grid_json["lab"], grid_json["selected"]["country"]), ("grid", "NO"))

        # 4. estimate --from-url, --links, --export (gpx, kml, ics, summary), and --stops-file (.gpx/.kml/.kmz)
        gpx_path = self.dir / "trip.gpx"
        kml_path = self.dir / "trip.kml"
        ics_path = self.dir / "trip.ics"
        md_path = self.dir / "trip.md"
        url = "https://www.google.com/maps/dir/Boston,+MA/New+York,+NY"
        out = run(
            "estimate",
            "--from-url", url,
            "--mpg", "30",
            "--depart", "2026-12-20 08:00",
            "--temp", "mild",
            "--links",
            "--export", f"gpx:{gpx_path}",
            "--export", f"kml:{kml_path}",
            "--export", f"ics:{ics_path}",
            "--export", f"summary:{md_path}",
        )
        self.assertIn("Links", out)
        self.assertIn("https://www.google.com/maps/dir/", out)
        self.assertIn("https://maps.apple.com/directions", out)
        self.assertIn("https://waze.com/ul?", out)
        self.assertIn("https://www.openstreetmap.org/directions", out)
        self.assertIn("<trkpt", gpx_path.read_text(encoding="utf-8"))
        self.assertIn("<LineString>", kml_path.read_text(encoding="utf-8"))
        ics_txt = ics_path.read_text(encoding="utf-8")
        self.assertIn("BEGIN:VCALENDAR", ics_txt)
        self.assertIn("DTSTART:20261220T080000", ics_txt)
        self.assertIn("# Boston", md_path.read_text(encoding="utf-8"))

        # --links --json includes links and strips geometry and process-local trip_id
        est_json = json.loads(run("estimate", "--from-url", url, "--mpg", "30", "--links", "--json"))
        self.assertIn("links", est_json)
        self.assertNotIn("geometry", est_json)
        self.assertNotIn("trip_id", est_json)

        # compare --from-url parses and runs cleanly alongside estimate --from-url
        cmp_url = json.loads(run("compare", "--from-url", url, "--car", "mpg=30", "--car", "mpg=45", "--json"))
        self.assertEqual(len(cmp_url["cars"]), 2)
        self.assertGreater(cmp_url["distance"], 100)

        # CLI help mentions GeoJSON for --stops-file and PlugShare for --links
        est_help = next(a for a in cli._parser()._actions if isinstance(a, cli.argparse._SubParsersAction)).choices["estimate"].format_help()
        self.assertIn("GeoJSON", est_help)
        self.assertIn("PlugShare", est_help)

        # --stops-file with .gpx, .kml, and binary .kmz
        kmz_path = self.dir / "trip.kmz"
        with zipfile.ZipFile(kmz_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("doc.kml", kml_path.read_bytes())
        for sf in (gpx_path, kml_path, kmz_path):
            sf_json = json.loads(run("estimate", "--stops-file", str(sf), "--mpg", "30", "--json"))
            self.assertGreater(sf_json["distance"], 100, sf.name)

        # Invalid --export spec fails before running
        bad_code, _, bad_err = self.run_raw("Boston, MA", "New York, NY", "--mpg", "30", "--export", "pdf:trip.pdf")
        self.assertNotEqual(bad_code, 0)
        self.assertIn("--export", bad_err)


class MoneyRegionsTest(unittest.TestCase):
    def test_money_region_names_cover_all_us_ca_au_codes(self):
        data = api.money()
        self.assertEqual(data["version"], api.PAGE)
        by_cc = {c["code"]: c["regions"] for c in data["countries"]}
        names = data["region_names"]
        self.assertEqual(set(names), {"US", "CA", "AU"})
        for cc in ("US", "CA", "AU"):
            codes = by_cc[cc]
            self.assertTrue(codes, cc)
            self.assertEqual(set(names[cc]), set(codes), cc)
            for code in codes:
                self.assertIsInstance(names[cc][code], str)
                self.assertTrue(names[cc][code].strip(), f"{cc}-{code}")
        self.assertEqual(names["US"]["CO"], "Colorado")
        self.assertEqual(names["US"]["DC"], "District of Columbia")
        self.assertEqual(names["CA"]["ON"], "Ontario")
        self.assertEqual(names["AU"]["NSW"], "New South Wales")


if __name__ == "__main__":
    unittest.main()
