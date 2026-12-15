"""The best order for a trip's stops.

OSRM's and Valhalla's own optimizers only know driving time, so this searches with Drive Well's own costs:
1. One OSRM table gives rough times and distances between all stops. Your own order is already known in detail, and shows
   how far the rough figures are off for this car and these roads.
2. An exact search tries every order, dropping those that can't beat the best so far. Each leg is costed for the hour it
   would be driven: traffic, temperature, wind and rain, hills, local prices, grid emissions, charge left.
3. Legs of the winning order that are only roughly known are looked up in detail, and the search runs again, until the
   winner is known in detail. Roughly known legs count as 10-25% better than they look, so good ones get looked up.
4. The best few orders and yours get a full estimate (trip.plan_trip), which decides.
The result is the best order found, not a proven optimum: a rough leg can be better than MARGIN allows for.
"""

from __future__ import annotations

import math
import re
import statistics
from dataclasses import dataclass, field, replace
from datetime import timedelta
from typing import Callable

from . import charging, economy as economies, emissions, fuels, geo, http, resistance, stations, temperature, trip, weather
from .geo import GeoError
from .model import Conditions, by_the_hour, run as run_model
from .routing import osrm, valhalla
from .routing.base import Route, Segment
from .units import currency_for

GOALS = {"cost": "lowest cost", "co2": "lowest CO2 emissions", "driving-time": "shortest driving time", "total-time": "shortest total time"}
MAX_STOPS = 8        # that can change places
MAX_REQUESTS = 60    # to the shared map servers, each time
MARGIN = 0.10        # rough legs count as at least this much better than estimated, and more when
MOST_MARGIN = 0.25   # the legs looked up so far show the rough figures are further off
LONGEST = 1.25       # orders that take longer than this many times yours aren't considered
FULL_CHECKS = 3      # orders that get a full estimate, besides yours
WORTHWHILE = 0.01    # a smaller gain than this isn't worth a new order
STEP_H = 1.0         # a leg is costed for every full hour it could start; in between, interpolated
BOUND_STEP_H = 3.0   # and for the cut-off test at this spacing, with a little room
BOUND_ROOM = 0.97


class Unsuitable(ValueError):
    """This trip can't be reordered; the message says why."""


@dataclass
class Known:
    """A leg as the map's roads describe it."""
    km: float
    seconds: float
    segments: list[Segment]
    shape: list[list[float]]
    heights: list[tuple[float, float]] | None
    tolled: bool
    ferry_km: float = 0.0
    crossings: int = 0
    merged: list[Segment] = field(default_factory=list)
    path: object = None
    pace: float = 1.0


@dataclass(frozen=True)
class Parts:
    """What driving a leg takes. `battery`: the same on the battery, for a plug-in hybrid."""
    hours: float = 0.0
    energy: float = 0.0       # litres or kWh
    money: float = 0.0        # at home prices
    co2: float = 0.0
    premium: float = 0.0      # per kWh charged on the road instead of at home
    battery: "Parts | None" = None

    def towards(self, other: "Parts", share: float) -> "Parts":
        if share <= 0 or other is self:
            return self
        mix = lambda a, b: a + (b - a) * share
        return Parts(mix(self.hours, other.hours), mix(self.energy, other.energy), mix(self.money, other.money), mix(self.co2, other.co2),
                     mix(self.premium, other.premium), self.battery.towards(other.battery, share) if self.battery else None)


def check(req: trip.TripRequest) -> None:
    """Raises Unsuitable when reordering makes no sense for this trip."""
    movable = len(req.stops) - (1 if req.round_trip else 2)
    if req.distance_km:
        raise Unsuitable("a trip with a distance you set can't be reordered, as the distance belongs to one order")
    if movable < 2:
        raise Unsuitable("there's only one possible order: it takes at least two stops between the start and the end")
    if movable > MAX_STOPS:
        raise Unsuitable(f"at most {MAX_STOPS} stops can be reordered at once (this trip has {movable})")
    if req.truck:
        raise Unsuitable("stop ordering isn't available for trucks yet: the table of driving times only covers cars")


def availability(req: trip.TripRequest) -> dict | None:
    """For the web page: None when there's nothing to reorder, else {"why": the reason it can't be, or None}."""
    if len(req.stops) - (1 if req.round_trip else 2) < 2:
        return None
    try:
        check(req)
    except Unsuitable as e:
        return {"why": str(e)}
    return {"why": None}


def optimize(req: trip.TripRequest, goal: str, progress: Callable[[str, int], None] = lambda text, requests: None) -> dict:
    """Finds a better order for the stops. `progress(what, requests so far)` may raise to stop the search."""
    if not isinstance(goal, str) or goal not in GOALS:
        raise ValueError(f"'{goal}': optimize for one of {', '.join(GOALS)}")
    check(req)
    with http.shared_budget(MAX_REQUESTS) as budget:
        return _Search(req, goal, progress, budget).result()


class _Search:
    def __init__(self, req: trip.TripRequest, goal: str, progress, budget: http.Budget):
        self.req, self.goal, self.budget = replace(req, fills=[], find_stations=False, list_stations=False, geometry=False), goal, budget
        self.asked, self.notes = req, []
        self.progress = lambda text: progress(text, budget.used)
        self.places = [geo.geocode(s) for s in req.stops]
        n = len(self.places)
        self.end = 0 if req.round_trip else n - 1
        self.mine = tuple(range(1, n if req.round_trip else n - 1))
        self.known: dict[tuple[int, int], Known] = {}
        self._memo: dict[tuple[int, int, int], Parts] = {}
        self._rough: dict[tuple[int, int, int], Parts] = {}
        self.ratio = (1.0, 1.0, 1.0)      # detailed / rough: hours, energy, energy on the battery
        self.margin = MARGIN

        self.econ = req.economy
        self.electric = self.econ.kind == "electric"
        self.bicycle = self.econ.kind == "bicycle"
        self.need = fuels.requirement(req.fuel or self.econ.fuel)
        self.home = [((p.country_code or "").upper() or None, geo.region_of(p)) for p in self.places]
        start_country = self.home[0][0]
        self.disp = trip.Display((req.units or ("us" if start_country == "US" else "metric")) == "us", self.electric, bicycle=self.bicycle)
        self.currency = (req.currency or currency_for(start_country) or "USD").upper()
        self._rates: dict[tuple, tuple[float | None, float, float]] = {}
        cond = req.conditions
        if not cond.temp_model or self.econ.heavy:
            cond = replace(cond, temp_model=False, temp_c=None)
        self.cond = replace(cond, starts_km=(), exact_starts=False)
        self.power_price = None
        if self.econ.plug and req.start_charge > 0:
            self.power_price = trip._battery_price(req, {self.home[0]: None}, None, self.currency, set(), [])["amount"]

    # ---- look-ups
    def prepare(self) -> None:
        self.progress("Reading your route")
        try:
            self.learn([(a, b) for a, b in self.pairs(self.mine)])
        except http.BudgetSpent:
            raise Unsuitable(f"this trip is too long to reorder: its own legs take more than {MAX_REQUESTS} requests to the map servers") from None
        self.progress("Comparing the distances between all stops")
        self.hours, self.km = osrm.table(self.places)
        self.horizon = sum(self.known[p].seconds for p in self.pairs(self.mine)) / 3600 * 2 + sum(self.req.stop_hours.values()) + 4      # for the weather
        self.weather = None
        if self.req.weather and self.cond.temp_model:
            self.progress("Looking up the weather at each stop")
            spots = [weather.Place(0.0, p.lat, p.lon) for p in self.places]
            try:
                self.weather = weather.look_up(spots, self.cond.depart, self.horizon)
            except http.FetchError:
                self.without_weather("the weather service didn't answer")
        self.set_battery()
        self.calibrate()
        self.horizon = self.length(self.mine) * LONGEST + 1

    def length(self, order) -> float:
        """Hours from setting off to arriving with this order."""
        hour = used = 0.0
        for a, b in self.pairs(order):
            p = self.parts(a, b, hour)
            _, off, drawn = self.step_cost(p, used, self.known[a, b].crossings if (a, b) in self.known else 0)
            hour, used = hour + p.hours + off + (self.req.stop_hours.get(b, 0.0) if b != self.end else 0.0), used + drawn
        return hour

    def pairs(self, order) -> list[tuple[int, int]]:
        way = (0, *order, self.end)
        return list(zip(way, way[1:]))

    def learn(self, pairs: list[tuple[int, int]]) -> None:
        """Looks these legs up in detail: one route request and one for heights, plus one for every 195 km of road."""
        wanted = [p for p in pairs if p not in self.known]
        chain, trace = [], set()
        for a, b in wanted:
            if not chain or chain[-1] != a:
                chain.append(a)      # (the leg that joins two wanted ones isn't looked up further)
            trace.add(len(chain) - 1)
            chain.append(b)
        r = valhalla.route([self.places[i] for i in chain], with_geometry=True, ferries=self.req.ferries, trace=trace)
        if not r.detailed:
            if self.budget.used >= self.budget.limit:
                raise http.BudgetSpent("out of requests")
            raise http.FetchError("; ".join(r.notes) or "the route server gave no road details")
        lengths = [stations.cumulative_km(s)[-1] for s in r.leg_shapes]
        heights = None
        if self.req.hills:
            try:
                heights = valhalla.heights(r.geometry, resistance.STEP_KM * 1000)
            except http.BudgetSpent:
                raise
            except http.FetchError:
                self.req = replace(self.req, hills=False)      # so every order is compared the same way
                self.notes.append("couldn't look up the hills (the route service didn't answer), so the orders are compared on level roads")
        for (a, b), i in zip(wanted, sorted(trace)):
            segments = [replace(s, leg=0) for s in r.segments if s.leg == i]
            segments = trip._fill_places(segments, *self.home[a])
            self.known[a, b] = self.describe(r.legs[i], segments, r.leg_shapes[i], _cut(heights, lengths, i), r.tolls[i] if r.tolls else False)

    def describe(self, leg: tuple[float, float], segments: list[Segment], shape, heights, tolled: bool) -> Known:
        k = Known(leg[0] / 1000, leg[1], segments, shape, heights, tolled)
        ferries = trip._crossings(segments)
        k.ferry_km, k.crossings = sum(km for _, km in ferries), len(ferries)
        if segments:
            if heights or (self.req.weather and self.cond.temp_model):
                k.path = resistance.build_path(shape, stations.cumulative_km(shape), k.km, heights, trip.bridges(segments))
            k.merged = _merge(segments)
            if not self.bicycle:
                plain = run_model(segments, self.econ, Conditions(traffic="none", temp_model=False)).hours
                k.pace = k.seconds / 3600 / plain if plain and k.seconds else 1.0
            if self.cond.depart or self.req.weather or k.path:
                k.merged = by_the_hour(k.merged)
        return k

    # ---- prices and emissions by region
    def rates(self, where: tuple) -> tuple[float | None, float, float]:
        """(price of a litre or kWh at home, kg CO2e for one, extra per kWh at a public charger) here."""
        if where not in self._rates:
            country, region = where
            p = trip._price(where, self.req, self.need, self.disp, self.currency, [])
            price = trip._convert(p.per_unit, p.currency, self.currency, set()) if p else None
            if self.electric:
                public = trip._public_price(self.req, where, price, self.currency, set(), [])[0]
                co2 = emissions.grid(country, region, self.req.grid_co2).g_per_kwh / 1000
                self._rates[where] = (price, co2, (public - price) if public is not None and price is not None else 0.0)
            else:
                self._rates[where] = (price, emissions.fuel_factors(self.need.kind, p.grade if p else None)[1], 0.0)
        return self._rates[where]

    def best_rates(self, a: int, b: int) -> tuple[float, float, float]:
        """The cheapest and cleanest of the two ends: what the road between them might get."""
        rows = [self.rates(self.home[a]), self.rates(self.home[b])]
        known = [r[0] for r in rows if r[0] is not None]
        return (min(known) if known else 0.0), min(r[1] for r in rows), min(r[2] for r in rows)

    def grid_kg(self, where: tuple) -> float:
        return emissions.grid(*where, self.req.grid_co2).g_per_kwh / 1000

    def without_weather(self, why: str = "the weather service didn't answer") -> None:
        self.req = replace(self.req, weather=False)      # for every order, so they're compared the same way
        self.notes.append(f"couldn't look up all the weather ({why}), so the orders are compared without it, and the figures here can differ from your estimate")

    def set_battery(self) -> None:
        """Electric: energy before the first charge, and hours per kWh charged after it. Plug-in hybrid: the charge it starts with."""
        econ, req = self.econ, self.req
        temps = [self.weather._of(p, 0.0) for p in self.weather.places] if self.weather else []
        mild = statistics.mean(temps) if temps else self.cond.temp_c
        share = (req.battery_health or 1.0) * (temperature.battery_share(mild) if mild is not None else 1.0)
        self.usable, self.h_per_kwh = math.inf, 0.0
        if econ.plug:
            self.usable = econ.plug.tank * share * req.start_charge
        elif self.electric:
            tank = (req.tank or economies.default_tank(econ)) * share
            start = min(tank, req.start_fuel.resolve(tank)) if req.start_fuel else tank
            reserve = req.reserve.resolve(tank) if req.reserve else tank / 8
            top = req.charge_to.resolve(tank) if req.charge_to else charging.DEFAULT_LIMIT * tank
            self.usable = max(0.0, start - reserve)
            part = max(top - reserve, 1.0)
            kw = req.charge_kw or econ.dc_kw or charging.typical_kw()
            self.h_per_kwh = (charging.minutes(reserve, reserve + part, tank, kw, req.min_charger_kw) + charging.STOP_MINUTES) / 60 / part

    # ---- what a leg takes
    def at(self, hour: float, a: int, b: int, km: float, **more) -> Conditions:
        cond = replace(self.cond, **more)
        if cond.depart:
            cond = replace(cond, depart=cond.depart + timedelta(hours=hour))
        if self.weather:
            w, (p, q) = self.weather, (self.weather.places[a], self.weather.places[b])
            cond = replace(cond, weather=replace(w, places=[p, replace(q, km=max(km, 1e-3))], start=None if w.start is None else w.start + hour * 3600))
        return cond

    def detailed(self, a: int, b: int, step: int) -> Parts:
        if (a, b, step) not in self._memo:
            k = self.known[a, b]
            cond = self.at(step * STEP_H, a, b, k.km, path=k.path, pace=(k.pace,))
            run = run_model(k.merged, self.econ, cond)
            money = co2 = premium = 0.0
            for leg in run.legs:
                price, kg, extra = self.rates((leg.segment.country, leg.segment.region))
                money += leg.fuel * (price if price is not None else self.best_rates(a, b)[0])
                co2 += leg.fuel * kg
                premium += leg.fuel * extra
            battery = None
            if self.econ.plug and self.power_price is not None:
                e = run_model(k.merged, self.econ.plug, cond)
                battery = Parts(run.hours, e.fuel, e.fuel * self.power_price,
                                sum(l.fuel * self.grid_kg((l.segment.country, l.segment.region)) for l in e.legs))
            self._memo[a, b, step] = Parts(run.hours, run.fuel, money, co2, premium / run.fuel if run.fuel > 0 else 0.0, battery)
        return self._memo[a, b, step]

    def rough_run(self, a: int, b: int, step: int) -> Parts:
        """From the table's time and distance alone: one steady speed, before any correction."""
        if (a, b, step) not in self._rough:
            km, hours = self.km[a][b], self.hours[a][b]
            segments = [Segment(km / 2, km / hours, country=c, region=r) for c, r in (self.home[a], self.home[b])] if hours and km else []
            cond = self.at(step * STEP_H, a, b, km)
            run = run_model(segments, self.econ, cond)
            battery = None
            if self.econ.plug and self.power_price is not None:
                battery = Parts(run.hours, run_model(segments, self.econ.plug, cond).fuel)
            self._rough[a, b, step] = Parts(run.hours, run.fuel, battery=battery)
        return self._rough[a, b, step]

    def calibrate(self) -> None:
        """How the legs known in detail compare with their rough figures."""
        rows = [[], [], []]
        for a, b in self.known:
            if not self.km[a][b] or self.known[a, b].ferry_km:
                continue
            fine, rough = self.detailed(a, b, 0), self.rough_run(a, b, 0)
            pairs = [(fine.hours, rough.hours), (fine.energy, rough.energy)] + ([(fine.battery.energy, rough.battery.energy)] if fine.battery else [])
            for row, (x, y) in zip(rows, pairs):
                if x > 0 and y > 0:
                    row.append(x / y)
        self.ratio = tuple(statistics.median(r) if r else 1.0 for r in rows)
        off = [2 * statistics.stdev(r) / statistics.median(r) for r in rows if len(r) > 2]
        self.margin = min(MOST_MARGIN, max(MARGIN, *off)) if off else MARGIN

    def parts(self, a: int, b: int, hour: float) -> Parts | None:
        """What this leg takes when it starts this many hours into the trip; None when there's no way."""
        step, share = (int(hour // STEP_H), hour / STEP_H % 1) if self.cond.depart else (0, 0.0)
        if (a, b) in self.known:
            one = self.detailed(a, b, step)
            return one.towards(self.detailed(a, b, step + 1), share) if share > 0.01 else one
        if self.hours[a][b] is None:
            return None
        r = self.rough_run(a, b, step)
        if share > 0.01:
            r = r.towards(self.rough_run(a, b, step + 1), share)
        (th, te, tb), (price, kg, extra), m = self.ratio, self.best_rates(a, b), 1 - self.margin
        e = r.energy * te * m
        battery = None
        if r.battery:
            eb = r.battery.energy * tb * m
            battery = Parts(r.hours * th * m, eb, eb * self.power_price, eb * min(self.grid_kg(self.home[a]), self.grid_kg(self.home[b])))
        return Parts(r.hours * th * m, e, e * price, e * kg, extra, battery)

    def step_cost(self, p: Parts, used: float, crossings: int) -> tuple[float, float, float]:
        """(what this leg adds to the goal, hours it takes off the road, energy taken from the battery) after using `used` kWh."""
        req = self.req
        money, co2, off, drawn = p.money, p.co2, crossings * (req.ferry_wait_h or 0.0), 0.0
        if p.battery:
            b = p.battery
            on_battery = min(1.0, max(0.0, self.usable - used) / b.energy) if b.energy > 0 else 0.0
            money, co2 = money + (b.money - money) * on_battery, co2 + (b.co2 - co2) * on_battery
            drawn = b.energy * on_battery
        elif self.electric:
            drawn = p.energy
            charged = max(0.0, max(0.0, used + p.energy - self.usable) - max(0.0, used - self.usable))
            money += charged * p.premium
            off += charged * self.h_per_kwh
        if self.goal == "cost":
            return money + crossings * (req.ferry_fare or 0.0), off, drawn
        if self.goal == "co2":
            return co2 + crossings * (req.ferry_co2_kg or 0.0), off, drawn
        return (p.hours if self.goal == "driving-time" else p.hours + off), off, drawn

    def least(self, a: int, b: int) -> float | None:
        """Less than this leg can't add to the goal, whenever it's driven and whatever charge is left."""
        steps = range(0, int(self.horizon / STEP_H) + 1, int(BOUND_STEP_H / STEP_H)) if self.cond.depart else (0,)
        best = math.inf
        for s in steps:
            p = self.parts(a, b, s * STEP_H)
            if p is None:
                return None
            if self.goal == "cost":
                x = min(p.money, p.money + max(0.0, p.energy) * p.premium, *([p.battery.money] if p.battery else []))
            elif self.goal == "co2":
                x = min(p.co2, *([p.battery.co2] if p.battery else [p.co2]))
            else:
                x = p.hours
            best = min(best, x)
        if self.cond.depart:
            return best * BOUND_ROOM if best >= 0 else best / BOUND_ROOM
        return best

    # ---- the search
    def search(self, only_known: bool = False, keep: int = FULL_CHECKS) -> list[tuple[float, tuple[int, ...]]]:
        """The best orders, best first."""
        usable = lambda a, b: a != b and ((a, b) in self.known or not only_known)
        low, nodes = {}, (*self.mine, self.end)
        for b in nodes:
            bounds = [x for a in (0, *self.mine) if usable(a, b) and (a != 0 or b != self.end) and (x := self.least(a, b)) is not None]
            low[b] = min(bounds, default=0.0)
        cap = self.ferry_cap() + 1.0
        stay = [self.req.stop_hours.get(i, 0.0) for i in range(len(self.places))]
        found: list[tuple[float, tuple[int, ...]]] = []
        near = lambda a: sorted(self.mine, key=lambda b: self.hours[a][b] if self.hours[a][b] is not None else math.inf)
        nearest = {a: near(a) for a in (0, *self.mine)}

        def go(a: int, left: frozenset, hour: float, used: float, ferry: float, total: float, rest: float, way: tuple):
            for b in ([x for x in nearest[a] if x in left] if left else [self.end]):
                if not usable(a, b):
                    continue
                k = self.known.get((a, b))
                if k and ferry + k.ferry_km > cap:
                    continue
                p = self.parts(a, b, hour)
                if p is None or hour + p.hours > self.horizon:
                    continue
                adds, off, drawn = self.step_cost(p, used, k.crossings if k else 0)
                value, after = total + adds, rest - low[b]
                if len(found) == keep and value + after >= found[-1][0]:
                    continue
                if left:
                    go(b, left - {b}, hour + p.hours + off + stay[b], used + drawn, ferry + (k.ferry_km if k else 0.0), value, after, (*way, b))
                else:
                    found.append((value, way))
                    found.sort()
                    del found[keep:]
        go(0, frozenset(self.mine), 0.0, 0.0, 0.0, 0.0, sum(low.values()), ())
        return found

    def ferry_km(self, order) -> float:
        return sum(self.known[p].ferry_km for p in self.pairs(order))

    def ferry_cap(self) -> float:
        """Ferries look free while their fare or emissions aren't known, so then a new order may not use more of them than yours."""
        unknown = (self.goal == "cost" and self.req.ferry_fare is None) or (self.goal == "co2" and self.req.ferry_co2_kg is None)
        return self.ferry_km(self.mine) if unknown or not self.req.ferries else math.inf

    def requests_for(self, pairs) -> int:
        return 1 + bool(self.req.hills) + sum(max(1, math.ceil((self.km[a][b] or 0.0) * 1.05 / valhalla.CHUNK_KM)) for a, b in pairs)

    def result(self) -> dict:
        self.prepare()
        complete = False
        while True:
            self.progress(f"Trying the orders ({len(self.known)} legs checked in detail)")
            best = self.search(keep=1)
            if not best:
                break
            missing = [p for p in self.pairs(best[0][1]) if p not in self.known]
            if not missing:
                complete = True
                break
            if self.budget.used + self.requests_for(missing) > self.budget.limit:
                break
            self.progress(f"Looking up {len(missing)} more leg{'s' if len(missing) > 1 else ''} in detail")
            try:
                self.learn(missing)
            except http.FetchError as e:
                if not isinstance(e, http.BudgetSpent):
                    self.notes.append("one route service didn't answer, so not every order could be checked in detail")
                break
            self.calibrate()
        self.progress("Comparing the best orders in full")
        orders = [self.mine] + [o for _, o in self.search(only_known=True) if o != self.mine]
        full = self.measure_all(orders)
        if self.req.weather and not all(x["weather"] for x in full.values()):      # not missing for some orders only
            self.without_weather("the weather service didn't answer for every order")
            full = self.measure_all(orders)
        mine = full[self.mine]
        key = {"cost": "cost", "co2": "co2_kg", "driving-time": "driving_s", "total-time": "total_s"}[self.goal]
        cap = self.ferry_cap() + 1.0
        winner = min((o for o in full if self.ferry_km(o) <= cap), key=lambda o: full[o][key])
        fixed = (self.req.tolls or 0.0) if self.goal == "cost" else 0.0
        mine_var = mine[key] - fixed
        gain = 1 - (full[winner][key] - fixed) / mine_var if mine_var > 0 else 0.0
        better = gain >= WORTHWHILE
        winner = winner if better else self.mine
        kept = self.fills_on(winner) if better else list(range(len(self.asked.fills)))
        return {
            "round_trip": self.req.round_trip, "goal": self.goal, "goal_text": GOALS[self.goal], "better": better, "gain": round(gain, 4) if better else 0.0,
            "yours": mine, "best": full[winner], "checked_all": complete, "orders": math.factorial(len(self.mine)),
            "legs_checked": len(self.known), "requests": self.budget.used, "limit": self.budget.limit,
            "fills_kept": kept, "fills_dropped": len(self.asked.fills) - len(kept),
            "currency": self.currency, "distance_unit": self.disp.dist_unit, "electric": self.electric,
            "notes": self.notes + self.remarks(full[winner]),
        }

    def remarks(self, best: dict) -> list[str]:
        out = []
        if not self.cond.depart:
            out.append("no departure time given, so rush hours and colder nights aren't part of this comparison")
        elif self.cond.temp_model and not self.req.weather:
            out.append("the weather isn't looked up for this trip, so the temperature is the same at every hour")
        if best["ferries"] and self.ferry_cap() < math.inf and self.req.ferries:
            out.append("ferry fares and emissions aren't known, so orders with more ferry than yours were left out")
        if best["tolls"]:
            out.append("tolls can differ between orders, and aren't compared")
        if self.electric:
            out.append("both orders are compared with a charger wherever one is needed, so your own estimate can differ a little")
        return out

    def assemble(self, order) -> Route:
        """The whole route for this order, put together from its legs."""
        legs = [self.known[p] for p in self.pairs(order)]
        geometry, heights, at = [], [], 0.0
        for k in legs:
            geometry += k.shape[1:] if geometry and k.shape and k.shape[0] == geometry[-1] else k.shape
            heights += [(at + km, m) for km, m in k.heights or []]
            at += stations.cumulative_km(k.shape)[-1] if k.shape else 0.0
        return Route(sum(k.km for k in legs) * 1000, sum(k.seconds for k in legs), [(k.km * 1000, k.seconds) for k in legs],
                     [replace(s, leg=i) for i, k in enumerate(legs) for s in k.segments], geometry, "valhalla", detailed=True,
                     tolls=[k.tolled for k in legs], heights=heights if self.req.hills and len(heights) > 1 else None)

    def measure_all(self, orders) -> dict:
        full = {}
        for order in orders:
            try:
                full[order] = self.measure(order)
            except trip.NeedsPrice as e:
                if order == self.mine:
                    raise
                if e.places:
                    where = ", ".join(sorted({"-".join(x for x in (p.get("country"), p.get("region")) if x) or "unknown" for p in e.places}))
                    reason = f"a price source didn't answer for {where}" if e.retry else f"no automatic price for {where}"
                else:
                    reason = "a price source didn't answer" if e.retry else e.short
                self.notes.append(f"one order was left out: {reason}")
            self.progress("Comparing the best orders in full")
        return full

    def measure(self, order) -> dict:
        """A full estimate of this order, reduced to what is compared."""
        way = [0, *order] if self.req.round_trip else [0, *order, self.end]
        req = replace(self.req, stops=[self.asked.stops[i] for i in way],
                      stop_hours={n: self.req.stop_hours[i] for n, i in enumerate(way) if i in self.req.stop_hours})
        r = trip.plan_trip(req, places=[self.places[i] for i in way], route=self.assemble(order))
        return {"order": way, "stops": req.stops, "names": [self.places[i].name for i in way], "cost": r["total_cost"],
                "co2_kg": r["emissions"]["total_kg"], "co2": r["emissions"]["total"], "driving_s": r["time"]["driving_s"],
                "total_s": r["time"]["total_s"], "distance": r["distance"], "ferries": r["ferries"]["crossings"], "tolls": r["tolls"], "weather": bool(r["weather"]),
                "stop_hours": {str(n): h for n, h in req.stop_hours.items()}}

    def fills_on(self, order) -> list[int]:
        """Which of your fill-up stops still make sense on this order: places near its route. Distances and stop numbers don't."""
        shape, kept = self.assemble(order).geometry, []
        cum = stations.cumulative_km(shape)
        for i, (where, *_) in enumerate(self.asked.fills):
            lw = where.strip().lower()
            if lw in ("start", "origin"):
                kept.append(i)
                continue
            if re.fullmatch(r"(stop\s*\d+|station\s*\d+|(node|way|relation)/\d+|\d+(\.\d+)?\s*(km|mi|miles?)?)", lw):
                continue
            try:
                p = geo.geocode(where)
            except (GeoError, http.FetchError):
                continue
            if stations.project(shape, cum, p.lat, p.lon)[1] <= 25_000:
                kept.append(i)
        return kept


def _merge(segments: list[Segment], up_to_km: float = 10.0) -> list[Segment]:
    """Joins neighbouring pieces that differ only in length, so the model has fewer to go through."""
    out: list[Segment] = []
    for s in segments:
        if out and out[-1].length_km + s.length_km <= up_to_km and replace(out[-1], length_km=0.0, structure=False) == replace(s, length_km=0.0, structure=False):
            out[-1] = replace(out[-1], length_km=out[-1].length_km + s.length_km)
        else:
            out.append(s)
    return out


def _cut(heights: list[tuple[float, float]] | None, lengths: list[float], i: int) -> list[tuple[float, float]] | None:
    """The part of the heights that belongs to leg i, starting at 0 km."""
    if not heights:
        return None
    k = sum(lengths) / heights[-1][0] if heights[-1][0] else 1.0
    begin, end = sum(lengths[:i]), sum(lengths[: i + 1])
    xs, ys = [km * k for km, _ in heights], [m for _, m in heights]
    inside = [(x - begin, y) for x, y in zip(xs, ys) if begin < x < end]
    return [(0.0, resistance._interpolate(xs, ys, begin)), *inside, (end - begin, resistance._interpolate(xs, ys, end))]
