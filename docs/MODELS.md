# Drive Well: Mathematical & Physical Models

This document specifies the mathematical, physical, energy, charging, emissions, pricing, attribution, and cycling physiology models implemented in Drive Well. Every equation, constant, threshold, and fallback behavior below is derived directly from the Python implementation in `drivewell/` and its build scripts in `scripts/`.

For the complete bibliography, primary publications, data licenses, and verified source URLs cited throughout this document, see [docs/REFERENCES.md](REFERENCES.md).

---

## Contents

1. [Modeling Pipeline & Unit Conventions](#1-modeling-pipeline--unit-conventions)
2. [Vehicle Ratings & EPA 2008 5-Cycle Normalization](#2-vehicle-ratings--epa-2008-5-cycle-normalization)
3. [Speed, Road Class & Traffic Consumption Model](#3-speed-road-class--traffic-consumption-model)
4. [Road Load, Hills, Wind, Rain, Air Density & Regenerative Braking](#4-road-load-hills-wind-rain-air-density--regenerative-braking)
5. [Ambient Temperature & Cold-Start Warm-Up](#5-ambient-temperature--cold-start-warm-up)
6. [Towing & Trailer Physics](#6-towing--trailer-physics)
7. [EV Fast-Charging Curves & Refueling / Tank Planning](#7-ev-fast-charging-curves--refueling--tank-planning)
8. [Greenhouse Gas Emissions Model](#8-greenhouse-gas-emissions-model)
9. [Pricing, Fuel Grade Matching, Road Charges & Currency Conversion](#9-pricing-fuel-grade-matching-road-charges--currency-conversion)
10. [Cycling Physics, Aerodynamics & Physiology](#10-cycling-physics-aerodynamics--physiology)
11. [Cost & Emissions Attribution ("What Drives the Cost")](#11-cost--emissions-attribution-what-drives-the-cost)
12. [Stop-Order Optimization (`drivewell/optimize.py`)](#12-stop-order-optimization-drivewelloptimizepy)
13. [Consolidated Assumptions & Known Limitations](#13-consolidated-assumptions--known-limitations)

---

## 1. Modeling Pipeline & Unit Conventions

### 1.1 Trip Estimation Pipeline

Every trip estimate runs through `plan_trip()` in `drivewell/trip.py`, executing the following stages in order:

1. **Geocoding & Routing:** Stops are geocoded and routed into ordered road segments (`drivewell/routing/base.py:Segment`), each carrying length ($\text{km}$), router free-flow speed, posted speed limit, optional truck speed limit, road class, urban flag, country/region codes, leg index, ferry flag, and bridge/tunnel structure flag.
2. **Segment Subdivision:** When a departure time, weather lookup, or elevation path is active, segments longer than $15.0\text{ km}$ are split into equal sub-segments (`by_the_hour()` in `drivewell/model.py`) so traffic level, temperature, wind, and rain can vary along long road sections.
3. **Pace Calibration:** For motorized routed trips, Drive Well runs a free-flow, mild baseline pass and computes a per-leg pace multiplier:
   $$\text{pace}_{\ell} = \frac{t_{\text{router},\ell}}{t_{\text{model, free},\ell}}$$
   Fuel consumption is evaluated from the model's own effective speed on each segment, while elapsed clock time is scaled by $\text{pace}_{\ell}$ so weather and time-of-day traffic align with the router's leg duration.
4. **Core Energy Pass (`model.run` or `model.run_plug_in`):** Evaluates temperature-adjusted consumption, speed/traffic effects, trailer factor, wheel-force adjustments (`resistance.apply`), and cold-start warm-up (`_add_warmup`).
5. **Regional Pricing, Road Charges & Emissions:** Aggregates energy by `(country, region)`, matches local fuel grades, converts currencies, computes road user charges, and calculates exhaust $\text{CO}_2$ and well-to-wheel $\text{CO}_2\text{e}$.
6. **Tank & Charging Stop Simulation (`refuel.py`, `charging.py`):** Simulates user-specified and/or suggested refueling or EV charging stops.
7. **Charging-Pause Convergence Loop:** Because EV charging stops shift downstream clock times (which can change hourly weather and time-of-day traffic), `plan_trip()` iterates up to 4 passes when a departure time is set, stopping early when every charging stop agrees within $2\text{ km}$ in position and $0.05\text{ h}$ ($3\text{ min}$) in duration.
8. **Optional Factor Attribution (`factors.explain`):** Re-runs counterfactual baselines to rank what makes the trip's cost and $\text{CO}_2\text{e}$ higher or lower than usual.

### 1.2 Internal Base Units & Exact Conversion Constants

All internal calculations use metric units (`drivewell/units.py`, `drivewell/economy.py`, `drivewell/prices.py`, `drivewell/volume.py`):

| Quantity | Internal Unit | Conversion Constant | Source Module |
| :--- | :--- | :--- | :--- |
| Distance | $\text{km}$ | $1\text{ mi} = 1.609344\text{ km}$ (`KM_PER_MI`) | `units.py` |
| Liquid fuel volume | $\text{L}$ | $1\text{ US gal} = 3.785411784\text{ L}$ (`L_PER_GAL`) | `units.py` |
| Imperial volume | $\text{L}$ | $1\text{ imp gal} = 4.54609\text{ L}$ (`L_PER_IMPGAL` / `L_PER_IMP_GAL`) | `prices.py`, `volume.py` |
| Electrical energy | $\text{kWh}$ | $1\text{ kWh} = 3.6\text{ MJ}$ | `resistance.py` |
| Cycling energy | $\text{kcal}$ | $1\text{ kcal} = 4.184\text{ kJ}$ | `resistance.py`, `explore.py` |
| Mass | $\text{kg}$ | $1\text{ lb} = 0.45359237\text{ kg}$ (`KG_PER_LB`), $1\text{ st} = 6.35029318\text{ kg}$ (`KG_PER_ST`) | `units.py` |
| Length / Elevation | $\text{m}$ | $1\text{ ft} = 0.3048\text{ m}$ | `units.py` |
| Force | $\text{N}$ | $1\text{ lbf} = 4.4482216\text{ N}$ (`LBF`) | `resistance.py` |
| Fuel economy | $\text{L}/100\text{ km}$ | $\text{L}/100\text{ km} = \frac{100 \times 3.785411784}{1.609344 \times \text{MPG}_{\text{US}}} \approx \frac{235.214583}{\text{MPG}_{\text{US}}}$ | `units.py` |
| Imperial MPG | $\text{L}/100\text{ km}$ | $\text{L}/100\text{ km} = \frac{282.480936}{\text{MPG}_{\text{imp}}}$ | `economy.py` |
| EV consumption | $\text{kWh}/100\text{ km}$ | $\text{kWh}/100\text{ km} = \frac{\text{kWh}/100\text{ mi}}{1.609344}$ | `economy.py` |

Note that `mpg_to_l100km(x)` is its own mathematical inverse: $\text{MPG}_{\text{US}} = 235.214583 / (\text{L}/100\text{ km})$.

---

## 2. Vehicle Ratings & EPA 2008 5-Cycle Normalization

Source modules: `drivewell/economy.py`, `drivewell/vehicles.py`, `drivewell/presets.py`, `scripts/build_epa_snapshot.py`, `scripts/build_world_cars.py`.  
References: [40 CFR 600.210-08](REFERENCES.md#methods), [ICCT Lab-to-Road](REFERENCES.md#methods), [EPA fueleconomy.gov](REFERENCES.md#data-sources), [NRCan](REFERENCES.md#data-sources), [EEA](REFERENCES.md#data-sources), [UK VCA](REFERENCES.md#data-sources), [Open EV Data](REFERENCES.md#data-sources).

### 2.1 Common Rating Basis

Drive Well never mixes fuel-economy ratings from different regulatory test procedures. Every catalog vehicle is normalized to **US EPA's 2008 5-cycle label basis** before being passed into the route consumption model.

#### EPA 1978-1983 (Unadjusted Lab Results)

Model years 1978-1983 are stored in the built-in snapshot (`epa_vehicles.csv.gz`) from EPA Fuel Economy Guide unadjusted laboratory files and converted to the 2008 label basis using EPA's harmonic adjustment equations (40 CFR 600.210-08, verified against all 1984 restated EPA records in `scripts/build_epa_snapshot.py`):

$$\text{MPG}_{\text{city,08}} = \frac{1}{0.003259 + \frac{1.1805}{\text{MPG}_{\text{city,lab}}}}$$

$$\text{MPG}_{\text{hwy,08}} = \frac{1}{0.001376 + \frac{1.3466}{\text{MPG}_{\text{hwy,lab}}}}$$

$$\text{MPG}_{\text{comb,08}} = \frac{1}{\frac{0.55}{\text{MPG}_{\text{city,08}}} + \frac{0.45}{\text{MPG}_{\text{hwy,08}}}}$$

#### EPA 1984-2007 and 2008+

Live `fueleconomy.gov` lookups (`city08`, `highway08`, `comb08` for combustion; `cityE`, `highwayE`, `combE` for electric) and the 1984-2027 snapshot already report EPA's restated 2008 5-cycle figures.

#### Non-US Catalog Conversions (`world_vehicles.csv.gz`)

Vehicles not listed by EPA are built in `scripts/build_world_cars.py` and converted to EPA's 2008 basis using empirical median EPA-to-source ratios matched across identical models sold in both markets:

| Market / Dataset | Original Test | Powertrain / Scope | Conversion to EPA Basis (`combined / rated`) | Notes |
| :--- | :--- | :--- | :--- | :--- |
| Canada (NRCan 1995-2025) | 5-cycle | All (petrol, diesel, EV) | $1.000$ | Same test method as EPA; 1995-2014 are NRCan's approximate 5-cycle restatements |
| Europe (EEA 2012-2019) | NEDC (from $\text{g CO}_2/\text{km}$) | Petrol & Diesel | Year-specific median ratio: $1.245$ (2012), $1.246$ (2013), $1.289$ (2014), $1.297$ (2015), $1.323$ (2016), $1.302$ (2017), $1.297$ (2018), $1.220$ (2019) | Raw rated $\text{L}/100\text{ km} = \frac{\text{CO}_2\text{ (g/km)}}{\text{CO}_{2,\text{L}}} \times 100$ with $\text{CO}_{2,\text{L}} = 2280\text{ g/L}$ (petrol) and $2620\text{ g/L}$ (diesel) |
| UK (VCA 2022 & 2025) | WLTP | Petrol (ICE) | $1.094$ | Median across matched `WLTP_PAIRS` with identical displacement ($\pm 0.06\text{ L}$) |
| UK (VCA 2022 & 2025) | WLTP | Diesel (ICE & diesel HEV) | $1.044$ | Derived as $r_{\text{petrol}} \times \frac{1.181}{1.237}$ from EU on-board fuel-consumption gap ($18.1\%$ diesel vs $23.7\%$ petrol above WLTP) |
| UK (VCA 2022 & 2025) | WLTP | Petrol Hybrid (HEV) & PHEV fuel mode | $1.015$ | Median across matched hybrid pairs |
| UK (VCA 2022 & 2025) | WLTP | BEV & PHEV electric mode | $1.166$ | Median across matched EV pairs; WLTP electric range scaled by $1 / 1.166$ |
| Worldwide EVs (`open-ev-data`) | WLTP range + net battery | BEV | $1.397$ | Raw figure $= \frac{E_{\text{net, kWh}}}{R_{\text{WLTP, km}}} \times 100$; factor covers ~12% AC wall-to-battery charging loss plus WLTP-to-EPA gap; range scaled by $1 / 1.166$ |

For UK VCA rows that report the four WLTP speed phases (Low $3.095\text{ km}$, Medium $4.756\text{ km}$, High $7.162\text{ km}$, Extra-High $8.254\text{ km}$; total $23.267\text{ km}$) without a combined figure, combined consumption is their distance-weighted average. Non-electric UK WLTP entries with all four phases synthesize EPA-aligned city (~34 km/h) and highway (~78 km/h) figures via:

$$c_{\text{raw}} = 0.26 \cdot p_{\text{low}} + 0.74 \cdot p_{\text{med}}, \qquad h_{\text{raw}} = 0.40 \cdot p_{\text{high}} + 0.60 \cdot p_{\text{extra}}$$

rescaled by $s = \frac{C_{\text{EPA}}}{0.55\,c_{\text{raw}} + 0.45\,h_{\text{raw}}}$ so the 55/45 combined identity holds exactly.

**Unsupported regional test cycles:** Japanese (JC08 / WLTC), Korean, Australian, Indian, and Chinese domestic ratings are not implemented.

### 2.2 City/Highway Split Estimation & User Adjustments

When a vehicle record or manual entry provides only a combined consumption figure $C$ (in $\text{L}/100\text{ km}$ or $\text{kWh}/100\text{ km}$):

1. In `build_epa_snapshot.py`, newer EPA records missing city/highway figures first inherit the median `(city/combined, highway/combined)` ratio of model-year `2017+` records of the same `(make, model, fuelType1)` (`split = "model"`), falling back to the drivetrain type median (`split = "type"`).
2. At runtime in `Economy.split_combined()` (`drivewell/model.py`), missing city/highway figures are synthesized as:
   - **Combustion** (typical 0.75 city/highway MPG ratio under EPA 55/45 weighting):
     $$C_{\text{city}} = 1.127\,C, \qquad C_{\text{hwy}} = \frac{C}{1.183}$$
   - **Electric** (median ratios of EPA-rated 2017-2023 EVs, which consume less in city driving than on highways):
     $$C_{\text{city}} = 0.955\,C, \qquad C_{\text{hwy}} = 1.054\,C$$
3. When combined consumption is missing but city and/or highway are present (`economy.py`), combined consumption is computed in consumption space (equivalent to harmonic mean in MPG):
   $$C_{\text{comb}} = 0.55\,C_{\text{city}} + 0.45\,C_{\text{hwy}}$$
4. A user percentage adjustment `pct` (`--adjust`, constrained to $\text{pct} > -100\%$) rescales city, highway, and combined consumption identically:
   $$C' = \frac{C}{1 + \text{pct}/100}$$
   where positive `pct` represents better economy (lower consumption per distance).

### 2.3 Hybrid, Plug-In Hybrid (PHEV) & Electric Vehicle Handling

- **EVs (`kind = "electric"`):** Consumption is stored in $\text{kWh}/100\text{ km}$ (wall-to-wheel, matching EPA `combE`). When EPA range and consumption are known, rated battery capacity is derived as:
  $$E_{\text{rated}} = \frac{R_{\text{mi}} \times \text{kWh}/100\text{ mi}}{100}$$
  Otherwise `default_tank()` assumes `EV_BATTERY_KWH = 60.0 kWh`.
- **Conventional Hybrids (`hybrid = True`, `plug = None`):** Use liquid fuel economy with capped low-speed congestion penalties (`model.py`), AAA hybrid temperature curves (`temperature.py`), Atkinson-cycle marginal efficiency, and a bounded $1.5\text{ kWh}$ regenerative braking buffer (`resistance.py`).
- **Plug-In Hybrids (`plug != None`):** Represented as a hybrid `Economy` carrying a nested electric `Economy` in `econ.plug`. Usable starting battery energy is:
  $$E_{\text{start}} = E_{\text{plug,rated}} \times h_{\text{batt}} \times s_{\text{start}} \times f_{\text{cold}}(T_0)$$
  where $h_{\text{batt}}$ is battery health (`--battery-health`, default $1.0$), $s_{\text{start}}$ is starting charge share (`--start-charge`, default $1.0$), and $f_{\text{cold}}(T_0)$ is `temperature.battery_share()` at departure temperature. In `run_plug_in()` (`drivewell/model.py`):
  1. The route is simulated in electric mode (`econ.plug`) to find the exact depletion distance $d_{\text{elec}}$ where cumulative electrical energy reaches $E_{\text{start}}$.
  2. If $d_{\text{elec}} < d_{\text{total}}$, the segment straddling $d_{\text{elec}}$ is split linearly at $d_{\text{elec}}$ so electric and combustion segments align cleanly.
  3. The route is simulated on liquid fuel (`econ`), with a cold engine start inserted at $d_{\text{elec}}$ (when cold starts are enabled, i.e., not suppressed with `--cold-starts 0`) plus any scheduled cold starts strictly after $d_{\text{elec}}$.
  4. Legs up to $d_{\text{elec}}$ record `fuel = 0` and `kwh = e.fuel`; legs beyond $d_{\text{elec}}$ record liquid fuel and `kwh = 0`. Road-load attribution (`run.extra`) is scaled by the fuel-driven distance share $(1 - d_{\text{elec}} / d_{\text{total}})$.

### 2.4 Class Defaults & Built-In Presets

When a vehicle record omits operating mass or tank size, `CLASS_DEFAULTS` (`drivewell/economy.py`) applies:

| Vehicle Class | Default Operating Mass ($\text{kg}$) | Default Tank / Energy Capacity |
| :--- | ---: | :--- |
| `car` | $1450$ | $50.0\text{ L}$ |
| `suv` | $1900$ | $65.0\text{ L}$ |
| `pickup` | $2300$ | $95.0\text{ L}$ |
| `van` | $2100$ | $80.0\text{ L}$ |
| Any BEV (if range/consumption missing) | Class default | $60.0\text{ kWh}$ (`EV_BATTERY_KWH`) |
| `bicycle` | $85.0$ | $1500.0\text{ kcal}$ (`BIKE_GLYCOGEN_KCAL`) |

Built-in presets for unrated heavy vehicles and bicycles (`drivewell/presets.py`):

| Preset ID | Fuel | Combined Rating | Mass ($\text{kg}$) | Tank / Capacity | Heavy Truck Rules | Dimensions (H / L / W, Axles) |
| :--- | :--- | :--- | ---: | :--- | :--- | :--- |
| `hd-pickup-diesel` | Diesel | $15.0\text{ MPG}$ ($15.68\text{ L}/100\text{ km}$) | $3600$ | $130\text{ L}$ | No | - |
| `hd-pickup-gas` | Regular | $12.0\text{ MPG}$ ($19.60\text{ L}/100\text{ km}$) | $3300$ | $130\text{ L}$ | No | - |
| `cargo-van-diesel` | Diesel | $18.0\text{ MPG}$ ($13.07\text{ L}/100\text{ km}$) | $2800$ | $95\text{ L}$ | No | - |
| `camper-van` | Diesel | $17.0\text{ MPG}$ ($13.84\text{ L}/100\text{ km}$) | $3500$ | $95\text{ L}$ | No | $2.9\text{ m}$ H |
| `rv-class-c` | Regular | $10.0\text{ MPG}$ ($23.52\text{ L}/100\text{ km}$) | $5500$ | $210\text{ L}$ | Yes | $3.4 / 8.0 / 2.5\text{ m}$, 2 axles |
| `rv-class-a` | Regular | $8.0\text{ MPG}$ ($29.40\text{ L}/100\text{ km}$) | $9000$ | $300\text{ L}$ | Yes | $3.8 / 11.0 / 2.6\text{ m}$, 2 axles |
| `box-truck` | Diesel | $8.1\text{ MPG}$ ($29.04\text{ L}/100\text{ km}$) | $9000$ | $190\text{ L}$ | Yes | $3.8 / 9.0 / 2.6\text{ m}$, 2 axles |
| `semi` | Diesel | $6.4\text{ MPG}$ ($36.75\text{ L}/100\text{ km}$) | $30000$ | $1140\text{ L}$ | Yes | $4.1 / 21.5 / 2.6\text{ m}$, 5 axles |
| `bicycle` | Carbs | $22.0\text{ kcal/km}$ ($2200\text{ kcal}/100\text{ km}$) | $85$ | $1500\text{ kcal}$ | No | Cruise $21.0\text{ km/h}$ |

---

## 3. Speed, Road Class & Traffic Consumption Model

Source modules: `drivewell/model.py`, `drivewell/traffic.py`, `drivewell/routing/base.py`.  
References: [ORNL Fact #772 (2013)](REFERENCES.md#methods), [Barth & Boriboonsomsin (2008)](REFERENCES.md#methods), [EPA Test Cycles](REFERENCES.md#methods), [Freightliner Heavy-Truck Speed Rule](REFERENCES.md#methods).

### 3.1 Effective Segment Speed

Each road segment has a `road_class` (`motorway`, `trunk`, `primary`, `secondary`, `tertiary`, `unclassified`, `residential`, `service_other`, or `unknown`). A segment is classified as a motorway (`seg.motorway = True`) when `road_class` is `motorway` or `trunk`.

For a non-ferry, motorized segment, the cruising speed $v_{\text{cruise}}$ ($\text{km/h}$) is computed by `cruise_kmh()`:

1. Start from `seg.speed_kmh` (router free-flow speed), falling back to `seg.speed_limit_kmh`, then $50.0\text{ km/h}$.
2. If `seg.speed_limit_kmh` is known: use `seg.speed_limit_kmh` directly on motorways (`motorway` or `trunk`), or $\min(v, \text{speed\_limit\_kmh})$ on other roads.
3. Apply upper caps in order: heavy-vehicle `seg.truck_speed_kmh` (if `econ.heavy`), user `--max-speed` (`cond.max_speed_kmh`), and legal towing speed limit (`towing.limit_kmh()`, if towing).

Effective average speed $u$ ($\text{km/h}$) then applies urban intersection/signal friction and traffic congestion:

$$u = \max\!\left(3.0,\; v_{\text{cruise}} \cdot f_{\text{urban}} \cdot f_{\text{traffic}}(\text{level}, \text{urban}, \text{motorway})\right)$$

where:
- $f_{\text{urban}} = 0.65$ (`URBAN_FLOW`) if `seg.urban` is true and `seg.motorway` is false, else $1.0$.
- Ferry segments (`seg.ferry = True`) use `fuel = 0.0` and speed `seg.speed_kmh or 20.0 km/h`.

### 3.2 Traffic Congestion Model

Traffic speed retention $f_{\text{traffic}}$ (`SPEED_SHARE` in `drivewell/traffic.py`) slows only segments flagged `urban = True`; rural segments always retain $1.0$:

| Traffic Level | Urban Streets (`urban=True, motorway=False`) | Urban Motorways (`urban=True, motorway=True`) | Rural Roads (`urban=False`) |
| :--- | ---: | ---: | ---: |
| `none` | $1.00$ | $1.00$ | $1.00$ |
| `light` (default without `--depart`) | $0.85$ | $0.97$ | $1.00$ |
| `moderate` | $0.60$ | $0.80$ | $1.00$ |
| `heavy` | $0.35$ | $0.55$ | $1.00$ |

When a departure time is given without an explicit `--traffic` override, `traffic.level_at(local_time)` selects the level from a built-in 24-hour local-clock schedule:

| Local Hour | 00-05 | 06 | 07-08 | 09 | 10-14 | 15 | 16-18 | 19 | 20-21 | 22-23 |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **Weekday (Mon-Fri)** | `none` | `light` | `heavy` | `moderate` | `light` | `moderate` | `heavy` | `moderate` | `light` | `none` |

| Local Hour | 00-08 | 09-10 | 11-17 | 18-20 | 21-23 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **Weekend (Sat-Sun)** | `none` | `light` | `moderate` | `light` | `none` |

When neither `--traffic` nor `--depart` is provided on a motorized routed trip, Drive Well computes the central estimate at `light` traffic and also evaluates `none` and `heavy` to produce a `[low, high]` cost range.

### 3.3 Light-Duty Speed vs. Consumption Curve

Let $v_{\text{mph}} = u / 1.609344$. In `Economy.per_100km(v_mph)` (`drivewell/model.py`), light-duty vehicles (`heavy = False`, `kind != "bicycle"`) use three speed regimes anchored at $v_{\text{city}} = 21.2\text{ mph}$ (FTP-75 city cycle mean speed), $v_{\text{blend}} = 45.0\text{ mph}$, and $v_{\text{hwy}} = 60.0\text{ mph}$:

1. **Low-Speed / Stop-and-Go Regime ($v_{\text{mph}} \le 21.2\text{ mph}$):**  
   Scaled by Barth & Boriboonsomsin's (2008) fourth-degree log-polynomial speed-emission function (clamped to $v \in [3.0, 80.0]\text{ mph}$):
   $$g(v) = \exp\!\left(7.6135 - 0.13857\,v + 0.0039151\,v^2 - 4.9451 \times 10^{-5}\,v^3 + 2.3863 \times 10^{-7}\,v^4\right)$$
   $$r_{\text{slow}}(v) = \frac{g(v)}{g(21.2)}$$
   For hybrids (`econ.hybrid = True`), the slowdown penalty is capped because electric creep and idle-stop eliminate severe low-speed idling waste:
   $$r_{\text{slow, hybrid}}(v) = \min\!\left(r_{\text{slow}}(v),\; \frac{1}{0.85}\right) \approx \min\!\left(r_{\text{slow}}(v),\; 1.1765\right)$$
   $$C(v) = C_{\text{city}} \cdot r_{\text{slow}}(v)$$

2. **Highway Regime ($v_{\text{mph}} \ge 45.0\text{ mph}$):**  
   Scaled by ORNL's 74-vehicle steady-speed fuel-economy table (`ORNL_MPG`, piecewise linear interpolation/extrapolation clamped to $v \in [30.0, 90.0]\text{ mph}$):

   | Speed ($\text{mph}$) | ORNL Mean MPG | Ratio vs. $60\text{ mph}$ Anchor (`speed_mpg_ratio`) | Consumption Multiplier ($1 / \text{ratio}$) |
   | ---: | ---: | ---: | ---: |
   | $40$ | $33.17$ | $1.1876$ | $0.8420$ |
   | $50$ | $31.86$ | $1.1407$ | $0.8766$ |
   | $60$ (anchor) | $27.93$ | $1.0000$ | $1.0000$ |
   | $70$ | $24.12$ | $0.8636$ | $1.1580$ |
   | $80$ | $20.49$ | $0.7336$ | $1.3631$ |

   $$C_{\text{high}}(v) = \frac{C_{\text{hwy}}}{\text{speed\_mpg\_ratio}(\max(v, 45.0))}$$

3. **Transition Regime ($21.2 < v_{\text{mph}} < 45.0\text{ mph}$):**  
   Linear blend between $C_{\text{city}}$ and $C_{\text{high}}(45.0)$:
   $$t = \frac{v_{\text{mph}} - 21.2}{45.0 - 21.2}, \qquad C(v) = C_{\text{city}} + t\,\left(C_{\text{high}}(45.0) - C_{\text{city}}\right)$$

### 3.4 Heavy-Truck Speed vs. Consumption Curve

For `econ.heavy = True` (Class 6/8 trucks and Class A/C motorhomes), consumption starts from $C_{\text{base}} = C_{\text{comb}}$:

- **$v_{\text{mph}} \le 21.2\text{ mph}$:** $C(v) = 1.35\,C_{\text{base}} \cdot \frac{g(v)}{g(21.2)}$ (`TRUCK_CITY_FACTOR = 1.35`).
- **$21.2 < v_{\text{mph}} < 45.0\text{ mph}$:** Linear blend from $1.35\,C_{\text{base}}$ at $21.2\text{ mph}$ to $1.00\,C_{\text{base}}$ at $45.0\text{ mph}$.
- **$v_{\text{mph}} \ge 45.0\text{ mph}$:** Every $1\text{ mph}$ above $55\text{ mph}$ subtracts $0.1\text{ MPG}$ (`TRUCK_MPG_PER_MPH = 0.1`), floored at $1.0\text{ MPG}$:
  $$\text{MPG}(v) = \max\!\left(1.0,\; \text{MPG}_{\text{base}} - 0.1\,\max(0,\; v_{\text{mph}} - 55.0)\right)$$
  $$C(v) = \frac{235.214583}{\text{MPG}(v)}$$

### 3.5 Flat-Rating Fallback Mode

When no route is provided (distance-only mode) or `--no-speed-model` is set (`speed_model = False`), Drive Well uses a single rated figure (`city`, `highway`, or `combined`) across all road segments without speed or traffic adjustment.

---

## 4. Road Load, Hills, Wind, Rain, Air Density & Regenerative Braking

Source modules: `drivewell/resistance.py`, `drivewell/weather.py`, `drivewell/trip.py`.  
References: [EPA Test Car Data (2025-2026)](REFERENCES.md#methods), [EU 2017/1151 Willans Factors](REFERENCES.md#methods), [Wood et al. NREL (2014)](REFERENCES.md#methods), [VTI Rapport 971A (2021)](REFERENCES.md#methods), [JRC (2016)](REFERENCES.md#methods).

### 4.1 Elevation Path Discretization & Smoothing

`resistance.build_path()` resamples the route geometry into $n = \max(1, \text{round}(d_{\text{total}} / 0.25))$ uniform steps of length $\Delta s \approx 0.25\text{ km}$ (`STEP_KM = 0.25`):

1. **Heading:** Compass heading $\psi_i$ ($\text{rad}$ clockwise from true north) is computed from consecutive polyline vertices $(\lambda_1, \phi_1) \to (\lambda_2, \phi_2)$:
   $$\psi_i = \operatorname{atan2}\!\left((\lambda_2 - \lambda_1)\cos\phi_1,\; \phi_2 - \phi_1\right)$$
2. **Bridges & Tunnels:** For any segment flagged `structure = True`, ground-DEM heights across the structure span (padded by 1 step on each side) are replaced by linear interpolation between the structure's entry and exit elevations so valleys beneath bridges and ridges over tunnels do not create false grades.
3. **Smoothing & Clamping:** Raw heights $h_j$ are smoothed with a centered 3-point moving average (`SMOOTH = 3`), and step grades are clamped to $\pm 12\%$ (`MAX_GRADE = 0.12`):
   $$\text{grade}_i = \operatorname{clamp}\!\left(\frac{\bar{h}_{i+1} - \bar{h}_i}{\Delta s_{\text{m}}},\; -0.12,\; +0.12\right)$$
   Total route climb and descent are $\sum \max(0, \text{grade}_i)\,\Delta s_{\text{m}}$ and $\sum \max(0, -\text{grade}_i)\,\Delta s_{\text{m}}$.

### 4.2 Coastdown Road-Load Parameters & Marginal Drivetrain Efficiency

The speed/traffic consumption baseline from `model.py` is assumed to represent level, dry, still air at $20\,^\circ\text{C}$ and sea level. Incremental tractive forces at the wheels follow the SAE J2263 / EPA coastdown polynomial:

$$F_{\text{base}}(v_{\text{mph}}) = A + B\,v_{\text{mph}} + C\,v_{\text{mph}}^2 \quad [\text{N}]$$

Light-duty median parameters are taken from EPA's 2025-2026 test-car dataset (`LOADS` in `drivewell/resistance.py`, converted from $\text{lbf}$ via $1\text{ lbf} = 4.4482216\text{ N}$):

| Class Bucket | Powertrain | Test Mass ($\text{kg}$) | $A$ ($\text{lbf}$ / $\text{N}$) | $B$ ($\text{lbf/mph}$ / $\text{N/mph}$) | $C$ ($\text{lbf/mph}^2$ / $\text{N/mph}^2$) |
| :--- | :--- | ---: | ---: | ---: | ---: |
| `car` | Fuel | $1814$ | $38.2$ / $169.92$ | $0.199$ / $0.8852$ | $0.0200$ / $0.08896$ |
| `car` | Electric | $2381$ | $36.8$ / $163.69$ | $0.213$ / $0.9475$ | $0.0173$ / $0.07695$ |
| `truck` (`suv`/`pickup`/`van`) | Fuel | $2268$ | $36.7$ / $163.25$ | $0.261$ / $1.1610$ | $0.0283$ / $0.12588$ |
| `truck` (`suv`/`pickup`/`van`) | Electric | $2722$ | $41.1$ / $182.82$ | $0.249$ / $1.1076$ | $0.0212$ / $0.09430$ |

- **Motorcycles & scooters (`two_wheeler = True`):** Six built-in presets (`scooter-50`, `scooter-125`, `motorcycle-commuter`, `motorcycle-touring`, `e-scooter`, `e-motorcycle`) use dedicated two-wheeler road-load parameters ($C_{rr} = 0.015$, $C_d A = 0.55\text{-}0.68\text{ m}^2$, mass = curb + $75\text{ kg}$ rider + payload/fuel, $50\%$ rear-wheel regen for electric two-wheelers), a steeper highway aerodynamic speed curve ($1.35\times$ car drag slope above $60\text{ mph}$), practical top-speed caps ($50\text{ km/h}$ for `scooter-50`, $55\text{ km/h}$ for `e-scooter`, $95\text{ km/h}$ for `scooter-125`), and native Valhalla `motorcycle` / `motor_scooter` routing (with highway avoidance on Valhalla and ORS for 50 cc / urban scooters).
- **Non-standard light presets** (`vehicle_class` outside `car`/`suv`/`pickup`/`van`): mass is set to `econ.weight_kg` and rolling term $A$ scales proportionally by `econ.weight_kg / mass_table`.
- **Heavy vehicles (`econ.heavy = True`):** $A = 0.0065\,m\,g$ (`HEAVY_ROLLING = 0.0065`, $g = 9.81\text{ m/s}^2$), $B = 0$, and $C = \frac{1}{2} \rho_0 C_d A_{\text{heavy}} \left(\frac{1.609344}{3.6}\right)^2$ with $\rho_0 = 1.2\text{ kg/m}^3$ and $C_d A_{\text{heavy}} = 6.0\text{ m}^2$ (`semi`), $5.0\text{ m}^2$ (`box-truck`), or $4.5\text{ m}^2$ (other heavy presets).
- **Trailers:** When towing, $m' = m + m_{\text{trailer}}$ and $A' = A \left(1 + \frac{m_{\text{trailer}}}{m}\right)$.
- **Efficiency scaling (`fit`):** For vehicles more efficient than the EPA class median, $A$, $C$, and $F_{\text{base}}$ are scaled down so aerodynamic and rolling perturbations stay proportional to the vehicle's actual flat consumption $e_{\text{flat}}$ ($\text{L/km}$ or $\text{kWh/km}$):
  $$\text{fit} = \min\!\left(1.0,\; \frac{0.95\,e_{\text{flat}}}{(F_{\text{base}} / 1000) \cdot k_{\text{MJ}}}\right)$$

Extra mechanical work at the wheels ($\text{MJ}$, where $1\text{ N}\cdot\text{km} = 10^{-3}\text{ MJ}$) converts to fuel or electricity via marginal energy intensity $k_{\text{MJ}}$ (`per_mj`):

| Powertrain / Fuel | Marginal Factor $k_{\text{MJ}}$ | Implied Marginal Efficiency / Basis |
| :--- | :--- | :--- |
| Electric (BEV / PHEV electric) | $\frac{1}{3.6 \times 0.71} \approx 0.39124\text{ kWh/MJ}$ | $71\%$ wall-plug-to-wheel |
| Gasoline (conventional) | $0.095\text{ L/MJ}$ | $\approx 33\%$ marginal Otto-cycle efficiency |
| Gasoline Hybrid (HEV / PHEV fuel) | $0.095 \times 0.78 = 0.0741\text{ L/MJ}$ | $\approx 42\%$ Atkinson-cycle marginal efficiency |
| Diesel (conventional) | $0.095 \times \frac{0.0611}{0.0756} \approx 0.07678\text{ L/MJ}$ | EU Regulation 2017/1151 Willans factor ratio |
| Diesel Hybrid | $0.07678 \times 0.78 \approx 0.05989\text{ L/MJ}$ | Diesel Willans $\times$ hybrid scale |
| LPG | $0.095 \times 1.30 = 0.1235\text{ L/MJ}$ | Volumetric energy-content ratio (`PER_LITRE`) |
| E85 | $0.095 \times 1.35 = 0.12825\text{ L/MJ}$ | Volumetric energy-content ratio (`PER_LITRE`) |
| CNG (gasoline-litre equivalent) | $0.095 \times 1.00 = 0.095\text{ L}_{\text{eq}}/\text{MJ}$ | Gasoline-equivalent basis |
| Bicycle | $\frac{1000}{4.184 \times 0.24} \approx 995.86\text{ kcal/MJ}$ | $24\%$ human gross muscular efficiency |

### 4.3 Sequential Physical Forces (Hills, Wind, Rain, Air Density)

Over each sub-step of length $\Delta d$ ($\text{km}$) along a leg, `resistance.apply()` builds four cumulative force states $F_1, F_2, F_3, F_4$ so each physical cause gets a clean incremental delta:

1. **Gravity / Road Grade ($F_1$):**
   $$F_1 = F_{\text{base}} + m\,g\,\text{grade}_i, \qquad g = 9.81\text{ m/s}^2$$
2. **Headwind / Tailwind Projection ($F_2$):**  
   Open-Meteo provides $10\text{ m}$ wind speed $w_{10}$ ($\text{m/s}$) and meteorological "from" azimuth $\alpha$ (`wind_direction_10m`), stored in `weather.Sky` as vector components $(w_E, w_N) = (w_{10}\sin\alpha,\; w_{10}\cos\alpha)$. Projecting onto road heading $\psi_i$ and scaling from $10\text{ m}$ to vehicle height ($\sim 1\text{ m}$ over open terrain) with `WIND_AT_CAR = 0.6`:
   $$w_{\text{head,mph}} = \left(w_N \cos\psi_i + w_E \sin\psi_i\right) \times 0.6 \times \frac{3.6}{1.609344}$$
   $$v_{\text{rel}} = v_{\text{mph}} + w_{\text{head,mph}}, \qquad F_{\text{drag}} = C'\,v_{\text{rel}}\,|v_{\text{rel}}|$$
   $$F_2 = F_1 + F_{\text{drag}} - C'\,v_{\text{mph}}^2$$
   Crosswind yaw drag is not modeled.
3. **Wet-Road Rolling Resistance ($F_3$):**  
   When rain rate $r$ ($\text{mm/h}$) is positive and temperature is above $0.5\,^\circ\text{C}$ (or unknown), rolling resistance increases linearly up to $+30\%$ (`WET_ROLLING = 0.30`) at $1.0\text{ mm/h}$ (`WET_FULL_MM_H = 1.0`):
   $$F_{\text{wet}} = A' \cdot 0.30 \cdot \min\!\left(\frac{r}{1.0},\; 1.0\right), \qquad F_3 = F_2 + F_{\text{wet}}$$
   At $T \le 0.5\,^\circ\text{C}$, $F_{\text{wet}} = 0$ because snow/ice rolling resistance is not modeled.
4. **Air Density from Altitude & Temperature ($F_4$):**  
   Relative to sea level at $20\,^\circ\text{C}$ ($293.15\text{ K}$), using the International Standard Atmosphere barometric pressure formula clamped to $h \in [-400, 9000]\text{ m}$:
   $$\frac{\rho(h, T)}{\rho_{\text{ref}}} = \left(1 - 2.25577 \times 10^{-5}\,h\right)^{5.2559} \cdot \frac{293.15}{273.15 + T}$$
   $$F_4 = F_3 + F_{\text{drag}}\left(\frac{\rho(h_i, T)}{\rho_{\text{ref}}} - 1\right)$$

### 4.4 Regenerative Braking by Powertrain

Let $k = k_{\text{MJ}} / 1000$ ($\text{units per N}\cdot\text{km}$). Whenever total wheel force $F \le 0$ (coasting or descending):

- **Conventional ICE (`regen = 0.0`):** The engine recovers zero downhill kinetic/potential energy and fuel burn cannot drop below zero. Effective force is clamped at $F_{\text{floor}} = F_{\text{base}} - e_{\text{flat}} / k$:
  $$U(F) = \begin{cases} F & F > 0 \\ \max(F_{\text{floor}},\; 0) & F \le 0 \end{cases}$$
- **Battery Electric (`regen = 0.65`, `F_floor = -inf`):** Recovers $65\%$ (`REGEN = 0.65`) of negative wheel force directly into the traction battery:
  $$U(F) = \begin{cases} F & F > 0 \\ 0.65\,F & F \le 0 \end{cases}$$
- **Non-Plug-In Hybrid (`regen = 0.65`, `HYBRID_BUFFER_KJ = 5400 kJ = 1.5 kWh`):**  
  Hybrids maintain four parallel state-of-charge buffers $B_j \in [0, 5400]\text{ kJ}$ (one per force stage $j \in \{1, 2, 3, 4\}$) across the entire trip:
  - When $F_j \le 0$: instantaneous fuel offset is $F_{\text{zero}} = \max(F_{\text{floor}}, 0.65\,F_j)$. Any excess regenerated energy beyond zero fuel burn, $\Delta E_{\text{excess}} = \max(0, (F_{\text{zero}} - 0.65\,F_j)\,\Delta d)$ ($\text{kJ}$), is banked into $B_j$ up to $5400\text{ kJ}$.
  - When $F_j > 0$: stored energy $u_j = \min(B_j, F_j\,\Delta d)$ is discharged from $B_j$ to reduce fuel consumption on subsequent flat or uphill steps.
  - At the end of the trip, any remaining positive buffer $B_j$ (e.g., from a final descent) is credited back against the trip's fuel consumption (clamped so total fuel cannot fall below zero) to represent state-of-charge-neutral round-trip value.

In validation against real city routes, this formulation produces $0$ to $+2.0\%$ hill energy overhead for EVs and $0$ to $+1.5\%$ for gasoline cars, slightly conservative relative to NREL's simulation bounds ($0.1\text{-}2.8\%$ EV, $0.2\text{-}4.1\%$ gasoline).

---

## 5. Ambient Temperature & Cold-Start Warm-Up

Source modules: `drivewell/temperature.py`, `drivewell/model.py`, `drivewell/trip.py`, `drivewell/weather.py`.  
References: [AAA (May 2026)](REFERENCES.md#methods), [EMEP/EEA Guidebook 2023 (COPERT)](REFERENCES.md#methods), [40 CFR 600.114-08](REFERENCES.md#methods), [US DOE Fact #1164](REFERENCES.md#methods), [Open-Meteo & ERA5](REFERENCES.md#data-sources).

### 5.1 EV & Hybrid Ambient Temperature Efficiency & Battery Capacity

Based on AAA (May 2026) dynamometer/track testing at $20\,^\circ\text{F}$ ($-6.67\,^\circ\text{C}$) and $95\,^\circ\text{F}$ ($35.0\,^\circ\text{C}$) versus $75\,^\circ\text{F}$ ($23.89\,^\circ\text{C}$) with cabin climate control set to $72\,^\circ\text{F}$ (`AAA` in `drivewell/temperature.py`):

| Powertrain | Economy Change at $20\,^\circ\text{F}$ (City / Highway) | Economy Change at $95\,^\circ\text{F}$ (City / Highway) | Consumption Multiplier at $20\,^\circ\text{F}$ (City / Highway) | Consumption Multiplier at $95\,^\circ\text{F}$ (City / Highway) |
| :--- | :---: | :---: | :---: | :---: |
| Electric (`electric`) | $-42.5\%$ / $-25.4\%$ | $-14.0\%$ / $-5.4\%$ | $1.739\times$ / $1.340\times$ | $1.163\times$ / $1.057\times$ |
| Hybrid (`hybrid`) | $-32.6\%$ / $-5.2\%$ | $-16.8\%$ / $-5.3\%$ | $1.484\times$ / $1.055\times$ | $1.202\times$ / $1.056\times$ |

For an ambient temperature $T$ clamped to $[T_{\text{cold}}, T_{\text{hot}}] = [-6.67\,^\circ\text{C}, 35.0\,^\circ\text{C}]$ around neutral $T_0 = 23.89\,^\circ\text{C}$ ($75\,^\circ\text{F}$), let the linear interpolation share be:

$$s = \begin{cases} \dfrac{T_0 - T}{T_0 - T_{\text{cold}}} & T < T_0 \\[8pt] \dfrac{T - T_0}{T_{\text{hot}} - T_0} & T \ge T_0 \end{cases}$$

The city and highway consumption multipliers are:

$$m_i(T) = 1 + s \left(\frac{1}{1 + \delta_i} - 1\right), \qquad m_{\text{comb}}(T) = 0.55\,m_{\text{city}}(T) + 0.45\,m_{\text{hwy}}(T)$$

Temperature lookups are cached to $0.1\,^\circ\text{C}$ resolution (`_at_tenth()` in `model.py`).

#### Cold-Weather Usable Battery Capacity

In the AAA $20\,^\circ\text{F}$ tests, EV range fell more than efficiency ($-39.0\%$ vs $-35.6\%$), indicating reduced usable battery discharge capacity in cold weather:

$$f_{\text{cold, min}} = \frac{1 - 0.390}{1 - 0.356} \approx 0.9472$$

$$\text{battery\_share}(T) = 1 - \left(1 - f_{\text{cold, min}}\right) \cdot \operatorname{clamp}\!\left(\frac{T_0 - T}{T_0 - T_{\text{cold}}},\; 0,\; 1\right)$$

No battery capacity reduction is applied in hot weather. For BEVs, `trip.py` evaluates `battery_share` at the distance-weighted mean route temperature and multiplies rated (and health-adjusted) pack capacity by it.

### 5.2 Cold-Start Engine Warm-Up (EMEP/EEA COPERT Method)

Applies to light-duty combustion vehicles (including hybrids and PHEVs in fuel mode; excluded for BEVs, bicycles, and heavy trucks).

Using EMEP/EEA Guidebook 2023 (COPERT) tables, for ambient temperature $T$ clamped to $[-10.0, 30.0]\,^\circ\text{C}$ (`EMEP_RANGE_C`), the cold-driving fraction $\beta$ and cold-to-warm fuel ratio $R$ are:

$$a(T) = 0.6474 - 0.00974\,T, \qquad b(T) = 0.02545 - 0.000385\,T$$

$$R(T) = \begin{cases} 1.47 - 0.009\,T & \text{gasoline and non-diesel combustion} \\ 1.34 - 0.008\,T & \text{diesel} \end{cases}$$

Because $\beta(L) \cdot L = (a - bL)L$ reaches its maximum at $L_{\max} = \frac{a}{2b} \approx 12.7\text{ km}$ (an engine only warms up once per trip), effective trip length is capped at $L_{\text{eff}} = \min(\max(L, 0),\; a / (2b))$. The warm-up fuel penalty of one cold start, expressed in equivalent kilometres of warm city driving (`warmup_km()`), is:

$$d_{\text{warm}}(L, T) = \left(a(T) - b(T)\,L_{\text{eff}}\right)\,L_{\text{eff}}\,\max\!\left(R(T) - 1,\; 0\right)$$

#### Avoiding Double-Counting with EPA Ratings & AAA Hybrid Curves

- **Hybrid start temperature:** Because AAA hybrid temperature multipliers already include cold-weather losses, hybrids evaluate `warmup_km()` at $T = 23.89\,^\circ\text{C}$ ($75\,^\circ\text{F}$) so cold ambient losses are not counted twice.
- **Removing EPA's built-in start allowance (40 CFR 600.114-08):** EPA's 5-cycle ratings already embed $0.33 / 4.1$ cold starts per city mile and $0.33 / 60$ per highway mile, weighted $76\%$ at $75\,^\circ\text{F}$ and $24\%$ at $20\,^\circ\text{F}$:
  $$d_{\text{EPA}} = 0.76\,d_{\text{warm}}(1000, 23.89\,^\circ\text{C}) + 0.24\,d_{\text{warm}}(1000, -6.67\,^\circ\text{C})$$
  $$\alpha_{\text{city}} = \frac{0.33 / 4.1}{1.609344}\,d_{\text{EPA}}, \qquad \alpha_{\text{hwy}} = \frac{0.33 / 60}{1.609344}\,d_{\text{EPA}}$$
  For each fuel-burning leg with warm city consumption $c_{\text{warm}} = \frac{C_{\text{city}}(T)}{100\,(1 + \alpha_{\text{city}})}$, the embedded allowance subtracted is:
  $$\Delta f_{\text{incl}} = d_{\text{leg}}\,c_{\text{warm}}\,\left(w_{\text{city}}\,\alpha_{\text{city}} + (1 - w_{\text{city}})\,\alpha_{\text{hwy}}\right)$$
  where $w_{\text{city}} = \operatorname{clamp}\!\left(\frac{45.0 - v_{\text{mph}}}{45.0 - 21.2}, 0, 1\right)$ when `speed_model` is on (or $1.0$, $0.0$, $0.55$ for `city`/`highway`/`combined` basis).
- **Floor rule & distribution:** Unless the user explicitly specified `--cold-starts` (`exact_starts = True`), if the trip's actual cold-start extra fuel is less than or equal to the embedded EPA allowance, no adjustment is made (long highway trips are not given a negative warm-up credit). Otherwise, $\Delta f_{\text{incl}}$ is removed and each start's extra fuel $c_{\text{warm}} \cdot d_{\text{warm}}$ is added linearly across the first $\min(d_{\text{span}}, 12.0\text{ km})$ of fuel-burning road following that start.
- **Automatic cold-start detection (`_cold_starts()`):** By default, a cold start occurs at $0\text{ km}$, at the start of the return leg on a round trip (unless a stop duration $< 4.0\text{ h}$ was entered), and after any intermediate stop lasting at least `COOL_H = 4.0 h`.

### 5.3 Cold-Weather Cycling Adjustment

For bicycles (`kind = "bicycle"`), `temperature.at_temperature()` applies a linear cold-weather overhead below $10\,^\circ\text{C}$ (representing bulkier winter clothing and thermoregulation, capped at $+15\%$):

$$m_{\text{bike}}(T) = \begin{cases} 1.0 & T \ge 10.0\,^\circ\text{C}\text{ or }T\text{ unknown} \\ 1.0 + \min\!\left(0.15,\; 0.005\,(10.0 - T)\right) & T < 10.0\,^\circ\text{C} \end{cases}$$

Note that on routed bicycle trips where `resistance.apply()` is active (default whenever hills or weather are enabled), stepwise energy is recomputed directly from wheel forces plus resting BMR with cold-air density scaling ($\rho \propto 293.15 / (273.15 + T)$), overwriting the `m_bike(T)` factor; `m_bike(T)` therefore governs distance-only bicycle trips or routed trips with both hills and weather disabled.

### 5.4 Route Weather Sampling & Interpolation (`weather.py`)

Weather is fetched by default from Open-Meteo (hourly `temperature_2m`, `wind_speed_10m`, `wind_direction_10m`, `precipitation`):

- **Spatial sampling:** Route points every $40\text{ km}$ (`SPACING_KM = 40.0`), expanding spacing if needed to stay within `MAX_POINTS = 50`; coordinates rounded to $0.01^\circ$ (~$1\text{ km}$).
- **Temporal regimes:**
  - Within $[-85, +15]$ days of today: Open-Meteo Forecast API (hourly).
  - Older than $85$ days: ERA5 Archive API (actual historical hourly records).
  - More than $15$ days ahead: 5-year ERA5 climatological mean (`TYPICAL_YEARS = 5`, skipping years within the 10-day `ARCHIVE_DELAY_DAYS` lag) for the same calendar dates and hours.
  - No departure time: today's 24-hour mean at each sampled point.
- **Interpolation:** Temperature uses bilinear interpolation in distance and time (`Weather.at`); wind and rain use the nearest sampled point and the floor hour (`Weather.sky`, falling back to the nearest available hour if missing).

---

## 6. Towing & Trailer Physics

Source modules: `drivewell/towing.py`, `drivewell/model.py`, `drivewell/resistance.py`, `drivewell/data/towing_limits.json`.  
References: [ORNL Towing Study (Thomas, Huff & West, SAE 2014)](REFERENCES.md#methods), [Towing Speed Limits](REFERENCES.md#towing-speed-limits).

### 6.1 Fuel-Consumption Multiplier

When towing a trailer of type `kind` and mass $W_{\text{trailer}}$ ($\text{kg}$) behind a vehicle of mass $W_{\text{vehicle}}$ ($\text{kg}$) at effective speed $v_{\text{mph}}$, `Trailer.factor()` multiplies segment fuel consumption by:

$$T_{\text{tow}}(W_{\text{vehicle}}, v_{\text{mph}}) = 1 + 0.5\,\frac{W_{\text{trailer}}}{W_{\text{vehicle}}} + k_a \left(\frac{v_{\text{mph}}}{55.0}\right)^2$$

The enclosed cargo drag term is calibrated to ORNL's SAE 2014 test (2009 Ford Explorer towing a $3{,}500\text{ lb}$ enclosed trailer: ~30% worse in city driving, ~50% worse at $80\text{ mph}$); the other three trailer types are scaled by typical frontal area:

| Trailer Type | Aerodynamic Drag Term $k_a$ | Typical Length ($\text{m}$) | Default Explore Lab Weight ($\text{kg}$ / $\text{lb}$) |
| :--- | ---: | ---: | ---: |
| `utility` | $0.08$ | $3.0$ | $680$ / $1500$ |
| `boat` | $0.12$ | $6.0$ | $1360$ / $3000$ |
| `enclosed` | $0.29$ | $5.0$ | $1590$ / $3500$ |
| `camper` | $0.35$ | $7.0$ | $2270$ / $5000$ |

### 6.2 Interaction with Road Grade, Rolling Resistance & Speed Limits

- **Wheel forces (`resistance.load_for`):** Trailer mass is added to total mass ($m' = m + W_{\text{trailer}}$) and rolling resistance $A$ is scaled by $(1 + W_{\text{trailer}} / m)$, so hill climbing, downhill potential energy, and wet-road rolling resistance reflect the full vehicle-plus-trailer combination.
- **Legal towing speed limits (`towing.limit_kmh`):** `drivewell/data/towing_limits.json` encodes legal motorway and rural towing speed limits across 26 jurisdictions (matched by `COUNTRY-REGION` first, then `COUNTRY`), which cap `cruise_kmh()` on each segment.
- **Scope note (vehicle load, fuel weight & roof racks):** Vehicle weight dependence (`drivewell/load.py`) always includes liquid fuel weight from tank settings (using US DOE AFDC fuel densities: gasoline $0.745\text{ kg/L}$, diesel $0.835\text{ kg/L}$, E85 $0.785\text{ kg/L}$, LPG $0.540\text{ kg/L}$, CNG $0.680\text{ kg/L-eq}$, electricity $0.0\text{ kg/kWh}$; two-pass sawtooth burn-down profile along the route relative to $92\%$ of stock tank capacity) plus either passengers $\times$ average weight (default $1 \times 75\text{ kg}$) $+$ cargo, or a mutually exclusive flat payload in addition to curb weight and fuel. Relative to the 1-driver ($75\text{ kg}$) rated baseline, net delta mass $\Delta m(x)$ scales flat-road energy via $1 + \frac{\Delta m}{m_{\text{ref}}}\left(s_{rr}(v) + s_{\text{inertia}}\cdot(1 - \text{regen})\right)$ in `model.py` and directly enters gravity and wet-road rolling resistance in `resistance.py`. Roof racks and cargo boxes are not modeled as a separate aerodynamic drag parameter (adjust via `--adjust`).

---

## 7. EV Fast-Charging Curves & Refueling / Tank Planning

Source modules: `drivewell/charging.py`, `drivewell/refuel.py`, `drivewell/trip.py`, `drivewell/volume.py`, `drivewell/data/ev_charging.json`.  
References: [Open EV Data v1.24.0 & OpenChargingCloud](REFERENCES.md#data-sources).

### 7.1 EV DC Fast-Charging Taper Curve

At any battery state of charge $\text{SoC} \in [0, 1]$, actual charging power is the minimum of the charger's rated power $P_{\text{charger}}$ and the vehicle's tapered acceptance power:

$$P(\text{SoC}) = \min\!\left(P_{\text{charger}},\; P_{\text{car,peak}} \cdot s(\text{SoC})\right)$$

The normalized taper curve $s(\text{SoC})$ (`drivewell/data/ev_charging.json`, built by `scripts/build_ev_charging.py`) is the pointwise median of **45 measured DC fast-charging curves** from OpenChargingCloud, linearly interpolated between 10% SoC breakpoints:

| SoC (%) | $0$ | $10$ | $20$ | $30$ | $40$ | $50$ | $60$ | $70$ | $80$ | $90$ | $100$ |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Power Share $s(\text{SoC})$ | $0.893$ | $0.918$ | $0.943$ | $0.967$ | $0.971$ | $0.861$ | $0.714$ | $0.574$ | $0.409$ | $0.288$ | $0.113$ |

#### Charging Time Integration (`charging.minutes`)

Plug-in time (in minutes) to charge from $E_{\text{start}}$ to $E_{\text{end}}$ ($\text{kWh}$) on a battery of effective capacity $E_{\text{batt}}$ is integrated using a 40-panel midpoint Riemann sum ($\Delta E = (E_{\text{end}} - E_{\text{start}}) / 40$):

$$t_{\text{plug}} = 60 \sum_{i=0}^{39} \frac{\Delta E}{\min\!\left(P_{\text{charger}},\; P_{\text{car,peak}} \cdot s\!\left(\frac{E_{\text{start}} + (i + 0.5)\,\Delta E}{E_{\text{batt}}}\right)\right)} \quad [\text{min}]$$

Total stop duration added to elapsed trip time is $t_{\text{stop}} = t_{\text{plug}} + 5.0\text{ min}$ (`STOP_MINUTES = 5.0`, covering exiting, plugging in, and payment).

Key charging constants and defaults:

| Parameter | Value | Meaning |
| :--- | :--- | :--- |
| `FAST_KW` | $50.0\text{ kW}$ | Threshold for classifying a charger as fast |
| `TYPICAL_FAST_KW` | $150.0\text{ kW}$ | Assumed charger power when an unknown/virtual fast charger is used |
| `SLOW_KW` | $11.0\text{ kW}$ | Assumed power for an AC/slow charger with unspecified rating |
| `typical_kw()` | $150.0\text{ kW}$ | Median peak DC power of 2020+ EVs in `ev_charging.json`, used when the vehicle's peak power is unknown |
| `DEFAULT_LIMIT` | $0.80$ ($80\%$) | Preferred upper SoC ceiling at suggested fast-charging stops (power drops sharply above $80\%$) |
| `STOP_MINUTES` | $5.0\text{ min}$ | Fixed overhead per charging stop |

Vehicle peak DC power lookup (`charging.peak_kw`) matches make/model in `ev_charging.json` (72 makes) and ranks candidates by trim word overlap, pack size proximity (accounting for ~13% EPA wall-to-battery rating gap via `battery_kwh * 0.87`), and model year proximity. Cold-battery fast-charging slowdown is not modeled (trips below $5\,^\circ\text{C}$ emit an advisory note).

### 7.2 Cumulative Energy Profile & Tank / Charge Stop Planning

`refuel.Profile` builds a piecewise-linear cumulative energy profile $F(x)$ from `Run.legs`. Because EVs can recover net energy on long descents (making $F(x)$ locally non-monotonic), `Profile` distinguishes two quantities between distances $a$ and $b$:

- **Net consumption:** $\text{between}(a, b) = F(b) - F(a)$ (updates tank/battery level upon arrival, capped at `tank`).
- **Peak required energy:** $\text{need}(a, b) = \max_{x \in [a, b]} F(x) - F(a)$ (determines whether the vehicle can reach $b$ without dipping below `reserve` at an intermediate summit).

Defaults: starting level = full tank/battery ($100\%$); reserve = $1/8$ ($12.5\%$) of tank/battery (`trip.py`). For EVs, effective usable capacity is:

$$E_{\text{eff}} = E_{\text{rated}} \times h_{\text{batt}} \times \text{battery\_share}\!\left(\bar{T}_{\text{route}}\right)$$

#### Cheapest-First Greedy Stop Selection (`refuel.suggest`)

Given candidate stations along the route, target fill ceiling $T_{\text{top}} = \min(\text{fill\_to}, \text{tank})$, and reserve $R$:

1. **First stop (from departure $x = \text{begin}$):** If $\text{need}(x, x_{\text{end}}) \le \text{level} - R$, no stop is needed. Otherwise, find all stations reachable within $\text{level} - R$ and drive to the cheapest one (breaking ties by farthest distance to minimize total stops).
2. **At current station $i$ with unit price $p_i$ and usable capacity $U = \max(T_{\text{top}}, \text{level}) - R$:**
   - Find all forward stations reachable within $U$.
   - Let $c$ be the **first** reachable station strictly cheaper than $p_i$ ($p_c < p_i$).
   - **Case A (cheaper station $c$ exists):** Buy only enough to reach $c$ with reserve $R$: $\text{target} = \text{need}(x_i, x_c) + R$, next stop $= c$.
   - **Case B (no cheaper station and destination reachable within $U$):** Buy only enough to finish with reserve $R$: $\text{target} = \text{need}(x_i, x_{\text{end}}) + R$, next stop $=$ destination.
   - **Case C (no cheaper station and destination beyond $U$):** Fill to $T_{\text{top}}$ and drive to the cheapest reachable station (farthest on ties).
   - A purchase is recorded if $\text{buy} \ge 1.0$ (`min_buy`) or if buying is strictly required to preserve reserve $R$.
3. **Virtual station fallback:** When OSM station lookup is disabled, unavailable, or returns no stations, `virtual_candidates()` places synthetic candidates every $25.0\text{ km}$.
4. **EV multi-tier charger selection (`trip.py:gap`):** Suggests stops by trying station pools and SoC limits in priority order until a warning-free plan is found (`refuel.best_plan`):
   - Pools (for non-Tesla EVs): (1) fast chargers open to all makes, (2) all fast chargers including Tesla Superchargers, (3) fast plus unknown-speed chargers (still excluding explicitly slow-only chargers with `kw == 0`). When `--min-charger-kw` is set, pools meeting that threshold are tried before slower fallbacks.
   - Limits per pool: $80\%$ SoC (`DEFAULT_LIMIT`) first, then $100\%$ SoC if $80\%$ cannot span a charger gap.

---

## 8. Greenhouse Gas Emissions Model

Source modules: `drivewell/emissions.py`, `drivewell/trip.py`, `scripts/build_grid_co2.py`, `drivewell/data/grid_co2.json`.  
References: [DESNZ 2026](REFERENCES.md#data-sources), [EPA CO2 per Gallon](REFERENCES.md#data-sources), [OWID / Ember Grid Carbon Intensity](REFERENCES.md#data-sources), [EPA eGRID2023](REFERENCES.md#data-sources), [ECF (2011)](REFERENCES.md#data-sources), [Poore & Nemecek (2018)](REFERENCES.md#data-sources), [Brand et al. (2021)](REFERENCES.md#data-sources).

### 8.1 Accounting Scopes

Drive Well reports two distinct emissions metrics for every trip:

- **Exhaust $\text{CO}_2$ (`exhaust_kg`):** Direct tailpipe combustion $\text{CO}_2$ leaving the vehicle ($0$ for BEVs and bicycles).
- **Total $\text{CO}_2\text{e}$ (`total_kg`):** Well-to-wheel (WTW) greenhouse gases including direct combustion ($\text{CO}_2, \text{CH}_4, \text{N}_2\text{O}$) plus upstream fuel extraction/refining/transport (well-to-tank) or life-cycle electricity generation plus grid transmission losses, plus user-supplied ferry emissions. Vehicle and battery manufacturing are excluded.

### 8.2 Fuel Emission Factors (`FUELS` in `drivewell/emissions.py`)

Derived on a unified methodology from UK DESNZ 2026 conversion factors (exhaust factors agree within $0.4\%$ for gasoline and $2.5\%$ for diesel with US EPA's $8{,}887$ and $10{,}180\text{ g CO}_2/\text{gal}$):

| Fuel Key | Exhaust $\text{CO}_2$ ($\text{kg/unit}$) | Total WTW $\text{CO}_2\text{e}$ ($\text{kg/unit}$) | Unit & Basis |
| :--- | ---: | ---: | :--- |
| `gasoline` (`PETROL`) | $2.33955$ | $2.96036$ ($2.35372 + 0.60664$) | per $\text{L}$ plain petrol (ethanol blends use plain petrol factor because EPA ratings are per plain-gasoline litre) |
| `diesel` | $2.62818$ | $3.28564$ ($2.66155 + 0.62409$) | per $\text{L}$ mineral diesel |
| `hvo` | $2.43000$ | $0.59997$ ($0.03558 + 0.56439$) | per $\text{L}$ paraffinic/renewable diesel (biogenic $\text{CO}_2$ counted in exhaust, excluded from WTW total) |
| `lpg` | $1.55491$ | $1.74264$ ($1.55713 + 0.18551$) | per $\text{L}$ LPG |
| `cng` | $1.86339$ | $2.25525$ | per gasoline-equivalent $\text{L}$ via $E_{\text{petrol}} = \frac{2.33955}{0.25309} = 9.243945\text{ kWh/L}$ multiplied by $0.20158$ (exhaust) and $0.20199 + 0.04198$ (WTW) $\text{kg/kWh}$ |
| `e100` (`ETHANOL`) | $1.52000$ | $0.62417$ ($0.00901 + 0.61516$) | per $\text{L}$ pure ethanol (biogenic convention) |
| `e85` | $1.72489$ | $1.20822$ | per $\text{L}$, $75\%$ ethanol + $25\%$ petrol (`E85_ETHANOL = 0.75`) |
| `carbs` | $0.00000$ | $0.00073$ | per $\text{kcal}$ extra cyclist food intake ($\approx 16\text{ g CO}_2\text{e/km}$ at $22\text{ kcal/km}$) |

### 8.3 Electricity Grid Carbon Intensity & T&D Losses

`drivewell/data/grid_co2.json` stores life-cycle generation intensity $g_{\text{gen}}$ ($\text{g CO}_2\text{e/kWh}$ generated):

- **212 countries:** Latest available (2022-2025) life-cycle electricity carbon intensity from Our World in Data / Ember.
- **52 US jurisdictions (50 states + DC + PR):** EPA eGRID2023 total output emission rates ($\text{lb/MWh} \times 0.45359237 \to \text{g/kWh}$), using grid subregion rates where EPA recommends them (`CT/MA/ME/NH/RI/VT` $\to$ `NEWE` New England; `CA` $\to$ `CAMX` California; `FL` $\to$ `FRCC` Florida; `DC` $\to$ `RFCE` Mid-Atlantic) and state output rates elsewhere. Because eGRID measures power-plant emissions only, the 2023 US national lifecycle-minus-eGRID gap (`us_upstream = 43.2 g CO2e/kWh`) is added to every US jurisdiction.
- **13 Canadian provinces & territories (`ca_provinces`):** Environment and Climate Change Canada (ECCC) National Inventory Report / Canada Energy Regulator 2024 provincial/territorial consumption intensities ($\text{g CO}_2\text{e/kWh}$ delivered, ranging from $1.7$ in Quebec and $2.0$ in Manitoba to $510$ in Alberta, $581$ in Nova Scotia, $700$ in Saskatchewan, and $800$ in Nunavut). Because ECCC consumption intensities already reflect delivered electricity, no additional T&D loss divisor is applied.
- **World fallback:** $458.3\text{ g CO}_2\text{e/kWh}$ generated (2025 global average) when a country is absent from the table.
- **Transmission & distribution (T&D) losses (`emissions.grid`):** Delivered intensity at the charger scales generated intensity by:
  $$g_{\text{delivered}} = \frac{g_{\text{gen}}}{1 - \ell_{\text{T\&D}}}$$
  with $\ell_{\text{US}} = 0.042$ ($4.2\%$, EPA eGRID), $\ell_{\text{GB}} = \frac{0.01299}{0.13096 + 0.01299} \approx 0.09024$ ($9.02\%$, DESNZ), and $\ell_{\text{other}} = 0.07$ ($7.0\%$, assumption).
- **Overrides & Ferry Emissions:** User `--grid-co2` overrides (matched by `CC-REGION`, then `CC`, then global `""`) specify delivered $\text{g CO}_2\text{e/kWh}$ directly (no T&D scaling added). Ferry emissions add $N_{\text{crossings}} \times \text{ferry\_co2\_kg}$ to `total_kg`.

### 8.4 Per-Passenger $\text{CO}_2\text{e}$, Air Pollutants, Non-Exhaust PM & Lifecycle Manufacturing

Beyond operational well-to-wheel $\text{CO}_2\text{e}$, `drivewell/emissions.py` and `trip._emissions()` report four complementary impact layers (keeping operational `exhaust_kg` and `total_kg` unchanged):

1. **Per-passenger $\text{CO}_2\text{e}$:** Divides `total_kg` by occupant count (`passengers`, default `1`; bicycles always `1`) and reports `per_passenger_kg`, formatted mass, and `g/passenger-km` (or `g/passenger-mi`), as well as per-person totals on commuting schedules.
2. **Non-exhaust particulate matter (`non_exhaust_pm`, EMEP/EEA Guidebook 2023 Ch. 1.A.3.b.vi-vii):** Estimates tyre, brake, and road-surface wear $\text{PM}_{2.5}$ and $\text{PM}_{10}$ in grams per leg from passenger-car baselines at $1{,}550\text{ kg}$ (tyre $4.5 / 6.4$, brake $2.9 / 7.5$, road $4.05 / 7.5\text{ mg/km}$) or L-category two-wheeler baselines at $220\text{ kg}$ (tyre $1.9 / 2.8$, brake $1.4 / 3.7$, road $1.6 / 3.0\text{ mg/km}$), scaled by total loaded mass (curb + driver + fuel + passengers/cargo + trailer, sub-linear above $3{,}500\text{ kg}$ for heavy trucks), road class (urban / rural / motorway), urban traffic congestion, and regenerative braking ($75\%$ friction-brake reduction for BEV cars, $60\%$ for HEVs/PHEVs, $50\%$ for electric scooters/motorcycles; minimal baseline for bicycles).
3. **Tailpipe air pollutants (`tailpipe_pollutants`, EMEP/EEA COPERT 2023):** Estimates $\text{NO}_x$, exhaust $\text{PM}_{2.5}$, $\text{CO}$, and $\text{NMVOC}$ in grams by fuel family (`gasoline`, `diesel`, `hvo`, `e85`/`e100`, `lpg`, `cng`, heavy-duty, and L-category mopeds/motorcycles), model-year emission standard era (`2018+` Euro 6d / Tier 3, `2011-2017` Euro 5-6b / Tier 2, `2001-2010` Euro 3-4, `<=2000` pre-Euro 3), fuel-burn effort ratio, urban/motorway driving, and cold-start catalyst light-off over-emissions scaled by ambient temperature. Zero for BEVs, electric scooters/motorcycles, bicycles, and battery-only PHEV legs.
4. **Amortized manufacturing $\text{CO}_2\text{e}$ (`manufacturing_co2`, ICCT 2021 / ECF 2011):** Amortizes vehicle glider assembly + end-of-life ($6{,}500\text{ kg}$ car up to $35{,}000\text{ kg}$ semi; $650\text{-}1{,}500\text{ kg}$ scooters/motorcycles; $100\text{ kg}$ bicycle) plus traction battery manufacturing ($85\text{ kg CO}_2\text{e/kWh}$) over typical vehicle lifetime ($240{,}000\text{ km}$ passenger cars, $600{,}000\text{-}800{,}000\text{ km}$ heavy trucks, $40{,}000\text{-}120{,}000\text{ km}$ scooters/motorcycles, $15{,}000\text{ km}$ bicycle). Reported separately under `emissions.manufacturing` and combined with operational WTW `total_kg` into `emissions.lifecycle_kg`.

---

## 9. Pricing, Fuel Grade Matching, Road Charges & Currency Conversion

Source modules: `drivewell/fuels.py`, `drivewell/prices.py`, `drivewell/world_prices.py`, `drivewell/fx.py`, `drivewell/trip.py`.  
References: [EIA API v2](REFERENCES.md#data-sources), [EC Weekly Oil Bulletin](REFERENCES.md#data-sources), [UK DESNZ](REFERENCES.md#data-sources), [Statistics Canada](REFERENCES.md#data-sources), [FuelWatch WA](REFERENCES.md#data-sources), [Eurostat](REFERENCES.md#data-sources), [Frankfurter FX](REFERENCES.md#data-sources), [FTC 16 CFR 306](REFERENCES.md#methods), [Chevron Motor Gasolines](REFERENCES.md#methods).

### 9.1 Octane Equivalence & Fuel Grade Selection

North America posts Anti-Knock Index ($\text{AKI} = (\text{RON} + \text{MON}) / 2$), whereas most of the world posts Research Octane Number ($\text{RON}$). `fuels.aki_to_ron()` converts using the standard $4.5$-point gap:

$$\text{RON} = \text{AKI} + 4.5$$

Vehicle fuel requirements (`REQUIREMENTS` in `drivewell/fuels.py`) specify minimum acceptable RON:
- `regular`: $\ge 89\text{ RON}$ (covers Japan's 89+ RON base grade as well as US 87 AKI $\approx 91.5\text{ RON}$).
- `midgrade`: $\ge 93\text{ RON}$ (89 AKI).
- `premium`: $\ge 95\text{ RON}$ (91 AKI).

`fuels.pick()` selects a user-named grade if provided, otherwise the **lowest-octane grade** sold in that country meeting the requirement (or the highest-octane grade available with a warning if none meets it). If the chosen grade has no automatic price feed, `world_prices._match()` falls back to the next higher-octane priced grade (or the highest priced grade if none is higher) and appends an explanatory remark.

### 9.2 Price Source Hierarchy

| Jurisdiction | Liquid Fuel Source | Household Electricity Source | Cache TTL / Notes |
| :--- | :--- | :--- | :--- |
| **US** | EIA API v2 weekly retail (`S{STATE}` for 9 states: CA, CO, FL, MA, MN, NY, OH, TX, WA $\to$ PADD/sub-PADD `R1X`-`R50` $\to$ `R10` $\to$ `NUS`) | EIA API v2 monthly residential (`RES`, state $\to$ `US`) | Fuel: 1 day; Electricity: 7 days |
| **EU-27** | EC Weekly Oil Bulletin (prices with taxes: Euro-Super 95, diesel, LPG; EUR/L) | Eurostat `nrg_pc_204` (`KWH2500-4999`, `I_TAX`, EUR/kWh) | Fuel: 1 day; Electricity: 7 days |
| **Great Britain (GB)** | UK DESNZ weekly pump average CSV (`ULSP` E10, `ULSD` diesel; GBP/L) | Built-in Ofgem price cap table (`default_prices.json`) | Fuel: 1 day; Electricity: dated table |
| **Canada (CA)** | Statistics Canada Table 18-10-0001-01 (city averages grouped by province, self-service preferred; CAD/L) | Built-in Hydro-Quebec 2025 provincial table (`default_prices.json`) | Fuel: 1 day; Electricity: dated table |
| **Western Australia (AU-WA)** | FuelWatch RSS live daily median across stations (AUD/L) | Built-in Finder state table (`default_prices.json`) | Fuel: 12 hours; Electricity: dated table |
| **Other AU states & NZ** | Built-in dated tables (AIP weekly for AU; ANZ/MBIE for NZ; AU 95/98 estimated from FuelWatch gaps) | Built-in dated tables (Finder for AU; MBIE/Calculate for NZ) | Built-in AU AIP fuel table disabled when `DRIVEWELL_PUBLIC=1` |
| **Other European states** (NO, CH, IS, LI, TR, RS, UA, etc.) | User-entered (`--price` / `--price-for`) | Eurostat `nrg_pc_204` where published | Electricity: 7 days |
| **Bicycles (worldwide)** | Built-in default `$0.45 USD / 100 kcal` (`CARB_USD_PER_100KCAL`) | - | Overridable with `--price` |

Stale-price advisories trigger when a price date exceeds `OLD_PRICE_DAYS = 60` days (fuels) or `OLD_POWER_DAYS = 180` days (electricity and public charging).

### 9.3 Public Fast-Charging Premium & Road User Charges

- **EV public charging premium (`trip.py`):** Base trip electricity cost is priced at regional residential rates. For every on-route charging stop $j$ buying $E_j$ ($\text{kWh}$) at public price $p_{\text{pub},j}$ (user override or built-in `charging_prices.json` covering 33 countries, else home price), the incremental premium is:
  $$\Delta C_{\text{charging}} = \sum_j E_j \left(p_{\text{pub},j} - \bar{p}_{\text{home}}\right)$$
  where $\bar{p}_{\text{home}}$ is the trip's energy-weighted average residential electricity price. Total trip energy cost is $C_{\text{base}} + \Delta C_{\text{charging}}$.
- **Per-km road user charges (`world_prices.road_charge`, `trip.py:_road_charges`):** Currently models New Zealand Road User Charges (`NZ`, rates effective August 2026) on non-ferry road distance $d_{\text{road}}$ for non-heavy vehicles:
  - Light BEV and diesel: $\text{NZ\$}76$ per $1{,}000\text{ km}$.
  - Petrol plug-in hybrid: $\text{NZ\$}38$ per $1{,}000\text{ km}$.

### 9.4 Currency Conversion (`drivewell/fx.py`)

Frankfurter provides USD-based reference rates cached daily:
- If both source currency $A$ and target currency $B$ are among the 30 ECB reference currencies (`ECB`), Drive Well uses `v1/latest` (ECB official rates).
- Otherwise, both sides are converted from `v2/rates` (Frankfurter's global central-bank average) so cross-rates remain internally consistent:
  $$\text{amount}_B = \text{amount}_A \cdot \frac{\text{rate}_{\text{USD} \to B}}{\text{rate}_{\text{USD} \to A}}$$

---

## 10. Cycling Physics, Aerodynamics & Physiology

Drive Well models cycling in two places:
1. **The Route Trip Planner** (`preset=bicycle` in `drivewell/model.py`, `drivewell/resistance.py`, `drivewell/trip.py`, `drivewell/temperature.py`), which evaluates real GPS/OSM road routes segment by segment.
2. **The Cycling Energy, Aerodynamics & Physiology Lab** (`_lab_cycling()` in `drivewell/explore.py`), which implements the full Martin et al. (1998) aerodynamic power balance, altitude physiology, heart-rate/power zones, substrate oxidation, glycogen/bonk simulation, heat index, gearing check, and WHO HEAT health/climate comparison.

References: [Martin et al. (1998)](REFERENCES.md#methods), [Heil (2001)](REFERENCES.md#methods), [Crouch et al. (2017)](REFERENCES.md#methods), [Bassett et al. (1999)](REFERENCES.md#methods), [ACSM Cycling Equation](REFERENCES.md#methods), [Coyle et al. (1991)](REFERENCES.md#methods), [Hawley & Noakes (1992)](REFERENCES.md#methods), [Karvonen et al. (1957)](REFERENCES.md#methods), [Swain & Leutholtz (1997)](REFERENCES.md#methods), [Weir (1949)](REFERENCES.md#methods), [Peronnet & Massicotte (1991)](REFERENCES.md#methods), [Brooks & Mercier (1994)](REFERENCES.md#methods), [Romijn et al. (1993)](REFERENCES.md#methods), [Allen & Coggan (2010)](REFERENCES.md#methods), [Jeukendrup (2014)](REFERENCES.md#methods), [Sawka et al. (2007)](REFERENCES.md#methods), [Baker (2017)](REFERENCES.md#methods), [Kelly et al. (2014)](REFERENCES.md#methods).

### 10.1 Route Trip Planner Bicycle Model (`model.py`, `resistance.py`, `trip.py`)

When planning a routed trip with the `bicycle` preset (default combined rider + bike mass $85.0\text{ kg}$, glycogen capacity $1500.0\text{ kcal}$):

- **Flat baseline speed (`model.py`):** $v_{\text{cruise}} = \min(21.0\text{ km/h},\; v_{\max})$; urban streets scale by `BIKE_URBAN_FLOW = 0.85` with a $5.0\text{ km/h}$ floor. Bicycles ignore car traffic congestion and road tolls (ferry fares still apply).
- **Road-load constants (`resistance.py`):** $C_{rr} = 0.005$ (`BIKE_ROLLING`), $C_d A = 0.40\text{ m}^2$ (`BIKE_DRAG_AREA`), gross muscular efficiency $\eta_{\text{human}} = 0.24$ (`BIKE_EFFICIENCY` $\Rightarrow k_{\text{MJ}} = \frac{1000}{4.184 \times 0.24} \approx 995.86\text{ kcal/MJ}$), resting basal metabolic rate $\text{BMR} = 1.2\text{ kcal/min}$ (`BIKE_BMR_KCAL_PER_MIN`, ~1 MET / $72\text{ kcal/h}$), zero downhill regeneration.
- **Grade-dependent speed solver (`_bike_step_kmh`):**
  - **Climbs ($\text{grade} > 0.5\%$):** Solves the steady-state power balance at sustainable touring climbing power $P_{\text{climb}} = 150.0\text{ W}$ (`BIKE_CLIMB_WATTS`) via 4 Newton-Raphson iterations:
    $$\left(m g (C_{rr} + \text{grade}) + \frac{1}{2}\rho C_d A\,v^2\right) v = 150.0\text{ W}$$
    clamped to $[5.0\text{ km/h},\; v_{\text{base}}]$.
  - **Descents ($\text{grade} < -2\%$):** Speed increases as $v_{\text{step}} = \min\!\left(32.0\text{ km/h},\; v_{\text{base}}\,(1 + \min(0.4,\; (-\text{grade} - 0.02)\times 5))\right)$.
- **Stepwise energy (`resistance.apply`):** Pedaling work is evaluated directly at the actual step speed $v_{\text{step}}$ and floored at $0$ on coasting descents, with resting BMR added separately:
  $$E_{\text{step}} = \max(0,\; F_{\text{step}}) \cdot \frac{k_{\text{MJ}}}{1000}\,\Delta d + 1.2 \cdot 60\,\frac{\Delta d}{v_{\text{step}}} \quad [\text{kcal}]$$
  Hills, wind, wet roads, and air density deltas are accumulated sequentially across steps, and leg travel times are recomputed from actual climbing/descending step speeds.
- **Trip Summary (`_bike_summary` in `trip.py`):** Computes Zone 2 touring carbohydrate share (RER $0.85 \Rightarrow 50.5\%$ of kcal at $4.03\text{ kcal/g}$), snack equivalents (banana $105\text{ kcal}$, gel $100\text{ kcal}$, croissant $270\text{ kcal}$, burrito $650\text{ kcal}$), climbing VAM (when total climb $> 100\text{ m}$), sweat rate (without humidity scaling since Open-Meteo route weather does not fetch relative humidity, using $p_{\text{heat}} = p_{\text{met}}(1 - 0.24)$ and defaulting mean route temperature to $20.0\,^\circ\text{C}$) and sodium loss ($800\text{ mg/L}$), Jeukendrup gut-mix guidance, bonk risk (`plan.needed` or `total_kcal > 0.875 * glycogen_tank`), and $\text{CO}_2\text{e}$ saved versus an $8.0\text{ L}/100\text{ km}$ gasoline car.

### 10.2 Cycling Lab: Martin et al. (1998) Power Balance & Speed Solver

In `drivewell/explore.py` (`_martin_power_terms` and `_solve_cycling_speed`), required pedaling power $P_{\text{total}}$ ($\text{W}$) at road speed $v$ ($\text{m/s}$), slope angle $\theta = \arctan(\text{grade})$, headwind $v_{\text{wind}}$ ($\text{m/s}$, positive = headwind), total mass $m = m_{\text{rider}} + m_{\text{bike}}$ ($\text{kg}$), and air density $\rho$ ($\text{kg/m}^3$) is:

$$P_{\text{at}} = \frac{1}{2}\,\rho\,(C_d A + F_w)\,(v + v_{\text{wind}})\,\left|v + v_{\text{wind}}\right|\,v$$

$$P_{\text{rr}} = C_{rr}\,m\,g\,\cos\theta\,v$$

$$P_{\text{pe}} = m\,g\,\sin\theta\,v$$

$$P_{\text{wb}} = v\,(91.0 + 8.7\,v)\times 10^{-3}$$

$$P_{\text{total}} = \frac{P_{\text{at}} + P_{\text{rr}} + P_{\text{pe}} + P_{\text{wb}}}{\eta_{\text{chain}}}$$

| Constant | Symbol | Value | Reference |
| :--- | :---: | :--- | :--- |
| Standard gravity | $g$ | $9.80665\text{ m/s}^2$ | Standard |
| Wheel rotational aero drag factor | $F_w$ | $0.0044\text{ m}^2$ | Martin et al. (1998) |
| Chain drivetrain efficiency | $\eta_{\text{chain}}$ | $0.976$ ($97.6\%$) | Martin et al. (1998) |
| Sea-level reference air density ($15\,^\circ\text{C}$) | $\rho_0$ | $1.225\text{ kg/m}^3$ | ISA |

Given a target pedaling power $P$, `_solve_cycling_speed()` solves $P_{\text{total}}(v) = P$ for $v > 0$ using 60 iterations of deterministic bisection (explicitly bracketing around $v = -v_{\text{wind}}$ under tailwinds where $(v + v_{\text{wind}})|v + v_{\text{wind}}|$ changes sign).

### 10.3 Composite Aerodynamic Drag Area ($C_d A$), Rolling Resistance ($C_{rr}$) & Air Density

Rider frontal area scales allometrically with rider body mass relative to a $75\text{ kg}$ reference rider (Heil 2001, exponent $0.425$), combined additively with bike frame, clothing, and helmet $C_d A$ contributions (Crouch et al. 2017), floored at $0.18\text{ m}^2$:

$$C_d A = \max\!\left(0.18,\; C_d A_{\text{pos}} \left(\frac{m_{\text{rider}}}{75.0}\right)^{0.425} + C_d A_{\text{bike}} + \Delta C_d A_{\text{clothing}} + \Delta C_d A_{\text{helmet}}\right)$$

| Component | Option | $C_d A$ Contribution ($\text{m}^2$) | Rolling Resistance $C_{rr}$ |
| :--- | :--- | ---: | ---: |
| **Riding Position** (scaled by $(m_{\text{rider}}/75)^{0.425}$) | `aero_bars` | $0.175$ | - |
| | `drops` | $0.235$ | - |
| | `hoods` (default) | $0.285$ | - |
| | `upright` | $0.365$ | - |
| **Bike Type** | `aero` | $0.065$ | $0.0038$ |
| | `road` (default) | $0.085$ | $0.0045$ |
| | `gravel` | $0.115$ | $0.0065$ |
| | `touring` | $0.165$ | $0.0075$ |
| **Clothing** | `skinsuit` | $0.000$ | - |
| | `fitted_kit` (default) | $+0.018$ | - |
| | `casual` | $+0.065$ | - |
| | `jacket` | $+0.095$ | - |
| **Helmet** | `tt_helmet` | $-0.012$ | - |
| | `aero_road` | $-0.005$ | - |
| | `standard` (default) | $0.000$ | - |
| | `commuter` | $+0.010$ | - |

Local air density at altitude $h$ ($\text{m}$) and temperature $T$ ($^\circ\text{C}$, ISA $15\,^\circ\text{C} = 288.15\text{ K}$ reference) is:

$$\rho(h, T) = 1.225 \cdot \exp\!\left(-\frac{h}{8500.0}\right) \cdot \frac{288.15}{273.15 + T}$$

### 10.4 Route Geometry, VAM, Aero Crossover Speed, Marginal Gains & Gearing

- **Climb/Flat split:** A ride of distance $D$ ($\text{m}$) with elevation gain $H$ ($\text{m}$) assigns climbing distance $d_{\text{climb}} = \min(D,\; H / 0.05)$ (nominal $5\%$ grade, steepening to $\sin\theta = \min(0.95, H / d_{\text{climb}})$ if $H / D > 0.05$) and flat distance $d_{\text{flat}} = \max(0, D - d_{\text{climb}})$.
- **VAM (Velocita Ascensionale Media):** When $H > 0$, $\text{VAM} = H / t_{\text{climb,h}}$ ($\text{m/h}$), classified as: `<450` Easy touring, `450-699` Recreational, `700-999` Strong club, `1000-1349` Racing, `>=1350` Pro-level.
- **Aerodynamic crossover speed:** The calm, flat speed where aerodynamic drag power equals tire rolling resistance power:
  $$v_{\text{cross}} = \sqrt{\frac{C_{rr}\,m\,g}{\frac{1}{2}\,\rho\,(C_d A + F_w)}} \quad [\text{m/s}]$$
- **Marginal gains:** Four isolated counterfactuals re-solve total ride time and reference watts at constant rider power:
  1. **Bike weight:** $-1.0\text{ kg}$ total mass (time saved + climbing watts saved).
  2. **Clothing upgrade:** `jacket`/`casual` $\to$ `fitted_kit`, `fitted_kit` $\to$ `skinsuit` (time saved + flat watts saved).
  3. **Position upgrade:** `upright`/`hoods` $\to$ `drops`, `drops` $\to$ `aero_bars` (time saved + flat watts saved).
  4. **Faster tires:** $C_{rr}' = \max(0.0022,\; C_{rr} - 0.0015)$ (time saved + flat watts saved).
- **Steepest-ramp gearing & cadence check:** Solves speed $v_{\text{steep}}$ at `max_grade_pct` (default $8.0\%$, range $2\text{-}20\%$). Using a $700 \times 28\text{c}$ wheel circumference $L_w = 2.105\text{ m}$ (`_CYCLING_WHEEL_CIRC_M`):
  $$\text{RPM}_{\text{wheel}} = \frac{v_{\text{steep}}}{2.105} \times 60, \qquad r_{75} = \frac{\text{RPM}_{\text{wheel}}}{75}, \qquad r_{85} = \frac{\text{RPM}_{\text{wheel}}}{85}, \qquad \text{cadence}_{34\times 28} = \frac{\text{RPM}_{\text{wheel}}}{34/28}$$
  Selects the highest gear combo from `34x28` ($1.214$), `34x32` ($1.063$), `34x34` ($1.000$), `30x34` ($0.882$), `28x36` ($0.778$) whose ratio satisfies $r_{\text{gear}} \le r_{75}$ (defaulting to `28x36` on extreme ramps).

### 10.5 Altitude Physiology, ACSM Power, HR Zones & Indirect Calorimetry

#### Altitude $\dot{V}\text{O}_{2\max}$ Retention (Bassett et al. 1999)

For non-acclimatized cyclists at altitude $x = h / 1000$ ($\text{km}$, $h \in [0, 4000]\text{ m}$):

$$f_{\text{alt}}(x) = \operatorname{clamp}\!\left(0.00178\,x^3 - 0.0143\,x^2 - 0.0407\,x + 1.0,\; 0.55,\; 1.0\right)$$

$$\dot{V}\text{O}_{2\max,\text{eff}} = \dot{V}\text{O}_{2\max} \cdot f_{\text{alt}}(x)$$

#### ACSM Leg-Cycling Metabolic Equation, MAP & FTP

The ACSM steady-state leg-cycling oxygen uptake equation links mechanical power $P$ ($\text{W}$) and rider mass $m_{\text{rider}}$ ($\text{kg}$) to relative oxygen consumption ($\text{mL}\,\text{O}_2/\text{kg}/\text{min}$), where $3.5$ is resting uptake ($1\text{ MET}$) and $7.0$ is resting plus unloaded pedaling:

$$\dot{V}\text{O}_2(P) = \frac{10.8\,P}{m_{\text{rider}}} + 7.0$$

Inverting at $\dot{V}\text{O}_{2\max,\text{eff}}$ gives Maximal Aerobic Power (MAP) and Functional Threshold Power (FTP, Coyle 1991 / Hawley & Noakes 1992):

$$\text{MAP} = \max\!\left(40.0,\; \frac{(\dot{V}\text{O}_{2\max,\text{eff}} - 7.0)\,m_{\text{rider}}}{10.8}\right), \qquad \text{FTP} = 0.76 \cdot \text{MAP}$$

Sea-level $\dot{V}\text{O}_{2\max}$ fitness classification (`_vo2_classification`): `<35` Poor, `35-41.9` Fair, `42-48.9` Good, `49-55.9` Excellent, `>=56` Superior.

#### Coupled Heart-Rate & Power Zones (Karvonen 1957; Swain & Leutholtz 1997)

Using the equivalence $\% \text{HRR} = \% \dot{V}\text{O}_2\text{R}$, any power $P$ maps to heart rate via:

$$\% \dot{V}\text{O}_2\text{R} = \operatorname{clamp}\!\left(\frac{\dot{V}\text{O}_2(P) - 3.5}{\max(1.0,\; \dot{V}\text{O}_{2\max,\text{eff}} - 3.5)},\; 0,\; 1\right), \qquad \text{HR}(P) = \text{HR}_{\text{rest}} + \% \dot{V}\text{O}_2\text{R} \cdot (\text{HR}_{\max} - \text{HR}_{\text{rest}})$$

Each Coggan power zone is bounded by FTP fractions (capped at MAP) and assigned an intensity-dependent Respiratory Exchange Ratio (RER, Brooks & Mercier 1994; Romijn et al. 1993):

| Zone | Name | FTP Band (`lo`-`hi`) | Midpoint FTP Share | RER | Carb Energy Share ($f_{\text{carb}}$) |
| :---: | :--- | :---: | ---: | ---: | ---: |
| 1 | Recovery | $0.35\text{-}0.55$ | $0.50$ | $0.78$ | $26\%$ |
| 2 | Endurance | $0.55\text{-}0.75$ | $0.68$ | $0.85$ | $50\%$ ($50.5\%$ exact) |
| 3 | Tempo | $0.75\text{-}0.90$ | $0.82$ | $0.90$ | $67\%$ |
| 4 | Threshold | $0.90\text{-}1.05$ | $0.96$ | $0.95$ | $84\%$ |
| 5 | VO2 Max | $1.05\text{-}1.32$ | $1.12$ | $0.99$ | $97\%$ |

#### Indirect Calorimetry, Gross Efficiency & Substrate Oxidation (Weir 1949; Peronnet & Massicotte 1991)

From absolute oxygen uptake $\dot{V}\text{O}_{2,\text{L/min}} = \dot{V}\text{O}_2 \cdot m_{\text{rider}} / 1000$:

$$e_{\text{O}_2} = 3.941 + 1.106\,\text{RER} \quad [\text{kcal/L O}_2]$$

$$\dot{E}_{\text{kcal/min}} = \dot{V}\text{O}_{2,\text{L/min}} \cdot e_{\text{O}_2}, \qquad P_{\text{met}} = \dot{E}_{\text{kcal/min}} \cdot \frac{4184}{60} \quad [\text{W}], \qquad \eta_{\text{gross}} = \frac{P_{\text{target}}}{P_{\text{met}}}$$

Carbohydrate oxidation fraction and total macronutrient grams over ride time $t_{\text{min}}$ are:

$$f_{\text{O}_2,\text{carb}} = \frac{\text{RER} - 0.707}{1.0 - 0.707}, \qquad f_{\text{carb}} = \operatorname{clamp}\!\left(\frac{f_{\text{O}_2,\text{carb}} \times 5.047}{3.941 + 1.106\,\text{RER}},\; 0.25,\; 0.97\right)$$

$$m_{\text{carb}} = \frac{E_{\text{total}}\,f_{\text{carb}}}{4.03} \quad [\text{g}], \qquad m_{\text{fat}} = \frac{E_{\text{total}}\,(1 - f_{\text{carb}})}{9.75} \quad [\text{g}]$$

### 10.6 Glycogen Store, Bonk Curve & Jeukendrup (2014) Carb Fueling

Starting fed usable muscle + liver glycogen is $G_0 = 450.0\text{ g}$ (`_CYCLING_START_GLYCOGEN_G`). With hourly carb burn $\dot{c}_{\text{burn}} = m_{\text{carb}} / t_{\text{h}}$ and exogenous intake $\dot{c}_{\text{in}}$ (`intake_g_per_hr`, default $30\text{ g/h}$, range $0\text{-}90\text{ g/h}$):

$$\dot{c}_{\text{net}} = \max(0,\; \dot{c}_{\text{burn}} - \dot{c}_{\text{in}})$$

$$G_{\text{end, unfueled}} = \max(0,\; G_0 - m_{\text{carb}}), \qquad G_{\text{end, fueled}} = \max(0,\; G_0 - \dot{c}_{\text{net}}\,t_{\text{h}})$$

If depletion occurs before finish ($G_0 / \dot{c} < t_{\text{h}}$), the predicted bonk distance is $d_{\text{bonk}} = D_{\text{km}} \cdot \frac{G_0 / \dot{c}}{t_{\text{h}}}$ (computed both unfueled and fueled).

Recommended intake and gut-transport mix follow Jeukendrup (2014) (`_cycling_jeukendrup`, targeting $75\%$ of burn rate up to duration ceilings):

| Ride Duration | Recommended Intake ($\text{g/h}$) | Gut-Transport Mix |
| :--- | :--- | :--- |
| $< 45\text{ min}$ | $0$ | Water only (short ride) |
| $45\text{-}74\text{ min}$ | $\min(30,\; \text{round}(0.75\,\dot{c}_{\text{burn}}))$ | Single-source carbs (up to $60\text{ g/h}$) |
| $75\text{-}150\text{ min}$ | $\min(60,\; \text{round}(0.75\,\dot{c}_{\text{burn}}))$ | Single-source carbs (up to $60\text{ g/h}$) |
| $> 150\text{ min}$ | $\min(90,\; \text{round}(0.75\,\dot{c}_{\text{burn}}))$ | Single-source if $\le 60\text{ g/h}$; dual-source glucose:fructose if $60\text{-}90\text{ g/h}$ |

### 10.7 Sweat Rate, Sodium Loss, Heat Index & Cardiac Drift

#### Sweat & Sodium (Sawka et al. 2007; Baker 2017)

From metabolic heat production $P_{\text{heat}} = \max(0,\; P_{\text{met}} - P_{\text{target}})$ ($\text{W}$, with latent heat of sweat evaporation $\approx 674\text{ W}\cdot\text{h/L}$), ambient temperature $T$ ($^\circ\text{C}$), and relative humidity $\text{RH}$ ($\%$):

$$f_{\text{evap}} = \operatorname{clamp}\!\left(0.45 + 0.015\,(T - 15.0),\; 0.35,\; 0.85\right)$$

$$f_{\text{hum}} = 1.0 + 0.006\,\max(0,\; \text{RH} - 65.0)$$

$$\dot{V}_{\text{sweat}} = \operatorname{clamp}\!\left(\frac{f_{\text{evap}}\,P_{\text{heat}}}{674.0}\,f_{\text{hum}},\; 0.35,\; 2.2\right) \quad [\text{L/h}]$$

Total fluid need is $\max(0.4,\; t_{\text{h}}\,\dot{V}_{\text{sweat}})$ ($\text{L}$), reported in $500\text{ mL}$ and $750\text{ mL}$ bottles. Sweat sodium loss uses Baker's (2017) literature mean concentration of $800\text{ mg Na/L}$ (`_CYCLING_SWEAT_NA_MG_PER_L`).

#### NWS Steadman/Rothfusz Heat Index & Cardiac Drift

For $T < 26.0\,^\circ\text{C}$, apparent temperature $T_{\text{app}} = T$. For $T \ge 26.0\,^\circ\text{C}$, converting $T_F = 1.8\,T + 32$:

1. Compute Steadman's simple approximation $HI_0 = 0.5\,(T_F + 61.0 + 1.2\,(T_F - 68.0) + 0.094\,\text{RH})$. If $0.5\,(HI_0 + T_F) < 80.0\,^\circ\text{F}$, use $HI = HI_0$.
2. Otherwise evaluate Rothfusz's full regression:
   $$\begin{aligned}
   HI &= -42.379 + 2.04901523\,T_F + 10.14333127\,\text{RH} - 0.22475541\,T_F\,\text{RH} \\
      &\quad - 0.00683783\,T_F^2 - 0.05481717\,\text{RH}^2 + 0.00122874\,T_F^2\,\text{RH} \\
      &\quad + 0.00085282\,T_F\,\text{RH}^2 - 0.00000199\,T_F^2\,\text{RH}^2
   \end{aligned}$$
   with NWS low-RH ($\text{RH} < 13\%, 80 \le T_F \le 112$) subtraction $\frac{13 - \text{RH}}{4}\sqrt{\frac{17 - |T_F - 95|}{17}}$ and high-RH ($\text{RH} > 85\%, 80 \le T_F \le 87$) addition $\frac{\text{RH} - 85}{10}\frac{87 - T_F}{5}$.
3. Convert back to Celsius and clamp: $T_{\text{app}} = \min(60.0,\; \max(T,\; (HI - 32) / 1.8))$.

Heat stress categories (`_cycling_heat_stress`): `<26 C` Low, `26-31.9 C` Moderate, `32-38.9 C` High, `39-51.9 C` Very high, `>=52 C` Extreme.

Cardiovascular (cardiac) drift beyond the first 30 minutes of steady riding is estimated as:

$$\Delta \text{HR}_{\text{drift}} = \operatorname{clamp}\!\left((t_{\text{h}} - 0.5)\,\left(2.5 + 0.4\,\max(0, T - 20.0) + 0.08\,\max(0, \text{RH} - 60.0)\right),\; 0,\; 25.0\right) \quad [\text{bpm}]$$

### 10.8 Training Load, Aerobic Training Effect & WHO HEAT Health Comparison

- **Intensity Factor, TSS & Recovery (Allen & Coggan 2010):**
  $$\text{IF} = \frac{P_{\text{target}}}{\text{FTP}}, \qquad \text{TSS} = \frac{t_{\text{s}} \cdot P_{\text{target}} \cdot \text{IF}}{\text{FTP} \cdot 3600} \times 100, \qquad t_{\text{recovery}} = \operatorname{clamp}(0.35\,\text{TSS},\; 6.0,\; 96.0)\text{ h}$$
- **Aerobic Training Effect (1.0-5.0 scale):**
  $$\text{TE} = \operatorname{clamp}\!\left(1.0 + 4.0\left(1 - e^{-\text{TSS} / 115.0}\right),\; 1.0,\; 5.0\right)$$
  Classified as: `<2.0` Recovery, `2.0-2.9` Maintaining, `3.0-3.9` Improving, `4.0-4.5` Highly improving, `>=4.6` Overreaching.
- **Drive vs. Ride, Annualized Impact & WHO HEAT (Kelly et al. 2014):**
  - Compares cycling dietary $\text{CO}_2\text{e}$ ($E_{\text{total}} \times 0.00073\text{ kg/kcal}$) and cyclist carb cost ($E_{\text{total}} / 100 \times p_{\text{carb}}$) against a reference $8.0\text{ L}/100\text{ km}$ gasoline car driven at $55.0\text{ km/h}$ using DESNZ WTW gasoline emissions ($2.96036\text{ kg CO}_2\text{e/L}$) and built-in currency-specific reference prices (`USD` $\$0.45/100\text{ kcal}$ & $\$3.50/\text{gal}$, `EUR` $0.42$ & $1.65/\text{L}$, `GBP` $0.36$ & $1.45/\text{L}$, `CAD` $0.60$ & $1.55/\text{L}$, `AUD` $0.68$ & $1.85/\text{L}$, `NZD` $0.75$ & $2.65/\text{L}$, `CHF` $0.40$ & $1.75/\text{L}$).
  - Annualized totals scale by 52 rides/year and benchmark weekly riding minutes against the WHO HEAT / Kelly et al. (2014) meta-analysis threshold of **$100\text{ min/week}$** of cycling (associated with ~10% lower all-cause mortality risk).

---

## 11. Cost & Emissions Attribution ("What Drives the Cost")

Source module: `drivewell/factors.py`.

### 11.1 One-at-a-Time Counterfactual Decomposition

`factors.explain()` quantifies why a trip's cost and $\text{CO}_2\text{e}$ differ from a typical baseline. For each factor $k$, Drive Well evaluates a counterfactual run with **only factor $k$ reset to its usual case** (keeping all other trip conditions fixed) and computes:

$$\Delta C_k = C_{\text{trip}} - C_{\text{usual},k}, \qquad s_{C,k} = \frac{C_{\text{trip}}}{C_{\text{usual},k}} - 1$$

$$\Delta G_k = G_{\text{trip}} - G_{\text{usual},k}, \qquad s_{G,k} = \frac{G_{\text{trip}}}{G_{\text{usual},k}} - 1$$

For additive fuel shares (`warmup`, `hills`, `wind`, `rain`, `air`), where incremental energy change is $\Delta E$ and baseline without that effect is $E_{\text{trip}} - \Delta E$, the share is $s = \Delta E / (E_{\text{trip}} - \Delta E)$ and the attributed cost/$\text{CO}_2\text{e}$ fraction is $s / (1 + s) = \Delta E / E_{\text{trip}}$.

Because factors interact multiplicatively (for example, towing interacts with highway speed and hills, and car efficiency multiplies fuel price), **factor deltas overlap and do not sum to $100\%$**. Factors with $\max(|s_C|, |s_G|) < 1\%$ (`SHOW = 0.01`) are summarized as "small" rather than listed in full rows; remaining rows are sorted descending by $\max(|s_C|, |s_G|)$.

### 11.2 Factors, Baselines & Rarity Thresholds

| Factor ID | Counterfactual Baseline ("Usual Case") | "Unusual" / "Very Unusual" Thresholds |
| :--- | :--- | :--- |
| `car` | Median combined consumption of models from the last 10 years (`YEARS = 10`, one vote per `(year, make, model)`), from EEA/VCA for European starts (`EUROPE`) or EPA snapshot elsewhere (pool includes conventional hybrids, excludes plug-in hybrids; counterfactual vehicle runs as non-hybrid) | Tail share $\le 20\%$ / $\le 5\%$ of models (`CAR_SHARES`) |
| `temperature` | Same trip with `mild = True` (wind and rain preserved); rarity compares mean route temperature against 5-year ERA5 climatology at start, midpoint, and end | $|\Delta T| \ge 4.0\,^\circ\text{C}$ / $\ge 8.0\,^\circ\text{C}$ (`DEGREES`) |
| `warmup` | Warm engine (`main.warmup_fuel` removed) | Not rated |
| `traffic` | Free-flow run (`traffic = "none"`); when `--depart` is given, simulates all 24 departure hours on the built-in traffic pattern to rank the chosen hour and identify the cheapest hour | Manual `heavy` = unusual; with `--depart`: worse than $\ge 18$ h and $\ge +3\%$ over median (unusual), or $\ge 22$ h and $\ge +8\%$ (very unusual) |
| `speed` | Same trip capped at $60\text{ mph}$ (US units) or $100\text{ km/h}$ (metric units) | Not rated |
| `hills` | Level road (`hills` share of `run.extra`) | $+3\%$ / $+6\%$ energy share (`HILLS`) |
| `wind`, `rain`, `air` | Still air, dry roads, sea-level air (`air` evaluated on `mild` run so cold air density counts under `temperature`) | Not rated |
| `towing` | Same trip with `trailer = None` | Not rated |
| `price` | National average (or EU-27 plain mean for EU countries) for the same fuel kind | $|\text{share}| \ge 10\%$ / $\ge 25\%$ (`PRICE`) |
| `charging` | Home residential electricity rate (difference = `charging_premium`) | Not rated |
| `grid` | World average electricity $\text{CO}_2\text{e}$ ($458.3 / 0.93 \approx 493\text{ g/kWh}$ delivered) | $|\text{share}| \ge 40\%$ / $\ge 80\%$ (`GRID`) |
| `tolls`, `ferry-fare` | Zero user-entered tolls or ferry fares | Not rated |

---

## 12. Stop-Order Optimization (`drivewell/optimize.py`)

Source module: `drivewell/optimize.py`.

Because external routing engines optimize only driving time, `optimize()` searches stop permutations directly under Drive Well's own time-dependent `cost`, `co2`, `driving-time`, or `total-time` objectives:

1. **Scope & budgets:** Reorders between $2$ and `MAX_STOPS = 8` intermediate stops (endpoints stay fixed; round trips return to the start) within a hard cap of `MAX_REQUESTS = 60` shared map-server requests. Unavailable for distance-only trips or heavy trucks (`TruckSpec`).
2. **OSRM matrix calibration:** Fetches one OSRM `table` matrix for pairwise rough distances and durations between all stops, then calibrates rough estimates against the user's already-detailed initial legs to measure road/vehicle bias.
3. **Time-aware branch-and-bound with iterative refinement:**
   - Candidate legs are costed on an hourly departure grid (`STEP_H = 1.0 h`, interpolated in between) reflecting time-of-day traffic, weather, local prices, grid intensity, and battery/fuel state.
   - Lower-bound pruning evaluates leg bounds at `BOUND_STEP_H = 3.0 h` with a `BOUND_ROOM = 0.97` cushion, and drops orders exceeding `LONGEST = 1.25` times the baseline trip duration.
   - Legs known only from rough OSRM figures are optimistically discounted by at least `MARGIN = 0.10` (up to `MOST_MARGIN = 0.25` when calibrated legs show larger rough-vs-detailed error) so promising rough orders get detailed Valhalla lookups on the next iteration until the winning order is fully detailed.
4. **Full verification:** Evaluates the top `FULL_CHECKS = 3` candidate orders plus the user's original order with complete `plan_trip()` runs, and recommends a new order only when the improvement reaches at least `WORTHWHILE = 0.01` ($1\%$). Because rough legs can occasionally beat the `MARGIN` discount, the returned order is the best found within budget rather than a proven global optimum.

---

## 13. Consolidated Assumptions & Known Limitations

The following simplifications and boundaries are explicit design choices in the current implementation:

1. **Test-cycle coverage:** Only EPA 5-cycle (US/Canada), NEDC (EEA 2012-2019), WLTP (UK VCA), and WLTP-range EVs (`open-ev-data`) are normalized. Domestic Japanese (JC08/WLTC), Korean, Australian, Indian, and Chinese vehicle catalogs are not built.
2. **Conventional ICE air conditioning & heavy-vehicle temperature:** Hot-weather air-conditioning penalties are modeled for EVs and hybrids (via AAA $95\,^\circ\text{F}$ data) but not for conventional gasoline/diesel cars. Temperature and cold-start warm-up are disabled for heavy trucks (`heavy = True`).
3. **Cold-battery DC fast charging:** Charging taper times assume a warm battery; cold-battery charging slowdown is not modeled (an advisory note is emitted below $5\,^\circ\text{C}$).
4. **Crosswind & snow:** Only the longitudinal (headwind/tailwind) wind component is modeled; crosswind yaw drag is omitted. Wet-road rolling resistance switches off at $\le 0.5\,^\circ\text{C}$; snow and slush are not modeled.
5. **Roof racks & cargo boxes:** Passenger, cargo, flat payload, and fuel mass are modeled (`drivewell/load.py`), while aerodynamic drag from roof racks or cargo boxes is not modeled separately (users adjust via `--adjust`).
6. **Traffic pattern:** Without live traffic feeds (e.g., TomTom), time-of-day congestion uses a single generic weekday/weekend hourly profile applied to urban segments rather than city-specific live speeds.
7. **Embodied & regional grid emissions:** Amortized vehicle and battery manufacturing emissions use class-typical glider masses, lifetimes, and a global-average battery carbon intensity ($85\text{ kg CO}_2\text{e/kWh}$) rather than model-specific factory audits; sub-national electricity grids are tabulated for US states/regions and Canadian provinces/territories, while other countries use national averages unless overridden with `--grid-co2`.
8. **Static built-in price tables:** Household electricity in Great Britain, Canada, Australia, and New Zealand; fuel in New Zealand and Australian states outside Western Australia; and public fast-charging prices across 33 countries rely on dated built-in tables that do not auto-refresh.
9. **Cycling Lab vs. Route Planner:** The route planner uses a fixed touring profile ($C_d A = 0.40\text{ m}^2$, $C_{rr} = 0.005$, $150\text{ W}$ climbs, $21\text{ km/h}$ flat cruise, $24\%$ gross efficiency), while the Explore Cycling Lab exposes the full customizable Martin et al. (1998) aerodynamic, altitude, physiological, fueling, and gearing model.
