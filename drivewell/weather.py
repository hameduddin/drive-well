"""Temperature, wind and rain along a route from Open-Meteo (ref open-meteo): hour by hour once the start time is known.

- Start time up to about two weeks ahead (or within the last 12 weeks): hourly forecast / recent weather, taken at
  the place and hour the car gets there.
- Further ahead: the average of the same dates and hours in the last five years, from weather records (ref era5).
- Further back: the weather records for that date.
- No start time: today's average temperature at each place.
Free without a key for non-commercial use. Coordinates are rounded to about 1 km before they are sent, and answers
are kept in memory only.
"""

from __future__ import annotations

import math
import threading
import time
from bisect import bisect_right
from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone, tzinfo

from . import http

FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
ARCHIVE_URL = "https://archive-api.open-meteo.com/v1/archive"
SPACING_KM = 40.0
MAX_POINTS = 50
FORECAST_DAYS, PAST_DAYS = 15, 85   # the service allows 16 days including today, and 92 past days
TYPICAL_YEARS = 5
ARCHIVE_DELAY_DAYS = 10             # recent days may still be missing from the records
KEEP_S = 3600
MAX_MEMORY = 256
_mem_lock = threading.Lock()
_memory: OrderedDict[tuple, tuple[float, list]] = OrderedDict()


@dataclass
class Place:
    km: float                       # along the trip
    lat: float
    lon: float
    hours: dict[int, float] = field(default_factory=dict)  # UTC epoch second of the full hour -> Celsius
    tz: tzinfo = timezone.utc
    sky: dict[int, tuple[float, float, float]] = field(default_factory=dict)  # hour -> wind from east, from north (m/s), rain (mm)


@dataclass(frozen=True)
class Sky:
    from_east_ms: float
    from_north_ms: float
    rain_mm: float     # in the hour

    def headwind_ms(self, heading: float) -> float:
        """Wind against a car driving this way (radians from north); negative = from behind."""
        return self.from_east_ms * math.sin(heading) + self.from_north_ms * math.cos(heading)

    @property
    def speed_ms(self) -> float:
        return math.hypot(self.from_east_ms, self.from_north_ms)


@dataclass
class Weather:
    places: list[Place]
    start: float | None             # epoch seconds at departure; None = no start time, use daily averages
    kind: str                       # "forecast", "past", "typical" or "today"
    years: tuple[int, int] | None = None
    records: bool = False           # from the weather records rather than the forecast service

    def at(self, km: float, elapsed_h: float) -> float:
        """Temperature (Celsius) at this point of the trip, this long after setting off."""
        i = bisect_right([p.km for p in self.places], km)
        before, after = self.places[max(i - 1, 0)], self.places[min(i, len(self.places) - 1)]
        a, b = self._of(before, elapsed_h), self._of(after, elapsed_h)
        gap = after.km - before.km
        return a if gap <= 0 else a + (b - a) * min(max((km - before.km) / gap, 0.0), 1.0)

    def _of(self, place: Place, elapsed_h: float) -> float:
        if self.start is None:
            return sum(place.hours.values()) / len(place.hours)
        t = self.start + elapsed_h * 3600
        first, last = min(place.hours), max(place.hours)
        t = min(max(t, first), last)
        lo = int(t // 3600 * 3600)
        a, b = _near(place.hours, lo), _near(place.hours, lo + 3600)
        return a + (b - a) * (t - lo) / 3600

    def sky(self, km: float, elapsed_h: float) -> Sky | None:
        """Wind and rain at the nearest place and hour."""
        place = min(self.places, key=lambda p: abs(p.km - km))
        if not place.sky:
            return None
        if self.start is None:
            rows = list(place.sky.values())
            return Sky(*(sum(r[i] for r in rows) / len(rows) for i in range(3)))
        return Sky(*_near(place.sky, int((self.start + elapsed_h * 3600) // 3600 * 3600)))

    def covers(self, elapsed_h: float) -> bool:
        return self.start is None or all(max(p.hours) >= self.start + elapsed_h * 3600 for p in self.places)

    def local_time(self, km: float, elapsed_h: float) -> datetime | None:
        """Clock time where the car is at that moment."""
        if self.start is None:
            return None
        nearest = min(self.places, key=lambda p: abs(p.km - km))
        return datetime.fromtimestamp(self.start + elapsed_h * 3600, nearest.tz)

    def describe(self) -> str:
        return {"forecast": "hourly forecast along the way", "past": "that day's weather along the way, hour by hour",
                "today": "today's average along the way",
                "typical": "typical for these dates and hours, {}-{} average".format(*(self.years or ("", "")))}[self.kind]


def _near(hours: dict, t: int):
    return hours[t] if t in hours else hours[min(hours, key=lambda h: abs(h - t))]


def route_places(geometry: list[list[float]], cum_km: list[float], total_km: float) -> list[Place]:
    """Points to ask about: the start, the end and one every 40 km or so ([lon, lat] geometry)."""
    scale = total_km / cum_km[-1] if cum_km[-1] else 1.0
    step = max(SPACING_KM, total_km / (MAX_POINTS - 1))
    out, due = [], 0.0
    for (lon, lat), km in zip(geometry, cum_km):
        if km * scale >= due:
            out.append(Place(km * scale, lat, lon))
            due = km * scale + step
    if total_km - out[-1].km > 1.0:
        out.append(Place(total_km, geometry[-1][1], geometry[-1][0]))
    return out


def look_up(places: list[Place], depart: datetime | None, hours: float, today: date | None = None) -> Weather:
    """Fetch temperatures for a trip that sets off at `depart` (local time at the start) and lasts about `hours`."""
    today = today or date.today()
    if depart is None:
        _load(places, FORECAST_URL, today, today)
        return Weather(places, None, "today")
    first, last = depart.date() - timedelta(days=1), (depart + timedelta(hours=hours)).date() + timedelta(days=1)
    years, records = None, True
    if first >= today - timedelta(days=PAST_DAYS) and last <= today + timedelta(days=FORECAST_DAYS):
        _load(places, FORECAST_URL, first, last)
        kind, records = ("past" if last < today else "forecast"), False
    elif last < today:
        _load(places, ARCHIVE_URL, first, last)
        kind = "past"
    else:
        years = _load_typical(places, first, last, today)
        kind = "typical"
    start = (depart if depart.tzinfo else depart.replace(tzinfo=places[0].tz)).timestamp()
    return Weather(places, start, kind, years, records)


def usual(places: list[Place], depart: datetime | None, start: datetime, hours: float, today: date | None = None) -> Weather:
    """What's normal at these places for the trip's dates: the average of recent years. `depart` None: the whole day's mean."""
    first, last = start.date() - timedelta(days=1), (start + timedelta(hours=hours)).date() + timedelta(days=1)
    if depart is None:
        first = last = start.date()
    years = _load_typical(places, first, last, today or date.today())
    at = None if depart is None else (depart if depart.tzinfo else depart.replace(tzinfo=places[0].tz)).timestamp()
    return Weather(places, at, "typical", years, True)


def _load_typical(places: list[Place], first: date, last: date, today: date) -> tuple[int, int]:
    sums: list[dict[int, list[float]]] = [{} for _ in places]
    skies: list[dict[int, list[tuple]]] = [{} for _ in places]
    used, year = [], first.year
    while len(used) < TYPICAL_YEARS:
        year -= 1
        shifted = _same_day(first, year)
        shift = (first - shifted).days
        if last - timedelta(days=shift) > today - timedelta(days=ARCHIVE_DELAY_DAYS):
            continue
        _load(places, ARCHIVE_URL, shifted, last - timedelta(days=shift))
        used.append(year)
        for total, p in zip(sums, places):
            for t, c in p.hours.items():
                total.setdefault(t + shift * 86400, []).append(c)
        for total, p in zip(skies, places):
            for t, s in p.sky.items():
                total.setdefault(t + shift * 86400, []).append(s)
    for total, p in zip(skies, places):
        p.sky = {t: tuple(sum(x) / len(x) for x in zip(*rows)) for t, rows in total.items()}
    for total, p in zip(sums, places):
        p.hours = {t: sum(v) / len(v) for t, v in total.items()}
    return min(used), max(used)


def _same_day(d: date, year: int) -> date:
    try:
        return d.replace(year=year)
    except ValueError:   # 29 February
        return d.replace(year=year, day=28)


def _load(places: list[Place], url: str, first: date, last: date) -> None:
    spots = list(dict.fromkeys((round(p.lat, 2), round(p.lon, 2)) for p in places))  # a round trip repeats places
    key = (url, tuple(spots), first, last)
    with _mem_lock:
        hit = _memory.get(key)
        if hit and time.time() - hit[0] < KEEP_S:
            _memory.move_to_end(key)
            rows = hit[1]
        else:
            rows = None
    if rows is None:
        try:
            data = http.get_json(url, {
                "latitude": ",".join(f"{lat:.2f}" for lat, _ in spots), "longitude": ",".join(f"{lon:.2f}" for _, lon in spots),
                "hourly": "temperature_2m,wind_speed_10m,wind_direction_10m,precipitation", "wind_speed_unit": "ms", "timeformat": "unixtime", "timezone": "auto",
                "start_date": first.isoformat(), "end_date": last.isoformat()}, timeout=30)
            rows = data if isinstance(data, list) else [data]   # one place comes back as a bare object
            if len(rows) != len(spots):
                raise http.FetchError("Open-Meteo answered for the wrong number of places")
            rows = [_read(r) for r in rows]
        except http.FetchError:
            if hit:
                rows = hit[1]
            else:
                raise
        else:
            with _mem_lock:
                _memory[key] = (time.time(), rows)
                _memory.move_to_end(key)
                while len(_memory) > MAX_MEMORY:
                    _memory.popitem(last=False)
    by_spot = dict(zip(spots, rows))
    for p in places:
        hours, p.tz, sky = by_spot[(round(p.lat, 2), round(p.lon, 2))]
        p.hours, p.sky = dict(hours), dict(sky)


def _read(row) -> tuple[dict[int, float], tzinfo, dict[int, tuple[float, float, float]]]:
    try:
        hourly = row["hourly"]
        hours = {int(t): float(c) for t, c in zip(hourly["time"], hourly["temperature_2m"]) if c is not None}
    except (TypeError, KeyError, ValueError, AttributeError):
        raise http.FetchError("Open-Meteo sent an answer without hourly temperatures") from None
    if not hours:
        raise http.FetchError("Open-Meteo has no temperatures for these dates")
    sky = {}
    try:
        for t, speed, direction, rain in zip(hourly["time"], hourly.get("wind_speed_10m") or (), hourly.get("wind_direction_10m") or (),
                                             hourly.get("precipitation") or ()):
            if None not in (speed, direction, rain):
                angle = math.radians(float(direction))     # where the wind comes from
                sky[int(t)] = (float(speed) * math.sin(angle), float(speed) * math.cos(angle), float(rain))
        zone = _zone(row)
    except (TypeError, KeyError, ValueError, AttributeError):
        raise http.FetchError("Open-Meteo sent malformed hourly weather data") from None
    return hours, zone, sky


def _zone(row: dict) -> tzinfo:
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(row["timezone"])
    except Exception:   # no time zone database on this machine: the fixed offset is off by an hour at most
        return timezone(timedelta(seconds=int(row.get("utc_offset_seconds") or 0)))


@dataclass
class SeasonalClimate:
    """5-year ERA5 monthly climatology (12 months x 24 local hours) along a route."""
    years: tuple[int, int]
    months: dict[int, Weather]      # month (1..12) -> Weather anchored to a 24h representative day
    tz: tzinfo


_seasonal_lock = threading.Lock()
_seasonal_cache: OrderedDict[tuple, tuple[float, SeasonalClimate]] = OrderedDict()
SEASONAL_KEEP_S = 86400


def _sample_spots(places: list[Place]) -> list[Place]:
    """Pick up to 3 deduplicated points (start, midpoint, end) for seasonal climatology."""
    if not places:
        return []
    chosen = [places[0]]
    if len(places) >= 3:
        chosen.append(places[len(places) // 2])
    if len(places) >= 2:
        chosen.append(places[-1])
    seen: set[tuple[float, float]] = set()
    out: list[Place] = []
    for p in chosen:
        key = (round(p.lat, 2), round(p.lon, 2))
        if key not in seen:
            seen.add(key)
            out.append(Place(p.km, p.lat, p.lon))
    return out


def seasonal_months(places: list[Place], today: date | None = None) -> SeasonalClimate:
    """Fetch 5-year ERA5 archive once per year (5 cached HTTP calls) and build 12 monthly 24-hour Weather profiles."""
    today = today or date.today()
    spots = _sample_spots(places)
    if not spots:
        raise http.FetchError("no route places to look up seasonal weather")
    end_year = today.year - 1 if (today - date(today.year, 1, 1)).days < 365 else today.year
    # Use the 5 most recent complete calendar years so every month 1..12 has full 5-year coverage
    if date(end_year, 12, 31) > today - timedelta(days=ARCHIVE_DELAY_DAYS):
        end_year -= 1
    years = [end_year - i for i in range(TYPICAL_YEARS - 1, -1, -1)]
    cache_key = (tuple((round(p.km, 1), round(p.lat, 2), round(p.lon, 2)) for p in spots), years[0], years[-1])
    with _seasonal_lock:
        hit = _seasonal_cache.get(cache_key)
        if hit and time.time() - hit[0] < SEASONAL_KEEP_S:
            _seasonal_cache.move_to_end(cache_key)
            return hit[1]

    # Accumulate (temp, east, north, rain) per (spot_idx, month 1..12, local_hour 0..23)
    temp_acc: list[dict[tuple[int, int], list[float]]] = [{} for _ in spots]
    sky_acc: list[dict[tuple[int, int], list[tuple[float, float, float]]]] = [{} for _ in spots]
    tz_out: tzinfo = timezone.utc
    for y in years:
        work = [Place(p.km, p.lat, p.lon) for p in spots]
        _load(work, ARCHIVE_URL, date(y, 1, 1), date(y, 12, 31))
        tz_out = work[0].tz
        for idx, p in enumerate(work):
            for ts, c in p.hours.items():
                dt = datetime.fromtimestamp(ts, p.tz)
                mk = (dt.month, dt.hour)
                temp_acc[idx].setdefault(mk, []).append(c)
                if ts in p.sky:
                    sky_acc[idx].setdefault(mk, []).append(p.sky[ts])

    # Build a synthetic 3-day Weather per month (anchored around 2026-MM-15) so any 24h departure + return fits cleanly
    ref_year = today.year
    months: dict[int, Weather] = {}
    for m in range(1, 13):
        anchor = date(ref_year, m, 15)
        m_places: list[Place] = []
        for idx, base in enumerate(spots):
            hours_map: dict[int, float] = {}
            sky_map: dict[int, tuple[float, float, float]] = {}
            for day_off in (-1, 0, 1):
                d = anchor + timedelta(days=day_off)
                for hr in range(24):
                    dt = datetime(d.year, d.month, d.day, hr, 0, tzinfo=tz_out)
                    ts = int(dt.timestamp())
                    tvals = temp_acc[idx].get((m, hr))
                    if tvals:
                        hours_map[ts] = sum(tvals) / len(tvals)
                    svals = sky_acc[idx].get((m, hr))
                    if svals:
                        sky_map[ts] = (
                            sum(x[0] for x in svals) / len(svals),
                            sum(x[1] for x in svals) / len(svals),
                            sum(x[2] for x in svals) / len(svals),
                        )
            m_places.append(Place(base.km, base.lat, base.lon, hours=hours_map, tz=tz_out, sky=sky_map))
        start_ts = datetime(ref_year, m, 15, 0, 0, tzinfo=tz_out).timestamp()
        months[m] = Weather(m_places, start_ts, "typical", (years[0], years[-1]), records=True)

    climate = SeasonalClimate((years[0], years[-1]), months, tz_out)
    with _seasonal_lock:
        _seasonal_cache[cache_key] = (time.time(), climate)
        _seasonal_cache.move_to_end(cache_key)
        while len(_seasonal_cache) > 64:
            _seasonal_cache.popitem(last=False)
    return climate


def weather_for_day(climate: SeasonalClimate, target_day: date, depart_h: int, depart_m: int) -> Weather:
    """Create a Weather object from a monthly climatology anchored to `target_day` at `depart_h:depart_m`."""
    base = climate.months[target_day.month]
    ref_day = date(datetime.fromtimestamp(base.start, climate.tz).year, target_day.month, 15)
    # Subtract UTC epoch timestamps (not PEP 495 same-zone wall-clock datetimes) to avoid 1 h shifts across DST
    target_ts = datetime(target_day.year, target_day.month, target_day.day, tzinfo=climate.tz).timestamp()
    ref_ts = datetime(ref_day.year, ref_day.month, ref_day.day, tzinfo=climate.tz).timestamp()
    shift_s = int(round(target_ts - ref_ts))
    shifted = [
        Place(p.km, p.lat, p.lon,
              hours={ts + shift_s: v for ts, v in p.hours.items()},
              tz=p.tz,
              sky={ts + shift_s: v for ts, v in p.sky.items()})
        for p in base.places
    ]
    start_ts = datetime(target_day.year, target_day.month, target_day.day, depart_h, depart_m, tzinfo=climate.tz).timestamp()
    return Weather(shifted, start_ts, "typical", climate.years, records=True)


def for_date_range(places: list[Place], first: date, last: date, today: date | None = None) -> tuple[list[Place], str, bool]:
    """Fetch forecast or ERA5 archive hourly weather for a date range (for specific calendar dates)."""
    today = today or date.today()
    spots = _sample_spots(places)
    if not spots:
        raise http.FetchError("no route places to look up weather")
    lo, hi = first - timedelta(days=1), last + timedelta(days=1)
    if lo >= today - timedelta(days=PAST_DAYS) and hi <= today + timedelta(days=FORECAST_DAYS):
        _load(spots, FORECAST_URL, lo, hi)
        return spots, ("past" if hi < today else "forecast"), False
    _load(spots, ARCHIVE_URL, lo, hi)
    return spots, "past", True
