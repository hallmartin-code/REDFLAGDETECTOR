"""The citation gate, the arithmetic re-check, ranking, and urgency.

These tests assume the model is adversarial: they feed it fabricated quotes,
wrong locators, and invented numbers, and assert the pipeline refuses them.
"""

from __future__ import annotations

from datetime import date

import pytest

from ic_onepager.analyze.rank import compute_priority, compute_urgency, rank_findings
from ic_onepager.analyze.validate import validate
from ic_onepager.compute.pipeline import compute_all
from ic_onepager.ingest.index import ExtractionIndex, Page, SourceDocument
from ic_onepager.models import (
    CompanyProfile,
    DomainAssessment,
    Domain,
    Evidence,
    Finding,
    ModelResponse,
    Verdict,
)

DECK_TEXT = (
    "ARR is $4,100,000 as of 30 June 2025.\n"
    "Our largest customer represents 61% of revenue.\n"
    "Cash on hand $1,640,000. Net monthly burn $410,000."
)


@pytest.fixture
def index() -> ExtractionIndex:
    pages = [
        Page(source_file="deck.pptx", page_number=2, locator="slide 2",
             kind="deck", raw_text=DECK_TEXT),
        Page(source_file="deck.pptx", page_number=5, locator="slide 5",
             kind="deck", raw_text="Founders hold 38% combined."),
    ]
    doc = SourceDocument(path="d", filename="deck.pptx", kind="deck", ext=".pptx", pages=pages)
    return ExtractionIndex([doc])


@pytest.fixture
def bundle(index):
    return compute_all(index)


def make_finding(fid: str, quote: str, locator: str = "slide 2", **kw) -> Finding:
    defaults = dict(
        id=fid,
        domain=Domain.CUSTOMER_REVENUE_CONCENTRATION,
        title="Customer concentration",
        claim="The deck discloses concentration.",
        concern="One customer dominates revenue.",
        severity="high",
        likelihood="confirmed",
        evidence=[Evidence(source_file="deck.pptx", locator=locator, quote=quote, kind="deck")],
        mitigation="Require the contract.",
        diligence_ask="The top customer's signed contract.",
    )
    defaults.update(kw)
    return Finding(**defaults)


def make_response(findings: list[Finding], **kw) -> ModelResponse:
    defaults = dict(
        company=CompanyProfile(company_name="Kestrel Health"),
        verdict=Verdict(
            recommendation="pass", one_line="Concentration and runway.",
            confidence="medium", confidence_basis="thin financials",
        ),
        findings=findings,
        domain_assessments=[
            DomainAssessment(domain=d, status="no_material_issue") for d in Domain
        ],
    )
    defaults.update(kw)
    return ModelResponse(**defaults)


# --------------------------------------------------------------------------
class TestCitationGate:
    def test_real_quote_survives(self, index, bundle):
        f = make_finding("conc-top1", "Our largest customer represents 61% of revenue.")
        result = validate(make_response([f]), index, bundle)
        assert len(result.findings) == 1
        assert not result.dropped
        assert result.findings[0].evidence[0].match_tier == "exact"

    def test_fabricated_quote_is_dropped(self, index, bundle):
        """The core guarantee: an invented quote never reaches the PDF."""
        f = make_finding("conc-fake", "Our largest customer represents 12% of revenue.")
        result = validate(make_response([f]), index, bundle)
        assert result.findings == []
        assert len(result.dropped) == 1
        assert result.dropped[0].finding_id == "conc-fake"
        assert "not found" in result.dropped[0].reason
        assert result.dropped[0].offending_quote is not None

    def test_dropped_finding_records_its_domain_and_title(self, index, bundle):
        f = make_finding("x", "totally invented sentence that is not in the deck")
        result = validate(make_response([f]), index, bundle)
        assert result.dropped[0].domain == Domain.CUSTOMER_REVENUE_CONCENTRATION
        assert result.dropped[0].title == "Customer concentration"

    def test_unknown_source_file_is_dropped(self, index, bundle):
        f = make_finding("y", "Founders hold 38% combined.")
        f.evidence[0] = Evidence(
            source_file="nonexistent.xlsx", locator="Sheet1",
            quote="Founders hold 38% combined.", kind="cap_table",
        )
        result = validate(make_response([f]), index, bundle)
        assert result.findings == []
        assert "unknown source file" in result.dropped[0].reason

    def test_wrong_locator_is_repaired_not_dropped(self, index, bundle):
        """A real quote cited to the wrong slide keeps the finding and fixes the cite."""
        f = make_finding("z", "Founders hold 38% combined.", locator="slide 9")
        result = validate(make_response([f]), index, bundle)
        assert len(result.findings) == 1
        ev = result.findings[0].evidence[0]
        assert ev.locator == "slide 5"
        assert ev.locator_repaired_from == "slide 9"
        assert result.report.locators_repaired == 1

    def test_partially_fabricated_finding_keeps_only_real_evidence(self, index, bundle):
        f = make_finding("mixed", "Our largest customer represents 61% of revenue.")
        f.evidence.append(
            Evidence(source_file="deck.pptx", locator="slide 2",
                     quote="Churn is 2% monthly.", kind="deck")
        )
        result = validate(make_response([f]), index, bundle)
        assert len(result.findings) == 1
        assert len(result.findings[0].evidence) == 1
        assert result.report.evidence_dropped == 1

    def test_line_wrapped_quote_passes_as_normalized(self, index, bundle):
        f = make_finding(
            "wrapped", "ARR is $4,100,000 as of 30 June 2025. Our largest customer"
        )
        result = validate(make_response([f]), index, bundle)
        assert len(result.findings) == 1
        assert result.findings[0].evidence[0].match_tier == "normalized"

    def test_casefold_quote_is_refused_under_strict(self, index, bundle):
        f = make_finding("case", "our largest customer represents 61% of revenue.")
        lenient = validate(make_response([f]), index, bundle, strict=False)
        assert len(lenient.findings) == 1
        assert lenient.findings[0].evidence[0].match_tier == "casefold"

        strict = validate(make_response([f]), index, bundle, strict=True)
        assert strict.findings == []
        assert "ignoring case" in strict.dropped[0].reason


class TestArithmeticRecheck:
    def test_number_from_computed_facts_is_accepted(self, index, bundle):
        f = make_finding(
            "runway", "Cash on hand $1,640,000. Net monthly burn $410,000.",
            quantification="4.0 months runway",
        )
        result = validate(make_response([f]), index, bundle)
        assert result.report.unverified_numbers == []

    def test_invented_number_is_flagged(self, index, bundle):
        f = make_finding(
            "invented", "Our largest customer represents 61% of revenue.",
            quantification="the top three customers are 88% of revenue",
        )
        result = validate(make_response([f]), index, bundle)
        assert any(u["number"] == "88" for u in result.report.unverified_numbers)

    def test_slide_references_are_not_treated_as_claims(self, index, bundle):
        """"Slide 8 states..." cites a source; the 8 asserts nothing."""
        f = make_finding(
            "cites", "Founders hold 38% combined.", locator="slide 5",
            claim="Slide 5 states the founder position; slide 9 repeats it.",
        )
        result = validate(make_response([f]), index, bundle)
        assert result.report.unverified_numbers == []

    def test_computed_value_restated_in_long_form_is_accepted(self, index, bundle):
        """The app computed $1.64M; writing 1,640,000 is the same fact."""
        f = make_finding(
            "longform", "Cash on hand $1,640,000. Net monthly burn $410,000.",
            quantification="1,640,000 of cash against 410,000 per month",
        )
        result = validate(make_response([f]), index, bundle)
        assert result.report.unverified_numbers == []

    def test_scaled_shorthand_of_a_source_number_is_accepted(self, index, bundle):
        """The deck says $1,640,000; writing "$1.64M" restates it, not invents it."""
        f = make_finding(
            "shorthand", "Cash on hand $1,640,000. Net monthly burn $410,000.",
            quantification="$1.64M of cash against $410K a month",
        )
        result = validate(make_response([f]), index, bundle)
        assert result.report.unverified_numbers == []

    def test_model_derived_ratio_is_still_flagged(self, index, bundle):
        """Rule 3 forbids the model doing arithmetic, even correct arithmetic."""
        f = make_finding(
            "ratio", "Our largest customer represents 61% of revenue.",
            quantification="the remaining customers are 39% of revenue",
        )
        result = validate(make_response([f]), index, bundle)
        assert any(u["number"] == "39" for u in result.report.unverified_numbers)

    def test_number_present_in_the_quote_is_accepted(self, index, bundle):
        f = make_finding(
            "quoted", "Our largest customer represents 61% of revenue.",
            concern="At 61% of revenue the account is existential.",
        )
        result = validate(make_response([f]), index, bundle)
        assert result.report.unverified_numbers == []


class TestDomainCoverage:
    def test_missing_domain_is_reported(self, index, bundle):
        response = make_response(
            [],
            domain_assessments=[
                DomainAssessment(domain=d, status="no_material_issue")
                for d in list(Domain)[:10]
            ],
        )
        result = validate(response, index, bundle)
        assert len(result.report.domains_missing) == 2
        assert not result.report.strict_ok

    def test_full_coverage_passes(self, index, bundle):
        result = validate(make_response([]), index, bundle)
        assert result.report.domains_missing == []
        assert result.report.strict_ok


# --------------------------------------------------------------------------
class TestRanking:
    def test_priority_formula(self):
        assert compute_priority("critical", "confirmed") == 100
        assert compute_priority("low", "speculative") == 4
        assert compute_priority("high", "probable") == 47

    def test_ordering_is_total_and_stable(self):
        findings = [
            make_finding("b", "q", severity="high", likelihood="confirmed",
                         domain=Domain.RUNWAY_BURN),
            make_finding("a", "q", severity="critical", likelihood="confirmed",
                         domain=Domain.GOVERNANCE),
            make_finding("c", "q", severity="high", likelihood="confirmed",
                         domain=Domain.GOVERNANCE),
        ]
        first = [f.id for f in rank_findings(list(findings))]
        second = [f.id for f in rank_findings(list(reversed(findings)))]
        assert first == second
        assert first[0] == "a"  # critical outranks high
        assert first[1] == "c"  # equal priority, earlier domain wins

    def test_model_supplied_priority_is_discarded(self):
        f = make_finding("p", "q", severity="low", likelihood="speculative", priority=99)
        assert rank_findings([f])[0].priority == 4


class TestUrgency:
    def _company(self, **kw):
        return CompanyProfile(company_name="X", **kw)

    def _verdict(self):
        return Verdict(recommendation="watch", one_line="x",
                       confidence="medium", confidence_basis="y")

    def test_consent_not_obtained_forces_hold(self):
        urgency, why = compute_urgency(
            [], self._company(raise_target="$3M", lead_investor="Fund"),
            self._verdict(), "not_obtained",
        )
        assert urgency == "hold"
        assert "consent" in why

    def test_critical_governance_finding_forces_hold(self):
        f = make_finding("gov", "q", severity="critical", likelihood="confirmed",
                         domain=Domain.GOVERNANCE, title="No board")
        urgency, why = compute_urgency(
            [f], self._company(raise_target="$3M"), self._verdict(), "obtained"
        )
        assert urgency == "hold"
        assert "governance" in why and "No board" in why

    def test_near_close_is_immediate(self):
        urgency, why = compute_urgency(
            [], self._company(raise_target="$3M",
                              close_timing_signal="Raising $3,000,000. Closing in 21 days."),
            self._verdict(), "obtained",
        )
        assert urgency == "immediate"
        assert "21 days" in why

    def test_named_lead_is_high(self):
        urgency, _ = compute_urgency(
            [], self._company(raise_target="$6M", lead_investor="Meridian Fund"),
            self._verdict(), "obtained",
        )
        assert urgency == "high"

    def test_raise_without_signal_is_standard(self):
        urgency, _ = compute_urgency(
            [], self._company(raise_target="$6M"), self._verdict(), "obtained"
        )
        assert urgency == "standard"

    def test_no_raise_is_low(self):
        urgency, _ = compute_urgency([], self._company(), self._verdict(), "obtained")
        assert urgency == "low"
