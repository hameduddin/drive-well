"""Long trips on slow servers: progress, cancelling, time limits, and keeping what was already looked up."""
import contextlib
import email.message
import http.client as http_client
import io
import json
import os
import random
import socket
import subprocess
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from datetime import date
from pathlib import Path
from unittest import mock

from tests.fakes import FakeWeb, make_xlsx, patch_web
from drivewell import api, cache, charging, cli, economy, geo, http, optimize, prices, progress, refuel, stations, trip, vehicles, volume, weather, web, xlsx, yamlite
from drivewell.routing import polyline, valhalla

STOPS = ["Chicago, IL", "Denver, CO"]      # 1,570 km: nine pieces of road


class SlowWeb(FakeWeb):
    """Requests of one kind time out, by their number."""
    def __init__(self, kind: str, slow, error=http.TimedOut, **kw):
        super().__init__(**kw)
        self.kind, self.slow, self.error, self.asked = kind, slow, error, 0

    def post_json(self, url, payload, **kw):
        if url.endswith(self.kind):
            self.asked += 1
            if self.slow(self.asked):
                if self.kind == "/trace_attributes":      # the fake reads the road in order
                    self._traced = getattr(self, "_traced", 0) + len(valhalla.polyline.decode(payload["encoded_polyline"])) - 1
                raise self.error("the server did not answer within 25 s")
        return super().post_json(url, payload, **kw)


class SlowServerTest(unittest.TestCase):
    def ask(self, stops=STOPS, **kw):
        return trip.plan_trip(trip.TripRequest(stops=stops, economy=economy.manual(mpg=30), price=3.0, find_stations=False, hills=False, **kw))

    def test_one_timeout_keeps_the_other_road_details(self):
        with patch_web(FakeWeb()):
            whole = self.ask()
        fake = SlowWeb("/trace_attributes", lambda n: n == 4)
        with patch_web(fake):
            part = self.ask()
        self.assertEqual((part["router"], part["distance"]), ("valhalla", whole["distance"]))
        self.assertTrue(any("1 of the" in n and "average speed" in n for n in part["notes"]), part["notes"])
        self.assertIn(("US", "NE"), [(g["country"], g["region"]) for g in part["regions"]])
        self.assertAlmostEqual(part["energy"]["amount"], whole["energy"]["amount"], delta=whole["energy"]["amount"] * 0.1)

    def test_gives_up_after_two_timeouts_and_fills_in_later(self):
        fake = SlowWeb("/trace_attributes", lambda n: 4 <= n <= 5)
        with patch_web(fake):
            first = self.ask()
            self.assertEqual(fake.asked, 5)
            self.assertTrue(any("average speed" in n for n in first["notes"]))
            self.ask()
            self.assertEqual(fake.asked, 5)      # not asked again right away, as each would mean another wait
            valhalla._slow_until.clear()
            self.ask()
            self.assertGreater(fake.asked, 5)      # only the missing ones
            total = int(next(n for n in first["notes"] if "average speed" in n).split("of the ")[1].split()[0])
            self.assertEqual(fake.asked, 5 + total - 3)

    def test_time_limit_for_a_server_that_answers_but_slowly(self):
        clock = [0.0]
        fake = FakeWeb()
        real = fake.post_json

        def slow(url, payload, timeout=None, **kw):
            clock[0] += 24
            return real(url, payload, **kw)
        fake.post_json = slow
        with patch_web(fake), mock.patch.object(valhalla.time, "monotonic", lambda: clock[0]):
            r = self.ask()
        self.assertLess(clock[0], 130)
        self.assertTrue(any("average speed" in n for n in r["notes"]))

    def test_a_refused_piece_does_not_stop_the_rest(self):
        def refused(text):
            e = http.FetchError("answered HTTP 400: no match")
            e.__cause__ = type("Refused", (Exception,), {"code": 400})()
            return e
        fake = SlowWeb("/trace_attributes", lambda n: n in (2, 3, 5), refused)
        with patch_web(fake):
            r = self.ask()
        self.assertTrue(any("for 3 of the" in n for n in r["notes"]), r["notes"])

    def test_a_route_that_times_out_once_is_asked_again(self):
        fake = SlowWeb("/route", lambda n: n == 1)
        with patch_web(fake):
            self.assertEqual(self.ask()["router"], "valhalla")
        self.assertEqual(fake.asked, 2)

    def test_routes_too_long_for_the_public_server_are_not_asked_for(self):
        spot = lambda lat, lon: geo.Place(query="x", name="x", address="x", lat=lat, lon=lon)
        places = [spot(49.26, -123.11), spot(51.05, -114.06), spot(39.74, -104.98), spot(46.87, -113.99), spot(47.66, -117.42), spot(43.62, -116.2), spot(49.26, -123.11)]
        parts = valhalla._parts(places)
        self.assertEqual([p for part in parts for p in part[1:]], places[1:])
        for a, b in zip(parts, parts[1:]):
            self.assertIs(a[-1], b[0])
        for part in parts:
            km = sum(valhalla.haversine_km(a.lat, a.lon, b.lat, b.lon) for a, b in zip(part, part[1:]))
            self.assertTrue(km <= valhalla.STRAIGHT_KM or len(part) == 2, km)
        self.assertLess(len(parts), len(places) - 1)
        self.assertEqual(valhalla._parts(places[:2]), [places[:2]])

    def test_stop_ordering_ends_cleanly_on_a_slow_server(self):
        fake = SlowWeb("/trace_attributes", lambda n: True)
        with patch_web(fake), self.assertRaises(http.FetchError):
            optimize.optimize(trip.TripRequest(stops=["Boston, MA", "Hartford, CT", "New York, NY", "Boston, MA"], economy=economy.manual(mpg=30), price=3.0), "cost")


class LongLegTest(unittest.TestCase):
    """One drive between two stops that the public server refuses even on its own (over 1,500 km in a straight line)."""
    SPOTS = {"Denver": (39.7392, -104.9849), "Portland": (45.5202, -122.6742), "Boise": (43.615, -116.2023), "Miami": (25.7617, -80.1918), "Anchorage": (61.2176, -149.8997)}

    def setUp(self):
        self.enterContext(patch_web(FakeWeb()))
        self.asked, self.osrm_down = [], False
        self.enterContext(mock.patch("drivewell.http.post_json", self.post))
        self.enterContext(mock.patch("drivewell.http.get_json", self.get))

    def places(self, *names):
        return [geo.Place(query=n, name=n, address=n, lat=self.SPOTS[n][0], lon=self.SPOTS[n][1]) for n in names]

    @staticmethod
    def road(a, b, n=200):
        return [[a["lon"] + (b["lon"] - a["lon"]) * i / n, a["lat"] + (b["lat"] - a["lat"]) * i / n] for i in range(n + 1)]

    def post(self, url, payload, **kw):
        km = lambda points: sum(valhalla.haversine_km(p[1], p[0], q[1], q[0]) for p, q in zip(points, points[1:]))
        if url.endswith("/trace_attributes"):
            return {"edges": [{"length": km(valhalla.polyline.decode(payload["encoded_polyline"])), "speed": 100, "road_class": "motorway", "use": "road", "end_node": {"admin_index": 0}}],
                    "admins": [{"country_code": "US", "state_code": "ID"}]}
        spots = payload["locations"]
        self.asked.append(spots)
        if km([[s["lon"], s["lat"]] for s in spots]) > 1500:
            raise http.FetchError("answered HTTP 400: Path distance exceeds the max distance limit: 1500000 meters")
        legs = [{"shape": valhalla.polyline.encode(self.road(a, b)), "summary": {"length": km(self.road(a, b)), "time": km(self.road(a, b)) * 36, "has_toll": i == 0}}
                for i, (a, b) in enumerate(zip(spots, spots[1:]))]
        return {"trip": {"status": 0, "legs": legs, "summary": {"length": sum(x["summary"]["length"] for x in legs), "time": sum(x["summary"]["time"] for x in legs)}}}

    def get(self, url, params=None, **kw):
        if self.osrm_down:
            raise http.FetchError("could not reach the other router")
        a, b = ({"lon": float(x), "lat": float(y)} for x, y in (p.split(",") for p in url.rsplit("/", 1)[1].split(";")))
        return {"code": "Ok", "routes": [{"geometry": {"coordinates": self.road(a, b)}}]}

    def test_is_split_and_joined_again(self):
        for names in (("Denver", "Portland"), ("Boise", "Denver", "Portland", "Boise"), ("Miami", "Anchorage"), ("Boise", "Miami", "Anchorage", "Denver")):
            self.asked.clear()
            places = self.places(*names)
            r = valhalla.route(places, with_geometry=True)
            self.assertEqual((len(r.legs), len(r.leg_shapes), len(r.tolls), r.detailed), (len(places) - 1,) * 3 + (True,))
            for i, (a, b) in enumerate(zip(places, places[1:])):
                self.assertAlmostEqual(r.leg_shapes[i][0][1], a.lat, places=5)
                self.assertAlmostEqual(r.leg_shapes[i][-1][1], b.lat, places=5)
                direct = valhalla.cumulative_km(self.road(vars(a), vars(b)))[-1]
                self.assertAlmostEqual(r.legs[i][0] / 1000, direct, delta=direct * 0.001)
                self.assertAlmostEqual(sum(s.length_km for s in r.segments if s.leg == i), direct, delta=direct * 0.001)
            self.assertAlmostEqual(r.distance_m, sum(d for d, _ in r.legs), places=3)
            self.assertFalse([n for n in r.notes if "average" in n])

    def test_the_join_is_on_the_right_side_of_the_road(self):
        valhalla.route(self.places("Denver", "Portland"))
        join = self.asked[0][-1]
        self.assertEqual((join, join["heading_tolerance"]), (self.asked[1][0], 45))
        self.assertTrue(280 < join["heading"] < 330, join)      # north-west
        self.assertNotIn("heading", self.asked[0][0])

    def test_short_drives_need_no_join(self):
        with mock.patch.object(valhalla.osrm, "line", side_effect=AssertionError):
            valhalla.route(self.places("Denver", "Boise", "Portland"))

    def test_your_own_server_is_asked_for_the_whole_drive_first(self):
        with mock.patch.dict("os.environ", {"DRIVEWELL_VALHALLA_URL": "http://localhost:8002"}):
            r = valhalla.route(self.places("Denver", "Portland"))
        self.assertEqual((len(self.asked[0]), self.asked[0][1]["lat"], len(r.legs)), (2, 45.5202, 1))
        self.assertEqual(len(self.asked), 3)

    def test_without_the_other_router_it_says_so(self):
        self.osrm_down = True
        with self.assertRaisesRegex(http.FetchError, "other router"):
            valhalla.route(self.places("Denver", "Portland"))


class ReachTest(unittest.TestCase):
    def test_same_stations_as_checking_each_one(self):
        rnd = random.Random(4)
        for _ in range(60):
            km, fuel = [0.0], [0.0]
            for _ in range(80):
                km.append(km[-1] + rnd.uniform(0.0, 9))
                fuel.append(fuel[-1] + rnd.uniform(-0.4, 1.0))      # electric cars gain some going downhill
            prof = refuel.Profile(km, fuel)
            cands = sorted((refuel.Candidate(rnd.uniform(0, km[-1]), "x", 1.0) for _ in range(40)), key=lambda c: c.km)
            for pos in (0.0, cands[5].km, rnd.uniform(0, km[-1])):
                amount = rnd.uniform(0, 15)
                self.assertEqual(prof.within(pos, amount, cands, [c.km for c in cands]),
                                 [c for c in cands if c.km > pos and prof.need(pos, c.km) <= amount])


class ProgressTest(unittest.TestCase):
    BODY = {"stops": STOPS, "mpg": 30, "price": 3.0, "no_stations": True}

    def serve(self, fake):
        self.enterContext(patch_web(fake))
        server = web.make_server("127.0.0.1", 0)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server.server_port

    def rows(self, port, body):
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/estimate",
            data=json.dumps(body).encode(),
            headers={"Accept": "application/x-ndjson", "Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=60) as r:
            return [json.loads(line) for line in r.read().splitlines()]

    def test_the_page_hears_each_step(self):
        port = self.serve(FakeWeb())
        rows = self.rows(port, self.BODY)
        said = [r["progress"] for r in rows[:-1]]
        for text in ("Finding the places, 2 of 2", "Finding the route", "Reading the roads' details, 1 of", "Looking up the hills", "Looking up prices"):
            self.assertTrue(any(s.startswith(text) for s in said), (text, said))
        self.assertEqual(rows[-1]["result"]["reorder"], None)
        self.assertEqual(self.rows(port, {"distance": "100km", "country": "JP", "l100km": 6})[-1]["needs_price"], True)

    def test_cancelling_stops_the_look_ups(self):
        fake = FakeWeb()
        real, traced = fake.post_json, []

        def slowly(url, payload, **kw):
            if url.endswith("/trace_attributes"):
                traced.append(1)
                time.sleep(0.1)
            return real(url, payload, **kw)
        fake.post_json = slowly
        port = self.serve(fake)
        data = json.dumps(self.BODY).encode()
        s = socket.create_connection(("127.0.0.1", port))
        s.sendall(
            b"POST /api/estimate HTTP/1.0\r\nHost: 127.0.0.1\r\nContent-Type: application/json\r\n"
            b"Accept: application/x-ndjson\r\nContent-Length: %d\r\n\r\n" % len(data) + data
        )
        while not traced:
            time.sleep(0.01)
        s.close()
        time.sleep(1.5)
        self.assertLess(len(traced), 6)

    def test_the_terminal_shows_progress_but_pipes_stay_clean(self):
        for tty in (True, False):
            out, err = io.StringIO(), io.StringIO()
            err.isatty = lambda: tty
            with patch_web(FakeWeb()), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                self.assertEqual(cli.main([*STOPS, "--mpg=30", "--price=3", "--no-stations"]), 0)
            self.assertEqual("Reading the roads' details" in err.getvalue(), tty)
            self.assertNotIn("Reading the roads", out.getvalue())

    def test_listening_ends_with_the_block(self):
        said = []
        with progress.reporting(said.append):
            progress.step("one")
        progress.step("two")
        self.assertEqual(said, ["one"])


class WebSecurityTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch_web(FakeWeb()))
        self.server = web.make_server("127.0.0.1", 0)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.port = self.server.server_port

    def raw(self, payload: bytes) -> tuple[int, dict]:
        with socket.create_connection(("127.0.0.1", self.port), timeout=5) as s:
            s.sendall(payload)
            chunks = []
            while part := s.recv(4096):
                chunks.append(part)
        head, _, body = b"".join(chunks).partition(b"\r\n\r\n")
        status = int(head.splitlines()[0].split()[1])
        return status, json.loads(body) if body.startswith(b"{") else {}

    def post(self, path: str, body: dict, headers: dict | None = None) -> tuple[int, dict]:
        conn = http_client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        self.addCleanup(conn.close)
        hdrs = {"Content-Type": "application/json", **(headers or {})}
        conn.request("POST", path, json.dumps(body).encode(), hdrs)
        resp = conn.getresponse()
        return resp.status, json.loads(resp.read())

    def test_host_and_origin_validation(self):
        # DNS rebinding Host rejected on GET and POST
        self.assertEqual(self.raw(b"GET /api/years HTTP/1.1\r\nHost: evil.example\r\nConnection: close\r\n\r\n")[0], 403)
        self.assertEqual(self.raw(b"GET /api/years HTTP/1.0\r\n\r\n")[0], 403)
        self.assertEqual(self.raw(b"POST /api/export HTTP/1.1\r\nHost: evil.example\r\nContent-Type: application/json\r\nContent-Length: 2\r\n\r\n{}")[0], 403)
        # Valid localhost / IPv6 hosts allowed
        for host in (f"127.0.0.1:{self.port}", "localhost", f"localhost:{self.port}", f"[::1]:{self.port}"):
            status, _ = self.raw(f"GET /api/years HTTP/1.1\r\nHost: {host}\r\nConnection: close\r\n\r\n".encode())
            self.assertEqual(status, 200, host)
        # Bad Origin (including wrong port) rejected, valid same-port Origin allowed
        for bad in ("https://evil.example", "http://evil.example", "null", "http://localhost@evil.example",
                    f"http://localhost:{self.port}/path", "http://localhost", f"http://localhost:{self.port + 1}"):
            status, _ = self.raw(f"GET /api/years HTTP/1.1\r\nHost: 127.0.0.1\r\nOrigin: {bad}\r\nConnection: close\r\n\r\n".encode())
            self.assertEqual(status, 403, bad)
        for good in (f"http://127.0.0.1:{self.port}", f"http://localhost:{self.port}", f"http://[::1]:{self.port}"):
            status, _ = self.raw(f"GET /api/years HTTP/1.1\r\nHost: 127.0.0.1\r\nOrigin: {good}\r\nConnection: close\r\n\r\n".encode())
            self.assertEqual(status, 200, good)

    def test_content_type_and_content_length(self):
        # Missing or non-JSON Content-Type rejected (blocks CORS-simple CSRF)
        self.assertEqual(self.raw(b"POST /api/export HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Type: text/plain\r\nContent-Length: 2\r\n\r\n{}")[0], 415)
        self.assertEqual(self.raw(b"POST /api/export HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Length: 2\r\n\r\n{}")[0], 415)
        # Case-insensitive JSON with charset accepted
        status, got = self.post("/api/export", {"trip": {"stops": ["A", "B"]}, "format": "toml"},
                                {"Content-Type": "Application/JSON; charset=utf-8"})
        self.assertEqual(status, 200, got)
        # Negative, non-numeric, duplicate, and oversized Content-Length rejected cleanly
        self.assertEqual(self.raw(b"POST /api/export HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Type: application/json\r\nContent-Length: -1\r\n\r\n")[0], 400)
        self.assertEqual(self.raw(b"POST /api/export HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Type: application/json\r\nContent-Length: nope\r\n\r\n")[0], 400)
        self.assertEqual(self.raw(b"POST /api/export HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Type: application/json\r\nContent-Length: 2\r\nContent-Length: 2\r\n\r\n{}")[0], 400)
        self.assertEqual(self.raw(f"POST /api/export HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Type: application/json\r\nContent-Length: {web.MAX_BODY + 1}\r\n\r\n".encode())[0], 413)

    def test_export_type_validation(self):
        for bad in ({"trip": "not-dict", "format": "toml"}, {"trip": {}, "format": 123},
                    {"trip": {}, "format": "toml", "names": "bad"}, {"trip": {}, "format": "toml", "cars": ["bad"]}):
            status, got = self.post("/api/export", bad)
            self.assertEqual(status, 400, (bad, got))

    def test_optimize_lock_non_blocking_acquire_and_release(self):
        lock = threading.RLock()
        with mock.patch.object(api, "optimizing", lock):
            # Another thread holds the lock -> immediate 409 without TOCTOU race
            held, release = threading.Event(), threading.Event()
            def holder():
                with lock:
                    held.set()
                    release.wait(5)
            t = threading.Thread(target=holder, daemon=True)
            t.start()
            held.wait(5)
            try:
                status, _ = self.post("/api/optimize", {"stops": ["Boston, MA", "New York, NY"], "mpg": 30})
                self.assertEqual(status, 409)
            finally:
                release.set()
                t.join(5)
            # After release, another call acquires and releases cleanly even on error
            conn = http_client.HTTPConnection("127.0.0.1", self.port, timeout=10)
            self.addCleanup(conn.close)
            conn.request("POST", "/api/optimize", json.dumps({"stops": ["Boston, MA", "New York, NY"], "mpg": 30}).encode(),
                         {"Content-Type": "application/json"})
            resp = conn.getresponse()
            resp.read()
            self.assertEqual(resp.status, 200)
            self.assertTrue(lock.acquire(blocking=False))
            lock.release()


class CacheHardeningTest(unittest.TestCase):
    def test_atomic_concurrent_writes_and_bounded_lru(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"DRIVEWELL_CACHE_DIR": tmp}):
            cache.clear_memory()
            errors = []
            def writer(i):
                try:
                    for j in range(15):
                        cache.write("shared", {"thread": i, "seq": j})
                except Exception as e:
                    errors.append(e)
            threads = [threading.Thread(target=writer, args=(i,)) for i in range(6)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            self.assertEqual(errors, [])
            self.assertEqual(list(Path(tmp).glob("*.tmp")), [])
            saved = json.loads((Path(tmp) / "shared.json").read_text())
            self.assertIn("data", saved)

            # Bounded LRU
            cache.clear_memory()
            with mock.patch.object(cache, "MAX_MEMORY", 4):
                for i in range(5):
                    cache.write(f"k{i}", i)
                self.assertEqual(len(cache._memory), 4)
                self.assertNotIn("k0", cache._memory)
                cache.read("k1")      # touch k1 so k2 is evicted next
                cache.write("k5", 5)
                self.assertIn("k1", cache._memory)
                self.assertNotIn("k2", cache._memory)

    def test_single_flight_and_nested_cached_no_deadlock(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"DRIVEWELL_CACHE_DIR": tmp}):
            cache.clear_memory()
            calls = []
            def fetch():
                calls.append(1)
                time.sleep(0.08)
                inner = cache.cached("inner-key", 60, lambda: "nested-ok")
                return f"outer-{inner}"
            results = []
            threads = [threading.Thread(target=lambda: results.append(cache.cached("outer-key", 60, fetch))) for _ in range(5)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(5)
            self.assertEqual(len(calls), 1)
            self.assertEqual(results, ["outer-nested-ok"] * 5)

    def test_periodic_prune_for_place_and_stations(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"DRIVEWELL_CACHE_DIR": tmp}):
            cache.clear_memory()
            cache._pruned_at.clear()
            old_place = Path(tmp) / "place-old.json"
            old_place.write_text(json.dumps({"saved_at": 1.0, "data": {}}))
            os.utime(old_place, (1.0, 1.0))
            cache.cached("place-new", 60, lambda: {"ok": 1})
            self.assertFalse(old_place.exists())


class HttpHardeningTest(unittest.TestCase):
    def test_normalized_host_headers_rate_limit_and_429(self):
        sent, errors = [], []
        def refuse(req, timeout):
            sent.append((req.full_url, dict(req.header_items())))
            err = urllib.error.HTTPError(req.full_url, 429, "Too Many", email.message.Message(), io.BytesIO(b"{}"))
            errors.append(err)
            raise err
        self.addCleanup(lambda: [e.close() for e in errors])
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"DRIVEWELL_CACHE_DIR": tmp}), \
                mock.patch.object(http, "SHARED_INTERVAL_S", 0.01), mock.patch.object(http, "RETRY_PAUSE_S", 0), \
                mock.patch("urllib.request.urlopen", refuse), http.shared_budget(5) as budget:
            with self.assertRaises(http.FetchError):
                http.get_json("https://VALHALLA1.OPENSTREETMAP.DE:443/route")
        self.assertEqual(len(sent), 1)      # 429 on shared host is never retried
        self.assertEqual(budget.used, 1)
        self.assertEqual({k.lower(): v for k, v in sent[0][1].items()}.get("x-client-id"), "drivewell")

    def test_redirect_handler_applies_rate_limit_and_budget(self):
        handler = http._RateLimitedRedirectHandler()
        orig = urllib.request.Request("https://example.test/start", headers=http._headers("https://valhalla1.openstreetmap.de/x"))
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"DRIVEWELL_CACHE_DIR": tmp}), \
                mock.patch.object(http, "SHARED_INTERVAL_S", 0.01), http.shared_budget(1) as budget:
            redirected = handler.redirect_request(orig, None, 302, "Found", email.message.Message(), "https://NOMINATIM.OPENSTREETMAP.ORG:443/search")
            self.assertEqual(budget.used, 1)
            self.assertFalse(redirected.has_header("X-client-id"))
            with self.assertRaises(http.BudgetSpent):
                handler.redirect_request(orig, None, 302, "Found", email.message.Message(), "https://router.project-osrm.org/route")

    def test_error_detail_scrubs_secrets(self):
        body = json.dumps({"error": {"message": "Bad api_key=SECRET_EIA and SECRET_NG and param_key"}}).encode()
        err = urllib.error.HTTPError("https://api.eia.gov/v2/?api_key=param_key", 403, "Forbidden", email.message.Message(), io.BytesIO(body))
        self.addCleanup(err.close)
        with mock.patch.dict(os.environ, {"EIA_API_KEY": "SECRET_EIA", "NEXTGIS_OVERPASS_KEY": "SECRET_NG"}):
            detail = http._error_detail(err, err.url)
        for secret in ("SECRET_EIA", "SECRET_NG", "param_key"):
            self.assertNotIn(secret, detail)
        self.assertIn("<key>", detail)

    def test_open_respects_deadline(self):
        calls = []
        now = [100.0]
        def fail(req, timeout):
            calls.append(timeout)
            now[0] += 6.0
            raise http_client.RemoteDisconnected("gone")
        req = urllib.request.Request("https://example.test/x")
        with mock.patch("urllib.request.urlopen", fail), mock.patch.object(http.time, "monotonic", lambda: now[0]), \
                mock.patch.object(http.time, "sleep", lambda s: now.__setitem__(0, now[0] + s)):
            with self.assertRaises(http.TimedOut):
                http._open(req, timeout=20.0, retries=3, deadline=105.0)
        self.assertEqual(len(calls), 1)
        self.assertAlmostEqual(calls[0], 5.0)


class ConfigAndStationsHardeningTest(unittest.TestCase):
    def test_transient_keychain_failure_is_not_permanently_cached(self):
        prices._eia_key_cache.clear()
        stations._nextgis_key.clear()
        self.addCleanup(prices._eia_key_cache.clear)
        self.addCleanup(stations._nextgis_key.clear)
        seq = iter([subprocess.TimeoutExpired("security", 1), subprocess.CompletedProcess([], 0, "LIVE_KEY\n", "")])
        def fake_run(*a, **kw):
            r = next(seq)
            if isinstance(r, Exception):
                raise r
            return r
        with mock.patch.dict(os.environ, {}, clear=True), mock.patch("sys.platform", "darwin"), mock.patch("subprocess.run", fake_run):
            self.assertEqual(prices.eia_key(), "DEMO_KEY")      # transient timeout: not cached
            self.assertEqual(prices.eia_key(), "LIVE_KEY")      # next call retries and succeeds

        # Permanent missing item (exit 44) IS cached
        calls = []
        def missing(*a, **kw):
            calls.append(1)
            return subprocess.CompletedProcess([], 44, "", "")
        stations._nextgis_key.clear()
        with mock.patch.dict(os.environ, {}, clear=True), mock.patch("sys.platform", "darwin"), mock.patch("subprocess.run", missing):
            self.assertIsNone(stations.nextgis_key())
            self.assertIsNone(stations.nextgis_key())
        self.assertEqual(len(calls), 3)      # only the first call tried -s, -l, -a

    def test_station_dc_kw_mixed_ac_dc(self):
        st = lambda tags: stations.Station("n/1", "x", 0.0, 0.0, 0.0, 0.0, tags)
        self.assertEqual(st({"socket:type2:output": "22 kW", "socket:type2_combo": "yes"}).dc_kw, charging.TYPICAL_FAST_KW)
        self.assertEqual(st({"socket:type2:output": "22 kW", "brand": "Tesla Supercharger"}).dc_kw, charging.TYPICAL_FAST_KW)
        self.assertEqual(st({"socket:type2:output": "22 kW", "socket:chademo": "2"}).dc_kw, charging.TYPICAL_FAST_KW)
        self.assertEqual(st({"socket:type2:output": "22 kW", "socket:type2_combo:output": "150 kW"}).dc_kw, 150.0)
        self.assertEqual(st({"socket:chademo": "yes", "socket:chademo:output": "25 kW"}).dc_kw, 0.0)
        self.assertEqual(st({"socket:type2": "2", "socket:type2:output": "22 kW"}).dc_kw, 0.0)
        self.assertIsNone(st({"amenity": "charging_station"}).dc_kw)

    def test_zero_lat_lon_station_and_antipodal_haversine(self):
        self.assertGreater(stations.haversine_km(0.0, 0.0, 0.0, 180.0), 20000)
        self.assertGreater(stations.haversine_km(90.0, 0.0, -90.0, 0.0), 20000)
        fake = FakeWeb(stations=[(0.0, 0.0, {"name": "Zero Island"}), (0.01, 0.0, {"name": "Prime Meridian"})])
        with patch_web(fake):
            found = stations.along_route([[0.0, -0.01], [0.0, 0.02]], electric=False)
        self.assertEqual([s.name for s in found], ["Zero Island", "Prime Meridian"])


class RoutingAndParsersHardeningTest(unittest.TestCase):
    def test_polyline_truncated_and_invalid(self):
        valid = polyline.encode([[-71.0589, 42.3601], [-74.0060, 40.7128]])
        with self.assertRaises(ValueError):
            polyline.decode(valid[:-1])
        with self.assertRaises(ValueError):
            polyline.decode("\x00")

    def test_zero_chunk_identical_stops_and_duplicate_cut_heading(self):
        # Zero-length / single-point legs don't fail _segments
        self.assertEqual(valhalla._segments([[[-71.0, 42.0], [-71.0, 42.0]]], "auto", {}, [(0.0, 0.0)]), ([], 0, 0))
        self.assertEqual(valhalla._segments([[]], "auto", {}, [(0.0, 0.0)]), ([], 0, 0))
        # Duplicate consecutive points in _cuts don't emit bogus heading=0
        line = [[-105.0 + i * 0.2, 40.0] for i in range(100)]
        mid = len(line) // 2
        line[mid - 1] = line[mid]
        line[mid + 1] = line[mid]
        cuts = valhalla._cuts(line)
        self.assertTrue(cuts)
        for c in cuts:
            loc = valhalla._location(c)
            self.assertTrue(70 < loc["heading"] < 110, loc)      # eastbound, not North 0
        # Join with note=None omits heading
        join = valhalla._Join(query="0,0", name="0,0", address="0,0", lat=0.0, lon=0.0, note=None)
        self.assertNotIn("heading", valhalla._location(join))

    def test_custom_valhalla_tries_leg_by_leg_before_osrm(self):
        spots = [geo.Place("a", "a", "a", 39.74, -104.98), geo.Place("b", "b", "b", 45.52, -122.67), geo.Place("c", "c", "c", 47.61, -122.33)]
        calls = []
        def post(url, payload, **kw):
            if url.endswith("/trace_attributes"):
                return {"edges": [{"length": 100, "speed": 100, "road_class": "motorway", "use": "road", "end_node": {"admin_index": 0}}],
                        "admins": [{"country_code": "US", "state_code": "OR"}]}
            locs = payload["locations"]
            calls.append(len(locs))
            if len(locs) > 2:
                raise http.FetchError("answered HTTP 400: Path distance exceeds limit")
            pts = [[locs[0]["lon"], locs[0]["lat"]], [locs[1]["lon"], locs[1]["lat"]]]
            return {"trip": {"status": 0, "legs": [{"shape": polyline.encode(pts), "summary": {"length": 100, "time": 3600}}],
                             "summary": {"length": 100, "time": 3600}}}
        with patch_web(FakeWeb()), mock.patch.dict(os.environ, {"DRIVEWELL_VALHALLA_URL": "http://localhost:8002"}), \
                mock.patch("drivewell.http.post_json", post), mock.patch.object(valhalla.osrm, "line", side_effect=AssertionError("should not call OSRM")):
            r = valhalla.route(spots)
        self.assertEqual(calls, [3, 2, 2])
        self.assertEqual(len(r.legs), 2)

    def test_prices_own_lpg_cng_and_thousands(self):
        self.assertEqual(prices.own("1.69 lpg"), prices.OwnPrice(1.69, None, None, "lpg"))
        self.assertEqual(prices.own("1.69 cng"), prices.OwnPrice(1.69, None, None, "cng"))
        self.assertEqual(prices.own("1.69 EUR lpg"), prices.OwnPrice(1.69, "EUR", None, "lpg"))
        self.assertEqual(prices.own("1,799 EUR/L"), prices.OwnPrice(1.799, "EUR", "L", None))
        self.assertEqual(prices.own("0,599 EUR/kWh"), prices.OwnPrice(0.599, "EUR", "kWh", None))
        self.assertEqual(prices.own("1,650 KRW/L"), prices.OwnPrice(1650.0, "KRW", "L", None))
        self.assertEqual(prices.own("1,79 EUR/L"), prices.OwnPrice(1.79, "EUR", "L", None))
        with self.assertRaises(ValueError):
            prices.own("1.69 lpg/L")

    def test_eia_malformed_json_falls_back_to_stale_cache(self):
        with patch_web(FakeWeb()):
            good = prices.eia_fuel_table()
            with mock.patch("drivewell.http.get_json", return_value={"response": {"data": [{"duoarea": "NUS", "product": "EPMR", "value": "W"}]}}):
                self.assertEqual(prices.eia_fuel_table(force=True), good)
            with mock.patch("drivewell.http.get_json", return_value=["unexpected"]):
                self.assertEqual(prices.eia_fuel_table(force=True), good)

    def test_volume_yamlite_xlsx_vehicles_and_weather(self):
        # volume
        with self.assertRaises(ValueError):
            volume.parse("1/2%")
        with self.assertRaises(ValueError):
            volume.parse("101%")
        with self.assertRaises(ValueError):
            volume.parse("200%")
        self.assertEqual(volume.parse("100%").share, 1.0)
        self.assertEqual(volume.parse("0%").share, 0.0)

        # yamlite
        self.assertEqual(yamlite.loads("name: 'O''Brien #1' # comment"), {"name": "O'Brien #1"})
        self.assertEqual(yamlite.loads("name: '' # empty"), {"name": ""})
        self.assertEqual(yamlite.loads("name: '''#1''' # comment"), {"name": "'#1'"})

        # xlsx read cap (including spoofed zip file_size) and cell cap
        sheet = make_xlsx([["a", "b"], [1, 2]])
        with mock.patch.object(xlsx, "MAX_BYTES", 20):
            with self.assertRaisesRegex(ValueError, "too large"):
                xlsx.rows(sheet)
            fake_book = mock.Mock()
            fake_book.getinfo.return_value = mock.Mock(file_size=1)      # spoofed header
            fake_book.open.return_value = io.BytesIO(b"<worksheet>" + b"x" * 100 + b"</worksheet>")
            with self.assertRaisesRegex(ValueError, "too large"):
                xlsx._part(fake_book, "xl/worksheets/sheet1.xml")
        with mock.patch.object(xlsx, "MAX_CELLS", 3):
            with self.assertRaisesRegex(ValueError, "too many cells"):
                xlsx.rows(sheet)

        # vehicles live rangeA "29/30"
        with mock.patch("drivewell.http.get_json", return_value={
            "year": "2024", "make": "Toyota", "model": "RAV4 Prime", "trany": "Auto",
            "fuelType1": "Regular Gasoline", "atvType": "Plug-in Hybrid",
            "city08": "40", "highway08": "36", "comb08": "38", "combE": "36", "rangeA": "29/30",
        }):
            v = vehicles._live_vehicle("99999", "")
        self.assertEqual(v.range_mi, 29.5)

        # weather bounded LRU and malformed feed wrapped as FetchError
        weather._memory.clear()
        p = weather.Place(0.0, 42.36, -71.06)
        with mock.patch("drivewell.http.get_json", return_value={
            "timezone": "UTC", "hourly": {"time": [1700000000], "temperature_2m": [10.0],
                                          "wind_speed_10m": ["bad"], "wind_direction_10m": [0], "precipitation": [0]},
        }):
            with self.assertRaises(http.FetchError):
                weather._load([p], weather.FORECAST_URL, date(2026, 1, 1), date(2026, 1, 1))
        with mock.patch.object(weather, "MAX_MEMORY", 2), patch_web(FakeWeb()):
            for i in range(3):
                weather._load([weather.Place(0.0, 40.0 + i, -70.0)], weather.FORECAST_URL, date(2026, 1, 1), date(2026, 1, 1))
            self.assertEqual(len(weather._memory), 2)


if __name__ == "__main__":
    unittest.main()
