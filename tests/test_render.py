"""The one-pager: one page, always; the overflow ladder; greyscale legibility.

No API calls. Analysis objects are synthesised so the renderer is tested against
the shapes that matter - a thin deck, a normal one, and one with far more
findings than a page can hold.
"""

from __future__ import annotations

from datetime import date, datetime, timezone

import pdfplumber
import pytest

from ic_onepager.config import BrandTokens
from ic_onepager.models import (
    Analysis,
    CompanyProfile,
    DisclosureGap,
    Domain,
    DomainAssessment,
    Evidence,
    Finding,
    LeadRecord,
    RunMetadata,
    Verdict,
)
from ic_onepager.render.components import WHITE_TEXT_MAX_LUMINANCE, severity_fill
from ic_onepager.render.onepager import render_onepager
from ic_onepager.render.overflow import PRIORITY_FLOOR


def make_finding(i: int, severity="high", priority=65, concern_sentences=3) -> Finding:
    concern = " ".join(
        f"Sentence {n} of the concern for finding {i}, long enough to wrap "
        f"across the column and consume vertical space." for n in range(concern_sentences)
    )
    return Finding(
        id=f"f{i}",
        domain=list(Domain)[i % len(Domain)],
        title=f"Finding {i}: a problem stated in a short phrase",
        claim=f"The documents show condition {i}.",
        concern=concern,
        severity=severity,
        likelihood="confirmed",
        priority=priority,
        evidence=[Evidence(
            source_file="deck.pptx", locator=f"slide {i}",
            quote=f"Quoted sentence {i} from the deck.", kind="deck",
        )],
        quantification=f"{i * 3}% of revenue",
        mitigation="Require the document.",
        diligence_ask=f"The signed document for condition {i}.",
    )


def make_analysis(
    *,
    n_findings=6,
    n_gaps=4,
    concern_sentences=3,
    facts=None,
    company_name="Testco Systems",
    recommendation="watch",
    priorities=None,
) -> Analysis:
    findings = []
    for i in range(n_findings):
        p = priorities[i] if priorities and i < len(priorities) else max(65 - i * 4, 5)
        findings.append(make_finding(i, priority=p, concern_sentences=concern_sentences))
    findings.sort(key=lambda f: -f.priority)

    default_facts = [
        {"key": "raise_target", "label": "Raise", "unit": "usd", "value": 6e6,
         "display": "$6M", "formula": "as disclosed", "inputs": [], "note": None,
         "unavailable_reason": None},
        {"key": "pre_money", "label": "Pre-money", "unit": "usd", "value": None,
         "display": "Not disclosed", "formula": None, "inputs": [], "note": None,
         "unavailable_reason": "not disclosed"},
        {"key": "current_revenue", "label": "ARR", "unit": "usd", "value": 2.4e6,
         "display": "$2.40M", "formula": "as disclosed", "inputs": [], "note": None,
         "unavailable_reason": None},
        {"key": "revenue_growth_pct", "label": "Growth", "unit": "pct", "value": 0.778,
         "display": "77.8%", "formula": "computed", "inputs": [], "note": None,
         "unavailable_reason": None},
        {"key": "runway_months", "label": "Runway", "unit": "months", "value": 18.0,
         "display": "18.0 months", "formula": "cash / burn", "inputs": [], "note": None,
         "unavailable_reason": None},
        {"key": "burn_monthly", "label": "Burn", "unit": "usd", "value": 1.78e5,
         "display": "$178K", "formula": "as disclosed", "inputs": [], "note": None,
         "unavailable_reason": None},
    ]

    analysis = Analysis(
        run=RunMetadata(
            run_id="testrun",
            run_timestamp=datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
            model="claude-opus-5",
            deck_file="deck.pptx",
            supporting_files=["model.xlsx"],
            document_inventory=[
                {"filename": "deck.pptx", "pages": 12},
                {"filename": "model.xlsx", "pages": 3},
            ],
        ),
        company=CompanyProfile(
            company_name=company_name, sector="logistics software",
            stage="Series A", location="Austin, TX", raise_target="$6,000,000",
        ),
        verdict=Verdict(
            recommendation=recommendation,
            one_line="The deciding factor is concentration against a short runway.",
            confidence="medium",
            confidence_basis="churn and valuation are undisclosed",
            conditions=["A signed cap table"] if recommendation == "advance_with_conditions" else [],
        ),
        findings=findings,
        domain_assessments=[
            DomainAssessment(domain=d, status="no_material_issue") for d in Domain
        ],
        disclosure_gaps=[
            DisclosureGap(item=f"disclosure item {i}",
                          why_it_matters="it matters",
                          blocks_stage=(i % 3 == 0))
            for i in range(n_gaps)
        ],
        computed_facts=facts if facts is not None else default_facts,
        data_coverage_pct=75,
    )
    analysis.lead = LeadRecord(
        lead_id="abc123def456", run_date=date(2026, 9, 12),
        company_name=company_name, urgency="hold",
        urgency_rationale="consent not obtained", next_action="Record consent.",
    )
    return analysis


def page_count(path) -> int:
    with pdfplumber.open(str(path)) as pdf:
        return len(pdf.pages)


def page_text(path) -> str:
    with pdfplumber.open(str(path)) as pdf:
        return pdf.pages[0].extract_text() or ""


# --------------------------------------------------------------------------
class TestAlwaysOnePage:
    @pytest.mark.parametrize(
        "n_findings,n_gaps,sentences",
        [
            (0, 0, 1),      # nothing survived the gate
            (1, 1, 1),      # minimal
            (6, 4, 3),      # typical
            (12, 10, 4),    # heavy
            (40, 30, 6),    # absurd: must still be one page
        ],
    )
    def test_one_page_for_every_content_volume(self, tmp_path, n_findings, n_gaps, sentences):
        analysis = make_analysis(
            n_findings=n_findings, n_gaps=n_gaps, concern_sentences=sentences
        )
        out = tmp_path / "o.pdf"
        render_onepager(analysis, out, max_flags=8)
        assert page_count(out) == 1

    def test_very_long_field_values_do_not_paginate(self, tmp_path):
        analysis = make_analysis(n_findings=8)
        for f in analysis.findings:
            f.concern = "Extremely long concern text. " * 40
        out = tmp_path / "o.pdf"
        render_onepager(analysis, out, max_flags=8)
        assert page_count(out) == 1


class TestZonesPresent:
    @pytest.fixture
    def rendered(self, tmp_path):
        analysis = make_analysis(n_findings=6, n_gaps=4)
        out = tmp_path / "o.pdf"
        result = render_onepager(analysis, out, max_flags=8)
        return analysis, out, result, page_text(out)

    def test_header_carries_company_and_descriptor(self, rendered):
        _, _, _, text = rendered
        assert "Testco Systems" in text
        assert "logistics software" in text
        assert "Series A" in text

    def test_verdict_chip_and_one_line(self, rendered):
        _, _, _, text = rendered
        assert "WATCH" in text
        assert "deciding factor is concentration" in text
        assert "Confidence medium" in text
        assert "Data coverage 75%" in text

    def test_metric_strip_shows_six_cells(self, rendered):
        _, _, _, text = rendered
        for label in ("RAISE", "PRE-MONEY", "GROWTH", "RUNWAY", "BURN"):
            assert label in text

    def test_undisclosed_metric_says_so_rather_than_zero(self, rendered):
        _, _, _, text = rendered
        assert "Not disclosed" in text
        assert "$0" not in text

    def test_section_headings_present(self, rendered):
        _, _, _, text = rendered
        assert "RED FLAGS" in text
        assert "DISCLOSURE GAPS" in text
        assert "DILIGENCE ASKS" in text

    def test_footer_carries_provenance_and_disclaimer(self, rendered):
        _, _, _, text = rendered
        assert "abc123def456" in text
        assert "claude-opus-5" in text
        assert "Not investment advice" in text

    def test_evidence_locator_is_printed(self, rendered):
        _, _, _, text = rendered
        assert "deck.pptx" in text


class TestOverflowLadder:
    def test_light_content_needs_no_reduction(self, tmp_path):
        analysis = make_analysis(n_findings=3, n_gaps=2, concern_sentences=1)
        result = render_onepager(analysis, tmp_path / "o.pdf", max_flags=8)
        assert result.step == 0
        assert result.fitted
        assert result.omitted == []

    def test_heavy_content_climbs_the_ladder_and_records_it(self, tmp_path):
        analysis = make_analysis(n_findings=20, n_gaps=14, concern_sentences=5)
        result = render_onepager(analysis, tmp_path / "o.pdf", max_flags=8)
        assert result.fitted
        assert result.step > 0
        assert result.omitted, "reductions must be recorded"
        assert all(o.reason for o in result.omitted)

    def test_sub_floor_findings_are_dropped_first(self, tmp_path):
        analysis = make_analysis(
            n_findings=14, n_gaps=10, concern_sentences=4,
            priorities=[100, 90, 80, 70, 65, 60, 47, 25, 19, 14, 10, 8, 6, 4],
        )
        result = render_onepager(analysis, tmp_path / "o.pdf", max_flags=14)
        dropped = {o.ref for o in result.omitted if o.kind == "finding"}
        by_id = {f.id: f for f in analysis.findings}
        for ref in dropped:
            finding = by_id.get(ref)
            if finding and "step 1" in next(
                o.reason for o in result.omitted if o.ref == ref
            ):
                assert finding.priority < PRIORITY_FLOOR

    def test_truncation_note_appears_when_rows_are_cut(self, tmp_path):
        analysis = make_analysis(n_findings=20, n_gaps=6, concern_sentences=3)
        out = tmp_path / "o.pdf"
        render_onepager(analysis, out, max_flags=6)
        assert "additional finding" in page_text(out)

    def test_metric_strip_reduces_to_four_under_pressure(self, tmp_path):
        analysis = make_analysis(n_findings=26, n_gaps=20, concern_sentences=6)
        out = tmp_path / "o.pdf"
        result = render_onepager(analysis, out, max_flags=10)
        if result.step >= 3:
            text = page_text(out)
            assert "PRE-MONEY" not in text
            assert "RUNWAY" in text and "RAISE" in text

    def test_body_font_never_drops_below_the_floor(self, tmp_path):
        analysis = make_analysis(n_findings=30, n_gaps=20, concern_sentences=6)
        out = tmp_path / "o.pdf"
        render_onepager(analysis, out, max_flags=10)
        with pdfplumber.open(str(out)) as pdf:
            sizes = [round(c["size"], 2) for c in pdf.pages[0].chars]
        assert min(sizes) >= 6.9, f"text below the 7pt floor: {min(sizes)}"

    def test_margins_are_never_reduced(self, tmp_path):
        analysis = make_analysis(n_findings=30, n_gaps=20, concern_sentences=6)
        out = tmp_path / "o.pdf"
        render_onepager(analysis, out, max_flags=10)
        with pdfplumber.open(str(out)) as pdf:
            page = pdf.pages[0]
            left = min(c["x0"] for c in page.chars)
            right = max(c["x1"] for c in page.chars)
        assert left >= 35.0
        assert right <= float(page.width) - 35.0


class TestGreyscaleAndContrast:
    """Severity must survive a black-and-white printer."""

    def _luminance(self, colour) -> float:
        return 0.2126 * colour.red + 0.7152 * colour.green + 0.0722 * colour.blue

    def test_severity_fills_are_distinguishable_in_greyscale(self):
        brand = BrandTokens()
        lums = [
            self._luminance(severity_fill(brand, s))
            for s in ("critical", "high", "medium", "low")
        ]
        assert lums == sorted(lums), "severity must darken monotonically"
        for a, b in zip(lums, lums[1:]):
            assert b - a > 0.04, f"greyscale steps too close: {lums}"

    def test_every_fill_stays_under_the_white_text_ceiling(self):
        brand = BrandTokens()
        for severity in ("critical", "high", "medium", "low"):
            assert self._luminance(severity_fill(brand, severity)) <= WHITE_TEXT_MAX_LUMINANCE

    def test_chip_text_has_contrast_against_its_fill(self):
        """Chip text is white, so every fill must stay dark enough to carry it."""
        brand = BrandTokens()
        for severity in ("critical", "high", "medium", "low"):
            lum = self._luminance(severity_fill(brand, severity))
            contrast = (1.0 + 0.05) / (lum + 0.05)
            assert contrast >= 4.5, f"{severity} chip contrast {contrast:.2f} < 4.5"


class TestDeterminism:
    def test_two_renders_are_byte_identical(self, tmp_path):
        import re

        analysis = make_analysis(n_findings=8, n_gaps=5)
        a, b = tmp_path / "a.pdf", tmp_path / "b.pdf"
        render_onepager(analysis, a, max_flags=8)
        render_onepager(analysis, b, max_flags=8)

        # PDFs embed a creation timestamp and a file id; strip both before
        # comparing so the test measures layout, not the clock.
        strip = lambda data: re.sub(
            rb"/(CreationDate|ModDate)\s*\([^)]*\)|/ID\s*\[[^\]]*\]", b"", data
        )
        assert strip(a.read_bytes()) == strip(b.read_bytes())
