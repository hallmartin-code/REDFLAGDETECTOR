"""The lead record: consent, urgency, and the writers.

Consent is the field with teeth here. It defaults closed, is only ever set from
an explicit operator input or a machine-readable declaration, and anything short
of `obtained` puts the lead on hold.
"""

from __future__ import annotations

import csv
import json
from datetime import date

import pytest

from ic_onepager.analyze.prompt import OperatorMetadata
from ic_onepager.lead.build import (
    build_lead,
    consent_from_materials,
    parse_submitter,
    resolve_consent,
)
from ic_onepager.lead.writers import (
    CSV_COLUMNS,
    slugify,
    write_analysis_json,
    write_lead_csv,
    write_lead_json,
)
from ic_onepager.ingest.index import ExtractionIndex, Page, SourceDocument
from ic_onepager.models import Domain

from .test_render import make_analysis, make_finding


def index_with(text: str) -> ExtractionIndex:
    page = Page(source_file="deck.pptx", page_number=1, locator="slide 1",
                kind="deck", raw_text=text)
    doc = SourceDocument(path="d", filename="deck.pptx", kind="deck",
                         ext=".pptx", pages=[page])
    return ExtractionIndex([doc])


class TestParseSubmitter:
    def test_name_and_email(self):
        assert parse_submitter("Ada Lovelace <ada@firm.com>") == ("Ada Lovelace", "ada@firm.com")

    def test_bare_email(self):
        assert parse_submitter("ada@firm.com") == (None, "ada@firm.com")

    def test_bare_name(self):
        assert parse_submitter("Ada Lovelace") == ("Ada Lovelace", None)

    def test_empty(self):
        assert parse_submitter(None) == (None, None)
        assert parse_submitter("   ") == (None, None)


class TestConsent:
    def test_default_is_closed(self):
        assert resolve_consent("not_obtained", None) == ("not_obtained", None)

    def test_operator_value_is_taken_verbatim(self):
        status, source = resolve_consent("obtained", "signed form 3 Mar")
        assert status == "obtained"
        assert source == "signed form 3 Mar"

    def test_unknown_value_falls_back_to_closed(self):
        assert resolve_consent("definitely_fine", None)[0] == "not_obtained"

    def test_a_shared_deck_is_not_consent(self):
        """Permissive-sounding prose must not be read as a consent declaration."""
        index = index_with(
            "Please feel free to share this deck with your partners and any "
            "co-investors you think would be interested."
        )
        assert consent_from_materials(index) is None
        assert resolve_consent("not_obtained", None, index)[0] == "not_obtained"

    def test_machine_readable_declaration_is_honoured(self):
        index = index_with("Submission metadata\nconsent_to_share: obtained\n")
        status, source = resolve_consent("not_obtained", None, index)
        assert status == "obtained"
        assert "deck.pptx slide 1" in source

    def test_operator_input_outranks_the_materials(self):
        index = index_with("consent_to_share: obtained")
        status, source = resolve_consent("declined", "founder asked us not to", index)
        assert status == "declined"
        assert source == "founder asked us not to"


class TestUrgencyOnTheRecord:
    def _lead(self, *, consent="obtained", findings=None, **company_kw):
        analysis = make_analysis(n_findings=0)
        if findings is not None:
            analysis.findings = findings
        for key, value in company_kw.items():
            setattr(analysis.company, key, value)
        meta = OperatorMetadata(consent_status=consent, consent_source="form")
        return build_lead(analysis, meta)

    def test_consent_not_obtained_forces_hold(self):
        lead = self._lead(consent="not_obtained")
        assert lead.urgency == "hold"
        assert "consent" in lead.urgency_rationale
        assert lead.consent_status == "not_obtained"
        assert lead.consent_source is None

    def test_hold_overrides_an_imminent_close(self):
        lead = self._lead(
            consent="verbal_only",
            close_timing_signal="Closing in 10 days.",
            raise_target="$3M",
        )
        assert lead.urgency == "hold"

    def test_critical_governance_finding_holds_even_with_consent(self):
        finding = make_finding(1, severity="critical")
        finding.domain = Domain.OWNERSHIP_CAP_TABLE
        finding.title = "Cap table does not total 100%"
        lead = self._lead(consent="obtained", findings=[finding], raise_target="$3M")
        assert lead.urgency == "hold"
        assert "ownership_cap_table" in lead.urgency_rationale
        assert "Cap table" in lead.urgency_rationale

    def test_imminent_close_is_immediate(self):
        lead = self._lead(
            close_timing_signal="Raising $3,000,000. Closing in 21 days.",
            raise_target="$3M",
        )
        assert lead.urgency == "immediate"
        assert "21 days" in lead.urgency_rationale

    def test_next_action_matches_the_hold(self):
        lead = self._lead(consent="not_obtained")
        assert "consent" in lead.next_action.lower()


class TestLeadContent:
    def test_major_flags_are_the_top_five_titles(self):
        analysis = make_analysis(n_findings=9)
        lead = build_lead(analysis, OperatorMetadata(consent_status="obtained"))
        assert len(lead.major_flags) == 5
        assert lead.major_flags == [f.title for f in analysis.findings[:5]]

    def test_severity_counts(self):
        analysis = make_analysis(n_findings=0)
        analysis.findings = [
            make_finding(0, severity="critical"),
            make_finding(1, severity="critical"),
            make_finding(2, severity="high"),
        ]
        lead = build_lead(analysis, OperatorMetadata(consent_status="obtained"))
        assert lead.flag_count_by_severity == {"critical": 2, "high": 1}

    def test_lead_id_is_stable_for_the_same_inputs(self):
        analysis = make_analysis(n_findings=2)
        meta = OperatorMetadata(consent_status="obtained")
        a = build_lead(analysis, meta, run_date=date(2026, 9, 12))
        b = build_lead(analysis, meta, run_date=date(2026, 9, 12))
        assert a.lead_id == b.lead_id
        assert len(a.lead_id) == 12

    def test_lead_id_changes_with_the_run_date(self):
        analysis = make_analysis(n_findings=2)
        meta = OperatorMetadata(consent_status="obtained")
        a = build_lead(analysis, meta, run_date=date(2026, 9, 12))
        b = build_lead(analysis, meta, run_date=date(2026, 9, 13))
        assert a.lead_id != b.lead_id

    def test_operator_fields_are_carried_through(self):
        analysis = make_analysis(n_findings=1)
        meta = OperatorMetadata(
            submitter_name="Ada Lovelace", submitter_email="ada@firm.com",
            submitter_org="Firm", source_channel="referral: X",
            owner="Grace", consent_status="obtained", consent_source="form",
        )
        lead = build_lead(analysis, meta)
        assert lead.user_name == "Ada Lovelace"
        assert lead.user_email == "ada@firm.com"
        assert lead.source_channel == "referral: X"
        assert lead.owner == "Grace"


class TestWriters:
    @pytest.fixture
    def lead(self):
        analysis = make_analysis(n_findings=3)
        return build_lead(analysis, OperatorMetadata(consent_status="obtained",
                                                    consent_source="form"))

    def test_json_round_trips(self, lead, tmp_path):
        path = write_lead_json(lead, tmp_path / "lead.json")
        data = json.loads(path.read_text(encoding="utf-8"))
        assert data["lead_id"] == lead.lead_id
        assert data["urgency"] == lead.urgency

    def test_csv_has_the_fixed_column_order(self, lead, tmp_path):
        path = write_lead_csv(lead, tmp_path / "lead.csv")
        with path.open(encoding="utf-8-sig", newline="") as fh:
            rows = list(csv.DictReader(fh))
        assert list(rows[0]) == CSV_COLUMNS
        assert rows[0]["lead_id"] == lead.lead_id

    def test_csv_flattens_lists_and_dicts(self, lead, tmp_path):
        path = write_lead_csv(lead, tmp_path / "lead.csv")
        with path.open(encoding="utf-8-sig", newline="") as fh:
            row = next(csv.DictReader(fh))
        assert "; " in row["major_flags"] or row["major_flags"]
        assert "\n" not in row["major_flags"]

    def test_analysis_json_includes_the_audit_trail(self, tmp_path):
        analysis = make_analysis(n_findings=3)
        path = write_analysis_json(analysis, tmp_path / "a.json")
        data = json.loads(path.read_text(encoding="utf-8"))
        for key in ("run", "findings", "computed_facts", "dropped_findings",
                    "omitted_from_pdf", "validator_report", "contradictions"):
            assert key in data

    @pytest.mark.parametrize(
        "name,expected",
        [
            ("Kestrel Health", "kestrel_health"),
            ("Acme, Inc.", "acme_inc"),
            ("  Spaced  Out  ", "spaced_out"),
            ("", "company"),
            ("!!!", "company"),
        ],
    )
    def test_slugify(self, name, expected):
        assert slugify(name) == expected
