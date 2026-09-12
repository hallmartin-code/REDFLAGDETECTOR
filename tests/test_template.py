"""The one-pager template is a checked contract, not a document that rots.

Every source path it names must resolve against the real models, and it must
never carry data from a company that was analysed.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from ic_onepager.compute.metrics import compute_metrics
from ic_onepager.compute.captable import compute_cap_table
from ic_onepager.config import BrandTokens
from ic_onepager.ingest.index import ExtractionIndex
from ic_onepager.models import (
    Analysis,
    CompanyProfile,
    Finding,
    LeadRecord,
    RunMetadata,
    Verdict,
)

REPO = Path(__file__).resolve().parent.parent
TEMPLATE_JSON = REPO / "templates" / "onepager_template.json"
TEMPLATE_MD = REPO / "templates" / "onepager_template.md"


@pytest.fixture(scope="module")
def template() -> dict:
    return json.loads(TEMPLATE_JSON.read_text(encoding="utf-8"))


# Scope roots the template may address, and the model that defines each.
SCOPE_MODELS = {
    "company": CompanyProfile,
    "verdict": Verdict,
    "run": RunMetadata,
    "lead": LeadRecord,
    "finding": Finding,
    "brand": BrandTokens,
}
ANALYSIS_ROOTS = set(Analysis.model_fields) | {"computed_facts"}


def iter_sources(template: dict):
    """(zone_id, field_key, source_path) for every bound path in the template."""
    for zone in template["zones"]:
        if isinstance(zone.get("source"), str):
            yield zone["id"], zone["id"], zone["source"]
        for field in zone.get("fields", []) + zone.get("row_fields", []):
            for key in ("source", "fallback_source"):
                value = field.get(key)
                if isinstance(value, str):
                    yield zone["id"], field["key"], value
                elif isinstance(value, list):
                    for item in value:
                        yield zone["id"], field["key"], item


def resolves(path: str, computed_keys: set[str]) -> bool:
    head, _, rest = path.partition(".")

    if head == "computed_facts":
        # computed_facts is a list of ComputedFact; the template addresses one
        # by its `key`, so the key must be one compute/ actually produces.
        return rest in computed_keys

    if head in SCOPE_MODELS:
        model = SCOPE_MODELS[head]
        if not rest:
            return True
        first = rest.split(".")[0]
        if first == "evidence":  # finding.evidence.0.locator
            tail = rest.split(".")[-1]
            from ic_onepager.models import Evidence

            return tail in Evidence.model_fields
        return first in model.model_fields

    return head in ANALYSIS_ROOTS


@pytest.fixture(scope="module")
def computed_keys() -> set[str]:
    facts = compute_metrics([])
    facts.extend(compute_cap_table(ExtractionIndex(), []))
    return {f.key for f in facts}


class TestTemplateIntegrity:
    def test_files_exist(self):
        assert TEMPLATE_JSON.exists() and TEMPLATE_MD.exists()

    def test_zones_are_ordered_one_to_seven(self, template):
        assert [z["order"] for z in template["zones"]] == list(range(1, 8))

    def test_zone_ids_are_the_seven_specified(self, template):
        assert [z["id"] for z in template["zones"]] == [
            "header", "verdict", "metric_strip", "red_flags",
            "disclosure_gaps", "diligence_asks", "footer",
        ]

    def test_single_page_is_declared(self, template):
        assert template["page"]["max_pages"] == 1
        assert "spill to a second page" in template["overflow_policy"]["never"]

    def test_type_floors_match_the_spec(self, template):
        page = template["page"]
        assert page["body_min_pt"] == 8.5
        assert page["min_pt_anywhere"] == 7.0


class TestBoundPathsResolve:
    def test_every_source_path_exists_on_a_model(self, template, computed_keys):
        unresolved = [
            (zone, field, path)
            for zone, field, path in iter_sources(template)
            if not resolves(path, computed_keys)
        ]
        assert not unresolved, f"template addresses paths that do not exist: {unresolved}"

    def test_metric_strip_keys_are_real_computed_facts(self, template, computed_keys):
        strip = next(z for z in template["zones"] if z["id"] == "metric_strip")
        for field in strip["fields"]:
            key = field["source"].split(".", 1)[1]
            assert key in computed_keys, f"metric cell {field['key']} is not a computed fact"

    def test_reduced_strip_is_a_subset_of_the_full_strip(self, template):
        strip = next(z for z in template["zones"] if z["id"] == "metric_strip")
        keys = {f["key"] for f in strip["fields"]}
        assert set(strip["reduced_keeps"]) <= keys
        assert len(strip["fields"]) == strip["cells_full"]
        assert len(strip["reduced_keeps"]) == strip["cells_reduced"]

    def test_severity_and_recommendation_enums_match_the_contract(self, template):
        verdict_zone = next(z for z in template["zones"] if z["id"] == "verdict")
        rec = next(f for f in verdict_zone["fields"] if f["key"] == "recommendation")
        assert rec["enum"] == ["pass", "watch", "advance_with_conditions", "advance"]

        flags = next(z for z in template["zones"] if z["id"] == "red_flags")
        sev = next(f for f in flags["row_fields"] if f["key"] == "severity")
        assert sev["enum"] == ["critical", "high", "medium", "low"]


class TestNoCompanyData:
    """The template is a structure, not a rendered report."""

    BANNED = [
        "kestrel", "northwind", "vaneer", "trevanion", "meridian", "whitlock",
        "raman", "oyelaran", "health system", "alun", "priya", "dana", "marcus",
        "4,100,000", "1,640,000", "3,200,000", "2,400,000", "$4.1m", "$3.2m",
        "103%", "61%", "510(k)", "freight", "cardiac",
    ]

    @pytest.mark.parametrize("path", [TEMPLATE_JSON, TEMPLATE_MD])
    def test_no_analysed_company_data_present(self, path):
        blob = path.read_text(encoding="utf-8").lower()
        hits = [b for b in self.BANNED if b in blob]
        assert not hits, f"{path.name} carries company-specific data: {hits}"

    @pytest.mark.parametrize("path", [TEMPLATE_JSON, TEMPLATE_MD])
    def test_no_brand_hex_literals(self, path):
        """Brand colours come from config, so the template must not fix them."""
        import re

        blob = path.read_text(encoding="utf-8")
        assert not re.search(r"#[0-9a-fA-F]{6}\b", blob)


class TestExclusionsAreDeclared:
    def test_strengths_section_is_excluded(self, template):
        joined = " ".join(template["excluded_by_design"]).lower()
        assert "strengths" in joined

    def test_contact_details_are_excluded(self, template):
        joined = " ".join(template["excluded_by_design"]).lower()
        assert "contact" in joined and "email" in joined

    def test_analyst_context_is_json_only(self, template):
        joined = " ".join(template["excluded_by_design"]).lower()
        assert "analyst_context" in joined

    def test_dropped_findings_never_render(self, template):
        flags = next(z for z in template["zones"] if z["id"] == "red_flags")
        assert "dropped_findings" in json.dumps(flags["excluded"])
