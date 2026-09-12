"""Cap table parsing: ownership totals, founder stake, pool, dilution.

Works from a parsed ownership table where one exists, and falls back to figures
harvested from deck prose where it does not. Both paths keep their locators.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from ..extract.figures import Figure, pick
from ..extract.normalize import fmt_pct, parse_fraction_or_percent
from ..ingest.index import ExtractedTable, ExtractionIndex
from .facts import ComputedFact, FactInput, thresholds, unavailable

FOUNDER_HINTS = ("founder", "co-founder", "cofounder", "common", "dr.", "mr.", "ms.")
POOL_HINTS = ("option pool", "option", "esop", "reserved", "employee")
INVESTOR_HINTS = ("investor", "preferred", "safe", "note", "seed", "series", "fund")
TOTAL_HINTS = ("total", "fully diluted", "sum")
DEPARTED_HINTS = ("departed", "former", "resigned", "inactive", "ex-")

_PCT_HEADER = re.compile(r"(ownership|%|percent|fully.?diluted)", re.IGNORECASE)


@dataclass
class CapTableRow:
    holder: str
    ownership: float | None
    raw: str
    category: str  # founder | pool | investor | total | other


@dataclass
class CapTableParse:
    rows: list[CapTableRow] = field(default_factory=list)
    source_file: str | None = None
    locator: str | None = None
    stated_total: float | None = None

    @property
    def found(self) -> bool:
        return bool(self.rows)

    def sum_of_parts(self) -> float | None:
        parts = [r.ownership for r in self.rows if r.category != "total" and r.ownership is not None]
        return sum(parts) if parts else None

    def by_category(self, category: str) -> float | None:
        vals = [r.ownership for r in self.rows if r.category == category and r.ownership is not None]
        return sum(vals) if vals else None


def _categorise(holder: str) -> str:
    low = holder.lower()
    if any(h in low for h in TOTAL_HINTS):
        return "total"
    if any(h in low for h in POOL_HINTS):
        return "pool"
    if any(h in low for h in INVESTOR_HINTS):
        return "investor"
    if any(h in low for h in FOUNDER_HINTS):
        return "founder"
    return "other"


def parse_cap_table(index: ExtractionIndex) -> CapTableParse:
    """Find and parse the first table that looks like an ownership schedule."""
    for table in index.tables():
        if not table.rows or len(table.rows) < 2:
            continue
        header = table.rows[0]
        pct_col = next(
            (i for i, cell in enumerate(header) if _PCT_HEADER.search(cell)), None
        )
        if pct_col is None:
            continue

        parse = CapTableParse(source_file=table.source_file, locator=table.locator)
        for row in table.rows[1:]:
            if not row or not row[0].strip():
                continue
            holder = row[0].strip()
            raw_line = " | ".join(row)
            value = None
            if pct_col < len(row):
                parsed = parse_fraction_or_percent(row[pct_col])
                value = parsed.value if parsed else None
            category = _categorise(holder)
            parse.rows.append(
                CapTableRow(holder=holder, ownership=value, raw=raw_line, category=category)
            )
            if category == "total" and value is not None:
                parse.stated_total = value
        if parse.found:
            return parse
    return CapTableParse()


def _inp_from_row(parse: CapTableParse, row: CapTableRow, label: str) -> FactInput:
    return FactInput(
        label=label,
        display=fmt_pct(row.ownership) if row.ownership is not None else "n/a",
        source_file=parse.source_file or "",
        locator=parse.locator or "",
        quote=row.raw,
    )


def compute_cap_table(index: ExtractionIndex, figs: list[Figure]) -> list[ComputedFact]:
    th = thresholds()
    parse = parse_cap_table(index)
    facts: list[ComputedFact] = []

    # -- ownership total ------------------------------------------------
    if parse.found:
        total = parse.stated_total if parse.stated_total is not None else parse.sum_of_parts()
        if total is not None:
            drift = total - th["ownership_total_target"]
            facts.append(
                ComputedFact(
                    key="ownership_total_pct",
                    label="Cap table ownership total",
                    unit="pct",
                    value=total,
                    display=fmt_pct(total, decimals=2),
                    formula=(
                        "sum of the ownership column"
                        if parse.stated_total is None
                        else "as stated on the total row"
                    ),
                    inputs=[
                        _inp_from_row(parse, r, r.holder)
                        for r in parse.rows
                        if r.ownership is not None
                    ][:8],
                    note=(
                        None
                        if abs(drift) <= th["ownership_total_target"] * 0.0005
                        else f"does not sum to 100%: off by {fmt_pct(drift, decimals=2)}"
                    ),
                )
            )
        else:
            facts.append(unavailable(
                "ownership_total_pct", "Cap table ownership total", "pct",
                "an ownership table was found but no percentage column could be parsed",
            ))
    else:
        stated_total = pick(figs, "ownership_total_pct", prefer_kind=("deck",))
        if stated_total is not None:
            drift = stated_total.value - th["ownership_total_target"]
            facts.append(
                ComputedFact(
                    key="ownership_total_pct",
                    label="Cap table ownership total",
                    unit="pct",
                    value=stated_total.value,
                    display=fmt_pct(stated_total.value, decimals=2),
                    formula="as stated in the materials; no ownership table supplied",
                    inputs=[
                        FactInput(
                            "stated total", fmt_pct(stated_total.value),
                            stated_total.source_file, stated_total.locator,
                            stated_total.raw_text,
                        )
                    ],
                    note=(
                        None if abs(drift) < 0.0005
                        else f"does not sum to 100%: off by {fmt_pct(drift, decimals=2)}"
                    ),
                )
            )
        else:
            facts.append(unavailable(
                "ownership_total_pct", "Cap table ownership total", "pct",
                "no cap table or ownership schedule was supplied",
            ))

    # -- founder stake ---------------------------------------------------
    founder_from_table = parse.by_category("founder") if parse.found else None
    founder_fig = pick(figs, "founder_ownership_pct", prefer_kind=("deck", "cap_table"))
    if founder_from_table is not None:
        facts.append(
            ComputedFact(
                key="founder_ownership_pct",
                label="Founder ownership (combined)",
                unit="pct",
                value=founder_from_table,
                display=fmt_pct(founder_from_table),
                formula="sum of rows classified as founder/common holders",
                inputs=[
                    _inp_from_row(parse, r, r.holder)
                    for r in parse.rows
                    if r.category == "founder" and r.ownership is not None
                ],
                note=_founder_note(founder_from_table, th),
            )
        )
    elif founder_fig is not None:
        facts.append(
            ComputedFact(
                key="founder_ownership_pct",
                label="Founder ownership (combined)",
                unit="pct",
                value=founder_fig.value,
                display=fmt_pct(founder_fig.value),
                formula="as stated in the materials",
                inputs=[
                    FactInput("founder ownership", fmt_pct(founder_fig.value),
                              founder_fig.source_file, founder_fig.locator, founder_fig.raw_text)
                ],
                note=_founder_note(founder_fig.value, th),
            )
        )
    else:
        facts.append(unavailable(
            "founder_ownership_pct", "Founder ownership (combined)", "pct",
            "founder ownership is not disclosed",
        ))

    # -- option pool -----------------------------------------------------
    pool_from_table = parse.by_category("pool") if parse.found else None
    pool_fig = pick(figs, "option_pool_pct", prefer_kind=("deck", "cap_table"))
    if pool_from_table is not None or pool_fig is not None:
        value = pool_from_table if pool_from_table is not None else pool_fig.value
        inputs = (
            [_inp_from_row(parse, r, r.holder) for r in parse.rows if r.category == "pool"]
            if pool_from_table is not None
            else [FactInput("option pool", fmt_pct(pool_fig.value), pool_fig.source_file,
                            pool_fig.locator, pool_fig.raw_text)]
        )
        facts.append(
            ComputedFact(
                key="option_pool_pct", label="Option pool", unit="pct",
                value=value, display=fmt_pct(value),
                formula="from the cap table" if pool_from_table is not None else "as stated",
                inputs=inputs,
            )
        )
    else:
        facts.append(unavailable(
            "option_pool_pct", "Option pool", "pct", "no option pool is disclosed"
        ))

    # -- dead equity -----------------------------------------------------
    if parse.found:
        departed = [
            r for r in parse.rows
            if any(h in r.holder.lower() for h in DEPARTED_HINTS) and r.ownership is not None
        ]
        if departed:
            total_dead = sum(r.ownership for r in departed)
            facts.append(
                ComputedFact(
                    key="dead_equity_pct",
                    label="Equity held by departed or inactive holders",
                    unit="pct",
                    value=total_dead,
                    display=fmt_pct(total_dead),
                    formula="sum of holders whose cap table label marks them departed or inactive",
                    inputs=[_inp_from_row(parse, r, r.holder) for r in departed],
                )
            )
    return facts


def _founder_note(value: float, th: dict) -> str | None:
    if value < th["founder_ownership_critical"]:
        return (
            f"below the {fmt_pct(th['founder_ownership_critical'])} critical threshold "
            f"for a pre-Series A company"
        )
    if value < th["founder_ownership_flag"]:
        return f"below the {fmt_pct(th['founder_ownership_flag'])} flag threshold pre-Series A"
    return None
