"""Fit-to-one-page policy.

The ladder is fixed and ordered, and every rung is recorded. Nothing disappears
from the PDF without a corresponding entry in `omitted_from_pdf`, so a reader of
the JSON can always tell what the page could not hold.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Iterator

from ..compute.facts import ranking_weights
from ..models import Analysis, Finding, OmittedFromPdf

PRIORITY_FLOOR = ranking_weights().get("pdf_priority_floor", 20)


@dataclass(frozen=True)
class ReductionState:
    """One rung of the ladder: what the page is currently trying to show."""

    dropped_finding_ids: tuple[str, ...] = ()
    compress_concern: bool = False
    metric_keys: tuple[str, ...] | None = None  # None = all six
    collapse_gaps: bool = False
    max_flag_rows: int | None = None  # None = unlimited
    step: int = 0

    def findings(self, all_findings: list[Finding]) -> list[Finding]:
        kept = [f for f in all_findings if f.id not in self.dropped_finding_ids]
        if self.max_flag_rows is not None:
            kept = kept[: self.max_flag_rows]
        return kept


def ladder(analysis: Analysis, max_flags: int) -> Iterator[ReductionState]:
    """Successively more aggressive states, in the order the spec fixes.

    Step 1 drops sub-floor findings one at a time rather than all at once, so a
    page that only needs to lose one keeps the rest.
    """
    findings = analysis.findings
    state = ReductionState(max_flag_rows=max_flags if max_flags > 0 else None)
    yield state

    # Step 1 - drop findings below the priority floor, lowest first.
    droppable = sorted(
        (f for f in findings if f.priority < PRIORITY_FLOOR),
        key=lambda f: (f.priority, f.id),
    )
    dropped: list[str] = []
    for f in droppable:
        dropped.append(f.id)
        state = replace(state, dropped_finding_ids=tuple(dropped), step=1)
        yield state

    # Step 2 - compress concern to its first sentence.
    state = replace(state, compress_concern=True, step=2)
    yield state

    # Step 3 - six metric cells down to four.
    from .components import METRIC_REDUCED

    state = replace(state, metric_keys=tuple(METRIC_REDUCED), step=3)
    yield state

    # Step 4 - collapse disclosure gaps to blocking items plus a count.
    state = replace(state, collapse_gaps=True, step=4)
    yield state

    # Step 5 - truncate the flags table, one row at a time down to a floor of 3.
    visible = len(state.findings(findings))
    for rows in range(visible - 1, 2, -1):
        state = replace(state, max_flag_rows=rows, step=5)
        yield state


def omissions(state: ReductionState, analysis: Analysis, max_flags: int) -> list[OmittedFromPdf]:
    """Everything the chosen state removed from the page, with its reason."""
    out: list[OmittedFromPdf] = []
    by_id = {f.id: f for f in analysis.findings}

    for fid in state.dropped_finding_ids:
        f = by_id.get(fid)
        out.append(OmittedFromPdf(
            kind="finding",
            ref=fid,
            reason=(
                f"priority {f.priority} is below the {PRIORITY_FLOOR} floor and the "
                f"page could not hold it (overflow step 1)"
                if f else "dropped by overflow step 1"
            ),
        ))

    if state.compress_concern:
        out.append(OmittedFromPdf(
            kind="concern_text",
            ref="all findings",
            reason="concern compressed to its first sentence (overflow step 2)",
        ))

    if state.metric_keys is not None:
        from .components import METRIC_CELLS

        for key, label in METRIC_CELLS:
            if key not in state.metric_keys:
                out.append(OmittedFromPdf(
                    kind="metric_cell",
                    ref=key,
                    reason=f"metric strip reduced to four cells, {label} dropped (overflow step 3)",
                ))

    if state.collapse_gaps:
        non_blocking = [g for g in analysis.disclosure_gaps if not g.blocks_stage]
        for g in non_blocking:
            out.append(OmittedFromPdf(
                kind="disclosure_gap",
                ref=g.item,
                reason="disclosure gaps collapsed to blocking items only (overflow step 4)",
            ))

    shown = {f.id for f in state.findings(analysis.findings)}
    for f in analysis.findings:
        if f.id in shown or f.id in state.dropped_finding_ids:
            continue
        reason = (
            f"table truncated to {state.max_flag_rows} rows to fit one page (overflow step 5)"
            if state.step >= 5
            else f"beyond the --max-flags limit of {max_flags}"
        )
        out.append(OmittedFromPdf(kind="finding", ref=f.id, reason=reason))

    return out


def overflow_note(state: ReductionState, analysis: Analysis) -> str | None:
    """The '+N additional findings' line, when the table was cut."""
    shown = len(state.findings(analysis.findings))
    total = len(analysis.findings)
    hidden = total - shown
    if hidden <= 0:
        return None
    return (
        f"+{hidden} additional finding{'s' if hidden != 1 else ''} "
        f"in the full analysis JSON"
    )
