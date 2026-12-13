"""Build drivewell/data/demos.json completely offline using Drive Well's real calculation pipeline.

Run from the repository root:
    python3 scripts/build_demos.py
"""

from __future__ import annotations

import itertools
import json
import math
import sys
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from drivewell import api, files, http, vehicles
from drivewell.routing import polyline
from tests.fakes import FakeWeb, make_xlsx, patch_web

OUT = ROOT / "drivewell" / "data" / "demos.json"
SAVED_ON = "2026-12-12"
DEPART = "2026-12-14 08:00"  # Monday after SAVED_ON

# ---- Realistic places (with clean addresses, never counties)

PLACES: dict[str, dict] = {
    "denver": {
        "lat": 39.7392, "lon": -104.9903,
        "display_name": "Denver, Colorado, United States",
        "address": {"city": "Denver", "state": "Colorado", "country": "United States", "country_code": "us", "ISO3166-2-lvl4": "US-CO"},
    },
    "grand junction": {
        "lat": 39.0639, "lon": -108.5506,
        "display_name": "Grand Junction, Colorado, United States",
        "address": {"city": "Grand Junction", "state": "Colorado", "country": "United States", "country_code": "us", "ISO3166-2-lvl4": "US-CO"},
    },
    "berlin": {
        "lat": 52.5200, "lon": 13.4050,
        "display_name": "Berlin, Germany",
        "address": {"city": "Berlin", "state": "Berlin", "country": "Germany", "country_code": "de", "ISO3166-2-lvl4": "DE-BE"},
    },
    "paris": {
        "lat": 48.8566, "lon": 2.3522,
        "display_name": "Paris, Île-de-France, France",
        "address": {"city": "Paris", "state": "Île-de-France", "country": "France", "country_code": "fr", "ISO3166-2-lvl4": "FR-IDF"},
    },
    "santa monica": {
        "lat": 34.0100, "lon": -118.4960,
        "display_name": "Santa Monica Pier, Santa Monica, California, United States",
        "address": {"city": "Santa Monica", "state": "California", "country": "United States", "country_code": "us", "ISO3166-2-lvl4": "US-CA"},
    },
    "downtown la": {
        "lat": 34.0522, "lon": -118.2437,
        "display_name": "Downtown Los Angeles, California, United States",
        "address": {"city": "Los Angeles", "state": "California", "country": "United States", "country_code": "us", "ISO3166-2-lvl4": "US-CA"},
    },
    "pasadena": {
        "lat": 34.1478, "lon": -118.1445,
        "display_name": "Pasadena, California, United States",
        "address": {"city": "Pasadena", "state": "California", "country": "United States", "country_code": "us", "ISO3166-2-lvl4": "US-CA"},
    },
    "long beach": {
        "lat": 33.7701, "lon": -118.1937,
        "display_name": "Long Beach, California, United States",
        "address": {"city": "Long Beach", "state": "California", "country": "United States", "country_code": "us", "ISO3166-2-lvl4": "US-CA"},
    },
    "lax": {
        "lat": 33.9416, "lon": -118.4085,
        "display_name": "Los Angeles International Airport, Los Angeles, California, United States",
        "address": {"city": "Los Angeles", "state": "California", "country": "United States", "country_code": "us", "ISO3166-2-lvl4": "US-CA"},
    },
    "dubai": {
        "lat": 25.2048, "lon": 55.2708,
        "display_name": "Dubai, United Arab Emirates",
        "address": {"city": "Dubai", "country": "United Arab Emirates", "country_code": "ae", "ISO3166-2-lvl4": "AE-DU"},
    },
    "muscat": {
        "lat": 23.5880, "lon": 58.3829,
        "display_name": "Muscat, Oman",
        "address": {"city": "Muscat", "country": "Oman", "country_code": "om", "ISO3166-2-lvl4": "OM-MA"},
    },
    "boston": {
        "lat": 42.3601, "lon": -71.0589,
        "display_name": "Boston, Massachusetts, United States",
        "address": {"city": "Boston", "state": "Massachusetts", "country": "United States", "country_code": "us", "ISO3166-2-lvl4": "US-MA"},
    },
    "washington": {
        "lat": 38.9072, "lon": -77.0369,
        "display_name": "Washington, District of Columbia, United States",
        "address": {"city": "Washington", "state": "District of Columbia", "country": "United States", "country_code": "us", "ISO3166-2-lvl4": "US-DC"},
    },
    "tokyo": {
        "lat": 35.6762, "lon": 139.6503,
        "display_name": "Tokyo, Japan",
        "address": {"city": "Tokyo", "country": "Japan", "country_code": "jp", "ISO3166-2-lvl4": "JP-13"},
    },
    "kyoto": {
        "lat": 35.0116, "lon": 135.7681,
        "display_name": "Kyoto, Japan",
        "address": {"city": "Kyoto", "country": "Japan", "country_code": "jp", "ISO3166-2-lvl4": "JP-26"},
    },
    "christchurch": {
        "lat": -43.5321, "lon": 172.6362,
        "display_name": "Christchurch, Canterbury, New Zealand",
        "address": {"city": "Christchurch", "state": "Canterbury", "country": "New Zealand", "country_code": "nz", "ISO3166-2-lvl4": "NZ-CAN"},
    },
    "queenstown": {
        "lat": -45.0312, "lon": 168.6626,
        "display_name": "Queenstown, Otago, New Zealand",
        "address": {"city": "Queenstown", "state": "Otago", "country": "New Zealand", "country_code": "nz", "ISO3166-2-lvl4": "NZ-OTA"},
    },
    "cape town": {
        "lat": -33.9249, "lon": 18.4241,
        "display_name": "Cape Town, Western Cape, South Africa",
        "address": {"city": "Cape Town", "state": "Western Cape", "country": "South Africa", "country_code": "za", "ISO3166-2-lvl4": "ZA-WC"},
    },
    "knysna": {
        "lat": -34.0351, "lon": 23.0465,
        "display_name": "Knysna, Western Cape, South Africa",
        "address": {"city": "Knysna", "state": "Western Cape", "country": "South Africa", "country_code": "za", "ISO3166-2-lvl4": "ZA-WC"},
    },
    "gqeberha": {
        "lat": -33.9608, "lon": 25.6022,
        "display_name": "Gqeberha, Eastern Cape, South Africa",
        "address": {"city": "Gqeberha", "state": "Eastern Cape", "country": "South Africa", "country_code": "za", "ISO3166-2-lvl4": "ZA-EC"},
    },
    "santiago": {
        "lat": -33.4489, "lon": -70.6693,
        "display_name": "Santiago, Chile",
        "address": {"city": "Santiago", "country": "Chile", "country_code": "cl", "ISO3166-2-lvl4": "CL-RM"},
    },
    "valparaiso": {
        "lat": -33.0472, "lon": -71.6127,
        "display_name": "Valparaíso, Chile",
        "address": {"city": "Valparaíso", "country": "Chile", "country_code": "cl", "ISO3166-2-lvl4": "CL-VS"},
    },
    "la serena": {
        "lat": -29.9027, "lon": -71.2519,
        "display_name": "La Serena, Chile",
        "address": {"city": "La Serena", "country": "Chile", "country_code": "cl", "ISO3166-2-lvl4": "CL-CO"},
    },
    "san francisco": {
        "lat": 37.8065, "lon": -122.4650,
        "display_name": "San Francisco, California, United States",
        "address": {"city": "San Francisco", "state": "California", "country": "United States", "country_code": "us", "ISO3166-2-lvl4": "US-CA"},
    },
    "sausalito": {
        "lat": 37.8591, "lon": -122.4853,
        "display_name": "Sausalito, California, United States",
        "address": {"city": "Sausalito", "state": "California", "country": "United States", "country_code": "us", "ISO3166-2-lvl4": "US-CA"},
    },
    "mount tamalpais": {
        "lat": 37.9235, "lon": -122.5965,
        "display_name": "Mount Tamalpais, California, United States",
        "address": {"city": "Mill Valley", "state": "California", "country": "United States", "country_code": "us", "ISO3166-2-lvl4": "US-CA"},
    },
}


# ---- Realistic multi-waypoint curves ([lon, lat]) per leg so Leaflet draws authentic highway corridors

LEG_PATHS: dict[tuple[str, str], list[tuple[float, float]]] = {
    # I-70 West: Denver -> Idaho Springs -> Eisenhower Tunnel -> Silverthorne -> Vail -> Glenwood Springs -> Rifle -> Grand Junction
    ("denver", "grand junction"): [
        (-104.9903, 39.7392), (-105.2211, 39.7260), (-105.5136, 39.7425),
        (-105.6975, 39.7061), (-105.9135, 39.6795), (-106.0706, 39.6333),
        (-106.2160, 39.5305), (-106.3742, 39.6403), (-106.8286, 39.6553),
        (-107.3248, 39.5505), (-107.7831, 39.5347), (-108.1510, 39.3720),
        (-108.5506, 39.0639),
    ],
    # Berlin -> Leipzig/Halle -> Erfurt -> Frankfurt -> Saarbrücken -> Metz -> Reims -> Paris
    ("berlin", "paris"): [
        (13.4050, 52.5200), (12.3731, 51.3397), (11.0299, 50.9848),
        (9.6752, 50.5558), (8.6821, 50.1109), (7.7689, 49.4401),
        (6.9969, 49.2402), (6.1757, 49.1193), (4.0317, 49.2583),
        (3.1500, 48.9800), (2.3522, 48.8566),
    ],
    # LA Metro 5 stops: Santa Monica -> Downtown LA -> Pasadena -> Long Beach -> LAX
    ("santa monica", "downtown la"): [
        (-118.4960, 34.0100), (-118.4420, 34.0280), (-118.3750, 34.0340),
        (-118.3100, 34.0370), (-118.2437, 34.0522),
    ],
    ("downtown la", "pasadena"): [
        (-118.2437, 34.0522), (-118.2180, 34.0820), (-118.1870, 34.1130),
        (-118.1580, 34.1390), (-118.1445, 34.1478),
    ],
    ("pasadena", "long beach"): [
        (-118.1445, 34.1478), (-118.1530, 34.0720), (-118.1680, 33.9800),
        (-118.1980, 33.8750), (-118.1937, 33.7701),
    ],
    ("long beach", "lax"): [
        (-118.1937, 33.7701), (-118.2600, 33.8250), (-118.3200, 33.8900),
        (-118.3650, 33.9280), (-118.4085, 33.9416),
    ],
    # Dubai -> Hatta (E44) -> Sohar -> Barka -> Muscat (Route 1)
    ("dubai", "muscat"): [
        (55.2708, 25.2048), (55.5500, 25.0500), (55.8600, 24.9100),
        (56.1270, 24.8010), (56.4500, 24.6800), (56.7094, 24.3643),
        (57.2800, 23.9400), (57.8860, 23.6787), (58.3829, 23.5880),
    ],
    # I-95 corridor: Boston -> Providence -> New Haven -> NYC -> Trenton -> Philadelphia -> Wilmington -> Baltimore -> Washington DC
    ("boston", "washington"): [
        (-71.0589, 42.3601), (-71.4128, 41.8240), (-72.1000, 41.3550),
        (-72.9279, 41.3083), (-73.9600, 40.8500), (-74.1724, 40.7357),
        (-74.7429, 40.2171), (-75.1652, 39.9526), (-75.5484, 39.7391),
        (-76.6122, 39.2904), (-77.0369, 38.9072),
    ],
    # Tōmei / Shin-Tōmei: Tokyo -> Yokohama -> Gotemba -> Shizuoka -> Hamamatsu -> Nagoya -> Otsu -> Kyoto
    ("tokyo", "kyoto"): [
        (139.6503, 35.6762), (139.4600, 35.4600), (138.9347, 35.3088),
        (138.3828, 34.9756), (137.7261, 34.7108), (136.9066, 35.1815),
        (136.2600, 35.1500), (135.8680, 35.0179), (135.7681, 35.0116),
    ],
    # NZ South Island: Christchurch -> Ashburton -> Geraldine -> Fairlie -> Lake Tekapo -> Twizel -> Omarama -> Lindis Pass -> Cromwell -> Queenstown
    ("christchurch", "queenstown"): [
        (172.6362, -43.5321), (171.7500, -43.9000), (171.2440, -44.0920),
        (170.8290, -44.1010), (170.4771, -44.0047), (170.0970, -44.2570),
        (169.9700, -44.4920), (169.6400, -44.5880), (169.2000, -45.0390),
        (168.6626, -45.0312),
    ],
    # South Africa Garden Route (N2): Cape Town -> Grabouw -> Swellendam -> Mossel Bay -> George -> Knysna -> Plettenberg Bay -> Storms River -> Gqeberha
    ("cape town", "knysna"): [
        (18.4241, -33.9249), (19.0150, -34.1520), (19.6500, -34.1600),
        (20.4417, -34.0226), (21.2580, -34.0930), (22.1460, -34.1830),
        (22.4617, -33.9630), (23.0465, -34.0351),
    ],
    ("knysna", "gqeberha"): [
        (23.0465, -34.0351), (23.3716, -34.0527), (23.8890, -33.9720),
        (24.4800, -34.0250), (24.9100, -34.0300), (25.6022, -33.9608),
    ],
    # Chile: Santiago -> Ruta 68 -> Valparaíso -> Ruta 5 Norte -> Los Vilos -> Ovalle/Tongoy -> La Serena
    ("santiago", "valparaiso"): [
        (-70.6693, -33.4489), (-70.9500, -33.4200), (-71.2100, -33.3600),
        (-71.4100, -33.2400), (-71.6127, -33.0472),
    ],
    ("valparaiso", "la serena"): [
        (-71.6127, -33.0472), (-71.5000, -32.7800), (-71.2300, -32.4500),
        (-71.5120, -31.9120), (-71.5500, -31.2800), (-71.5800, -30.5800),
        (-71.4900, -30.2500), (-71.2519, -29.9027),
    ],
    # Bay Area classic bike climb: San Francisco -> Golden Gate Bridge -> Marin Headlands -> Sausalito -> Mt. Tamalpais -> San Francisco
    ("san francisco", "sausalito"): [
        (-122.4650, 37.8065), (-122.4783, 37.8199), (-122.4995, 37.8270),
        (-122.4900, 37.8380), (-122.4853, 37.8591),
    ],
    ("sausalito", "mount tamalpais"): [
        (-122.4853, 37.8591), (-122.5150, 37.8820), (-122.5450, 37.9060),
        (-122.5750, 37.9040), (-122.6050, 37.9120), (-122.5965, 37.9235),
    ],
    ("mount tamalpais", "san francisco"): [
        (-122.5965, 37.9235), (-122.6040, 37.9040), (-122.5780, 37.8750),
        (-122.5400, 37.8480), (-122.4995, 37.8270), (-122.4783, 37.8199),
        (-122.4650, 37.8065),
    ],
}


# ---- Realistic road segments (km, speed_kph, limit_kph, road_class, density, admin_idx)

LEG_EDGES: dict[tuple[str, str], tuple[list[dict], list[tuple]]] = {
    ("denver", "grand junction"): (
        [{"country_code": "US", "state_code": "CO"}],
        [
            (12, 55, 55, "primary", 9, 0),
            (88, 100, 105, "motorway", 3, 0),    # Foothills climb to Eisenhower Tunnel
            (65, 105, 105, "motorway", 2, 0),    # Silverthorne -> Vail Pass -> Vail
            (92, 113, 113, "motorway", 2, 0),    # Vail -> Glenwood Canyon -> Glenwood Springs
            (126, 121, 121, "motorway", 1, 0),   # Glenwood Springs -> Rifle -> Grand Junction
            (9, 45, 45, "residential", 8, 0),
        ],
    ),
    ("berlin", "paris"): (
        [{"country_code": "DE", "state_code": "BE"}, {"country_code": "DE", "state_code": "HE"}, {"country_code": "FR", "state_code": "IDF"}],
        [
            (12, 42, 50, "residential", 12, 0),
            (295, 130, None, "motorway", 2, 0),  # German Autobahn (advisory / unlimited)
            (315, 130, None, "motorway", 2, 1),  # A4/A5/A6 to Saarbrücken
            (418, 126, 130, "motorway", 2, 2),   # French A4 Autoroute de l'Est
            (14, 38, 50, "residential", 13, 2),
        ],
    ),
    ("santa monica", "downtown la"): (
        [{"country_code": "US", "state_code": "CA"}],
        [
            (4, 32, 40, "residential", 13, 0),
            (18, 62, 105, "motorway", 10, 0),    # Morning rush on I-10 East
            (4, 28, 40, "secondary", 14, 0),
        ],
    ),
    ("downtown la", "pasadena"): (
        [{"country_code": "US", "state_code": "CA"}],
        [
            (3, 30, 40, "secondary", 13, 0),
            (13, 78, 97, "motorway", 8, 0),      # Arroyo Seco Parkway (SR-110)
            (3, 36, 45, "residential", 10, 0),
        ],
    ),
    ("pasadena", "long beach"): (
        [{"country_code": "US", "state_code": "CA"}],
        [
            (4, 38, 45, "secondary", 10, 0),
            (42, 82, 105, "motorway", 9, 0),     # I-710 South afternoon traffic
            (4, 36, 45, "residential", 10, 0),
        ],
    ),
    ("long beach", "lax"): (
        [{"country_code": "US", "state_code": "CA"}],
        [
            (4, 35, 45, "secondary", 10, 0),
            (28, 72, 105, "motorway", 11, 0),    # I-405 / I-105 evening rush
            (4, 30, 40, "primary", 13, 0),
        ],
    ),
    ("dubai", "muscat"): (
        [{"country_code": "AE", "state_code": "DU"}, {"country_code": "OM", "state_code": "MA"}],
        [
            (14, 52, 60, "primary", 10, 0),
            (126, 118, 120, "motorway", 2, 0),   # E44 across Dubai desert to Hatta
            (35, 90, 100, "primary", 2, 1),      # Hajar mountain crossing into Oman
            (262, 118, 120, "motorway", 2, 1),   # Batinah Expressway -> Sohar -> Muscat
            (13, 48, 60, "primary", 9, 1),
        ],
    ),
    ("boston", "washington"): (
        [
            {"country_code": "US", "state_code": "MA"},
            {"country_code": "US", "state_code": "CT"},
            {"country_code": "US", "state_code": "NY"},
            {"country_code": "US", "state_code": "NJ"},
            {"country_code": "US", "state_code": "PA"},
            {"country_code": "US", "state_code": "DE"},
            {"country_code": "US", "state_code": "MD"},
            {"country_code": "US", "state_code": "DC"},
        ],
        [
            (8, 38, 45, "residential", 12, 0),
            (92, 105, 105, "motorway", 4, 0),
            (178, 105, 105, "motorway", 4, 1),
            (62, 92, 97, "motorway", 9, 2),
            (138, 108, 105, "motorway", 5, 3),
            (62, 100, 105, "motorway", 6, 4),
            (36, 105, 105, "motorway", 4, 5),
            (122, 105, 105, "motorway", 5, 6),
            (12, 36, 45, "secondary", 12, 7),
        ],
    ),
    ("tokyo", "kyoto"): (
        [{"country_code": "JP", "state_code": "13"}],
        [
            (14, 38, 50, "primary", 13, 0),
            (108, 95, 100, "motorway", 5, 0),    # Tōmei Tokyo -> Gotemba foothills
            (208, 112, 120, "motorway", 3, 0),   # Shin-Tōmei Shizuoka -> Nagoya
            (113, 100, 100, "motorway", 4, 0),   # Meishin Nagoya -> Kyoto
            (12, 36, 50, "secondary", 12, 0),
        ],
    ),
    ("christchurch", "queenstown"): (
        [{"country_code": "NZ", "state_code": "CAN"}, {"country_code": "NZ", "state_code": "OTA"}],
        [
            (10, 48, 50, "residential", 8, 0),
            (130, 98, 100, "primary", 2, 0),     # Canterbury Plains SH1 / SH79
            (135, 92, 100, "primary", 1, 0),     # Mackenzie Basin & Lake Tekapo SH8
            (95, 86, 100, "primary", 1, 1),      # Omarama -> Lindis Pass -> Tarras
            (106, 94, 100, "primary", 2, 1),     # Cromwell -> Kawarau Gorge -> Queenstown
            (9, 44, 50, "residential", 7, 1),
        ],
    ),
    ("cape town", "knysna"): (
        [{"country_code": "ZA", "state_code": "WC"}],
        [
            (12, 48, 60, "primary", 10, 0),
            (46, 92, 100, "primary", 4, 0),      # Sir Lowry's Pass & Elgin Valley
            (320, 114, 120, "trunk", 2, 0),      # N2 Overberg -> Mossel Bay
            (102, 102, 120, "trunk", 3, 0),      # Mossel Bay -> George -> Wilderness -> Knysna
            (8, 46, 60, "residential", 7, 0),
        ],
    ),
    ("knysna", "gqeberha"): (
        [{"country_code": "ZA", "state_code": "WC"}, {"country_code": "ZA", "state_code": "EC"}],
        [
            (6, 46, 60, "residential", 7, 0),
            (96, 104, 120, "trunk", 2, 0),       # Plettenberg Bay -> Bloukrans / Tsitsikamma
            (153, 114, 120, "trunk", 2, 1),      # Humansdorp -> Gqeberha
            (12, 48, 60, "primary", 9, 1),
        ],
    ),
    ("santiago", "valparaiso"): (
        [{"country_code": "CL", "state_code": "RM"}, {"country_code": "CL", "state_code": "VS"}],
        [
            (10, 42, 50, "primary", 12, 0),
            (54, 108, 120, "motorway", 4, 0),    # Ruta 68 through Lo Prado & Zapata tunnels
            (46, 104, 120, "motorway", 4, 1),    # Casablanca Valley -> Valparaíso descent
            (8, 36, 50, "secondary", 11, 1),
        ],
    ),
    ("valparaiso", "la serena"): (
        [{"country_code": "CL", "state_code": "VS"}, {"country_code": "CL", "state_code": "CO"}],
        [
            (10, 44, 50, "primary", 10, 0),
            (142, 112, 120, "motorway", 3, 0),   # Ruta 5 Norte (Pan-American Highway)
            (310, 116, 120, "motorway", 2, 1),   # Los Vilos -> Ovalle turnoff -> Coquimbo
            (10, 42, 50, "secondary", 9, 1),
        ],
    ),
    ("san francisco", "sausalito"): (
        [{"country_code": "US", "state_code": "CA"}],
        [
            (4, 35, 40, "secondary", 8, 0),    # Crissy Field & Golden Gate Bridge approach
            (6, 40, 45, "secondary", 3, 0),    # Marin Headlands / Hawk Hill loop
            (4, 35, 40, "secondary", 6, 0),    # Descent into Sausalito
        ],
    ),
    ("sausalito", "mount tamalpais"): (
        [{"country_code": "US", "state_code": "CA"}],
        [
            (6, 40, 45, "secondary", 6, 0),    # Sausalito to Mill Valley
            (18, 45, 55, "secondary", 2, 0),   # Panoramic Hwy & Ridgecrest climb to Mt. Tam
        ],
    ),
    ("mount tamalpais", "san francisco"): (
        [{"country_code": "US", "state_code": "CA"}],
        [
            (16, 45, 55, "secondary", 2, 0),   # Pantoll & coastal descent back to Marin Headlands
            (6, 40, 45, "secondary", 3, 0),    # Headlands & Golden Gate Bridge
            (4, 35, 40, "secondary", 8, 0),    # Back to Crissy Field, San Francisco
        ],
    ),
}


def _piecewise(knots: list[tuple[float, float]]) -> Callable[[float, float], float]:
    """Piecewise-linear elevation profile from (fraction 0..1, meters) knots."""
    def height(km: float, total: float) -> float:
        if total <= 0:
            return knots[0][1]
        frac = min(1.0, max(0.0, km / total))
        for (f0, h0), (f1, h1) in itertools.pairwise(knots):
            if frac <= f1:
                t = (frac - f0) / max(1e-9, f1 - f0)
                return round(h0 + (h1 - h0) * t, 1)
        return knots[-1][1]
    return height


def _resample_path(waypoints: list[tuple[float, float]], steps: int = 40) -> list[list[float]]:
    """Resample a multi-waypoint [lon, lat] path into `steps + 1` evenly spaced points."""
    cum = [0.0]
    for (x0, y0), (x1, y1) in itertools.pairwise(waypoints):
        cum.append(cum[-1] + math.hypot(x1 - x0, y1 - y0))
    total = cum[-1] or 1.0
    out = []
    for i in range(steps + 1):
        target = total * i / steps
        for j in range(len(cum) - 1):
            if target <= cum[j + 1] or j == len(cum) - 2:
                span = max(1e-12, cum[j + 1] - cum[j])
                t = (target - cum[j]) / span
                x = waypoints[j][0] + (waypoints[j + 1][0] - waypoints[j][0]) * t
                y = waypoints[j][1] + (waypoints[j + 1][1] - waypoints[j][1]) * t
                out.append([round(x, 5), round(y, 5)])
                break
    return out


# ---- Realistic EIA prices (US states) & FX rates

DEMO_EIA = {
    ("SCO", "EPMR"): 3.05, ("SCO", "EPMP"): 3.75, ("SCO", "EPD2D"): 3.45,
    ("SCA", "EPMR"): 4.45, ("SCA", "EPMP"): 4.85, ("SCA", "EPD2D"): 4.75,
    ("SMA", "EPMR"): 3.25, ("SMA", "EPMP"): 4.05, ("SMA", "EPD2D"): 3.85,
    ("R1X", "EPMR"): 3.20, ("R1X", "EPMP"): 3.98, ("R1X", "EPD2D"): 3.80,
    ("SNY", "EPMR"): 3.35, ("SNY", "EPMP"): 4.12, ("SNY", "EPD2D"): 3.95,
    ("R1Y", "EPMR"): 3.15, ("R1Y", "EPMP"): 3.90, ("R1Y", "EPD2D"): 3.75,
    ("NUS", "EPMR"): 3.15, ("NUS", "EPMP"): 3.95, ("NUS", "EPD2D"): 3.68,
}

DEMO_EIA_ELECTRICITY = [
    {"period": "2026-09", "stateid": "CO", "stateDescription": "Colorado", "price": "15.20"},
    {"period": "2026-09", "stateid": "CA", "stateDescription": "California", "price": "31.50"},
    {"period": "2026-09", "stateid": "MA", "stateDescription": "Massachusetts", "price": "30.20"},
    {"period": "2026-09", "stateid": "CT", "stateDescription": "Connecticut", "price": "28.40"},
    {"period": "2026-09", "stateid": "NY", "stateDescription": "New York", "price": "24.80"},
    {"period": "2026-09", "stateid": "NJ", "stateDescription": "New Jersey", "price": "19.10"},
    {"period": "2026-09", "stateid": "PA", "stateDescription": "Pennsylvania", "price": "18.20"},
    {"period": "2026-09", "stateid": "DE", "stateDescription": "Delaware", "price": "16.80"},
    {"period": "2026-09", "stateid": "MD", "stateDescription": "Maryland", "price": "17.40"},
    {"period": "2026-09", "stateid": "DC", "stateDescription": "District of Columbia", "price": "17.90"},
    {"period": "2026-09", "stateid": "US", "stateDescription": "U.S. Total", "price": "17.50"},
]

FX_RATES = {
    "EUR": 0.924, "GBP": 0.772, "CAD": 1.434, "AUD": 1.540, "NZD": 1.715,
    "JPY": 154.5, "ZAR": 18.10, "AED": 3.6725, "OMR": 0.3845, "CLP": 965.0,
    "CHF": 0.882, "MXN": 20.15, "BRL": 5.95,
}


def _epa_json(vehicle_id: str) -> dict | None:
    """Serve an exact record from Drive Well's built-in EPA copy in fueleconomy.gov JSON shape."""
    r = vehicles._copy().get(str(vehicle_id))
    if not r:
        return None
    out = {
        "id": r["id"], "year": r["year"], "make": r["make"], "model": r["model"],
        "trany": r["trany"], "fuelType1": r["fuelType1"], "atvType": r["atvType"] or None,
        "VClass": r["VClass"],
    }
    if r["atvType"] == "EV":
        out |= {"cityE": r["city"], "highwayE": r["highway"], "combE": r["combined"], "range": r["range"]}
    else:
        out |= {"city08": r["city"], "highway08": r["highway"], "comb08": r["combined"], "range": r["range"]}
        if r.get("ev_combined"):
            out |= {"cityE": r["ev_city"], "highwayE": r["ev_highway"], "combE": r["ev_combined"], "rangeA": r["ev_range"]}
    return out


def _snap_stations(legs: list[tuple[str, str]], stations: list[tuple[float, float, dict]]) -> list[tuple[float, float, dict]]:
    """Snap each station coordinate onto the nearest point of the resampled route polyline so it sits on the highway."""
    pts: list[list[float]] = []
    for a, b in legs:
        path = LEG_PATHS.get((a, b)) or list(reversed(LEG_PATHS[(b, a)]))
        pts.extend(_resample_path(path, steps=40))
    snapped = []
    for lat, lon, tags in stations:
        best_lon, best_lat = min(pts, key=lambda p: (p[0] - lon) ** 2 + (p[1] - lat) ** 2)
        snapped.append((best_lat, best_lon, tags))
    return snapped


class DemoWeb(FakeWeb):
    """Offline mock internet tuned for realistic regional routes, weather, stations & offline vehicle DB."""

    def __init__(self, *, height, timezone: str, temp_base_c: float, wind: tuple[float, float] = (3.0, 270.0),
                 chargers: list[tuple[float, float, dict]] | None = None,
                 fuel_stations: list[tuple[float, float, dict]] | None = None):
        super().__init__(stations=fuel_stations or [], eia=DEMO_EIA, height=height, wind=wind, rain=0.0)
        self.timezone = timezone
        self.temp_base_c = temp_base_c
        self.chargers = chargers or []

    def _lookup_coord(self, lat: float, lon: float) -> dict:
        best_key, best_d = None, 999.0
        for key, p in PLACES.items():
            d = math.hypot(p["lat"] - lat, p["lon"] - lon)
            if d < best_d:
                best_key, best_d = key, d
        p = PLACES[best_key]
        return {
            "lat": str(p["lat"]), "lon": str(p["lon"]),
            "display_name": p["display_name"],
            "address": dict(p["address"]),
        }

    def get_json(self, url: str, params: dict | None = None, **kw):
        params = params or {}
        if "/ws/rest/vehicle/" in url and "/menu/" not in url:
            vid = url.rsplit("/", 1)[1]
            hit = _epa_json(vid)
            if hit is not None:
                return hit
            raise http.FetchError("offline snapshot mode")
        if "fueleconomy.gov" in url:
            raise http.FetchError("offline snapshot mode")
        if url.endswith("/reverse"):
            return self._lookup_coord(float(params["lat"]), float(params["lon"]))
        if url.endswith("/search"):
            q = params.get("q", "").lower()
            for key, p in PLACES.items():
                if key in q or p["display_name"].lower() in q:
                    return [{
                        "lat": str(p["lat"]), "lon": str(p["lon"]),
                        "display_name": p["display_name"],
                        "address": dict(p["address"]),
                    }]
            return []
        if "electricity/retail-sales" in url:
            return {"response": {"data": DEMO_EIA_ELECTRICITY}}
        if "frankfurter" in url and "/v2/" in url:
            return [{"date": SAVED_ON, "base": "USD", "quote": q, "rate": r} for q, r in FX_RATES.items()]
        if "frankfurter" in url:
            return {"amount": 1.0, "base": "USD", "date": SAVED_ON, "rates": FX_RATES}
        return super().get_json(url, params, **kw)

    def get_bytes(self, url: str, params: dict | None = None, **kw) -> bytes:
        if "/d/2_en" in url:
            from drivewell import world_prices
            rows = [["in EUR", "Euro-super 95  (I)", "Gas oil automobile\nDieselkraftstoff (I)", "GPL pour moteur"],
                    [46363, "1000 l", "1000 l", "1000 l"]]
            prices_95 = {"DE": 1740, "FR": 1820}
            prices_d = {"DE": 1660, "FR": 1710}
            return make_xlsx(rows + [
                [name, prices_95.get(code, 1780), prices_d.get(code, 1690), None if code == "MT" else 980]
                for name, code in world_prices.EU.items()
            ] + [["EUR27 average", 1760, 1680, 980]])
        return super().get_bytes(url, params, **kw)

    def weather(self, url: str, params: dict):
        zone = self.timezone
        out = []
        for lat, lon in zip(params["latitude"].split(","), params["longitude"].split(",")):
            begin = datetime.fromisoformat(params["start_date"]).replace(tzinfo=ZoneInfo(zone))
            end = datetime.fromisoformat(params["end_date"]).replace(tzinfo=ZoneInfo(zone)) + timedelta(days=1)
            times = list(range(int(begin.timestamp()), int(end.timestamp()), 3600))
            temps = []
            for t in times:
                hour = datetime.fromtimestamp(t, tz=ZoneInfo(zone)).hour
                # Smooth diurnal curve: coolest at 06:00, warmest at 15:00
                diurnal = -3.0 * math.cos((hour - 6) * math.pi / 9.0) if 6 <= hour <= 15 else -2.0
                temps.append(round(self.temp_base_c + diurnal, 1))
            out.append({
                "latitude": float(lat), "longitude": float(lon), "timezone": zone, "utc_offset_seconds": 0,
                "hourly": {
                    "time": times,
                    "temperature_2m": temps,
                    "wind_speed_10m": [self.wind[0]] * len(times),
                    "wind_direction_10m": [self.wind[1]] * len(times),
                    "precipitation": [0.0] * len(times),
                },
            })
        return out if len(out) > 1 else out[0]

    def post_form(self, url: str, fields: dict, **_):
        self.calls.append((url, fields))
        query = fields.get("data", "")
        if "charging_station" in query:
            return {"elements": [
                {"type": "node", "id": 1000 + i, "lat": lat, "lon": lon, "tags": {"amenity": "charging_station", **tags}}
                for i, (lat, lon, tags) in enumerate(self.chargers)
            ]}
        return {"elements": [
            {"type": "node", "id": 2000 + i, "lat": lat, "lon": lon, "tags": {"amenity": "fuel", **tags}}
            for i, (lat, lon, tags) in enumerate(self.stations)
        ]}

    def _name(self, loc) -> str:
        best_key, best_d = None, 999.0
        for key, p in PLACES.items():
            d = math.hypot(p["lat"] - loc["lat"], p["lon"] - loc["lon"])
            if d < best_d:
                best_key, best_d = key, d
        if best_key is not None and best_d < 0.05:
            return best_key
        return super()._name(loc)

    def _route(self, a: str, b: str):
        if (a, b) in LEG_EDGES:
            return LEG_EDGES[(a, b)]
        if (b, a) in LEG_EDGES:
            admins, edges = LEG_EDGES[(b, a)]
            return admins, list(reversed(edges))
        return super()._route(a, b)

    def _points(self, la, lb, edges):
        self._legs_seen = getattr(self, "_legs_seen_next", [])
        a, b = self._name(la), self._name(lb)
        if (a, b) in LEG_PATHS:
            return _resample_path(LEG_PATHS[(a, b)], steps=40)
        if (b, a) in LEG_PATHS:
            return _resample_path(list(reversed(LEG_PATHS[(b, a)])), steps=40)
        return super()._points(la, lb, edges)

    def post_json(self, url: str, payload, **kw):
        # Ensure Valhalla height query uses realistic cumulative km
        if url.endswith("/height"):
            pts = polyline.decode(payload["encoded_polyline"])
            from drivewell.stations import cumulative_km
            total = cumulative_km(pts)[-1]
            step = payload["resample_distance"]
            kms = [i * step / 1000 for i in range(int(total * 1000 / step) + 1)] + [total]
            return {"range_height": [[km * 1000, self.height(km, total)] for km in kms]}
        return super().post_json(url, payload, **kw)


def _stop(key: str, time: str | None = None) -> dict:
    p = PLACES[key]
    entry = {"place": p["display_name"], "at": f"{p['lat']:.6f},{p['lon']:.6f}"}
    if time:
        entry["time"] = time
    return entry


# ---- Demo definitions (5 featured for the unobtrusive blank-state quick strip + 5 more covering every world region)

DEMO_SPECS: list[dict] = [
    {
        "id": "us-ev",
        "title": "Rockies EV & Charging",
        "subtitle": "Denver → Grand Junction · I-70 mountain climb, regen braking & fast charging",
        "region": "North America",
        "featured": True,
        "mode": "estimate",
        "cli": (
            'python3 -m drivewell estimate "Denver, CO" "Grand Junction, CO" '
            '--car "2024 Tesla Model Y Long Range AWD" --depart "2026-12-14 08:00"'
        ),
        "trip": {
            "depart": DEPART,
            "units": "metric",
            "currency": "USD",
            "stops": [_stop("denver"), _stop("grand junction")],
            "cars": [{"car": "2024 Tesla Model Y Long Range AWD", "id": "47913"}],
        },
        "env": {
            "timezone": "America/Denver",
            "temp_base_c": 1.0,
            "wind": (4.0, 280.0),
            # Denver (1609m) -> Eisenhower Tunnel (3401m) -> Silverthorne (2670m) -> Vail Pass (3251m) -> Glenwood (1756m) -> Grand Junction (1397m)
            "height": _piecewise([(0.0, 1609), (0.24, 3401), (0.31, 2670), (0.40, 3251), (0.64, 1756), (1.0, 1397)]),
            "chargers": [
                (39.6333, -106.0706, {"name": "Silverthorne Tesla Supercharger", "operator": "Tesla", "socket:tesla_supercharger": "12", "socket:tesla_supercharger:output": "250 kW"}),
                (39.5505, -107.3248, {"name": "Glenwood Springs Supercharger", "operator": "Tesla", "socket:tesla_supercharger": "8", "socket:tesla_supercharger:output": "250 kW"}),
                (39.5347, -107.7831, {"name": "Rifle Fast Chargers", "operator": "Electrify America", "socket:type1_combo": "4", "socket:type1_combo:output": "150 kW"}),
            ],
        },
    },
    {
        "id": "bike-marin-climb",
        "title": "Cycling Marin Headlands",
        "subtitle": "San Francisco → Sausalito → Mount Tamalpais · Coastal climb, carb burn & banana math",
        "region": "North America",
        "featured": True,
        "mode": "estimate",
        "cli": (
            'python3 -m drivewell estimate "San Francisco, CA" "Sausalito, CA" "Mount Tamalpais, CA" '
            '--round-trip --preset bicycle --depart "2026-12-14 08:00"'
        ),
        "trip": {
            "depart": DEPART,
            "round_trip": True,
            "units": "metric",
            "currency": "USD",
            "stops": [_stop("san francisco"), _stop("sausalito"), _stop("mount tamalpais")],
            "cars": [{"preset": "bicycle"}],
        },
        "env": {
            "timezone": "America/Los_Angeles",
            "temp_base_c": 14.5,
            "wind": (4.5, 290.0),
            # SF Crissy Field (8m) -> Golden Gate (75m) -> Hawk Hill (280m) -> Sausalito (5m) -> Panoramic Hwy (490m) -> Mt. Tam East Peak (740m) -> Pantoll (450m) -> Headlands (260m) -> SF (8m)
            "height": _piecewise([(0.0, 8), (0.07, 75), (0.14, 280), (0.22, 5), (0.42, 490), (0.59, 740), (0.72, 450), (0.86, 260), (0.94, 75), (1.0, 8)]),
        },
    },
    {
        "id": "eu-cross-border",
        "title": "Europe Cross-Border",
        "subtitle": "Berlin → Paris · NEDC/WLTP→EPA rating, Autobahn speeds & DE/FR fuel grades",
        "region": "Europe",
        "featured": True,
        "mode": "estimate",
        "cli": (
            'python3 -m drivewell estimate "Berlin" "Paris" '
            '--car "2018 Skoda Octavia" --vehicle-id eu-2b83217a --depart "2026-12-14 08:00"'
        ),
        "trip": {
            "depart": DEPART,
            "units": "metric",
            "currency": "EUR",
            "stops": [_stop("berlin"), _stop("paris")],
            "cars": [{"car": "2018 Skoda Octavia", "id": "eu-2b83217a"}],
        },
        "env": {
            "timezone": "Europe/Berlin",
            "temp_base_c": 4.5,
            "wind": (3.5, 250.0),
            "height": _piecewise([(0.0, 34), (0.25, 210), (0.45, 390), (0.65, 230), (0.85, 130), (1.0, 35)]),
            "fuel_stations": [
                (50.5558, 9.6752, {"name": "Autohof Fulda Nord", "brand": "Aral"}),
                (49.4401, 7.7689, {"name": "Raststätte Waldmohr", "brand": "Shell"}),
                (49.1193, 6.1757, {"name": "Aire de Metz-Saint-Privat", "brand": "TotalEnergies"}),
                (49.2583, 4.0317, {"name": "Aire de Reims-Champagne", "brand": "TotalEnergies"}),
            ],
        },
    },
    {
        "id": "metro-day",
        "title": "LA Full-Day Errands (5 stops)",
        "subtitle": "Santa Monica → Downtown LA → Pasadena → Long Beach → LAX · Rush-hour traffic & cold starts",
        "region": "Metro / Local",
        "featured": True,
        "mode": "estimate",
        "cli": (
            'python3 -m drivewell estimate "Santa Monica Pier, Santa Monica, CA" '
            '"Downtown Los Angeles, CA" "Pasadena, CA" "Long Beach, CA" '
            '"Los Angeles International Airport, CA" --car "2020 Honda Civic 4Dr" '
            '--vehicle-id 42153 --depart "2026-12-14 08:00" '
            '--stop-time "2=1h30min" --stop-time "3=4h" --stop-time "4=1h"'
        ),
        "trip": {
            "depart": DEPART,
            "units": "metric",
            "currency": "USD",
            "stops": [
                _stop("santa monica"),
                _stop("downtown la", time="1h30min"),
                _stop("pasadena", time="4h"),
                _stop("long beach", time="1h"),
                _stop("lax"),
            ],
            "cars": [{"car": "2020 Honda Civic 4Dr", "id": "42153"}],
        },
        "env": {
            "timezone": "America/Los_Angeles",
            "temp_base_c": 18.0,
            "wind": (2.5, 260.0),
            "height": _piecewise([(0.0, 12), (0.20, 93), (0.36, 263), (0.72, 10), (1.0, 38)]),
            "fuel_stations": [
                (34.0370, -118.3100, {"name": "Chevron Mid-City", "brand": "Chevron"}),
                (34.1390, -118.1580, {"name": "Shell Arroyo Parkway", "brand": "Shell"}),
                (33.8750, -118.1980, {"name": "Arco Long Beach Blvd", "brand": "ARCO"}),
            ],
        },
    },
    {
        "id": "middle-east",
        "title": "Middle East Desert Highway",
        "subtitle": "Dubai, UAE → Muscat, Oman · Custom cross-border prices, Hajar Pass & AED/OMR FX",
        "region": "Middle East",
        "featured": True,
        "mode": "estimate",
        "cli": (
            'python3 -m drivewell estimate "Dubai, United Arab Emirates" "Muscat, Oman" '
            '--car "2022 Toyota RAV4" --vehicle-id 44991 --depart "2026-12-14 08:00" '
            '--price-for "AE=2.65 AED/L" --price-for "OM=0.239 OMR/L" --currency AED --units metric'
        ),
        "trip": {
            "depart": DEPART,
            "units": "metric",
            "currency": "AED",
            "price_for": ["AE=2.65 AED/L", "OM=0.239 OMR/L"],
            "stops": [_stop("dubai"), _stop("muscat")],
            "cars": [{"car": "2022 Toyota RAV4", "id": "44991"}],
        },
        "env": {
            "timezone": "Asia/Dubai",
            "temp_base_c": 26.5,
            "wind": (3.5, 310.0),
            # Dubai coast (8m) -> Desert dunes (260m) -> Hajar Mountain pass at Hatta (680m) -> Sohar coast (12m) -> Muscat (15m)
            "height": _piecewise([(0.0, 8), (0.20, 240), (0.34, 680), (0.52, 25), (1.0, 15)]),
            "fuel_stations": [
                (24.8010, 56.1270, {"name": "ADNOC Hatta", "brand": "ADNOC"}),
                (24.3643, 56.7094, {"name": "Oman Oil Sohar", "brand": "Oman Oil"}),
                (23.6787, 57.8860, {"name": "Shell Barka Highway", "brand": "Shell"}),
            ],
        },
    },
    {
        "id": "compare-powertrains",
        "title": "Compare: Gas vs PHEV vs EV",
        "subtitle": "Boston → Washington, DC · 2020 Civic vs 2024 Prius Prime vs 2024 Model 3",
        "region": "North America",
        "featured": False,
        "mode": "compare",
        "cli": (
            'python3 -m drivewell compare "Boston, MA" "Washington, DC" '
            '--car "2020 Honda Civic 4Dr; id=42153" '
            '--car "2024 Toyota Prius Prime; id=47500" '
            '--car "2024 Tesla Model 3 Long Range AWD; id=47908" '
            '--depart "2026-12-14 08:00"'
        ),
        "trip": {
            "depart": DEPART,
            "units": "metric",
            "currency": "USD",
            "stops": [_stop("boston"), _stop("washington")],
            "cars": [
                {"car": "2020 Honda Civic 4Dr", "id": "42153"},
                {"car": "2024 Toyota Prius Prime", "id": "47500"},
                {"car": "2024 Tesla Model 3 Long Range AWD", "id": "47908"},
            ],
        },
        "env": {
            "timezone": "America/New_York",
            "temp_base_c": 4.0,
            "wind": (3.0, 290.0),
            "height": _piecewise([(0.0, 12), (0.15, 75), (0.42, 18), (0.70, 35), (1.0, 20)]),
            "chargers": [
                (41.8240, -71.4128, {"name": "Providence I-95 Supercharger", "operator": "Tesla", "socket:tesla_supercharger": "12", "socket:tesla_supercharger:output": "250 kW"}),
                (41.3083, -72.9279, {"name": "New Haven Supercharger", "operator": "Tesla", "socket:tesla_supercharger": "12", "socket:tesla_supercharger:output": "250 kW"}),
                (40.7357, -74.1724, {"name": "Newark Turnpike Supercharger", "operator": "Tesla", "socket:tesla_supercharger": "16", "socket:tesla_supercharger:output": "250 kW"}),
                (40.2171, -74.7429, {"name": "Trenton Travel Plaza Supercharger", "operator": "Tesla", "socket:tesla_supercharger": "16", "socket:tesla_supercharger:output": "250 kW"}),
                (39.7391, -75.5484, {"name": "Delaware House Supercharger", "operator": "Tesla", "socket:tesla_supercharger": "16", "socket:tesla_supercharger:output": "250 kW"}),
                (39.2904, -76.6122, {"name": "Baltimore I-95 Supercharger", "operator": "Tesla", "socket:tesla_supercharger": "12", "socket:tesla_supercharger:output": "250 kW"}),
            ],
            "fuel_stations": [
                (41.3083, -72.9279, {"name": "I-95 Milford Service Plaza", "brand": "Mobil"}),
                (39.7391, -75.5484, {"name": "Delaware Welcome Center", "brand": "Sunoco"}),
            ],
        },
    },
    {
        "id": "east-asia",
        "title": "Tokyo → Kyoto Expressway",
        "subtitle": "Tōmei & Shin-Tōmei · Local JPY fuel price, JIS grades & Mt. Fuji foothills",
        "region": "Asia",
        "featured": False,
        "mode": "estimate",
        "cli": (
            'python3 -m drivewell estimate "Tokyo, Japan" "Kyoto, Japan" '
            '--car "2024 Toyota Prius" --vehicle-id 47243 --depart "2026-12-14 08:00" '
            '--price-for "JP=175 JPY/L" --currency JPY --units metric'
        ),
        "trip": {
            "depart": DEPART,
            "units": "metric",
            "currency": "JPY",
            "price_for": ["JP=175 JPY/L"],
            "stops": [_stop("tokyo"), _stop("kyoto")],
            "cars": [{"car": "2024 Toyota Prius", "id": "47243"}],
        },
        "env": {
            "timezone": "Asia/Tokyo",
            "temp_base_c": 9.5,
            "wind": (2.5, 300.0),
            # Tokyo (20m) -> Gotemba Mt. Fuji foothills (460m) -> Shizuoka (25m) -> Nagoya (15m) -> Otsu pass (240m) -> Kyoto (50m)
            "height": _piecewise([(0.0, 20), (0.24, 460), (0.40, 25), (0.72, 15), (0.90, 240), (1.0, 50)]),
            "fuel_stations": [
                (35.3088, 138.9347, {"name": "Ashigara Service Area ENEOS", "brand": "ENEOS"}),
                (34.7108, 137.7261, {"name": "Hamamatsu Service Area Idemitsu", "brand": "Idemitsu"}),
            ],
        },
    },
    {
        "id": "oceania",
        "title": "New Zealand South Island EV",
        "subtitle": "Christchurch → Queenstown · Built-in NZ prices, Southern Alps & NZ Road User Charges",
        "region": "Oceania",
        "featured": False,
        "mode": "estimate",
        "cli": (
            'python3 -m drivewell estimate "Christchurch, New Zealand" "Queenstown, New Zealand" '
            '--car "2024 Tesla Model Y Long Range AWD" --vehicle-id 47913 '
            '--depart "2026-12-14 08:00" --currency NZD --units metric'
        ),
        "trip": {
            "depart": DEPART,
            "units": "metric",
            "currency": "NZD",
            "stops": [_stop("christchurch"), _stop("queenstown")],
            "cars": [{"car": "2024 Tesla Model Y Long Range AWD", "id": "47913"}],
        },
        "env": {
            "timezone": "Pacific/Auckland",
            "temp_base_c": 19.0,
            "wind": (4.0, 315.0),
            # Christchurch (15m) -> Fairlie (300m) -> Lake Tekapo (710m) -> Omarama (430m) -> Lindis Pass (971m) -> Cromwell (210m) -> Queenstown (310m)
            "height": _piecewise([(0.0, 15), (0.34, 300), (0.48, 710), (0.64, 430), (0.73, 971), (0.87, 210), (1.0, 310)]),
            "chargers": [
                (-44.0047, 170.4771, {"name": "ChargeNet Lake Tekapo Hypercharger", "operator": "ChargeNet", "socket:type2_combo": "4", "socket:type2_combo:output": "150 kW"}),
                (-44.4920, 169.9700, {"name": "Tesla Supercharger Omarama", "operator": "Tesla", "socket:type2_combo": "6", "socket:type2_combo:output": "250 kW"}),
                (-45.0390, 169.2000, {"name": "ChargeNet Cromwell", "operator": "ChargeNet", "socket:type2_combo": "2", "socket:type2_combo:output": "150 kW"}),
            ],
        },
    },
    {
        "id": "africa",
        "title": "South Africa Garden Route",
        "subtitle": "Cape Town → Knysna → Gqeberha · Coastal N2 highway, ZAR custom price & ULP 95",
        "region": "Africa",
        "featured": False,
        "mode": "estimate",
        "cli": (
            'python3 -m drivewell estimate "Cape Town, South Africa" "Knysna, South Africa" '
            '"Gqeberha, South Africa" --car "2020 Toyota Corolla" --vehicle-id 41213 '
            '--depart "2026-12-14 08:00" --stop-time "2=2h" '
            '--price-for "ZA=22.5 ZAR/L" --currency ZAR --units metric'
        ),
        "trip": {
            "depart": DEPART,
            "units": "metric",
            "currency": "ZAR",
            "price_for": ["ZA=22.5 ZAR/L"],
            "stops": [_stop("cape town"), _stop("knysna", time="2h"), _stop("gqeberha")],
            "cars": [{"car": "2020 Toyota Corolla", "id": "41213"}],
        },
        "env": {
            "timezone": "Africa/Johannesburg",
            "temp_base_c": 23.0,
            "wind": (4.5, 160.0),
            # Cape Town (25m) -> Sir Lowry's Pass (452m) -> Swellendam (130m) -> Mossel Bay (30m) -> Knysna (18m) -> Storms River (230m) -> Gqeberha (20m)
            "height": _piecewise([(0.0, 25), (0.08, 452), (0.30, 130), (0.50, 30), (0.64, 18), (0.80, 230), (1.0, 20)]),
            "fuel_stations": [
                (-34.0226, 20.4417, {"name": "Engen 1Stop Swellendam", "brand": "Engen"}),
                (-33.9630, 22.4617, {"name": "Shell Ultra City George", "brand": "Shell"}),
                (-33.9720, 23.8890, {"name": "TotalEnergies Tsitsikamma", "brand": "TotalEnergies"}),
            ],
        },
    },
    {
        "id": "south-america",
        "title": "Chile Coastal & Andes Foothills",
        "subtitle": "Santiago → Valparaíso → La Serena · Andean passes, Pan-American Hwy & CLP price",
        "region": "South America",
        "featured": False,
        "mode": "estimate",
        "cli": (
            'python3 -m drivewell estimate "Santiago, Chile" "Valparaíso, Chile" '
            '"La Serena, Chile" --car "2022 Subaru Outback AWD" --vehicle-id 43865 '
            '--depart "2026-12-14 08:00" --stop-time "2=1h30min" '
            '--price-for "CL=1300 CLP/L" --currency CLP --units metric'
        ),
        "trip": {
            "depart": DEPART,
            "units": "metric",
            "currency": "CLP",
            "price_for": ["CL=1300 CLP/L"],
            "stops": [_stop("santiago"), _stop("valparaiso", time="1h30min"), _stop("la serena")],
            "cars": [{"car": "2022 Subaru Outback AWD", "id": "43865"}],
        },
        "env": {
            "timezone": "America/Santiago",
            "temp_base_c": 22.0,
            "wind": (3.5, 220.0),
            # Santiago (570m) -> Lo Prado Pass (780m) -> Valparaíso (15m) -> coastal hills (340m) -> Los Vilos (20m) -> coastal plateau (280m) -> La Serena (28m)
            "height": _piecewise([(0.0, 570), (0.08, 780), (0.20, 15), (0.38, 340), (0.58, 20), (0.80, 280), (1.0, 28)]),
            "fuel_stations": [
                (-33.2400, -71.4100, {"name": "Copec Casablanca", "brand": "Copec"}),
                (-31.9120, -71.5120, {"name": "Copec Los Vilos Ruta 5", "brand": "Copec"}),
                (-30.5800, -71.5800, {"name": "Shell Socos Ruta 5", "brand": "Shell"}),
            ],
        },
    },
]


def _build_one(spec: dict) -> dict:
    trip_cfg, notes = files.check(spec["trip"])
    if notes:
        raise RuntimeError(f"demo {spec['id']} produced unexpected trip notes: {notes}")

    env = spec["env"]
    stop_keys = []
    for s in trip_cfg["stops"]:
        lat, lon = (float(x) for x in s["at"].split(","))
        stop_keys.append(min(PLACES, key=lambda k: math.hypot(PLACES[k]["lat"] - lat, PLACES[k]["lon"] - lon)))
    legs = list(itertools.pairwise(stop_keys))
    fake = DemoWeb(
        height=env["height"],
        timezone=env["timezone"],
        temp_base_c=env["temp_base_c"],
        wind=env.get("wind", (3.0, 270.0)),
        chargers=_snap_stations(legs, env.get("chargers") or []),
        fuel_stations=_snap_stations(legs, env.get("fuel_stations") or []),
    )

    with patch_web(fake):
        # 1. Produce page_trip via api.read_file so cars carry offline-resolved `found` & `kind`
        read = api.read_file(files.dump(trip_cfg, "json"), f"{spec['id']}.json")
        if read.get("problem"):
            raise RuntimeError(f"demo {spec['id']} read_file problem: {read['problem']}")
        page_trip = read["trip"]

        # 2. Run Drive Well's real estimate or compare pipeline + api.for_page()
        if spec["mode"] == "compare":
            body = files.to_body({k: v for k, v in trip_cfg.items() if k != "cars"})
            body["cars"] = trip_cfg["cars"]
            raw_result = api.compare(body)
        else:
            body = files.to_body(trip_cfg)
            raw_result = api.estimate(body)
        page_result = api.for_page(raw_result)
        page_result.pop("trip_id", None)

    return {
        "id": spec["id"],
        "title": spec["title"],
        "subtitle": spec["subtitle"],
        "region": spec["region"],
        "featured": bool(spec["featured"]),
        "mode": spec["mode"],
        "saved_on": SAVED_ON,
        "cli": spec["cli"],
        "trip": trip_cfg,
        "page_trip": page_trip,
        "result": page_result,
    }


def main() -> None:
    demos = [_build_one(spec) for spec in DEMO_SPECS]
    payload = {
        "version": api.PAGE,
        "saved_on": SAVED_ON,
        "demos": demos,
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(payload, indent=2, ensure_ascii=False) + "\n"
    OUT.write_text(text, encoding="utf-8")

    print(f"Wrote {len(demos)} demos to {OUT.relative_to(ROOT)} ({len(text) / 1024:.1f} KB, PAGE={api.PAGE}):")
    for d in demos:
        r = d["result"]
        if d["mode"] == "compare":
            cars = ", ".join(f"{c['name']} ({c['cost']:.2f} {r['currency']}, {c['co2_kg']:.0f} kg CO2)" for c in r["cars"])
            print(f"  [{'*' if d['featured'] else ' '}] {d['id']:20s} {r['distance']:.0f} {r['distance_unit']} | {cars}")
        else:
            fills = len(r.get("fills") or [])
            rcs = r.get("road_charges") or []
            rc = ", " + ", ".join(f"RUC={x['amount']:.2f} {x['currency']}" for x in rcs) if rcs else ""
            print(
                f"  [{'*' if d['featured'] else ' '}] {d['id']:20s} {r['distance']:.0f} {r['distance_unit']} | "
                f"{r['total_cost']:.2f} {r['cost']['currency']} | {r['emissions']['total_kg']:.0f} kg CO2 | "
                f"{fills} stop(s){rc} | geom={len(r.get('geometry') or [])} pts"
            )


if __name__ == "__main__":
    main()
