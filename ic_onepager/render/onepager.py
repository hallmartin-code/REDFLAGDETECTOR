"""The single-page layout engine.

Measure, then reduce, then draw - in that order. The page is never drawn
speculatively and never allowed to spill: the flowables are measured against the
frame first, the overflow ladder is walked until they fit, and only the winning
state is rendered. If even the last rung does not fit, the most aggressive state
is drawn and the shortfall is recorded rather than silently paginated.
"""

from __future__ import annotations

import logging
from pathlib import Path

from reportlab.lib.pagesizes import LETTER
from reportlab.lib.units import inch
from reportlab.pdfgen import canvas as pdfcanvas
from reportlab.platypus import Frame, Paragraph, Spacer

from ..config import BrandTokens, get_brand
from ..models import Analysis, OmittedFromPdf
from . import components as C
from .overflow import ReductionState, ladder, omissions, overflow_note

log = logging.getLogger(__name__)

MARGIN = 0.5 * inch
PAGE_W, PAGE_H = LETTER
FRAME_W = PAGE_W - 2 * MARGIN
FRAME_H = PAGE_H - 2 * MARGIN


def _measure(flowables: list, width: float) -> float:
    """Exact stacked height. Components avoid spaceBefore/After so this is true."""
    total = 0.0
    for f in flowables:
        _, h = f.wrap(width, 1_000_000)
        total += h
    return total


def _build(
    analysis: Analysis,
    state: ReductionState,
    styles: C.Styles,
    brand: BrandTokens,
    width: float,
) -> list:
    findings = state.findings(analysis.findings)

    flow: list = []
    flow += C.header(analysis, styles, brand, width)
    flow += C.verdict_block(analysis, styles, brand, width)
    flow += C.metric_strip(
        analysis, styles, brand, width,
        keys=list(state.metric_keys) if state.metric_keys else None,
    )

    flow.append(C.section_heading("Red flags", styles))
    flow.append(Spacer(1, 2))
    flow += C.flag_rows(
        findings, styles, brand, width, compress_concern=state.compress_concern
    )

    note = overflow_note(state, analysis)
    if note:
        flow.append(Spacer(1, 2))
        flow.append(Paragraph(note, styles.locator))

    gaps = C.disclosure_gaps(
        analysis.disclosure_gaps, styles, width, collapsed=state.collapse_gaps
    )
    if gaps:
        flow.append(Spacer(1, 6))
        flow.append(C.section_heading("Disclosure gaps", styles))
        flow.append(Spacer(1, 2))
        flow += gaps

    asks = C.diligence_asks(findings, styles)
    if asks:
        flow.append(Spacer(1, 6))
        flow.append(C.section_heading("Diligence asks", styles))
        flow.append(Spacer(1, 2))
        flow += asks

    return flow


class RenderResult:
    def __init__(self, path: Path, omitted: list[OmittedFromPdf], step: int,
                 fitted: bool, used_height: float) -> None:
        self.path = path
        self.omitted = omitted
        self.step = step
        self.fitted = fitted
        self.used_height = used_height


def render_onepager(
    analysis: Analysis,
    out_path: Path,
    *,
    brand: BrandTokens | None = None,
    max_flags: int = 8,
) -> RenderResult:
    brand = brand or get_brand()
    styles = C.Styles(brand, body_pt=9.0)

    footer_flow = C.footer(analysis, styles, brand, FRAME_W)
    footer_h = _measure(footer_flow, FRAME_W)
    body_budget = FRAME_H - footer_h - 4  # 4pt breathing room above the footer

    chosen: ReductionState | None = None
    chosen_flow: list = []
    fitted = False
    used = 0.0

    for state in ladder(analysis, max_flags):
        flow = _build(analysis, state, styles, brand, FRAME_W)
        height = _measure(flow, FRAME_W)
        chosen, chosen_flow, used = state, flow, height
        if height <= body_budget:
            fitted = True
            break

    if not fitted:
        # Every rung exhausted. Draw the most aggressive state and say so; the
        # alternative is a second page, which is never acceptable.
        log.warning(
            "content still exceeds one page after the full overflow ladder "
            "(%.1fpt of %.1fpt); drawing the most reduced state",
            used, body_budget,
        )

    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    canvas = pdfcanvas.Canvas(str(out_path), pagesize=LETTER)
    canvas.setTitle(f"{analysis.company.company_name} - IC screening one-pager")
    canvas.setAuthor(brand.wordmark)
    canvas.setSubject("Investment committee screening memo")

    body_frame = Frame(
        MARGIN, MARGIN + footer_h + 4, FRAME_W, body_budget,
        leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0,
        showBoundary=0,
    )
    body_frame.addFromList(list(chosen_flow), canvas)

    footer_frame = Frame(
        MARGIN, MARGIN, FRAME_W, footer_h,
        leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0,
        showBoundary=0,
    )
    footer_frame.addFromList(list(footer_flow), canvas)

    canvas.showPage()  # exactly one page: save() never adds another
    canvas.save()

    omitted = omissions(chosen, analysis, max_flags)
    if not fitted:
        omitted.append(OmittedFromPdf(
            kind="finding",
            ref="(layout)",
            reason=(
                f"content exceeded the page even at the last overflow step; "
                f"required {used:.0f}pt of {body_budget:.0f}pt available"
            ),
        ))

    return RenderResult(out_path, omitted, chosen.step, fitted, used)
