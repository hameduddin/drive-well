from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class Segment:
    length_km: float
    speed_kmh: float | None              # the router's typical free-flow speed
    speed_limit_kmh: float | None = None  # posted limit, when known (None also for "no limit")
    road_class: str = "unknown"           # motorway, trunk, primary, secondary, tertiary, unclassified, residential, service_other
    urban: bool = False
    country: str | None = None            # ISO 3166-1 alpha-2, upper case
    region: str | None = None             # e.g. "MA"
    leg: int = 0
    ferry: bool = False
    truck_speed_kmh: float | None = None
    structure: bool = False               # a bridge or tunnel: the ground there isn't the road

    @property
    def motorway(self) -> bool:
        return self.road_class in ("motorway", "trunk")

    def scaled(self, factor: float) -> "Segment":
        from dataclasses import replace
        return replace(self, length_km=self.length_km * factor)


@dataclass
class Route:
    distance_m: float
    duration_s: float
    legs: list[tuple[float, float]]
    segments: list[Segment]
    geometry: list[list[float]] | None = None   # [[lon, lat], ...]
    router: str = ""
    notes: list[str] = field(default_factory=list)
    leg_shapes: list[list[list[float]]] = field(default_factory=list)   # the geometry of each leg
    detailed: bool = False                      # segments come from the map's roads, with limits, borders and ferries
    tolls: list[bool] = field(default_factory=list)   # per leg: some of it has a toll
    heights: list[tuple[float, float]] | None = None  # (km along the geometry, metres), when already looked up


@dataclass(frozen=True)
class TruckSpec:
    height_m: float | None = None
    width_m: float | None = None
    length_m: float | None = None
    weight_t: float | None = None
    axles: int | None = None
