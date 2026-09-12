"""Cross-document contradiction detection.

Runs before the model call and hands its results in as facts. The point is that
a contradiction is arithmetic, not judgement: if the deck says $4.1M and the
model says $3.2M for the same period, that is a measurable delta and it is
reported whether or not a language model notices it.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field

from ..extract.figures import Figure
from ..extract.normalize import (
    fmt_count,
    fmt_money,
    fmt_months,
    fmt_pct,
    period_year,
)
from ..ingest.index import ExtractionIndex
from .captable import parse_cap_table
from .facts import ComputedFact, thresholds, tolerances

# Metrics whose disagreement is worth reporting, with the display formatter and
# the tolerance key that governs them.
LEDGER_METRICS: dict[str, tuple[str, str]] = {
    "arr": ("usd", "arr_relative"),
    "revenue": ("usd", "revenue_relative"),
    "cash_on_hand": ("usd", "cash_relative"),
    "burn_monthly": ("usd", "burn_relative"),
    "headcount": ("count", "headcount_absolute"),
    "customer_count": ("count", "customer_count_absolute"),
    "raise_target": ("usd", "default_relative"),
    "pre_money": ("usd", "default_relative"),
    "top_customer_pct": ("pct", "default_relative"),
    "founder_ownership_pct": ("pct", "default_relative"),
    "option_pool_pct": ("pct", "default_relative"),
    "gross_margin_pct": ("pct", "default_relative"),
}

_FORMATTERS = {
    "usd": fmt_money,
    "pct": fmt_pct,
    "count": fmt_count,
    "months": fmt_months,
    "x": lambda v: f"{v:.1f}x",
}


@dataclass(frozen=True)
class ClaimSource:
    value: float
    display: str
    source_file: str
    locator: str
    quote: str


@dataclass
class Contradiction:
    """One measurable disagreement, with both sides quotable."""

    kind: str  # metric_conflict | runway_vs_milestone | raise_vs_use_of_funds | ...
    metric: str
    period: str | None
    summary: str
    delta: str
    sources: list[ClaimSource] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "kind": self.kind,
            "metric": self.metric,
            "period": self.period,
            "summary": self.summary,
            "delta": self.delta,
            "sources": [asdict(s) for s in self.sources],
        }


class ClaimLedger:
    """Every harvested figure keyed by (metric, period)."""

    def __init__(self) -> None:
        self._entries: dict[tuple[str, str | None], list[Figure]] = {}

    def add(self, figure: Figure) -> None:
        self._entries.setdefault((figure.metric, figure.period), []).append(figure)

    @classmethod
    def from_figures(cls, figures: list[Figure]) -> ClaimLedger:
        ledger = cls()
        for f in figures:
            ledger.add(f)
        return ledger

    def keys(self) -> list[tuple[str, str | None]]:
        return sorted(self._entries, key=lambda k: (k[0], k[1] or ""))

    def get(self, metric: str, period: str | None) -> list[Figure]:
        return self._entries.get((metric, period), [])

    def all_for(self, metric: str) -> list[Figure]:
        out: list[Figure] = []
        for (m, _), figs in self._entries.items():
            if m == metric:
                out.extend(figs)
        return out


def _fmt(unit: str, value: float) -> str:
    return _FORMATTERS.get(unit, str)(value)


def _disagrees(a: float, b: float, unit: str, tol_key: str, tol: dict) -> bool:
    tolerance = tol.get(tol_key, tol["default_relative"])
    if tol_key.endswith("_absolute"):
        return abs(a - b) > tolerance
    base = max(abs(a), abs(b))
    if base == 0:
        return abs(a - b) > 0
    return abs(a - b) / base > tolerance


def _source(fig: Figure, unit: str) -> ClaimSource:
    return ClaimSource(
        value=fig.value,
        display=_fmt(unit, fig.value),
        source_file=fig.source_file,
        locator=fig.locator,
        quote=fig.raw_text,
    )


# --------------------------------------------------------------------------
# individual detectors
# --------------------------------------------------------------------------
def detect_metric_conflicts(ledger: ClaimLedger) -> list[Contradiction]:
    """The same metric carrying different values for the same period."""
    tol = tolerances()
    found: list[Contradiction] = []
    for metric, (unit, tol_key) in LEDGER_METRICS.items():
        for period in sorted({f.period for f in ledger.all_for(metric)}, key=lambda p: p or ""):
            figs = ledger.get(metric, period)
            if len(figs) < 2:
                continue
            lo = min(figs, key=lambda f: f.value)
            hi = max(figs, key=lambda f: f.value)
            if not _disagrees(lo.value, hi.value, unit, tol_key, tol):
                continue
            if lo.source_file == hi.source_file and lo.locator == hi.locator:
                continue
            found.append(
                Contradiction(
                    kind="metric_conflict",
                    metric=metric,
                    period=period,
                    summary=(
                        f"{metric.replace('_', ' ')}"
                        f"{f' for {period}' if period else ''} is stated as "
                        f"{_fmt(unit, hi.value)} in {hi.source_file} {hi.locator} and "
                        f"{_fmt(unit, lo.value)} in {lo.source_file} {lo.locator}"
                    ),
                    delta=f"{_fmt(unit, hi.value - lo.value)} apart",
                    sources=[_source(hi, unit), _source(lo, unit)],
                )
            )
    return found


def detect_cross_period_metric_conflicts(ledger: ClaimLedger) -> list[Contradiction]:
    """An undated claim that contradicts every dated value of the same metric.

    A deck saying "ARR is $4.1M" with no period, against a model whose every ARR
    column reads $3.2M, is a real conflict that period-keyed matching misses.
    """
    tol = tolerances()
    found: list[Contradiction] = []
    for metric, (unit, tol_key) in LEDGER_METRICS.items():
        figs = ledger.all_for(metric)
        undated = [f for f in figs if f.period is None]
        dated = [f for f in figs if f.period is not None]
        if not undated or not dated:
            continue
        for u in undated:
            conflicting = [
                d for d in dated
                if d.source_file != u.source_file
                and _disagrees(u.value, d.value, unit, tol_key, tol)
            ]
            if len(conflicting) != len([d for d in dated if d.source_file != u.source_file]):
                continue  # agrees with at least one dated value; not a conflict
            if not conflicting:
                continue
            nearest = min(conflicting, key=lambda d: abs(d.value - u.value))
            found.append(
                Contradiction(
                    kind="metric_conflict",
                    metric=metric,
                    period=nearest.period,
                    summary=(
                        f"{metric.replace('_', ' ')} is stated as {_fmt(unit, u.value)} in "
                        f"{u.source_file} {u.locator} but every dated figure in "
                        f"{nearest.source_file} disagrees; nearest is "
                        f"{_fmt(unit, nearest.value)} for {nearest.period}"
                    ),
                    delta=f"{_fmt(unit, abs(u.value - nearest.value))} apart",
                    sources=[_source(u, unit), _source(nearest, unit)],
                )
            )
    return found


def detect_dated_vs_undated_same_metric(ledger: ClaimLedger) -> list[Contradiction]:
    """A dated deck claim against a model value for the same calendar year."""
    tol = tolerances()
    found: list[Contradiction] = []
    for metric, (unit, tol_key) in LEDGER_METRICS.items():
        figs = [f for f in ledger.all_for(metric) if f.period]
        by_year: dict[int, list[Figure]] = {}
        for f in figs:
            year = period_year(f.period)
            if year is not None:
                by_year.setdefault(year, []).append(f)
        for year, group in sorted(by_year.items()):
            files = {f.source_file for f in group}
            if len(files) < 2:
                continue
            lo = min(group, key=lambda f: f.value)
            hi = max(group, key=lambda f: f.value)
            if lo.source_file == hi.source_file:
                continue
            if not _disagrees(lo.value, hi.value, unit, tol_key, tol):
                continue
            # Already reported by exact-period matching?
            if lo.period == hi.period:
                continue
            found.append(
                Contradiction(
                    kind="metric_conflict",
                    metric=metric,
                    period=str(year),
                    summary=(
                        f"{metric.replace('_', ' ')} for {year} is "
                        f"{_fmt(unit, hi.value)} in {hi.source_file} {hi.locator} "
                        f"({hi.period}) but {_fmt(unit, lo.value)} in {lo.source_file} "
                        f"{lo.locator} ({lo.period})"
                    ),
                    delta=f"{_fmt(unit, hi.value - lo.value)} apart",
                    sources=[_source(hi, unit), _source(lo, unit)],
                )
            )
    return found


def detect_ownership_total(index: ExtractionIndex, figs: list[Figure]) -> list[Contradiction]:
    tol = tolerances()
    th = thresholds()
    found: list[Contradiction] = []
    parse = parse_cap_table(index)
    target = th["ownership_total_target"]
    limit = tol["ownership_total_absolute"]

    if parse.found:
        total = parse.stated_total if parse.stated_total is not None else parse.sum_of_parts()
        if total is not None and abs(total - target) > limit:
            found.append(
                Contradiction(
                    kind="ownership_total",
                    metric="ownership_total_pct",
                    period=None,
                    summary=(
                        f"cap table ownership totals {fmt_pct(total, decimals=2)}, not 100%"
                    ),
                    delta=f"{fmt_pct(total - target, decimals=2)} off",
                    sources=[
                        ClaimSource(
                            value=r.ownership,
                            display=fmt_pct(r.ownership),
                            source_file=parse.source_file or "",
                            locator=parse.locator or "",
                            quote=r.raw,
                        )
                        for r in parse.rows
                        if r.ownership is not None
                    ][:6],
                )
            )
    # A deck that states a total of its own gets checked independently.
    for fig in figs:
        if fig.metric != "ownership_total_pct":
            continue
        if abs(fig.value - target) > limit:
            found.append(
                Contradiction(
                    kind="ownership_total",
                    metric="ownership_total_pct",
                    period=None,
                    summary=(
                        f"the materials state an ownership total of "
                        f"{fmt_pct(fig.value, decimals=2)}, not 100%"
                    ),
                    delta=f"{fmt_pct(fig.value - target, decimals=2)} off",
                    sources=[_source(fig, "pct")],
                )
            )
    return found


def detect_runway_vs_milestone(
    facts: list[ComputedFact], index: ExtractionIndex
) -> list[Contradiction]:
    """A milestone promised past the cash-out date."""
    import re

    runway_fact = next((f for f in facts if f.key == "runway_months"), None)
    if runway_fact is None or not runway_fact.available:
        return []
    runway_months = runway_fact.value

    horizon_re = re.compile(
        r"(?P<n>\d{1,2})\s*(?:-|\s)?\s*months?\b(?P<tail>[^.]{0,60})", re.IGNORECASE
    )
    found: list[Contradiction] = []
    for page in index.pages():
        for chunk in page.searchable_raw.split("\n"):
            for m in horizon_re.finditer(chunk):
                months = int(m.group("n"))
                if months <= runway_months:
                    continue
                context = chunk.lower()
                if not any(
                    w in context
                    for w in ("milestone", "clearance", "approval", "launch",
                              "trial", "expected", "plan", "roadmap", "plan to")
                ):
                    continue
                found.append(
                    Contradiction(
                        kind="runway_vs_milestone",
                        metric="runway_months",
                        period=None,
                        summary=(
                            f"a milestone {months} months out is promised against "
                            f"{fmt_months(runway_months)} of computed runway"
                        ),
                        delta=f"{months - runway_months:.1f} months beyond cash-out",
                        sources=[
                            ClaimSource(
                                value=float(months),
                                display=f"{months} months",
                                source_file=page.source_file,
                                locator=page.locator,
                                quote=chunk.strip()[:240],
                            ),
                            *[
                                ClaimSource(
                                    value=runway_months,
                                    display=fmt_months(runway_months),
                                    source_file=i.source_file,
                                    locator=i.locator,
                                    quote=i.quote,
                                )
                                for i in runway_fact.inputs
                            ],
                        ],
                    )
                )
                break  # one per chunk
    return found


def detect_raise_vs_use_of_funds(
    figs: list[Figure], index: ExtractionIndex
) -> list[Contradiction]:
    """Use-of-funds line items that do not add up to the stated raise."""
    import re

    from ..extract.normalize import parse_money

    tol = tolerances()
    raise_figs = [f for f in figs if f.metric == "raise_target"]
    if not raise_figs:
        return []
    target = raise_figs[0]

    found: list[Contradiction] = []
    for page in index.pages():
        for chunk in page.searchable_raw.split("\n"):
            if "use of funds" not in chunk.lower() and "use of proceeds" not in chunk.lower():
                continue
            amounts = []
            for m in re.finditer(r"[$€£]\s?\d[\d,]*(?:\.\d+)?\s*(?:k|m|b)?", chunk, re.I):
                parsed = parse_money(m.group(0))
                if parsed:
                    amounts.append(parsed.value)
            if len(amounts) < 2:
                continue
            total = sum(amounts)
            limit = tol["raise_vs_use_of_funds_relative"]
            base = max(total, target.value)
            if base and abs(total - target.value) / base > limit:
                found.append(
                    Contradiction(
                        kind="raise_vs_use_of_funds",
                        metric="raise_target",
                        period=None,
                        summary=(
                            f"use of funds line items total {fmt_money(total)} against a "
                            f"stated raise of {fmt_money(target.value)}"
                        ),
                        delta=f"{fmt_money(abs(total - target.value))} unaccounted for",
                        sources=[
                            ClaimSource(
                                value=total,
                                display=fmt_money(total),
                                source_file=page.source_file,
                                locator=page.locator,
                                quote=chunk.strip()[:240],
                            ),
                            _source(target, "usd"),
                        ],
                    )
                )
    return found


def detect_concentration_vs_table(
    figs: list[Figure], index: ExtractionIndex
) -> list[Contradiction]:
    """A stated top-customer share against the share implied by a customer table."""
    tol = tolerances()
    stated = [f for f in figs if f.metric == "top_customer_pct"]
    if not stated:
        return []

    for table in index.tables():
        header = [c.lower() for c in (table.rows[0] if table.rows else [])]
        share_col = next(
            (i for i, c in enumerate(header) if "share" in c or "%" in c or "percent" in c),
            None,
        )
        if share_col is None or len(table.rows) < 2:
            continue
        shares: list[tuple[str, float]] = []
        for row in table.rows[1:]:
            if share_col >= len(row):
                continue
            from ..extract.normalize import parse_fraction_or_percent

            parsed = parse_fraction_or_percent(row[share_col])
            if parsed:
                shares.append((" | ".join(row), parsed.value))
        if not shares:
            continue
        top_row, top_share = max(shares, key=lambda s: s[1])
        for claim in stated:
            if not _disagrees(claim.value, top_share, "pct", "default_relative", tol):
                continue
            return [
                Contradiction(
                    kind="concentration_conflict",
                    metric="top_customer_pct",
                    period=None,
                    summary=(
                        f"top customer share is stated as {fmt_pct(claim.value)} but the "
                        f"customer table implies {fmt_pct(top_share)}"
                    ),
                    delta=f"{fmt_pct(abs(claim.value - top_share))} apart",
                    sources=[
                        _source(claim, "pct"),
                        ClaimSource(
                            value=top_share,
                            display=fmt_pct(top_share),
                            source_file=table.source_file,
                            locator=table.locator,
                            quote=top_row[:240],
                        ),
                    ],
                )
            ]
    return []


def detect_growth_claim_vs_series(
    figs: list[Figure], facts: list[ComputedFact]
) -> list[Contradiction]:
    """An asserted growth rate against the rate computable from the series."""
    tol = tolerances()
    computed = next((f for f in facts if f.key == "revenue_growth_pct"), None)
    if computed is None or not computed.available:
        return []
    found: list[Contradiction] = []
    for claim in [f for f in figs if f.metric == "growth_pct"]:
        if abs(claim.value - computed.value) <= tol["growth_rate_absolute"]:
            continue
        found.append(
            Contradiction(
                kind="growth_claim_conflict",
                metric="growth_pct",
                period=None,
                summary=(
                    f"growth is asserted at {fmt_pct(claim.value)} but the disclosed "
                    f"revenue series computes to {fmt_pct(computed.value)}"
                ),
                delta=f"{fmt_pct(abs(claim.value - computed.value))} apart",
                sources=[
                    _source(claim, "pct"),
                    *[
                        ClaimSource(
                            value=computed.value,
                            display=i.display,
                            source_file=i.source_file,
                            locator=i.locator,
                            quote=i.quote,
                        )
                        for i in computed.inputs
                    ],
                ],
            )
        )
    return found


def detect_all(
    index: ExtractionIndex, figs: list[Figure], facts: list[ComputedFact]
) -> list[Contradiction]:
    """Every detector, in a fixed order, de-duplicated."""
    ledger = ClaimLedger.from_figures(figs)
    found: list[Contradiction] = []
    found.extend(detect_metric_conflicts(ledger))
    found.extend(detect_cross_period_metric_conflicts(ledger))
    found.extend(detect_dated_vs_undated_same_metric(ledger))
    found.extend(detect_ownership_total(index, figs))
    found.extend(detect_runway_vs_milestone(facts, index))
    found.extend(detect_raise_vs_use_of_funds(figs, index))
    found.extend(detect_concentration_vs_table(figs, index))
    found.extend(detect_growth_claim_vs_series(figs, facts))

    seen: set[tuple] = set()
    unique: list[Contradiction] = []
    for c in found:
        key = (c.kind, c.metric, c.period, c.summary)
        if key in seen:
            continue
        seen.add(key)
        unique.append(c)
    return unique
