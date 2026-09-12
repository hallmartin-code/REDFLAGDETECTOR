"""PDF extraction via pdfplumber. Never pypdf: we need layout and word boxes."""

from __future__ import annotations

import logging
from pathlib import Path

import pdfplumber

from .index import ExtractedTable, Page, SourceDocument, SourceKind

log = logging.getLogger(__name__)

# Below this many characters a page is treated as image-only and handed to OCR.
OCR_CHAR_THRESHOLD = 40


def _clean_cell(value: object) -> str:
    if value is None:
        return ""
    return str(value).replace("\n", " ").strip()


def extract_pdf(
    path: Path,
    *,
    kind: SourceKind = "deck",
    allow_ocr: bool = True,
) -> SourceDocument:
    doc = SourceDocument(
        path=str(path),
        filename=path.name,
        kind=kind,
        ext=path.suffix.lower(),
    )
    ocr_candidates: list[int] = []

    with pdfplumber.open(str(path)) as pdf:
        for i, page in enumerate(pdf.pages, start=1):
            text = page.extract_text() or ""

            tables: list[ExtractedTable] = []
            try:
                raw_tables = page.extract_tables() or []
            except Exception as exc:  # pdfplumber can throw on malformed table geometry
                raw_tables = []
                doc.extraction_notes.append(f"p. {i}: table extraction failed ({exc})")

            for t_idx, raw in enumerate(raw_tables, start=1):
                rows = tuple(
                    tuple(_clean_cell(c) for c in row)
                    for row in raw
                    if any(_clean_cell(c) for c in row)
                )
                if not rows:
                    continue
                tables.append(
                    ExtractedTable(
                        source_file=path.name,
                        locator=f"p. {i}",
                        rows=rows,
                        title=f"table {t_idx}",
                    )
                )

            page_obj = Page(
                source_file=path.name,
                page_number=i,
                locator=f"p. {i}",
                kind=kind,
                raw_text=text,
                tables=tuple(tables),
            )
            if page_obj.char_count < OCR_CHAR_THRESHOLD and not tables:
                ocr_candidates.append(i)
            doc.pages.append(page_obj)

    if ocr_candidates:
        if allow_ocr:
            _apply_ocr(doc, ocr_candidates)
        else:
            doc.extraction_notes.append(
                f"{len(ocr_candidates)} low-text page(s) not OCR'd (--no-ocr): "
                f"{ocr_candidates}"
            )
    return doc


def _apply_ocr(doc: SourceDocument, page_numbers: list[int]) -> None:
    """Replace low-text pages with OCR output where OCR is available."""
    from .ocr import OCRUnavailable, ocr_pdf_pages

    try:
        results = ocr_pdf_pages(Path(doc.path), page_numbers)
    except OCRUnavailable as exc:
        doc.extraction_notes.append(
            f"{len(page_numbers)} low-text page(s) could not be OCR'd: {exc}. "
            f"Pages {page_numbers} contribute no text."
        )
        return

    by_number = {p.page_number: idx for idx, p in enumerate(doc.pages)}
    for number, text in results.items():
        idx = by_number.get(number)
        if idx is None:
            continue
        old = doc.pages[idx]
        doc.pages[idx] = Page(
            source_file=old.source_file,
            page_number=old.page_number,
            locator=old.locator,
            kind=old.kind,
            raw_text=text,
            ocr_used=True,
            notes=old.notes,
            tables=old.tables,
            text_is_table_serialization=old.text_is_table_serialization,
        )
    doc.extraction_notes.append(f"OCR applied to pages {sorted(results)}")
