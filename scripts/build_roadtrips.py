"""Build and validate Drive Well's compressed Road Trips Library (`drivewell/data/roadtrips.json.gz`).

Examples:
    python3 scripts/build_roadtrips.py
    python3 scripts/build_roadtrips.py --inputs scripts/roadtrips_part1.json scripts/roadtrips_part2.json \\
        --write-catalog scripts/roadtrips_catalog.json
    python3 scripts/build_roadtrips.py --inputs scripts/roadtrips_part1.json --skip-ref-check --check-only
"""

from __future__ import annotations

import argparse
import gzip
import json
import re
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from drivewell import roadtrips

DEFAULT_CATALOG = ROOT / "scripts" / "roadtrips_catalog.json"
DEFAULT_OUTPUT = ROOT / "drivewell" / "data" / "roadtrips.json.gz"

_COUNTY_RE = re.compile(r"\bcounty\b", re.IGNORECASE)
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _normalize_trip(trip: dict) -> dict:
    """Return a canonically ordered copy of a validated trip dict."""
    stops = []
    for stop in trip["stops"]:
        entry = {"place": stop["place"].strip(), "at": stop["at"].strip()}
        if stop.get("time") is not None:
            entry["time"] = stop["time"].strip()
        stops.append(entry)

    default_prices = trip["default_prices"]
    if isinstance(default_prices, dict):
        default_prices = {
            cc: {
                "price": float(spec["price"]) if isinstance(spec["price"], float) else spec["price"],
                "unit": spec["unit"],
                "currency": spec["currency"],
            }
            for cc, spec in sorted(default_prices.items())
        }

    out = {
        "id": trip["id"],
        "title": trip["title"].strip(),
        "mode": str(trip.get("mode") or "driving"),
        "region": trip["region"],
        "countries": list(trip["countries"]),
        "stops": stops,
        "round_trip": bool(trip["round_trip"]),
        "distance_km": trip["distance_km"],
        "days": [int(trip["days"][0]), int(trip["days"][1])],
        "best_seasons": list(trip["best_seasons"]),
        "suggested_month": int(trip["suggested_month"]),
        "seasonal_notes": trip["seasonal_notes"].strip(),
        "themes": list(trip["themes"]),
        "ev_readiness": trip["ev_readiness"],
        "rating": float(trip["rating"]),
        "designation": trip["designation"].strip(),
        "summary": trip["summary"].strip(),
        "photo_query": trip["photo_query"].strip(),
        "source_ref": list(trip["source_ref"]),
        "default_prices": default_prices,
    }
    special_links = trip.get("special_links")
    if isinstance(special_links, list) and special_links:
        out["special_links"] = [
            {"label": item["label"].strip(), "url": item["url"].strip()}
            for item in special_links
        ]
    return out


def load_inputs(paths: list[Path]) -> tuple[list[dict], str | None]:
    """Read one or more JSON catalog/part files and merge their trips lists."""
    merged: list[dict] = []
    latest_updated: str | None = None

    for path in paths:
        if not path.exists():
            raise FileNotFoundError(f"input file not found: {path}")
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise ValueError(f"{path}: invalid JSON ({exc.msg} at line {exc.lineno})") from None
        trips = raw.get("trips") if isinstance(raw, dict) else None
        if type(trips) is not list:
            raise ValueError(f"{path}: expected a JSON object with a 'trips' list")
        file_updated = raw.get("updated")
        if isinstance(file_updated, str) and _DATE_RE.fullmatch(file_updated) and (
            latest_updated is None or file_updated > latest_updated
        ):
            latest_updated = file_updated
        merged.extend(trips)

    return merged, latest_updated


def write_gzip(catalog: dict, output_path: Path) -> bytes:
    """Write a deterministic, reproducible gzip-compressed JSON catalog (mtime=0, filename='')."""
    payload = json.dumps(catalog, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("wb") as raw_fh, gzip.GzipFile(
        filename="", mode="wb", fileobj=raw_fh, compresslevel=9, mtime=0
    ) as gz:
        gz.write(payload)
    return output_path.read_bytes()


def write_catalog_json(catalog: dict, catalog_path: Path) -> None:
    """Write the merged canonical JSON catalog in human-readable form."""
    catalog_path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(catalog, ensure_ascii=False, indent=2) + "\n"
    catalog_path.write_text(text, encoding="utf-8")


def build(
    inputs: list[Path],
    output: Path = DEFAULT_OUTPUT,
    *,
    write_catalog: Path | None = None,
    updated: str | None = None,
    skip_ref_check: bool = False,
    check_only: bool = False,
    known_refs: set[str] | frozenset[str] | dict[str, object] | None = None,
) -> dict:
    """Load, validate, sort, and write the Road Trips Library catalog."""
    raw_trips, input_updated = load_inputs(inputs)

    if updated is not None:
        if not _DATE_RE.fullmatch(updated):
            raise ValueError(f"--updated '{updated}' must be a YYYY-MM-DD date")
        date.fromisoformat(updated)
        catalog_updated = updated
    else:
        catalog_updated = input_updated or date.today().isoformat()

    candidate = {
        "version": roadtrips.CATALOG_VERSION,
        "updated": catalog_updated,
        "trips": raw_trips,
    }
    errors = roadtrips.validate_catalog(
        candidate,
        known_refs=known_refs,
        check_refs=not skip_ref_check,
    )
    if errors:
        bullet_list = "\n".join(f"  - {e}" for e in errors)
        raise ValueError(f"road trips validation failed ({len(errors)} error(s)):\n{bullet_list}")

    trips = [_normalize_trip(t) for t in raw_trips]
    trips.sort(key=lambda t: (-float(t["rating"]), t["region"], t["id"]))

    for trip in trips:
        for stop in trip["stops"]:
            if _COUNTY_RE.search(stop["place"]):
                print(
                    f"warning: {trip['id']} stop mentions 'County': {stop['place']}",
                    file=sys.stderr,
                )

    catalog = {
        "version": roadtrips.CATALOG_VERSION,
        "updated": catalog_updated,
        "trips": trips,
    }

    if not check_only:
        if write_catalog is not None:
            write_catalog_json(catalog, write_catalog)
        write_gzip(catalog, output)

    return catalog


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument(
        "--inputs",
        nargs="+",
        type=Path,
        default=[DEFAULT_CATALOG],
        help=f"Input JSON file(s) containing a 'trips' list (default: {DEFAULT_CATALOG.relative_to(ROOT)})",
    )
    p.add_argument(
        "--output",
        "-o",
        type=Path,
        default=DEFAULT_OUTPUT,
        help=f"Compressed output .json.gz path (default: {DEFAULT_OUTPUT.relative_to(ROOT)})",
    )
    p.add_argument(
        "--write-catalog",
        type=Path,
        default=None,
        help="Optional path to write the merged canonical JSON catalog",
    )
    p.add_argument(
        "--updated",
        default=None,
        help="Override catalog updated date (YYYY-MM-DD); defaults to input date or today",
    )
    p.add_argument(
        "--skip-ref-check",
        action="store_true",
        help="Skip verifying source_ref IDs against drivewell.references.REFERENCES (for dry runs)",
    )
    p.add_argument(
        "--check-only",
        action="store_true",
        help="Validate inputs without writing output files",
    )
    return p


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        catalog = build(
            args.inputs,
            args.output,
            write_catalog=args.write_catalog,
            updated=args.updated,
            skip_ref_check=args.skip_ref_check,
            check_only=args.check_only,
        )
    except (FileNotFoundError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    count = len(catalog["trips"])
    regions = len({t["region"] for t in catalog["trips"]})
    if args.check_only:
        print(f"OK: validated {count} road trips across {regions} regions (updated {catalog['updated']})")
    else:
        size_kb = args.output.stat().st_size / 1024
        extra = f", catalog -> {args.write_catalog}" if args.write_catalog else ""
        print(
            f"Built {args.output}: {count} road trips across {regions} regions "
            f"(updated {catalog['updated']}, {size_kb:.1f} KiB{extra})"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
