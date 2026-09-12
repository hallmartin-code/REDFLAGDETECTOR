"""Assemble the TEN Capital lead intelligence record.

Consent is the load-bearing field here. It is only ever set from an explicit
operator input or a machine-readable field in the source materials, and it
defaults to not_obtained. The fact that a deck was shared is not consent.
"""

from __future__ import annotations

import re
from datetime import date

from ..analyze.prompt import OperatorMetadata
from ..analyze.rank import compute_urgency, lead_id, next_action
from ..models import Analysis, ConsentStatus, LeadRecord

VALID_CONSENT: tuple[ConsentStatus, ...] = (
    "obtained", "verbal_only", "not_obtained", "declined", "unknown",
)

# A machine-readable consent declaration in the materials, e.g.
#   consent_to_share: obtained
_CONSENT_DECLARATION = re.compile(
    r"\bconsent(?:_to_share|_status)?\s*[:=]\s*"
    r"(obtained|verbal_only|not_obtained|declined|unknown)\b",
    re.IGNORECASE,
)

_SUBMITTER = re.compile(r"^\s*(?P<name>[^<]+?)\s*<(?P<email>[^>]+)>\s*$")


def parse_submitter(value: str | None) -> tuple[str | None, str | None]:
    """'Name <email>' -> (name, email). A bare value is treated as a name."""
    if not value or not value.strip():
        return None, None
    match = _SUBMITTER.match(value)
    if match:
        return match.group("name").strip(), match.group("email").strip()
    if "@" in value:
        return None, value.strip()
    return value.strip(), None


def consent_from_materials(index) -> tuple[ConsentStatus, str] | None:
    """A machine-readable consent field in the documents, if one exists.

    Only an explicit declaration counts. Prose that merely sounds permissive is
    ignored: this function returns None rather than guessing.
    """
    for page in index.pages():
        match = _CONSENT_DECLARATION.search(page.searchable_raw)
        if match:
            status = match.group(1).lower()
            if status in VALID_CONSENT:
                return status, f"{page.source_file} {page.locator}"
    return None


def resolve_consent(
    operator_value: str,
    operator_source: str | None,
    index=None,
) -> tuple[ConsentStatus, str | None]:
    """Operator input wins; a declaration in the materials is the only fallback."""
    value = (operator_value or "not_obtained").strip().lower()
    if value not in VALID_CONSENT:
        value = "not_obtained"

    if value != "not_obtained":
        return value, operator_source or "operator-supplied via --consent"

    if index is not None:
        found = consent_from_materials(index)
        if found:
            status, where = found
            return status, f"declared in the materials at {where}"

    return "not_obtained", None


def build_lead(
    analysis: Analysis,
    meta: OperatorMetadata,
    *,
    run_date: date | None = None,
    index=None,
) -> LeadRecord:
    run_date = run_date or date.fromisoformat(analysis.run.run_timestamp.split("T")[0])
    company = analysis.company

    consent_status, consent_source = resolve_consent(
        meta.consent_status, meta.consent_source, index
    )

    urgency, rationale = compute_urgency(
        analysis.findings, company, analysis.verdict, consent_status
    )

    severity_counts: dict[str, int] = {}
    for f in analysis.findings:
        severity_counts[f.severity] = severity_counts.get(f.severity, 0) + 1

    return LeadRecord(
        lead_id=lead_id(company.company_name, company.raise_target, run_date),
        run_date=run_date,
        user_name=meta.submitter_name,
        user_email=meta.submitter_email,
        user_org=meta.submitter_org,
        source_channel=meta.source_channel,
        company_name=company.company_name,
        company_website=company.company_website,
        sector=company.sector,
        stage=company.stage,
        location=company.location,
        founders=list(company.founders),
        raise_target=company.raise_target,
        instrument=company.instrument,
        pre_money_valuation=company.pre_money_valuation,
        amount_committed=company.amount_committed,
        use_of_funds=company.use_of_funds,
        major_flags=[f.title for f in analysis.findings[:5]],
        flag_count_by_severity=severity_counts,
        urgency=urgency,
        urgency_rationale=rationale,
        consent_status=consent_status,
        consent_source=consent_source,
        next_action=next_action(urgency, analysis.verdict, consent_status),
        owner=meta.owner,
    )
