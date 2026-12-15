"""Single-source educational glossary for Drive Well's inputs and results.

Shared across the web page, command line, and MCP server so every surface gives the
same plain-language explanation, real model math, driving insight, and verified citations.
All copy intentionally avoids command-line flags or commands.
"""

from __future__ import annotations

import difflib
from dataclasses import dataclass

from . import references

GROUPS = ("input", "output")
GROUP_LABELS = {"input": "Inputs", "output": "Outputs"}


@dataclass(frozen=True)
class Topic:
    id: str
    title: str
    group: str
    what: str
    how: str
    tip: str
    refs: tuple[str, ...] = ()


_TOPICS: tuple[Topic, ...] = (
    # --- Inputs (13)
    Topic(
        id="car-rating",
        title="Car rating & EPA 2008 basis",
        group="input",
        what="The baseline fuel or energy economy rating your trip estimate starts from, placed on one comparable scale.",
        how=(
            "Drive Well converts every listed vehicle to EPA's 2008 5-cycle test basis: pre-2008 US lab results "
            "are restated with EPA's label formula, Canadian ratings already share the 5-cycle method, and European "
            "NEDC and UK WLTP ratings are scaled using Drive Well's cross-matched median ratios (1.09× for WLTP "
            "petrol, 1.17× for WLTP electric, and 1.22–1.32× for NEDC)."
        ),
        tip=(
            "Official ratings from different regions aren't directly comparable: NEDC and WLTP tests generally read "
            "more optimistically than EPA 5-cycle numbers, so comparing on one basis avoids overestimating range."
        ),
        refs=("epa-fueleconomy", "epa-label-method", "nrcan-ratings", "eu-to-epa"),
    ),
    Topic(
        id="vs-rating",
        title="Vs. rating (%)",
        group="input",
        what="A personal percentage adjustment applied on top of your vehicle's rated economy to reflect how your car performs in real life.",
        how=(
            "Drive Well scales city, highway, and combined consumption inversely by this percentage, so entering "
            "-10% raises modeled fuel or electricity use per kilometer by about 11% across every road segment "
            "before speed, weather, hill, and towing effects are applied."
        ),
        tip=(
            "Roof racks, cargo boxes, winter tires, underinflated tires, or brisk acceleration commonly trim "
            "real-world economy by 5–15%; checking tire pressure and removing empty roof racks before a highway "
            "drive is one of the easiest savings available."
        ),
        refs=("epa-label-2006", "jrc-in-use"),
    ),
    Topic(
        id="fuel-grade",
        title="Fuel grade (AKI vs. RON)",
        group="input",
        what="The fuel type and minimum octane rating your engine requires to run smoothly without knocking.",
        how=(
            "Drive Well matches your vehicle's fuel requirement to each country's local pump grades by converting "
            "US, Canadian, and Mexican pump octane, AKI = (RON + MON) / 2, to international RON via RON ≈ AKI + 4.5 "
            "(so US 87 AKI regular is about 91.5 RON and 91 AKI premium is about 95.5 RON)."
        ),
        tip=(
            "Octane measures resistance to premature ignition, not energy content: buying higher octane than your "
            "manual requires won't improve economy in a regular-fuel engine, while ethanol blends like E10 or E85 "
            "hold less energy per litre than pure gasoline."
        ),
        refs=("ftc-octane", "chevron-gasoline", "eia-glossary-gasoline", "fuel-grades"),
    ),
    Topic(
        id="battery-health",
        title="Tank, battery size & battery health (%)",
        group="input",
        what="Your vehicle's tank or battery capacity, and for electric or plug-in hybrid cars, the share of original battery capacity still usable today.",
        how=(
            "Drive Well multiplies rated battery capacity by your battery health percentage, and further trims "
            "usable capacity in cold weather using AAA's measured cold-battery range loss, before deciding where "
            "charging stops are needed and how long each stop takes."
        ),
        tip=(
            "Lithium-ion batteries gradually lose usable capacity with age and heat; keeping everyday charging "
            "roughly between 20% and 80% and saving 100% charges for right before road trips helps preserve "
            "long-term battery health and range."
        ),
        refs=("open-ev-cars", "aaa-2026-temperature"),
    ),
    Topic(
        id="traffic",
        title="Traffic & departure time",
        group="input",
        what="How congestion slows urban roads and changes both driving time and energy use along your route.",
        how=(
            "When you pick a traffic level or departure time, Drive Well scales urban street and urban motorway "
            "speeds using a built-in weekday/weekend hourly pattern, then raises slow-speed consumption below "
            "21.2 mph along the Barth & Boriboonsomsin congestion curve (with hybrids capped because electric "
            "propulsion avoids most idling waste)."
        ),
        tip=(
            "Stop-and-go traffic wastes energy on idling and repeated acceleration; shifting departure by even "
            "an hour outside weekday rush peaks often cuts both travel time and fuel burn."
        ),
        refs=("barth-2008", "epa-test-cycles"),
    ),
    Topic(
        id="cruising-speed",
        title="Top cruising speed",
        group="input",
        what="A personal speed cap that limits how fast your vehicle cruises on highways even where posted limits are higher.",
        how=(
            "Above 45 mph, Drive Well scales your car's highway rating along ORNL's 74-vehicle steady-speed curve "
            "(40–80 mph, anchored at 60 mph); for heavy trucks it applies the industry rule of losing 0.1 MPG for "
            "every 1 mph above 55 mph."
        ),
        tip=(
            "Aerodynamic drag grows with the square of speed (and power needed to push through air grows with the "
            "cube), so easing back from 75 to 65 mph (120 to 105 km/h) typically saves 10–15% of fuel or battery "
            "for only a few extra minutes per hour."
        ),
        refs=("ornl-speed-2013", "truck-speed-rule"),
    ),
    Topic(
        id="temperature-cold-starts",
        title="Outside temperature & cold starts",
        group="input",
        what="How cold or hot weather and starting with a cold engine change efficiency across combustion, hybrid, and electric vehicles.",
        how=(
            "For combustion cars, Drive Well adds a per-start warm-up penalty using the EMEP/EEA COPERT method "
            "(after removing the cold starts already included in EPA's 5-cycle rating); for EVs and hybrids, it "
            "interpolates AAA's 2026 city and highway efficiency losses at 20 °F and 95 °F with climate control on."
        ),
        tip=(
            "Short cold trips penalize combustion engines heavily, so combining errands into one warm-engine loop "
            "saves fuel; in electric cars, pre-conditioning the cabin while still plugged in preserves battery range."
        ),
        refs=("emep-cold-start", "epa-5-cycle", "aaa-2026-temperature", "doe-cold-weather"),
    ),
    Topic(
        id="hills",
        title="Hills & elevation",
        group="input",
        what="How climbing and descending hills along your route change energy use depending on vehicle weight and powertrain.",
        how=(
            "Drive Well samples elevation every 250 m, smooths survey noise, and computes extra wheel-force work "
            "from EPA's 2025–2026 median vehicle mass, drag, and rolling resistance divided by drivetrain efficiency; "
            "EVs and hybrids recover 65% of downhill braking energy via regeneration, while conventional cars lose "
            "excess descent energy as brake heat."
        ),
        tip=(
            "Hills add roughly 1–3% on average roads (less for EVs and hybrids thanks to regenerative braking), and "
            "letting speed ease slightly uphill while coasting gently downhill avoids wasting momentum on the brakes."
        ),
        refs=("epa-test-cars", "nrel-grade"),
    ),
    Topic(
        id="towing",
        title="Trailer type & loaded weight",
        group="input",
        what="The extra mass and wind resistance of pulling a trailer, together with lower legal towing speed limits where they apply.",
        how=(
            "Drive Well multiplies consumption by a weight term (0.5 times the trailer-to-vehicle mass ratio) plus "
            "a speed-squared aerodynamic drag term calibrated to ORNL's enclosed-trailer tests (~30% penalty in "
            "the city to ~50% at 80 mph), while capping highway speed to known country or state towing limits."
        ),
        tip=(
            "At highway speeds a tall trailer's aerodynamic drag costs more fuel than its weight alone, so slowing "
            "down by 5–10 mph when towing dramatically reduces fuel burn and improves trailer stability."
        ),
        refs=("ornl-towing", "towing-limits"),
    ),
    Topic(
        id="prices",
        title="Fuel prices, fast-charging prices & currency",
        group="input",
        what="The local fuel, home electricity, and public fast-charging rates used to turn trip energy into money in your chosen currency.",
        how=(
            "Drive Well fetches live or weekly official regional averages where available (such as US EIA, EU "
            "Weekly Oil Bulletin, UK DESNZ, and Statistics Canada), uses built-in tables for household and public "
            "DC fast-charging prices, converts currencies via Frankfurter exchange rates, and lets you override "
            "any region with your own price."
        ),
        tip=(
            "Public DC fast chargers commonly cost two to three times as much per kWh as home electricity, so leaving "
            "with a full home charge and fast-charging only what you need to finish the trip keeps EV road-trip "
            "costs down."
        ),
        refs=("eia-gasdiesel", "eia-electricity", "eu-oil-bulletin", "uk-desnz-fuel", "paren-2026", "frankfurter"),
    ),
    Topic(
        id="fuel-reserve",
        title="Starting level & reserve buffer",
        group="input",
        what="How much fuel or charge you begin with and the minimum cushion you want left before every stop and at arrival.",
        how=(
            "Drive Well tracks cumulative energy along the route (defaulting to a full tank or battery at the start "
            "and a 1/8 (12.5%) reserve) and plans fill-ups or charging stops using a cheapest-first rule so you "
            "never dip below your chosen safety margin."
        ),
        tip=(
            "Keeping a comfortable reserve protects against unexpected detours, headwinds, or an out-of-service "
            "charger, and gives you the flexibility to pass pricey stations when a cheaper one is well within reach."
        ),
        refs=("overpass", "osm"),
    ),
    Topic(
        id="optimize-stops",
        title="Optimize stop ordering",
        group="input",
        what="Automatic reordering of intermediate stops to minimize total cost, CO₂e emissions, driving time, or total trip time.",
        how=(
            "Starting from an OSRM distance-and-time table calibrated against your current route, Drive Well runs "
            "an exact branch-and-bound search over stop orders (up to 8 movable stops, capped at 60 shared "
            "map-server requests) factoring in time-of-day traffic, weather, hills, prices, and charging, then "
            "verifies the leading candidates with full trip estimates."
        ),
        tip=(
            "Ordering stops to eliminate backtracking, and routing congested city legs outside rush hour, can trim "
            "distance, fuel cost, and emissions without dropping a single destination."
        ),
        refs=("valhalla", "osrm", "osm"),
    ),
    Topic(
        id="cycling-aero",
        title="Bicycle & cyclist aerodynamics",
        group="input",
        what="How bike style, riding posture, clothing, helmet, and separate rider and bike weights control rolling resistance, climbing gravity, wind drag, VAM, and gearing.",
        how=(
            "Drive Well solves the Martin et al. (1998) road cycling power balance across aerodynamic drag (including "
            "the 0.0044 m^2 wheel rotational drag term), tire rolling resistance, grade potential energy, wheel "
            "bearing friction, and 97.6% chain drivetrain efficiency. Rider frontal area scales with rider body mass "
            "to the 0.425 power (Heil 2001), with posture, bike, clothing, and helmet drag deltas drawn from wind-"
            "tunnel literature (Crouch et al. 2017). The same power balance yields the flat-ground aero crossover "
            "speed, climbing rate (VAM), marginal gains, and climbing cassette ratios."
        ),
        tip=(
            "On flat roads above the aero crossover speed (around 14-18 km/h), aerodynamic drag overtakes tire "
            "rolling resistance, so riding in the drops or wearing a fitted kit usually saves more watts than "
            "shaving a kilogram off the bike."
        ),
        refs=("martin-1998", "heil-2001", "crouch-2017"),
    ),
    # --- Outputs (11)
    Topic(
        id="cost-range",
        title="Headline cost & traffic range",
        group="output",
        what="Your estimated trip cost alongside a low-to-high range showing how traffic conditions could shift the total.",
        how=(
            "When no specific traffic level or departure time is set, Drive Well uses light traffic for the "
            "headline estimate and re-runs the route under no traffic and heavy traffic to set the range, while "
            "keeping fuel or home electricity separate from public fast-charging premiums, road charges, and "
            "user-entered tolls or ferries."
        ),
        tip=(
            "Entering an actual departure time narrows the uncertainty range by matching each stretch of road to "
            "its expected hour-of-day traffic and weather forecast."
        ),
        refs=("barth-2008", "eia-gasdiesel", "paren-2026"),
    ),
    Topic(
        id="economy-used",
        title="Fuel or energy economy used here",
        group="output",
        what="The effective economy your car achieves on this specific trip, displayed right beside its official rating and source.",
        how=(
            "Drive Well divides total modeled energy by distance driven after applying road speeds, traffic, "
            "temperature, warm-up, hills, wind, rain, and any trailer, then compares that real-trip result "
            "directly against the car's EPA-basis combined rating."
        ),
        tip=(
            "Because window-sticker ratings assume mild weather, moderate highway speeds, and level roads, "
            "comparing 'used here' to the rated figure immediately reveals how much your trip's conditions help "
            "or hurt efficiency."
        ),
        refs=("epa-fueleconomy", "epa-test-cycles", "eu-to-epa"),
    ),
    Topic(
        id="emissions",
        title="Tailpipe CO₂ vs. total well-to-wheel CO₂e",
        group="output",
        what="Two greenhouse-gas figures: exhaust CO₂ leaving the tailpipe, and total well-to-wheel CO₂e including producing the fuel or generating and delivering electricity.",
        how=(
            "Drive Well uses UK DESNZ 2026 conversion factors across all fuels (within 0.4% of EPA for gasoline "
            "exhaust), combines regional electricity carbon intensity from EPA eGRID (US states) or Our World "
            "in Data / Ember (countries) plus transmission losses (4.2% US, about 9% UK, 7% assumed elsewhere), "
            "and models human-powered bicycles at 0 g tailpipe CO₂ plus ~0.73 g CO₂e per kcal (~16 g CO₂e/km flat) "
            "for the extra dietary calories."
        ),
        tip=(
            "Tailpipe CO₂ is zero for electric cars and bicycles, so total CO₂e is the fair cross-mode comparison and shows "
            "how charging on a cleaner electricity grid or pedaling cuts trip emissions dramatically (vehicle manufacturing "
            "is not included)."
        ),
        refs=("desnz-2026", "epa-co2-per-gallon", "grid-co2", "egrid-2023", "ecf-cycling-co2", "poore-nemecek-2018"),
    ),
    Topic(
        id="factors",
        title="What drives cost & CO₂ (why effects don't sum)",
        group="output",
        what="A breakdown showing which conditions (such as your car, motorway speed, weather, hills, traffic, or local prices) move cost and emissions most.",
        how=(
            "Drive Well re-runs your exact trip one factor at a time against a baseline (a median car from the "
            "last 10 years, mild weather, level roads, no traffic, or national average prices) and reports each "
            "factor's standalone effect."
        ),
        tip=(
            "Individual percentages don't add up linearly because physical effects interact (for instance, fast "
            "highway speeds and headwinds compound aerodynamic drag), so focus on the top one or two rows for the "
            "largest practical savings."
        ),
        refs=("nrel-grade", "era5", "grid-co2"),
    ),
    Topic(
        id="charging-taper",
        title="Fast-charging stops & 10–80% taper",
        group="output",
        what="Estimated plug-in time at each DC fast-charging stop and why suggested stops aim to unplug at 80%.",
        how=(
            "Drive Well integrates charging time across 40 steps where power at each percent of charge is the "
            "lower of the charger's rating and the car's acceptance curve (modeled from the median of 45 measured "
            "EV curves in Open EV Data), plus 5 minutes per stop for pulling off and plugging in (cold-battery "
            "slowdown isn't modeled)."
        ),
        tip=(
            "Lithium-ion cells throttle charging power sharply above 80% to protect battery chemistry from heat "
            "and lithium plating, so stopping around 80% and adding a brief extra stop is usually faster than "
            "waiting to 100%."
        ),
        refs=("open-ev-data",),
    ),
    Topic(
        id="fuel-grades-table",
        title="Fuel grades table",
        group="output",
        what="A country-by-country translation matching unfamiliar local pump names, octane numbers, and biofuel labels to what your vehicle needs.",
        how=(
            "Drive Well lists every compatible fuel sold in each country along your route with both AKI and RON "
            "octane scales, ethanol or biodiesel blend labels (including European EN 16942 codes like E5, E10, "
            "and B7), a fit verdict against your car's requirement, and a comparison to grades sold at home."
        ),
        tip=(
            "Pump numbers shift across borders: Europe's 95 RON E10 is roughly equivalent to US 91 AKI, while "
            "higher-ethanol blends (E15, E85) or B20+ biodiesel should only be used when your owner's manual "
            "explicitly allows them."
        ),
        refs=("ftc-octane", "chevron-gasoline", "cen-fuel-labels", "fuel-grades"),
    ),
    Topic(
        id="road-charges",
        title="Road charges, tolls & ferries",
        group="output",
        what="Distance-based government road user charges not collected at the pump, alongside any tolls or ferry fares you enter.",
        how=(
            "Where a country levies per-kilometer road user charges in place of fuel tax (such as New Zealand's "
            "Road User Charges for light electric, diesel, and plug-in hybrid vehicles), Drive Well multiplies "
            "road distance (excluding ferry crossings) by the published rate and converts it to your currency; "
            "tolled roads and ferries are flagged so you can add your own figures."
        ),
        tip=(
            "Because fuel taxes normally pay for roads, electric and diesel drivers in distance-charged regions "
            "pay per kilometer separately, so including these charges alongside tolls gives an honest door-to-door total."
        ),
        refs=("nz-ruc", "frankfurter"),
    ),
    Topic(
        id="speeds-driven",
        title="Speeds driven",
        group="output",
        what="A breakdown of how much trip distance and energy falls into four speed bands, from slow city streets to fast motorways.",
        how=(
            "Drive Well buckets every modeled road segment by its effective speed after urban traffic signals "
            "and congestion (under 30, 30–50, 50–65, and 65+ mph; under 50, 50–80, 80–105, and 105+ km/h) to "
            "show the balance between city stop-and-go and highway wind drag."
        ),
        tip=(
            "Most passenger cars reach peak efficiency around 40–55 mph (65–90 km/h), where drivetrain load is "
            "steady and air drag is still modest; heavy mileage in the top band signals that trimming cruising "
            "speed will deliver the biggest savings."
        ),
        refs=("ornl-speed-2013", "barth-2008", "epa-test-cycles"),
    ),
    Topic(
        id="engine-warmup",
        title="Engine warm-up",
        group="output",
        what="The extra fuel a cold combustion engine burns while oil, coolant, and exhaust catalysts come up to operating temperature.",
        how=(
            "Using the EMEP/EEA COPERT cold-start model, Drive Well expresses each cold start's extra fuel in "
            "equivalent warm city kilometers (peaking near a 12.7 km trip length since an engine warms up once "
            "per start), spread over the first 12 km of fuel-burning road after subtracting the warm-up already "
            "built into EPA's ratings."
        ),
        tip=(
            "Idling in the driveway warms an engine slowly while getting zero MPG; driving off gently within "
            "about 30 seconds brings fluids to temperature faster and burns less fuel overall."
        ),
        refs=("emep-cold-start", "epa-5-cycle", "doe-cold-weather"),
    ),
    Topic(
        id="weather-along-way",
        title="Weather along the way",
        group="output",
        what="Time- and place-matched temperature, wind, precipitation, and air-density conditions sampled along your route.",
        how=(
            "Drive Well queries Open-Meteo roughly every 40 km for hourly forecasts (up to 15 days ahead), "
            "historical ERA5 weather records, or a 5-year historical average for distant dates, then models "
            "headwind or tailwind drag at car height (60% of 10 m wind), up to 30% extra rolling resistance on "
            "wet roads, and thinner air at altitude."
        ),
        tip=(
            "Strong headwinds and rain can raise highway consumption as much as climbing hills, while thinner "
            "mountain air reduces aerodynamic drag, so checking route weather helps explain range swings and plan "
            "extra margin."
        ),
        refs=("open-meteo", "era5", "vti-wet-road", "jrc-in-use"),
    ),
    Topic(
        id="cycling-physiology",
        title="Cyclist physiology, zones, fueling & hydration",
        group="output",
        what="How VO₂ max, altitude, heat, heart rate reserve, and effort zones determine cycling power, speed, glycogen depletion, fueling, sodium and fluid needs, and training load.",
        how=(
            "Drive Well adjusts sea-level VO₂ max and air density for elevation (Bassett et al. 1999), estimates "
            "maximal aerobic power from effective VO₂ max and rider mass using the ACSM leg-cycling metabolic "
            "equation, sets functional threshold power (FTP) at 76% of peak aerobic power (Coyle et al. 1991; "
            "Hawley & Noakes 1992), and links Zones 1-5 to heart rate via Karvonen HRR = %VO₂R (Swain & Leutholtz "
            "1997). Food energy and carb/fat split come from Weir (1949) and Peronnet & Massicotte (1991) indirect "
            "calorimetry across the Brooks & Mercier (1994) / Romijn et al. (1993) crossover curve, on-bike carb "
            "targets follow Jeukendrup (2014), training load uses Allen & Coggan IF and TSS, temperature- and "
            "humidity-adjusted sweat and sodium losses follow Sawka et al. (2007) and Baker (2017), and weekly "
            "active-travel benefit cites Kelly et al. (2014) alongside dietary CO₂e vs. a gasoline car."
        ),
        tip=(
            "Riding in Zone 2 burns a balanced mix of fat and carbohydrate you can sustain for hours, whereas "
            "long or high-intensity rides need steady carb intake (30-90 g/h) plus fluids and sodium to avoid "
            "bonking and heat-driven heart rate drift."
        ),
        refs=(
            "acsm-cycling-eq",
            "bassett-1999",
            "coyle-1991",
            "hawley-noakes-1992",
            "karvonen-1957",
            "swain-leutholtz-1997",
            "weir-1949",
            "peronnet-massicotte-1991",
            "brooks-mercier-1994",
            "romijn-1993",
            "jeukendrup-2014",
            "allen-coggan-tss",
            "sawka-2007",
            "baker-2017",
            "kelly-2014-heat",
            "ecf-cycling-co2",
            "poore-nemecek-2018",
            "brand-2021-cycling",
            "usda-fooddata",
        ),
    ),
)

TOPICS: dict[str, Topic] = {t.id: t for t in _TOPICS}


def _resolve_refs(ref_ids: tuple[str, ...]) -> list[dict]:
    out = []
    for ref_id in ref_ids:
        r = references.REFERENCES[ref_id]
        out.append({
            "id": r.id,
            "title": r.title,
            "url": r.url,
            "verified": r.verified or (None if r.url else "n/a"),
        })
    return out


def _serialize(topic: Topic) -> dict:
    return {
        "id": topic.id,
        "title": topic.title,
        "group": topic.group,
        "what": topic.what,
        "how": topic.how,
        "tip": topic.tip,
        "refs": _resolve_refs(topic.refs),
    }


def list_topics() -> list[dict]:
    """Every glossary topic in display order, with resolved references."""
    return [_serialize(t) for t in _TOPICS]


def get_topic(topic_id: str) -> dict:
    """One glossary topic with resolved references; raises ValueError for unknown IDs."""
    raw = (topic_id or "").strip()
    key = raw.lower().replace("_", "-")
    topic = TOPICS.get(key)
    if topic is None:
        matches = difflib.get_close_matches(key, TOPICS.keys(), n=3, cutoff=0.45)
        hint = f" Did you mean: {', '.join(matches)}?" if matches else ""
        available = ", ".join(TOPICS.keys())
        raise ValueError(f"unknown topic '{raw}'.{hint} Available topics: {available}")
    return _serialize(topic)


def for_web() -> dict[str, dict]:
    """All topics keyed by id, with resolved references, ready for JSON responses."""
    return {t.id: _serialize(t) for t in _TOPICS}


def _format_ref_plain(ref: dict) -> str:
    if not ref["url"]:
        return f"  - {ref['title']}"
    note = "" if ref["verified"] else " [link not yet verified]"
    return f"  - {ref['title']}: {ref['url']}{note}"


def _format_ref_md(ref: dict) -> str:
    if not ref["url"]:
        return f"  - {ref['title']}"
    note = "" if ref["verified"] else " *Link not yet verified.*"
    return f"  - [{ref['title']}]({ref['url']}){note}"


def _format_one_plain(data: dict) -> str:
    lines = [
        f"{data['title']} ({data['id']}, {data['group']})",
        "",
        "What it is:",
        f"  {data['what']}",
        "",
        "How Drive Well calculates it:",
        f"  {data['how']}",
        "",
        "Drive well:",
        f"  {data['tip']}",
    ]
    if data["refs"]:
        lines += ["", "Sources:"] + [_format_ref_plain(r) for r in data["refs"]]
    return "\n".join(lines) + "\n"


def _format_one_md(data: dict, heading_level: int = 2) -> str:
    hashes = "#" * heading_level
    lines = [
        f"{hashes} {data['title']} (`{data['id']}`)",
        "",
        f"- **What it is:** {data['what']}",
        f"- **How Drive Well calculates it:** {data['how']}",
        f"- **Drive well:** {data['tip']}",
    ]
    if data["refs"]:
        lines.append("- **Sources:**")
        lines.extend(_format_ref_md(r) for r in data["refs"])
    return "\n".join(lines) + "\n"


def format_cli(topic_id: str | None = None, markdown: bool = False) -> str:
    """Format one topic (or the full topic directory/glossary) for terminal or Markdown output."""
    if topic_id is not None:
        data = get_topic(topic_id)
        return _format_one_md(data) if markdown else _format_one_plain(data)

    if markdown:
        lines = ["# Drive Well Glossary", ""]
        for group in GROUPS:
            lines += [f"## {GROUP_LABELS[group]}", ""]
            for t in _TOPICS:
                if t.group == group:
                    lines.append(_format_one_md(_serialize(t), heading_level=3).rstrip())
                    lines.append("")
        return "\n".join(lines).rstrip() + "\n"

    width = max(len(t.id) for t in _TOPICS) + 2
    lines = ["Drive Well glossary topics", ""]
    for group in GROUPS:
        lines.append(f"{GROUP_LABELS[group]}:")
        for t in _TOPICS:
            if t.group == group:
                lines.append(f"  {t.id.ljust(width)}{t.title}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"
