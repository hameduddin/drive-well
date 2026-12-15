"""Refresh downloaded data that is past its freshness window; record what happened in status.json."""

from __future__ import annotations

import time
from typing import Callable

from . import cache, fx, prices, world_prices

# name -> (refresh every N seconds, function that forces a refresh, what it is)
SOURCES: dict[str, tuple[float, Callable[[], object], str]] = {
    "fx": (cache.DAY, lambda: fx.rates(force=True), "exchange rates (Frankfurter / ECB)"),
    "eia-fuel": (cache.DAY, lambda: prices.eia_fuel_table(force=True), "US weekly fuel prices (EIA)"),
    "eu-oil-bulletin": (cache.DAY, lambda: world_prices.oil_bulletin(force=True), "EU weekly fuel prices (Weekly Oil Bulletin)"),
    "uk-fuel": (cache.DAY, lambda: world_prices.uk_pump(force=True), "UK weekly fuel prices (gov.uk)"),
    "statcan-fuel": (cache.DAY, lambda: world_prices.canada_pump(force=True), "Canadian monthly fuel prices (Statistics Canada)"),
    "fuelwatch-wa": (cache.DAY / 2, lambda: [world_prices.western_australia(g, force=True) for g in ("AU-ulp91", "AU-pulp95", "AU-diesel")],
                     "Western Australian fuel prices (FuelWatch)"),
    "eurostat-electricity": (7 * cache.DAY, lambda: world_prices.household_power(force=True), "European household electricity (Eurostat)"),
    "eia-electricity": (7 * cache.DAY, lambda: prices.eia_power_table(force=True), "US electricity prices (EIA)"),
}


def status() -> dict:
    hit = cache.read("status")
    return hit[1] if hit else {}


def update(names: list[str] | None = None, force: bool = False) -> list[tuple[str, str, str]]:
    """Returns [(source, "updated" | "fresh" | "failed", detail)]."""
    names = names or list(SOURCES)
    unknown = [n for n in names if n not in SOURCES]
    if unknown:
        raise ValueError(f"unknown source(s): {', '.join(unknown)}; choose from {', '.join(SOURCES)}")
    state, out, now = status(), [], time.time()
    for name in names:
        every, refresh, _ = SOURCES[name]
        last = state.get(name, {}).get("ok_at", 0)
        if not force and now - last < every * 0.9:
            out.append((name, "fresh", f"updated {_ago(now - last)} ago"))
            continue
        try:
            refresh()
            state[name] = {"ok_at": time.time(), "error": None}
            out.append((name, "updated", ""))
        except Exception as e:  # keep going: one broken source shouldn't stop the others
            state[name] = {**state.get(name, {}), "error": str(e), "error_at": time.time()}
            out.append((name, "failed", str(e)))
    cache.write("status", state)
    return out


def _ago(seconds: float) -> str:
    if seconds < 3600:
        return f"{seconds / 60:.0f} min"
    if seconds < 2 * 86400:
        return f"{seconds / 3600:.0f} h"
    return f"{seconds / 86400:.0f} days"
