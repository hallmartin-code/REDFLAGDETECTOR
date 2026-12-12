"""The data contracts. Field names here are load-bearing: the renderer, the
validator and the lead writer all address them directly. Do not rename.
"""

from __future__ import annotations

from datetime import date
from enum import Enum
from typing import Literal

from pydantic import BaseModel, Field, field_validator

EvidenceKind = Literal[
    "deck",
    "financial_model",
    "cap_table",
    "contract",
    "metrics",
    "market_claim",
    "term_sheet",
    "other",
]

Severity = Literal["critical", "high", "medium", "low"]
Likelihood = Literal["confirmed", "probable", "possible", "speculative"]
Recommendation = Literal["pass", "watch", "advance_with_conditions", "advance"]
Confidence = Literal["low", "medium", "high"]
Urgency = Literal["immediate", "high", "standard", "low", "hold"]
ConsentStatus = Literal["obtained", "verbal_only", "not_obtained", "declined", "unknown"]


class Domain(str, Enum):
    """The twelve flag domains, in the order they are assessed and ranked."""

    GOVERNANCE = "governance"
    OWNERSHIP_CAP_TABLE = "ownership_cap_table"
    CUSTOMER_REVENUE_CONCENTRATION = "customer_revenue_concentration"
    CHURN_RETENTION = "churn_retention"
    UNIT_ECONOMICS = "unit_economics"
    RUNWAY_BURN = "runway_burn"
    VALUATION = "valuation"
    REGULATORY_COMPLIANCE = "regulatory_compliance"
    INTELLECTUAL_PROPERTY = "intellectual_property"
    LITIGATION_LIABILITIES = "litigation_liabilities"
    TEAM_GAPS = "team_gaps"
    INCONSISTENT_STATEMENTS = "inconsistent_statements"


DOMAIN_ORDER: list[Domain] = list(Domain)
DOMAIN_INDEX: dict[Domain, int] = {d: i for i, d in enumerate(DOMAIN_ORDER)}

DOMAIN_LABELS: dict[Domain, str] = {
    Domain.GOVERNANCE: "Governance",
    Domain.OWNERSHIP_CAP_TABLE: "Ownership & cap table",
    Domain.CUSTOMER_REVENUE_CONCENTRATION: "Customer & revenue concentration",
    Domain.CHURN_RETENTION: "Churn & retention",
    Domain.UNIT_ECONOMICS: "Unit economics",
    Domain.RUNWAY_BURN: "Runway & burn",
    Domain.VALUATION: "Valuation",
    Domain.REGULATORY_COMPLIANCE: "Regulatory & compliance",
    Domain.INTELLECTUAL_PROPERTY: "Intellectual property",
    Domain.LITIGATION_LIABILITIES: "Litigation & liabilities",
    Domain.TEAM_GAPS: "Team gaps",
    Domain.INCONSISTENT_STATEMENTS: "Inconsistent statements",
}


class Evidence(BaseModel):
    source_file: str
    locator: str  # "slide 7", "p. 12", "Cap Table!B14"
    quote: str = Field(max_length=240)
    kind: EvidenceKind

    # Set by the citation gate, never by the model.
    match_tier: str | None = None
    locator_repaired_from: str | None = None

    @field_validator("quote")
    @classmethod
    def _quote_not_blank(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("evidence quote may not be blank")
        return v


class Finding(BaseModel):
    id: str
    domain: Domain
    title: str = Field(max_length=80)
    claim: str
    concern: str
    severity: Severity
    likelihood: Likelihood
    priority: int = 0  # computed in rank.py; any model-supplied value is discarded
    evidence: list[Evidence] = Field(min_length=1)
    quantification: str | None = None
    mitigation: str
    diligence_ask: str
    analyst_context: str | None = None
    severity_justification: str | None = None

    @field_validator("id")
    @classmethod
    def _slug(cls, v: str) -> str:
        s = v.strip().lower().replace(" ", "-")
        if not s:
            raise ValueError("finding id may not be blank")
        return s


class DomainAssessment(BaseModel):
    """Proof that a domain was considered. A missing entry is a bug, not a pass."""

    domain: Domain
    status: Literal["findings", "no_material_issue", "cannot_assess"]
    note: str = ""  # for cannot_assess: the specific missing input


class DisclosureGap(BaseModel):
    item: str
    why_it_matters: str
    blocks_stage: bool = False


class Verdict(BaseModel):
    recommendation: Recommendation
    one_line: str = Field(max_length=160)
    conditions: list[str] = Field(default_factory=list)
    confidence: Confidence
    confidence_basis: str


class CompanyProfile(BaseModel):
    """Descriptive facts read off the materials. Every field may be None -
    an undisclosed sector is reported as undisclosed, never guessed."""

    company_name: str
    company_website: str | None = None
    sector: str | None = None
    stage: str | None = None
    location: str | None = None
    founders: list[str] = Field(default_factory=list)
    raise_target: str | None = None
    instrument: str | None = None
    pre_money_valuation: str | None = None
    amount_committed: str | None = None
    lead_investor: str | None = None
    use_of_funds: str | None = None
    close_timing_signal: str | None = None  # quote-backed hint for urgency


class ModelResponse(BaseModel):
    """Exactly what the model is allowed to return."""

    company: CompanyProfile
    verdict: Verdict
    findings: list[Finding] = Field(default_factory=list)
    domain_assessments: list[DomainAssessment] = Field(default_factory=list)
    disclosure_gaps: list[DisclosureGap] = Field(default_factory=list)


class DroppedFinding(BaseModel):
    """A finding removed by the validator, kept so nothing vanishes silently."""

    finding_id: str
    title: str
    domain: Domain
    reason: str
    offending_quote: str | None = None
    cited_locator: str | None = None


class OmittedFromPdf(BaseModel):
    kind: Literal["finding", "disclosure_gap", "metric_cell", "concern_text"]
    ref: str
    reason: str


class LeadRecord(BaseModel):
    lead_id: str
    run_date: date
    user_name: str | None = None
    user_email: str | None = None
    user_org: str | None = None
    source_channel: str | None = None
    company_name: str
    company_website: str | None = None
    sector: str | None = None
    stage: str | None = None
    location: str | None = None
    founders: list[str] = Field(default_factory=list)
    raise_target: str | None = None
    instrument: str | None = None
    pre_money_valuation: str | None = None
    amount_committed: str | None = None
    use_of_funds: str | None = None
    major_flags: list[str] = Field(default_factory=list)
    flag_count_by_severity: dict[str, int] = Field(default_factory=dict)
    urgency: Urgency
    urgency_rationale: str
    consent_status: ConsentStatus = "not_obtained"
    consent_source: str | None = None
    next_action: str
    owner: str | None = None


class RunMetadata(BaseModel):
    run_id: str
    run_timestamp: str
    model: str
    deck_file: str
    supporting_files: list[str] = Field(default_factory=list)
    document_inventory: list[dict] = Field(default_factory=list)
    ocr_used: bool = False
    passes: int = 1
    pages_by_pass: dict[str, list[str]] = Field(default_factory=dict)
    input_tokens: int | None = None
    output_tokens: int | None = None
    prompt_sha256: str | None = None
    schema_retries: int = 0
    # Technical notes on how the model's reply was read. Not user warnings.
    model_notes: list[str] = Field(default_factory=list)


class Analysis(BaseModel):
    """The complete artifact. The PDF is a strict subset of this."""

    run: RunMetadata
    company: CompanyProfile
    verdict: Verdict
    findings: list[Finding] = Field(default_factory=list)
    domain_assessments: list[DomainAssessment] = Field(default_factory=list)
    disclosure_gaps: list[DisclosureGap] = Field(default_factory=list)
    computed_facts: list[dict] = Field(default_factory=list)
    contradictions: list[dict] = Field(default_factory=list)
    dropped_findings: list[DroppedFinding] = Field(default_factory=list)
    omitted_from_pdf: list[OmittedFromPdf] = Field(default_factory=list)
    validator_report: dict = Field(default_factory=dict)
    data_coverage_pct: int = 0
    lead: LeadRecord | None = None
