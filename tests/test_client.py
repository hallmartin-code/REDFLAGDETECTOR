"""The model client: schema enforcement, retry policy, and multi-pass merge.

The API is mocked throughout. One opt-in live test sits behind IC_LIVE_TEST=1.
"""

from __future__ import annotations

import os
from types import SimpleNamespace

import anthropic
import pytest

from ic_onepager.analyze.client import (
    TOOL_NAME,
    ModelCallError,
    _accepts_temperature,
    _merge,
    _request_kwargs,
    _tool_definition,
    call_model,
)
from ic_onepager.analyze.prompt import PromptPass
from ic_onepager.config import Settings
from ic_onepager.models import (
    CompanyProfile,
    Domain,
    DomainAssessment,
    Evidence,
    Finding,
    ModelResponse,
    Verdict,
)


def valid_payload(**overrides) -> dict:
    payload = {
        "company": {"company_name": "Kestrel Health", "sector": "digital health"},
        "verdict": {
            "recommendation": "pass",
            "one_line": "Four months of runway against an eighteen-month milestone.",
            "conditions": [],
            "confidence": "medium",
            "confidence_basis": "no churn or valuation disclosed",
        },
        "findings": [
            {
                "id": "runway-gap",
                "domain": "runway_burn",
                "title": "Runway ends 14 months before the stated milestone",
                "claim": "Cash on hand $1,640,000 against $410,000 monthly burn.",
                "concern": "The company runs out of cash before clearance.",
                "severity": "critical",
                "likelihood": "confirmed",
                "evidence": [
                    {
                        "source_file": "kestrel_deck.pptx",
                        "locator": "slide 4",
                        "quote": "Cash on hand $1,640,000.",
                        "kind": "deck",
                    }
                ],
                "quantification": "4.0 months runway",
                "mitigation": "Require a bridge commitment as a closing condition.",
                "diligence_ask": "The current bank statement.",
            }
        ],
        "domain_assessments": [
            {"domain": d.value, "status": "no_material_issue", "note": ""}
            for d in Domain
        ],
        "disclosure_gaps": [
            {"item": "monthly gross churn", "why_it_matters": "x", "blocks_stage": True}
        ],
    }
    payload.update(overrides)
    return payload


class FakeMessage:
    def __init__(self, payload=None, *, text=None, block_id="tu_1"):
        if payload is not None:
            self.content = [
                SimpleNamespace(
                    type="tool_use", name=TOOL_NAME, input=payload, id=block_id
                )
            ]
        else:
            self.content = [SimpleNamespace(type="text", text=text or "")]
        self.usage = SimpleNamespace(input_tokens=1000, output_tokens=500)
        self.stop_reason = "tool_use"


class FakeMessages:
    def __init__(self, responses):
        self._responses = list(responses)
        self.calls: list[dict] = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        nxt = self._responses.pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        return nxt


class FakeClient:
    def __init__(self, responses):
        self.messages = FakeMessages(responses)


@pytest.fixture
def settings() -> Settings:
    return Settings(ANTHROPIC_API_KEY="test-key")


@pytest.fixture
def one_pass() -> list[PromptPass]:
    return [PromptPass(index=1, total=1, documents=["d.pptx"], pages=["d.pptx slide 1"],
                       text="PAYLOAD")]


def run(monkeypatch, responses, passes, settings, **kw):
    fake = FakeClient(responses)
    monkeypatch.setattr("ic_onepager.analyze.client._client", lambda s: fake)
    result = call_model(passes, settings=settings, system_prompt="SYSTEM", **kw)
    return result, fake


# --------------------------------------------------------------------------
class TestToolDefinition:
    def test_schema_is_the_pydantic_contract(self):
        tool = _tool_definition()
        assert tool["name"] == TOOL_NAME
        assert set(tool["input_schema"]["required"]) == {"company", "verdict"}

    def test_strict_is_off_because_the_grammar_is_too_large(self):
        """The API refuses this schema in strict mode; the default must reflect that."""
        assert "strict" not in _tool_definition()

    def test_length_limits_are_restated_in_the_description(self):
        desc = _tool_definition()["description"]
        assert "80" in desc and "240" in desc


class TestRequestKwargs:
    def test_temperature_omitted_on_models_that_removed_it(self):
        assert not _accepts_temperature("claude-opus-5")
        kwargs = _request_kwargs("claude-opus-5", Settings(ANTHROPIC_API_KEY="k"))
        assert "temperature" not in kwargs
        assert kwargs["output_config"] == {"effort": "high"}

    def test_temperature_pinned_to_zero_where_supported(self):
        assert _accepts_temperature("claude-haiku-4-5")
        kwargs = _request_kwargs("claude-haiku-4-5", Settings(ANTHROPIC_API_KEY="k"))
        assert kwargs["temperature"] == 0.0


class TestCallModel:
    def test_valid_response_parses(self, monkeypatch, one_pass, settings):
        result, fake = run(monkeypatch, [FakeMessage(valid_payload())], one_pass, settings)
        assert result.response.company.company_name == "Kestrel Health"
        assert len(result.response.findings) == 1
        assert result.schema_retries == 0
        assert result.input_tokens == 1000 and result.output_tokens == 500
        assert result.prompt_sha256

    def test_tool_choice_forces_the_tool(self, monkeypatch, one_pass, settings):
        _, fake = run(monkeypatch, [FakeMessage(valid_payload())], one_pass, settings)
        assert fake.messages.calls[0]["tool_choice"] == {"type": "tool", "name": TOOL_NAME}

    def test_schema_failure_retries_once_then_succeeds(self, monkeypatch, one_pass, settings):
        bad = valid_payload()
        bad["findings"][0]["title"] = "x" * 120  # exceeds the 80-char contract
        result, fake = run(
            monkeypatch, [FakeMessage(bad), FakeMessage(valid_payload())], one_pass, settings
        )
        assert result.schema_retries == 1
        assert len(fake.messages.calls) == 2

    def test_retry_uses_the_tool_result_protocol(self, monkeypatch, one_pass, settings):
        """A prose retry turn made the model nest the payload; use tool_result."""
        bad = valid_payload()
        bad["findings"][0]["title"] = "x" * 120
        _, fake = run(
            monkeypatch, [FakeMessage(bad), FakeMessage(valid_payload())], one_pass, settings
        )
        retry_messages = fake.messages.calls[1]["messages"]
        assert retry_messages[1]["role"] == "assistant"
        assert retry_messages[2]["role"] == "user"
        block = retry_messages[2]["content"][0]
        assert block["type"] == "tool_result"
        assert block["is_error"] is True
        assert block["tool_use_id"] == "tu_1"

    def test_second_schema_failure_raises_rather_than_patching(
        self, monkeypatch, one_pass, settings
    ):
        bad = valid_payload()
        bad["findings"][0]["title"] = "x" * 120
        with pytest.raises(ModelCallError, match="failed schema validation twice"):
            run(monkeypatch, [FakeMessage(bad), FakeMessage(bad)], one_pass, settings)

    def test_envelope_is_unwrapped_and_recorded(self, monkeypatch, one_pass, settings):
        """The model sometimes wraps the review in {"input": ...}.

        Unwrapping a sole-key envelope alters no field and the object inside is
        still fully validated, so it costs no retry - but it is recorded rather
        than passing silently.
        """
        nested = {"input": valid_payload()}
        result, fake = run(monkeypatch, [FakeMessage(nested)], one_pass, settings)
        assert result.response.company.company_name == "Kestrel Health"
        assert result.schema_retries == 0
        assert len(fake.messages.calls) == 1
        assert any("wrapped in a 'input' key" in n for n in result.notes)

    def test_envelope_note_goes_to_the_run_record_not_the_user(
        self, monkeypatch, settings, tmp_path
    ):
        """It once showed in the warnings box, where it means nothing to a founder."""
        from pptx import Presentation

        from ic_onepager import pipeline

        prs = Presentation()
        slide = prs.slides.add_slide(prs.slide_layouts[1])
        slide.shapes.title.text = "Kestrel Health"
        slide.placeholders[1].text = "Cash on hand $1,640,000. Monthly burn $410,000."
        deck = tmp_path / "kestrel_deck.pptx"
        prs.save(deck)

        fake = FakeClient([FakeMessage({"input": valid_payload()})])
        monkeypatch.setattr("ic_onepager.analyze.client._client", lambda s: fake)
        outputs = pipeline.run_review(
            deck, out_dir=tmp_path / "out", settings=settings, notify=False
        )
        assert not any("payload" in w for w in outputs.warnings)
        assert outputs.analysis.run.model_notes == ["payload arrived wrapped in a 'input' key"]

    def test_envelope_with_extra_keys_is_not_unwrapped(self, monkeypatch, one_pass, settings):
        """Only a *sole* envelope key is structural; anything else is content."""
        ambiguous = {"input": valid_payload(), "commentary": "also here"}
        with pytest.raises(ModelCallError):
            run(
                monkeypatch,
                [FakeMessage(ambiguous), FakeMessage(ambiguous)],
                one_pass, settings,
            )

    def test_content_is_never_repaired_to_make_it_validate(
        self, monkeypatch, one_pass, settings
    ):
        """An over-long title is the model's content; it is retried, not trimmed."""
        bad = valid_payload()
        bad["findings"][0]["title"] = "x" * 120
        with pytest.raises(ModelCallError, match="failed schema validation twice"):
            run(monkeypatch, [FakeMessage(bad), FakeMessage(bad)], one_pass, settings)

    def test_prose_response_is_an_error(self, monkeypatch, one_pass, settings):
        with pytest.raises(ModelCallError):
            run(
                monkeypatch,
                [FakeMessage(None, text="I cannot do that"),
                 FakeMessage(None, text="I cannot do that")],
                one_pass, settings,
            )

    def test_api_error_is_wrapped(self, monkeypatch, one_pass, settings):
        exc = anthropic.APIConnectionError(request=SimpleNamespace())
        with pytest.raises(ModelCallError, match="Anthropic API call failed"):
            run(monkeypatch, [exc], one_pass, settings)


class TestMultiPassMerge:
    def _response(self, *, findings, statuses, company=None, recommendation="watch"):
        return ModelResponse(
            company=company or CompanyProfile(company_name="A"),
            verdict=Verdict(recommendation=recommendation, one_line="x",
                            confidence="medium", confidence_basis="y"),
            findings=findings,
            domain_assessments=[
                DomainAssessment(domain=d, status=s) for d, s in statuses.items()
            ],
        )

    def _finding(self, fid, domain=Domain.RUNWAY_BURN):
        return Finding(
            id=fid, domain=domain, title="t", claim="c", concern="c",
            severity="high", likelihood="confirmed",
            evidence=[Evidence(source_file="d.pptx", locator="slide 1",
                               quote="q", kind="deck")],
            mitigation="m", diligence_ask="a",
        )

    def test_findings_accumulate_without_duplicates(self):
        a = self._response(findings=[self._finding("x")], statuses={})
        b = self._response(findings=[self._finding("x"), self._finding("y")], statuses={})
        merged = _merge(a, b)
        assert sorted(f.id for f in merged.findings) == ["x", "y"]

    def test_assessed_domain_beats_cannot_assess(self):
        a = self._response(findings=[], statuses={Domain.VALUATION: "cannot_assess"})
        b = self._response(findings=[], statuses={Domain.VALUATION: "no_material_issue"})
        merged = _merge(a, b)
        entry = next(e for e in merged.domain_assessments if e.domain == Domain.VALUATION)
        assert entry.status == "no_material_issue"

    def test_more_cautious_verdict_wins(self):
        a = self._response(findings=[], statuses={}, recommendation="advance")
        b = self._response(findings=[], statuses={}, recommendation="pass")
        assert _merge(a, b).verdict.recommendation == "pass"

    def test_company_fields_fill_forward(self):
        a = self._response(findings=[], statuses={},
                           company=CompanyProfile(company_name="A"))
        b = self._response(findings=[], statuses={},
                           company=CompanyProfile(company_name="A", sector="health"))
        assert _merge(a, b).company.sector == "health"


@pytest.mark.skipif(
    os.environ.get("IC_LIVE_TEST") != "1",
    reason="live API test; set IC_LIVE_TEST=1 to enable",
)
def test_live_call_against_the_adversarial_fixture():
    from pathlib import Path

    from ic_onepager.analyze.prompt import OperatorMetadata, build_passes
    from ic_onepager.compute.pipeline import compute_all
    from ic_onepager.ingest.router import build_index

    fixtures = Path(__file__).parent / "fixtures" / "adversarial"
    index = build_index(fixtures / "kestrel_deck.pptx", [fixtures / "kestrel_model.xlsx"])
    bundle = compute_all(index)
    passes = build_passes(index, bundle, OperatorMetadata())
    result = call_model(passes)
    assert result.response.findings
    assert len(result.response.domain_assessments) == len(Domain)
