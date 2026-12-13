"""Errors and notes for the web page: which field they belong to, and the same thing said without command-line options.

Code that reads a setting does it inside `with about("max_speed"):`. An error raised in there then knows its field, by the
name of the option; the command line and the MCP server show the error's own text as before."""

from __future__ import annotations

import re
from contextlib import contextmanager


def fault(e: Exception, **where) -> Exception:
    """The same error, knowing more about where it belongs. What it knows already stays."""
    e.about = {**where, **getattr(e, "about", {})}
    return e


@contextmanager
def about(field: str | None = None, **where):
    """`where`: stop (its place in the list, from 0), fill (the same for fill-ups), place (of a price), car (its place in a comparison)."""
    try:
        yield
    except Exception as e:
        fault(e, **({"field": field} if field else {}), **where)
        raise


class Note(str):
    """A note that asks for something: a figure to enter or check in `field`, or another try (`retry`)."""
    field: str | None
    retry: bool
    place: str | None

    def __new__(cls, text: str, field: str | None = None, retry: bool = False, place: str | None = None):
        out = super().__new__(cls, text)
        out.field, out.retry, out.place = field, retry, place
        return out


# ---- in the page's words

WORDS = {"price": "your own price", "price-for": "a price for that country", "charge-price": "your own charging price", "temp": "the temperature", "depart": "a departure time",
         "cold-starts": "cold engine starts", "car": "the car's name",
         "mpg": "your own fuel economy", "l100km": "your own fuel economy", "kwh100km": "your own figure", "no-ferries": "no ferries"}
SERVICES = {"nominatim": "address search", "photon": "address suggestions", "valhalla": "route service", "osrm": "route service",
            "openrouteservice": "route and address service", "heigit.org": "route and address service", "eia.gov": "US price source",
            "energy.ec.europa.eu": "EU price source", "eurostat": "EU electricity price source", "ec.europa.eu": "EU electricity price source", "gov.uk": "UK price source",
            "statcan": "Canadian price source", "fuelwatch": "Western Australian price source", "frankfurter": "exchange-rate service",
            "open-meteo": "weather service", "overpass": "station map", "nextgis": "station map", "fueleconomy.gov": "car ratings service"}
TECHNICAL = re.compile(r"--[a-z]|'(drivewell|tripfuel) |answered HTTP|could not (reach|connect)|did not answer|dropped the connection|not JSON|Errno|^(valhalla|osrm|ors): |(?i:no overpass server answered|no elements in the answer|nextgis)")


def service(text: str) -> str | None:
    """The service an error text is about, in plain words."""
    return next((name for key, name in SERVICES.items() if key in text.lower()), None)


def _without_asides(text: str) -> str:
    """Leaves out the brackets that only matter to someone at the command line, or who runs the server."""
    out, at = "", 0
    while at < len(text):
        if text[at] == "(":
            depth, end = 0, at
            for end in range(at, len(text)):
                depth += {"(": 1, ")": -1}.get(text[end], 0)
                if not depth:
                    break
            inside = text[at + 1:end]
            if depth or TECHNICAL.search(inside):
                tail = text[at + 1:end + (1 if depth else 0)].rstrip()
                out = out.rstrip()
                rest = text[end + 1:]
                if tail.endswith(".") and not out.endswith((".", "!", "?")) and not rest.lstrip().startswith((".", "!", "?")):
                    out += "."
                at = end + 1
                continue
            out, at = out + text[at:end + 1], end + 1
            continue
        out, at = out + text[at], at + 1
    return out


def plain(text: str) -> str:
    """An error or a note without options like --price."""
    text = re.sub(r"^--[\w-]+ '([^']*)': ", r"'\1': ", str(text))
    text = _without_asides(text)
    text = re.sub(r";\s*see\s+'(?:drivewell|tripfuel)\s+[^']*'", "", text)
    text = text.replace(" or pass --units", "")
    text = re.sub(r"\s+(with|by using|under) --[\w-]+", "", text)
    text = re.sub(r"--([a-z][\w-]*)", lambda m: WORDS.get(m[1], m[1].replace("-", " ")), text)
    return text[:1].upper() + text[1:]


def describe(e: Exception) -> dict:
    """What the page needs to know about an error: {"error": text, "kind": "input", "no_route" or "retry", "field", ...}"""
    from .http import FetchError
    more = dict(getattr(e, "about", {}))
    short = more.pop("short", None)
    if isinstance(e, FetchError) or more.get("kind") == "retry":
        what = service(str(e))
        return {**more, "error": short or f"The {what or 'online service this needs'} isn't answering. What you entered is fine: try again in a minute.",
                "kind": "retry", "detail": str(e)}
    return {"kind": "input", **more, "error": short or plain(str(e))}
