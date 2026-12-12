"""Dispatch a file to the right extractor and assemble the ExtractionIndex."""

from __future__ import annotations

import logging
import re
from pathlib import Path

from .csv_file import extract_csv
from .docx_file import extract_docx
from .index import ExtractionIndex, SourceDocument, SourceKind
from .pdf import extract_pdf
from .pptx import convert_ppt_to_pptx, extract_pptx
from .xlsx import extract_xlsx

log = logging.getLogger(__name__)

DECK_EXTS = {".pdf", ".pptx", ".ppt"}
SHEET_EXTS = {".xlsx", ".xlsm", ".csv"}
TEXT_EXTS = {".docx"}
ARCHIVE_EXTS = {".zip"}

# What an extractor can turn into text.
DOCUMENT_EXTS = DECK_EXTS | SHEET_EXTS | TEXT_EXTS
# What a user may hand the app. An archive is expanded into DOCUMENT_EXTS
# first; extract_file never sees one.
SUPPORTED_EXTS = DOCUMENT_EXTS | ARCHIVE_EXTS


class UnreadableSource(RuntimeError):
    """The file exists but cannot be turned into text."""


# Filename hints used to type a supporting document. Deliberately conservative:
# an unrecognised file is "other", never guessed into a kind that would change
# how its evidence is weighted.
_KIND_HINTS: list[tuple[tuple[str, ...], SourceKind]] = [
    (("cap table", "captable", "cap_table", "ownership", "shareholder"), "cap_table"),
    (("term sheet", "termsheet", "safe", "convertible", "note purchase"), "term_sheet"),
    (("contract", "msa", "sow", "agreement", "loi", "order form"), "contract"),
    (("model", "forecast", "projection", "financials", "p&l", "pnl", "budget"), "financial_model"),
    (("metrics", "kpi", "cohort", "churn", "dashboard"), "metrics"),
    (("market", "tam", "industry", "research"), "market_claim"),
]


def classify_file(path: Path, *, is_primary: bool) -> SourceKind:
    if is_primary:
        return "deck"
    # Real filenames separate words with underscores and hyphens, so those are
    # folded to spaces before matching: "term_sheet.pdf" must hit "term sheet".
    name = re.sub(r"[_\-.]+", " ", path.name.lower())
    for hints, kind in _KIND_HINTS:
        if any(h in name for h in hints):
            return kind
    if path.suffix.lower() in SHEET_EXTS:
        return "financial_model"
    if path.suffix.lower() in DECK_EXTS:
        return "deck"
    return "other"


def extract_file(
    path: Path,
    *,
    is_primary: bool = False,
    kind: SourceKind | None = None,
    allow_ocr: bool = True,
    workdir: Path | None = None,
) -> SourceDocument:
    if not path.exists():
        raise UnreadableSource(f"{path} does not exist")
    if not path.is_file():
        raise UnreadableSource(f"{path} is not a file")

    ext = path.suffix.lower()
    resolved_kind = kind or classify_file(path, is_primary=is_primary)

    try:
        if ext == ".pdf":
            return extract_pdf(path, kind=resolved_kind, allow_ocr=allow_ocr)
        if ext == ".pptx":
            return extract_pptx(path, kind=resolved_kind)
        if ext == ".ppt":
            target_dir = (workdir or path.parent) / "_converted"
            converted = convert_ppt_to_pptx(path, target_dir)
            doc = extract_pptx(converted, kind=resolved_kind, converted_from=str(path))
            doc.extraction_notes.append("converted from legacy .ppt via LibreOffice")
            return doc
        if ext == ".docx":
            return extract_docx(path, kind=resolved_kind)
        if ext == ".csv":
            return extract_csv(path, kind=resolved_kind)
        if ext in SHEET_EXTS:
            return extract_xlsx(path, kind=None if kind is None else kind)
    except UnreadableSource:
        raise
    except Exception as exc:
        raise UnreadableSource(f"{path.name}: extraction failed ({exc})") from exc

    if ext in ARCHIVE_EXTS:
        raise UnreadableSource(
            f"{path.name}: archives are expanded before extraction; "
            f"extract_file should never receive one"
        )
    raise UnreadableSource(
        f"{path.name}: unsupported file type '{ext}'. "
        f"Supported: {', '.join(sorted(SUPPORTED_EXTS))}"
    )


def build_index(
    deck: Path,
    supporting: list[Path] | None = None,
    *,
    allow_ocr: bool = True,
    workdir: Path | None = None,
) -> ExtractionIndex:
    """Extract the deck and every supporting file into one searchable index.

    The deck is mandatory: if it fails, the run fails. A supporting file that
    fails is recorded and skipped, because a broken appendix should not stop an
    IC screen of the deck itself.
    """
    index = ExtractionIndex()
    index.add(
        extract_file(deck, is_primary=True, allow_ocr=allow_ocr, workdir=workdir)
    )
    for path in supporting or []:
        try:
            index.add(extract_file(path, allow_ocr=allow_ocr, workdir=workdir))
        except UnreadableSource as exc:
            log.warning("skipping supporting file: %s", exc)
            index.add(
                SourceDocument(
                    path=str(path),
                    filename=path.name,
                    kind="other",
                    ext=path.suffix.lower(),
                    extraction_notes=[f"UNREADABLE: {exc}"],
                )
            )
    return index
