"""Stop ordering, the trip's clock, ferries and your own figures, on an invented map."""
import contextlib
import io
import itertools
import json
import math
import random
import shlex
import shutil
import socket
import subprocess
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

from tests.fakes import PLACES, FakeWeb, patch_web
from drivewell import api, cli, economy, http, optimize, trip, web
from drivewell.model import Conditions, Economy
from drivewell.routing import polyline
from drivewell.stations import cumulative_km

STATES = ["MA", "CT", "NY", "PA", "VT"]


def towns(n: int, seed: int, spread: float = 1.5) -> dict:
    rnd, out = random.Random(seed), {}
    for i in range(n):
        state = STATES[i % len(STATES)]
        out[f"town{i}"] = {"lat": f"{42 + rnd.uniform(-spread, spread):.4f}", "lon": f"{-73 + rnd.uniform(-spread, spread) * 1.3:.4f}",
                           "display_name": f"Town{i}, {state}, United States",
                           "address": {"state": state, "country": "United States", "country_code": "us", "ISO3166-2-lvl4": f"US-{state}"}}
    return out


class MapWeb(FakeWeb):
    """Roads between any two towns, with a table of driving times that is off by some percent, like the real one."""
    def __init__(self, places: dict, seed: int = 0, ferries: set = frozenset(), error: float = 0.08, **kw):
        super().__init__(**kw)
        self.towns, self.seed, self.ferries, self.error, self.legs = places, seed, ferries, error, []

    def rnd(self, *key) -> random.Random:
        return random.Random("|".join(map(str, (self.seed, *key))))

    def km(self, a, b) -> float:
        (pa, pb) = self.towns[a], self.towns[b]
        line = [[float(pa["lon"]), float(pa["lat"])], [float(pb["lon"]), float(pb["lat"])]]
        return cumulative_km(line)[-1] * self.rnd(a, b, "km").uniform(1.1, 1.5) + 1

    def _route(self, a, b):
        if a not in self.towns:
            return super()._route(a, b)
        km, r = self.km(a, b), self.rnd(a, b, "road")
        fast = r.uniform(0.2, 0.9)
        states = [{"country_code": self.towns[x]["address"]["country_code"].upper(), "state_code": self.towns[x]["address"].get("state")} for x in (a, b)]
        return states, [(km * 0.1, 40, 40, "residential", 12, 0), (km * 0.45 * fast, 105, 105, "motorway", 2, 0), (km * 0.45 * (1 - fast), 72, 72, "primary", 3, 0),
                        (km * 0.45 * (1 - fast), 72, 72, "primary", 3, 1), (km * 0.45 * fast, 105, 105, "motorway", 2, 1)]

    def get_json(self, url, params=None, **kw):
        if "/v1/driving/" in url:
            http.spend()
        if "/table/v1/driving/" in url:
            self.calls.append((url, params))
            at = [tuple(float(x) for x in p.split(",")) for p in url.rsplit("/", 1)[1].split(";")]
            names = [self._name({"lon": lon, "lat": lat}) for lon, lat in at]
            out = {"code": "Ok", "durations": [], "distances": []}
            for a in names:
                rows = [(0.0, 0.0) if a == b else self.rough(a, b) for b in names]
                out["durations"].append([t for t, _ in rows])
                out["distances"].append([d for _, d in rows])
            return out
        return super().get_json(url, params, **kw)

    def rough(self, a, b):
        _, edges = self._route(a, b)
        off = 1 + self.rnd(a, b, "rough").uniform(-self.error, self.error)
        return 0.9 * off * sum(e[0] / e[1] * 3600 for e in edges), self.km(a, b) * 1000

    def post_json(self, url, payload, **kw):
        if "valhalla" in url or url.endswith(("/route", "/height", "/trace_attributes")):
            http.spend()
        if url.endswith("/trace_attributes"):
            self.calls.append((url, payload))
            pts = [tuple(round(x, 5) for x in p) for p in polyline.decode(payload["encoded_polyline"])]
            for a, b, shape in reversed(self.legs):
                if pts[0] in shape and pts[-1] in shape and shape.index(pts[0]) < shape.index(pts[-1]):
                    break
            else:
                raise AssertionError("unknown road")
            states, edges = self._route(a, b)
            km = sum(e[0] for e in edges)
            lo, hi, at, out = shape.index(pts[0]) / 40 * km, shape.index(pts[-1]) / 40 * km, 0.0, []
            for n, (length, speed, limit, cls, density, admin) in enumerate(edges):
                at, part = at + length, min(at + length, hi) - max(at, lo)
                if part > 1e-9:
                    ferry = (a, b) in self.ferries and n in (1, 2)
                    out.append({"length": part, "speed": speed, "speed_limit": limit, "road_class": cls, "density": density,
                                "use": "ferry" if ferry else "road", "end_node": {"admin_index": admin}})
            return {"edges": out, "admins": states, "units": "kilometers"}
        if url.endswith("/height"):
            self.calls.append((url, payload))
            pts = polyline.decode(payload["encoded_polyline"])
            cum = cumulative_km(pts)
            hill = lambda lon, lat: 300 * math.sin(lat * 9) + 250 * math.cos(lon * 11)
            return {"range_height": [[k * 1000, hill(*p)] for k, p in zip(cum, pts)]}
        out = super().post_json(url, payload, **kw)
        if url.endswith("/route"):
            names = [self._name(l) for l in payload["locations"]]
            for a, b, leg in zip(names, names[1:], out["trip"]["legs"]):
                self.legs.append((a, b, [tuple(round(x, 5) for x in p) for p in polyline.decode(leg["shape"])]))
        return out


class OptimizeCase(unittest.TestCase):
    PRICES = {"US-MA": 3.0, "US-CT": 3.9, "US-NY": 3.4, "US-PA": 4.4, "US-VT": 3.2}

    def world(self, n, seed=1, spread=1.5, **kw):
        places = towns(n, seed, spread)
        self.enterContext(mock.patch.dict(PLACES, places))
        web = MapWeb(places, seed, **kw)
        self.enterContext(patch_web(web))
        return web

    def request(self, n, econ=None, **kw):
        cond = kw.pop("conditions", Conditions(depart=datetime(2026, 12, 14, 7, 0)))
        scale = 0.06 if econ and econ.kind == "electric" else 1.0      # per kWh rather than per gallon
        kw.setdefault("region_prices", {k: v * scale for k, v in self.PRICES.items()})
        return trip.TripRequest(stops=[f"town{i}" for i in range(n)], economy=econ or economy.manual(mpg=30), conditions=cond, find_stations=False, **kw)

    def searcher(self, req, goal):
        s = optimize._Search(req, goal, lambda *a: None, http.Budget(10 ** 6))
        s.prepare()
        return s

    def total(self, s, order) -> float:
        """What the search should find for an order, added up the plain way."""
        hour = used = total = 0.0
        for a, b in s.pairs(order):
            p = s.parts(a, b, hour)
            adds, off, drawn = s.step_cost(p, used, s.known[a, b].crossings if (a, b) in s.known else 0)
            if hour + p.hours > s.horizon:
                return math.inf
            total, used = total + adds, used + drawn
            hour += p.hours + off + s.req.stop_hours.get(b, 0.0)
        return total


class SearchTest(OptimizeCase):
    def test_same_winner_as_trying_every_order(self):
        cars = {"petrol": economy.manual(mpg=30), "electric": economy.manual(kwh100km=18)}
        cars["plug-in"] = replace(economy.manual(mpg=50), plug=Economy("electric", 15.0, 18.0, 16.5, "electricity", tank=12.0))
        for car, goal, round_trip in (("petrol", "cost", False), ("petrol", "driving-time", True), ("electric", "cost", True),
                                      ("electric", "total-time", False), ("electric", "co2", False), ("plug-in", "cost", False), ("plug-in", "co2", True)):
            for seed in (1, 2):
                with self.subTest(car=car, goal=goal, round_trip=round_trip, seed=seed):
                    n = 5 if round_trip else 6
                    self.world(n, seed, spread=2.0)
                    s = self.searcher(self.request(n, cars[car], round_trip=round_trip, stop_hours={2: 3.0}, charge_price=0.5 if car != "petrol" else None), goal)
                    every = sorted((self.total(s, o), o) for o in itertools.permutations(s.mine))
                    self.assertGreater(every[-1][0], every[0][0] * 1.05)      # the order matters here
                    found = s.search(keep=3)
                    self.assertEqual(len(found), 3)
                    for (value, _), (best, _) in zip(found, every):
                        self.assertAlmostEqual(value, best, places=6)

    def test_full_estimates_of_every_order_agree(self):
        """The search adds up legs; the full estimate drives the whole trip. Their winners must be worth the same."""
        for goal, key in (("cost", "cost"), ("co2", "co2_kg"), ("total-time", "total_s")):
            with self.subTest(goal=goal):
                self.world(6, 4, spread=2.0)
                s = self.searcher(self.request(6, weather=True), goal)
                every = list(itertools.permutations(s.mine))
                for o in every:
                    if any(p not in s.known for p in s.pairs(o)):
                        s.learn(s.pairs(o))
                full = {o: s.measure(o)[key] for o in every}
                self.assertLess(full[s.search(keep=1)[0][1]], min(full.values()) * 1.005)

    def test_result_is_never_worse_and_repeats_as_an_estimate(self):
        for seed in (1, 2, 3):
            with self.subTest(seed=seed):
                self.world(6, seed)
                req = self.request(6)
                mine = trip.plan_trip(req)
                steps = []
                r = optimize.optimize(req, "cost", lambda text, n: steps.append(n))
                self.assertAlmostEqual(r["yours"]["cost"], mine["total_cost"], delta=0.02)
                self.assertLessEqual(r["best"]["cost"], r["yours"]["cost"])
                self.assertEqual((r["best"]["order"][0], r["best"]["order"][-1], sorted(r["best"]["order"])), (0, 5, list(range(6))))
                self.assertEqual(steps, sorted(steps))
                self.assertLessEqual(r["requests"], optimize.MAX_REQUESTS)
                again = trip.plan_trip(replace(req, stops=r["best"]["stops"]))      # asked for directly, it costs the same
                self.assertAlmostEqual(again["total_cost"], r["best"]["cost"], delta=0.02 * max(1, again["total_cost"] / 20))

    def test_weather_missing_for_one_order_is_left_out_for_all(self):
        web = self.world(5, 3)
        req, real, asked = self.request(5, weather=True), web.weather, []
        trip.plan_trip(req)

        def flaky(url, params):
            asked.append(url)
            if len(asked) == 2:      # the stops answer, then one order's route doesn't
                raise http.FetchError("timed out")
            return real(url, params)
        web.weather = flaky
        r = optimize.optimize(req, "cost")
        self.assertEqual((r["yours"]["weather"], r["best"]["weather"]), (False, False))
        self.assertTrue(any("compared without it" in n for n in r["notes"]))

    def test_stops_at_the_request_limit(self):
        web = self.world(9, 2, spread=2.5)
        req = self.request(9)
        trip.plan_trip(req)
        before = len(web.calls)
        with mock.patch.object(optimize, "MAX_REQUESTS", 12):
            r = optimize.optimize(req, "cost")
        maps = [u for u, _ in web.calls[before:] if u.endswith(("/route", "/height", "/trace_attributes")) or "/table/" in u]
        self.assertLessEqual(len(maps), 12)
        self.assertEqual(r["requests"], len(maps))
        self.assertFalse(r["checked_all"])
        self.assertLessEqual(r["best"]["cost"], r["yours"]["cost"])
        with self.assertRaises(http.BudgetSpent), http.shared_budget(1):
            http.spend(), http.spend()
        http.spend()      # no limit outside the block

    def test_refuses_what_it_cannot_reorder(self):
        self.world(4)
        many = self.request(optimize.MAX_STOPS + 3)
        for req, why in ((self.request(3), "only one"), (many, "at most 8"), (self.request(4, distance_km=500.0), "distance")):
            with self.assertRaisesRegex(optimize.Unsuitable, why):
                optimize.optimize(req, "cost")
        self.assertIsNone(optimize.availability(self.request(3)))
        self.assertIn("at most", optimize.availability(many)["why"])
        with self.assertRaises(ValueError):
            optimize.optimize(self.request(4), "beauty")

    def test_order_with_an_unknown_ferry_is_not_called_cheaper(self):
        """A ferry burns no fuel, so without a fare it would always look like a bargain."""
        for seed in range(1, 9):
            self.world(5, seed)
            free = optimize.optimize(self.request(5), "cost")
            if free["better"]:
                break
        way = free["best"]["order"]
        boats = {(f"town{a}", f"town{b}") for a, b in zip(way, way[1:])} - {(f"town{i}", f"town{i + 1}") for i in range(4)}
        self.assertTrue(boats)
        self.world(5, seed, ferries=boats)
        unknown = optimize.optimize(self.request(5), "cost")
        self.assertEqual(unknown["best"]["ferries"], 0)
        self.world(5, seed, ferries=boats)
        known = optimize.optimize(self.request(5, ferry_fare=0.0), "cost")
        self.assertGreater(known["best"]["ferries"], 0)
        self.world(5, seed, ferries=boats)
        dear = optimize.optimize(self.request(5, ferry_fare=500.0), "cost")
        self.assertEqual(dear["best"]["ferries"], 0)


class ClockTest(OptimizeCase):
    def test_time_at_stops_moves_the_rest_of_the_trip(self):
        self.world(3)
        early = trip.plan_trip(self.request(3, weather=True))
        late = trip.plan_trip(self.request(3, weather=True, stop_hours={1: 6.0}))
        self.assertEqual((early["time"]["stops_s"], late["time"]["stops_s"]), (0, 6 * 3600))
        self.assertEqual(late["time"]["total_s"], late["time"]["driving_s"] + 6 * 3600)
        self.assertNotEqual(early["weather"][-1]["clock"], late["weather"][-1]["clock"])
        self.assertNotEqual(early["energy"]["amount"], late["energy"]["amount"])      # another temperature, and a cold start
        self.assertEqual(late["conditions"]["cold_starts"], early["conditions"]["cold_starts"] + 1)

    def test_rush_hour_slows_only_the_leg_it_hits(self):
        self.world(3)
        night = trip.plan_trip(self.request(3, conditions=Conditions(depart=datetime(2026, 12, 14, 2, 0))))
        rush = trip.plan_trip(self.request(3, conditions=Conditions(depart=datetime(2026, 12, 14, 7, 30))))
        self.assertGreater(rush["legs"][0]["duration_s"], night["legs"][0]["duration_s"])
        for r in (night, rush):
            self.assertAlmostEqual(sum(l["duration_s"] for l in r["legs"]), r["duration_s"], delta=2)

    def test_no_traffic_time_is_the_routers(self):
        self.world(4)
        r = trip.plan_trip(self.request(4, conditions=Conditions(traffic="none")))
        web_s = sum(e[0] / e[1] * 3600 for i in range(3) for e in MapWeb(towns(4, 1), 1)._route(f"town{i}", f"town{i + 1}")[1])
        self.assertAlmostEqual(r["duration_s"], web_s, delta=5)

    def test_a_speed_limit_of_your_own_takes_longer(self):
        self.world(3)
        usual = trip.plan_trip(self.request(3, conditions=Conditions(traffic="none")))
        slow = trip.plan_trip(self.request(3, conditions=Conditions(traffic="none", max_speed_kmh=80.0)))
        self.assertGreater(slow["duration_s"], usual["duration_s"] * 1.02)

    def test_charging_delays_what_comes_after(self):
        self.world(4, spread=3.0)
        ev = economy.manual(kwh100km=18)
        r = trip.plan_trip(self.request(4, ev, weather=True))
        self.assertGreater(r["time"]["charging_s"], 0)
        self.assertEqual(r["time"]["total_s"], r["charging"]["total_s"])
        arrives = datetime(2026, 12, 14, 7, 0) + timedelta(seconds=r["time"]["total_s"])      # the last row is the arrival
        self.assertLess(abs(datetime.fromisoformat(r["weather"][-1]["time"]) - arrives), timedelta(minutes=2))


class OwnNumbersTest(OptimizeCase):
    def test_ferries_are_named_and_your_figures_are_added(self):
        self.world(2, ferries={("town0", "town1")})
        plain = trip.plan_trip(self.request(2))
        self.assertEqual((plain["ferries"]["crossings"], plain["extras"]), (1, []))
        self.assertTrue(any("ferry" in n and "not included" in n for n in plain["notes"]))
        mine = trip.plan_trip(self.request(2, ferry_fare=40.0, ferry_co2_kg=12.0, ferry_wait_h=0.75, tolls=5.5))
        self.assertAlmostEqual(mine["total_cost"], mine["cost"]["estimate"] + 45.5, places=2)
        self.assertAlmostEqual(mine["emissions"]["total_kg"], plain["emissions"]["total_kg"] + 12, delta=0.2)
        self.assertEqual(mine["time"]["ferry_wait_s"], 2700)
        self.assertFalse(any("not included" in n for n in mine["notes"]))

    def test_avoiding_ferries_is_asked_of_the_router(self):
        web = self.world(2)
        trip.plan_trip(self.request(2, ferries=False))
        sent = next(p for u, p in web.calls if u.endswith("/route"))
        self.assertEqual(sent["costing_options"]["auto"]["use_ferry"], 0)

    def test_own_grid_figure(self):
        self.world(2)
        ev = economy.manual(kwh100km=18)
        r = trip.plan_trip(self.request(2, ev, grid_co2={"US-MA": 100.0, "": 200.0}))
        self.assertEqual({g["g_per_kwh"] for g in r["emissions"]["grids"]}, {100, 200})


class CommandTest(OptimizeCase):
    BASE = ["town0", "town1", "town2", "town3", "town4", "--mpg=30", "--price=3.5", "--no-stations"]

    def run_cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), \
                mock.patch("sys.stdin.isatty", return_value=False):
            code = cli.main([*args])
        return code, out.getvalue(), err.getvalue()

    def test_prints_a_command_that_gives_the_new_order(self):
        for seed in range(1, 9):
            self.world(5, seed)
            code, out, err = self.run_cli(*self.BASE, "--stop-time=30min", "--stop-time", "town2=2h", "--eia-key=SECRET", "--optimize-stops=cost", "--adjust=-8")
            self.assertEqual(code, 0, err)
            self.assertNotIn("SECRET", out.split("Stop order")[1])
            if "To use this order" in out:
                break
        command = shlex.split(out.split("To use this order:\n")[1].strip().splitlines()[0].split("drivewell ", 1)[1])
        self.assertIn("--adjust=-8.0", command)
        self.assertNotIn("--optimize-stops", command)
        self.assertIn("map servers" if "Not every" in out else "saves", out)
        code, again, err = self.run_cli(*command)
        self.assertEqual(code, 0, err)
        total = lambda text: next(l for l in text.splitlines() if l.startswith("Cost"))
        best = next(l for l in out.splitlines() if l.strip().startswith("best found")).split()[2]
        self.assertAlmostEqual(float(total(again).split()[1].strip("$")), float(best.strip("$")), delta=0.1)
        at = command.index("town2") + 1
        self.assertIn(f"{at}=120min", command)

    def test_json_holds_both(self):
        self.world(5, 1)
        code, out, _ = self.run_cli(*self.BASE, "--optimize-stops=driving-time", "--json")
        r = json.loads(out)
        self.assertEqual((code, r["stop_order"]["goal"], r["stop_order"]["orders"]), (0, "driving-time", 6))

    def test_times(self):
        for text, hours in (("45min", 0.75), ("2h", 2), ("1h30", 1.5), ("1:30", 1.5), ("90", 1.5), ("1.5 hours", 1.5), ("1h 15 min", 1.25)):
            self.assertAlmostEqual(cli._hours(text, "--x"), hours, msg=text)
        for bad in ("", "soon", "-5min", "999h"):
            with self.assertRaises(ValueError, msg=bad):
                cli._hours(bad, "--x")
        for bad in ("1=1h", "5=1h", "nowhere=1h", "town=1h"):
            self.world(5, 1)
            self.assertNotEqual(self.run_cli(*self.BASE, "--stop-time", bad)[0], 0, bad)


class OptimizeWebTest(OptimizeCase):
    def setUp(self):
        self.world(5, 2)
        self.server = web.make_server("127.0.0.1", 0)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    BODY = {"stops": [f"town{i}" for i in range(5)], "mpg": 30, "price": 3.5, "no_stations": True, "stop_time": ["2=1h"], "ferry_fare": "12"}

    def ask(self, body, path="/api/optimize"):
        req = urllib.request.Request(f"http://127.0.0.1:{self.server.server_port}{path}", data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.status, [json.loads(line) for line in r.read().splitlines()]
        except urllib.error.HTTPError as e:
            with e:
                return e.code, json.loads(e.read())

    def test_streams_progress_then_the_result(self):
        status, rows = self.ask({**self.BODY, "optimize_stops": "cost"})
        self.assertEqual(status, 200)
        self.assertGreater(len(rows), 3)
        self.assertTrue(all("progress" in r for r in rows[:-1]))
        self.assertEqual(rows[-1]["result"]["goal"], "cost")
        self.assertEqual(self.ask({**self.BODY, "optimize_stops": "beauty"})[1][-1].keys(), {"error", "kind"})
        unhashable = self.ask({**self.BODY, "optimize_stops": ["cost"]})[1][-1]
        self.assertEqual(unhashable["kind"], "input")
        with self.assertRaises(ValueError):
            optimize.optimize(api.request(self.BODY), ["cost"])  # type: ignore[arg-type]
        self.assertEqual(self.ask({**self.BODY, "stops": ["town0", "town1", "town2"]})[1][-1].keys(), {"error", "kind"})
        self.assertEqual(self.ask(self.BODY, "/api/estimate")[1][0]["reorder"], {"why": None})

    def test_one_at_a_time(self):
        with api.optimizing:
            self.assertEqual(self.ask(self.BODY)[0], 409)
        self.assertEqual(self.ask(self.BODY)[0], 200)

    def test_leaving_the_page_stops_the_search(self):
        calls = []

        def search(req, goal, progress):
            while len(calls) < 2000:
                calls.append(1)
                progress("working", len(calls))
                time.sleep(0.002)
            raise AssertionError("went on after the page had gone")
        with mock.patch.object(web.optimize, "optimize", search):
            data = json.dumps(self.BODY).encode()
            s = socket.create_connection(("127.0.0.1", self.server.server_port))
            s.sendall(b"POST /api/optimize HTTP/1.0\r\nHost: 127.0.0.1\r\nContent-Type: application/json\r\nContent-Length: %d\r\n\r\n" % len(data) + data)
            s.recv(200)
            s.close()
            for _ in range(200):
                if api.optimizing.acquire(timeout=0.05):
                    api.optimizing.release()
                    break
        self.assertLess(len(calls), 2000)

    @unittest.skipUnless(shutil.which("node"), "needs node")
    def test_page(self):
        here = Path(__file__).parent
        with tempfile.TemporaryDirectory() as tmp:
            for seed in range(1, 9):
                self.world(5, seed)
                first = api.estimate(self.BODY)
                order = self.ask({**self.BODY, "optimize_stops": "cost"})[1][-1]["result"]
                if order["better"]:
                    break
            files = [Path(tmp) / "estimate.json", Path(tmp) / "order.json"]
            for f, data in zip(files, (first, order)):
                f.write_text(json.dumps(data))
            done = subprocess.run(["node", here / "page_check.js", "--order", here.parent / "drivewell" / "static" / "index.html", *files], capture_output=True, text=True, timeout=60)
        self.assertEqual((done.returncode, done.stdout), (0, "order ok\n"), done.stderr)

    def test_optimize_notes_are_plain_for_web(self):
        fake_res = {
            "round_trip": False, "goal": "cost", "goal_text": "lowest cost", "better": False, "gain": 0.0,
            "yours": {"order": [0, 1, 2, 3, 4], "stops": self.BODY["stops"], "names": self.BODY["stops"],
                      "cost": 10.0, "co2_kg": 10.0, "co2": "10 kg", "driving_s": 3600, "total_s": 3600,
                      "distance": 100.0, "ferries": 0, "tolls": False, "weather": False, "stop_hours": {}},
            "best": {"order": [0, 1, 2, 3, 4], "stops": self.BODY["stops"], "names": self.BODY["stops"],
                     "cost": 10.0, "co2_kg": 10.0, "co2": "10 kg", "driving_s": 3600, "total_s": 3600,
                     "distance": 100.0, "ferries": 0, "tolls": False, "weather": False, "stop_hours": {}},
            "checked_all": True, "orders": 6, "legs_checked": 4, "requests": 5, "limit": 60,
            "fills_kept": [], "fills_dropped": 0, "currency": "USD", "distance_unit": "mi", "electric": False,
            "notes": ["give --price to override (--price-for DE=1.8)", "one order was left out: no automatic price for FR"],
        }
        with mock.patch.object(web.optimize, "optimize", return_value=fake_res):
            status, rows = self.ask({**self.BODY, "optimize_stops": "cost"})
        self.assertEqual(status, 200)
        notes = rows[-1]["result"]["notes"]
        self.assertFalse(any("--" in n for n in notes), notes)
        self.assertEqual(notes[0], "Give your own price to override")
        self.assertEqual(notes[1], "One order was left out: no automatic price for FR")


class PhysicsAndRefuelRegressionTest(OptimizeCase):
    def test_hybrid_downhill_never_regenerates_negative_fuel(self):
        from drivewell import model, resistance
        from drivewell.routing.base import Segment
        hybrid = replace(economy.manual(l100km=4.3), hybrid=True)
        ev = economy.manual(kwh100km=18.0)
        line, cum = [[0.0, 0.0], [0.27, 0.0]], [0.0, 30.0]
        heights = [(i * 0.25, 1800.0 - 15.0 * i) for i in range(121)]      # 30 km at -6%
        path = resistance.build_path(line, cum, 30.0, heights)
        flat = model.run([Segment(30.0, 80.0)], hybrid, Conditions(traffic="none", temp_model=False))
        down = model.run([Segment(30.0, 80.0)], hybrid, Conditions(traffic="none", temp_model=False, path=path))
        self.assertGreaterEqual(down.fuel, 0.0)
        self.assertTrue(all(l.fuel >= 0.0 for l in down.legs))
        self.assertAlmostEqual(down.fuel - sum(down.extra.values()), flat.fuel, places=5)
        ev_down = model.run([Segment(30.0, 80.0)], ev, Conditions(traffic="none", temp_model=False, path=path))
        self.assertLess(ev_down.fuel, 0.0)      # EVs can still recharge their battery downhill

    def test_refuel_suggest_min_buy_regen_reach_and_ev_wording(self):
        from drivewell import refuel
        # 1. Never skip a fill < min_buy if skipping it would breach reserve or run dry
        prof = refuel.Profile([0.0, 100.0, 200.0, 300.0], [0.0, 10.0, 20.0, 30.0])
        cands = [refuel.Candidate(100.0, "A", 2.0), refuel.Candidate(200.0, "B", 1.0)]
        # Start 19.5, reserve 10.0: at A level is 9.5 (wait -> start 20.5 -> at A level is 10.5, need to B is 10.0 -> must buy 9.5;
        # make need to B = 0.5 more than usable above reserve: start 29.5, reserve 10 -> at A level=19.5, need(100,200)=10 -> target=20, buy=0.5 < min_buy!)
        plan = refuel.suggest(prof, 40.0, 29.5, 10.0, cands, lambda km: f"{km:.0f} km", min_buy=1.0)
        self.assertEqual(plan.warnings, [])
        self.assertEqual(len(plan.fills), 2)
        self.assertAlmostEqual(plan.fills[0].bought, 0.5, places=6)
        self.assertGreaterEqual(plan.fills[1].before, 10.0 - 1e-6)

        # 2. Downhill regen clamped to tank capacity
        down_prof = refuel.Profile([0.0, 50.0, 100.0, 200.0], [0.0, -20.0, -10.0, 40.0])
        down_cands = [refuel.Candidate(50.0, "A", 2.0), refuel.Candidate(100.0, "B", 1.0)]
        down_plan = refuel.suggest(down_prof, 50.0, 45.0, 5.0, down_cands, lambda km: f"{km:.0f} km")
        self.assertLessEqual(down_plan.arrive, 50.0 + 1e-9)
        self.assertTrue(all(f.before <= 50.0 + 1e-9 and f.after <= 50.0 + 1e-9 for f in down_plan.fills))

        # 3. Reachability when level > fill_to (e.g. start at 90 kWh, fill_to=80, next station needs 75 kWh, reserve=10)
        p_ev = refuel.Profile([0.0, 10.0, 200.0, 300.0], [0.0, 1.0, 76.0, 120.0])
        c_ev = [refuel.Candidate(10.0, "Early", 0.6), refuel.Candidate(200.0, "Mid", 0.5)]
        ev_plan = refuel.suggest(p_ev, 100.0, 90.0, 10.0, c_ev, lambda km: f"{km:.0f} km", fill_to=80.0, electric=True)
        self.assertEqual(ev_plan.warnings, [])

        # 4. EV wording when no charger reachable from a mid-trip begin
        gap_plan = refuel.suggest(prof, 40.0, 12.0, 10.0, [], lambda km: f"{km:.0f} km", begin=50.0, electric=True)
        self.assertTrue(any("as far as the charge goes" in w and "charging station" in w for w in gap_plan.warnings))
        self.assertFalse(any("fuel" in w for w in gap_plan.warnings))

    def test_simulate_no_suggest_never_suppresses_runs_dry(self):
        from drivewell import refuel
        from drivewell.volume import Amount
        prof = refuel.Profile([0.0, 450.0, 600.0], [0.0, 45.0, 60.0])
        # Leg 1 (0->450): starts 50, uses 45 -> arrives at 5 (< reserve 10, NOT dry).
        # User adds 5 L -> level 10. Leg 2 (450->600): uses 15 -> runs dry at 550!
        plan = refuel.simulate(prof, 50.0, 50.0, 10.0, [(450.0, Amount(litres=5.0, text="5L"), "mid")],
                               lambda km: (1.0, {}), lambda km: f"{km:.0f} km")
        self.assertTrue(any("below your reserve" in w for w in plan.warnings), plan.warnings)
        self.assertTrue(any("runs dry" in w and "550 km" in w for w in plan.warnings), plan.warnings)
        # If user fills to full at 450, no false "runs dry" warning should appear
        ok = refuel.simulate(prof, 50.0, 50.0, 10.0, [(450.0, Amount(share=1.0, to_level=True, text="full"), "mid")],
                             lambda km: (1.0, {}), lambda km: f"{km:.0f} km")
        self.assertTrue(any("below your reserve" in w for w in ok.warnings))
        self.assertFalse(any("runs dry" in w for w in ok.warnings), ok.warnings)

    def test_multitimezone_traffic_uses_local_time(self):
        from datetime import timezone
        from drivewell import model, weather
        from drivewell.routing.base import Segment
        # Depart 09:00 UTC-5 (09:00 local, moderate traffic) -> segment at km 0 is in UTC-5,
        # segment at km 100 is in UTC-7 (07:00 local -> heavy rush hour!).
        depart = datetime(2026, 12, 14, 9, 0)      # Monday
        tz_east = timezone(timedelta(hours=-5))
        tz_west = timezone(timedelta(hours=-7))
        start_ts = depart.replace(tzinfo=tz_east).timestamp()
        p0 = weather.Place(0.0, 40.0, -80.0, {int(start_ts) + h * 3600: 20.0 for h in range(-2, 6)}, tz_east)
        p1 = weather.Place(100.0, 40.0, -105.0, {int(start_ts) + h * 3600: 20.0 for h in range(-2, 6)}, tz_west)
        w_multi = weather.Weather([p0, p1], start_ts, "forecast")
        w_same = weather.Weather([p0, replace(p1, tz=tz_east)], start_ts, "forecast")
        segs = [Segment(10.0, 50.0, 50.0, "primary", urban=True), Segment(90.0, 90.0, 90.0, "motorway"),
                Segment(10.0, 50.0, 50.0, "primary", urban=True)]
        econ = economy.manual(mpg=30)
        # At km=100 (after ~1.3h elapsed): in UTC-5 it's ~10:20 (light), in UTC-7 it's ~08:20 (heavy rush hour!)
        r_multi = model.run(segs, econ, Conditions(depart=depart, weather=w_multi))
        r_same = model.run(segs, econ, Conditions(depart=depart, weather=w_same))
        self.assertGreater(r_multi.legs[-1].fuel, r_same.legs[-1].fuel * 1.2)

    def test_phev_warmup_and_ferry_exclusion(self):
        from drivewell import model
        from drivewell.routing.base import Segment
        phev = replace(economy.manual(mpg=50), hybrid=True, plug=Economy("electric", 15.0, 18.0, 16.5, "electricity", tank=12.0))
        # 40 km electric + 5 km fuel on a cold day: warm-up must NOT be wiped out by the 40 km electric legs
        segs = [Segment(40.0, 50.0, 50.0, "primary"), Segment(5.0, 50.0, 50.0, "primary")]
        r = model.run_plug_in(segs, phev, Conditions(traffic="none", temp_c=-5.0, starts_km=(0.0,)), charge_kwh=6.5)
        self.assertGreater(r.warmup_fuel, 0.0)
        self.assertEqual(r.legs[0].fuel, 0.0)
        self.assertGreater(r.legs[-1].fuel, 0.0)
        # Ferry segment must NEVER receive warm-up fuel
        gas = economy.manual(mpg=30)
        ferry_segs = [Segment(10.0, 20.0, road_class="ferry", ferry=True), Segment(10.0, 50.0, 50.0, "primary")]
        rf = model.run(ferry_segs, gas, Conditions(traffic="none", temp_c=-5.0, starts_km=(0.0,)))
        self.assertEqual(rf.legs[0].fuel, 0.0)
        self.assertGreater(rf.warmup_fuel, 0.0)

    def test_factors_eu_electricity_zero_fuel_region_and_pluralization(self):
        with patch_web(FakeWeb()):
            # EU electricity price factor should be computed (not skipped)
            ev_de = trip.plan_trip(trip.TripRequest(distance_km=200.0, country="DE", economy=economy.manual(kwh100km=18),
                                                    price=0.55, explain=True, weather=False))
            price_row = next((r for r in ev_de["factors"]["rows"] if r["id"] == "price"), None)
            self.assertIsNotNone(price_row)
            self.assertIn("EU countries'", price_row["usual"])
            # 1 cold start pluralization: no "each"
            short = trip.plan_trip(trip.TripRequest(distance_km=10.0, country="US", region="MA", economy=economy.manual(mpg=30),
                                                    price=3.0, conditions=Conditions(temp_c=-5.0), cold_starts=1, explain=True, weather=False))
            warm_row = next(r for r in short["factors"]["rows"] if r["id"] == "warmup")
            self.assertNotIn("each", warm_row["value"])
            self.assertTrue(warm_row["value"].startswith("1 cold start, "))
        # Zero-fuel region (e.g. PHEV first leg on battery, second leg on fuel) must not abort price factor
        with patch_web(FakeWeb()):
            phev = replace(economy.manual(mpg=50), hybrid=True, plug=Economy("electric", 15.0, 18.0, 16.5, "electricity", tank=12.0))
            r_phev = trip.plan_trip(trip.TripRequest(stops=["Boston, MA", "New York, NY"], economy=phev, price=5.0,
                                                     charge_price=0.2, find_stations=False, explain=True, weather=False))
            self.assertIsNotNone(next((r for r in r_phev["factors"]["rows"] if r["id"] == "price"), None))

    def test_optimizer_edge_cases(self):
        # 1. step_cost guards negative charged on downhill EV legs
        self.world(4, 1)
        ev = economy.manual(kwh100km=18)
        s = self.searcher(self.request(4, ev, charge_price=0.5), "total-time")
        adds, off, drawn = s.step_cost(optimize.Parts(hours=0.5, energy=-5.0, money=-1.0, co2=-0.5, premium=0.3), used=s.usable + 10.0, crossings=0)
        self.assertGreaterEqual(off, 0.0)
        self.assertAlmostEqual(adds, 0.5)

        # 2. least() preserves lower-bound invariant for negative values
        with mock.patch.object(s, "parts", return_value=optimize.Parts(hours=0.5, energy=-5.0, money=-2.0, co2=-1.0, premium=0.3)):
            s.goal = "cost"
            lb = s.least(0, 1)
            self.assertLessEqual(lb, -2.0)

        # 3. PHEV with start_charge=0 in a country without automatic electricity prices (JP) doesn't crash
        jp = {f"town{i}": {"lat": f"{35.6 + i * 0.1:.4f}", "lon": f"{139.6 + i * 0.1:.4f}",
                           "display_name": f"Town{i}, Japan", "address": {"country": "Japan", "country_code": "jp"}} for i in range(4)}
        with mock.patch.dict(PLACES, jp), patch_web(MapWeb(jp, 1)):
            phev = replace(economy.manual(mpg=50), hybrid=True, plug=Economy("electric", 15.0, 18.0, 16.5, "electricity", tank=12.0))
            req = trip.TripRequest(stops=[f"town{i}" for i in range(4)], economy=phev, price=170.0, start_charge=0.0, find_stations=False)
            r = optimize.optimize(req, "cost")
            self.assertIn("best", r)

        # 4. Empty search does not falsely set checked_all = True
        self.world(4, 1)
        s2 = optimize._Search(self.request(4), "cost", lambda *a: None, http.Budget(10 ** 6))
        with mock.patch.object(s2, "search", return_value=[]):
            res = s2.result()
        self.assertFalse(res["checked_all"])

        # 5. Fixed tolls do not dilute percentage gain
        for seed in range(1, 9):
            self.world(5, seed)
            no_toll = optimize.optimize(self.request(5), "cost")
            if no_toll["better"]:
                self.world(5, seed)
                with_toll = optimize.optimize(self.request(5, tolls=500.0), "cost")
                self.assertTrue(with_toll["better"])
                self.assertAlmostEqual(with_toll["gain"], no_toll["gain"], places=3)
                break

        # 6. fills_on preserves start and origin fills
        self.world(4, 1)
        req_f = self.request(4, fills=[("start", None), ("origin", None), ("stop 2", None), ("100km", None)])
        s3 = self.searcher(req_f, "cost")
        self.assertEqual(s3.fills_on(s3.mine), [0, 1])

    def test_optimizer_notes_hide_raw_errors_and_cli_flags(self):
        # 1. Weather FetchError and hills FetchError produce plain notes without raw exception internals
        self.world(4, 1)
        with mock.patch.object(optimize.weather, "look_up", side_effect=http.FetchError("api.open-meteo.com answered HTTP 500")), \
                mock.patch.object(optimize.valhalla, "heights", side_effect=http.FetchError("valhalla1.openstreetmap.de answered HTTP 503")):
            r = optimize.optimize(self.request(4, weather=True, hills=True), "cost")
        self.assertTrue(any("the weather service didn't answer" in n for n in r["notes"]), r["notes"])
        self.assertTrue(any("the route service didn't answer" in n for n in r["notes"]), r["notes"])
        self.assertFalse(any("HTTP 500" in n or "HTTP 503" in n or "open-meteo" in n or "valhalla1" in n for n in r["notes"]), r["notes"])

        # 2. Mid-search learn() FetchError produces a clean note
        self.world(5, 2)
        s = self.searcher(self.request(5), "cost")
        with mock.patch.object(s, "prepare"), mock.patch.object(s, "learn", side_effect=http.FetchError("valhalla1.openstreetmap.de timed out after 20s")):
            r2 = s.result()
        self.assertTrue(any("one route service didn't answer" in n for n in r2["notes"]), r2["notes"])
        self.assertFalse(any("valhalla1" in n or "timed out" in n for n in r2["notes"]), r2["notes"])

        # 3. NeedsPrice on an alternate order never leaks --price / --price-for
        self.world(4, 1)
        s3 = self.searcher(self.request(4), "cost")
        real_measure = s3.measure
        alt_err = trip.NeedsPrice(
            "no automatic regular gasoline price for JP; give --price (per litre) or --price-for 'JP=1.50 JPY/L'",
            "There's no automatic price for petrol in JP. Enter yours.",
            [{"country": "JP", "region": None, "unit": "L", "currency": "JPY", "fuel": "gasoline"}],
        )
        alt_retry = trip.NeedsPrice(
            "no automatic regular gasoline price for DE (the price source failed: api.eia.gov HTTP 500); give --price",
            "The price source isn't answering.",
            [{"country": "DE", "region": None, "unit": "L", "currency": "EUR", "fuel": "gasoline"}],
            retry=True,
        )
        alt = next(o for o in itertools.permutations(s3.mine) if o != s3.mine)
        with mock.patch.object(s3, "measure", side_effect=lambda o: real_measure(o) if o == s3.mine else (_ for _ in ()).throw(alt_err)):
            s3.measure_all([s3.mine, alt])
        self.assertIn("one order was left out: no automatic price for JP", s3.notes)
        self.assertFalse(any("--price" in n for n in s3.notes), s3.notes)
        s3.notes.clear()
        with mock.patch.object(s3, "measure", side_effect=lambda o: real_measure(o) if o == s3.mine else (_ for _ in ()).throw(alt_retry)):
            s3.measure_all([s3.mine, alt])
        self.assertIn("one order was left out: a price source didn't answer for DE", s3.notes)
        self.assertFalse(any("--price" in n or "HTTP 500" in n for n in s3.notes), s3.notes)

    def test_factors_price_labels_phev_car_warmup_and_co2e(self):
        from drivewell.routing.base import Route, Segment
        with patch_web(FakeWeb()):
            # 1. UK and UK->France price labels never say "national"
            uk_only = trip.plan_trip(trip.TripRequest(distance_km=200.0, country="GB", economy=economy.manual(l100km=6),
                                                      price=2.5, explain=True, weather=False))
            p_uk = next(r for r in uk_only["factors"]["rows"] if r["id"] == "price")
            self.assertIn("the UK average", p_uk["usual"])
            self.assertNotIn("national", p_uk["usual"])

            segs_gb_fr = [Segment(100.0, 90.0, 90.0, "motorway", country="GB"),
                          Segment(100.0, 110.0, 110.0, "motorway", country="FR")]
            rt = Route(200_000, 7200, [(200_000, 7200)], segs_gb_fr, [[0.0, 51.5], [2.3, 48.8]], "valhalla", detailed=True)
            p_gb = trip.geo.Place("London", "London", "London", 51.5, 0.0, country_code="GB")
            p_fr = trip.geo.Place("Paris", "Paris", "Paris", 48.8, 2.3, country_code="FR")
            gb_fr = trip.plan_trip(trip.TripRequest(stops=["London", "Paris"], economy=economy.manual(l100km=6),
                                                    price=2.5, find_stations=False, explain=True, weather=False, hills=False),
                                   places=[p_gb, p_fr], route=rt)
            p_multi = next(r for r in gb_fr["factors"]["rows"] if r["id"] == "price")
            self.assertIn("the UK and EU countries' average", p_multi["usual"])
            self.assertNotIn("national", p_multi["usual"])

            # 2. 100%-battery PHEV in _car shows electric rating and "the whole trip is driven on the battery"
            phev = replace(economy.manual(mpg=50), hybrid=True, plug=Economy("electric", 15.0, 18.0, 16.5, "electricity", tank=12.0))
            short_phev = trip.plan_trip(trip.TripRequest(distance_km=20.0, country="US", region="MA", economy=phev,
                                                         price=3.5, charge_price=0.2, explain=True, weather=False))
            car_row = next(r for r in short_phev["factors"]["rows"] if r["id"] == "car")
            self.assertIn("kWh/100 km rated", car_row["value"])
            self.assertEqual(car_row["detail"], "the whole trip is driven on the battery")

            # 3. _warmup on mixed PHEV divides by fuel-burning distance (not total trip km)
            # 12 kWh at 16.5 kWh/100km covers ~72.7 km electric, leaving ~27.3 km on fuel (100 km total)
            mixed_phev = trip.plan_trip(trip.TripRequest(distance_km=100.0, country="DE", economy=phev,
                                                         price=1.8, charge_price=0.3, conditions=Conditions(temp_c=-5.0),
                                                         cold_starts=1, explain=True, weather=False))
            warm_row = next(r for r in mixed_phev["factors"]["rows"] if r["id"] == "warmup")
            # Fuel distance is ~27-40 km (less than 100 km total; cold battery ~85% -> ~62 km electric, ~38 km fuel)
            self.assertNotIn("100 km", warm_row["value"])
            self.assertRegex(warm_row["value"], r"^1 cold start, \d+ km$")
            shown_km = int(warm_row["value"].split(", ")[1].split()[0])
            self.assertLess(shown_km, 70)

            # 4. _grid uses ASCII "g CO2e per kWh"
            ev_de = trip.plan_trip(trip.TripRequest(distance_km=200.0, country="DE", economy=economy.manual(kwh100km=18),
                                                    price=0.35, explain=True, weather=False))
            grid_row = next(r for r in ev_de["factors"]["rows"] if r["id"] == "grid")
            self.assertIn("g CO2e per kWh", grid_row["value"])
            self.assertNotIn("CO₂e", grid_row["value"])


if __name__ == "__main__":
    unittest.main()
