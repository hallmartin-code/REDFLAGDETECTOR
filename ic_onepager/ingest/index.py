"""ExtractionIndex: the single source of truth for what the source documents say.

Every quote the model produces is checked back against this index. The gate is
only as trustworthy as the normalization policy, so that policy is explicit and
narrow: it may change *presentation* (whitespace, unicode punctuation shapes)
and may never change *content* (no stemming, no synonym folding, no truncation).
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from typing import Iterator, Literal

SourceKind = Literal[
    "deck",
    "financial_model",
    "cap_table",
    "contract",
    "metrics",
    "market_claim",
    "term_sheet",
    "other",
]

# Match tiers, ascending laxness. The citation gate records which tier located a
# quote; --strict refuses anything above TIER_NORMALIZED.
TIER_EXACT = 0  # substring of the raw extracted text, byte for byte
TIER_NORMALIZED = 1  # substring after whitespace/unicode-punctuation normalization
TIER_CASEFOLD = 2  # as above, ignoring case
TIER_NOT_FOUND = 99

TIER_NAMES = {
    TIER_EXACT: "exact",
    TIER_NORMALIZED: "normalized",
    TIER_CASEFOLD: "casefold",
    TIER_NOT_FOUND: "not_found",
}

# Content-preserving character folds applied before whitespace collapsing.
_CHAR_FOLDS = {
    "‘": "'",
    "’": "'",
    "‚": "'",
    "‛": "'",
    "“": '"',
    "”": '"',
    "„": '"',
    "‟": '"',
    "–": "-",
    "—": "-",
    "‒": "-",
    "―": "-",
    "−": "-",
    " ": " ",
    " ": " ",
    " ": " ",
    " ": " ",
    " ": " ",
    "…": "...",
    "•": "*",
    "·": "*",
    "●": "*",
    "▪": "*",
    "ﬁ": "fi",
    "ﬂ": "fl",
    "ﬀ": "ff",
    "ﬃ": "ffi",
    "ﬄ": "ffl",
}
_ZERO_WIDTH = dict.fromkeys(map(ord, "​‌‍﻿­"), None)
_WS_RUN = re.compile(r"\s+")


def normalize_text(text: str) -> str:
    """Fold presentation differences only. Never alters words, numbers or order."""
    if not text:
        return ""
    text = text.translate(_ZERO_WIDTH)
    text = "".join(_CHAR_FOLDS.get(ch, ch) for ch in text)
    text = unicodedata.normalize("NFKC", text)
    return _WS_RUN.sub(" ", text).strip()


def _locator_variants(locator: str) -> list[str]:
    """Progressively coarser forms of a citation locator.

    A spreadsheet citation addresses a cell ("Cap Table!B14") but pages are
    indexed by sheet, so the sheet part must also resolve. Slide/page forms are
    normalized for the common spelling drift ("slide 7" / "Slide 7" / "p.7").
    """
    raw = locator.strip()
    variants = [raw.casefold()]
    if "!" in raw:
        variants.append(raw.split("!", 1)[0].strip().casefold())
    compact = _WS_RUN.sub(" ", raw.replace(".", ". ")).strip().casefold()
    if compact not in variants:
        variants.append(compact)
    return variants


@dataclass(frozen=True)
class ExtractedTable:
    """A table lifted from a page, kept as strings exactly as extracted."""

    source_file: str
    locator: str
    rows: tuple[tuple[str, ...], ...]
    title: str | None = None

    @property
    def n_rows(self) -> int:
        return len(self.rows)

    @property
    def n_cols(self) -> int:
        return max((len(r) for r in self.rows), default=0)

    def as_text(self) -> str:
        return "\n".join(" | ".join(c for c in row) for row in self.rows)


@dataclass
class Page:
    """One addressable unit of source material: a PDF page, a slide, a sheet."""

    source_file: str
    page_number: int  # 1-based
    locator: str  # human-facing address, e.g. "p. 12", "slide 7", "Cap Table"
    kind: SourceKind
    raw_text: str
    ocr_used: bool = False
    notes: str = ""  # pptx speaker notes, kept separate from slide body
    tables: tuple[ExtractedTable, ...] = ()
    # True when raw_text is just a serialization of `tables` (spreadsheets).
    # Figure harvesting uses this to avoid reading the same cell twice.
    text_is_table_serialization: bool = False
    norm_text: str = field(init=False)
    norm_casefold: str = field(init=False)

    def __post_init__(self) -> None:
        # Speaker notes and table text are searchable: the model is shown them,
        # so a quote drawn from them must be verifiable.
        parts = [self.raw_text]
        if self.notes:
            parts.append(self.notes)
        parts.extend(t.as_text() for t in self.tables)
        self._searchable_raw = "\n".join(p for p in parts if p)
        self.norm_text = normalize_text(self._searchable_raw)
        self.norm_casefold = self.norm_text.casefold()

    @property
    def char_count(self) -> int:
        return len(self.raw_text.strip())

    @property
    def searchable_raw(self) -> str:
        return self._searchable_raw

    def match_tier(self, quote: str) -> int:
        """Lowest (strictest) tier at which `quote` is located on this page."""
        if not quote or not quote.strip():
            return TIER_NOT_FOUND
        if quote in self._searchable_raw:
            return TIER_EXACT
        norm_q = normalize_text(quote)
        if not norm_q:
            return TIER_NOT_FOUND
        if norm_q in self.norm_text:
            return TIER_NORMALIZED
        if norm_q.casefold() in self.norm_casefold:
            return TIER_CASEFOLD
        return TIER_NOT_FOUND


@dataclass
class SourceDocument:
    """One input file and everything extracted from it."""

    path: str
    filename: str
    kind: SourceKind
    ext: str
    pages: list[Page] = field(default_factory=list)
    converted_from: str | None = None  # set when .ppt was converted to .pptx
    extraction_notes: list[str] = field(default_factory=list)

    @property
    def page_count(self) -> int:
        return len(self.pages)

    @property
    def ocr_pages(self) -> list[int]:
        return [p.page_number for p in self.pages if p.ocr_used]

    @property
    def total_chars(self) -> int:
        return sum(p.char_count for p in self.pages)


@dataclass
class QuoteHit:
    page: Page
    tier: int

    @property
    def locator(self) -> str:
        return self.page.locator

    @property
    def source_file(self) -> str:
        return self.page.source_file


class ExtractionIndex:
    """Searchable store of every page of every source document."""

    def __init__(self, documents: list[SourceDocument] | None = None) -> None:
        self.documents: list[SourceDocument] = list(documents or [])

    def add(self, document: SourceDocument) -> None:
        self.documents.append(document)

    # -- iteration -------------------------------------------------------
    def pages(self) -> Iterator[Page]:
        for doc in self.documents:
            yield from doc.pages

    def tables(self) -> Iterator[ExtractedTable]:
        for page in self.pages():
            yield from page.tables

    def document(self, filename: str) -> SourceDocument | None:
        for doc in self.documents:
            if doc.filename == filename:
                return doc
        return None

    def page_at(self, source_file: str, locator: str) -> Page | None:
        for want in _locator_variants(locator):
            for page in self.pages():
                if page.source_file == source_file and page.locator.casefold() == want:
                    return page
        return None

    # -- search ----------------------------------------------------------
    def find(self, quote: str, *, source_file: str | None = None) -> list[QuoteHit]:
        """All pages containing `quote`, best (strictest) tier per page.

        Returned strictest-tier-first so a caller can take hits[0] as the most
        defensible location of the quote.
        """
        hits: list[QuoteHit] = []
        for page in self.pages():
            if source_file and page.source_file != source_file:
                continue
            tier = page.match_tier(quote)
            if tier != TIER_NOT_FOUND:
                hits.append(QuoteHit(page=page, tier=tier))
        hits.sort(key=lambda h: (h.tier, h.page.source_file, h.page.page_number))
        return hits

    def verify(self, quote: str, source_file: str, locator: str) -> tuple[int, Page | None]:
        """Check a quote against the page its citation names.

        Returns (tier, page_actually_matched). If the cited page does not carry
        the quote but another page does, the tier reflects that other page and
        the caller can decide whether to repair the locator or drop the finding.
        """
        page = self.page_at(source_file, locator)
        if page is not None:
            tier = page.match_tier(quote)
            if tier != TIER_NOT_FOUND:
                return tier, page
        hits = self.find(quote)
        if hits:
            return hits[0].tier, hits[0].page
        return TIER_NOT_FOUND, None

    # -- summary ---------------------------------------------------------
    @property
    def total_pages(self) -> int:
        return sum(d.page_count for d in self.documents)

    @property
    def ocr_used(self) -> bool:
        return any(d.ocr_pages for d in self.documents)

    def inventory(self) -> list[dict]:
        return [
            {
                "filename": d.filename,
                "kind": d.kind,
                "pages": d.page_count,
                "chars": d.total_chars,
                "tables": sum(len(p.tables) for p in d.pages),
                "ocr_pages": d.ocr_pages,
                "converted_from": d.converted_from,
                "notes": list(d.extraction_notes),
            }
            for d in self.documents
        ]
