"""Build a model.Economy from a listed vehicle, a preset or a figure the user gives."""

from __future__ import annotations

from dataclasses import replace

from . import charging, fuels, presets
from .model import Economy
from .trouble import fault
from .units import KM_PER_MI, mpg_to_l100km
from .vehicles import Vehicle

L_PER_100KM_PER_IMP_MPG = 282.480936  # L/100km = 282.48 / imperial MPG
# Typical operating weight (kg) and tank (L) by class; used when the vehicle doesn't say.
CLASS_DEFAULTS = {"car": (1450, 50.0), "suv": (1900, 65.0), "pickup": (2300, 95.0), "van": (2100, 80.0)}
EV_BATTERY_KWH = 60.0
BIKE_GLYCOGEN_KCAL = 1500.0


def classify(vclass: str) -> str:
    v = vclass.lower()
    if "pick-up" in v or "pickup" in v:
        return "pickup"
    if "sport utility" in v:
        return "suv"
    if "van" in v or "special purpose" in v:
        return "van"
    return "car"


def rating_source(year: int) -> str:
    """EPA changed how it turns lab results into ratings in 1985 and 2008. All ratings used here are on the 2008 basis."""
    if year < 1984:
        return "EPA rating, converted from the original lab results to today's test method"
    if year < 2008:
        return "EPA rating, restated by EPA to today's test method (the original window sticker was higher)"
    return "EPA rating"


WORLD_REFS = {"Canada": ("nrcan-ratings",), "Europe": ("eea-cars", "eu-to-epa"), "UK": ("vca-cars", "eu-to-epa"), "worldwide": ("open-ev-cars", "eu-to-epa")}


def world_source(v: Vehicle, *, electric: bool = False) -> str:
    """The published figure, which test it comes from, and what was done to it."""
    if electric and not v.is_ev:
        if v.market == "Canada":
            return "Canadian government electric rating; same test method as EPA's"
        what = {"Europe": f"average European electric rating ({v.test} test)",
                "UK": f"UK government electric rating ({v.test} test)",
                "worldwide": "rough electric figure from the battery's size and WLTP range"}[v.market]
        return f"{what}, converted to match EPA's test method"
    figure = f"{v.rated:.3g} {'kWh' if v.is_ev else 'L'}/100 km"
    if v.market == "Canada":
        return f"Canadian government rating, {figure}; same test method as EPA's"
    what = {"Europe": f"average European rating of the cars sold, {figure} ({v.test} test)", "UK": f"UK government rating, {figure} ({v.test} test)",
            "worldwide": f"rough figure from the battery's size and WLTP range, {figure}"}[v.market]
    return f"{what}, multiplied by {v.converted / v.rated:.2f} to match EPA's test method"


def from_vehicle(v: Vehicle) -> Economy:
    if not v.is_ev and v.fuel_type not in fuels.EPA_FUEL:
        raise fault(ValueError(f"the {v.label()} runs on {v.fuel_type.lower() or 'a fuel'} that Drive Well can't price; "
                         "only gasoline, diesel, gas (CNG) and electric vehicles are supported"), field="car")
    cls = {"suv": "suv", "van": "van", "truck": "pickup"}.get(v.body, "car") if v.market else classify(v.vclass)
    weight, tank = CLASS_DEFAULTS[cls]
    weight = v.weight_kg or weight
    source = world_source(v) if v.market else rating_source(v.year)
    if v.is_ev:
        conv = lambda x: x / KM_PER_MI if x else None  # kWh/100 mi -> kWh/100 km
        city, hwy, comb = conv(v.kwh_per_100mi_city), conv(v.kwh_per_100mi_highway), conv(v.kwh_per_100mi_combined)
        kind, fuel = "electric", "electricity"
        tank = (v.range_mi * v.kwh_per_100mi_combined / 100) if v.range_mi and v.kwh_per_100mi_combined else None
    else:
        conv = lambda x: mpg_to_l100km(x) if x else None
        city, hwy, comb = conv(v.mpg_city), conv(v.mpg_highway), conv(v.mpg_combined)
        kind, fuel = "fuel", fuels.EPA_FUEL.get(v.fuel_type, "regular")
    if not any((city, hwy, comb)):
        raise ValueError(f"there are no consumption figures for the {v.label()}; give your own figure instead")
    if comb is None:
        comb = 0.55 * (city or hwy) + 0.45 * (hwy or city)
    split = v.split
    if city is None or hwy is None:
        c, h = Economy.split_combined(comb, electric=v.is_ev)
        city, hwy, split = city or c, hwy or h, "type"
    if v.market:
        refs = WORLD_REFS[v.market]
    elif v.year < 1984:
        refs = ("epa-1978-1983", "epa-label-method")
    else:
        refs = (("epa-copy-full", "epa-copy-newer") if v.copy_date else ("epa-fueleconomy",)) + (
            ("epa-label-method",) if v.year < 2008 else ())
    # EPA doesn't give tank sizes, so leave it unset for fuel: default_tank() then supplies a typical one, labelled as assumed
    plug, dc_kw = None, None
    if v.is_ev:
        dc_kw = charging.peak_kw(v.year, v.make, v.model, tank)
        refs += ("open-ev-data",) if dc_kw else ()
    elif v.kind == "Plug-in Hybrid" and v.kwh_per_100mi_combined and v.range_mi:
        e_comb = v.kwh_per_100mi_combined / KM_PER_MI
        c, h = Economy.split_combined(e_comb, electric=True)
        plug_source = world_source(v, electric=True) if v.market else source
        plug_split = "rated" if v.kwh_per_100mi_city and v.kwh_per_100mi_highway else "type"
        plug = Economy("electric", v.kwh_per_100mi_city / KM_PER_MI if v.kwh_per_100mi_city else c,
                       v.kwh_per_100mi_highway / KM_PER_MI if v.kwh_per_100mi_highway else h, e_comb, "electricity", cls, weight,
                       v.range_mi * v.kwh_per_100mi_combined / 100, source=plug_source, references=refs, split=plug_split, as_of=v.copy_date)
    return Economy(kind, city, hwy, comb, fuel, cls, weight, tank if v.is_ev else None, heavy=False,
                   hybrid=v.kind in ("Hybrid", "Plug-in Hybrid"), source=source, references=refs,
                   split=split, as_of=v.copy_date, dc_kw=dc_kw, plug=plug)


def from_preset(p: presets.Preset) -> Economy:
    if p.kind == "bicycle":
        per100 = (p.kcal_per_km or 22.0) * 100.0
        return Economy("bicycle", per100, per100, per100, p.fuel, p.id, p.weight_kg, p.tank_l, heavy=False,
                       source="typical human-powered cycling energy (22 kcal/km flat, 85 kg rider + bike)",
                       references=(p.reference, "bicycle-performance"))
    if p.kind == "electric":
        comb = p.kwh_per_100km or 8.0
        city, hwy = Economy.split_combined(comb, electric=True)
        refs = (p.reference,) if p.reference else ()
        return Economy("electric", city, hwy, comb, p.fuel, p.id, p.weight_kg, p.tank_l, heavy=p.heavy,
                       source=f"typical figure for this vehicle type ({p.id})",
                       references=refs, dc_kw=p.charge_kw,
                       two_wheeler=p.two_wheeler, motorway_ok=p.motorway_ok,
                       top_speed_kmh=p.top_speed_kmh, cda_m2=p.cda_m2)
    comb = mpg_to_l100km(p.mpg)
    city, hwy = Economy.split_combined(comb)
    refs = (p.reference,) if p.two_wheeler else (p.reference, "epa-hd-not-rated")
    return Economy("fuel", city, hwy, comb, p.fuel, p.id, p.weight_kg, p.tank_l, heavy=p.heavy,
                   source=f"typical figure for this vehicle type ({p.id})",
                   references=tuple(r for r in refs if r),
                   two_wheeler=p.two_wheeler, motorway_ok=p.motorway_ok,
                   top_speed_kmh=p.top_speed_kmh, cda_m2=p.cda_m2)


def manual(*, mpg: float | None = None, mpg_imp: float | None = None, l100km: float | None = None,
           kwh100km: float | None = None, fuel: str | None = None, vehicle_class: str = "car") -> Economy:
    given = {k: v for k, v in dict(mpg=mpg, mpg_imp=mpg_imp, l100km=l100km, kwh100km=kwh100km).items() if v is not None}
    if len(given) != 1:
        raise ValueError("give exactly one of MPG, imperial MPG, L/100 km or kWh/100 km")
    (unit, value), = given.items()
    if value <= 0:
        raise fault(ValueError("fuel economy must be a positive number"), field=unit)
    if unit == "kwh100km":
        comb, kind, fuel = value, "electric", "electricity"
        label = f"{value:g} kWh/100 km"
    else:
        comb = {"mpg": mpg_to_l100km, "mpg_imp": lambda x: L_PER_100KM_PER_IMP_MPG / x,
                "l100km": lambda x: x}[unit](value)
        kind, fuel = "fuel", fuel or "regular"
        label = {"mpg": f"{value:g} MPG", "mpg_imp": f"{value:g} MPG (imperial)", "l100km": f"{value:g} L/100 km"}[unit]
    city, hwy = Economy.split_combined(comb, electric=kind == "electric")
    weight = CLASS_DEFAULTS.get(vehicle_class, CLASS_DEFAULTS["car"])[0]
    return Economy(kind, city, hwy, comb, fuel, vehicle_class, weight, None, source=f"your figure, {label}")


def override(econ: Economy, figure: Economy) -> Economy:
    """Keep the vehicle (class, weight, fuel, tank) but use the user's combined figure."""
    if econ.kind == "bicycle":
        raise fault(ValueError("a bicycle is modelled in kcal of cyclist carbs, not MPG, L/100 km, or kWh/100 km; use --adjust or --vehicle-weight instead"), field="mpg")
    if econ.kind != figure.kind:
        raise fault(ValueError("that figure doesn't match the vehicle: use kWh/100 km for electric ones, MPG or L/100 km for others"), field="mpg")
    return replace(econ.with_combined(figure.combined, figure.source), split="type")


def default_tank(econ: Economy) -> float:
    if econ.tank:
        return econ.tank
    if econ.kind == "electric":
        return EV_BATTERY_KWH
    if econ.kind == "bicycle":
        return BIKE_GLYCOGEN_KCAL
    return CLASS_DEFAULTS.get(econ.vehicle_class, CLASS_DEFAULTS["car"])[1]
