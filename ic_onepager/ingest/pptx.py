"""PPTX extraction via python-pptx. Slide index is 1-based to match how a
reader cites a deck ("slide 7"), not how the library enumerates it.
"""

from __future__ import annotations

import logging
from pathlib import Path

from pptx import Presentation
from pptx.enum.shapes import MSO_SHAPE_TYPE

from .index import ExtractedTable, Page, SourceDocument, SourceKind

log = logging.getLogger(__name__)


def _shape_text(shape) -> str:
    """Text from a shape, recursing into groups. Tables handled separately."""
    parts: list[str] = []
    if shape.shape_type == MSO_SHAPE_TYPE.GROUP:
        for child in shape.shapes:
            nested = _shape_text(child)
            if nested:
                parts.append(nested)
        return "\n".join(parts)
    if getattr(shape, "has_text_frame", False):
        text = shape.text_frame.text.strip()
        if text:
            parts.append(text)
    return "\n".join(parts)


def _shape_tables(shape, source_file: str, locator: str) -> list[ExtractedTable]:
    tables: list[ExtractedTable] = []
    if shape.shape_type == MSO_SHAPE_TYPE.GROUP:
        for child in shape.shapes:
            tables.extend(_shape_tables(child, source_file, locator))
        return tables
    if getattr(shape, "has_table", False):
        rows = tuple(
            tuple(cell.text.replace("\n", " ").strip() for cell in row.cells)
            for row in shape.table.rows
        )
        rows = tuple(r for r in rows if any(r))
        if rows:
            tables.append(
                ExtractedTable(
                    source_file=source_file,
                    locator=locator,
                    rows=rows,
                    title=(shape.name or None),
                )
            )
    return tables


def extract_pptx(
    path: Path,
    *,
    kind: SourceKind = "deck",
    converted_from: str | None = None,
) -> SourceDocument:
    doc = SourceDocument(
        path=str(path),
        filename=(Path(converted_from).name if converted_from else path.name),
        kind=kind,
        ext=(Path(converted_from).suffix.lower() if converted_from else path.suffix.lower()),
        converted_from=converted_from,
    )
    prs = Presentation(str(path))

    for i, slide in enumerate(prs.slides, start=1):
        locator = f"slide {i}"
        text_parts: list[str] = []
        tables: list[ExtractedTable] = []

        for shape in slide.shapes:
            try:
                text = _shape_text(shape)
            except Exception as exc:
                text = ""
                doc.extraction_notes.append(f"{locator}: shape text failed ({exc})")
            if text:
                text_parts.append(text)
            try:
                tables.extend(_shape_tables(shape, doc.filename, locator))
            except Exception as exc:
                doc.extraction_notes.append(f"{locator}: table read failed ({exc})")

        notes = ""
        if slide.has_notes_slide:
            try:
                notes = (slide.notes_slide.notes_text_frame.text or "").strip()
            except Exception:
                notes = ""

        doc.pages.append(
            Page(
                source_file=doc.filename,
                page_number=i,
                locator=locator,
                kind=kind,
                raw_text="\n".join(text_parts),
                notes=notes,
                tables=tuple(tables),
            )
        )
    return doc


def convert_ppt_to_pptx(path: Path, workdir: Path) -> Path:
    """Convert legacy .ppt via headless LibreOffice.

    Raises RuntimeError with an actionable message when soffice is unavailable —
    silently producing an empty deck would be worse than failing.
    """
    import shutil
    import subprocess

    soffice = shutil.which("soffice") or shutil.which("libreoffice")
    if soffice is None:
        for candidate in (
            r"C:\Program Files\LibreOffice\program\soffice.exe",
            r"C:\Program Files (x86)\LibreOffice\program\soffice.exe",
            "/usr/bin/soffice",
            "/Applications/LibreOffice.app/Contents/MacOS/soffice",
        ):
            if Path(candidate).exists():
                soffice = candidate
                break
    if soffice is None:
        raise RuntimeError(
            "Legacy .ppt requires LibreOffice to convert to .pptx, and no "
            "'soffice' binary was found on PATH or in the standard install "
            "locations. Install LibreOffice, or convert the file to .pptx or "
            ".pdf yourself and re-run."
        )

    workdir.mkdir(parents=True, exist_ok=True)
    proc = subprocess.run(
        [soffice, "--headless", "--convert-to", "pptx", "--outdir", str(workdir), str(path)],
        capture_output=True,
        text=True,
        timeout=180,
    )
    out = workdir / (path.stem + ".pptx")
    if proc.returncode != 0 or not out.exists():
        raise RuntimeError(
            f"LibreOffice failed to convert {path.name} "
            f"(exit {proc.returncode}): {proc.stderr.strip() or proc.stdout.strip()}"
        )
    return out
