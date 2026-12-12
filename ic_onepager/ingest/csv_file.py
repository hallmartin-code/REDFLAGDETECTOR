"""CSV extraction. A cap table exported to CSV is one sheet with no formulas."""

from __future__ import annotations

import csv
import io
from pathlib import Path

from .index import ExtractedTable, Page, SourceDocument, SourceKind
from .xlsx import MAX_COLS, MAX_ROWS

_DELIMITERS = ",;\t|"
_UTF16_BOMS = (b"\xff\xfe", b"\xfe\xff")


def _decode(data: bytes) -> str:
    if data.startswith(_UTF16_BOMS):
        return data.decode("utf-16")
    if b"\x00" in data:
        raise ValueError("not a text file")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        # Excel's plain "CSV" export on Windows.
        return data.decode("cp1252", errors="replace")


def _delimiter(text: str) -> str:
    """The commonest candidate on the first line that has one; comma on a tie."""
    for line in text.splitlines():
        if any(d in line for d in _DELIMITERS):
            return max(_DELIMITERS, key=line.count)
    return ","


def extract_csv(path: Path, *, kind: SourceKind = "financial_model") -> SourceDocument:
    text = _decode(path.read_bytes())
    doc = SourceDocument(
        path=str(path), filename=path.name, kind=kind, ext=path.suffix.lower()
    )

    rows: list[tuple[str, ...]] = []
    lines: list[str] = []
    truncated = False
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=_delimiter(text))
    for row_no, raw in enumerate(reader, start=1):
        cells = [" ".join(c.split()) for c in raw]
        while cells and not cells[-1]:
            cells.pop()
        if not cells:
            continue
        if len(rows) >= MAX_ROWS:
            truncated = True
            break
        if len(cells) > MAX_COLS:
            truncated = True
            cells = cells[:MAX_COLS]
        rows.append(tuple(cells))
        lines.append(f"A{row_no}: " + " | ".join(cells))

    if not rows:
        return doc
    if truncated:
        doc.extraction_notes.append(
            f"only the first {MAX_ROWS} rows and {MAX_COLS} columns were read"
        )

    locator = path.stem
    table = ExtractedTable(
        source_file=path.name, locator=locator, rows=tuple(rows), title=locator
    )
    doc.pages.append(
        Page(
            source_file=path.name,
            page_number=1,
            locator=locator,
            kind=kind,
            raw_text="\n".join(lines),
            tables=(table,),
            text_is_table_serialization=True,
        )
    )
    return doc
