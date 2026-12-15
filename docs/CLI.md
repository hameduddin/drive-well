# Drive Well CLI Reference

Drive Well is a zero-dependency Python 3.10+ command-line tool, local web server, and MCP server for estimating road trip and cycling energy use, fuel or charging cost, refueling stops, and greenhouse-gas emissions worldwide. Reading TOML trip files requires Python 3.11 or newer.

---

## Invocation and Exit Codes

Run Drive Well directly from the repository root with Python, or as `drivewell` if installed on your `PATH`:

```sh
python3 -m drivewell <command> [options]
python3 -m drivewell --version
python3 -m drivewell --help
python3 -m drivewell <command> --help
```

- **Default command (`estimate`):** If the first argument is not a recognized subcommand (or `-h`, `--help`, `--version`), Drive Well automatically inserts `estimate`. For example, `python3 -m drivewell "Boston, MA" "New York, NY" --car "2020 Honda Civic 4Dr"` is identical to `python3 -m drivewell estimate "Boston, MA" "New York, NY" --car "2020 Honda Civic 4Dr"`.
- **Negative coordinates and values:** Negative latitudes (such as `-33.8688,151.2093`) and negative temperatures or tailwinds (`--temp -5C`, `--wind -15`) are rewritten automatically before argument parsing so they are not mistaken for flags. You can also pass `--` before positional stops if needed.
- **Version:** `python3 -m drivewell --version` prints `drivewell 0.2.0`.
- **Progress output:** In interactive terminals (`stderr.isatty()`), long-running estimates show single-line progress updates on `stderr` and clear the line when finished, keeping `stdout` clean for piping or `--json`.

### Exit codes

| Code | Meaning |
|---|---|
| `0` | Success (or invoked with no arguments, which prints help). |
| `1` | Input or validation error (`ValueError`), geocoding or routing failure (`GeoError`), network/service failure (`FetchError`), failed `data update`, essential service failure in `check`, port bind error in `serve`, or no results in `vehicles` / `fuels`. |
| `2` | Ambiguous or unknown vehicle lookup (`VehicleLookupError`; prints up to 40 matching choices to `stderr`) or command-line argument syntax error. |
| `130` | Interrupted by user (`Ctrl-C` / `KeyboardInterrupt`) on CLI commands (`serve` and `mcp` catch `Ctrl-C` cleanly and exit `0`). |

---

## Subcommands Overview

| Subcommand | Purpose |
|---|---|
| `estimate` | Plan a trip and estimate energy, cost, CO2e, and refueling/charging stops (default command). |
| `compare` | Compare 2 to 8 vehicles side by side on the same trip. |
| `config` | Validate a trip file or stop list and convert it to TOML, YAML, or JSON. |
| `vehicles` | Search or browse rated cars (US EPA, Canada NRCan, EU EEA, UK VCA, Open EV Data). |
| `presets` | List built-in presets for heavy pickups, vans, RVs, trucks, motorcycles, scooters, and bicycles. |
| `fuels` | Inspect fuel grades sold in a country (RON/AKI octane, ethanol/biodiesel blends, suitability). |
| `demo` | List, view offline snapshots of, export, or run live 10 bundled example trips. |
| `trips` | Browse and filter the offline catalog of 1,134 scenic driving and cycling routes worldwide. |
| `explain` | Read the 24-topic glossary of inputs, physics models, and result fields. |
| `explore` | Run 6 offline physics and emissions calculators (`speed`, `temp`, `charging`, `towing`, `grid`, `cycling`). |
| `sources` | List all cited data sources and methods (`--markdown` regenerates `docs/REFERENCES.md`). |
| `data` | Refresh (`data update`) or inspect (`data status`) cached live price and FX feeds. |
| `check` | Test every online service and configured API key without printing any keys. |
| `serve` | Run the local web application and HTTP JSON API. |
| `mcp` | Run the Model Context Protocol (MCP) JSON-RPC 2.0 server over `stdin`/`stdout`. |

---

## `estimate` (Default Command)

Estimates fuel, electricity, or cyclist calorie use, cost, well-to-wheel CO2e, main cost drivers, and refueling/charging stops for a single vehicle.

```sh
python3 -m drivewell "Boston, MA" "New York, NY" --car "2020 Honda Civic 4Dr"
python3 -m drivewell Chicago Denver --preset hd-pickup-diesel --trailer camper --trailer-weight 7000lb --start-fuel 3/4
python3 -m drivewell Denver "Grand Junction, CO" --car "2024 Tesla Model Y Long Range AWD" --depart "2026-12-13 08:00"
python3 -m drivewell Berlin Paris --l100km 6.5 --max-speed 120kmh --currency EUR
python3 -m drivewell "San Francisco, CA" "Sausalito, CA" --preset bicycle --round-trip
python3 -m drivewell estimate --distance 400km --country DE --l100km 6.8 --cold-starts 8
```

### Positional stops and trip inputs

| Option | Default | Description |
|---|---|---|
| `STOP ...` | none | Start, optional intermediate stops in order, and destination (place names, street addresses, or `lat,lon`). |
| `--config FILE` | none | Load trip settings, stops, and car(s) from a TOML, YAML, or JSON trip file. CLI options override file values; repeatable list flags (`--fill`, `--price-for`, `--charge-price-for`, `--grade`, `--grid-co2`, `--stop-time`) replace the file's list. |
| `--stops-file FILE` | none | Load stops from CSV/TSV, TOML, YAML, JSON, GeoJSON, GPX, KML, KMZ, or plain text (cannot combine with positional stops or `--from-url`). |
| `--from-url URL` | none | Import stops from a Google Maps or Apple Maps link (cannot combine with positional stops or `--stops-file`). |
| `--trip ID` | none | Load a pre-geocoded route from the Road Trips Library (`python3 -m drivewell trips`). |
| `--season-date` | `false` | With `--trip`, set departure to the route's suggested best-season month unless `--depart` is also provided. |
| `--save-config FILE` | none | Save the resolved trip settings to `.toml`, `.yaml`, or `.json`. API keys are never written. |

### Vehicle and fuel economy options

Specify a vehicle with `--car`, `--vehicle-id`, `--year`/`--make`/`--model`, `--preset`, or a manual fuel-economy figure (`--mpg`, `--mpg-imp`, `--l100km`, `--kwh100km`). Passing a manual figure together with `--car` or `--preset` keeps the vehicle's class, fuel type, tank, and weight while replacing its rated economy.

| Option | Default | Description |
|---|---|---|
| `--car TEXT` | none | Year, make, and model, e.g. `'2020 Honda Civic 4Dr'` or `'2018 Skoda Octavia'`. Also accepts bicycle, motorcycle, and scooter aliases (e.g. `'bicycle'`, `'motorcycle'`, `'50cc scooter'`, `'e-scooter'`, `'electric motorcycle'`). |
| `--vehicle-id ID` | none | Exact vehicle ID from `drivewell vehicles`. |
| `--year INT` | none | Model year (used with `--make`, instead of `--car`). |
| `--make TEXT` | none | Vehicle make (used with `--year`). |
| `--model TEXT` | none | Vehicle model (used with `--year` and `--make`). |
| `--option TEXT` | none | Variant selector: its 1-based number from `drivewell vehicles` or part of its variant text. |
| `--preset ID` | none | Built-in vehicle preset (see `presets`). |
| `--mpg FLOAT` | none | Combined US miles per gallon. |
| `--mpg-imp FLOAT` | none | Combined imperial (UK) miles per gallon. |
| `--l100km FLOAT` | none | Combined litres per 100 km. |
| `--kwh100km FLOAT` | none | Combined kWh per 100 km (electric). |
| `--adjust PCT` | `0.0` | Percentage adjustment vs. rated economy (`-75` to `200`), e.g. `-8` for 8% worse fuel economy. |
| `--fuel CHOICE` | from vehicle | Override fuel requirement: `regular`, `midgrade`, `premium`, `diesel`, `lpg`, `cng`, `e85`, `electricity`, `carbs`. |
| `--grade GRADE` | auto | Repeatable. Local fuel grade ID or name to buy, e.g. `DE-plus` or `FR-sp98`. |
| `--home CC` | system locale / start | ISO country code used as the reference when explaining foreign fuel grades (`start` uses the trip's start country). |

### Route, driving, weather, and hills options

| Option | Default | Description |
|---|---|---|
| `--round-trip` | `false` | Return to the starting stop at the end. |
| `--no-round-trip`, `--one-way` | `false` | Force one-way (overrides `round_trip = true` in a trip file or `--trip`). |
| `--optimize-stops GOAL` | none | Reorder intermediate stops after the estimate: `cost`, `co2`, `driving-time`, or `total-time`. |
| `--stop-time [STOP=]TIME` | none | Repeatable. Dwell time at all intermediate stops (`45min`), or at one stop by 1-based index (`2=2h`, start is `1`) or name (`Calgary=1h30`). Shifts later legs' traffic and weather; stops of 4+ hours count as a new cold start. |
| `--no-ferries` / `--ferries` | ferries allowed | Avoid ferries where another road exists, or re-enable ferries to override a trip file. |
| `--distance QTY` | none | Explicit trip distance (`412mi`, `660km`, or bare number in `--units`). Scales a routed trip or runs a route-free distance estimate. |
| `--country CC[-REGION]` | none | Country (and optional state/province, e.g. `US-CA`, `DE`) for a `--distance` estimate with no stops. |
| `--traffic LEVEL` | assumed `light` (with range) | Urban congestion level: `none`, `light`, `moderate`, or `heavy`. |
| `--depart DATETIME` | none | Departure in local time at the start (ISO format, e.g. `'2026-12-12 07:30'`). Enables time-of-day weekday/weekend traffic and hour-by-hour weather. |
| `--return-depart HH:MM` | none | Return departure time for a `--round-trip` (e.g. `17:30`); shifts return traffic, weather, and cold-start cooling. |
| `--max-speed QTY` | none | Top cruising speed (`65mph`, `110kmh`, or bare number in `--units`; valid range `20` to `300` km/h, or `5` to `300` km/h for bicycles). |
| `--temp VALUE` | `weather` | `weather` (default: live Open-Meteo lookup with wind and rain), `mild` (assumes mild dry weather), or a fixed outside temperature (e.g. `20F`, `-5C`). |
| `--temp-model on\|off` | `on` | Disable (`off`) temperature, cold-start, and short-trip adjustments. |
| `--cold-starts N` | `1` (`2` round-trip) | Number of cold engine starts (`0` = already warm). With `--distance` and no route, splits the trip into `N` equal short trips. |
| `--router SERVICE` | `ors` (with `valhalla,osrm` fallback locally; `ors` only when `DRIVEWELL_PUBLIC=1`) if keyed, else `valhalla,osrm` | Routing backend: `valhalla`, `osrm`, or `ors`. |
| `--hills on\|off` | `on` | Elevation and grade modelling (`off` assumes a level road). |
| `--speed-model on\|off` | `on` | Per-road speed/traffic modelling (`off` applies one rated figure from `--basis`). |
| `--basis CHOICE` | `combined` | Rated figure used when `--speed-model off`: `combined`, `highway`, or `city`. |

### Load, towing, and heavy-truck options

Fuel weight is always included automatically from tank capacity, `--start-fuel`, burn-down, and fill-ups (`0 kg/kWh` for EVs). Weight quantities accept `kg`, `lb`, `st` (`stone`), or `t` (`tonne`).

| Option | Default | Description |
|---|---|---|
| `--passengers N` | `1` | Total people in the vehicle including the driver (`1` to `60`). Mutually exclusive with `--payload`. |
| `--passenger-weight QTY` | `75kg` | Average weight per person (`75kg`, `165lb`, `12st`). Mutually exclusive with `--payload`. |
| `--cargo QTY` | `0` | Luggage or cargo weight (`40kg`, `90lb`, `6st`). Also adds gear/pannier weight on `--preset bicycle`. Mutually exclusive with `--payload`. |
| `--payload QTY` | none | Flat total load in addition to vehicle curb weight and fuel (`250kg`, `550lb`, `39st`). Replaces `--passengers`, `--passenger-weight`, and `--cargo`. |
| `--trailer TYPE` | none | Trailer type: `utility`, `boat`, `enclosed`, or `camper`. Requires `--trailer-weight`. |
| `--trailer-weight QTY` | none | Loaded trailer weight (e.g. `3500lb`, `1600kg`, `250st`, max `45000 kg`). Requires `--trailer`. |
| `--vehicle-weight QTY` | class typical | Override vehicle curb/operating weight (or combined rider + bike weight for `bicycle`). |
| `--truck-height QTY` | preset / none | Vehicle height for truck routing, e.g. `13.5ft` or `4.1m`. |
| `--truck-length QTY` | preset / none | Vehicle length for truck routing, e.g. `53ft` or `16.5m`. |
| `--truck-weight QTY` | preset / none | Gross vehicle weight for truck routing, e.g. `36t` or `80000lb`. |
| `--axles INT` | preset / none | Number of axles for truck routing. |

### Commuting cost options

| Option | Default | Description |
|---|---|---|
| `--commute N/PERIOD` | none | Recurring schedule: e.g. `5/week`, `20/month`, or `240/year` (defaults to round-trip commutes). Mutually exclusive with `--commute-dates`. |
| `--commute-weekends N` | `0` (or auto-min) | How many trips in `--commute` fall on weekends; automatically enforces a minimum when trips exceed weekdays (`>5/wk`, `>22/mo`, `>261/yr`). |
| `--commute-depart HH:MM` | `--depart` time / `08:00` | Outbound commute departure time (drives morning traffic and hourly weather). |
| `--commute-one-way` | `false` | Count each commute trip as one-way instead of a round trip. |
| `--commute-weeks N` | `52` | Working weeks per year for weekly/annual conversion (`1` to `52`, e.g. `48` for vacation). |
| `--commute-month YYYY-MM` | none | Anchor a monthly schedule to a specific month's weather (e.g. `2026-01`). |
| `--commute-dates SPEC` | none | Specific calendar dates, ranges, or weekday filters (e.g. `2026-12-16,2026-12-18` or `2026-01-05..2026-01-30:mon,wed,fri`; up to 400 dates). |
| `--commute-exclude SPEC` | none | Dates or ranges to exclude from `--commute-dates` (e.g. holidays). |
| `--commute-seasonal on\|off` | `on` | Use 12-month 5-year ERA5 seasonal / calendar-date weather (`off` scales from the single trip's weather). |
| `--summer-price-adjust PCT` | `0` (off) | Optional percentage adjustment applied to fuel/electricity prices during summer months (May–Sep Northern Hemisphere, Nov–Mar Southern Hemisphere; `-50` to `+100`). |

### Tank, fill-up, and EV charging options

Fuel/battery/glycogen amounts accept `auto`, `full`, fractions (`3/4`, `1/2 tank`, `1/8`), percentages (`50%`, `80%`), or explicit units (`40L`, `10gal`, `8impgal`, `75kWh`, `1500kcal`). Prefix with `to ` (such as `to 80%` or `to 3/4`) to fill up to a target level instead of adding a fixed quantity.

| Option | Default | Description |
|---|---|---|
| `--tank QTY` | class typical | Tank, battery, or glycogen capacity with unit (`55L`, `14.5gal`, `75kWh`, `1500kcal`). |
| `--battery-health PCT` | `100%` | EV/PHEV usable capacity remaining in an older battery (`20%` to `100%`, e.g. `90%`). |
| `--charge-to LEVEL` | `80%` (or `full` if sparse) | EV target state of charge at suggested DC fast-charging stops. |
| `--charge-kw FLOAT` | from vehicle / `150` | EV peak DC fast-charging power in kW. |
| `--start-charge PCT` | `100%` | PHEV starting battery state of charge (`0%` to `100%`). |
| `--start-fuel AMOUNT` | `full` | Fuel, charge, or glycogen level at departure. |
| `--reserve AMOUNT` | `1/8` | Minimum reserve level to maintain throughout the trip. |
| `--fill`, `--charge-at SPEC` | none | Repeatable. Format: `WHERE[=AMOUNT][;KW]`. `WHERE` can be a place/address, `station N` (from `--stations`), `stop N`, `start`, or distance (`300km`, `180mi`). Example: `--fill "station 12=to 80%;150kW"`. |
| `--stations all\|WHERE` | none | List numbered stations or chargers along the route (`all`, a distance like `120mi`, or a place name within 40 km / 25 mi). |
| `--min-charger-kw FLOAT` | none | EV minimum preferred DC fast-charger power in kW for suggested stops. |
| `--no-suggest` / `--suggest` | suggest enabled | Use only your `--fill` stops without suggesting additional stops (or override a trip file with `--suggest`). |
| `--no-stations` | `false` | Skip Overpass station lookups and suggest virtual stops by distance. |

### Prices, tolls, ferries, grid CO2, and output options

| Option | Default | Description |
|---|---|---|
| `--price PRICE` | auto | Whole-trip fuel, electricity, or carb price, e.g. `'1.65 CAD/L'`, `'3.49 USD/gal'`, `'0.22 EUR/kWh'`. A bare number uses `--currency` and the display unit (`gal` for US, `L` for metric, `kWh` for EV, `100kcal` for bicycle). |
| `--price-for CC[-REGION]=PRICE` | auto | Repeatable. Country or region price override, e.g. `'DE=1.79 EUR/L'`, `'US-CA=4.89 USD/gal'`, `'CA=0.12 CAD/kWh'`, or `'ALL=1.60 EUR/L'`. In `compare`, append a fuel kind when needed (e.g. `'DE=1.69 EUR/L diesel'`). |
| `--charge-price PRICE` | country table | EV public fast-charging price per kWh (whole trip), or PHEV home charging price per kWh. |
| `--charge-price-for CC[-REGION]=PRICE` | country table | Repeatable. EV public fast-charging price per kWh for a specific country or region. |
| `--tolls AMOUNT` | none | Total tolls for the trip in `--currency` (not looked up automatically). |
| `--ferry-fare AMOUNT` | none | Ferry fare per crossing in `--currency`. |
| `--ferry-co2 KG` | none | Ferry CO2e per crossing in kg. |
| `--ferry-wait TIME` | none | Terminal wait time before each ferry crossing, e.g. `45min`. |
| `--grid-co2 [CC[-REGION]=]G` | country/state table | Repeatable. Electricity carbon intensity in g CO2e/kWh everywhere (`350`) or for a region (`CA-BC=15`). |
| `--currency CODE` | start country's | Display currency (ISO 4217 code, e.g. `USD`, `EUR`, `CAD`, `GBP`, `JPY`). |
| `--units metric\|us` | `metric` | Display unit system (`km`/`L`/`°C`/`km/h` vs. `mi`/`gal`/`°F`/`mph`). |
| `--eia-key KEY` | env / Keychain / `DEMO_KEY` | Override US EIA API v2 key for this run. |
| `--links` | `false` | Print 1-click navigation links (Google Maps, Apple Maps, Waze, ABRP, PlugShare, OpenStreetMap). |
| `--export FMT:PATH` | none | Repeatable. Export results to `gpx`, `kml`, `ics`, or `summary` (Markdown), e.g. `--export gpx:trip.gpx --export ics:trip.ics`. |
| `--json` | `false` | Output the full structured JSON result to `stdout` (omits `geometry` and local `trip_id`). |

### Bicycle mode on `estimate`

Pass `--preset bicycle` (or `--car bicycle`) to model a human-powered bicycle trip along routed roads:

- Uses flat baseline energy (`22 kcal/km`, `21 km/h` cruising pace), 0% downhill regeneration, elevation climb/drop physics, headwind/tailwind, wet-road rolling resistance, and temperature.
- Override total rider + bike weight with `--vehicle-weight 82kg`, glycogen capacity with `--tank 1800kcal`, cruising cap with `--max-speed 28kmh`, or carb snack price with `--price "0.45 USD/100kcal"`.
- Outputs carb grams, snack equivalents (bananas, gels, croissants, burritos), hydration (`L` and 750 mL bottles), sodium (`mg`), fueling mix, climbing VAM (`m/h`), `0 g` tailpipe CO2, food-calorie CO2e, CO2e saved vs. a gas car, and suggested snack/water stops.
- For detailed cycling physiology (VO2 max, heart rate zones, aero posture, clothing, helmet, altitude, humidity, carb intake g/h, and steepest-ramp gearing), use `drivewell explore cycling` (documented below).

---

## `compare`

Runs 2 to 8 vehicles on the same route, looking up places, roads, elevation, and weather once, then printing a side-by-side table of cost, cost per distance, CO2e, energy used, total time (including charging), and stops.

```sh
python3 -m drivewell compare Berlin Paris \
  --car "2018 Skoda Octavia" \
  --car "2024 Tesla Model 3" \
  --car "l100km=8; name=Our van; fuel=diesel" \
  --car "preset=bicycle"
```

- Repeat `--car "CAR[;SETTING=VALUE]"` for each vehicle (yours first).
- Supported per-car semicolon settings (`CAR_FIELDS`): `car`, `id` (or `vehicle_id`), `option`, `name`, `preset`, `mpg`, `mpg_imp`, `l100km`, `kwh100km`, `adjust`, `fuel`, `price`, `tank`, `battery_health`, `charge_kw`, `charge_price`, `start_charge`, `vehicle_weight`, `passengers`, `passenger_weight`, `cargo`, `payload`.
- Top-level vehicle-specific options (`--tank`, `--battery-health`, `--charge-kw`, `--start-charge`, `--vehicle-weight`, `--truck-*`, `--axles`) apply only to the first car; all other route, weather, traffic, and price options apply to the comparison.
- Stop order stays fixed; `--fill`, `--stations`, `--suggest`, `--no-suggest`, `--optimize-stops`, `--links`, and `--export` are not used in `compare`.
- Supports `--config`, `--stops-file`, `--from-url`, `--trip`, `--season-date`, `--save-config`, and `--json`.

---

## Stop Ordering (`--optimize-stops`)

Stop optimization runs as an option on `estimate` (there is no separate `order` subcommand):

```sh
python3 -m drivewell Berlin Köln Hamburg Leipzig München \
  --l100km 7 --depart "2026-12-14 07:00" --optimize-stops cost
```

- **Goals:** `cost` (lowest cost), `co2` (lowest CO2 emissions), `driving-time` (shortest driving time), `total-time` (shortest total time including charging, `--stop-time`, and `--ferry-wait`).
- **Fixed endpoints:** The first and last stops stay fixed; a `--round-trip` begins and ends at the first stop.
- **Limits:** Requires 2 to 8 reorderable intermediate stops (`MAX_STOPS = 8`) and enforces a hard cap of `60` requests to shared map servers (`MAX_REQUESTS = 60`). Unavailable with `--distance` or heavy trucks (`TruckSpec`).
- **How it works:** Fetches one OSRM distance/time matrix, runs calibrated branch-and-bound with hourly traffic/weather/price/battery awareness, fetches detailed Valhalla legs for leading candidates, and verifies the top 3 orders plus yours with full `plan_trip` runs. Improvements smaller than 1% are not recommended.
- **Output:** Prints a comparison table, the best route sequence, and a ready-to-run command using the new stop order (with API keys stripped).

---

## `config`

Validates a trip file or stop list and converts it to TOML, YAML, or JSON.

```sh
python3 -m drivewell config trip.toml                    # validate and print normalized TOML
python3 -m drivewell config trip.toml -o trip.yaml       # convert TOML -> YAML
python3 -m drivewell config route.gpx --to json          # convert GPX waypoints -> JSON trip file
```

| Option | Default | Description |
|---|---|---|
| `FILE` | required | Local input trip file (`toml`, `yaml`, `json`) or stop list (`csv`, `tsv`, `geojson`, `gpx`, `kml`, `kmz`, `txt`, including a text file containing a map URL). |
| `--to FORMAT` | from `-o` extension, else `toml` | Output format: `toml`, `yaml`, or `json`. |
| `-o`, `--output FILE` | `stdout` | Write output to a file instead of printing to `stdout`. |

---

## `vehicles`, `presets`, and `fuels`

### `vehicles`

Browse or search rated vehicles across US EPA (1978 to 2027), Canada NRCan (1995 to 2025), EU EEA (2012 to 2019), UK VCA (2020 to 2025), and Open EV Data (2023 to 2025).

```sh
python3 -m drivewell vehicles                          # list available model years
python3 -m drivewell vehicles octavia                  # search by name across markets
python3 -m drivewell vehicles 2020                     # list makes for 2020
python3 -m drivewell vehicles 2020 Honda               # list models for 2020 Honda
python3 -m drivewell vehicles 2020 Honda Civic 4Dr     # list variants with [id: ...]
```

### `presets`

Lists the 15 built-in vehicle presets for classes outside standard passenger-car catalogues:

```sh
python3 -m drivewell presets
```

| Preset ID | Vehicle | Fuel | Typical Economy / Tank | Special Routing |
|---|---|---|---|---|
| `hd-pickup-diesel` | Heavy-duty pickup, diesel (3/4 to 1 ton) | `diesel` | 15 MPG, 130 L | No |
| `hd-pickup-gas` | Heavy-duty pickup, gasoline (3/4 to 1 ton) | `regular` | 12 MPG, 130 L | No |
| `cargo-van-diesel` | Large van, diesel (Sprinter/Transit/ProMaster) | `diesel` | 18 MPG, 95 L | No |
| `camper-van` | Camper van (class B) | `diesel` | 17 MPG, 95 L | No (2.9 m height) |
| `rv-class-c` | Motorhome, class C | `regular` | 10 MPG, 210 L | Truck (3.4 m H, 8 m L, 2 axles) |
| `rv-class-a` | Motorhome, class A (gasoline) | `regular` | 8 MPG, 300 L | Truck (3.8 m H, 11 m L, 2 axles) |
| `box-truck` | Box truck, class 6 diesel | `diesel` | 8.1 MPG, 190 L | Truck (3.8 m H, 9 m L, 2 axles) |
| `semi` | Tractor-trailer, class 8 diesel | `diesel` | 6.4 MPG, 1,140 L | Truck (4.1 m H, 21.5 m L, 5 axles) |
| `scooter-50` | Moped / 50 cc scooter | `regular` | 102 MPG (~2.3 L/100 km), 5 L | Motor scooter (no motorways, 50 km/h cap) |
| `scooter-125` | Commuter scooter (125-150 cc) | `regular` | 90 MPG (~2.6 L/100 km), 7 L | Motorcycle (95 km/h cap) |
| `motorcycle-commuter` | Motorcycle, commuter / middleweight (300-500 cc) | `regular` | 62 MPG (~3.8 L/100 km), 14 L | Motorcycle |
| `motorcycle-touring` | Motorcycle, touring / adventure (750-1200 cc) | `regular` | 43 MPG (~5.5 L/100 km), 20 L | Motorcycle |
| `e-scooter` | Electric scooter / moped (urban) | `electricity` | 5 kWh/100 km, 3.5 kWh (1.5 kW AC) | Motor scooter (no motorways, 55 km/h cap) |
| `e-motorcycle` | Electric motorcycle (highway-capable) | `electricity` | 9 kWh/100 km, 14 kWh (6.6 kW AC) | Motorcycle |
| `bicycle` | Bicycle (human-powered, carb-fueled) | `carbs` | ~22 kcal/km, 1,500 kcal glycogen | Cycling (ORS) |

### `fuels`

Explains fuel grades sold in a country with RON and AKI octane equivalents, ethanol/biodiesel blends, standards, and suitability for a given fuel requirement.

```sh
python3 -m drivewell fuels                                # list all supported ISO country codes
python3 -m drivewell fuels DE                             # list all grades sold in Germany
python3 -m drivewell fuels JP --fuel premium --home US    # compare Japan's grades to US equivalents
```

---

## `demo` (10 Offline Demos)

Lists, inspects offline snapshots of, exports configs for, or runs live 10 bundled example trips across every major world region.

```sh
python3 -m drivewell demo                                 # list all 10 demos by region
python3 -m drivewell demo us-ev --snapshot                # print saved offline snapshot instantly
python3 -m drivewell demo us-ev                           # run the demo live against current data
python3 -m drivewell demo eu-cross-border --save-config eu.toml
python3 -m drivewell demo compare-powertrains --snapshot --json
```

| Demo ID | Mode | Region | Title |
|---|---|---|---|
| `us-ev` | `estimate` | North America (featured) | Rockies EV & Charging |
| `bike-marin-climb` | `estimate` | North America (featured) | Cycling Marin Headlands |
| `eu-cross-border` | `estimate` | Europe (featured) | Europe Cross-Border |
| `metro-day` | `estimate` | Metro / Local (featured) | LA Full-Day Errands (5 stops) |
| `middle-east` | `estimate` | Middle East (featured) | Middle East Desert Highway |
| `compare-powertrains` | `compare` | North America | Compare: Gas vs PHEV vs EV |
| `east-asia` | `estimate` | Asia | Tokyo -> Kyoto Expressway |
| `oceania` | `estimate` | Oceania | New Zealand South Island EV |
| `africa` | `estimate` | Africa | South Africa Garden Route |
| `south-america` | `estimate` | South America | Chile Coastal & Andes Foothills |

---

## `trips` (Road Trips Library)

Searches and inspects Drive Well's offline, pre-geocoded catalog of **1,134 routes** (1,012 driving road trips and 122 cycling rides) with zero network calls.

```sh
python3 -m drivewell trips                                               # list top-rated routes
python3 -m drivewell trips --region europe --theme mountain --limit 10
python3 -m drivewell trips --mode cycling --country JP
python3 -m drivewell trips --search fjord --ev high --sort distance --units us
python3 -m drivewell trips us-big-sur-pch                                # inspect one route in detail
python3 -m drivewell estimate --trip us-big-sur-pch --season-date --car "2020 Honda Civic 4Dr"
```

| Option | Values / Default | Description |
|---|---|---|
| `ID` | optional | Inspect one route by ID (stops, seasonal notes, ratings, and verified sources). |
| `--search`, `-q Q` | `""` | Search text across title, summary, stops, countries, themes, and notes. |
| `--region SLUG` | `north-america`, `europe`, `middle-east`, `asia`, `oceania`, `south-america`, `africa` | Filter by world region. |
| `--season SEASON` | `spring`, `summer`, `autumn`, `winter` | Filter by best season. |
| `--theme THEME` | `coastal`, `mountain`, `desert`, `forest`, `historic`, `urban` | Filter by scenic theme. |
| `--mode MODE` | `driving`, `cycling` | Filter by travel mode. |
| `--days BUCKET` | `day`, `weekend`, `week`, `week+`, `epic` | Filter by trip duration bucket (`epic` = 8+ days). |
| `--ev LEVEL` | `high`, `medium`, `sparse` | Filter by EV fast-charging readiness. |
| `--country CC` | 2-letter ISO code | Filter by country (e.g. `US`, `NO`, `JP`, `OM`). |
| `--min-rating N` | float | Minimum editorial rating (`4.0`, `4.5`, or `5.0`). |
| `--sort ORDER` | `rating` (default), `distance`, `distance_desc`, `days`, `title` | Sort order. |
| `--limit N` / `--offset N` | all / `0` | Pagination controls. |
| `--units metric\|us` | `metric` | Display distance units. |
| `--json` | `false` | Print JSON output. |

---

## `explain`

Prints explanations and verified references from Drive Well's 24-topic glossary covering inputs, physics models, and result fields.

```sh
python3 -m drivewell explain                       # list all 24 topics by group
python3 -m drivewell explain charging-taper        # inspect one topic
python3 -m drivewell explain factors --markdown    # print as Markdown
python3 -m drivewell explain --json                # dump all topics as JSON
```

---

## `explore` (Offline Physics and Emissions Labs)

Runs 100% offline interactive calculators with zero network calls. Every lab accepts `--units metric|us` (default `metric`) and `--json`. (A 7th lab, `trip`, is available through the web UI and `POST /api/explore` using the `trip_id` token from a completed estimate.)

```sh
python3 -m drivewell explore speed --vehicle ev --speed 120 --distance 300
python3 -m drivewell explore temp --temp -5 --trip-distance 8 --trips 5
python3 -m drivewell explore charging --start-pct 10 --target-pct 80 --car-kw 200 --charger-kw 150 --battery-kwh 75
python3 -m drivewell explore towing --grade 5 --trailer enclosed --trailer-weight 1600 --headwind 20 --rain
python3 -m drivewell explore grid --country NO
python3 -m drivewell explore cycling --distance 80 --climb 1200 --altitude 1500 --temp 24 --humidity 60 --intake 60 --max-grade 10
```

| Lab | Key Options and Defaults |
|---|---|
| `speed` | `--vehicle gas\|hybrid\|ev\|truck` (default `gas`), `--speed`, `--distance`, `--price`, `--currency`, `--grid-g-per-kwh`. |
| `temp` | `--temp` (°C metric / °F US), `--temp-c`, `--trip-distance` / `--distance`, `--trips` (default `5`). |
| `charging` | `--start-pct` (default `10`), `--target-pct` (default `80`), `--car-kw`, `--charger-kw`, `--battery-kwh` (default `75`). |
| `towing` | `--grade` (0 to 8%, default `4`), `--trailer none\|utility\|boat\|enclosed\|camper` (default `none`), `--trailer-weight`, `--headwind` (negative = tailwind), `--rain`, `--speed`, `--distance`, `--fuel-price`, `--kwh-price`, `--currency`. |
| `grid` | `--country` (e.g. `NO`, `FR`, `US-CA`, `DE`, `AU`), `--grid-g-per-kwh` / `--grid`, `--gas-mpg`, `--hybrid-mpg`, `--ev-kwh-per-100mi`, `--gas-l100km`, `--hybrid-l100km`, `--ev-kwh-per-100km`. |
| `cycling` | `--distance` / `--distance-km` (10 to 200), `--climb` / `--climb-m` (0 to 2500), `--wind` / `--headwind` / `--wind-kmh` (-30 to +40), `--altitude` / `--altitude-m` (0 to 4000, default `0`), `--temp` / `--temp-c` (0 to 40, default `20 °C`), `--humidity` (20 to 95%, default `50`), `--intake` (0 to 90 g/h carbs, default `30`), `--max-grade` (2 to 20%, default `8`), `--rider-weight` / `--rider-weight-kg` (45 to 130, default `75 kg`), `--bike-weight` / `--bike-weight-kg` (6.5 to 22, default `9.5 kg`), `--weight` / `--weight-kg` (legacy combined), `--bike-type aero\|road\|gravel\|touring` (default `road`), `--position aero_bars\|drops\|hoods\|upright` (default `hoods`), `--clothing skinsuit\|fitted_kit\|casual\|jacket` (default `fitted_kit`), `--helmet tt_helmet\|aero_road\|standard\|commuter` (default `standard`), `--vo2-max` (28 to 85, default `48`), `--resting-hr` (38 to 90, default `58`), `--max-hr` (140 to 215, default `185`), `--zone` (1 to 5, default `2`), `--carb-price` (per 100 kcal in active currency, default `0.42` EUR under `--units metric` or `0.45` USD under `--units us`), `--currency` (default `EUR` for metric, `USD` for us). |

---

## `sources`, `data`, `check`, `serve`, and `mcp`

### `sources`

Prints every cited data source and methodology reference from `drivewell/references.py`.

```sh
python3 -m drivewell sources
python3 -m drivewell sources --markdown > docs/REFERENCES.md
```

### `data` (`update` and `status`)

Refreshes or inspects cached live price and exchange-rate tables stored in `DRIVEWELL_CACHE_DIR` (`~/.cache/drivewell` by default).

```sh
python3 -m drivewell data status
python3 -m drivewell data update                     # refresh feeds past their freshness window
python3 -m drivewell data update fx eia-fuel --force # force refresh specific feeds
```

Available sources: `fx` (daily), `eia-fuel` (daily), `eu-oil-bulletin` (daily), `uk-fuel` (daily), `statcan-fuel` (daily), `fuelwatch-wa` (12 h), `eurostat-electricity` (7 days), `eia-electricity` (7 days).

### `check`

Runs a live diagnostic against every external service Drive Well uses (EPA, Nominatim/ORS, Photon, Valhalla, EIA, EU Weekly Oil Bulletin, gov.uk, StatCan, FuelWatch, Eurostat, Open-Meteo forecast and archive, Frankfurter FX, and configured Overpass servers). Reports which API key source was found without ever printing key values. Exits `1` only if an essential service with no fallback fails.

```sh
python3 -m drivewell check
```

### `serve`

Starts the local web UI and HTTP API server (`drivewell/web.py`). Reads `drivewell/static/index.html` once at startup.

```sh
python3 -m drivewell serve
python3 -m drivewell serve --port 8001 --no-open
python3 -m drivewell serve --host 0.0.0.0 --port 8080 --no-open
```

| Option | Default | Description |
|---|---|---|
| `--host HOST` | `DRIVEWELL_HOST` or `127.0.0.1` | Bind address. |
| `--port PORT` | `DRIVEWELL_PORT`, `PORT`, or `8000` | Listening TCP port (`1` to `65535`). |
| `--no-open` | `false` | Do not open the default web browser automatically. |

### `mcp`

Starts the Model Context Protocol (MCP) JSON-RPC 2.0 server on `stdin`/`stdout` (with logs redirected to `stderr`).

```sh
python3 -m drivewell mcp
```

Exposes 10 tools: `estimate_trip`, `compare_cars`, `order_stops`, `find_cars`, `find_road_trips`, `list_presets`, `list_fuel_grades`, `explain_concept`, `read_trip_file`, and `write_trip_file`. See [ARCHITECTURE.md](ARCHITECTURE.md#mcp-server-tool-surface) for protocol versions and tool schemas.

---

## Trip Files, Stop Lists, Map Links, and Exports

### Trip files (TOML, YAML, JSON)

Trip files store `estimate` option names using underscores (`round_trip`, `max_speed`, `no_ferries`), plus `stops` and `cars` tables. Limits: up to `50` stops (`MAX_STOPS`), up to `8` cars (`MAX_CARS`), and `256 kB` maximum file size (`MAX_TEXT`). API keys (such as `eia_key`) are ignored on read and never written on save.

```toml
# A Drive Well trip. Use it with: python3 -m drivewell estimate --config FILE
drivewell = 1
round_trip = true
depart = "2026-12-20 07:30"
max_speed = "110kmh"

[[stops]]
place = "Vancouver, British Columbia"

[[stops]]
place = "Calgary, Alberta"
at = "51.0447,-114.0719"
time = "2h"

[[cars]]
car = "2020 Honda Civic 4Dr"

[[cars]]
car = "2024 Tesla Model 3"
```

### Stop list formats (`--stops-file` or `config`)

| Format | Extensions / Detection | Notes |
|---|---|---|
| CSV / TSV | `.csv`, `.tsv` | Auto-detects `;`, `\t`, or `,` delimiter. Recognizes column headers including `place`/`address`/`location`, `name`, `street`, `city`, `state`/`province`, `postcode`/`zip`, `country`, `at`/`coordinates`, `lat`/`lon`, and `time`/`stay`/`duration`. Counties are ignored. Without a recognized header row, joins non-empty cells per row. |
| GeoJSON | `.geojson`, `.json` | Reads `FeatureCollection` `Point` features (`[lon, lat]`) and feature properties. |
| GPX | `.gpx` | Reads `<rtept>`, else `<wpt>`, else start/end `<trkpt>` of each `<trk>`. Rejects XML `DOCTYPE`/`ENTITY` declarations. |
| KML / KMZ | `.kml`, `.kmz` | Reads `<Placemark>` `<Point>` coordinates, else `<LineString>` start/end endpoints. KMZ archives extract `doc.kml` (or first `.kml`) with a `256 kB` uncompressed ceiling and reject `DOCTYPE`/`ENTITY`. |
| TOML / YAML / JSON | `.toml`, `.yaml`, `.yml`, `.json` | Accepts either a full trip object or a plain list of stops (strings, objects, or `[lat, lon]` pairs). |
| Plain text | `.txt` or fallback | One place per line; skips blank lines and `#` comments; strips leading bullets (`-`, `*`, `•`) and list numbers (`1.`, `2)`). |

### Map URL import (`--from-url`)

Supports Google Maps (Directions API v1 `?api=1&origin=...&waypoints=...&destination=...`, path `/maps/dir/A/B/C/...`, legacy `?saddr=...&daddr=...`, `/maps/place/...`, search `?query=`/`?q=`/`?ll=`, viewport `/maps/@lat,lon`) and Apple Maps (`/directions?source=...&waypoint=...&destination=...`, legacy `?saddr=...&daddr=...`, `/place`).

Short links (`maps.app.goo.gl`, `goo.gl/maps`, `maps.apple`) are expanded via `HEAD` (falling back to `GET` on `405`) inspecting only HTTP `3xx` `Location` headers (up to `5` hops, `6 s` timeout, no HTML download), with DNS verification requiring globally routable public IPs.

### Result exports (`--export` and `--links`)

| Format | Flag | Contents |
|---|---|---|
| GPX 1.1 | `--export gpx:trip.gpx` | `<wpt>` stops and fuel/charging stops, `<rte>` route points, and `<trk>` route geometry. |
| KML 2.2 | `--export kml:trip.kml` | `<Placemark>` points for stops and fill-ups plus `<LineString>` route geometry. |
| ICS (RFC 5545) | `--export ics:trip.ics` | Calendar events for the trip legs, dwell times, and refueling/charging stops (uses `--depart` when provided). |
| Markdown summary | `--export summary:trip.md` | Shareable Markdown breakdown of route, vehicle, energy, cost, CO2e, and stops. |
| Navigation links | `--links` | Google Maps (up to 9 waypoints / 2,048 chars), Apple Maps (up to 14 waypoints / 4,096 chars), Waze, ABRP (EV/PHEV), PlugShare (per charging stop), and OpenStreetMap. |

---

## Environment Variables Reference

Drive Well also loads `KEY=VALUE` lines from `~/.config/drivewell/env` (or `%APPDATA%\drivewell\env` on Windows), falling back to legacy `~/.config/tripfuel/env` without overriding variables already present in the environment. Variables marked with **Legacy fallback** check `TRIPFUEL_<NAME>` when `DRIVEWELL_<NAME>` is unset.

| Variable | Legacy Fallback | Default | Purpose |
|---|---|---|---|
| `DRIVEWELL_ORS_KEY` | `TRIPFUEL_ORS_KEY` | unset | OpenRouteService API key; switches routing, elevation, and Pelias geocoding/autocomplete to ORS. |
| `DRIVEWELL_EIA_KEY` | `EIA_API_KEY` | macOS Keychain `api-key.EIA`, else `DEMO_KEY` | US EIA API v2 key for weekly US fuel and residential electricity prices. |
| `EIA_API_KEY_KEYCHAIN_ITEM` | none | `api-key.EIA` | Override macOS Keychain item name for the EIA key. |
| `DRIVEWELL_NEXTGIS_KEY` | `NEXTGIS_OVERPASS_KEY` | macOS Keychain `api-key.nextGISoverpass`, else unset | NextGIS Overpass key for fuel/charging station lookups along routes. |
| `NEXTGIS_OVERPASS_KEY_KEYCHAIN_ITEM` | none | `api-key.nextGISoverpass` | Override macOS Keychain item name for the NextGIS key. |
| `DRIVEWELL_CACHE_DIR` | `TRIPFUEL_CACHE_DIR` | `$XDG_CACHE_HOME/drivewell` (`~/.cache/drivewell`) or `%LOCALAPPDATA%\drivewell` | On-disk cache directory for geocodes, routes, prices, FX, and shared-host pacing stamps. |
| `DRIVEWELL_HOST` | `TRIPFUEL_HOST` | `127.0.0.1` | Default bind host for `drivewell serve`. |
| `DRIVEWELL_PORT` | `TRIPFUEL_PORT`, `PORT` | `8000` | Default listening port for `drivewell serve`. |
| `DRIVEWELL_PUBLIC` | `TRIPFUEL_PUBLIC` | unset (`false`) | Set to `1`, `true`, or `yes` to enable public hosting mode (per-IP rate limits, ORS-only routing when keyed, omits non-WA static Australian AIP fuel prices). |
| `DRIVEWELL_ALLOWED_HOSTS` | `TRIPFUEL_ALLOWED_HOSTS` | local hosts only | Comma-separated external hostnames permitted in `Host` and `Origin` headers on `serve`. |
| `DRIVEWELL_PROXY_SECRET` | none | unset | Shared secret required in the `X-DriveWell-Proxy-Secret` header on every web request except `/healthz`. |
| `TURNSTILE_SECRET` | none | unset | Cloudflare Turnstile secret key (enables fail-closed verification on `/api/estimate`, `/api/compare`, `/api/optimize`, `/api/import`). |
| `TURNSTILE_SITEKEY` | none | unset | Cloudflare Turnstile public sitekey exposed via `/api/money`. |
| `TURNSTILE_HOSTNAMES` | none | unset | Comma-separated expected hostnames verified against Turnstile Siteverify responses. |
| `DRIVEWELL_THEME` | `TRIPFUEL_THEME` | unset (standalone) | Default theme CSS adapter name (`^[a-z0-9-]+$`) matching `drivewell/static/themes/<name>.css`. |
| `DRIVEWELL_PARENT_URL` | `TRIPFUEL_PARENT_URL` | unset | Validated `http(s)://` URL for an optional host-site back-link in the web header. |
| `DRIVEWELL_PARENT_NAME` | `TRIPFUEL_PARENT_NAME` | hostname of `PARENT_URL` | Display label for the host-site back-link. |
| `DRIVEWELL_FRAME_ANCESTORS` | `TRIPFUEL_FRAME_ANCESTORS` | unset | Space- or comma-separated CSP `frame-ancestors` tokens sent on `GET /` and `GET /index.html`. |
| `DRIVEWELL_ROUTER` | `TRIPFUEL_ROUTER` | `ors,valhalla,osrm` (if keyed locally; `ors` only when `DRIVEWELL_PUBLIC=1`), else `valhalla,osrm` | Comma-separated router preference order (`ors`, `valhalla`, `osrm`). |
| `DRIVEWELL_LANG` | `TRIPFUEL_LANG` | `en` | Preferred language code passed to Nominatim (`accept-language`) and Photon (`lang` for `en`/`de`/`fr`). |
| `DRIVEWELL_TILE_URL` | `TRIPFUEL_TILE_URL` | `https://tile.openstreetmap.org/{z}/{x}/{y}.png` | Custom raster map tile URL template for the web UI. |
| `DRIVEWELL_TILE_CREDIT` | `TRIPFUEL_TILE_CREDIT` | `""` | Custom tile attribution text paired with `DRIVEWELL_TILE_URL`. |
| `DRIVEWELL_VALHALLA_URL` | `TRIPFUEL_VALHALLA_URL` | `https://valhalla1.openstreetmap.de` | Custom Valhalla server base URL. |
| `DRIVEWELL_OSRM_URL` | `TRIPFUEL_OSRM_URL` | `https://router.project-osrm.org` | Custom OSRM server base URL. |
| `DRIVEWELL_ORS_URL` | `TRIPFUEL_ORS_URL` | `https://api.heigit.org/openrouteservice` | Custom OpenRouteService base URL. |
| `DRIVEWELL_ORS_GEOCODE_URL` | `TRIPFUEL_ORS_GEOCODE_URL` | `https://api.heigit.org/pelias/v1` (or derived from `DRIVEWELL_ORS_URL` when set) | Custom OpenRouteService Pelias geocoding base URL. |
| `DRIVEWELL_NOMINATIM_URL` | `TRIPFUEL_NOMINATIM_URL` | `https://nominatim.openstreetmap.org` | Custom Nominatim server base URL. |
| `DRIVEWELL_PHOTON_URL` | `TRIPFUEL_PHOTON_URL` | `https://photon.komoot.io` | Custom Photon autocomplete URL, or `off` to disable suggestions. |
| `DRIVEWELL_OVERPASS_URL` | `TRIPFUEL_OVERPASS_URL` | NextGIS (if keyed) + `overpass.private.coffee` | Custom Overpass API endpoint URL. |
| `DRIVEWELL_EPA_URL` | `TRIPFUEL_EPA_URL` | `https://www.fueleconomy.gov/ws/rest` | Custom EPA vehicle ratings API base URL (paths like `/vehicle/...` are appended). |
| `DRIVEWELL_EIA_URL` | `TRIPFUEL_EIA_URL` | `https://api.eia.gov/v2/petroleum/pri/gnd/data/` | Custom EIA retail fuel price endpoint. |
| `DRIVEWELL_EIA_POWER_URL` | `TRIPFUEL_EIA_POWER_URL` | `https://api.eia.gov/v2/electricity/retail-sales/data/` | Custom EIA residential electricity endpoint. |
| `DRIVEWELL_FX_URL` | `TRIPFUEL_FX_URL` | Frankfurter ECB endpoint | Primary FX rates endpoint. |
| `DRIVEWELL_FX_WIDE_URL` | `TRIPFUEL_FX_WIDE_URL` | Frankfurter wide endpoint | Secondary FX rates endpoint for non-ECB currencies. |
| `XDG_CONFIG_HOME` / `APPDATA` | none | `~/.config` / `%APPDATA%` | Base directory for locating `drivewell/env`. |
| `XDG_CACHE_HOME` / `LOCALAPPDATA` | none | `~/.cache` / `%LOCALAPPDATA%` | Base directory for locating `drivewell` cache when `DRIVEWELL_CACHE_DIR` is unset. |
