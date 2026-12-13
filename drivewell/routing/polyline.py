"""Google encoded polylines (Valhalla uses precision 6)."""

from __future__ import annotations


def decode(text: str, precision: int = 6) -> list[list[float]]:
    """-> [[lon, lat], ...]"""
    factor = 10 ** precision
    coords, index, lat, lon = [], 0, 0, 0
    n = len(text)
    while index < n:
        deltas = []
        for _ in range(2):
            shift = result = 0
            while True:
                if index >= n:
                    raise ValueError("truncated polyline")
                b = ord(text[index]) - 63
                if b < 0:
                    raise ValueError("invalid polyline character")
                index += 1
                result |= (b & 0x1F) << shift
                shift += 5
                if b < 0x20:
                    break
            deltas.append(~(result >> 1) if result & 1 else result >> 1)
        lat += deltas[0]
        lon += deltas[1]
        coords.append([lon / factor, lat / factor])
    return coords


def encode(coords: list[list[float]], precision: int = 6) -> str:
    """[[lon, lat], ...] -> text"""
    factor = 10 ** precision
    out, prev_lat, prev_lon = [], 0, 0
    for lon, lat in coords:
        ilat, ilon = round(lat * factor), round(lon * factor)
        for delta in (ilat - prev_lat, ilon - prev_lon):
            value = ~(delta << 1) if delta < 0 else delta << 1
            while value >= 0x20:
                out.append(chr((0x20 | (value & 0x1F)) + 63))
                value >>= 5
            out.append(chr(value + 63))
        prev_lat, prev_lon = ilat, ilon
    return "".join(out)
