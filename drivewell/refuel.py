"""Tank planning: simulate fill-ups you choose, or suggest where to fill up (cheapest-first greedy).

Suggestions follow the classic gas-station rule: at a station, if a cheaper one is within reach on a
full tank, buy just enough to get there; otherwise fill up and go to the cheapest station within reach
(the farthest, on ties, to keep stops few)."""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from dataclasses import dataclass, field
from typing import Callable

from .model import Run


@dataclass
class Profile:
    km: list[float]
    fuel: list[float]

    @classmethod
    def from_run(cls, run: Run) -> "Profile":
        km, fuel = [0.0], [0.0]
        for leg in run.legs:
            km.append(km[-1] + leg.km)
            fuel.append(fuel[-1] + leg.fuel)
        return cls(km, fuel)

    @property
    def total_km(self) -> float:
        return self.km[-1]

    def fuel_at(self, km: float) -> float:
        km = min(max(km, 0.0), self.total_km)
        i = bisect_left(self.km, km)
        if i == 0:
            return 0.0
        k0, k1, f0, f1 = self.km[i - 1], self.km[i], self.fuel[i - 1], self.fuel[i]
        return f0 + (f1 - f0) * ((km - k0) / (k1 - k0) if k1 > k0 else 1.0)

    def between(self, a: float, b: float) -> float:
        return self.fuel_at(b) - self.fuel_at(a)

    def need(self, a: float, b: float) -> float:
        """Most fuel used at any point between a and b: more than between() when a car charges itself going downhill."""
        i, j = bisect_left(self.km, a), bisect_left(self.km, b)
        return max([self.fuel_at(b), *self.fuel[i:j]]) - self.fuel_at(a)

    def within(self, pos: float, amount: float, cands: list, kms: list[float]) -> list:
        """The candidates (in order; `kms` is where they are) after pos that this much fuel reaches: need(pos, km) <= amount."""
        out, base, high, j = [], self.fuel_at(pos), float("-inf"), bisect_left(self.km, pos)
        for i in range(bisect_right(kms, pos), len(cands)):
            while j < len(self.km) and self.km[j] < kms[i]:
                high = max(high, self.fuel[j])
                j += 1
            if max(high, self.fuel_at(kms[i])) - base > amount:
                break
            out.append(cands[i])
        return out

    def km_at_fuel(self, f: float, after: float = 0.0) -> float:
        """Where the fuel used first reaches f, from `after` on."""
        i = next((i for i in range(bisect_left(self.km, after), len(self.fuel)) if self.fuel[i] >= f), len(self.fuel))
        if i == 0:
            return 0.0
        if i >= len(self.fuel):
            return self.total_km
        f0, f1, k0, k1 = self.fuel[i - 1], self.fuel[i], self.km[i - 1], self.km[i]
        return k0 + (k1 - k0) * ((f - f0) / (f1 - f0) if f1 > f0 else 1.0)


@dataclass
class Candidate:
    km: float
    label: str
    unit_price: float | None  # display currency per litre (or kWh); None = unknown
    info: dict = field(default_factory=dict)


@dataclass
class Fill:
    km: float
    label: str
    bought: float
    before: float
    after: float
    unit_price: float | None
    suggested: bool
    info: dict = field(default_factory=dict)

    @property
    def cost(self) -> float | None:
        return self.bought * self.unit_price if self.unit_price is not None else None


@dataclass
class TankPlan:
    tank: float
    start: float
    reserve: float
    fills: list[Fill] = field(default_factory=list)
    arrive: float = 0.0
    warnings: list[str] = field(default_factory=list)
    needed: bool = False


def _shortfall(prof: Profile, pos: float, level: float, reserve: float, plan: TankPlan, fmt: Callable[[float], str],
               end: float | None = None, electric: bool = False):
    """Warn where the level drops below the reserve, and where it runs out."""
    base, need = prof.fuel_at(pos), prof.need(pos, prof.total_km if end is None else end)
    if level - need < reserve - 1e-6 and not any("below your reserve" in w for w in plan.warnings):
        lead = "the charge drops" if electric else "fuel drops"
        plan.warnings.append(f"{lead} below your reserve around {fmt(prof.km_at_fuel(base + max(0.0, level - reserve), pos))}")
    if level - need < -1e-6 and not any(("runs flat" if electric else "runs dry") in w for w in plan.warnings):
        lead = "the battery runs flat" if electric else "the tank runs dry"
        plan.warnings.append(f"{lead} around {fmt(prof.km_at_fuel(base + max(0.0, level), pos))}")


def simulate(prof: Profile, tank: float, start: float, reserve: float, fills: list[tuple],
             price_at: Callable[[float], tuple[float | None, dict]], fmt: Callable[[float], str],
             gap: Callable[[float, float, float], TankPlan] | None = None, auto_to: float | None = None,
             *, electric: bool = False) -> TankPlan:
    """Your stops: (km, amount, label) or (km, amount, label, info). No amount: enough for the rest of the trip, up to
    `auto_to`. `gap(from km, to km, level)` plans extra stops where yours aren't enough; without it they only cause warnings."""
    plan = TankPlan(tank, start, reserve, needed=prof.need(0, prof.total_km) > start - reserve)
    level, pos = start, 0.0

    def drive_to(km: float) -> float:
        if level - prof.need(pos, km) >= reserve - 1e-6:
            return min(tank, level - prof.between(pos, km))
        if gap:
            extra = gap(pos, km, level)
            plan.fills += extra.fills
            plan.warnings += [w for w in extra.warnings if w not in plan.warnings]
            return extra.arrive
        _shortfall(prof, pos, level, reserve, plan, fmt, km, electric=electric)
        return min(tank, level - prof.between(pos, km))

    for km, amount, label, *more in sorted(fills, key=lambda f: f[0]):
        km = min(max(km, 0.0), prof.total_km)
        before = drive_to(km)
        have = max(before, 0.0)
        if amount is None:
            top = min(auto_to or tank, tank)
            target = min(top, prof.need(km, prof.total_km) + reserve)
            buy = max(0.0, (target if target > have + 0.5 else top) - have)      # nothing needed: then top it up
        else:
            want = amount.resolve(tank)
            buy = max(0.0, min(want, tank) - have) if amount.to_level else max(0.0, min(want, tank - have))
        unit_price, info = price_at(km)
        plan.fills.append(Fill(km, label, buy, before, have + buy, unit_price, False, {**info, **(more[0] if more else {})}))
        level, pos = have + buy, km
    plan.arrive = drive_to(prof.total_km)
    return plan


def suggest(prof: Profile, tank: float, start: float, reserve: float, candidates: list[Candidate],
            fmt: Callable[[float], str], min_buy: float = 1.0, fill_to: float | None = None,
            begin: float = 0.0, end: float | None = None, electric: bool = False) -> TankPlan:
    """`fill_to`: never fill above this level (e.g. 80% of a battery); default a full tank.
    `begin` and `end` (km) plan one part of the trip, starting there with `start` in the tank."""
    top = min(fill_to or tank, tank)
    plan = TankPlan(tank, start, reserve, needed=prof.need(0, prof.total_km) > start - reserve)
    total = prof.total_km if end is None else end
    cands = sorted((c for c in candidates if begin + 0.5 < c.km < total - 0.5), key=lambda c: c.km)
    kms = [c.km for c in cands]
    price = lambda c: c.unit_price if c.unit_price is not None else float("inf")
    level, pos, here = start, begin, None
    station_word = "charging station" if electric else "fuel station"
    energy_word = "charge" if electric else "fuel"
    for _ in range(10_000):
        if prof.need(pos, total) <= level - reserve + 1e-9:
            break
        if here is None:  # at the start: can't buy, go to the best station we can reach
            reach = prof.within(pos, level - reserve, cands, kms)
            if not reach:
                reach_km = prof.km_at_fuel(prof.fuel_at(pos) + max(0.0, level - reserve), pos)
                plan.warnings.append(
                    f"no known {station_word} in the first {fmt(reach_km)} (as far as the starting {energy_word} goes before the reserve); "
                    + ("start with more charge or add a charging stop" if electric else "start with more fuel or add a fill-up")
                    if not begin else
                    f"no known {station_word} between {fmt(begin)} and {fmt(reach_km)}, as far as the {energy_word} goes before the reserve"
                )
                break
            here = min(reach, key=lambda c: (price(c), -c.km))
            level = min(tank, level - prof.between(pos, here.km))
            pos = here.km
            continue
        usable = max(top, level) - reserve
        within = prof.within(pos, usable, cands, kms)
        cheaper = next((c for c in within if price(c) < price(here) - 1e-9), None)
        to_end = prof.need(pos, total)
        if cheaper is None and to_end <= usable:
            target = to_end + reserve
            nxt = None
        elif cheaper is not None:
            target = prof.need(pos, cheaper.km) + reserve
            nxt = cheaper
        else:
            target = top
            nxt = min(within, key=lambda c: (price(c), -c.km)) if within else None
        buy = max(0.0, min(target, top) - level)
        need_next = to_end if nxt is None else prof.need(pos, nxt.km)
        must_buy = level - need_next < reserve - 1e-9
        if buy >= min_buy or (buy > 1e-9 and must_buy):
            plan.fills.append(Fill(here.km, here.label, buy, level, level + buy, here.unit_price, True, here.info))
            level += buy
        if nxt is None:
            if to_end > usable:
                plan.warnings.append(f"no known {station_word} {'within reach on a full charge' if electric else 'within a full tank'} after {fmt(pos)}")
            break
        level = min(tank, level - prof.between(pos, nxt.km))
        pos, here = nxt.km, nxt
    plan.arrive = min(tank, level - prof.between(pos, total))
    if level - prof.need(pos, total) < reserve - 1e-6:
        _shortfall(prof, pos, level, reserve, plan, fmt, total, electric=electric)
    return plan


def best_plan(prof: Profile, tank: float, start: float, reserve: float, choices: list[tuple[list[Candidate], float | None]],
              fmt: Callable[[float], str], begin: float = 0.0, end: float | None = None, electric: bool = False) -> tuple[TankPlan, int]:
    """The first of these (stations, fill limit) choices that gets there without a warning, else the last."""
    for i, (candidates, fill_to) in enumerate(choices):
        plan = suggest(prof, tank, start, reserve, candidates, fmt, fill_to=fill_to, begin=begin, end=end, electric=electric)
        if not plan.warnings:
            break
    return plan, i


def virtual_candidates(prof: Profile, every_km: float, price_at: Callable[[float], tuple[float | None, dict]],
                       fmt: Callable[[float], str]) -> list[Candidate]:
    """When we can't look up real stations: pretend there is one every `every_km`."""
    out, km = [], every_km
    while km < prof.total_km:
        unit_price, info = price_at(km)
        out.append(Candidate(km, f"a station around {fmt(km)}", unit_price, {**info, "virtual": True}))
        km += every_km
    return out
