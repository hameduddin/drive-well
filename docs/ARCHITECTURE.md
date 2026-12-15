# Drive Well Architecture

This document describes the internal architecture of Drive Well: its module structure, end-to-end trip calculation pipeline, HTTP and MCP interfaces, theme/embed adapter contract, security and rate-limiting layers, caching strategy, and offline test harness.

---

## Design Principles

1. **Python 3.10+ standard library only:** Zero third-party Python dependencies (`pip` is not required). Reading TOML trip files uses `tomllib` (Python 3.11+); YAML and `.xlsx` parsing are implemented in minimal stdlib modules (`yamlite.py`, `xlsx.py`).
2. **Single shared engine across CLI, Web, and MCP:** `drivewell/cli.py` defines every trip option and builds `trip.TripRequest` via `build_request()`. `drivewell/api.py` validates JSON dicts directly against the CLI option definitions and delegates to `cli.build_request()` and `trip.plan_trip()`. As a result, a new CLI option automatically propagates to the web API and MCP tool schemas (`drivewell/mcp.py`).
3. **Consistent test-cycle basis and full provenance:** Every vehicle rating (US EPA, Canada NRCan, EU EEA, UK VCA, Open EV Data) is normalized to EPA's 2008 5-cycle basis before modelling, and every estimate reports the exact fuel-economy figure used plus cited source IDs from `drivewell/references.py`.
4. **Offline-first deterministic testing:** The test suite never touches the network. HTTP calls are intercepted via `tests/fakes.py` (`FakeWeb` + `patch_web`), and the web UI's inline JavaScript is exercised directly in Node.js via `tests/page_check.js`.
5. **Fail-closed security and polite shared-server usage:** All outbound requests flow through `drivewell/http.py`, which enforces strict 1 req/s pacing on volunteer OpenStreetMap servers, scrubs secrets from error messages, and caps optimizer requests. Public deployments layer Host/Origin validation, optional shared proxy secrets, per-IP sliding-window rate limiting, and fail-closed Turnstile verification.

---

## Module Map

### Core package (`drivewell/`)

| Module | Responsibility |
|---|---|
| `__init__.py`, `__main__.py` | Package version (`0.2.0`) and `python3 -m drivewell` entry point (`cli.main()`). |
| `cli.py` | Argument parser for all 15 subcommands, `_prepare_argv()` negative-value rewriting, `build_request()`, terminal progress display, and CLI formatters. |
| `api.py` | Shared dict-based API over `cli.build_request()`: type coercion (`typed()`), `estimate()`, `compare()`, `order()` (with `optimizing` lock), `commute_cost()`, `for_page()` (`PAGE = 3`), `money()`, `read_file()`, `write_file()`, `export_result()`, and road-trip catalog adapters. |
| `trip.py` | End-to-end trip orchestrator (`TripRequest`, `plan_trip()`, `_plan()`, `Display`, `NeedsPrice`). |
| `web.py` | Multi-threaded stdlib `ThreadingHTTPServer` (`Handler`, `_Server`), static/themed page rendering, JSON and NDJSON streaming API, Host/Origin/proxy-secret checks, `_RateLimiter`, and Turnstile verification. |
| `mcp.py` | Stdio JSON-RPC 2.0 Model Context Protocol server (`Server`, 10 tools, cancellation, progress notifications). |
| `config.py` | Environment variable access (`DRIVEWELL_*` with legacy `TRIPFUEL_*` fallback), `~/.config/drivewell/env` loader, macOS Keychain secret reader, and host/theme/CSP validators. |
| `http.py` | Shared stdlib HTTP client (`get_bytes`, `get_json`, `post_json`, `post_form`), keep-alive HTTPS connections, cross-process 1 req/s shared-host pacing, `shared_budget()`, retry/timeout handling, and `_scrub_secrets()`. |
| `cache.py` | Two-tier LRU memory (`MAX_MEMORY = 512`) and atomic on-disk JSON cache with per-key reentrant locks, stale-on-error fallback, and periodic pruning of `place-*` and `stations-*`. |
| `trouble.py` | Field-tagged error context (`about()`, `fault()`), actionable `Note` strings, CLI-flag stripping (`plain()`), and structured web error payloads (`describe()`). |
| `progress.py` | Thread-local progress callback (`reporting()`, `step()`) used by CLI `stderr`, web NDJSON streams, and MCP `notifications/progress`. |
| `vehicles.py` | Vehicle catalogue lookup and search across live EPA API, offline EPA snapshot, and world car snapshot (`Vehicle`, `VehicleLookupError`). |
| `economy.py` | Converts vehicles, presets, or manual figures into `model.Economy` on EPA's 2008 basis, including NEDC/WLTP conversion multipliers and default tank/battery sizing. |
| `presets.py` | Built-in heavy-duty pickup, van, RV, box-truck, semi, and human-powered `bicycle` presets. |
| `model.py` | Per-segment fuel, electricity, and cycling energy model (`Conditions`, `Economy`, `Run`, `run()`, `run_plug_in()`, `by_the_hour()`): ORNL speed curves, Barth stop-and-go congestion, truck rule, PHEV battery depletion. |
| `resistance.py` | Force-based elevation grade, downhill regeneration, altitude air density, headwind/tailwind, and wet-road rolling resistance (`build_path()`, `Path`). |
| `temperature.py` | Ambient temperature effects (AAA 2026 EV/hybrid curves) and EMEP/EEA COPERT cold-start engine warm-up model. |
| `load.py` | Vehicle weight dependence (`VehicleLoad`): fuel densities (`FUEL_DENSITY_KG_PER_L`), per-leg sawtooth fuel mass, flat-road rolling + urban braking inertia factor. |
| `commute.py` | Recurring & calendar-date commuting cost projections (`CommuteSpec`, `estimate_commute()`): weekday/weekend splits, outbound/return times, 12-month ERA5 seasonal weather, and optional summer price adjustment. |
| `towing.py` | Trailer aerodynamic drag and mass penalties (`Trailer`) plus legal towing speed limits by country/region. |
| `traffic.py` | Urban speed-reduction curves by traffic level (`none`, `light`, `moderate`, `heavy`) and 24-hour weekday/weekend profiles. |
| `charging.py` | EV DC fast-charging taper curve, stop overhead (`STOP_MINUTES`), and peak power lookup from `ev_charging.json`. |
| `refuel.py` | Tank/battery/glycogen level simulation (`Profile`, `simulate()`) and greedy cheapest-first stop suggestion (`suggest()`, `best_plan()`). |
| `optimize.py` | Multi-stop order optimizer (`optimize()`, `MAX_STOPS = 8`, `MAX_REQUESTS = 60`, goals: `cost`, `co2`, `driving-time`, `total-time`). |
| `factors.py` | Counterfactual cost and CO2e driver attribution (`Basis`, `explain()`) with rarity rankings against vehicle fleets, 5-year weather, and 24-hour traffic. |
| `emissions.py` | Tailpipe and well-to-wheel fuel CO2e (UK DESNZ factors), country/US-state/Canadian-province electricity grid intensity (`grid_co2.json`), non-exhaust tyre/brake/road PM, tailpipe air pollutants (NOx/PM/CO/VOC), and amortized vehicle/battery manufacturing CO2e. |
| `fuels.py` | Country fuel grade catalog (`fuel_grades.json`), RON/AKI conversion, ethanol/biodiesel descriptions, and cross-country grade matching. |
| `prices.py` | Unified fuel/electricity price resolution (`FuelPrice`, `OwnPrice`), US EIA API v2 client, public charging table (`charging_prices.json`), and country dispatch. |
| `world_prices.py` | International price feeds: EU Weekly Oil Bulletin, UK gov.uk, Canada StatCan, Western Australia FuelWatch, Eurostat household electricity, plus static fallback table (`default_prices.json`). |
| `fx.py` | Daily-cached currency conversion via Frankfurter (ECB and wide central-bank rates). |
| `geo.py` | Geocoding, reverse geocoding, and autocomplete via OpenRouteService Pelias (when keyed) or OpenStreetMap Nominatim and Photon. |
| `stations.py` | Route-corridor fuel and EV charging station lookups via NextGIS Overpass (if keyed) and `overpass.private.coffee`. |
| `weather.py` | Route weather lookups via Open-Meteo (forecast up to ~14 days, 5-year ERA5 average for distant future, ERA5 archive for past). |
| `files.py` | Trip file reader/writer (`toml`, `yaml`, `json`) and stop-list importer (`csv`/`tsv`, `geojson`, `gpx`, `kml`, `kmz`, `txt`, map URLs) with XML/KMZ hardening. |
| `integrations.py` | 1-click navigation links (Google Maps, Apple Maps, Waze, ABRP, PlugShare, OSM), result exports (`to_gpx`, `to_kml`, `to_ics`, `to_summary`), and map URL parser with SSRF-guarded short-link expansion. |
| `demos.py` | Offline loader for the 10 bundled example trips and snapshots in `data/demos.json`. |
| `roadtrips.py` | Offline search, facet index, and state converter for the 1,134-route catalog in `data/roadtrips.json.gz`. |
| `explain.py` | Single-source 24-topic glossary rendered for CLI (`explain`), Web (`/api/explain`), and MCP (`explain_concept`). |
| `explore.py` | 7 offline physics and emissions calculators (`speed`, `temp`, `charging`, `towing`, `grid`, `cycling`, `trip`) and in-memory `store_basis()`/`get_basis()` store for post-estimate exploration. |
| `references.py` | Authoritative registry of all data sources and methodologies; generates `docs/REFERENCES.md`. |
| `update.py` | Freshness-aware batch refresher for live price and FX caches (`data update`, `data status`). |
| `check.py` | Live end-to-end diagnostic of external services and configured keys (`drivewell check`). |
| `units.py`, `volume.py` | Quantity/temperature/fuel-amount parsers (`parse_quantity`, `parse_temperature`, `volume.parse`) and currency formatting (`money`). |
| `xlsx.py`, `yamlite.py` | Minimal stdlib `.xlsx` reader (for EU Oil Bulletin / gov.uk spreadsheets) and YAML 1.2 subset parser (for trip files). |

### Routing subpackage (`drivewell/routing/`)

| Module | Responsibility |
|---|---|
| `routing/__init__.py` | Router selection and fallback chain: `ors` only (public mode with `DRIVEWELL_ORS_KEY`), `ors -> valhalla -> osrm` (local with `DRIVEWELL_ORS_KEY`), or `valhalla -> osrm` (no key), or explicit `--router` / `DRIVEWELL_ROUTER`. |
| `routing/base.py` | Shared route dataclasses: `Segment`, `Route`, `TruckSpec`. |
| `routing/ors.py` | OpenRouteService v2 GeoJSON routing with embedded 3D elevation, waycategory, ferry/tollway flags, truck parameters, and cycling profile. |
| `routing/valhalla.py` | Valhalla routing (FOSSGIS public server by default), automatic leg splitting over 1,490 km and `trace_attributes` chunking over 195 km, per-edge speed limits and admin borders, truck costing, and elevation lookup (`heights()`). |
| `routing/osrm.py` | OSRM fallback car router and distance/time matrix client (`table()`) used by `optimize.py`. |
| `routing/polyline.py` | Google encoded polyline encoder/decoder (precision 6 for Valhalla). |

### Static assets and bundled data (`drivewell/static/`, `drivewell/data/`)

| Path | Contents |
|---|---|
| `static/index.html` | Self-contained web UI (HTML, CSS, and vanilla JavaScript with Leaflet map integration; `VERSION = 3`). |
| `static/themes/benchwork.css` | Pluggable visual theme stylesheet layered after base styles when `DRIVEWELL_THEME=benchwork` or `?theme=benchwork` is active. |
| `data/epa_vehicles.csv.gz` | Offline snapshot of US EPA vehicle ratings (1978 to 2027), restated to the 2008 5-cycle basis. |
| `data/world_vehicles.csv.gz` | Non-US ratings (Canada NRCan, EU EEA, UK VCA, Open EV Data) normalized to EPA's basis. |
| `data/ev_charging.json` | Model-specific peak DC fast-charging power and typical taper curve (`LICENSES-open-ev-data.txt`). |
| `data/fuel_grades.json` | Fuel grades, RON/AKI octane, ethanol/biodiesel blends, and standards for 44 countries. |
| `data/default_prices.json` | Static fallback fuel and household electricity averages (non-WA Australian AIP entries omitted when `DRIVEWELL_PUBLIC=1`). |
| `data/charging_prices.json` | Public DC fast-charging price table for 33 countries. |
| `data/grid_co2.json` | Country life-cycle (Ember/OWID), US state (EPA eGRID 2023), and Canadian provincial/territorial (ECCC NIR) electricity CO2e intensity. |
| `data/towing_limits.json` | Legal trailer towing speed limits by country and state/province. |
| `data/demos.json` | 10 pre-computed example trips with offline snapshots and pre-resolved web form states. |
| `data/roadtrips.json.gz` | Compressed catalog of 1,134 pre-geocoded driving and cycling routes worldwide. |

---

## End-to-End Trip Pipeline

Every single-vehicle estimate runs through `cli.build_request()` (directly on the CLI, or via `api.request()` for Web and MCP) into `trip.plan_trip()`.

```mermaid
flowchart TD
    A["CLI args / JSON body / MCP args"] --> B["cli.build_request() -> TripRequest"]
    B --> C["geo.geocode() stops (ORS Pelias or Nominatim)"]
    C --> D["routing.route() (ORS / Valhalla / OSRM)"]
    D --> E["resistance.build_path() (elevation, bridges/tunnels)"]
    E --> F["weather.look_up() (Open-Meteo forecast or ERA5)"]
    F --> G["model.run() / run_plug_in() (speed, traffic, hills, wind, rain, cold starts, towing, cycling)"]
    G --> H["prices + world_prices + fuels + fx (regional pricing & FX)"]
    H --> I["stations + refuel + charging (fill-up / charging plan & taper time)"]
    I --> J{"EV with --depart and charging stops changed?"}
    J -- "Yes (up to 4 passes)" --> G
    J -- "No" --> K["emissions.py (tailpipe + well-to-wheel / grid CO2e)"]
    K --> L["factors.explain() + explore.store_basis()"]
    L --> M["Structured Result Dict -> CLI / api.for_page() / MCP"]
```

### Stage-by-stage walkthrough

1. **Request construction (`cli.build_request`):** Resolves vehicle ratings (`vehicles.py`, `presets.py`, `economy.py`), parses quantities (`units.py`, `volume.py`), and validates every field inside `with about("<field>"):` so validation errors carry field metadata for the web UI.
2. **Geocoding (`geo.py`):** Resolves each stop (or parses literal `lat,lon` directly) with 30-day disk caching. Uses OpenRouteService Pelias when `DRIVEWELL_ORS_KEY` is set, else OpenStreetMap Nominatim.
3. **Routing (`routing/`):** Builds `Route` with per-edge `Segment` speeds, posted limits, road class, urban density, admin borders (`country`, `region`), ferry flags, bridge/tunnel `structure` flags, and toll flags. For `compare` and multi-pass EV runs, `kept` caches `places`, `route`, and `path` so shared lookups execute only once.
4. **Elevation & weather (`resistance.py`, `weather.py`):** Builds a distance-indexed `Path` of elevations (from ORS 3D coordinates or Valhalla `heights()`) masking bridges/tunnels so elevation artefacts do not distort grades. Fetches Open-Meteo temperatures, wind speed/direction, and precipitation at ~1 km rounded sample points.
5. **Energy & driving simulation (`model.py`):** Splits segments into hourly slices (`by_the_hour`) when departure time, weather, or elevation paths are active. Computes main run, free-flow run, and (when traffic is unspecified) heavy-traffic run for the cost range.
6. **Regional pricing & FX (`prices.py`, `world_prices.py`, `fuels.py`, `fx.py`):** Groups energy by `(country, region)`, selects the lowest-octane local grade meeting the vehicle's requirement (or explicit `--grade`), fetches live/cached prices, converts to display currency via Frankfurter, and adds applicable road-user charges (such as New Zealand RUC). Raises `trip.NeedsPrice` with structured missing-place descriptors if any crossed region lacks a price.
7. **Tank & charging planning (`stations.py`, `refuel.py`, `charging.py`):** Simulates tank/battery/glycogen levels (adjusting EV battery capacity for `--battery-health` and cold temperatures). When stops are needed, queries Overpass for real stations/chargers (or falls back to virtual 25 km stops), runs cheapest-first greedy planning (`refuel.suggest` / `refuel.best_plan`), and models DC fast-charging taper minutes + 5 min stop overhead. When `--depart` is set on an EV, `plan_trip()` iterates up to 4 times until charging pause timings converge with downstream traffic and weather.
8. **Emissions & driver attribution (`emissions.py`, `factors.py`, `explore.py`):** Computes exhaust and well-to-wheel CO2e, runs counterfactual perturbations in `factors.explain()` to rank what moved cost and CO2e relative to usual baselines, stores the `factors.Basis` under a short token (`trip_id`) for the `explore` `trip` lab, and returns the structured dictionary.

---

## Web Server HTTP API Reference

`drivewell/web.py` runs Python's stdlib `ThreadingHTTPServer` wrapped in `_Server` with a `MAX_WORKERS = 32` concurrency semaphore, `REQUEST_TIMEOUT_S = 30.0`, `STREAM_WRITE_TIMEOUT_S = 60.0`, and `MAX_BODY = 600 kB`. `drivewell/static/index.html` is read into memory once at server startup (`@lru_cache`).

### `PAGE` / `VERSION` compatibility protocol

`PAGE = 3` in `drivewell/api.py` and `const VERSION = 3` in `drivewell/static/index.html` must match. The page reads `version` from `GET /api/money` on load and warns if the running backend and cached page differ.

### `GET` endpoints

| Path | Query Params | Description |
|---|---|---|
| `/healthz` | none | Health probe (bypasses Host/Origin and proxy-secret checks). Returns `{"ok": true, "provider": "ors"\|"osm", "public": bool}`. |
| `/favicon.ico` | none | Returns `204 No Content` (`Cache-Control: public, max-age=86400`). |
| `/themes/<name>.css` | none | Serves validated theme stylesheet from `drivewell/static/themes/` (`Cache-Control: public, max-age=3600`). |
| `/`, `/index.html` | `theme`, `embed`, `color` | Serves `index.html`, injecting theme/embed head tags when active and optional CSP `frame-ancestors`. |
| `/api/money` | none | Page bootstrap metadata: `version` (`PAGE`), `public`, `provider`, `turnstile_sitekey`, `theme`, `parent_url`, `parent_name`, `currencies`, `countries` (code, currency, unit, priced regions), `region_names`. |
| `/api/years` | none | Lists available vehicle model years. |
| `/api/makes` | `year` | Lists makes for `year`. |
| `/api/models` | `year`, `make` | Lists models for `year` and `make`. |
| `/api/options` | `year`, `make`, `model` | Lists variants (`{text, value, kind, market}`) for a model. |
| `/api/cars` | `q` (max 80 chars) | Searches up to 20 matching cars across all catalogues. |
| `/api/presets` | none | Lists all 9 built-in vehicle presets. |
| `/api/countries` | none | Lists sorted ISO country codes with fuel-grade data. |
| `/api/fuels` | `country` | Lists fuel grades (`{id, name, kind}`) sold in `country`. |
| `/api/suggest` | `q` (max 200 chars), optional `near=lat,lon` | Address autocomplete via ORS Pelias or Photon. |
| `/api/search` | `q`, optional `box=west,south,east,north` | Full place search via ORS Pelias or Nominatim. |
| `/api/reverse` | `lat`, `lon` | Reverse geocode a clicked/dragged map pin. |
| `/api/map` | none | Returns `{"tiles": "<url>", "credit": "<text>"}` from `DRIVEWELL_TILE_URL` / `DRIVEWELL_TILE_CREDIT`. |
| `/api/sources` | none | Lists all cited references from `references.py`. |
| `/api/demos` | none | Lists metadata for all 10 offline demos. |
| `/api/demo` | `id` | Returns one full demo entry (`trip` enriched for page dropdowns, `result` snapshot with navigation `links` attached inside `result["links"]`). |
| `/api/explain` | none | Returns the complete 24-topic glossary indexed for inline web popovers. |
| `/api/roadtrips` | `q`, `region`, `season`, `theme`, `mode`, `days`, `ev`, `country`, `min_rating`, `sort`, `limit`, `offset` | Filters and paginates the 1,134-route offline catalog plus facet lists. |
| `/api/roadtrip` | `id`, optional `season_date=1\|true\|yes` | Returns one enriched road trip (`trip`) plus pre-filled planner form `state`. |

*(Note: `/api/place` appears in `web.py`'s `RATE_LIMITS` table as a reserved bucket; live place queries use `/api/search` and `/api/reverse`.)*

### `POST` endpoints

All `POST` routes require `Content-Type: application/json`, reject multiple `Content-Length` headers or bodies `> 600 kB` (an omitted `Content-Length` is treated as `{}`), and expect a JSON object body.

| Path | Request Body | Response |
|---|---|---|
| `/api/estimate` | Estimate options (CLI option names with underscores, plus optional `vehicle_id`, `variant`, `trip`, `season_date`). | `api.for_page()` estimate result (JSON, or NDJSON stream when `Accept: application/x-ndjson`). |
| `/api/compare` | Shared trip options + `cars` array (2 to 8 car objects). | `api.for_page()` comparison result (JSON, or NDJSON stream when `Accept: application/x-ndjson`). |
| `/api/optimize` | Estimate options + `optimize_stops` (`cost`, `co2`, `driving-time`, `total-time`). | Always NDJSON stream. Guarded by `api.optimizing` lock (`409 Conflict` if another optimization is already running). |
| `/api/explore` | `{"lab": "<name>", "params": {...}}` (or flat parameters alongside `lab`). Supports all 7 labs including `trip` with `token`/`trip_id`. | JSON calculator output (100% offline). |
| `/api/commute` | `{"trip_id": "...", "mode": "weekly"\|"monthly"\|"annual"\|"dates", "trips": 5, "weekends": 0, "depart_time": "08:00", "return_time": "17:30", "round_trip": true, "seasonal": true, "summer_price_adjust": 0, ...}`. | Commuting cost projection reusing the cached `trip_id` basis (zero extra OSM/routing calls). |
| `/api/import` | `{"text": "...", "name": "file.ext"}` or `{"bytes_b64": "...", "name": "file.kmz"}`. | Parsed trip/stops payload with resolved vehicle lookup metadata (`found`, `kind`) and any `problem`. |
| `/api/export` | Either `{"format": "gpx"\|"kml"\|"ics"\|"summary", "result": {...}, "depart": "..."}` or `{"format": "toml"\|"yaml"\|"json", "trip": {...}, "names": [...], "cars": [...]}`. | `{"text": "...", "ext": "..."}` (result export) or `{"text": "..."}` (trip config file). |

### NDJSON streaming format

When the client sends `Accept: application/x-ndjson` on `/api/estimate` or `/api/compare` (and always on `/api/optimize`), the server responds with `200 OK`, `Content-Type: application/x-ndjson`, `Cache-Control: no-store`, flushing one JSON object per line:

```json
{"progress": "Finding the places, 1 of 2"}
{"progress": "Looking up prices"}
{"result": {"distance": 347.2, "...": "..."}}
```

During `/api/optimize`, progress frames also carry request budget counters: `{"progress": "...", "requests": 14, "limit": 60}`. If an error occurs mid-stream, the final line is a structured error object from `_problem(e)` (identical to non-streaming error payloads). If the client aborts the connection, writing the next progress line raises `ConnectionError`, cancelling the in-flight computation cleanly.

### Error model (`trouble.py`)

Validation and lookup code wraps reads in `with about("<field>", stop=i, fill=j, car=k):`. On failure:
- `trip.NeedsPrice` -> HTTP `400` with `{"error", "kind": "input", "needs_price": true, "retry": bool, "places": [...]}`.
- `VehicleLookupError` -> HTTP `400` with `{"field": "car", "kind": "input", "error", "choices": [...]}`.
- `GeoError` / `ValueError` / `FetchError` -> HTTP `400` (`kind: "input"` or `"no_route"`) or `502` (`kind: "retry"`, when an upstream service failed).
- `trouble.plain()` strips CLI `--flags` and subcommand hints from error and note text before sending to the browser.

---

## MCP Server Tool Surface

`python3 -m drivewell mcp` (`drivewell/mcp.py`) runs a line-delimited JSON-RPC 2.0 server over `stdin`/`stdout` (`MAX_LINE = 4 MB`). At startup, `sys.stdout` is redirected to `sys.stderr` so stray writes never corrupt protocol framing.

- **Protocol support:** Speaks both the modern `2026-07-28` specification (`server/discover` and per-request `_meta["io.modelcontextprotocol/protocolVersion"]`) and legacy `initialize` handshakes (`2025-11-25`, `2025-06-18`, `2025-03-26`, `2024-11-05`), plus `ping`, `tools/list`, and `tools/call`.
- **Concurrency, progress, and cancellation:** Slow `tools/call` invocations run on daemon threads so control messages stay responsive. Clients can cancel active calls via `notifications/cancelled` (monitored via a per-request `threading.Event`) and receive incremental `notifications/progress` updates when supplying `_meta.progressToken`.
- **Clean output:** `_clean_text()` and `_clean_result()` replace CLI `--flags` with MCP field names, and `estimate_trip` omits bulky `geometry`, `reorder`, and local `trip_id` fields (and omits `stations` unless the `stations` argument is explicitly requested).

### Exposed tools (10 total)

| Tool | Online? | Key Arguments | Behavior |
|---|---|---|---|
| `estimate_trip` | Yes | All `estimate` options (underscored) + `vehicle_id`, `trip` (road trip ID or `read_trip_file` object), `stations` (`all`, distance, or place). | Plans a single-vehicle trip; returns structured cost, energy, CO2e, fills, factors, notes, and sources. |
| `compare_cars` | Yes | `cars` (2 to 8 car objects), optional `trip`, plus shared trip options. | Compares 2 to 8 vehicles side by side on the same route (route/weather looked up once). |
| `order_stops` | Yes | `goal` (required: `cost`, `co2`, `driving-time`, `total-time`), optional `trip`, plus `estimate` options. | Reorders 2 to 8 intermediate stops within the 60-request map budget. |
| `find_cars` | No | `query`, or `year` (+ optional `make`, `model`). | Searches vehicles by name or drills down `year -> make -> model -> variants` with IDs. |
| `find_road_trips` | No | `query`, `region`, `season`, `theme`, `mode`, `days`, `ev`, `country`, `min_rating`, `sort`, `limit` (default `20`), `offset`. | Searches and filters the offline 1,134-route catalog. |
| `list_presets` | No | none | Returns all 9 built-in vehicle presets with typical economy, tank/glycogen, and dimensions. |
| `list_fuel_grades` | No | Optional `country`, `fuel`, `home`. | Lists supported countries, or explains a country's fuel grades with RON/AKI and suitability. |
| `explain_concept` | No | Optional `topic`. | Lists all 24 glossary topics or returns one topic with verified references. |
| `read_trip_file` | Optional (short URLs) | `text` (required), optional `filename`. | Parses TOML/YAML/JSON trip files, CSV/GeoJSON/GPX/KML/text stop lists, or Google/Apple Maps links. |
| `write_trip_file` | No | `format` (required: `toml`, `yaml`, `json`), optional `trip`, `cars`, and `estimate` options. | Validates settings and serializes a portable Drive Well trip file (never writes keys). |

---

## Pluggable Theme and Embed / Full-Screen Adapter Protocol

Drive Well supports layering visual themes and embedding inside a host website without modifying `drivewell/static/index.html`.

### Theme resolution and `<head>` injection

- **Stylesheet lookup:** Theme CSS files live in `drivewell/static/themes/<name>.css` where `<name>` must match `^[a-z0-9-]+$` and resolve inside `THEMES_DIR` via `Path.relative_to()` (preventing path traversal). Served at `GET /themes/<name>.css` with `Cache-Control: public, max-age=3600`.
- **Selection precedence:**
  1. `?theme=default` or `?theme=none` explicitly disables theming (serves unmodified base `index.html`).
  2. `?theme=<name>` activates `<name>` if `static/themes/<name>.css` exists.
  3. Otherwise falls back to `DRIVEWELL_THEME`.
- **Pre-paint injection (`_render_page` / `_theme_head_snippet`):** When a theme, `embed=1`, or `color=light|dark` is active, `web.py` injects before `</head>`:
  - Non-blocking Google Fonts `<link>` tags (`IBM Plex Sans` + `IBM Plex Mono`, `display=swap`) when `theme == "benchwork"`.
  - `<link rel="stylesheet" href="/themes/<name>.css">`.
  - A tiny synchronous `<script>` that sets `document.documentElement.dataset.themeAdapter`, `data-embed="1"`, and `data-theme="light"|"dark"` (from `?color=` or `localStorage["drivewell-theme"]`) before first paint so there is zero theme flash.
- **Host back-link & framing CSP:** `DRIVEWELL_PARENT_URL` (validated `http://` or `https://` with no whitespace/control chars) and `DRIVEWELL_PARENT_NAME` are returned by `/api/money` to render `.parent-link` in standalone themed mode. `DRIVEWELL_FRAME_ANCESTORS` (validated `'self'`, `'none'`, or `http(s)://host[:port|*]`) emits `Content-Security-Policy: frame-ancestors ...` on `GET /` and `GET /index.html`.

### Embedded iframe mode and `postMessage` contract

Host pages (such as `deploy/benchwork/drivewell.astro`) embed Drive Well with:

```text
/?theme=benchwork&embed=1&color=light
```

When `data-embed="1"` is set, the page hides duplicate `.parent-link` and `#themeToggle` controls. The `#fullscreenBtn` toggle is shown whenever embedded (`data-embed="1"`) or whenever a theme adapter is active.

#### Origin validation (`index.html`)

Inbound `window.addEventListener("message", ...)` checks `allowedParentOrigin(e.origin)` before accepting any message. Allowed parent origins are:
- `https://benchwork.ca` and `https://www.benchwork.ca` (`TRUSTED_PARENT_ORIGINS`)
- `http://localhost:<port>` and `http://127.0.0.1:<port>`
- Same origin (`window.location.origin`)
- Origin of `rates.parent_url` (validated via `safeUrl()`)

Outbound `postToParent(msg)` targets the verified parent origin (or validated `document.referrer` / `rates.parent_url` origin), falling back to `"*"` only for the three UI-only event types in `EMBED_UI_ONLY_TYPES` before handshake completes. Host pages (like `deploy/benchwork/drivewell.astro`) verify both `event.origin === expectedOrigin` and `event.source === frame.contentWindow`.

#### Message types

| Direction | Message Payload | Behavior |
|---|---|---|
| Iframe -> Parent | `{"type": "drivewell:ready"}` | Sent once on iframe initialization; parent hides any local startup banner and replies with current theme and fullscreen state. |
| Iframe -> Parent | `{"type": "drivewell:fullscreen-toggle"}` | Sent when user clicks the header Full screen button while embedded; parent toggles its full-viewport `.is-fullscreen` shell. |
| Iframe -> Parent | `{"type": "drivewell:fullscreen-set", "active": false}` | Sent when the user presses `Escape` inside the iframe while fullscreen is active; parent exits full-viewport mode. |
| Parent -> Iframe | `{"type": "drivewell:theme", "theme": "light" \| "dark"}` | Syncs `data-theme` on `<html>` immediately whenever the host page's theme changes (observed via `MutationObserver` on the host). |
| Parent -> Iframe | `{"type": "drivewell:fullscreen", "active": true \| false}` | Updates the iframe button's `aria-pressed` / label (`Full screen` / `Exit full screen`) and triggers `notifyMapsResize()` (Leaflet `invalidateSize()`). |

### Edge proxy layer (`deploy/cloudrun/worker/src/index.ts`)

In the Cloud Run + Cloudflare Workers Free deployment, the edge Worker fronts the Python server:
- Validates `CLOUDRUN_ORIGIN` (`https:` only, no embedded credentials) and strips the browser `Host` header so upstream receives the `*.run.app` host.
- Injects `X-DriveWell-Proxy-Secret` from Worker secrets and forwards `CF-Connecting-IP`, `Origin`, `Referer`, `Accept`, `Content-Type`, and `cf-turnstile-response`.
- Edge-caches read-only `GET` endpoints (`/api/roadtrips`, `/api/roadtrip`, `/api/demos`, `/api/demo`, `/api/explain`, `/api/presets`, `/favicon.ico`, and `/themes/<name>.css`) in `caches.default` with `public, max-age=3600` so catalog browsing wakes zero Cloud Run instances.
- Passes `upstream.body` through unbuffered so NDJSON streaming on `/api/estimate`, `/api/compare`, and `/api/optimize` flushes immediately.
- Appends security headers (`X-Content-Type-Options: nosniff`, `Referrer-Policy: strict-origin-when-cross-origin`, `Permissions-Policy: geolocation=(), microphone=(), camera=()`) and mirrors validated `Content-Security-Policy: frame-ancestors ...` on HTML responses.

---

## Security, Caching, and Rate-Limiting Architecture

### Outbound HTTP pacing and secret protection (`drivewell/http.py`)

- **Shared-host rate limiting:** `SHARED_HOSTS` (`nominatim.openstreetmap.org`, `valhalla1.openstreetmap.de`, `router.project-osrm.org`, `photon.komoot.io`) are paced at `SHARED_INTERVAL_S = 1.05 s` per host, retries and 3xx redirects included. Coordination uses a per-host `threading.Lock` inside the process plus cross-process `fcntl.flock` on `<cache_dir>/last-<host>.lock` and mtime stamp files `last-<host>`.
- **Request budgets:** `shared_budget(limit)` tracks shared-server calls in thread-local storage and raises `BudgetSpent` when exhausted (used by `optimize.py` to enforce the 60-request cap).
- **Redirect & retry hygiene:** `_RateLimitedRedirectHandler` enforces shared-host pacing on 3xx hops, attaches `X-Client-Id: drivewell` only to `valhalla1.openstreetmap.de` (removing it elsewhere), and strips `Authorization` headers across host changes. Up to `RETRIES = 3` attempts run for transient `429`/`502`/`503`/`504` and dropped connections, except `429` on `SHARED_HOSTS` aborts immediately.
- **Secret scrubbing:** `_scrub_secrets()` replaces `api_key`/`apikey`/`key` query parameters, NextGIS path tokens, and known secret environment variable values (both raw and URL-encoded) with `<key>` before formatting error details.

### Caching (`drivewell/cache.py`)

- **Two-tier storage:** An in-memory `OrderedDict` LRU (`MAX_MEMORY = 512`) backs atomic on-disk JSON files (`tempfile.NamedTemporaryFile` + `os.replace`) in `DRIVEWELL_CACHE_DIR` (`~/.cache/drivewell` by default). If disk writes fail (read-only filesystem), the in-memory cache still serves requests.
- **Concurrency & resilience:** Per-key reentrant locks (`_key_lock`) prevent duplicate concurrent fetches for the same key without blocking unrelated keys. When a refresh raises `http.FetchError`, `cached()` returns the stale cached copy if one exists.
- **Pruning:** High-cardinality caches (`place-*` for 30-day geocodes and `stations-*` for Overpass corridors) are automatically pruned at most once per hour per cache directory (`maybe_prune`).

### Web server and parser hardening (`web.py`, `index.html`, `files.py`, `integrations.py`)

| Control | Implementation |
|---|---|
| Origin protection | When `DRIVEWELL_PROXY_SECRET` is set, every request except `GET /healthz` must include a single `X-DriveWell-Proxy-Secret` header verified in constant time via `hmac.compare_digest`. |
| Host & Origin checks | Every request (except `/healthz`) must carry exactly one valid `Host` header (and at most one `Origin` header) matching `LOCAL_HOSTS` (`127.0.0.1`, `localhost`, `::1`), the server bind address, or `DRIVEWELL_ALLOWED_HOSTS` on expected ports; violations return `403`. |
| Per-IP sliding-window rate limiter | Active when `DRIVEWELL_PUBLIC=1`. `_RateLimiter` tracks a 60-second window per `(bucket, ip)` (honoring `CF-Connecting-IP`, capped at `MAX_RATE_KEYS = 10_000` with stale pruning): `plan` bucket (`12` req/min across `/api/estimate`, `/api/compare`, `/api/optimize`, `/api/import`) and `geo` bucket (`30` req/min across `/api/suggest`, `/api/place`, `/api/search`, `/api/reverse`). Exceeding the limit returns `429` with `Retry-After`. |
| Fail-closed Turnstile verification | Active on `/api/estimate`, `/api/compare`, `/api/optimize`, and `/api/import` when `TURNSTILE_SECRET` is configured. `_verify_turnstile()` requires non-empty `TURNSTILE_SECRET`, non-empty `TURNSTILE_HOSTNAMES`, valid token (from body or header), `success === true` from Cloudflare Siteverify, and `hostname in TURNSTILE_HOSTNAMES`. Any missing config, network failure, or mismatch returns `403`. |
| Browser URL sanitization | `safeUrl(u)` in `drivewell/static/index.html` parses every dynamic URL (sources, road-trip links, parent link, map links) and permits only `http:` and `https:` schemes, rejecting `javascript:`, `data:`, or malformed strings. |
| XML & KMZ safety | `files.py` rejects any GPX/KML containing `<!DOCTYPE` or `<!ENTITY` declarations (`_FORBIDDEN_XML_RE`) and caps both raw file and uncompressed KMZ sizes at `256 kB` (`MAX_TEXT`). |
| Short-link SSRF guard | `integrations.py` restricts short-link expansion to HTTPS on `maps.app.goo.gl`, `goo.gl/maps`, and `maps.apple`, resolves DNS via `socket.getaddrinfo`, rejects any non-global or multicast IP (`_check_public_host`), disables proxies, caps at 5 hops / 6 s, and reads only `Location` headers. |

---

## Testing and Data Maintenance

### Offline test suite

Run the full test suite completely offline:

```sh
python3 -m unittest discover -s tests -t .
```

- **`tests/fakes.py`:** Provides `FakeWeb` and `patch_web()` to intercept `drivewell.http` calls and return deterministic responses mimicking EPA, Nominatim, Photon, Valhalla, OSRM, OpenRouteService, Overpass, EIA, European price feeds, Open-Meteo, and Frankfurter, using isolated temporary cache directories.
- **`tests/page_check.js`:** Requires `node`. Extracts the inline `<script>` from `drivewell/static/index.html`, runs it inside a lightweight fake DOM + fake Leaflet + chunked NDJSON stream harness, and verifies rendering, form state hydration, map interactions, stop ordering, file import/export, error highlighting, theme/embed `postMessage` behavior, `safeUrl()`, and Turnstile flows.
- **Test modules (`tests/test_*.py`):** Cover core estimation (`test_drivewell.py`), error-to-field tagging and CLI-flag stripping (`test_problems.py`), trip files and car catalogues (`test_files_and_cars.py`), vehicle weight and commuting costs (`test_load_and_commute.py`), stop optimization (`test_optimize.py`), navigation links and GPX/KML/ICS/map-URL integrations (`test_integrations.py`), ORS and public-mode hardening (`test_ors_and_public.py`), bicycle physics (`test_bicycle.py`), demos (`test_demos.py`), road trips catalog and UI wiring (`test_roadtrips.py`, `test_roadtrips_wiring.py`), glossary (`test_explain.py`), explore labs (`test_explore.py`), and slow-server degradation (`test_slow.py`).

### Data build and maintenance scripts

Bundled tables in `drivewell/data/` are rebuilt using standalone stdlib scripts in `scripts/`:

| Script | Target / Purpose |
|---|---|
| `scripts/build_epa_snapshot.py` | Builds `drivewell/data/epa_vehicles.csv.gz` from EPA datasets, restating 1978 to 1983 lab data to the 2008 5-cycle method. |
| `scripts/build_world_cars.py` | Builds `drivewell/data/world_vehicles.csv.gz` from NRCan, EEA, VCA, and Open EV Data normalized to EPA's basis. |
| `scripts/build_ev_charging.py` | Builds `drivewell/data/ev_charging.json` (peak DC fast-charging power and taper curve). |
| `scripts/build_grid_co2.py` | Builds `drivewell/data/grid_co2.json` from Ember/OWID country intensities and EPA eGRID 2023 US state intensities. |
| `scripts/build_demos.py` | Rebuilds `drivewell/data/demos.json` completely offline through Drive Well's real calculation pipeline. |
| `scripts/build_roadtrips.py` | Compiles and validates `scripts/roadtrips_catalog.json` into `drivewell/data/roadtrips.json.gz`. |
| `scripts/install_auto_update.py` | Installs, previews (`--dry-run`), or removes (`--uninstall`) a daily 04:30 schedule (`launchd` / `cron` / Task Scheduler) running `python3 -m drivewell data update`. |

Whenever data sources or methodologies change in `drivewell/references.py`, regenerate the reference table with:

```sh
python3 -m drivewell sources --markdown > docs/REFERENCES.md
```
