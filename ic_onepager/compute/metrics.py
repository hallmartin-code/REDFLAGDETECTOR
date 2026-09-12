"""Deterministic metric computation.

Rule 3 of the reviewer prompt says the model does no arithmetic. This module is
the other half of that promise: if a number can be derived from harvested
figures, it is derived here and handed to the model as a fact.
"""

from __future__ import annotations

from ..extract.figures import Figure, pick
from ..extract.normalize import (
    fmt_count,
    fmt_money,
    fmt_months,
    fmt_multiple,
    fmt_pct,
    period_year,
)
from .facts import ComputedFact, FactInput, unavailable

# Where a metric should preferentially be read from when several sources carry
# it. The financial model beats the deck for financial series; the deck beats
# the model for round terms, which models rarely restate correctly.
PREFER_MODEL = ("financial_model", "metrics", "cap_table", "deck")
PREFER_DECK = ("deck", "term_sheet", "financial_model")


def _inp(fig: Figure, label: str, display: str) -> FactInput:
    return FactInput(
        label=label,
        display=display,
        source_file=fig.source_file,
        locator=fig.locator,
        quote=fig.raw_text,
    )


def _latest(
    figs: list[Figure], metric: str, prefer_kind: tuple[str, ...] = ()
) -> Figure | None:
    """The current value of a point-in-time metric.

    Period dominates source preference: a stale figure from the preferred source
    is still stale, and reading last year's cash against last year's burn is how
    a four-month runway gets reported as twelve. Dated beats undated, later
    beats earlier, and only then does source kind break the tie.
    """
    candidates = [f for f in figs if f.metric == metric]
    if not candidates:
        return None

    def rank(f: Figure) -> tuple:
        year = period_year(f.period)
        kind_rank = (
            prefer_kind.index(f.source_kind)
            if f.source_kind in prefer_kind
            else len(prefer_kind)
        )
        return (1 if year is not None else 0, year or 0, -kind_rank, f.period or "")

    return max(candidates, key=rank)


# --------------------------------------------------------------------------
# individual metrics
# --------------------------------------------------------------------------
def runway(figs: list[Figure]) -> ComputedFact:
    cash = _latest(figs, "cash_on_hand", PREFER_MODEL)
    burn = _latest(figs, "burn_monthly", PREFER_MODEL)
    if cash is None or burn is None:
        missing = []
        if cash is None:
            missing.append("cash on hand")
        if burn is None:
            missing.append("monthly net burn")
        return unavailable(
            "runway_months", "Runway", "months",
            f"not computable: {' and '.join(missing)} not disclosed",
        )
    if burn.value <= 0:
        return unavailable(
            "runway_months", "Runway", "months",
            "not computable: disclosed monthly burn is zero or negative",
        )
    months = cash.value / burn.value
    return ComputedFact(
        key="runway_months",
        label="Runway",
        unit="months",
        value=months,
        display=fmt_months(months),
        formula=f"{fmt_money(cash.value)} cash / {fmt_money(burn.value)} monthly burn",
        inputs=[
            _inp(cash, "cash on hand", fmt_money(cash.value)),
            _inp(burn, "monthly net burn", fmt_money(burn.value)),
        ],
    )


def stated_runway(figs: list[Figure]) -> ComputedFact:
    fig = pick(figs, "runway_months", prefer_kind=PREFER_DECK)
    if fig is None:
        return unavailable(
            "runway_months_stated", "Runway (as stated)", "months",
            "the materials do not state a runway figure",
        )
    return ComputedFact(
        key="runway_months_stated",
        label="Runway (as stated)",
        unit="months",
        value=fig.value,
        display=fmt_months(fig.value),
        formula="as stated in the materials, not derived",
        inputs=[_inp(fig, "stated runway", fmt_months(fig.value))],
    )


def revenue_growth(figs: list[Figure]) -> ComputedFact:
    """Period-over-period growth from the two most recent revenue points."""
    for metric in ("revenue", "arr"):
        series = [
            f for f in figs
            if f.metric == metric and period_year(f.period) is not None
        ]
        # One value per period, preferring the financial model.
        by_period: dict[str, Figure] = {}
        for f in sorted(series, key=lambda x: PREFER_MODEL.index(x.source_kind)
                        if x.source_kind in PREFER_MODEL else 99):
            by_period.setdefault(f.period or "", f)
        ordered = sorted(by_period.values(), key=lambda f: (period_year(f.period) or 0, f.period or ""))
        if len(ordered) < 2:
            continue
        prior, latest = ordered[-2], ordered[-1]
        if prior.value <= 0:
            continue
        growth = (latest.value - prior.value) / prior.value
        return ComputedFact(
            key="revenue_growth_pct",
            label=f"{metric.upper()} growth",
            unit="pct",
            value=growth,
            display=fmt_pct(growth),
            formula=(
                f"({fmt_money(latest.value)} {latest.period} - {fmt_money(prior.value)} "
                f"{prior.period}) / {fmt_money(prior.value)}"
            ),
            inputs=[
                _inp(prior, f"{metric} {prior.period}", fmt_money(prior.value)),
                _inp(latest, f"{metric} {latest.period}", fmt_money(latest.value)),
            ],
        )
    return unavailable(
        "revenue_growth_pct", "Revenue growth", "pct",
        "not computable: fewer than two dated revenue or ARR figures disclosed",
    )


def current_revenue(figs: list[Figure]) -> ComputedFact:
    arr = _latest(figs, "arr", PREFER_MODEL)
    rev = _latest(figs, "revenue", PREFER_MODEL)
    chosen = arr or rev
    if chosen is None:
        return unavailable(
            "current_revenue", "ARR / revenue", "usd",
            "no revenue or ARR figure disclosed",
        )
    label = "ARR" if chosen.metric == "arr" else "Revenue"
    return ComputedFact(
        key="current_revenue",
        label=f"{label}{f' ({chosen.period})' if chosen.period else ''}",
        unit="usd",
        value=chosen.value,
        display=fmt_money(chosen.value),
        formula="as disclosed, latest period",
        inputs=[_inp(chosen, label.lower(), fmt_money(chosen.value))],
    )


def burn(figs: list[Figure]) -> ComputedFact:
    fig = _latest(figs, "burn_monthly", PREFER_MODEL)
    if fig is None:
        return unavailable("burn_monthly", "Net monthly burn", "usd", "burn not disclosed")
    return ComputedFact(
        key="burn_monthly", label="Net monthly burn", unit="usd",
        value=fig.value, display=fmt_money(fig.value),
        formula="as disclosed",
        inputs=[_inp(fig, "monthly net burn", fmt_money(fig.value))],
    )


def burn_trend(figs: list[Figure]) -> ComputedFact:
    series = [f for f in figs if f.metric == "burn_monthly" and period_year(f.period)]
    by_period: dict[str, Figure] = {}
    for f in series:
        by_period.setdefault(f.period or "", f)
    ordered = sorted(by_period.values(), key=lambda f: (period_year(f.period) or 0,))
    if len(ordered) < 2:
        return unavailable(
            "burn_trend_pct", "Burn trend", "pct",
            "not computable: fewer than two dated burn figures disclosed",
        )
    prior, latest = ordered[-2], ordered[-1]
    if prior.value <= 0:
        return unavailable("burn_trend_pct", "Burn trend", "pct", "prior burn is zero")
    change = (latest.value - prior.value) / prior.value
    return ComputedFact(
        key="burn_trend_pct", label="Burn trend", unit="pct",
        value=change, display=fmt_pct(change),
        formula=(
            f"({fmt_money(latest.value)} {latest.period} - {fmt_money(prior.value)} "
            f"{prior.period}) / {fmt_money(prior.value)}"
        ),
        inputs=[
            _inp(prior, f"burn {prior.period}", fmt_money(prior.value)),
            _inp(latest, f"burn {latest.period}", fmt_money(latest.value)),
        ],
    )


def gross_margin(figs: list[Figure]) -> ComputedFact:
    fig = _latest(figs, "gross_margin_pct", PREFER_MODEL)
    if fig is None:
        return unavailable(
            "gross_margin_pct", "Gross margin", "pct", "gross margin not disclosed"
        )
    return ComputedFact(
        key="gross_margin_pct", label="Gross margin", unit="pct",
        value=fig.value, display=fmt_pct(fig.value),
        formula="as disclosed",
        inputs=[_inp(fig, "gross margin", fmt_pct(fig.value))],
    )


def ltv_cac(figs: list[Figure]) -> ComputedFact:
    stated = pick(figs, "ltv_cac_ratio", prefer_kind=PREFER_DECK)
    ltv = pick(figs, "ltv", prefer_kind=PREFER_MODEL)
    cac = pick(figs, "cac", prefer_kind=PREFER_MODEL)
    if ltv is not None and cac is not None and cac.value > 0:
        ratio = ltv.value / cac.value
        fact = ComputedFact(
            key="ltv_cac_ratio", label="LTV / CAC", unit="x",
            value=ratio, display=fmt_multiple(ratio),
            formula=f"{fmt_money(ltv.value)} LTV / {fmt_money(cac.value)} CAC",
            inputs=[
                _inp(ltv, "LTV", fmt_money(ltv.value)),
                _inp(cac, "CAC", fmt_money(cac.value)),
            ],
        )
        if stated is not None and abs(stated.value - ratio) > 0.2:
            fact.note = (
                f"the materials state {fmt_multiple(stated.value)}, which does not "
                f"match the disclosed LTV and CAC"
            )
        return fact
    if stated is not None:
        return ComputedFact(
            key="ltv_cac_ratio", label="LTV / CAC", unit="x",
            value=stated.value, display=fmt_multiple(stated.value),
            formula="as stated; underlying LTV and CAC not both disclosed so the ratio could not be re-derived",
            inputs=[_inp(stated, "stated LTV/CAC", fmt_multiple(stated.value))],
        )
    return unavailable(
        "ltv_cac_ratio", "LTV / CAC", "x",
        "not computable: neither a stated ratio nor both LTV and CAC disclosed",
    )


def cac_payback(figs: list[Figure]) -> ComputedFact:
    fig = pick(figs, "cac_payback_months", prefer_kind=PREFER_DECK)
    if fig is not None:
        return ComputedFact(
            key="cac_payback_months", label="CAC payback", unit="months",
            value=fig.value, display=fmt_months(fig.value),
            formula="as disclosed",
            inputs=[_inp(fig, "CAC payback", fmt_months(fig.value))],
        )
    return unavailable(
        "cac_payback_months", "CAC payback", "months", "CAC payback not disclosed"
    )


def churn(figs: list[Figure]) -> ComputedFact:
    fig = pick(figs, "churn_gross_pct", prefer_kind=PREFER_MODEL)
    if fig is None:
        return unavailable(
            "churn_gross_pct", "Gross churn", "pct",
            "no churn figure disclosed anywhere in the materials",
        )
    return ComputedFact(
        key="churn_gross_pct", label="Gross churn", unit="pct",
        value=fig.value, display=fmt_pct(fig.value),
        formula="as disclosed",
        inputs=[_inp(fig, "gross churn", fmt_pct(fig.value))],
    )


def nrr(figs: list[Figure]) -> ComputedFact:
    fig = pick(figs, "nrr_pct", prefer_kind=PREFER_MODEL)
    if fig is None:
        return unavailable("nrr_pct", "Net revenue retention", "pct", "NRR not disclosed")
    return ComputedFact(
        key="nrr_pct", label="Net revenue retention", unit="pct",
        value=fig.value, display=fmt_pct(fig.value),
        formula="as disclosed",
        inputs=[_inp(fig, "NRR", fmt_pct(fig.value))],
    )


def raise_and_valuation(figs: list[Figure]) -> list[ComputedFact]:
    out: list[ComputedFact] = []
    raise_f = pick(figs, "raise_target", prefer_kind=PREFER_DECK)
    pre_f = pick(figs, "pre_money", prefer_kind=PREFER_DECK)
    post_f = pick(figs, "post_money", prefer_kind=PREFER_DECK)

    out.append(
        ComputedFact(
            key="raise_target", label="Raise", unit="usd",
            value=raise_f.value, display=fmt_money(raise_f.value),
            formula="as disclosed",
            inputs=[_inp(raise_f, "raise", fmt_money(raise_f.value))],
        )
        if raise_f
        else unavailable("raise_target", "Raise", "usd", "round size not disclosed")
    )
    out.append(
        ComputedFact(
            key="pre_money", label="Pre-money", unit="usd",
            value=pre_f.value, display=fmt_money(pre_f.value),
            formula="as disclosed",
            inputs=[_inp(pre_f, "pre-money", fmt_money(pre_f.value))],
        )
        if pre_f
        else unavailable("pre_money", "Pre-money", "usd", "pre-money valuation not disclosed")
    )

    # Post-money and dilution
    if pre_f and raise_f:
        post = pre_f.value + raise_f.value
        out.append(
            ComputedFact(
                key="post_money", label="Post-money (implied)", unit="usd",
                value=post, display=fmt_money(post),
                formula=f"{fmt_money(pre_f.value)} pre + {fmt_money(raise_f.value)} raise",
                inputs=[
                    _inp(pre_f, "pre-money", fmt_money(pre_f.value)),
                    _inp(raise_f, "raise", fmt_money(raise_f.value)),
                ],
            )
        )
        dilution = raise_f.value / post if post > 0 else None
        out.append(
            ComputedFact(
                key="round_dilution_pct", label="Round dilution (implied)", unit="pct",
                value=dilution, display=fmt_pct(dilution),
                formula=f"{fmt_money(raise_f.value)} raise / {fmt_money(post)} post-money",
                inputs=[
                    _inp(raise_f, "raise", fmt_money(raise_f.value)),
                    _inp(pre_f, "pre-money", fmt_money(pre_f.value)),
                ],
            )
            if dilution is not None
            else unavailable(
                "round_dilution_pct", "Round dilution (implied)", "pct",
                "not computable: implied post-money is zero",
            )
        )
    else:
        missing = "pre-money valuation" if not pre_f else "round size"
        out.append(unavailable(
            "post_money", "Post-money (implied)", "usd",
            f"not computable: {missing} not disclosed",
        ))
        out.append(unavailable(
            "round_dilution_pct", "Round dilution (implied)", "pct",
            f"not computable: {missing} not disclosed",
        ))

    # Implied revenue multiple
    rev = current_revenue(figs)
    basis = pre_f or post_f
    if basis is not None and rev.available and rev.value and rev.value > 0:
        multiple = basis.value / rev.value
        basis_label = "pre-money" if pre_f else "post-money"
        out.append(
            ComputedFact(
                key="implied_revenue_multiple",
                label=f"Implied {basis_label} / {rev.label.split(' (')[0]}",
                unit="x",
                value=multiple,
                display=fmt_multiple(multiple),
                formula=f"{fmt_money(basis.value)} {basis_label} / {fmt_money(rev.value)}",
                inputs=[
                    _inp(basis, basis_label, fmt_money(basis.value)),
                    *rev.inputs,
                ],
            )
        )
    else:
        reason = (
            "valuation not disclosed" if basis is None
            else "no revenue or ARR figure disclosed"
        )
        out.append(unavailable(
            "implied_revenue_multiple", "Implied revenue multiple", "x",
            f"not computable: {reason}",
        ))
    return out


def headcount(figs: list[Figure]) -> ComputedFact:
    fig = _latest(figs, "headcount", PREFER_MODEL)
    if fig is None:
        return unavailable("headcount", "Headcount", "count", "headcount not disclosed")
    return ComputedFact(
        key="headcount", label="Headcount", unit="count",
        value=fig.value, display=fmt_count(fig.value),
        formula="as disclosed, latest period",
        inputs=[_inp(fig, "headcount", fmt_count(fig.value))],
    )


def concentration(figs: list[Figure]) -> list[ComputedFact]:
    out: list[ComputedFact] = []
    for key, metric, label in (
        ("top_customer_pct", "top_customer_pct", "Top customer share of revenue"),
        ("top3_customer_pct", "top3_customer_pct", "Top 3 customer share of revenue"),
    ):
        fig = pick(figs, metric, prefer_kind=PREFER_MODEL)
        out.append(
            ComputedFact(
                key=key, label=label, unit="pct",
                value=fig.value, display=fmt_pct(fig.value),
                formula="as disclosed",
                inputs=[_inp(fig, label.lower(), fmt_pct(fig.value))],
            )
            if fig
            else unavailable(key, label, "pct", "customer concentration not disclosed")
        )
    return out


def compute_metrics(figs: list[Figure]) -> list[ComputedFact]:
    """Every metric, in a fixed order so two runs produce identical output."""
    facts: list[ComputedFact] = [
        current_revenue(figs),
        revenue_growth(figs),
        gross_margin(figs),
        burn(figs),
        burn_trend(figs),
        runway(figs),
        stated_runway(figs),
        churn(figs),
        nrr(figs),
        ltv_cac(figs),
        cac_payback(figs),
        headcount(figs),
    ]
    facts.extend(concentration(figs))
    facts.extend(raise_and_valuation(figs))
    return facts
