"""Command line. drivewell "Boston, MA" "New York, NY" --car "2020 Honda Civic 4Dr"   (see --help)"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import shlex
import sys
from dataclasses import replace
from datetime import datetime, timedelta

from . import check, __version__, api, commute as mod_commute, config, demos, economy, explain, explore, files, fuels, fx, http, integrations, load as vload, mcp, optimize, presets, prices, progress, references, roadtrips, towing, traffic, trip, update, vehicles, volume, web
from .geo import GeoError
from .model import Conditions
from .routing.base import TruckSpec
from .trouble import Note, about, fault
from .units import KM_PER_MI, money, parse_quantity, parse_temperature
from .vehicles import VehicleLookupError

COMMANDS = ("estimate", "compare", "config", "demo", "trips", "explain", "explore", "vehicles", "presets", "fuels", "sources", "data", "check", "serve", "mcp")
CAR_OPTIONS = ("car", "vehicle_id", "year", "make", "model", "option", "preset", *files.FIGURES)
_NEG_COORD = re.compile(r"-\d+(?:\.\d+)?\s*,\s*[+-]?\d+(?:\.\d+)?")
_APPEND_FLAGS = ("fill", "price_for", "charge_price_for", "grade", "grid_co2", "stop_time")


def _norm_country(code: str | None) -> str | None:
    c = (code or "").strip().upper()
    return "GB" if c == "UK" else c or None


def _norm_place(code: str) -> str:
    cc, sep, reg = code.strip().upper().partition("-")
    cc = "GB" if cc == "UK" else cc
    return f"{cc}-{reg}" if sep and reg else cc


def _prepare_argv(argv: list[str], parser: argparse.ArgumentParser) -> list[str]:
    """Rewrite negative-temperature values and negative-latitude stops so argparse doesn't mistake them for flags."""
    sub = next(a for a in parser._actions if isinstance(a, argparse._SubParsersAction))
    cmd = argv[0] if argv and argv[0] in sub.choices else None
    cmd_parser = sub.choices[cmd] if cmd else None
    value_opts: set[str] = set()
    if cmd_parser is not None:
        for a in cmd_parser._actions:
            if a.option_strings and a.nargs != 0:
                value_opts.update(a.option_strings)
            elif isinstance(a, argparse._SubParsersAction):
                for nested in a.choices.values():
                    for na in nested._actions:
                        if na.option_strings and na.nargs != 0:
                            value_opts.update(na.option_strings)
    out: list[str] = []
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--":
            out.extend(argv[i:])
            break
        if a in value_opts and i + 1 < len(argv):
            nxt = argv[i + 1]
            if nxt.startswith("-") and ((a in ("--temp", "--temp-c", "--headwind", "--wind", "--wind-kmh", "--summer-price-adjust") and nxt[1:2].isdigit()) or _NEG_COORD.match(nxt)):
                out.append(f"{a}={nxt}")
            else:
                out.extend((a, nxt))
            i += 2
            continue
        if cmd in ("estimate", "compare") and _NEG_COORD.fullmatch(a):
            out.append(f" {a}")
        else:
            out.append(a)
        i += 1
    return out


def main(argv: list[str] | None = None) -> int:
    config.load_env_file()
    argv = list(sys.argv[1:] if argv is None else argv)
    parser = _parser()
    if not argv:
        parser.print_help()
        return 0
    if argv[0] not in COMMANDS and argv[0] not in ("-h", "--help", "--version"):
        argv.insert(0, "estimate")  # "drivewell A B ..." is short for "drivewell estimate A B ..."
    argv = _prepare_argv(argv, parser)
    args = parser.parse_args(argv)
    if hasattr(args, "stops"):
        args.stops = [s.strip() for s in args.stops]
    try:
        if getattr(args, "config", None) or getattr(args, "stops_file", None) or getattr(args, "from_url", None) or getattr(args, "trip", None):
            args = _with_files(argv, args)
        return args.func(args)
    except VehicleLookupError as e:
        print(f"error: {e}", file=sys.stderr)
        if e.choices:
            print("choices:", file=sys.stderr)
            for c in e.choices[:40]:
                print(f"  {c}", file=sys.stderr)
            if len(e.choices) > 40:
                print(f"  ... and {len(e.choices) - 40} more", file=sys.stderr)
        return 2
    except (GeoError, http.FetchError, ValueError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="drivewell", description="Estimate the fuel cost of a road trip.")
    p.add_argument("--version", action="version", version=f"drivewell {__version__}")
    sub = p.add_subparsers(dest="command", required=True)

    e = sub.add_parser("estimate", help="estimate a trip (the default command)",
                       description="Estimate a trip's fuel use and cost. Stops are place names, addresses or lat,lon. "
                                   "Bare numbers in --distance/--max-speed/weights use --units (us or metric).")
    _trip_options(e)
    e.set_defaults(func=_estimate)
    cmp = sub.add_parser("compare", help="the same trip with several cars, side by side",
                         description="Compare cars on one trip: cost, CO2, time and stops for fuel or charging. The first car is yours; options like "
                                     "--tank belong to it. The order of the stops stays as given.")
    _trip_options(cmp, several=True)
    cmp.set_defaults(func=_compare)

    g = sub.add_parser("config", help="check a trip file or a list of stops, or convert it to TOML, YAML or JSON")
    g.add_argument("file", help="a trip file (TOML, YAML, JSON) or a list of stops (CSV, TOML, YAML, JSON, GPX, KML, KMZ, plain text)")
    g.add_argument("--to", choices=files.FORMATS, help="the format to write (default: from the name given with -o, else TOML)")
    g.add_argument("-o", "--output", metavar="FILE", help="write it here instead of showing it")
    g.set_defaults(func=_config)

    dm = sub.add_parser("demo", help="try example road trips from around the world",
                        description="List bundled example trips, view a saved snapshot offline (--snapshot), "
                                    "save its trip file (--save-config), or run it live.")
    dm.add_argument("id", nargs="?", help="demo id to run or inspect (default: list all demos)")
    dm.add_argument("--snapshot", action="store_true", help="show the bundled offline snapshot instead of running live")
    dm.add_argument("--json", action="store_true", help="print the result as JSON")
    dm.add_argument("--save-config", metavar="FILE", help="save the demo's trip file (.toml, .yaml or .json)")
    dm.set_defaults(func=_demo)

    tr = sub.add_parser("trips", help="browse and search the global road trips library",
                        description="Search scenic road trips worldwide or inspect one route by id. "
                                    "Use 'drivewell estimate --trip ID' (or 'drivewell compare --trip ID') to estimate a route.")
    tr.add_argument("id", nargs="?", help="road trip id to inspect (default: list or search routes)")
    tr.add_argument("--search", "-q", dest="search", default="", metavar="Q", help="search text across title, stops, countries, themes and notes")
    tr.add_argument("--region", choices=tuple(roadtrips.REGIONS), help="filter by region")
    tr.add_argument("--season", choices=tuple(roadtrips.SEASONS), help="filter by best season")
    tr.add_argument("--theme", choices=tuple(roadtrips.THEMES), help="filter by scenic theme")
    tr.add_argument("--mode", choices=tuple(roadtrips.MODES), help="filter by travel mode (driving or cycling)")
    tr.add_argument("--days", choices=(*roadtrips.LENGTH_BUCKETS, "week+"), help="filter by trip length")
    tr.add_argument("--ev", choices=tuple(roadtrips.EV_LEVELS), help="filter by EV fast-charging readiness")
    tr.add_argument("--country", metavar="CC", help="filter by 2-letter ISO country code, e.g. US, NO, JP")
    tr.add_argument("--min-rating", type=float, metavar="N", help="minimum editorial rating (4.0, 4.5 or 5.0)")
    tr.add_argument("--sort", choices=roadtrips.SORT_OPTIONS, default="rating", help="sort order (default: rating)")
    tr.add_argument("--limit", type=int, metavar="N", help="maximum number of routes to show")
    tr.add_argument("--offset", type=int, default=0, metavar="N", help="skip the first N matching routes (default: 0)")
    tr.add_argument("--units", choices=("us", "metric"), default="metric", help="distance units (default: metric)")
    tr.add_argument("--json", action="store_true", help="print the result as JSON")
    tr.set_defaults(func=_trips)

    ex = sub.add_parser("explain", help="explain Drive Well's inputs, physics models, and result fields")
    ex.add_argument("topic", nargs="?", help="topic id (default: list all topics)")
    ex_fmt = ex.add_mutually_exclusive_group()
    ex_fmt.add_argument("--json", action="store_true", help="print as JSON")
    ex_fmt.add_argument("--markdown", action="store_true", help="print as Markdown")
    ex.set_defaults(func=_explain)

    xp = sub.add_parser("explore", help="offline interactive physics & emissions labs (speed, temp, charging, towing, grid, cycling)")
    xp.add_argument("--units", choices=("us", "metric"), default=None, help="unit system (default: metric)")
    xp.add_argument("--json", action="store_true", default=False, help="print the result as JSON")
    xsub = xp.add_subparsers(dest="lab", required=True)

    def _add_explore_common(sp: argparse.ArgumentParser) -> None:
        sp.add_argument("--units", choices=("us", "metric"), default=argparse.SUPPRESS, help="unit system (default: metric)")
        sp.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="print the result as JSON")
        sp.set_defaults(func=_explore_cmd)

    xs = xsub.add_parser("speed", help="cruising speed vs. cost, CO2 and time")
    xs.add_argument("--vehicle", choices=("gas", "hybrid", "ev", "truck"), help="vehicle type (default: gas)")
    xs.add_argument("--speed", type=float, help="selected cruising speed (mph or km/h)")
    xs.add_argument("--distance", type=float, help="highway distance (mi or km)")
    xs.add_argument("--price", type=float, help="fuel or electricity unit price")
    xs.add_argument("--currency", help="currency code, e.g. USD or EUR")
    xs.add_argument("--grid-g-per-kwh", type=float, help="EV electricity carbon intensity (g CO2e/kWh)")
    _add_explore_common(xs)

    xt = xsub.add_parser("temp", help="outside temperature and short-trip cold starts")
    xt.add_argument("--temp", type=float, help="outside temperature (°F for us, °C for metric)")
    xt.add_argument("--temp-c", type=float, help="outside temperature in °C")
    xt.add_argument("--trip-distance", "--distance", dest="trip_distance", type=float, help="distance of each trip (mi or km)")
    xt.add_argument("--trips", type=int, help="number of cold-start trips (default: 5)")
    _add_explore_common(xt)

    xc = xsub.add_parser("charging", help="EV DC fast-charging taper curve (10-80%% vs 10-100%%)")
    xc.add_argument("--start-pct", type=float, help="starting state of charge %% (default: 10)")
    xc.add_argument("--target-pct", type=float, help="target state of charge %% (default: 80)")
    xc.add_argument("--car-kw", type=float, help="car peak DC fast-charging power in kW")
    xc.add_argument("--charger-kw", type=float, help="charger power rating in kW")
    xc.add_argument("--battery-kwh", type=float, help="usable battery capacity in kWh (default: 75)")
    _add_explore_common(xc)

    xw = xsub.add_parser("towing", help="hills, regenerative braking, towing, wind and rain")
    xw.add_argument("--grade", dest="grade_pct", type=float, help="round-trip hill grade %% (0-8, default: 4)")
    xw.add_argument("--trailer", choices=("none", *towing.DRAG), help="trailer type (default: none)")
    xw.add_argument("--trailer-weight", type=float, help="loaded trailer weight (lb for us, kg for metric)")
    xw.add_argument("--headwind", type=float, help="headwind speed (negative for tailwind; mph or km/h)")
    xw.add_argument("--rain", action="store_true", help="include wet-road rolling resistance")
    xw.add_argument("--speed", type=float, help="cruising speed (mph or km/h)")
    xw.add_argument("--distance", type=float, help="distance (mi or km)")
    xw.add_argument("--fuel-price", type=float, help="gasoline price per gal or L")
    xw.add_argument("--kwh-price", type=float, help="electricity price per kWh")
    xw.add_argument("--currency", help="currency code, e.g. USD or EUR")
    _add_explore_common(xw)

    xg = xsub.add_parser("grid", help="electricity grid CO2 and when an EV beats a hybrid")
    xg.add_argument("--country", help="country or US state code, e.g. NO, FR, US-CA, DE, US, AU, PL")
    xg.add_argument("--grid-g-per-kwh", "--grid", dest="grid_g_per_kwh", type=float, help="custom grid intensity (g CO2e/kWh)")
    xg.add_argument("--gas-mpg", type=float, help="gasoline car MPG")
    xg.add_argument("--hybrid-mpg", type=float, help="hybrid car MPG")
    xg.add_argument("--ev-kwh-per-100mi", type=float, help="EV consumption in kWh/100 mi")
    xg.add_argument("--gas-l100km", type=float, help="gasoline car L/100 km")
    xg.add_argument("--hybrid-l100km", type=float, help="hybrid car L/100 km")
    xg.add_argument("--ev-kwh-per-100km", type=float, help="EV consumption in kWh/100 km")
    _add_explore_common(xg)

    xy = xsub.add_parser("cycling", help="cycling aerodynamics, physiology, energy, snacks and CO2 vs a gas car")
    xy.add_argument("--distance", type=float, help="ride distance (km for metric, mi for us)")
    xy.add_argument("--distance-km", type=float, help="ride distance in km (10-200)")
    xy.add_argument("--climb", type=float, help="elevation climbed (m for metric, ft for us)")
    xy.add_argument("--climb-m", type=float, help="elevation climbed in m (0-2500)")
    xy.add_argument("--wind", "--headwind", dest="wind", type=float, help="headwind speed, negative for tailwind (km/h for metric, mph for us)")
    xy.add_argument("--wind-kmh", type=float, help="headwind speed in km/h (-30 to +40)")
    xy.add_argument("--altitude", type=float, help="ride altitude (m for metric, ft for us; default: 0)")
    xy.add_argument("--altitude-m", type=float, help="ride altitude in m (0-4000)")
    xy.add_argument("--temp", type=float, help="outside temperature (°C for metric, °F for us; default: 20 °C / 68 °F)")
    xy.add_argument("--temp-c", type=float, help="outside temperature in °C (0-40)")
    xy.add_argument("--humidity", dest="humidity_pct", type=float, help="relative humidity %% (20-95, default: 50)")
    xy.add_argument("--intake", dest="intake_g_per_hr", type=float, help="on-bike carbohydrate intake in g/h (0-90, default: 30)")
    xy.add_argument("--max-grade", dest="max_grade_pct", type=float, help="steepest sustained climb grade %% for gearing check (2-20, default: 8)")
    xy.add_argument("--rider-weight", type=float, help="rider weight (kg for metric, lb for us; default: 75 kg / 165 lb)")
    xy.add_argument("--rider-weight-kg", type=float, help="rider weight in kg (45-130)")
    xy.add_argument("--bike-weight", type=float, help="bicycle weight (kg for metric, lb for us; default: 9.5 kg / 21 lb)")
    xy.add_argument("--bike-weight-kg", type=float, help="bicycle weight in kg (6.5-22.0)")
    xy.add_argument("--weight", type=float, help="legacy combined rider + bike weight (kg for metric, lb for us)")
    xy.add_argument("--weight-kg", type=float, help="legacy combined rider + bike weight in kg (55-152)")
    xy.add_argument("--bike-type", dest="bike_aero", choices=("aero", "road", "gravel", "touring"), help="bicycle type (default: road)")
    xy.add_argument("--position", choices=("aero_bars", "drops", "hoods", "upright"), help="riding posture (default: hoods)")
    xy.add_argument("--clothing", choices=("skinsuit", "fitted_kit", "casual", "jacket"), help="cycling clothing (default: fitted_kit)")
    xy.add_argument("--helmet", choices=("tt_helmet", "aero_road", "standard", "commuter"), help="helmet style (default: standard)")
    xy.add_argument("--vo2-max", type=float, help="rider VO2 max in mL/kg/min (28-85, default: 48)")
    xy.add_argument("--resting-hr", type=float, help="resting heart rate in bpm (38-90, default: 58)")
    xy.add_argument("--max-hr", type=float, help="maximum heart rate in bpm (140-215, default: 185)")
    xy.add_argument("--zone", type=int, choices=(1, 2, 3, 4, 5), help="effort zone 1-5 (default: 2)")
    xy.add_argument("--carb-price", type=float, help="carb snack cost per 100 kcal in active currency (default: 0.42 EUR for metric, 0.45 USD for us)")
    xy.add_argument("--currency", help="currency code (default: EUR for metric, USD for us)")
    _add_explore_common(xy)

    v = sub.add_parser("vehicles", help="search or browse the cars with ratings",
                       description="drivewell vehicles -> years; octavia -> cars with that name; 2020 -> makes; 2020 Honda -> models; 2020 Honda Civic 4Dr -> variants")
    v.add_argument("year", nargs="?", metavar="YEAR|NAME", help="a model year, or part of a car's name (default: list years)")
    v.add_argument("make", nargs="?", help="vehicle make (with a year)")
    v.add_argument("model", nargs="*", help="vehicle model (with a year and make)")
    v.set_defaults(func=_vehicles)

    sub.add_parser("presets", help="vehicle types without catalogue data (trucks, vans, RVs, motorcycles, scooters, bicycles)").set_defaults(func=_presets)
    f = sub.add_parser("fuels", help="fuel grades sold in a country, with octane and blends")
    f.add_argument("country", nargs="?", help="ISO country code, e.g. US, DE, JP (default: list countries)")
    f.add_argument("--fuel", choices=fuels.FUEL_CHOICES, help="what your car needs: shows which grades suit it")
    f.add_argument("--home", metavar="CC", help="compare with this country's grades (default: your system's region)")
    f.set_defaults(func=_fuels)
    s = sub.add_parser("sources", help="the data sources and methods used, with links")
    s.add_argument("--markdown", action="store_true")
    s.set_defaults(func=_sources)

    d = sub.add_parser("data", help="refresh or inspect downloaded data")
    dsub = d.add_subparsers(dest="action", required=True)
    du = dsub.add_parser("update", help="refresh data past its freshness window (for a daily schedule)")
    du.add_argument("sources", nargs="*", help=f"some of: {', '.join(update.SOURCES)} (default: all)")
    du.add_argument("--force", action="store_true", help="refresh even if fresh")
    du.set_defaults(func=_data_update)
    dsub.add_parser("status", help="when each source last updated").set_defaults(func=_data_status)

    c = sub.add_parser("check", help="test every online service and key Drive Well uses (keys are never shown)")
    c.set_defaults(func=lambda a: check.run())

    w = sub.add_parser("serve", help="run the web page")
    w.add_argument("--host", default=None, help="address to bind (default: DRIVEWELL_HOST or 127.0.0.1)")
    w.add_argument("--port", type=int, default=None, help="port to listen on (default: DRIVEWELL_PORT, PORT, or 8000)")
    w.add_argument("--no-open", action="store_true", help="don't open the page in your browser")
    w.set_defaults(func=lambda a: web.serve(a.host, a.port, not a.no_open))
    sub.add_parser("mcp", help="run as an MCP server over standard input and output").set_defaults(func=lambda a: mcp.serve())
    return p


def choices() -> dict[str, tuple]:
    """The estimate options that only take certain values."""
    return {a.dest: tuple(a.choices) for a in estimate_actions() if a.choices}


def estimate_actions() -> list[argparse.Action]:
    sub = next(a for a in _parser()._actions if isinstance(a, argparse._SubParsersAction))
    return [a for a in sub.choices["estimate"]._actions if a.dest != "help"]


def _trip_options(e: argparse.ArgumentParser, several: bool = False) -> None:
    """The options of 'estimate', and of 'compare' (several cars)."""
    e.add_argument("stops", nargs="*", metavar="STOP", help="start, any stops in order, then destination")
    f = e.add_argument_group("files")
    f.add_argument("--config", metavar="FILE", help="take the trip from a file (TOML, YAML or JSON); options given here go over the file's")
    f.add_argument("--stops-file", metavar="FILE", help="take the stops from a list (CSV, TOML, YAML, JSON, GeoJSON, GPX, KML, KMZ or plain text), start first")
    f.add_argument("--from-url", metavar="URL", help="import stops from a Google Maps or Apple Maps link")
    f.add_argument("--trip", metavar="ID", help="load a road trip from the library (see 'drivewell trips')")
    f.add_argument("--season-date", action="store_true",
                   help="with --trip, set departure to the route's suggested best-season month (unless --depart is also given)")
    f.add_argument("--save-config", metavar="FILE", help="save this trip's settings to a file (.toml, .yaml or .json); keys are never saved")
    car = e.add_argument_group("vehicle")
    if several:
        car.add_argument("--car", action="append", default=[], metavar="CAR[;SETTING=VALUE]",
                         help="repeat for each car, yours first: '2020 Honda Civic 4Dr', with settings if needed, '2020 Honda Civic 4Dr; option=2; adjust=-8', "
                              f"or 'l100km=7; name=Old van'. Settings: {', '.join(files.CAR_FIELDS[1:])}")
        own = car
        e.set_defaults(**dict.fromkeys((*CAR_OPTIONS[1:], "fuel")), adjust=0.0)
    else:
        own = _car_options(e, car)
    own.add_argument("--grade", action="append", default=[], metavar="GRADE",
                     help="local grade to buy, by id or name, e.g. DE-plus; repeat for other countries (see 'drivewell fuels COUNTRY')")
    own.add_argument("--home", metavar="CC", help="compare fuel grades with this country's (default: your system's region, else where you start)")
    rt = e.add_argument_group("route and driving")
    rt.add_argument("--round-trip", action="store_true", help="drive back to the start at the end")
    rt.add_argument("--no-round-trip", "--one-way", action="store_false", dest="round_trip", default=argparse.SUPPRESS,
                    help="one-way trip (overrides --round-trip from a trip file)")
    if not several:
        rt.add_argument("--optimize-stops", choices=tuple(optimize.GOALS), metavar="GOAL",
                        help=f"after the estimate, look for a better order for your stops: {', '.join(optimize.GOALS)}. The start and the end stay "
                             f"(a round trip ends at the start); up to {optimize.MAX_STOPS} stops")
    rt.add_argument("--stop-time", action="append", default=[], metavar="[STOP=]TIME",
                    help="time spent at each stop, e.g. 45min, or at one: '2=2h' (the start is 1) or 'Calgary=1h30'; "
                         "it moves the rest of the trip to a later hour; repeat for more")
    rt.add_argument("--no-ferries", action="store_true", help="avoid ferries wherever there is another way")
    rt.add_argument("--ferries", action="store_false", dest="no_ferries", default=argparse.SUPPRESS,
                    help="allow ferries (overrides --no-ferries from a trip file)")
    rt.add_argument("--distance", help="trip distance, e.g. 412mi or 660km (scales the route, or replaces it)")
    rt.add_argument("--country", help="country[-region] for a --distance trip with no stops, e.g. US-CA or DE")
    rt.add_argument("--traffic", choices=traffic.LEVELS, help="traffic level in towns and cities")
    rt.add_argument("--depart", help="departure, local time at the start, e.g. '2026-12-12 07:30' "
                                     "(sets traffic by time of day, and makes the weather hour by hour)")
    rt.add_argument("--return-depart", metavar="HH:MM",
                    help="return departure time for a round trip, e.g. '17:30' (drives return traffic, weather and cold starts)")
    rt.add_argument("--max-speed", help="your top cruising speed, e.g. 65mph or 110kmh")
    rt.add_argument("--temp", metavar="weather|mild|TEMP",
                    help="'weather' (the default) looks it up along the way, with wind and rain, hour by hour with --depart; "
                         "'mild' assumes mild, dry weather; or give the outside temperature, e.g. 20F or -5C")
    rt.add_argument("--temp-model", choices=("on", "off"), default="on",
                    help="off: no adjustment for temperature, cold starts and short trips")
    rt.add_argument("--cold-starts", type=int, metavar="N",
                    help="how many times the engine starts cold (default 1, or 2 for a round trip; 0 = already warm); "
                         "with --distance, N equal short trips")
    rt.add_argument("--router", choices=("valhalla", "osrm", "ors"),
                    help="routing service to use (default: ors when DRIVEWELL_ORS_KEY is set, else valhalla)")
    rt.add_argument("--hills", choices=("on", "off"), default="on", help="off: assume a level road (default: look up the route's heights)")
    rt.add_argument("--speed-model", choices=("on", "off"), default="on",
                    help="off: one rated figure for the whole trip (see --basis)")
    rt.add_argument("--basis", choices=("combined", "highway", "city"), default="combined",
                    help="which rated figure to use when --speed-model is off (default: combined)")
    tow = e.add_argument_group("load, towing and trucks")
    tow.add_argument("--passengers", type=int, metavar="N",
                     help="total people in the vehicle including the driver (default: 1; fuel weight is always included from tank settings)")
    tow.add_argument("--passenger-weight", metavar="QTY",
                     help="average weight per person, e.g. 75kg, 165lb or 12st (default: 75kg)")
    tow.add_argument("--cargo", metavar="QTY",
                     help="luggage or cargo weight, e.g. 40kg, 90lb or 6st (default: 0)")
    tow.add_argument("--payload", metavar="QTY",
                     help="flat total load in addition to vehicle curb weight and fuel, e.g. 250kg, 550lb or 39st (alternative to --passengers and --cargo)")
    tow.add_argument("--trailer", choices=tuple(towing.DRAG), help="trailer type")
    tow.add_argument("--trailer-weight", help="loaded trailer weight, e.g. 3500lb, 1600kg or 250st")
    tow.add_argument("--vehicle-weight", help="your vehicle's weight, e.g. 1600kg or 3500lb (default: typical for its class)")
    tow.add_argument("--truck-height", help="for truck routing, e.g. 13.5ft or 4.1m")
    tow.add_argument("--truck-length", help="for truck routing, e.g. 53ft or 16.5m")
    tow.add_argument("--truck-weight", help="gross weight, e.g. 36t or 80000lb")
    tow.add_argument("--axles", type=int, help="number of axles, for truck routing")
    com = e.add_argument_group("commuting cost")
    com.add_argument("--commute", metavar="N/PERIOD",
                     help="recurring commute schedule, e.g. 5/week, 20/month or 240/year (defaults to round-trip commutes)")
    com.add_argument("--commute-weekends", type=int, metavar="N",
                     help="how many trips in --commute fall on weekends (default: 0, or auto-minimum when trips exceed weekdays)")
    com.add_argument("--commute-depart", metavar="HH:MM",
                     help="outbound commute departure time, e.g. 08:00 (default: --depart time, else 08:00)")
    com.add_argument("--commute-one-way", action="store_true",
                     help="count each commute trip as one-way instead of a round trip")
    com.add_argument("--commute-weeks", type=int, metavar="N",
                     help="working weeks per year for weekly/annual conversion (default: 52, e.g. 48 for vacation)")
    com.add_argument("--commute-month", metavar="YYYY-MM",
                     help="anchor a monthly commute schedule to a specific month's weather, e.g. 2026-01")
    com.add_argument("--commute-dates", metavar="DATES",
                     help="specific calendar dates, ranges or weekday filters, e.g. '2026-12-16,2026-12-18' or '2026-01-05..2026-01-30:mon,wed,fri'")
    com.add_argument("--commute-exclude", metavar="DATES",
                     help="dates or ranges to exclude from --commute-dates (e.g. holidays)")
    com.add_argument("--commute-seasonal", choices=("on", "off"), default="on",
                     help="use 12-month ERA5 seasonal / calendar-date weather for commuting (default: on)")
    com.add_argument("--summer-price-adjust", type=float, metavar="PCT",
                     help="optional percentage adjustment on fuel/electricity prices in summer months (May-Sep north, Nov-Mar south; default: 0, off)")
    tank = e.add_argument_group("tank, fill-ups and charging (amounts: auto, full, 3/4, 1/2 tank, 50%, 40L, 10gal, 8impgal; 'to 3/4' fills up to)")
    tank.add_argument("--tank", help="tank size, e.g. 55L, 14.5gal, 75kWh (default: typical for the class)")
    tank.add_argument("--battery-health", metavar="PCT", help="electric: capacity left in an older battery, e.g. 90%%")
    tank.add_argument("--charge-to", metavar="LEVEL", help="electric: highest level at suggested charging stops (default: 80%%, or full where chargers are far apart)")
    tank.add_argument("--charge-kw", type=float, metavar="KW", help="electric: your car's highest fast-charging power (default: from the car)")
    tank.add_argument("--start-charge", metavar="PCT", help="plug-in hybrid: battery charge at the start, e.g. 100%% (default) or 0")
    tank.add_argument("--start-fuel", default="full", help="fuel at the start (default: full)")
    tank.add_argument("--reserve", default="1/8", help="never plan below this (default: 1/8 tank)")
    if not several:
        tank.add_argument("--fill", "--charge-at", action="append", default=[], metavar="WHERE[=AMOUNT][;KW]",
                          help="where you'll fill up or charge; repeat for more. WHERE is an address or place, 'station N' from --stations, "
                               "'stop N', 'start' or a distance like 300km. Without AMOUNT (or with auto) it takes enough for the rest of the trip. "
                               "KW is the charger's speed. E.g. 'Hartford, CT', 'station 12=to 80%%;150kW', '300km=40L'")
        tank.add_argument("--stations", metavar="all|WHERE", help="list the stations along the route, numbered for --fill: all of them, "
                                                                  "or those near a place or distance (e.g. 120mi)")
    tank.add_argument("--min-charger-kw", type=float, metavar="KW", help="electric: suggest only chargers at least this fast, where there are enough")
    if not several:
        tank.add_argument("--no-suggest", action="store_true", help="use only your own --fill stops; suggest none")
        tank.add_argument("--suggest", action="store_false", dest="no_suggest", default=argparse.SUPPRESS,
                          help="suggest fill-up or charging stops (overrides --no-suggest from a trip file)")
    tank.add_argument("--no-stations", action="store_true", help="don't look up real stations (suggest by distance)")
    pr = e.add_argument_group("price and output")
    pr.add_argument("--price", help="your fuel price for the whole trip, in any currency and unit (L, gal, impgal or kWh), e.g. '1.65 CAD/L'. A bare "
                                    "number is in --currency, per gallon with US units, per litre with metric or per kWh for an electric car")
    pr.add_argument("--price-for", action="append", default=[], metavar="CC[-REGION]=PRICE",
                    help="your price for one country or region, e.g. 'DE=1.79 EUR/L', 'US-CA=4.89 USD/gal' or, for charging at home, 'CA=0.12 CAD/kWh'; repeat "
                         "for more. Add the fuel when cars on different fuels are compared: 'DE=1.69 EUR/L diesel'. A bare number is in the country's currency, per gallon in the US and per litre elsewhere, or per kWh for an electric car. "
                         "ALL=PRICE is for the whole trip")
    pr.add_argument("--charge-price", metavar="PRICE",
                    help="electric: price per kWh at public fast chargers, e.g. 0.59 or '0.59 EUR' (default: the country's average); "
                         "plug-in hybrid: what charging the battery cost per kWh")
    pr.add_argument("--charge-price-for", action="append", default=[], metavar="CC[-REGION]=PRICE",
                    help="electric: the same for one country or region, e.g. 'FR=0.45 EUR'")
    pr.add_argument("--tolls", type=float, metavar="AMOUNT", help="what you'll pay in tolls on the whole trip (not looked up), in --currency")
    pr.add_argument("--ferry-fare", type=float, metavar="AMOUNT", help="fare for each ferry crossing (not looked up), in --currency")
    pr.add_argument("--ferry-co2", type=float, metavar="KG", help="the ship's CO2e for your car and passengers, in kg for each crossing (not looked up)")
    pr.add_argument("--ferry-wait", metavar="TIME", help="time at the terminal before each crossing, e.g. 45min")
    pr.add_argument("--grid-co2", action="append", default=[], metavar="[CC[-REGION]=]G",
                    help="electricity's CO2e in g per kWh at the charger, everywhere or for one country or region, e.g. 350 or CA-BC=15")
    pr.add_argument("--currency", help="show costs in this currency, e.g. EUR (default: start country's)")
    pr.add_argument("--units", choices=("us", "metric"), help="unit system (default: metric)")
    pr.add_argument("--eia-key", help="EIA API key (default: EIA_API_KEY, else EIA's shared DEMO_KEY)")
    if not several:
        pr.add_argument("--links", action="store_true", help="print navigation links (Google Maps, Apple Maps, Waze, ABRP, PlugShare, OpenStreetMap)")
        pr.add_argument("--export", action="append", default=[], metavar="FMT:PATH",
                        help="export the result to a file (gpx, kml, ics or summary), e.g. --export gpx:trip.gpx; repeat for more")
    pr.add_argument("--json", action="store_true", help="print the result as JSON")

def _car_options(e: argparse.ArgumentParser, car):
    car.add_argument("--car", help="year, make and model, e.g. '2020 Honda Civic 4Dr' or '2018 Skoda Octavia' ('drivewell vehicles NAME' searches)")
    car.add_argument("--vehicle-id", help="car id from 'drivewell vehicles', instead of --car")
    car.add_argument("--year", type=int, help="model year (with --make, instead of --car)")
    car.add_argument("--make", help="vehicle make, e.g. Honda (with --year, instead of --car)")
    car.add_argument("--model", help="vehicle model, e.g. 'Civic 4Dr' (with --year and --make)")
    car.add_argument("--option", help="variant: its number from 'drivewell vehicles' or part of its text")
    car.add_argument("--preset", help="a vehicle type the catalogues don't cover; see 'drivewell presets'")
    own = e.add_argument_group("fuel economy (alone, or to replace the looked-up figure)")
    own.add_argument("--mpg", type=float, help="US miles per gallon (combined)")
    own.add_argument("--mpg-imp", type=float, help="imperial (UK) miles per gallon")
    own.add_argument("--l100km", type=float, help="litres per 100 km")
    own.add_argument("--kwh100km", type=float, help="kWh per 100 km (electric)")
    own.add_argument("--adjust", type=float, default=0.0, metavar="PCT",
                     help="your car vs. its rating, e.g. -8 for 8%% worse fuel economy")
    own.add_argument("--fuel", choices=fuels.FUEL_CHOICES, help="fuel the car needs (default: from the vehicle)")
    return own




def _epa_economy(vehicle: vehicles.Vehicle, manual: dict, notes: list[str], start_charge: float = 1.0):
    econ = economy.from_vehicle(vehicle)
    if vehicle.copy_date:
        notes.append("fueleconomy.gov can't be reached right now; the rating comes from Drive Well's built-in copy of EPA's data")
    if vehicle.year < 1984 and econ.fuel == "regular":
        notes.append("EPA's files for these years don't say which gasoline grade a car needs; regular is assumed (--fuel premium to change it)")
    if manual and vehicle.year < 2008:
        notes.append("if your figure is from the original window sticker, it used an older test that reads higher than today's; "
                     "a figure you measured yourself is fine as it is")
    if vehicle.kind == "Plug-in Hybrid":
        if not econ.plug:
            notes.append("plug-in hybrid: EPA's data has no battery figures for it here, so this assumes gasoline only")
        elif start_charge > 0:
            notes.append("the battery is charged once, before the trip (--start-charge 0 if it's empty), and isn't recharged on the way; "
                         "some plug-in hybrids also use a little fuel while running on the battery")
    if manual:
        econ = economy.override(econ, economy.manual(**manual, fuel=None if econ.kind == "electric" else econ.fuel))
    return econ


def build_request(args: argparse.Namespace) -> trip.TripRequest:
    """Turn estimate arguments into a TripRequest (shared shape with the web API)."""
    units = args.units
    if (args.year or args.model) and not (args.car or args.make):
        which = " and ".join(x for x, v in (("--year", args.year), ("--model", args.model)) if v)
        raise fault(ValueError(f"{which} needs --make (or use --car, e.g. --car '2020 Honda Civic')"), field="car")
    start_charge = _percent(args.start_charge, "--start-charge", 0.0) if args.start_charge not in (None, "") else 1.0
    manual = {k: getattr(args, k) for k in ("mpg", "mpg_imp", "l100km", "kwh100km") if getattr(args, k) is not None}
    notes: list[str] = []
    label, truck, vehicle = None, None, None
    preset_id = args.preset
    if not preset_id and getattr(args, "vehicle_id", None) in ("bicycle", "preset:bicycle"):
        preset_id = "bicycle"
    elif not preset_id and args.car and not args.make and presets.match_bicycle(args.car):
        preset_id = "bicycle"
    elif not preset_id and args.car and not args.make:
        preset_id = presets.match_two_wheeler(args.car)
    if preset_id:
        with about("car"):
            p = presets.get(preset_id)
        econ, label = economy.from_preset(p), p.label
        if p.heavy:
            truck = TruckSpec(p.height_m, p.width_m, p.length_m, p.weight_kg / 1000, p.axles)
        if manual:
            econ = economy.override(econ, economy.manual(**manual, fuel=p.fuel))
    elif getattr(args, "vehicle_id", None) and not args.option:
        with about("car"):
            try:
                vehicle = vehicles.get_vehicle(str(args.vehicle_id), getattr(args, "variant", "") or "")
            except VehicleLookupError:
                if not args.car:
                    raise
                vehicle, notes = _lookup(args)      # an id from an older list: go by the name
        econ, label = _epa_economy(vehicle, manual, notes, start_charge), vehicle.label()
    elif args.car or args.make or getattr(args, "vehicle_id", None):
        with about("car"):
            lookup_args = args
            if not (args.car or args.make):
                base_v = vehicles.get_vehicle(str(args.vehicle_id), getattr(args, "variant", "") or "")
                lookup_args = argparse.Namespace(**{**vars(args), "car": f"{base_v.year} {base_v.make} {base_v.model}"})
            vehicle, notes = _lookup(lookup_args)
        econ, label = _epa_economy(vehicle, manual, notes, start_charge), vehicle.label()
    elif manual:
        econ = economy.manual(**manual, fuel=args.fuel)
    else:
        raise fault(ValueError("say what you drive: --car, --preset, or a figure like --mpg 30 / --l100km 7"), field="car", short="Choose a car first.")
    if args.adjust:
        with about("adjust"):
            if not -75 <= args.adjust <= 200:
                raise ValueError(f"'{args.adjust:g}': an adjustment must be between -75% and 200%")
            econ = econ.adjusted(args.adjust)
    low, high = (3, 500) if econ.kind == "electric" else (0.5, 250)
    if manual and not low <= econ.combined <= high:
        raise fault(ValueError("that fuel economy isn't possible for a road vehicle: check the figure and its unit"), field=next(iter(manual)))
    weight_explicit = False
    if args.vehicle_weight:
        with about("vehicle_weight"):
            econ = replace(econ, weight_kg=_weight(args.vehicle_weight, units))
            weight_explicit = True
    has_people_args = any(x is not None for x in (args.passengers, args.passenger_weight, args.cargo))
    if args.payload is not None and has_people_args:
        raise fault(ValueError("use either --payload (flat weight) or --passengers/--passenger-weight/--cargo, not both"), field="payload")
    if args.payload is not None:
        with about("payload"):
            payload_kg = parse_quantity(args.payload, "weight", units, allow_zero=True)
            vehicle_load = vload.VehicleLoad(mode="flat", payload_kg=payload_kg)
    else:
        if econ.kind == "bicycle" and (args.passengers is not None or args.passenger_weight is not None):
            raise fault(ValueError("passengers apply to motor vehicles; for a bicycle use --vehicle-weight for rider + bike and --cargo or --payload for gear"), field="passengers")
        pax = args.passengers if args.passengers is not None else vload.REF_PASSENGERS
        if econ.two_wheeler and pax > 2:
            raise fault(ValueError("motorcycles and scooters carry at most 2 people (rider and passenger)"), field="passengers")
        with about("passenger_weight"):
            pax_kg = parse_quantity(args.passenger_weight, "weight", units) if args.passenger_weight is not None else vload.DEFAULT_PASSENGER_KG
        with about("cargo"):
            cargo_kg = parse_quantity(args.cargo, "weight", units, allow_zero=True) if args.cargo is not None else 0.0
        vehicle_load = vload.VehicleLoad(mode="people", passengers=pax, passenger_kg=pax_kg, cargo_kg=cargo_kg)
    return_depart = None
    if args.return_depart:
        with about("return_depart"):
            hh, mm = mod_commute.parse_hhmm(args.return_depart, "return_depart")
            return_depart = mod_commute.format_hhmm(hh, mm)
    commute_spec = None
    if args.commute and args.commute_dates:
        raise fault(ValueError("use either --commute (weekly/monthly/annual) or --commute-dates (specific dates), not both"), field="commute")
    if args.commute or args.commute_dates:
        commute_rt = not bool(args.commute_one_way)
        if args.commute_depart:
            hh, mm = mod_commute.parse_hhmm(args.commute_depart, "commute_depart")
            dep_t = mod_commute.format_hhmm(hh, mm)
        elif args.depart:
            try:
                dt_tmp = datetime.fromisoformat(args.depart)
                dep_t = f"{dt_tmp:%H:%M}"
            except ValueError:
                dep_t = mod_commute.DEFAULT_DEPART_TIME
        else:
            dep_t = mod_commute.DEFAULT_DEPART_TIME
        weeks_y = args.commute_weeks if args.commute_weeks is not None else mod_commute.DEFAULT_WEEKS_PER_YEAR
        summer_adj = float(args.summer_price_adjust) if args.summer_price_adjust is not None else 0.0
        if args.commute_dates:
            if args.commute_weekends is not None:
                notes.append("--commute-weekends isn't needed with --commute-dates: weekends are read straight from the calendar")
            dates_list = mod_commute.parse_dates(args.commute_dates, args.commute_exclude or "")
            commute_spec = mod_commute.CommuteSpec(
                mode="dates", depart_time=dep_t, return_time=return_depart, round_trip=commute_rt,
                seasonal=args.commute_seasonal != "off", weeks_per_year=weeks_y,
                dates=dates_list, dates_expr=args.commute_dates, exclude_expr=args.commute_exclude or "",
                summer_price_adjust=summer_adj,
            )
        else:
            c_mode, c_trips = mod_commute.parse_schedule(args.commute)
            commute_spec = mod_commute.CommuteSpec(
                mode=c_mode, trips=c_trips, weekends=args.commute_weekends,
                depart_time=dep_t, return_time=return_depart, round_trip=commute_rt,
                seasonal=args.commute_seasonal != "off", weeks_per_year=weeks_y,
                month=args.commute_month, summer_price_adjust=summer_adj,
            )
    trailer = None
    if args.trailer:
        with about("trailer_weight"):
            if not args.trailer_weight:
                raise fault(ValueError("give --trailer-weight with --trailer"), short="Enter the trailer's loaded weight, e.g. 3500lb or 1600kg.")
            trailer = towing.Trailer(args.trailer, _weight(args.trailer_weight, units))
    elif args.trailer_weight:
        raise fault(ValueError("give --trailer (type) with --trailer-weight"), field="trailer", short="Choose the type of trailer, or clear its weight.")
    if any((args.truck_height, args.truck_length, args.truck_weight, args.axles)):
        base = truck or TruckSpec()
        truck = TruckSpec(
            parse_quantity(args.truck_height, "size", units) if args.truck_height else base.height_m,
            base.width_m,
            parse_quantity(args.truck_length, "size", units) if args.truck_length else base.length_m,
            parse_quantity(args.truck_weight, "weight", units) / 1000 if args.truck_weight else base.weight_t,
            args.axles or base.axles)
    if truck and trailer:
        truck = replace(truck, length_m=(truck.length_m or 0) + towing.LENGTH_M[trailer.kind],
                        weight_t=(truck.weight_t or 0) + trailer.weight_kg / 1000)
    depart = None
    if args.depart:
        with about("depart"):
            try:
                depart = datetime.fromisoformat(args.depart)
            except ValueError:
                raise fault(ValueError(f"can't read --depart '{args.depart}' (use e.g. '2026-12-12 07:30')"), short="That isn't a date and time Drive Well can read.") from None
            if not 1940 <= depart.year <= datetime.now().year + 10:
                raise ValueError(f"the departure is in {depart.year}: check the year")
        if depart.replace(tzinfo=None) < datetime.now() - timedelta(days=1):
            notes.append(Note(f"the departure, {depart:%d %B %Y}, is in the past: that day's weather is used, with today's prices", "depart"))
    temp = (args.temp or "").strip().lower()      # looked up unless you say otherwise
    look_up_weather = temp in ("", "weather")
    with about("max_speed"):
        max_speed = parse_quantity(args.max_speed, "speed", units) if args.max_speed else None
        min_speed = 5 if econ.kind == "bicycle" else 20
        if max_speed is not None and not min_speed <= max_speed <= 300:
            raise ValueError(f"'{args.max_speed}' isn't a possible cruising speed")
    with about("temp"):
        temp_c = parse_temperature(args.temp, units) if temp not in ("", "weather", "mild") else None
    cond = Conditions(traffic=args.traffic, depart=depart, max_speed_kmh=max_speed,
                      trailer=trailer, speed_model=args.speed_model == "on", basis=args.basis, temp_c=temp_c,
                      temp_model=args.temp_model == "on")
    country, region = None, None
    if args.country:
        country, _, region = args.country.strip().upper().partition("-")
        country = _norm_country(country)
        region = region or None
    with about("price"):
        price = prices.own(args.price) if args.price not in (None, "") else None
    region_prices, power_prices = {}, {}
    with about("price_for"):
        for item in args.price_for:      # one place can have both: for the fuel and for the electricity
            for place, mine in prices.own_by_place([item], "--price-for").items():
                (power_prices if mine.unit == "kWh" else region_prices)[place] = mine
    with about("charge_price_for"):
        charge_price = prices.own(args.charge_price) if args.charge_price not in (None, "") else None
        charge_prices = prices.own_by_place(args.charge_price_for, "--charge-price-for")
        for place, p in (*charge_prices.items(), *([(prices.EVERYWHERE, charge_price)] if charge_price else [])):
            if p.unit not in (None, "kWh"):
                raise fault(ValueError("charging prices are per kWh"), place=place)
    if price and price.unit == "kWh" and econ.kind != "electric":      # a plug-in hybrid's electricity
        power_prices.setdefault(prices.EVERYWHERE, price)
        price = None
    fills = []
    for i, item in enumerate(args.fill):
        with about("fill", fill=i):
            fills.append(_fill(item))
    grid = {}
    for item in args.grid_co2:
        key, _, value = item.rpartition("=")
        grid[_norm_place(key) if key.strip() else ""] = _not_negative(value, "--grid-co2")
    distance = tank = battery_health = None
    if args.distance:
        with about("distance"):
            distance = parse_quantity(args.distance, "distance", units)
    if args.tank:
        with about("tank"):
            size = re.fullmatch(r"\s*\d+(\.\d+)?\s*", str(args.tank)) is None and volume.parse(str(args.tank)) or None
            if size is None or not size.litres:
                ex = "1500kcal" if econ.kind == "bicycle" else ("75kWh" if econ.kind == "electric" else "55L or 14gal")
                raise ValueError(f"'{args.tank}' isn't a size: give it with a unit, e.g. {ex}")
            t_low = str(args.tank).lower()
            if econ.kind == "bicycle":
                if "kcal" not in t_low and "cal" not in t_low:
                    raise ValueError(f"'{args.tank}': give the cyclist's glycogen capacity in kcal, e.g. 1500kcal")
            elif ("kcal" in t_low or "cal" in t_low) or ("kwh" in t_low) != (econ.kind == "electric"):
                raise ValueError(f"'{args.tank}': give " + ("the battery's size in kWh, e.g. 75kWh" if econ.kind == "electric" else "the fuel tank's size in litres or gallons, e.g. 55L or 14gal"))
            tank = size.litres
    if args.battery_health:
        battery_health = _percent(args.battery_health, "--battery-health")
    with about("start_fuel"):
        start_fuel = volume.parse(args.start_fuel)
    with about("reserve"):
        reserve = volume.parse(args.reserve)
    raw_home = (args.home or "").strip()
    home = None if raw_home.lower() == "start" else (_norm_country(raw_home) if raw_home else _system_region())
    return trip.TripRequest(
        stop_hours=_stop_hours(args, notes), ferries=not args.no_ferries, tolls=_not_negative(args.tolls, "--tolls"),
        ferry_fare=_not_negative(args.ferry_fare, "--ferry-fare"), ferry_co2_kg=_not_negative(args.ferry_co2, "--ferry-co2"),
        ferry_wait_h=_hours(args.ferry_wait, "--ferry-wait") if args.ferry_wait else None, grid_co2=grid,
        stops=args.stops, economy=econ, vehicle_label=label, vehicle=vehicle, conditions=cond, price=price, power_prices=power_prices, charge_prices=charge_prices,
        region_prices=region_prices, currency=args.currency, units=units, round_trip=args.round_trip,
        distance_km=distance,
        country=country, region=region, grade=",".join(args.grade) or None, home=home, fuel=args.fuel, eia_key=args.eia_key, truck=truck,
        tank=tank, start_fuel=start_fuel, reserve=reserve, fills=fills, battery_health=battery_health,
        charge_to=_level(args.charge_to) if args.charge_to else None,
        charge_kw=_positive(args.charge_kw, "--charge-kw"), min_charger_kw=_positive(args.min_charger_kw, "--min-charger-kw"), list_stations=bool(args.stations),
        charge_price=charge_price, hills=args.hills == "on", router=args.router,
        start_charge=start_charge,
        cold_starts=args.cold_starts, weather=look_up_weather, weather_default=not temp, suggest_stops=not args.no_suggest, find_stations=not args.no_stations,
        load=vehicle_load, weight_explicit=weight_explicit, return_depart=return_depart, commute=commute_spec, notes=notes)


def _fill(item: str) -> tuple:
    """'WHERE[=AMOUNT][;KW]' -> (where, Amount or None for automatic, charger kW or None)"""
    spot, *options = (x.strip() for x in item.split(";"))
    where, sep, amount = spot.rpartition("=")
    if not sep:
        where, amount = spot, "auto"
    if not where.strip():
        raise ValueError(f"--fill '{item}': say where, e.g. 'Hartford, CT', 'station 12=full' or '300km=40L'")
    kw = None
    for option in filter(None, options):
        m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*kw", option.lower())
        if not m or float(m[1]) <= 0:
            raise ValueError(f"--fill '{item}': after ';' give the charger's speed, e.g. 150kW")
        kw = float(m[1])
    return where.strip(), None if amount.strip().lower() in ("", "auto") else volume.parse(amount), kw


def _field(option: str) -> str:
    return option.lstrip("-").replace("-", "_")


def _weight(text, units: str | None) -> float:
    kg = parse_quantity(text, "weight", units)
    if kg > 45000:
        raise ValueError(f"'{text}' is more than any road vehicle or trailer may weigh: check the number and its unit")
    return kg


def _hours(text: str, option: str) -> float:
    """'45min', '2h', '1h30', '1:30' or bare minutes -> hours"""
    t = text.strip().lower().replace(" ", "")
    m = re.fullmatch(r"(?:(\d+(?:\.\d+)?)(?:h|hr|hrs|hours?))?(?:(\d+(?:\.\d+)?)(?:m|min|mins|minutes?)?)?", t) if t else None
    if not m:
        m = re.fullmatch(r"(\d+):([0-5]\d)", t)
    hours = float(m[1] or 0) + float(m[2] or 0) / 60 if m else -1.0
    if not 0 <= hours <= 24 * 14:
        raise fault(ValueError(f"{option} '{text}': give a time like 45min, 2h or 1h30"), field=_field(option))
    return hours


def _stop_hours(args: argparse.Namespace, notes: list[str] | None = None) -> dict[int, float]:
    """--stop-time -> hours at each stop, by its place in args.stops (0 = the start)."""
    last = len(args.stops) - (0 if args.round_trip else 1)      # arriving at the end of a one-way trip ends it
    out: dict[int, float] = {}
    for item in sorted(args.stop_time, key=lambda x: "=" in x):      # one stop's own time goes over the one for all
        where, sep, time = (x.strip() for x in item.rpartition("="))
        with about("stop_time", **({"stop": int(where) - 1} if where.isdigit() else {})):
            hours = _hours(time, "--stop-time")
            if not sep:
                if hours > 0 and last <= 1 and notes is not None:
                    msg = "--stop-time only applies to intermediate stops (or the destination on a round trip), so it wasn't used"
                    if msg not in notes:
                        notes.append(msg)
                out |= {i: hours for i in range(1, last)}
                continue
            if not where:
                raise ValueError(f"--stop-time '{item}': name the stop before '=', or leave out '=' for every stop")
            if where.isdigit():
                hits = [int(where) - 1]
            else:
                hits = [i for i, s in enumerate(args.stops) if where.lower() in s.lower()]
            hits = [i for i in hits if 0 < i < last]
            if len(hits) != 1:
                raise ValueError(f"--stop-time '{item}': " + ("that matches more than one stop; use its number" if hits else
                                 "no such stop between the start and the end (use its name or number; the start is 1)"))
            out[hits[0]] = hours
    return {i: h for i, h in out.items() if h > 0}


def _not_negative(value, option: str) -> float | None:
    if value is None:
        return None
    try:
        number = float(value)
    except ValueError:
        number = -1.0
    if not 0 <= number < 1e7:
        raise fault(ValueError(f"{option} '{value}': give a number, 0 or more"), field=_field(option))
    return number


def _system_region() -> str | None:
    """'en_US.UTF-8' -> 'US'"""
    for name in ("LC_ALL", "LC_MEASUREMENT", "LANG"):
        m = re.match(r"[a-z]{2,3}_([A-Z]{2})\b", os.environ.get(name, ""))
        if m and fuels.grades(m[1]):
            return m[1]
    return None


def _percent(text: str, option: str, low: float = 0.2) -> float:
    try:
        value = float(str(text).strip().rstrip("%")) / 100
    except ValueError:
        value = -1.0
    if not low <= value <= 1:
        raise fault(ValueError(f"{option} '{text}': give a percentage between {low:.0%} and 100%"), field=_field(option))
    return value


def _positive(value: float | None, option: str) -> float | None:
    if value is not None and value <= 0:
        raise fault(ValueError(f"{option} must be a positive number"), field=_field(option))
    return value


def _level(text: str) -> volume.Amount:
    amount = volume.parse(text)
    if amount.share is not None and not 0 < amount.share <= 1:
        raise fault(ValueError(f"--charge-to '{text}': give a level up to 100%"), field="charge_to")
    return amount


@contextlib.contextmanager
def _shown_progress():
    """What it's doing, on one line that clears itself; only in a terminal, so saved or piped output stays clean."""
    if not sys.stderr.isatty():
        yield
        return
    show = lambda text: print(f"\r\033[K{text}", end="", file=sys.stderr, flush=True)
    try:
        with progress.reporting(lambda text: show(f"  … {text}")):
            yield
    finally:
        show("")


def _estimate(args: argparse.Namespace) -> int:
    if args.tank and volume.parse(args.tank).litres is None:
        raise ValueError("--tank needs a size like 55L, 14gal or 75kWh")
    exports = _parse_exports(args.export)
    req = build_request(args)
    req.explain = True
    if any(fmt in ("gpx", "kml") for fmt, _ in exports):
        req.geometry = True
    stops = [s.strip() for s in req.stops if s and s.strip()]
    if len(stops) < 2 and not req.distance_km:
        raise fault(ValueError("give a start and a destination, or a distance"), field="stops")
    _save(args)
    if args.optimize_stops:
        optimize.check(req)      # say so before the wait, if the stops can't be reordered
    with _shown_progress():
        result = trip.plan_trip(req)
    for fmt, path in exports:
        exported = api.export_result(result, fmt, depart=req.conditions.depart)
        _write(path, exported["text"])
        print(f"saved {path}", file=sys.stderr)
    result["show_stations"] = bool(args.stations)
    if args.stations and args.stations.lower() != "all":
        result["stations"] = _near(result, args.stations)
    nav_links = integrations.export_links(result) if args.links else None
    if not args.json:
        _print_result(result)
        if nav_links is not None:
            _print_links(nav_links)
    if args.optimize_stops:
        sys.stdout.flush()
        tty = sys.stderr.isatty()

        def show_opt(text: str, requests: int) -> None:
            if tty:
                count = f" ({requests}/{optimize.MAX_REQUESTS})" if requests else ""
                print(f"\r\033[K  … {text}{count}", end="", file=sys.stderr, flush=True)
        try:
            order = optimize.optimize(req, args.optimize_stops, show_opt)
        finally:
            if tty:
                print("\r\033[K", end="", file=sys.stderr, flush=True)
        order["command"] = _command(args, order) if order["better"] else None
        result["stop_order"] = order
        if not args.json:
            _print_order(order, bool(args.tolls))
    if args.json:
        if nav_links is not None:
            result["links"] = nav_links
        result.pop("geometry", None)
        result.pop("trip_id", None)
        result.pop("show_stations")
        print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0


def _command(args: argparse.Namespace, order: dict) -> str:
    """The same estimate with the stops in the new order, ready to run. Never repeats a key."""
    best = order["best"]
    changed = {"stop_time": [f"{int(n) + 1}={round(h * 60)}min" for n, h in best["stop_hours"].items()],
               "fill": [args.fill[i] for i in order["fills_kept"]], "tolls": None}      # tolls were for the old order
    options = []
    for group in _parser()._subparsers._group_actions[0].choices["estimate"]._actions:
        if isinstance(group, argparse._StoreFalseAction) or group.dest in ("help", "stops", "optimize_stops", "json", "eia_key", "config", "save_config", "stops_file", "from_url", "trip", "season_date", "links", "export") or not hasattr(args, group.dest):
            continue
        value = changed.get(group.dest, getattr(args, group.dest))
        if value == group.default or value is None:
            continue
        name = group.option_strings[0]
        for v in value if isinstance(value, list) else [value]:
            options.append(name if v is True else f"{name}={shlex.quote(str(v))}" if str(v).startswith("-") else f"{name} {shlex.quote(str(v))}")
    stops = " ".join(shlex.quote(s) for s in best["stops"])
    program = "python3 -m drivewell" if sys.argv[0].endswith("__main__.py") else "drivewell"
    if any(s.startswith("-") for s in best["stops"]):
        return " ".join([program, "estimate", *options, "--", stops])
    return " ".join([program, stops, *options])


def _print_order(o: dict, tolls: bool = False) -> None:
    print()
    print(f"Stop order, for the {o['goal_text']}")
    rows = [("yours", o["yours"])] + ([("best found", o["best"])] if o["better"] else [])
    total = o["electric"] or any(r["total_s"] != r["driving_s"] for _, r in rows)
    head = ["", "cost", "CO2e", "driving"] + (["total time"] if total else []) + ["distance"]
    table = [head] + [[name, money(r["cost"], o["currency"]), r["co2"], _duration(r["driving_s"])] + ([_duration(r["total_s"])] if total else [])
                      + [f"{r['distance']:,.0f} {o['distance_unit']}"] for name, r in rows]
    wide = [max(len(row[i]) for row in table) for i in range(len(head))]
    for row in table:
        print("  " + row[0].ljust(wide[0]) + "".join("  " + x.rjust(w) for x, w in zip(row[1:], wide[1:])))
    if o["better"]:
        back = [o["best"]["names"][0]] if o["best"]["order"] and o["round_trip"] else []
        print(f"  {' → '.join(o['best']['names'] + back)}")
        print(f"  saves {o['gain']:.0%} compared with your order")
    else:
        print("  Your order is already about as good as the best one found.")
    if not o["checked_all"]:
        print(f"  Not every promising order could be checked within {o['limit']} requests to the map servers, so there may be a better one.")
    if o["fills_dropped"]:
        verb = ("doesn't", "is") if o["fills_dropped"] == 1 else ("don't", "are")
        print(f"  {o['fills_dropped']} of your {'charging' if o['electric'] else 'fill-up'} stops {verb[0]} fit the new order and {verb[1]} left out.")
    for note in o["notes"]:
        print(f"Note     {note}")
    print("         rough times between all stops by OSRM, checked legs by Valhalla, both with OpenStreetMap data")
    if o["command"]:
        print("To use this order (add --tolls again if they're known for it):" if tolls else "To use this order:")
        print(f"  {o['command']}")


def _lookup(args: argparse.Namespace) -> tuple[vehicles.Vehicle, list[str]]:
    choose = None if getattr(args, "no_prompt", False) or getattr(args, "json", False) else _prompt_choice
    year, rest = vehicles.parse_car(args.car) if args.car else (None, "")
    year = args.year or year
    if not year:
        raise fault(ValueError("give the car's model year (e.g. --car '2020 Honda Civic'), or --mpg / --l100km"), field="car",
                    short=f"Which year is the {rest or 'car'}? Pick it from the list.")
    try:
        return _find(args, year, rest, choose)
    except vehicles.NotListed:
        near = vehicles.other_year(year, f"{args.make or ''} {args.model or ''}" if args.make else rest)
        if not near:
            raise
    other, make, model = near
    vehicle, notes = vehicles.find_vehicle(other, make, model, args.option, choose=choose)
    return vehicle, [f"no ratings are listed for the {year} {make} {model}, so this uses the {other} model's", *notes]


def _find(args: argparse.Namespace, year: int, rest: str, choose) -> tuple[vehicles.Vehicle, list[str]]:
    if args.make:
        make, _ = vehicles.split_make(year, args.make)
        model_query = args.model or ""
    elif rest:
        make, model_query = vehicles.split_make(year, rest)
        model_query = args.model or model_query
    else:
        raise ValueError("give the car's make and model, e.g. --car '2020 Honda Civic'")
    return vehicles.find_vehicle(year, make, model_query, args.option, choose=choose)


def _prompt_choice(kind: str, choices: list[str]) -> int | None:
    if not sys.stdin.isatty():
        return None
    print(f"Which {kind}?", file=sys.stderr)
    for i, c in enumerate(choices, 1):
        print(f"  {i:>2}. {c}", file=sys.stderr)
    while True:
        sys.stderr.write(f"Pick 1-{len(choices)}: ")
        sys.stderr.flush()
        answer = sys.stdin.readline()
        if not answer:
            return None
        if answer.strip().isdigit() and 1 <= int(answer) <= len(choices):
            return int(answer) - 1


def _vehicles(args: argparse.Namespace) -> int:
    if not args.year:
        print(" ".join(vehicles.years()))
        return 0

    def search_print(query: str) -> int:
        hits = vehicles.search(query, limit=30)
        for h in hits:
            years = h["first"] if h["first"] == h["last"] else f"{h['first']}-{h['last']}"
            print(f"{h['make']} {h['model']}, {years}  ({', '.join(h['markets'])})")
        if not hits:
            print("(nothing listed by that name)", file=sys.stderr)
        return 0 if hits else 1

    rest_all = " ".join(x for x in (args.make, *args.model) if x)
    if not re.fullmatch(r"(19|20)\d\d", args.year):      # a name, not a year
        return search_print(" ".join(x for x in (args.year, rest_all) if x))
    if not rest_all:
        rows = vehicles.makes(args.year)
    else:
        try:
            make, model = vehicles.split_make(args.year, rest_all)
        except vehicles.NotListed:
            if vehicles.search(f"{args.year} {rest_all}", limit=30):
                return search_print(f"{args.year} {rest_all}")
            raise
        if not model:
            rows = vehicles.models(args.year, make)
        else:
            names = vehicles.models(args.year, make)
            exact = vehicles.rank_matches(model, names)
            if len(exact) != 1:
                raise VehicleLookupError(f"name one {args.year} {make} model", choices=exact or names)
            rows = [f"{i}. {o['text']}  [id: {o['value']}]" for i, o in enumerate(vehicles.options(args.year, make, exact[0]), 1)]
    if not rows:
        print("(nothing listed)", file=sys.stderr)
        return 1
    print("\n".join(rows))
    return 0


def _presets(args) -> int:
    for p in presets.PRESETS.values():
        if p.kind == "bicycle":
            print(f"{p.id:<20} {p.label}  ·  ~{p.kcal_per_km or 22:g} kcal/km carbs, glycogen tank {p.tank_l:g} kcal")
        elif p.kind == "electric":
            extra = "  · no motorways" if not p.motorway_ok else ""
            chg = f", {p.charge_kw:g} kW AC" if p.charge_kw else ""
            print(f"{p.id:<20} {p.label}  ·  ~{p.kwh_per_100km:g} kWh/100 km electricity, battery {p.tank_l:g} kWh{chg}{extra}")
        else:
            extra = "  · truck routing" if p.heavy else ("  · no motorways" if not p.motorway_ok else "")
            print(f"{p.id:<20} {p.label}  ·  ~{p.mpg:g} MPG {p.fuel}, tank {p.tank_l:g} L{extra}")
    print("\nThese are rough typical figures. Add --mpg, --l100km, or --kwh100km with your own (or --vehicle-weight / --adjust for bicycle).")
    return 0


def _fuels(args) -> int:
    if not args.country:
        print(" ".join(sorted(fuels._table())))
        return 0
    country = _norm_country(args.country)
    rows = fuels.grades(country)
    if not rows:
        print(f"no grade data for {country}", file=sys.stderr)
        return 1
    raw_home = (args.home or "").strip()
    home = None if raw_home.lower() == "start" else (_norm_country(raw_home) if raw_home else _system_region())
    if home and not fuels.grades(home):
        raise ValueError(f"no grade data for {home}")
    print("Octane: RON is the number on most of the world's pumps; AKI is the one on US and Canadian pumps, 4-5 lower.")
    if args.fuel:
        print(f"Your car needs {fuels.need_text(fuels.requirement(args.fuel))}.")
    kinds = [fuels.requirement(args.fuel).kind] if args.fuel else list(dict.fromkeys(g.kind for g in rows))
    for kind in kinds:
        req = fuels.requirement(args.fuel) if args.fuel else fuels.Requirement(kind)
        for row in fuels.compare(country, req, home):
            print(f"\n{row['id']:<16} {row['name']}" + (f"  ({row['advice']})" if args.fuel else ""))
            for line in (row["octane"], row["blend"], row["like"], row["note"], row["standard"] and f"standard: {row['standard']}"):
                if line:
                    print(f"{'':<17}{line}")
    return 0


def _sources(args) -> int:
    if args.markdown:
        print(references.markdown(), end="")
        return 0
    for r in references.REFERENCES.values():
        print(f"{r.id:<24} {r.line()}")
    return 0


def _demo(args: argparse.Namespace) -> int:
    if not args.id:
        if args.save_config or args.snapshot:
            raise ValueError("give a demo id (run 'drivewell demo' to list them)")
        items = demos.list_demos()
        if args.json:
            print(json.dumps(items, indent=2, ensure_ascii=False))
            return 0
        by_region: dict[str, list[dict]] = {}
        for item in items:
            by_region.setdefault(item["region"], []).append(item)
        for region, rows in by_region.items():
            print(region)
            for d in rows:
                tag = "  [featured]" if d["featured"] else ""
                mode = " (compare)" if d["mode"] == "compare" else ""
                print(f"  {d['id']:<20} {d['title']}{mode}{tag}")
                print(f"  {'':<20} {d['subtitle']}")
                print(f"  {'':<20} {d['cli']}")
            print()
        print("Run one offline with 'drivewell demo ID --snapshot', or live with 'drivewell demo ID'.")
        return 0
    entry = demos.get_demo(args.id)
    if args.save_config:
        fmt = files.format_of(args.save_config)
        if fmt not in files.FORMATS:
            raise ValueError("--save-config needs a name ending in .toml, .yaml or .json")
        _write(args.save_config, files.dump(entry["trip"], fmt))
        print(f"saved {args.save_config}", file=sys.stderr)
        if not args.snapshot:
            return 0
    if args.snapshot:
        res = entry["result"]
        if args.json:
            out = {k: v for k, v in res.items() if k != "geometry"}
            print(json.dumps(out, indent=2, ensure_ascii=False))
        else:
            print(f"Example snapshot: {entry['title']} (saved {entry['saved_on']}; run without --snapshot for live data)\n")
            if entry["mode"] == "compare":
                _print_comparison(res)
            else:
                _print_result(res)
        return 0
    trip_doc = entry["trip"]
    if entry["mode"] == "compare":
        cars = trip_doc.get("cars") or []
        body = files.to_body({k: v for k, v in trip_doc.items() if k != "cars"})
        with _shown_progress():
            result = api.compare({**body, "cars": cars})
        if args.json:
            result.pop("geometry", None)
            print(json.dumps(result, indent=2, ensure_ascii=False))
        else:
            _print_comparison(result)
        return 0
    body = files.to_body(trip_doc)
    req = api.request(body)
    req.explain = True
    with _shown_progress():
        result = trip.plan_trip(req)
    if args.json:
        result.pop("geometry", None)
        print(json.dumps(result, indent=2, ensure_ascii=False))
    else:
        _print_result(result)
    return 0


def _trips(args: argparse.Namespace) -> int:
    if args.id:
        entry = roadtrips.enrich_trip(roadtrips.get_trip(args.id))
        if args.json:
            print(json.dumps(entry, indent=2, ensure_ascii=False))
        else:
            print(roadtrips.format_trip_cli(entry, units=args.units), end="")
        return 0
    result = api.list_road_trips(
        query=args.search or "",
        region=args.region or "",
        season=args.season or "",
        theme=args.theme or "",
        mode=args.mode or "",
        days=args.days or "",
        ev=args.ev or "",
        country=args.country or "",
        min_rating=args.min_rating,
        sort=args.sort or "rating",
        limit=args.limit,
        offset=args.offset,
    )
    if args.json:
        print(json.dumps(result, indent=2, ensure_ascii=False))
    else:
        print(roadtrips.format_cli(result, units=args.units), end="")
    return 0


def _explain(args: argparse.Namespace) -> int:
    if args.json:
        data = explain.get_topic(args.topic) if args.topic else explain.list_topics()
        print(json.dumps(data, indent=2, ensure_ascii=False))
        return 0
    print(explain.format_cli(args.topic, markdown=args.markdown), end="")
    return 0


def _explore_cmd(args: argparse.Namespace) -> int:
    skip = {"command", "lab", "func", "json"}
    params = {k: v for k, v in vars(args).items() if k not in skip and v is not None}
    data = explore.run(args.lab, params)
    if args.json:
        print(json.dumps(data, indent=2, ensure_ascii=False))
    else:
        print(explore.format_cli(args.lab, data), end="")
    return 0


def _parse_exports(specs: list[str]) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    for spec in specs:
        fmt, sep, path = spec.partition(":")
        fmt = fmt.strip().lower()
        path = path.strip()
        if not sep or not path or fmt not in api.EXPORT_FORMATS:
            raise ValueError(f"--export '{spec}': use FMT:PATH where FMT is {', '.join(api.EXPORT_FORMATS)}, e.g. --export gpx:trip.gpx")
        out.append((fmt, path))
    return out


def _print_links(links: dict) -> None:
    lines: list[str] = []
    gm = links.get("google_maps") or {}
    if gm.get("url"):
        lines.append(f"  Google Maps:        {gm['url']}")
        if gm.get("note"):
            lines.append(f"                      ({gm['note']})")
    gm_s = links.get("google_maps_with_stops") or {}
    if gm_s.get("url"):
        lines.append(f"  Google Maps +stops: {gm_s['url']}")
        if gm_s.get("note"):
            lines.append(f"                      ({gm_s['note']})")
    am = links.get("apple_maps") or {}
    if am.get("url"):
        lines.append(f"  Apple Maps:         {am['url']}")
        if am.get("note"):
            lines.append(f"                      ({am['note']})")
    am_s = links.get("apple_maps_with_stops") or {}
    if am_s.get("url"):
        lines.append(f"  Apple Maps +stops:  {am_s['url']}")
        if am_s.get("note"):
            lines.append(f"                      ({am_s['note']})")
    waze = links.get("waze") or {}
    if waze.get("url"):
        lines.append(f"  Waze:               {waze['url']}")
    elif waze.get("stops"):
        for st in waze["stops"]:
            lines.append(f"  Waze ({st['label']}): {st['url']}")
    if links.get("abrp"):
        lines.append(f"  ABRP:               {links['abrp']}")
    if links.get("osm"):
        lines.append(f"  OpenStreetMap:      {links['osm']}")
    for ps in links.get("plugshare") or []:
        lines.append(f"  PlugShare ({ps['label']}): {ps['url']}")
    if lines:
        print("Links")
        for line in lines:
            print(line)


def _data_update(args) -> int:
    failed = 0
    for name, state, detail in update.update(args.sources or None, force=args.force):
        print(f"{name:<16} {state}" + (f"  {detail}" if detail else ""))
        failed += state == "failed"
    return 1 if failed else 0


def _data_status(args) -> int:
    from datetime import datetime as dt
    state = update.status()
    for name, (_, _, what) in update.SOURCES.items():
        s = state.get(name, {})
        when = dt.fromtimestamp(s["ok_at"]).strftime("%Y-%m-%d %H:%M") if s.get("ok_at") else "never"
        err = f"  last error: {s['error']}" if s.get("error") else ""
        print(f"{name:<16} {when:<17} {what}{err}")
    return 0


# ---- trip files

def _read(path: str) -> dict:
    try:
        with open(path, "rb") as f:
            data = f.read(files.MAX_TEXT + 1)
    except OSError as e:
        raise ValueError(f"can't read {path}: {e.strerror}") from None
    try:
        return files.read(files.decode(data), os.path.basename(path))
    except ValueError as e:
        raise ValueError(f"{path}: {e}") from None


def _write(path: str, text: str) -> None:
    try:
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
    except OSError as e:
        raise ValueError(f"can't write {path}: {e.strerror}") from None


def _with_files(argv: list[str], args: argparse.Namespace) -> argparse.Namespace:
    """The command again, with the files' settings as its defaults: what's on the command line goes over them."""
    several, found = args.command == "compare", {}
    trip_price_for: list[str] = []
    trip_preset: str | None = None
    if args.config:
        got = _read(args.config)
        found = got["trip"]
        for note in got["notes"]:
            print(f"Note     {note}", file=sys.stderr)
    if getattr(args, "trip", None):
        entry = roadtrips.get_trip(args.trip)
        state = roadtrips.to_trip_state(entry, use_season_date=bool(getattr(args, "season_date", False)))
        if not (args.stops or args.stops_file or getattr(args, "from_url", None)):
            found = {**found, "stops": state["stops"]}
            found.pop("stop_time", None)
        found["round_trip"] = state["round_trip"]
        if state.get("depart"):
            found["depart"] = state["depart"]
        if state.get("price_for"):
            trip_price_for = list(state["price_for"])
        if state.get("preset"):
            trip_preset = state["preset"]
    if args.stops_file and getattr(args, "from_url", None):
        raise ValueError("give the stops either with --stops-file or with --from-url, not both")
    if args.stops_file:
        if args.stops:
            raise ValueError("give the stops either on the command line or with --stops-file, not both")
        found = {**found, "stops": _read(args.stops_file)["trip"].get("stops") or []}
        found.pop("stop_time", None)
    elif getattr(args, "from_url", None):
        if args.stops:
            raise ValueError("give the stops either on the command line or with --from-url, not both")
        got_url = integrations.parse_map_url(args.from_url)
        for note in got_url.get("notes") or []:
            print(f"Note     {note}", file=sys.stderr)
        found = {**found, "stops": got_url["trip"].get("stops") or []}
        found.pop("stop_time", None)
    elif args.stops:
        found = {k: v for k, v in found.items() if k not in ("stops", "stop_time")}
    stop_names = [s["place"] for s in found.get("stops") or []] if not args.stops and found.get("stops") else None
    cars = found.pop("cars", [])
    probe = _parser()
    probe_sub = next(a for a in probe._actions if isinstance(a, argparse._SubParsersAction)).choices[args.command]
    probe_sub.set_defaults(round_trip=None)
    rt_override = probe.parse_args(argv).round_trip
    body = files.to_body(found, round_trip=rt_override)
    extra_cars = []
    if several:
        if not args.car:
            body["car"] = cars
    elif cars:
        mine = any(getattr(args, k, None) for k in files.CAR_REPLACE)      # another car replaces the file's; a figure alone adjusts it
        if not mine:
            cb = files.car_body(cars[0])
            if getattr(args, "option", None) and cb.get("vehicle_id") and cb.get("car"):
                cb.pop("vehicle_id", None)
            if any(getattr(args, k, None) is not None for k in files.FIGURES):
                cb = {k: v for k, v in cb.items() if k not in files.FIGURES}
            body |= cb
            if len(cars) > 1:
                extra_cars = cars[1:]
                print(f"Note     {args.config} has {len(cars)} cars; this uses the first ('drivewell compare --config' compares them)", file=sys.stderr)
    if trip_preset and not several and not cars and not any(
        getattr(args, k, None) not in (None, "")
        for k in ("car", "preset", "vehicle_id", "make", "mpg", "l100km", "kwh100km", "mpg_imp")
    ):
        body["preset"] = trip_preset
    for key in _APPEND_FLAGS:
        if getattr(args, key, None):
            body.pop(key, None)      # CLI list flags replace the file's list instead of appending to it
    if trip_price_for and not (args.price or body.get("price")):
        existing = list(args.price_for) if args.price_for else list(body.get("price_for") or [])
        fallbacks = api._uncovered_prices(trip_price_for, existing)
        if fallbacks:
            body["price_for"] = fallbacks if args.price_for else [*fallbacks, *list(body.get("price_for") or [])]
    parser = _parser()
    sub = next(a for a in parser._actions if isinstance(a, argparse._SubParsersAction)).choices[args.command]
    sub.set_defaults(**(api.typed({k: v for k, v in body.items() if k != "car" or not several}) | ({"car": body["car"]} if several and "car" in body else {})))
    parsed = parser.parse_args(argv)
    if hasattr(parsed, "stops"):
        parsed.stops = [s.strip() for s in parsed.stops]
    if stop_names and len(stop_names) == len(getattr(parsed, "stops", [])):
        parsed._stop_names = stop_names
    if extra_cars:
        parsed._extra_cars = extra_cars
    return parsed


def _body(args: argparse.Namespace) -> dict:
    """The options given, as a request."""
    defaults = vars(_parser().parse_args([args.command]))
    skip = (*files.NOT_SETTINGS, *files.SECRET, "from_url", "trip", "season_date", "links", "export")
    return {k: v for k, v in vars(args).items() if not k.startswith("_") and k not in skip and v is not None and v != defaults.get(k)}


def _save(args: argparse.Namespace, cars: list[dict] | None = None) -> None:
    if args.save_config:
        fmt = files.format_of(args.save_config)
        if fmt not in files.FORMATS:
            raise ValueError("--save-config needs a name ending in .toml, .yaml or .json")
        body = _body(args)
        if cars is not None:
            body.pop("car", None)
        else:
            cars = getattr(args, "_extra_cars", None)
        names = getattr(args, "_stop_names", None)
        _write(args.save_config, files.dump(files.from_body(body, names=names, cars=cars), fmt))
        print(f"saved {args.save_config}", file=sys.stderr)


def _config(args: argparse.Namespace) -> int:
    got = _read(args.file)
    stops = got["trip"].get("stops") or []
    if got["kind"] == "trip":
        if stops and len(stops) < 2 and not got["trip"].get("distance"):
            raise ValueError("give a start and a destination, or a distance")
        settings = files.to_body({k: v for k, v in got["trip"].items() if k != "cars"})
        cars = got["trip"].get("cars") or []
        if cars:
            for i, car in enumerate(cars):
                own = {k: v for k, v in settings.items() if i == 0 or k not in api.FIRST_ONLY}
                api.request(own | files.car_body(car))
        else:
            stand_in = {"kwh100km": 18} if settings.get("tank") and "kwh" in str(settings["tank"]).lower() else {"l100km": 7}
            api.request(settings | stand_in)
    else:
        if len(stops) < 2:
            raise ValueError("give a start and a destination")
        for i, s in enumerate(stops):
            if s.get("time"):
                with about("stop_time", stop=i):
                    _hours(str(s["time"]), "--stop-time")
    fmt = args.to or (files.format_of(args.output) if args.output else "toml")
    text = files.dump(got["trip"], fmt)
    for note in got["notes"]:
        print(f"Note     {note}", file=sys.stderr)
    if args.output:
        _write(args.output, text)
        print(f"saved {args.output}", file=sys.stderr)
    else:
        print(text, end="")
    return 0


# ---- comparing cars

def _compare(args: argparse.Namespace) -> int:
    cars = [files.car_entry(c) for c in args.car]
    body = _body(args)
    body.pop("car", None)
    with _shown_progress():
        result = api.compare({**body, "cars": cars}, eia_key=args.eia_key, on_ready=lambda: _save(args, cars))
    if args.json:
        result.pop("geometry", None)
        print(json.dumps(result, indent=2, ensure_ascii=False))
    else:
        _print_comparison(result)
    return 0


def _print_comparison(r: dict) -> None:
    cur, unit = r["currency"], r["distance_unit"]
    if r["stops"]:
        print(f"Route    {' → '.join(r['stops'] + (r['stops'][:1] if r['round_trip'] and r['router'] else []))}")
    print(f"         {r['distance']:,.1f} {unit}; traffic {r['conditions']['traffic']}"
          + (f"; {r['conditions']['temperature']}" if r["conditions"]["temperature"] else ""))
    rows = [("", "Cost", f"per {unit}", "CO2e", "Uses", "Time", "Stops")]
    base = r["cars"][0]
    for i, c in enumerate(r["cars"]):
        if c["error"]:
            rows.append((c["name"], "-", "", "", "", "", ""))
            continue
        e = c["energy"]
        if c["battery_kwh"] and not e["amount"]:
            uses = f"{c['battery_kwh']:,.1f} kWh"
        elif e["unit"] == "kcal":
            uses = f"{e['amount']:,.0f} kcal"
        else:
            uses = f"{e['amount']:,.1f} {e['unit']}" + (f" + {c['battery_kwh']:,.1f} kWh" if c["battery_kwh"] else "")
        if i and not base["error"]:
            diff = c["cost"] - base["cost"]
            sign = "+" if diff > 0 else "-" if diff < 0 else ""
            gap = f" ({sign}{money(abs(diff), cur)})"
        else:
            gap = ""
        per_dist = money(c["cost_per_distance"], cur, 3) if c["cost_per_distance"] is not None else "-"
        stop_kind = "snack" if e["unit"] == "kcal" else ("charging" if c["charging"] else "fuel")
        rows.append((c["name"], money(c["cost"], cur) + gap, per_dist, c["co2"], uses, _duration(c["total_s"]),
                     f"{c['stops']} {stop_kind}" if c["stops"] else "none"))
    widths = [max(len(row[i]) for row in rows) for i in range(len(rows[0]))]
    for row in rows:
        print("  " + "  ".join(x.ljust(w) if i == 0 else x.rjust(w) for i, (x, w) in enumerate(zip(row, widths))).rstrip())
    print(f"Cheapest {r['cars'][r['cheapest']]['name']}")
    print(f"Least CO2e {r['cars'][r['lowest_co2']]['name']}")
    print("Ratings")
    for c in r["cars"]:
        if c["error"]:
            print(f"  {c['name']}: {c['error']}")
        else:
            eco = c["economy"]
            fmt_p = lambda p: f"{money(p['amount'], p['currency'], 3)}/{p['unit']}" + (f" {p['grade']}" if p["grade"] else "")
            fuel_ps = list(dict.fromkeys(fmt_p(p) for p in c["prices"] if p["unit"] != "kWh"))
            kwh_ps = list(dict.fromkeys(fmt_p(p) for p in c["prices"] if p["unit"] == "kWh"))
            price = "; ".join(fuel_ps[:3] + kwh_ps[:3])
            more = len(fuel_ps) > 3 or len(kwh_ps) > 3
            if eco["value"] is not None:
                print(f"  {c['name']}: {eco['rated']:g} {eco['unit']} rated, {eco['value']:g} on this trip; {eco['source']}")
            else:
                print(f"  {c['name']}: battery only; {eco['source']}")
            print(f"    needs {c['fuel']}" + (f"; {price}" if price else "") + (", ..." if more else ""))
    print("         each car's own tank and charging stops are planned; CO2e includes producing the fuel or electricity, not the car")
    for note in r["notes"]:
        print(f"Note     {note}")
    _print_sources(r["references"])


def _near(r: dict, where: str) -> list[dict]:
    """The stations within 25 miles or 40 km (along the route) of a distance or place; the numbers stay the same."""
    from . import geo, stations
    rows, unit = r["stations"] or [], r["distance_unit"]
    m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*(km|mi|miles?)?", where.strip().lower())
    if m:
        asked = (m[2] or unit)[:2]
        at = float(m[1]) * (1 if asked == unit else 1.609344 if unit == "km" else 1 / 1.609344)
        return [s for s in rows if abs(s["distance"] - at) <= (25 if unit == "mi" else 40)]
    p = geo.geocode(where)
    return [s for s in rows if stations.haversine_km(p.lat, p.lon, s["lat"], s["lon"]) <= 40]


def _print_stations(rows: list[dict], r: dict) -> None:
    electric = r["tank"]["unit"] == "kWh"
    print(f"Stations along the route ({'chargers; ' if electric else ''}use one with --fill \"station N\"; from OpenStreetMap)")
    for s in rows:
        speed = "" if not electric else "  slow" if s["kw"] == 0 else "  speed not known" if s["kw"] is None else f"  {s['kw']:g} kW"
        print(f"  {s['n']:>4}  {s['distance']:>7,.1f} {r['distance_unit']}  {s['name']}{speed}{'  (Tesla)' if s['tesla'] else ''}")
    if not rows:
        print("  none found")


def _duration(seconds: float) -> str:
    minutes = round(seconds / 60)
    h, m = divmod(minutes, 60)
    return f"{h} h {m:02d} min" if h else f"{m} min"


def _share(x: float) -> str:
    eighths = round(x * 8)
    names = {0: "empty", 2: "1/4", 4: "1/2", 6: "3/4", 8: "full"}
    return names.get(eighths, f"{eighths}/8") + f" ({x:.0%})"


def _print_result(r: dict) -> None:
    unit, cur = r["distance_unit"], r["cost"]["currency"]
    bike = r.get("bike")
    if r["stops"]:
        names = [s["name"] for s in r["stops"]] + ([r["stops"][0]["name"]] if r["round_trip"] and r["router"] else [])
        print(f"{'Route ' if r['router'] else 'Around'}   {' → '.join(names)}")
    verb = "riding" if bike else "driving"
    print(f"         {r['distance']:,.1f} {unit} · about {_duration(r['duration_s'])} of {verb}{' and sailing' if r['ferries']['crossings'] else ''}"
          + (f" ({_duration(r['duration_free_s'])} with no traffic)" if r["duration_s"] != r["duration_free_s"] else ""))
    if len(r["legs"]) > 1:
        for leg in r["legs"]:
            dur = f" · {_duration(leg['duration_s'])}" if leg.get("duration_s") is not None else ""
            print(f"           {leg['from']} → {leg['to']}: {leg['distance']:,.1f} {unit}{dur}")
    c = r["consumption"]
    print(f"Vehicle  {r['vehicle'] or 'your vehicle'} · needs {r['fuel']['needs']}")
    print(f"Economy  {c['figures']} ({c['details']})")
    print(f"         used: {c['used']}")
    cond = r["conditions"]
    extras = [cond["traffic"] if bike else f"traffic {cond['traffic']}"]
    if cond["max_speed"]:
        extras.append(f"max {cond['max_speed']} {'mph' if r['units'] == 'us' else 'km/h'}")
    if cond["temperature"]:
        extras.append(cond["temperature"] + (f" ({cond['weather']})" if cond["weather"] else ""))
    if not cond["temp_model"]:
        extras.append("temperature and short-trip adjustment off")
    if cond["trailer"]:
        kg = cond["trailer"]["weight_kg"]
        wt = f"{kg / 0.45359237:,.0f} lb" if r["units"] == "us" else f"{kg:,.0f} kg"
        extras.append(f"towing a {cond['trailer']['type']} trailer ({wt})")
    ld = r.get("load")
    if ld:
        fmt_w = lambda kg: f"{kg / 0.45359237:,.0f} lb" if r["units"] == "us" else f"{kg:,.0f} kg"
        load_bits = []
        if ld["mode"] == "flat":
            load_bits.append(f"{fmt_w(ld['payload_kg'])} flat load")
        else:
            if ld.get("passengers") is not None and (ld["passengers"] != 1 or abs((ld.get("passenger_weight_kg") or 75) - 75) >= 0.5):
                load_bits.append(f"{ld['passengers']} {'person' if ld['passengers'] == 1 else 'people'} ({fmt_w(ld['passengers'] * ld['passenger_weight_kg'])})")
            if ld.get("cargo_kg"):
                load_bits.append(f"{fmt_w(ld['cargo_kg'])} cargo")
        if ld.get("fuel_start_kg", 0) > 0:
            load_bits.append(f"{fmt_w(ld['fuel_mean_kg'])} avg fuel")
        if load_bits:
            extras.append("load: " + " + ".join(load_bits))
    print(f"{'Riding ' if bike else 'Driving'}  {'; '.join(extras)}")
    if cond["warmup_share"] >= 0.01:
        n = cond["cold_starts"]
        print(f"         engine warm-up: {cond['warmup_fuel']:g} {r['energy']['unit']}, {cond['warmup_share']:.0%} of the fuel"
              f" ({n} cold start{'s' if n != 1 else ''})")
    e = r["energy"]
    electric = e["unit"] == "kWh"
    plug = r["plug_in"]
    all_battery = bool(plug and plug["kwh"] and not e["amount"])
    effects = r["effects"]
    if effects:
        parts = [f"{row['cause']} {row['share']:+.0%}" if abs(row["share"]) >= 0.01 else f"{row['cause']} {row['share']:+.1%}" for row in effects["rows"]]
        climb = f"climbs {effects['climb']}, drops {effects['drop']}" if effects["hills_known"] else ""
        energy_lbl = "energy used: " if (electric or all_battery or bike) else "fuel used: "
        little_lbl = "little effect on energy use" if (electric or all_battery or bike) else "little effect on fuel use"
        print("Effects  " + "; ".join(x for x in (climb, energy_lbl + ", ".join(parts) if parts else little_lbl) if x))
    if r["speed_bands"]:
        print("         " + " · ".join(f"{b['label']}: {b['distance']:,.0f} {unit}" for b in r["speed_bands"]))
    if r["weather"]:
        has_clock = bool(r["weather"][0]["clock"])
        print("Weather  (data by Open-Meteo.com, CC BY 4.0" + ("; local times)" if has_clock else ")"))
        for w in r["weather"]:
            when = f"{w['clock'] or '':<9} " if has_clock else ""
            print(f"  {when}{w['distance']:>7,.0f} {unit}  {w['where']:<7} {w['temperature']:>6}  {w['sky'] or ''}".rstrip())
    if all_battery:
        print(f"Energy   {plug['kwh']:,.1f} kWh from the battery (no fuel burned)")
        if plug["price"] is not None:
            print(f"         {money(plug['cost'], cur)} at {money(plug['price'], cur, 3)}/kWh ({plug['source']})")
        for g in r["regions"]:
            if not g.get("kwh"):
                continue
            where = "-".join(x for x in (g["country"], g["region"]) if x) or "trip"
            at = f"  at {money(plug['price'], cur, 3)}/kWh ({plug['source']})" if plug["price"] is not None else ""
            print(f"  {where:<8} {g['distance']:>7,.0f} {unit}  {g['kwh']:>6,.1f} kWh{at}")
    else:
        if bike:
            print(f"Energy   {e['amount']:,.0f} {e['unit']} (~{bike['carbs_g']:,} g carbs, {bike['carbs_g_per_hr']} g/h)")
            print(f"Snacks   ~{bike['bananas']:g} bananas · ~{bike['gels']:g} gels · ~{bike['croissants']:g} croissants · ~{bike['burritos']:g} burritos")
            extras_b = [f"{bike['hydration_l']:.1f} L water ({bike['bottles_750ml']:.1f} x 750 mL)", f"{bike['total_sodium_mg']:,} mg sodium", bike["gut_mix"]]
            if bike.get("vam_m_per_h"):
                extras_b.insert(0, f"VAM {bike['vam_m_per_h']:,} m/h")
            if bike.get("co2_saved_vs_car_kg"):
                extras_b.append(f"{bike['co2_saved_vs_car_kg']:.2f} kg CO2e saved vs car")
            print(f"         {' · '.join(extras_b)}")
            print(f"         {bike['quip']}")
        else:
            print(f"{'Energy' if electric else 'Fuel  '}   {e['amount']:,.1f} {e['unit']}")
        if plug and plug["kwh"]:
            print(f"         plus {plug['kwh']:,.1f} kWh from the battery for the first {plug['distance']:,.0f} {unit}: "
                  f"{money(plug['cost'], cur)} at {money(plug['price'], cur, 3)}/kWh ({plug['source']})")
        for g in r["regions"]:
            p = g["price"]
            if not g["energy"]:
                continue
            where = "-".join(x for x in (g["country"], g["region"]) if x) or "trip"
            grade = f" for {g['grade_name']}" if g["grade"] else ""
            when = f", {p['as_of']}" if p and p["as_of"] else ""
            amt_s = f"{g['energy']:>6,.0f}" if bike else f"{g['energy']:>6,.1f}"
            print(f"  {where:<8} {g['distance']:>7,.0f} {unit}  {amt_s} {e['unit']}  at "
                  f"{money(p['amount'], p['currency'], 3)}/{p['unit']}{grade} ({p['source']}{when})")
    if r["grades"]:
        print(f"Grades   your vehicle needs {r['fuel']['explained']}")
        for c in r["grades"]:
            pick = next((row for row in c["rows"] if row["chosen"]), None)
            if pick:
                facts = [x for x in (pick["octane"], pick["blend"], pick["like"], "" if pick["fits"] else pick["advice"].upper()) if x]
                print(f"  {c['country']:<6} {pick['name']}" + (f": {'; '.join(facts)}" if facts else ""))
            others = [f"{row['name']} ({row['id']})" for row in c["rows"] if not row["chosen"]]
            if others:
                print(f"         also sold: {', '.join(others)}")
        print("         choose with --grade ID; 'drivewell fuels COUNTRY' explains each one")
    cost = r["cost"]
    what_cost = "cyclist carbs" if bike else ("electricity used" if electric or all_battery else "fuel and electricity" if plug and plug["kwh"] else "fuel burned")
    line = f"Cost     {money(cost['estimate'], cur)} of {what_cost}"
    if cost["low"] != cost["high"]:
        line += f"  (range {money(cost['low'], cur)}–{money(cost['high'], cur)} across traffic levels)"
    print(line)
    ch = r["charging"]
    if ch and ch["premium"] >= 0.01:
        print(f"         includes {money(ch['premium'], cur)} extra for charging on the road instead of at home")
    for x in r["road_charges"]:
        amt = money(x["amount"], x["currency"])
        if x["currency"].upper() != cur.upper():
            converted = x.get("display_cost") if x.get("display_cost") is not None else x.get("converted")
            if converted is None:
                try:
                    converted = round(fx.convert(x["amount"], x["currency"], cur), 2)
                except (fx.FXError, http.FetchError):
                    converted = None
            if converted is not None:
                amt = f"{money(converted, cur)} ({amt})"
        rate = f"{money(x['per_1000_km'], x['currency'])} per 1,000 km"
        if r["units"] == "us":
            rate = f"{money(x['per_1000_km'] * KM_PER_MI, x['currency'])} per 1,000 mi; {rate}"
        print(f"         plus {amt} of {x['name']} ({rate}, {x['as_of']})")
    for x in r["extras"]:
        print(f"         plus {money(x['amount'], cur)} of {x['name']} ({x['detail']})")
    if r["extras"] or r["road_charges"]:
        print(f"Total    {money(r['total_cost'], cur)}")
    co2 = r["emissions"]
    if bike:
        print(f"CO2      none from the bike (0 g tailpipe); {co2['total']} CO2e from extra food calories ({co2['total_per_distance']} {co2['per']})")
    elif electric or all_battery:
        print(f"CO2      none from the car; {co2['total']} CO2e from producing the electricity ({co2['total_per_distance']} {co2['per']})")
        if co2["grids"]:
            print("         electricity: " + " · ".join(f"{g['where']} {g['g_per_kwh']} g/kWh ({g['what']})" for g in co2["grids"]))
    else:
        print(f"CO2      {co2['exhaust']} from the exhaust ({co2['exhaust_per_distance']} {co2['per']})")
        what = "fuel and electricity" if plug and plug["kwh"] else "fuel"
        print(f"         {co2['total']} CO2e including producing the {what} ({co2['total_per_distance']} {co2['per']})")
        if co2["grids"]:
            print("         electricity: " + " · ".join(f"{g['where']} {g['g_per_kwh']} g/kWh ({g['what']})" for g in co2["grids"]))
    if co2["ferry"]:
        print(f"         includes {co2['ferry']} for the ferry (your figure)")
    if co2.get("passengers", 1) > 1:
        print(f"         per person ({co2['passengers']} people): {co2['per_passenger']} CO2e ({co2['per_passenger_per_distance']} g/passenger-{unit})")
    mfg = co2.get("manufacturing")
    if mfg:
        us = r["units"] == "us"
        mfg_rate = f"{round(mfg['g_per_km'] * KM_PER_MI):g} g/mi" if us else f"{mfg['g_per_km']:g} g/km"
        batt_kg = mfg.get("battery_kg")
        batt_s = (f", incl. {round(batt_kg / 0.45359237):,} lb battery" if us else f", incl. {batt_kg:,} kg battery") if batt_kg else ""
        print(f"         lifecycle: +{mfg['amount']} amortized manufacture ({mfg_rate}{batt_s}) -> {co2['lifecycle']} cradle-to-grave ({co2['lifecycle_per_distance']} {co2['per']})")
    pol, ne = co2.get("pollutants"), co2.get("non_exhaust")
    if pol or ne:
        aq_parts = []
        if pol and (pol.get("nox_g") or pol.get("co_g") or pol.get("voc_g")):
            aq_parts.append(f"tailpipe {pol['nox_g']:g} g NOx, {pol['co_g']:g} g CO, {pol['voc_g']:g} g VOC ({pol['standard']})")
        elif pol:
            aq_parts.append("tailpipe 0 g" if pol.get("standard") == "zero tailpipe" else f"tailpipe 0 g ({pol['standard']})")
        if ne and ne.get("pm10_g"):
            regen = f", {ne['regen_brake_reduction_pct']}% regen brake cut" if ne.get("regen_brake_reduction_pct") else ""
            wear_lbl = "tire/brake" if ne.get("road_pm10_g", 0) == 0 else "tire/brake/road"
            tot_pm = f" ({pol['total_pm25_g']:g} g total PM2.5)" if pol and pol.get("pm25_g") else ""
            aq_parts.append(f"{wear_lbl} {ne['pm25_g']:g} g PM2.5, {ne['pm10_g']:g} g PM10{regen}{tot_pm}")
        if aq_parts:
            print("Air      " + " · ".join(aq_parts))
    _print_factors(r["factors"], cur)
    if r.get("commute"):
        _print_commute(r["commute"])
    time = r["time"]
    if time["stops_s"] or time["ferry_wait_s"]:
        move = ("riding and sailing" if r["ferries"]["crossings"] else "riding") if bike else ("driving and sailing" if r["ferries"]["crossings"] else "driving")
        parts = [(time["driving_s"], move), (time["charging_s"], "charging"), (time["stops_s"], "at stops"), (time["ferry_wait_s"], "waiting for ferries")]
        print(f"Time     {_duration(time['total_s'])} in all: " + ", ".join(f"{_duration(s)} {what}" for s, what in parts if s))
    t = r["tank"]
    if t["range"]:
        print(f"Range    about {t['range']['here']:,.0f} {unit} on a full charge on this trip ({t['range']['rated']:,.0f} {unit} rated"
              + (", for a typical battery)" if t["capacity_assumed"] else ")"))
    if t.get("rated_capacity") is not None and abs(t["rated_capacity"] - t["capacity"]) >= 0.5:
        cap_note = f" usable of {t['rated_capacity']:g} {t['unit']}" + (" (typical for this class; set --tank)" if t["capacity_assumed"] else "")
    else:
        cap_note = " (typical for this class; set --tank)" if t["capacity_assumed"] else ""
    reserve_s = (f" · reserve {t['reserve']:g} {t['unit']}" if t["reserve"] > 0 else " · no reserve") if t.get("reserve") is not None else ""
    tank_lbl = "Glycogen" if bike else ("Battery" if electric else "Tank   ")
    print(f"{tank_lbl}  {t['capacity']:g} {t['unit']}{cap_note}"
          + f" · start {_share(t['start_share'])}{reserve_s} · arrive with {_share(t['arrive_share'])}")
    for f in r["fills"]:
        tag = "suggested" if f["suggested"] else "your stop"
        p_unit = "100 kcal" if bike else t["unit"]
        price = f" at {money(f['unit_price'], cur, 3)}/{p_unit}" if f["unit_price"] is not None else ""
        wait = f", {f['minutes']} min at {f['charger_kw']:g} kW{' (assumed)' if f['charger_kw_source'] == 'assumed' else ''}" if f["minutes"] else ""
        cost_s = f" = {money(f['cost'], cur)}" if f["cost"] is not None else ""
        bought_s = f"{f['bought']:,.0f}" if bike else f"{f['bought']:,.1f}"
        print(f"  {tag:<9} {f['where']:>8}  {f['at']}: +{bought_s} {t['unit']}{price}{cost_s}"
              f"  ({_share(f['level_before_share'])} → {_share(f['level_after_share'])}{wait})")
    if r["fills"] and r["pump_cost"] is not None:
        print(f"         paid {'for snacks' if bike else 'at chargers' if electric else 'at the pump'}: {money(r['pump_cost'], cur)}")
    if r["fills"] and not bike:
        print(f"         change these with {'--charge-at' if electric else '--fill'} (list {'chargers' if electric else 'places to stop'} with --stations all)")
    if ch:
        veh_w = "vehicle" if r.get("vehicle_class") in ("e-scooter", "e-motorcycle") else "car"
        how = {"yours": "your figure", "car": f"this {veh_w}'s peak", "typical": f"a typical {veh_w}'s peak"}[ch["car_kw_source"]]
        stops_word = "stop" if len(r["fills"]) == 1 else "stops"
        print(f"Charging {_duration(ch['minutes'] * 60)} on the plug at up to {ch['car_kw']} kW ({how}), plus {ch['stop_minutes']} min for the {stops_word}")
        print(f"         whole trip: about {_duration(ch['total_s'])}")
        if ch["price_sources"]:
            print(f"         public price: {'; '.join(ch['price_sources'])}")
    for w in t["warnings"]:
        print(f"Warning  {w}")
    for note in r["notes"]:
        print(f"Note     {note}")
    if r.get("show_stations"):
        _print_stations(r["stations"] or [], r)
    _print_sources(r["references"])


def _print_commute(cm: dict) -> None:
    cur, dist_u, e_u = cm["currency"], cm["distance_unit"], cm["energy_unit"]
    rt_word = "round trip" if cm["round_trip"] else "one-way"
    times = f"leave {cm['depart_time']}" + (f", return {cm['return_time']}" if cm.get("return_time") else "")
    split = f"{cm['weekdays']} weekday, {cm['weekends']} weekend" if cm["weekends"] else f"{cm['weekdays']} weekday"
    print(f"Commute  {cm['mode']} ({rt_word}, {times}; {split}; {cm['weather_basis']})")
    if cm["mode"] == "dates":
        p = cm["periods"]["dates"]
        print(f"         {p['trips']} dates ({p['start']} to {p['end']}): {money(p['cost'], cur)} "
              f"({p['distance']:,.1f} {dist_u} · {p['energy']:,.1f} {e_u} · {p['co2_kg']:,.1f} kg CO2e)")
    else:
        parts = []
        for k, lbl in (("weekly", "Weekly"), ("monthly", "Monthly"), ("annual", "Annual")):
            p = cm["periods"][k]
            parts.append(f"{lbl}: {money(p['cost'], cur)} ({p['trips']:g} trips, {p['co2_kg']:,.0f} kg CO2e)")
        print("         " + "  |  ".join(parts))
    pt = cm["per_trip"]
    per_line = f"         per commute: {money(pt['cost'], cur)} ({pt['distance']:,.1f} {dist_u}, {_duration(pt['driving_s'])})"
    if pt.get("weekday_cost") is not None and pt.get("weekend_cost") is not None:
        per_line += f"  [weekday {money(pt['weekday_cost'], cur)}, weekend {money(pt['weekend_cost'], cur)}]"
    print(per_line)
    if cm.get("passengers", 1) > 1:
        p_head = cm["periods"][cm["headline"]]
        print(f"         per person ({cm['passengers']} people): {p_head['per_passenger_co2_kg']:,.1f} kg CO2e ({pt['per_passenger_co2_kg']:,.2f} kg/commute)")
    print(f"         {cm['cadence']}")
    if cm.get("seasonal_spread"):
        sp = cm["seasonal_spread"]
        print(f"         seasonal range: {sp['lowest']['label']} {money(sp['lowest']['cost'], cur)} to "
              f"{sp['highest']['label']} {money(sp['highest']['cost'], cur)} (+{money(sp['diff'], cur)})")
    for n in cm.get("notes", []):
        print(f"         note: {n}")


def _print_factors(f: dict, cur: str) -> None:
    """What moves the cost and the CO2, the largest first."""
    if not f or not f["rows"]:
        return
    print("Factors  what moves this trip's cost and CO2e, each against its usual case (they overlap, so they don't add up)")
    sign = lambda x: f"{x:+.0%}"
    for row in f["rows"]:
        c_pct, e_pct = round(row["cost_share"] * 100), round(row["co2_share"] * 100)
        amount = f" ({'+' if row['cost_change'] > 0 else '-'}{money(abs(row['cost_change']), cur)})" if abs(row["cost_change"]) >= 0.005 else ""
        if c_pct and e_pct and abs(row["cost_share"] - row["co2_share"]) < 0.01 and c_pct == e_pct:
            effect = f"cost and CO2e {sign(row['cost_share'])}{amount}"
        else:
            bits = []
            if c_pct:
                bits.append(f"cost {sign(row['cost_share'])}{amount}")
            elif amount and not e_pct:
                bits.append(f"cost{amount}")
            if e_pct:
                bits.append(f"CO2e {sign(row['co2_share'])}")
            effect = ", ".join(bits) or "little effect"
        tag = f"  {row['rarity']}" if row["rarity"] and row["rarity"] != "usual" else ""
        print(f"  {row['name']}: {effect}{tag.upper()}")
        print(f"    {row['value']}; usual: {row['usual']}" + (f". {row['detail'][0].upper()}{row['detail'][1:]}" if row["detail"] else ""))
    if f["small"]:
        print(f"  little effect: {', '.join(x.lower() for x in f['small'])}")


def _print_sources(rows: list[dict]) -> None:
    if rows:
        print("Sources")
        for ref in rows:
            mark = "" if ref["verified"] else " (link not yet verified)"
            print(f"  - {ref['title']}" + (f": {ref['url']}" if ref["url"] else "") + mark)
        if any(ref["id"] == "osm" for ref in rows):
            print("Wrong road or address? Report it to OpenStreetMap: https://www.openstreetmap.org/fixthemap")
