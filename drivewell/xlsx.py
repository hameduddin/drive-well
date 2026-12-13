"""A minimal .xlsx reader (standard library only): the first sheet as rows of text, numbers or None."""

from __future__ import annotations

import io
import re
import zipfile
from datetime import date, timedelta
from xml.etree import ElementTree

NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
MAX_BYTES = 50_000_000      # refuse files that unpack to something unreasonable
MAX_CELLS = 200_000         # cap total cells per sheet to bound memory on sparse or giant sheets


def _part(book: zipfile.ZipFile, name: str) -> ElementTree.Element:
    if book.getinfo(name).file_size > MAX_BYTES:
        raise ValueError(f"{name} is too large")
    with book.open(name) as f:
        raw = f.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError(f"{name} is too large")
    if b"<!DOCTYPE" in raw.upper() or b"<!ENTITY" in raw.upper():      # spreadsheets never need one; entity tricks do
        raise ValueError(f"{name} isn't a plain spreadsheet part")
    return ElementTree.fromstring(raw)


def rows(data: bytes) -> list[list[str | float | None]]:
    """Raises ValueError when `data` isn't a readable spreadsheet."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as book:
            names = book.namelist()
            shared = []
            if "xl/sharedStrings.xml" in names:
                shared = ["".join(t.text or "" for t in item.iter(NS + "t")) for item in _part(book, "xl/sharedStrings.xml").iter(NS + "si")]
            sheets = sorted((n for n in names if re.fullmatch(r"xl/worksheets/sheet\d+\.xml", n)), key=lambda n: int(re.sub(r"\D", "", n)))
            if not sheets:
                raise ValueError("no sheet in the file")
            out, total_cells = [], 0
            for r in _part(book, sheets[0]).iter(NS + "row"):
                if total_cells >= MAX_CELLS:
                    raise ValueError("spreadsheet has too many cells")
                row = _row(r, shared, MAX_CELLS - total_cells)
                total_cells += max(1, len(row))
                out.append(row)
            return out
    except (zipfile.BadZipFile, ElementTree.ParseError, KeyError, IndexError) as e:
        raise ValueError(f"not a readable spreadsheet ({type(e).__name__})") from e


def _row(row: ElementTree.Element, shared: list[str], remaining: int = MAX_CELLS) -> list[str | float | None]:
    out: list[str | float | None] = []
    for cell in row.iter(NS + "c"):
        letters = re.match(r"[A-Z]+", cell.get("r") or "")
        if letters:
            col = 0
            for ch in letters.group():
                col = col * 26 + ord(ch) - 64
            if col > 16384:
                raise ValueError("bad cell reference")
            if col > remaining:
                raise ValueError("spreadsheet has too many cells")
            out += [None] * (col - 1 - len(out))
        if len(out) >= remaining:
            raise ValueError("spreadsheet has too many cells")
        value, kind = cell.find(NS + "v"), cell.get("t")
        if kind == "inlineStr":
            out.append("".join(t.text or "" for t in cell.iter(NS + "t")))
        elif value is None or value.text is None:
            out.append(None)
        elif kind == "s":
            out.append(shared[int(value.text)])
        elif kind in ("str", "e"):
            out.append(value.text)
        else:
            out.append(float(value.text))
    return out


def day(serial: float) -> date:
    """Excel's day number as a date."""
    return date(1899, 12, 30) + timedelta(days=int(serial))
