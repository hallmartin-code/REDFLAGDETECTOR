"""Flowables for each zone of the one-pager.

Measurement must be exact, so no flowable here uses spaceBefore/spaceAfter -
Platypus applies those during frame layout rather than in wrap(), which would
make the fit calculation lie. Vertical rhythm comes from explicit Spacers.
"""

from __future__ import annotations

from reportlab.lib import colors
from reportlab.lib.enums import TA_LEFT, TA_RIGHT
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import inch
from reportlab.platypus import Flowable, Paragraph, Spacer, Table, TableStyle

from ..config import BrandTokens
from ..models import Analysis
from .fonts import resolve_fonts

# Severity presentation. `tint` is the fill lightness applied on top of the hue
# so the ladder survives greyscale printing: the chips differ in density even
# when colour is gone, and the word itself is always printed.
SEVERITY_ORDER = ("critical", "high", "medium", "low")

# Target relative luminance per severity chip. Two constraints meet here and
# they pull in opposite directions:
#   * the chips must stay distinguishable with the colour removed, so the
#     luminances must be separated by a visible step; and
#   * the chip label is white, so every fill must stay dark enough to carry it
#     at 4.5:1 -- which caps luminance at 0.183.
# Lightening the fills to separate them (the obvious approach) breaks the
# second constraint, so separation is taken downward instead: all four sit in
# the dark band, stepping by ~0.042.
SEVERITY_LUMINANCE = {
    "critical": 0.055,
    "high": 0.097,
    "medium": 0.139,
    "low": 0.181,
}
# Retained for callers that want the ordering without the colour maths.
SEVERITY_TINT = {"critical": 1.00, "high": 0.82, "medium": 0.60, "low": 0.38}

WHITE_TEXT_MAX_LUMINANCE = 0.183

RECOMMENDATION_LABEL = {
    "pass": "PASS",
    "watch": "WATCH",
    "advance_with_conditions": "ADVANCE / CONDITIONS",
    "advance": "ADVANCE",
}


def _hex(value: str) -> colors.Color:
    return colors.HexColor(value)


def luminance(colour: colors.Color) -> float:
    return 0.2126 * colour.red + 0.7152 * colour.green + 0.0722 * colour.blue


def _at_luminance(base: colors.Color, target: float) -> colors.Color:
    """Scale a hue to land on a target luminance, keeping its character.

    Scaling the channels uniformly preserves the hue; if that would push a
    channel past 1 the colour is mixed toward white instead, which is the only
    way to raise luminance once a channel saturates.
    """
    current = luminance(base)
    if current <= 0:
        return colors.Color(target, target, target)
    k = target / current
    r, g, b = base.red * k, base.green * k, base.blue * k
    peak = max(r, g, b)
    if peak > 1.0:
        r, g, b = r / peak, g / peak, b / peak
        deficit = target - luminance(colors.Color(r, g, b))
        if deficit > 0:  # saturated: lift the remainder toward white
            mix = min(1.0, deficit / max(1e-6, 1.0 - luminance(colors.Color(r, g, b))))
            r, g, b = (c + (1.0 - c) * mix for c in (r, g, b))
    return colors.Color(min(r, 1.0), min(g, 1.0), min(b, 1.0))


def severity_fill(brand: BrandTokens, severity: str) -> colors.Color:
    base = _hex(getattr(brand, f"sev_{severity}", brand.sev_low))
    target = SEVERITY_LUMINANCE.get(severity, SEVERITY_LUMINANCE["low"])
    return _at_luminance(base, target)


class Styles:
    """Every text style on the page, built once from the brand tokens."""

    def __init__(self, brand: BrandTokens, body_pt: float = 9.0) -> None:
        ink = _hex(brand.ink)
        muted = _hex(brand.ink_muted)
        self.body_pt = body_pt
        self.fonts = resolve_fonts()
        regular, bold = self.fonts.regular, self.fonts.bold

        self.title = ParagraphStyle(
            "title", fontName=bold, fontSize=17, leading=19, textColor=ink
        )
        self.subtitle = ParagraphStyle(
            "subtitle", fontName=regular, fontSize=8, leading=10, textColor=muted
        )
        self.wordmark = ParagraphStyle(
            "wordmark", fontName=bold, fontSize=9, leading=11,
            textColor=muted, alignment=TA_RIGHT,
        )
        self.lead = ParagraphStyle(
            "lead", fontName=bold, fontSize=10.5, leading=13, textColor=ink
        )
        self.verdict_meta = ParagraphStyle(
            "verdict_meta", fontName=regular, fontSize=7.5, leading=9.5,
            textColor=muted, alignment=TA_RIGHT,
        )
        self.metric_label = ParagraphStyle(
            "metric_label", fontName=regular, fontSize=7, leading=8.5, textColor=muted
        )
        self.metric_value = ParagraphStyle(
            "metric_value", fontName=bold, fontSize=10, leading=12, textColor=ink
        )
        self.metric_missing = ParagraphStyle(
            "metric_missing", fontName=regular, fontSize=8, leading=12, textColor=muted
        )
        self.section = ParagraphStyle(
            "section", fontName=bold, fontSize=7.5, leading=9,
            textColor=muted, spaceBefore=0, spaceAfter=0,
        )
        self.flag_title = ParagraphStyle(
            "flag_title", fontName=bold, fontSize=body_pt,
            leading=body_pt + 2, textColor=ink,
        )
        self.flag_body = ParagraphStyle(
            "flag_body", fontName=regular, fontSize=body_pt - 0.5,
            leading=body_pt + 1.5, textColor=ink,
        )
        self.locator = ParagraphStyle(
            "locator", fontName=regular, fontSize=7, leading=8.5,
            textColor=muted, alignment=TA_RIGHT,
        )
        self.gaps = ParagraphStyle(
            "gaps", fontName=regular, fontSize=body_pt - 0.5,
            leading=body_pt + 1, textColor=ink,
        )
        self.footer = ParagraphStyle(
            "footer", fontName=regular, fontSize=7, leading=8.5, textColor=muted
        )
        self.chip = ParagraphStyle(
            "chip", fontName=bold, fontSize=7, leading=8.5,
            textColor=colors.white, alignment=TA_LEFT,
        )


class Rule(Flowable):
    """A hairline. Height is exactly the line weight plus its padding."""

    def __init__(self, width: float, colour: colors.Color, pad: float = 3.0,
                 weight: float = 0.5) -> None:
        super().__init__()
        self.width = width
        self.colour = colour
        self.pad = pad
        self.weight = weight

    def wrap(self, *_):
        return self.width, self.weight + self.pad * 2

    def draw(self):
        self.canv.setStrokeColor(self.colour)
        self.canv.setLineWidth(self.weight)
        self.canv.line(0, self.pad, self.width, self.pad)


def _esc(text: str | None) -> str:
    """Escape for Platypus markup, folding glyphs the font cannot represent."""
    if not text:
        return ""
    text = resolve_fonts().fold(str(text))
    return (
        text.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )


# --------------------------------------------------------------------------
# zone 1 - header
# --------------------------------------------------------------------------
def header(analysis: Analysis, styles: Styles, brand: BrandTokens, width: float) -> list:
    company = analysis.company
    descriptor_parts = [
        p for p in (company.sector, company.stage, company.location) if p
    ]
    descriptor = " · ".join(_esc(p) for p in descriptor_parts)
    run_date = analysis.run.run_timestamp.split("T")[0]

    left = [Paragraph(_esc(company.company_name), styles.title)]
    meta = " · ".join(x for x in (descriptor, run_date) if x)
    if meta:
        left.append(Paragraph(meta, styles.subtitle))

    right = [Paragraph(_esc(brand.wordmark), styles.wordmark)]
    if brand.logo_path and brand.logo_path.exists():
        from reportlab.platypus import Image

        try:
            right = [Image(str(brand.logo_path), width=0.9 * inch, height=0.33 * inch)]
        except Exception:
            pass  # a broken logo must not fail the document

    table = Table(
        [[left, right]],
        colWidths=[width * 0.74, width * 0.26],
        style=TableStyle([
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("LEFTPADDING", (0, 0), (-1, -1), 0),
            ("RIGHTPADDING", (0, 0), (-1, -1), 0),
            ("TOPPADDING", (0, 0), (-1, -1), 0),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
        ]),
    )
    return [table, Rule(width, _hex(brand.rule), pad=4)]


# --------------------------------------------------------------------------
# zone 2 - verdict
# --------------------------------------------------------------------------
def verdict_block(analysis: Analysis, styles: Styles, brand: BrandTokens,
                  width: float) -> list:
    v = analysis.verdict
    label = RECOMMENDATION_LABEL.get(v.recommendation, v.recommendation.upper())
    chip_fill = (
        severity_fill(brand, "critical") if v.recommendation == "pass"
        else severity_fill(brand, "medium") if v.recommendation == "watch"
        else _hex(brand.ink)
    )

    chip = Table(
        [[Paragraph(label, styles.chip)]],
        colWidths=[width * 0.17],
        style=TableStyle([
            ("BACKGROUND", (0, 0), (-1, -1), chip_fill),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("LEFTPADDING", (0, 0), (-1, -1), 5),
            ("RIGHTPADDING", (0, 0), (-1, -1), 5),
            ("TOPPADDING", (0, 0), (-1, -1), 4),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ]),
    )

    meta = Paragraph(
        f"Confidence {_esc(v.confidence)}<br/>Data coverage {analysis.data_coverage_pct}%",
        styles.verdict_meta,
    )
    body = [Paragraph(_esc(v.one_line), styles.lead)]
    if v.recommendation == "advance_with_conditions" and v.conditions:
        body.append(
            Paragraph(
                "Conditions: " + "; ".join(_esc(c) for c in v.conditions),
                styles.flag_body,
            )
        )

    table = Table(
        [[chip, body, meta]],
        colWidths=[width * 0.19, width * 0.63, width * 0.18],
        style=TableStyle([
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("LEFTPADDING", (0, 0), (0, 0), 0),
            ("LEFTPADDING", (1, 0), (-1, -1), 7),
            ("RIGHTPADDING", (0, 0), (-1, -1), 0),
            ("TOPPADDING", (0, 0), (-1, -1), 5),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
            ("BACKGROUND", (0, 0), (-1, -1), _hex(brand.band)),
        ]),
    )
    return [table, Spacer(1, 6)]


# --------------------------------------------------------------------------
# zone 3 - metric strip
# --------------------------------------------------------------------------
METRIC_CELLS = [
    ("raise_target", "RAISE"),
    ("pre_money", "PRE-MONEY"),
    ("current_revenue", "ARR / REVENUE"),
    ("revenue_growth_pct", "GROWTH"),
    ("runway_months", "RUNWAY"),
    ("burn_monthly", "BURN"),
]
METRIC_REDUCED = ["raise_target", "runway_months", "current_revenue", "revenue_growth_pct"]


def metric_strip(analysis: Analysis, styles: Styles, brand: BrandTokens,
                 width: float, *, keys: list[str] | None = None) -> list:
    facts = {f.get("key"): f for f in analysis.computed_facts}
    wanted = keys or [k for k, _ in METRIC_CELLS]
    labels = dict(METRIC_CELLS)

    cells = []
    for key in wanted:
        fact = facts.get(key) or {}
        value = fact.get("display") or "Not disclosed"
        disclosed = fact.get("value") is not None
        label = labels.get(key, key.replace("_", " ").upper())
        cells.append([
            Paragraph(label, styles.metric_label),
            Paragraph(
                _esc(value),
                styles.metric_value if disclosed else styles.metric_missing,
            ),
        ])

    col = width / len(cells)
    table = Table(
        [cells],
        colWidths=[col] * len(cells),
        style=TableStyle([
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("LEFTPADDING", (0, 0), (-1, -1), 0),
            ("RIGHTPADDING", (0, 0), (-1, -1), 6),
            ("TOPPADDING", (0, 0), (-1, -1), 3),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
            ("LINEBEFORE", (1, 0), (-1, -1), 0.5, _hex(brand.rule)),
        ]),
    )
    return [table, Rule(width, _hex(brand.rule), pad=3)]


# --------------------------------------------------------------------------
# zone 4 - red flags
# --------------------------------------------------------------------------
def flag_rows(findings: list, styles: Styles, brand: BrandTokens, width: float,
              *, compress_concern: bool = False) -> list:
    if not findings:
        return [Paragraph(
            "No findings survived the citation gate. See the analysis JSON.",
            styles.flag_body,
        )]

    chip_w = width * 0.085
    loc_w = width * 0.20
    body_w = width - chip_w - loc_w

    rows = []
    style_cmds = [
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (0, -1), 0),
        ("LEFTPADDING", (1, 0), (-1, -1), 6),
        ("RIGHTPADDING", (0, 0), (-1, -1), 0),
        ("TOPPADDING", (0, 0), (-1, -1), 3.5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3.5),
    ]

    for i, f in enumerate(findings):
        chip = Table(
            [[Paragraph(f.severity[:4].upper(), styles.chip)]],
            colWidths=[chip_w],
            style=TableStyle([
                ("BACKGROUND", (0, 0), (-1, -1), severity_fill(brand, f.severity)),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("LEFTPADDING", (0, 0), (-1, -1), 3),
                ("RIGHTPADDING", (0, 0), (-1, -1), 3),
                ("TOPPADDING", (0, 0), (-1, -1), 2),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
            ]),
        )

        concern = f.concern or ""
        if compress_concern:
            concern = _first_sentence(concern)
        detail = _esc(concern)
        if f.quantification:
            quant = f"<b>{_esc(f.quantification)}</b>"
            detail = f"{detail} {quant}" if detail else quant

        body = [Paragraph(_esc(f.title), styles.flag_title)]
        if detail:
            body.append(Paragraph(detail, styles.flag_body))

        ev = f.evidence[0] if f.evidence else None
        loc = f"{_esc(ev.source_file)}<br/>{_esc(ev.locator)}" if ev else ""

        rows.append([chip, body, Paragraph(loc, styles.locator)])
        if i:
            style_cmds.append(("LINEABOVE", (0, i), (-1, i), 0.4, _hex(brand.rule)))

    return [Table(rows, colWidths=[chip_w, body_w, loc_w], style=TableStyle(style_cmds))]


def _first_sentence(text: str) -> str:
    import re

    match = re.search(r"(.+?[.!?])(\s|$)", text.strip())
    return match.group(1) if match else text.strip()


def section_heading(label: str, styles: Styles) -> Paragraph:
    return Paragraph(label.upper(), styles.section)


# --------------------------------------------------------------------------
# zone 5 - disclosure gaps
# --------------------------------------------------------------------------
def disclosure_gaps(gaps: list, styles: Styles, width: float,
                    *, collapsed: bool = False) -> list:
    if not gaps:
        return []
    blocking = [g for g in gaps if g.blocks_stage]
    others = [g for g in gaps if not g.blocks_stage]

    if collapsed:
        parts = [f"<b>{_esc(g.item)}</b>" for g in blocking]
        if others:
            parts.append(f"and {len(others)} further gap{'s' if len(others) != 1 else ''}")
        text = ", ".join(parts) if parts else f"{len(gaps)} disclosure gaps"
    else:
        text = ", ".join(
            [f"<b>{_esc(g.item)}</b>" for g in blocking] + [_esc(g.item) for g in others]
        )
    return [Paragraph(text, styles.gaps)]


# --------------------------------------------------------------------------
# zone 6 - diligence asks
# --------------------------------------------------------------------------
def diligence_asks(findings: list, styles: Styles, limit: int = 3) -> list:
    asks = [f.diligence_ask for f in findings if f.diligence_ask][:limit]
    if not asks:
        return []
    text = "  ".join(f"<b>{i}.</b> {_esc(a)}" for i, a in enumerate(asks, start=1))
    return [Paragraph(text, styles.gaps)]


# --------------------------------------------------------------------------
# zone 7 - footer
# --------------------------------------------------------------------------
def footer(analysis: Analysis, styles: Styles, brand: BrandTokens,
           width: float) -> list:
    run = analysis.run
    sources = ", ".join(
        f"{e.get('filename')} ({e.get('pages')} pp)" for e in run.document_inventory
    ) or run.deck_file
    lead_id = analysis.lead.lead_id if analysis.lead else "no lead record"

    line = " · ".join([
        _esc(lead_id), _esc(sources), _esc(run.model), _esc(run.run_timestamp),
    ])
    return [
        Rule(width, _hex(brand.rule), pad=3),
        Paragraph(line, styles.footer),
        Paragraph(_esc(brand.footer_note), styles.footer),
    ]
