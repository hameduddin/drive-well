# Drive Well

Estimate what a road trip or bike ride costs in fuel, electricity, or food energy anywhere in the world. Drive Well combines real road speeds, elevation, weather, traffic, trailers, vehicle efficiency ratings, and local fuel or electricity prices across states and countries, and plans refueling, charging, or cycling nutrition stops along the route.

It runs from a single codebase as a command-line tool, a local or hosted web application, and a standard-I/O MCP server. Built on **Python 3.10+ using only the standard library** (zero third-party `pip` dependencies; Python 3.11+ is required to read TOML trip files), licensed under **Apache 2.0**.

- **Live demo (embedded):** [benchwork.ca/tools/drivewell/](https://benchwork.ca/tools/drivewell/)
- **Live demo (standalone):** [drivewell.benchwork.ca](https://drivewell.benchwork.ca)

---

## Key Capabilities

- **Driving (ICE, HEV, PHEV, EV, and heavy vehicles):** Models speed limits and road classes, stop-and-go traffic, cold starts, ambient temperature, wind, rain, elevation and regenerative braking, vehicle load (fuel weight from tank settings, passengers + cargo, or flat payload in `kg`/`lb`/`st`), trailers, and local fuel or electricity prices converted into one currency. Plans fuel or DC fast-charging stops (with charging taper curves and battery health) and compares 2 to 8 vehicles side by side.
- **Commuting & recurring cost projections:** Project weekly, monthly, annual, or specific calendar-date commuting costs (including weekday/weekend splits, morning/evening departure and return times, 12-month 5-year ERA5 seasonal weather with toggle, optional summer price adjustment, EV daily home charging vs. ICE fill-up cadence).
- **Vehicles and ratings:** Built-in catalogues covering US EPA (1978-2027), Canada NRCan (1995-2025), Europe EEA (2012-2019), UK VCA (2020-2025), and Open EV Data (2023-2025), plus 15 built-in presets for heavy-duty pickups, vans, RVs, box trucks, semis, motorcycles & scooters (petrol and electric), and bicycles. Every rating is converted to EPA's 2008 basis before calculation, and every result reports the exact figure and source used.
- **Motorcycles & scooters:** Six built-in presets (`scooter-50`, `scooter-125`, `motorcycle-commuter`, `motorcycle-touring`, `e-scooter`, `e-motorcycle`, also matched via `--car motorcycle`, `--car "50cc scooter"`, `--car e-scooter`, etc.) with native Valhalla `motorcycle` / `motor_scooter` routing (avoiding motorways for 50 cc / urban scooters), exposed-rider aerodynamic drag, practical top-speed caps, high rider+luggage weight sensitivity, AC charging speeds, and EMEP/EEA COPERT L-category air-pollutant & lifecycle models.
- **Cycling physics and physiology:** Select **Bicycle** (under *Truck, RV, motorcycle or bike*, or `--preset bicycle` / `--car bicycle`) to model cycling energy with 0% downhill regeneration, headwind, wet roads, carbohydrate expenditure (`kcal`), snack equivalents, climbing VAM, hydration and sodium needs, fueling mix, `0 g` tailpipe CO2, CO2e saved versus a gasoline car, and suggested water and snack stops.
- **Road Trips Library (1,134 offline routes):** Pre-geocoded catalog of 1,012 scenic driving routes and 122 cycling rides worldwide compiled from national scenic byway registries (FHWA, Norwegian Scenic Routes), tourism boards, cycling federations, and UNESCO lists. Filter by mode, region, season, theme, duration, country, rating, or EV readiness, and load straight into the planner (`--trip`, `--season-date`).
- **7 Offline Explore Labs:** Interactive physics and energy calculators in the web UI (Speed, Cold & Errands, EV Charging, Hills & Towing, Grid CO2, Cycling with 4 charts, and Your Trip for your latest estimate), plus 6 standalone CLI labs (`explore speed|temp|charging|towing|grid|cycling`) and an inline concept glossary (`explain`).
- **10 Offline Quick Demos:** Bundled snapshots across North America, Europe, Asia, Oceania, Africa, the Middle East, South America, multi-powertrain comparisons, urban errands, and cycling that load immediately without network calls (`drivewell demo`).
- **Import, export, and navigation links:** Read and write trip files in TOML, YAML, and JSON; import stop lists from CSV, GeoJSON, GPX, KML, KMZ, plain text, or pasted Google Maps / Apple Maps URLs (`--from-url`); export GPX, KML, ICS calendar, or Markdown summaries (`--export`); and generate navigation links (`--links`) for Google Maps, Apple Maps, Waze, ABRP, PlugShare, and OpenStreetMap.
- **Stop-order optimization and cost attribution:** Optimize stop order for `cost`, `co2`, `driving-time`, or `total-time` (up to 8 reorderable intermediate stops, capped at 60 map-server requests), and inspect a ranked breakdown of the main factors driving trip cost and life-cycle CO2e.
- **Three interfaces, one engine:** Shared calculation engine across the CLI (`drivewell` / `python3 -m drivewell`), web UI (`serve`), and Model Context Protocol server (`mcp`, exposing 10 tools).

---

## Quick Start

### Requirements

- **Python 3.10+** (standard library only; Python **3.11+** needed to read `.toml` trip files).
- **Node.js** (only needed to run the browser-script unit tests in `tests/page_check.js`).

Without installing the package, run commands from the repository root with `python3 -m drivewell`. Once installed (`pip install -e .` or `pip install .`), the `drivewell` command is available directly.

### Run the Web UI locally

```sh
python3 -m drivewell serve
```

This opens `http://127.0.0.1:8000` (use `--port 8001 --no-open` to pick another port or skip opening a browser tab). The server reads `drivewell/static/index.html` once at startup; stop it with `Ctrl-C`, restart it, and reload after editing the page. Opening `index.html` directly from disk does not work.

### Common CLI examples

```sh
# Driving estimate with a catalogue car
python3 -m drivewell "Boston, MA" "New York, NY" --car "2020 Honda Civic 4Dr"

# Heavy pickup towing a camper trailer
python3 -m drivewell Chicago Denver --preset hd-pickup-diesel --trailer camper --trailer-weight 7000lb --start-fuel 3/4

# Electric vehicle with departure time (hourly forecast/historical weather and traffic)
python3 -m drivewell Denver "Grand Junction, CO" --car "2024 Tesla Model Y Long Range AWD" --depart "2026-12-13 08:00"

# Commuting cost (5 round trips/week with morning/evening times and seasonal weather)
python3 -m drivewell "Cambridge, MA" "Boston, MA" --car "2020 Honda Civic 4Dr" --commute 5/week --commute-depart 08:00 --return-depart 17:30

# Loaded car with passengers & cargo (or flat --payload in kg, lb, or st)
python3 -m drivewell "Boston, MA" "New York, NY" --car "2020 Honda Civic 4Dr" --passengers 4 --passenger-weight 75kg --cargo 50kg

# Cycling estimate
python3 -m drivewell "San Francisco, CA" "Sausalito, CA" --preset bicycle

# Compare 2 to 8 vehicles on the same route
python3 -m drivewell compare Berlin Paris --car "2018 Skoda Octavia" --car "2024 Tesla Model 3" --car "l100km=8; name=Our van"

# Optimize stop order for lowest cost
python3 -m drivewell Berlin Köln Hamburg Leipzig München --l100km 7 --depart "2026-12-14 07:00" --optimize-stops cost

# Browse and estimate from the offline Road Trips Library
python3 -m drivewell trips --region europe --theme mountain
python3 -m drivewell trips --mode cycling --region north-america
python3 -m drivewell estimate --trip us-big-sur-pch --season-date --car "2020 Honda Civic 4Dr"

# Offline demos, Explore labs, and concept glossary
python3 -m drivewell demo us-ev --snapshot
python3 -m drivewell explore speed --vehicle ev --speed 120
python3 -m drivewell explore cycling --distance 50 --climb 500
python3 -m drivewell explain charging-taper

# Trip files, URL imports, navigation links, and exports
python3 -m drivewell estimate --config trip.toml --links --export gpx:trip.gpx --export ics:trip.ics
python3 -m drivewell estimate --from-url "https://www.google.com/maps/dir/Boston,+MA/New+York,+NY" --mpg 30
```

### MCP Server (stdio)

Drive Well includes a JSON-RPC 2.0 Model Context Protocol (MCP) server over standard input and output supporting protocol versions `2026-07-28` down to `2024-11-05`:

```sh
python3 -m drivewell mcp
```

Standard JSON stdio client configuration:

```json
{
  "mcpServers": {
    "drivewell": {
      "command": "python3",
      "args": ["-m", "drivewell", "mcp"]
    }
  }
}
```

Exposed tools: `estimate_trip`, `compare_cars`, `order_stops`, `find_cars`, `find_road_trips`, `list_presets`, `list_fuel_grades`, `explain_concept`, `read_trip_file`, and `write_trip_file`. The OpenStreetMap usage limits below apply to MCP calls as well.

---

## Documentation

| Document | Contents |
|---|---|
| [docs/CLI.md](docs/CLI.md) | Complete CLI subcommand guide, flags, trip file and stop-list formats, exports, and environment variables |
| [docs/MODELS.md](docs/MODELS.md) | Fuel, EV, towing, temperature, elevation, charging, emissions, cost-factor, and cycling physiology models |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | Module layout, end-to-end trip pipeline, HTTP API, MCP surface, theme/embed protocol, and security model |
| [docs/SELF_HOSTING.md](docs/SELF_HOSTING.md) | Local setup, API keys, Cloud Run + Cloudflare Worker ($0/month), Cloudflare Containers, Docker, and theming |
| [docs/REFERENCES.md](docs/REFERENCES.md) | Full bibliography of every data source, physical constant, and method with verified links |

---

## How Estimates Work (Summary)

1. **Routing and geocoding:** Stops can be street addresses, named places, cities, or `lat,lon`. Local runs use Nominatim (search and reverse geocoding), Photon (lightweight typing suggestions, disabled with `DRIVEWELL_PHOTON_URL=off`), and Valhalla (road speeds, limits, classes, borders, truck routing, and elevation) with OSRM as fallback. Setting `DRIVEWELL_ORS_KEY` switches routing, elevation, and geocoding/autocomplete to OpenRouteService.
2. **Energy and weather:** Vehicle ratings are adjusted per road segment for speed limits, `--max-speed`, towing limits, stop-and-go traffic, elevation gain/loss (with regeneration for HEV/PHEV/EV and 0% for ICE and bicycles), wind, wet roads, altitude air density, cold starts (EMEP/EEA COPERT for ICE), and ambient temperature (AAA 2026 city/highway data for HEV/EV). Weather is looked up by default via Open-Meteo (forecast up to ~2 weeks ahead, 5-year historical average further ahead, historical weather for past dates; override with `--temp` or `--temp-model off`).
3. **Prices, grades, and refueling:** Each state or country is priced separately for the fuel grade the vehicle needs (`drivewell fuels COUNTRY` inspects 44 countries' octane and ethanol/biodiesel blends) and converted into one currency via Frankfurter. Tank and battery simulation places stops at real stations or DC fast chargers along the route (`--fill`, `--charge-at`, `--stations`). Ferries and tolls are not looked up automatically; enter your own figures (`--ferry-fare`, `--ferry-co2`, `--ferry-wait`, `--tolls`) to include them in totals. New Zealand road user charges (NZ$76/1,000 km for EV/diesel, NZ$38/1,000 km for petrol PHEV) are added automatically.
4. **Emissions and attribution:** Reports tailpipe CO2, well-to-wheel CO2e (UK 2026 fuel factors; Ember/OWID country grids, EPA eGRID 2023 US state/regional grids, and ECCC NIR Canadian provincial/territorial grids), per-passenger CO2e, tailpipe air pollutants (NOx, exhaust PM2.5, CO, VOC), non-exhaust tyre/brake/road PM2.5 and PM10 (with EV/hybrid regenerative-braking credit), and amortized vehicle/battery manufacturing CO2e (cradle-to-grave lifecycle), alongside a ranked breakdown of cost and CO2e drivers.

### Vehicle Catalogue Coverage

| Region / Group | Source | Years |
|---|---|---|
| United States | EPA (fueleconomy.gov + built-in copy; 1978-1983 lab data converted to 2008 basis via 40 CFR 600.210-08) | 1978-2027 |
| Canada (models absent from US list) | Natural Resources Canada | 1995-2025 |
| Europe | European Environment Agency (sales averages by model, fuel, and power) | 2012-2019 |
| United Kingdom | Vehicle Certification Agency | 2020-2025 |
| Electric cars elsewhere | Open EV Data | 2023-2025 |
| Heavy pickups, vans, RVs, trucks, motorcycles, scooters, bicycles | Built-in presets (`drivewell presets`) | Built-in |

European ratings after 2019 for Volkswagen, BMW, Audi, and Škoda are not in the VCA/EEA tables, and petrol models sold only in Japan, Korea, Australia, India, or China are not listed; enter your own `--mpg`, `--mpg-imp`, `--l100km`, or `--kwh100km` figure for unlisted vehicles.

---

## Data Sources and Optional Keys

Drive Well runs locally with zero API keys. Keys can be passed via environment variables, `~/.config/drivewell/env` (`KEY=value` lines; legacy `~/.config/tripfuel/env` is still read as a fallback), or the macOS Keychain. Keys are never written to trip files, logs, cache keys, or URLs. Run `python3 -m drivewell check` to verify every service and key without printing secrets.

| Data | Source | Optional Key / Configuration |
|---|---|---|
| US fuel and electricity prices | EIA API v2 | Optional: macOS Keychain `api-key.EIA`, `DRIVEWELL_EIA_KEY`, or `EIA_API_KEY` (free, [register](https://www.eia.gov/opendata/register.php)); falls back to EIA's rate-limited `DEMO_KEY` |
| EU fuel prices | European Commission, Weekly Oil Bulletin (95 petrol, diesel, LPG; weekly) | None |
| UK fuel prices | gov.uk weekly road fuel prices | None |
| Canadian fuel prices | Statistics Canada, by province (monthly) | None |
| Western Australian fuel prices | FuelWatch (daily) | None |
| Rest of Australia and New Zealand fuel prices | **Built-in copy** (`drivewell/data/default_prices.json`, late 2026 weekly averages; AU 95/98 estimated from WA gaps; non-WA AIP figures omitted when `DRIVEWELL_PUBLIC=1`) | None |
| European household electricity | Eurostat (half-yearly) | None |
| Household electricity (GB, CA, AU, NZ) | **Built-in copy** (Ofgem cap, Hydro-Québec comparison, Finder, MBIE survey) | None |
| Public fast-charger prices | **Built-in copy** (`drivewell/data/charging_prices.json`, 33 countries) | None |
| Routes, speed limits, and elevation | Valhalla (FOSSGIS public server), OSRM fallback, or OpenRouteService | None locally; optional `DRIVEWELL_ORS_KEY` for public hosting (free, [sign up](https://account.heigit.org/)) |
| Places and autocomplete | OpenStreetMap (Nominatim + Photon), or OpenRouteService Pelias | None locally; uses `DRIVEWELL_ORS_KEY` when set |
| Weather (temperature, wind, rain) | Open-Meteo (CC BY 4.0) | None; **non-commercial use only** on the free tier |
| Exchange rates | Frankfurter (ECB + other central banks) | None |
| Fuel and charging stations | OpenStreetMap (Overpass): NextGIS if keyed, then `overpass.private.coffee` | Optional (recommended): macOS Keychain `api-key.nextGISoverpass`, `DRIVEWELL_NEXTGIS_KEY`, or `NEXTGIS_OVERPASS_KEY` |

Built-in price tables do not update themselves; Drive Well warns when any fuel price is more than 60 days old. For regions without a feed, pass `--price` or `--price-for` (or fill in the highlighted price box in the web UI). You can point Drive Well at self-hosted map servers with `DRIVEWELL_VALHALLA_URL`, `DRIVEWELL_OSRM_URL`, `DRIVEWELL_NOMINATIM_URL`, `DRIVEWELL_PHOTON_URL` (or `off`), `DRIVEWELL_OVERPASS_URL`, `DRIVEWELL_TILE_URL`, `DRIVEWELL_TILE_CREDIT`, or `DRIVEWELL_ROUTER=osrm` (legacy `TRIPFUEL_*` variable names still work as fallbacks).

---

## OpenStreetMap Usage Policy

Maps, addresses, routes, and stations come from [OpenStreetMap](https://www.openstreetmap.org/copyright) (ODbL, contributors) through volunteer-operated servers. Read [Nominatim's usage policy](https://operations.osmfoundation.org/policies/nominatim/) and the [tile usage policy](https://operations.osmfoundation.org/policies/tiles/) before sharing or modifying Drive Well.

| Service | Policy Requirement | How Drive Well Complies |
|---|---|---|
| Address search (Nominatim) | At most 1 req/s across all users, no search-as-you-type, no bulk look-ups, cache answers, identify the app | Searches only on Find, map click, or estimate; caches for 30 days; caps stop-list imports at 50 stops; paces via `drivewell/http.py` |
| Map tiles (`tile.openstreetmap.org`) | Visible credit, normal viewing only, no bulk downloading or offline caching | Loads only visible viewport tiles; `DRIVEWELL_TILE_URL` and `DRIVEWELL_TILE_CREDIT` switch tile providers |
| Routing (FOSSGIS Valhalla and OSRM) | At most 1 req/s, identify the app, visible credit and "fix the map" link, no heavy use | Paces all requests at <= 1 req/s, sends `User-Agent` and `X-Client-Id`, caches for 24 hours, caps stop optimization at 8 stops and 60 requests |
| Stations (Overpass) | `overpass-api.de` is reserved for the OSM community | Never uses `overpass-api.de`; queries NextGIS (when keyed) or [overpass.private.coffee](https://overpass.private.coffee/) |
| Suggestions ([Photon](https://photon.komoot.io/)) | Very occasional searches on the free server | Debounces typing, sends coordinates rounded to ~10 km, backs off after errors; disable with `DRIVEWELL_PHOTON_URL=off` |

- **Personal use only on shared volunteer servers.** Before hosting Drive Well publicly or for multiple users, configure `DRIVEWELL_ORS_KEY` (OpenRouteService), run your own map servers, or use a commercial provider.
- **Do not run live look-ups in a loop** over batches of trips or addresses.

---

## Public Hosting, Self-Hosting, and Theming

For public websites or shared deployments, set `DRIVEWELL_ORS_KEY` and `DRIVEWELL_PUBLIC=1`:

- **OpenRouteService (`DRIVEWELL_ORS_KEY`):** Moves routing, inline 3D route elevation, and Pelias geocoding/autocomplete off volunteer OSM servers onto OpenRouteService (free tier: 2,000 directions/day and 3,000 geocodes/day; elevation is returned inside the directions response, and commercial use is allowed with automatic attribution).
- **Public mode (`DRIVEWELL_PUBLIC=1`) and server hardening:** `DRIVEWELL_PUBLIC=1` enables per-IP sliding-window rate limiting, ORS-only routing (no fallback to volunteer OSM servers) when `DRIVEWELL_ORS_KEY` is set, a larger Explore trip-basis cache, and omits static non-WA Australian AIP fuel prices while keeping live WA FuelWatch prices active. Independently, `drivewell serve` always enforces `DRIVEWELL_ALLOWED_HOSTS` Host/Origin checks, serves `/healthz`, and supports optional Cloudflare Turnstile (`TURNSTILE_SECRET`) and origin-locking (`DRIVEWELL_PROXY_SECRET`).
- **Deployment options:**
  - **Google Cloud Run (`us-west1`) + Cloudflare Workers Free ($0/month):** Always-free container backend behind an edge-caching Cloudflare Worker (`deploy/cloudrun/`).
  - **Cloudflare Worker + Cloudflare Containers:** Integrated Worker + container bundle (`deploy/cloudflare/`).
  - **Docker anywhere:** Standard root `Dockerfile` running Python 3.12 stdlib as a non-root user.
- **Pluggable themes and embedding:** Layer a custom theme stylesheet (`drivewell/static/themes/<name>.css`) with `DRIVEWELL_THEME` or `?theme=<name>`, add a host site back-link with `DRIVEWELL_PARENT_URL` / `DRIVEWELL_PARENT_NAME`, restrict framing with `DRIVEWELL_FRAME_ANCESTORS`, and embed cleanly via `/?theme=<name>&embed=1&color=light|dark` with `postMessage` sync and full-screen expand.

See [docs/SELF_HOSTING.md](docs/SELF_HOSTING.md) for full instructions.

---

## Development and Testing

### Running the offline test suite

```sh
python3 -m unittest discover -s tests -t .
```

All tests run completely offline against a fake network (`tests/fakes.py`) and a Node.js browser harness (`tests/page_check.js`).

### Keeping local price caches fresh

```sh
python3 -m drivewell data update                  # refresh stale fuel/electricity caches
python3 -m drivewell data status                  # inspect last update timestamps
python3 scripts/install_auto_update.py --dry-run  # preview daily scheduled refresh (launchd / cron / Task Scheduler)
```

### Rebuilding data tables and citations

- Built-in vehicle, charging, grid CO2, road trip, and demo tables live under `drivewell/data/` and are rebuilt via `scripts/build_*.py`.
- Every data source and method is registered in `drivewell/references.py`. After updating citations, regenerate the bibliography:

```sh
python3 -m drivewell sources --markdown > docs/REFERENCES.md
```

---

## License and Attribution

Drive Well is licensed under the **Apache License, Version 2.0**. See [LICENSE](LICENSE) for the full license text, [NOTICE](NOTICE) for third-party library and public data attributions (including OpenStreetMap ODbL, OpenRouteService, Open-Meteo CC BY 4.0 non-commercial free tier, and the public-mode omission of static non-WA Australian fuel prices), and [docs/REFERENCES.md](docs/REFERENCES.md) for full source citations.
