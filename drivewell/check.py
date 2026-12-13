"""Live check of every service Drive Well uses: `drivewell check`. Never prints keys."""

from __future__ import annotations

import os
import time
import urllib.parse
from datetime import datetime, timedelta
from typing import Callable

from . import config, fx, geo, http, prices, stations, vehicles, weather, world_prices
from .routing import valhalla


def _epa() -> str:
    return f"{len(vehicles._menu('year'))} model years"


def _valhalla() -> str:
    boston, cambridge = geo.Place("", "", "", 42.3601, -71.0589), geo.Place("", "", "", 42.3736, -71.1097)
    r = valhalla.route([boston, cambridge], with_geometry=False)
    limits = sum(1 for s in r.segments if s.speed_limit_kmh)
    return f"{r.distance_m / 1000:.1f} km test route, speed limits on {limits} of {len(r.segments)} road pieces"


def _eia() -> str:
    key = prices.eia_key()
    where = ("the shared DEMO_KEY" if key == "DEMO_KEY" else
             "your key from EIA_API_KEY" if os.environ.get("EIA_API_KEY") else "your key from the keychain")
    try:
        return f"{len(prices.eia_fuel_table(force=True))} prices, using {where}"
    except http.FetchError as e:
        raise http.FetchError(f"{e} (using {where})") from None


def _dated(table: dict, what: str) -> str:
    return f"{len(table['prices'])} {what}, {table['date']}"


def _weather(days: int) -> Callable[[], str]:
    def ask() -> str:
        w = weather.look_up([weather.Place(0.0, 41.77, -72.67), weather.Place(160.0, 40.71, -74.01)],
                            datetime.now().replace(tzinfo=None) + timedelta(days=days), 3.0)
        c = w.at(0.0, 0.0)
        return f"{c:.0f}°C / {c * 1.8 + 32:.0f}°F in Hartford ({w.describe()})"
    return ask


def _overpass(url: str) -> Callable[[], str]:
    def ask() -> str:
        data = http.post_form(url, {"data": '[out:json][timeout:20];nwr["amenity"="fuel"](around:2000,41.7658,-72.6734);out center 5;'},
                              timeout=30)
        if not isinstance(data, dict) or not data.get("elements"):
            raise http.FetchError("answered without any stations")
        return f"{len(data['elements'])} test stations"
    return ask


def run() -> int:
    """Print one line per service; returns 1 if something essential is down."""
    config.load_env_file()
    tests: list[tuple[str, Callable[[], str], str]] = [
        ("fueleconomy.gov", _epa, "built-in copy of EPA's data is used instead"),
        ("place search", lambda: geo.geocode("Hartford, CT").address, ""),
        ("address suggestions (Photon)", lambda: f"{len(geo.suggest('10 downing street'))} suggestions", "press Find to search instead"),
        ("routes (Valhalla)", _valhalla, "OSRM is used instead, without speed limits"),
        ("US prices (EIA)", _eia, "enter prices with --price"),
        ("EU prices (Oil Bulletin)", lambda: _dated(world_prices.oil_bulletin(force=True), "countries"), "enter prices with --price"),
        ("UK prices (gov.uk)", lambda: _dated(world_prices.uk_pump(force=True), "fuels"), "enter prices with --price"),
        ("Canadian prices (StatCan)", lambda: _dated(world_prices.canada_pump(force=True), "areas"), "enter prices with --price"),
        ("W. Australian prices (FuelWatch)", lambda: "{stations} stations, {date}".format(**world_prices.western_australia("AU-ulp91", force=True)),
         "enter prices with --price"),
        ("European electricity (Eurostat)", lambda: f"{len(world_prices.household_power(force=True))} countries", "enter prices with --price"),
        ("weather forecast", _weather(1), "mild weather is assumed, or enter it with --temp"),
        ("weather records", _weather(-400), "mild weather is assumed, or enter it with --temp"),
        ("exchange rates", lambda: f"{len(fx.rates(force=True)['rates'])} currencies", "show costs in the local currency"),
    ]
    for found, name, env, item in ((prices.eia_key() != "DEMO_KEY", "EIA", "EIA_API_KEY", prices.EIA_KEYCHAIN_ITEM),
                                   (stations.nextgis_key(), "NextGIS", "NEXTGIS_OVERPASS_KEY", stations.NEXTGIS_KEYCHAIN_ITEM)):
        if not found:
            why = config.keychain_problems.get(item)
            print(f"note  no {name} key: {env} isn't set to one" + (f", and keychain item {item}: {why}" if why else ""))
    servers = stations._servers()
    for url in servers:
        tests.append((f"stations ({urllib.parse.urlsplit(url).netloc})", _overpass(url), "the next station server is tried"))
    essential_down = False
    for name, test, fallback in tests:
        began = time.monotonic()
        try:
            print(f"OK    {name:<38} {test()}  ({time.monotonic() - began:.1f} s)", flush=True)
        except Exception as e:  # a checker reports everything it meets
            print(f"FAIL  {name:<38} {stations._hide_key(str(e) or type(e).__name__)}" + (f"; {fallback}" if fallback else ""), flush=True)
            essential_down |= not fallback
    return 1 if essential_down else 0
