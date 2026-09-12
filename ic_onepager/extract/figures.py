"""Harvest labelled quantities from extracted text into Figure objects.

A Figure is only created when a recognised label sits next to a parseable
number in the same text chunk. Proximity is the whole rule - we do not reach
across sentences to pair a label with a number, because that is how a harvester
invents facts.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from ..ingest.index import ExtractionIndex, Page
from .normalize import (
    COUNT,
    MONTHS,
    MULTIPLE,
    PCT,
    USD,
    ParsedNumber,
    parse_count,
    parse_fraction_or_percent,
    parse_money,
    parse_multiple,
    parse_percent,
    parse_period,
    parse_scaled_number,
    iter_count,
    iter_fraction_or_percent,
    iter_money,
    iter_multiple,
    iter_scaled,
)


@dataclass(frozen=True)
class Figure:
    """One quantity, with the exact text and place it came from."""

    metric: str
    value: float
    unit: str
    period: str | None
    raw_text: str  # the chunk the number was read from, quotable as evidence
    matched_label: str
    source_file: str
    locator: str
    source_kind: str

    @property
    def ref(self) -> str:
        return f"{self.source_file} {self.locator}"


# Parser selection per unit.
_PARSERS = {
    USD: lambda t: parse_money(t) or parse_scaled_number(t),
    PCT: parse_fraction_or_percent,
    MULTIPLE: parse_multiple,
    MONTHS: parse_count,
    COUNT: parse_count,
}

# metric -> (unit, label patterns). Patterns are matched case-insensitively
# against a single chunk of text.
METRIC_LABELS: list[tuple[str, str, list[str]]] = [
    ("arr", USD, [r"\bARR\b", r"annual recurring revenue", r"annualized recurring revenue"]),
    ("mrr", USD, [r"\bMRR\b", r"monthly recurring revenue"]),
    ("revenue", USD, [r"\brevenue\b", r"\btop line\b", r"\bbookings\b"]),
    ("cash_on_hand", USD, [r"cash on hand", r"cash balance", r"cash in bank", r"\bcash\b"]),
    ("burn_monthly", USD, [
        r"net (?:monthly )?burn", r"monthly (?:net )?burn", r"burn rate", r"\bburn\b",
    ]),
    ("runway_months", MONTHS, [r"\brunway\b"]),
    ("headcount", COUNT, [
        r"\bheadcount\b", r"\bfull[- ]time employees\b", r"\bFTEs?\b", r"\bemployees\b",
    ]),
    ("customer_count", COUNT, [
        r"\bcustomers\b", r"\bclients\b", r"\baccounts\b", r"health systems",
    ]),
    ("gross_margin_pct", PCT, [r"gross margin", r"\bGM\b"]),
    ("churn_gross_pct", PCT, [r"gross (?:revenue |logo )?churn", r"\bchurn\b"]),
    ("nrr_pct", PCT, [r"\bNRR\b", r"net revenue retention", r"net dollar retention", r"\bNDR\b"]),
    ("cac", USD, [r"\bCAC\b", r"customer acquisition cost"]),
    ("ltv", USD, [r"\bLTV\b", r"lifetime value"]),
    ("ltv_cac_ratio", MULTIPLE, [r"LTV\s*[:/]\s*CAC", r"LTV to CAC"]),
    ("cac_payback_months", MONTHS, [r"payback"]),
    ("raise_target", USD, [r"\braising\b", r"\braise of\b", r"round size", r"seeking"]),
    ("pre_money", USD, [r"pre[- ]money", r"pre money valuation"]),
    ("post_money", USD, [r"post[- ]money"]),
    ("amount_committed", USD, [
        r"\bcommitted\b", r"\bsigned as lead\b", r"\bsoft[- ]circled\b", r"\braised to date\b",
    ]),
    ("top_customer_pct", PCT, [
        r"largest customer", r"top customer", r"biggest customer",
        r"largest (?:client|account)",
    ]),
    ("top3_customer_pct", PCT, [r"top 3", r"top three"]),
    ("founder_ownership_pct", PCT, [r"founders? hold", r"founder ownership", r"founders?\b"]),
    ("option_pool_pct", PCT, [r"option pool", r"\bESOP\b", r"employee pool"]),
    ("ownership_total_pct", PCT, [r"\btotal\b"]),
    ("tam", USD, [r"\bTAM\b", r"total addressable market", r"market will reach", r"market size"]),
    ("sam", USD, [r"\bSAM\b", r"serviceable addressable"]),
    ("growth_pct", PCT, [r"\bgrew\b", r"\bgrowth\b", r"\byoy\b", r"year[- ]over[- ]year"]),
]

# Chunking: sentences, list items, and spreadsheet rows are all natural units.
_CHUNK_SPLIT = re.compile(r"(?<=[.!?])\s+|\n+")


def _chunks(page: Page) -> list[str]:
    out: list[str] = []
    # On a spreadsheet page the text is just the tables written out, and those
    # tables are harvested column-by-column with their periods attached. Reading
    # the text as well would yield an undated copy of every value, which then
    # reads as a contradiction against its own dated self.
    period_keyed = any(
        t.rows and any(parse_period(c) for c in t.rows[0][1:]) for t in page.tables
    )
    blocks = (
        (page.notes,)
        if page.text_is_table_serialization and period_keyed
        else (page.raw_text, page.notes)
    )
    for block in blocks:
        if not block:
            continue
        for part in _CHUNK_SPLIT.split(block):
            part = part.strip()
            if part:
                out.append(part)
    for table in page.tables:
        # A table whose header carries periods is harvested column-by-column by
        # harvest_multi_column_rows. Scanning its rows here too would produce an
        # undated duplicate of every value, which then reads as a contradiction
        # against its own dated self.
        if table.rows and any(parse_period(c) for c in table.rows[0][1:]):
            continue
        for row in table.rows:
            line = " | ".join(row)
            if line.strip():
                out.append(line.strip())
    return out


def _label_hit(chunk: str, patterns: list[str]) -> re.Match | None:
    for pat in patterns:
        m = re.search(pat, chunk, re.IGNORECASE)
        if m:
            return m
    return None


# All candidate numbers of a given unit, with their positions in the chunk.
_UNIT_ITERATORS = {
    USD: lambda t: iter_money(t) or iter_scaled(t),
    PCT: iter_fraction_or_percent,
    MULTIPLE: iter_multiple,
    MONTHS: iter_count,
    COUNT: iter_count,
}


def _parse_near(chunk: str, label: re.Match, unit: str) -> ParsedNumber | None:
    """The number that belongs to this label, chosen by position.

    "Raising $6,000,000 ... at $24,000,000 pre-money" carries two amounts; the
    one that belongs to `pre-money` is the one next to it. Taking the first
    number in the chunk instead is how a harvester reports a $24M valuation as
    $6M, so association is always positional: nearest number after the label,
    else nearest before it.
    """
    candidates = _UNIT_ITERATORS[unit](chunk)
    if not candidates:
        return None
    after = [c for c in candidates if c.start >= label.end()]
    if after:
        return min(after, key=lambda c: c.start - label.end())
    return min(candidates, key=lambda c: abs(label.start() - c.end))


def _parse_cell(unit: str, cell: str) -> ParsedNumber | None:
    """Parse a single spreadsheet cell.

    Cells carry bare numbers: a model writes 3200000 where a slide writes
    $3.2M. Inside a table cell the column already establishes that the value is
    money, so a plain number is accepted for USD metrics here and nowhere else.
    """
    parsed = _PARSERS[unit](cell)
    if parsed is not None:
        return parsed
    if unit == USD:
        return parse_count(cell)
    return None


# Ownership metrics are aggregates over a whole schedule, so they are computed
# in compute/captable.py, which classifies each holder row. Harvesting them
# generically from a cap table reads one holder's line as if it were the total -
# a single departed co-founder at 14% becomes "founder ownership is 14%".
OWNERSHIP_METRICS = {"founder_ownership_pct", "option_pool_pct", "ownership_total_pct"}


def harvest_page(page: Page) -> list[Figure]:
    figures: list[Figure] = []
    is_ownership_schedule = page.kind == "cap_table"
    for chunk in _chunks(page):
        # Only a period the chunk itself states. Borrowing a table header's
        # period would silently misdate every row beneath it.
        period = parse_period(chunk)
        for metric, unit, patterns in METRIC_LABELS:
            if is_ownership_schedule and metric in OWNERSHIP_METRICS:
                continue
            label = _label_hit(chunk, patterns)
            if label is None:
                continue
            # A percent-unit metric must not swallow a dollar figure sitting in
            # the same sentence, and vice versa.
            if unit == PCT and parse_money(chunk) and parse_percent(chunk) is None:
                continue
            if unit == USD and parse_money(chunk) is None and parse_scaled_number(chunk) is None:
                continue
            parsed: ParsedNumber | None = _parse_near(chunk, label, unit)
            if parsed is None:
                continue
            figures.append(
                Figure(
                    metric=metric,
                    value=parsed.value,
                    unit=unit,
                    period=period,
                    raw_text=chunk[:240],
                    matched_label=label.group(0),
                    source_file=page.source_file,
                    locator=page.locator,
                    source_kind=page.kind,
                )
            )
    return figures


def harvest_multi_column_rows(page: Page) -> list[Figure]:
    """Spreadsheet rows of the form  Label | FY2024 | FY2025  yield one Figure
    per period column, which a single-number-per-chunk scan would miss."""
    figures: list[Figure] = []
    for table in page.tables:
        if len(table.rows) < 2:
            continue
        header = table.rows[0]
        periods = [parse_period(c) for c in header]
        if not any(periods[1:]):
            continue
        for row in table.rows[1:]:
            if not row or not row[0].strip():
                continue
            label_cell = row[0]
            for metric, unit, patterns in METRIC_LABELS:
                if _label_hit(label_cell, patterns) is None:
                    continue
                for col_i in range(1, min(len(row), len(periods))):
                    period = periods[col_i]
                    cell = row[col_i].strip()
                    if not period or not cell:
                        continue
                    parsed = _parse_cell(unit, cell)
                    if parsed is None:
                        continue
                    figures.append(
                        Figure(
                            metric=metric,
                            value=parsed.value,
                            unit=unit,
                            period=period,
                            raw_text=(" | ".join(row))[:240],
                            matched_label=label_cell.strip(),
                            source_file=page.source_file,
                            locator=page.locator,
                            source_kind=page.kind,
                        )
                    )
                break  # first matching metric wins for this row label
    return figures


def harvest(index: ExtractionIndex) -> list[Figure]:
    """All figures across every page, in document then page order."""
    figures: list[Figure] = []
    for page in index.pages():
        figures.extend(harvest_page(page))
        figures.extend(harvest_multi_column_rows(page))
    return _dedupe(figures)


def _dedupe(figures: list[Figure]) -> list[Figure]:
    seen: set[tuple] = set()
    out: list[Figure] = []
    for f in figures:
        key = (f.metric, round(f.value, 6), f.period, f.source_file, f.locator)
        if key in seen:
            continue
        seen.add(key)
        out.append(f)
    return out


def by_metric(figures: list[Figure]) -> dict[str, list[Figure]]:
    grouped: dict[str, list[Figure]] = {}
    for f in figures:
        grouped.setdefault(f.metric, []).append(f)
    return grouped


def pick(
    figures: list[Figure],
    metric: str,
    *,
    prefer_kind: tuple[str, ...] = (),
    period: str | None = None,
) -> Figure | None:
    """The single best Figure for a metric.

    Preference order: requested period, then preferred source kinds, then the
    first harvested. Deterministic, so two runs choose the same figure.
    """
    candidates = [f for f in figures if f.metric == metric]
    if period:
        scoped = [f for f in candidates if f.period == period]
        if scoped:
            candidates = scoped
    if not candidates:
        return None
    for kind in prefer_kind:
        for f in candidates:
            if f.source_kind == kind:
                return f
    return candidates[0]
