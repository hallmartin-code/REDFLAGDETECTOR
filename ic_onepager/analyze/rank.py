"""Priority and urgency.

Priority is computed, never model-supplied: the model judges severity and
likelihood, the application turns those into a total, stable ordering. Urgency
is about TEN's response window and is deliberately independent of deal quality -
a terrible deal closing in a week is still urgent to respond to, and a good one
with a governance problem is on hold regardless.
"""

from __future__ import annotations

import re
from datetime import date

from ..compute.facts import ranking_weights, thresholds
from ..models import (
    DOMAIN_INDEX,
    CompanyProfile,
    Domain,
    Finding,
    Urgency,
    Verdict,
)

# Domains where a critical finding forces a hold on outreach.
HOLD_DOMAINS = {
    Domain.GOVERNANCE,
    Domain.OWNERSHIP_CAP_TABLE,
    Domain.LITIGATION_LIABILITIES,
    Domain.INTELLECTUAL_PROPERTY,
}

_DAYS_RE = re.compile(r"\b(?P<n>\d{1,3})\s*(?:calendar\s*)?days?\b", re.IGNORECASE)
_WEEKS_RE = re.compile(r"\b(?P<n>\d{1,2})\s*weeks?\b", re.IGNORECASE)
_ALLOCATION_RE = re.compile(
    r"\b(allocation|co-?invest|closing|final close|oversubscribed|last tranche)\b",
    re.IGNORECASE,
)


def compute_priority(severity: str, likelihood: str) -> int:
    """severity_weight * likelihood_weight, clamped to 1-100."""
    w = ranking_weights()
    raw = w["severity_weight"][severity] * w["likelihood_weight"][likelihood]
    scaled = round(raw)
    return max(1, min(w["priority_scale_max"], scaled))


def rank_findings(findings: list[Finding]) -> list[Finding]:
    """Assign priority and return findings in a total, stable order.

    Ties break by domain order, then by id, so two runs over the same inputs
    produce byte-identical ordering.
    """
    for f in findings:
        f.priority = compute_priority(f.severity, f.likelihood)
    return sorted(
        findings,
        key=lambda f: (-f.priority, DOMAIN_INDEX[f.domain], f.id),
    )


def _close_window_days(text: str) -> int | None:
    """Shortest stated close window in days, from a quote-backed timing signal."""
    if not text:
        return None
    candidates: list[int] = []
    for m in _DAYS_RE.finditer(text):
        candidates.append(int(m.group("n")))
    for m in _WEEKS_RE.finditer(text):
        candidates.append(int(m.group("n")) * 7)
    return min(candidates) if candidates else None


def compute_urgency(
    findings: list[Finding],
    company: CompanyProfile,
    verdict: Verdict,
    consent_status: str,
) -> tuple[Urgency, str]:
    """TEN's response window, plus the reason, which must name its cause."""
    th = thresholds()

    # Hold overrides everything, and must say what caused it.
    if consent_status != "obtained":
        return (
            "hold",
            f"consent_status is '{consent_status}', not 'obtained'; no outreach "
            f"until consent is recorded",
        )
    blocking = [
        f for f in findings if f.severity == "critical" and f.domain in HOLD_DOMAINS
    ]
    if blocking:
        f = blocking[0]
        return (
            "hold",
            f"critical finding in {f.domain.value}: {f.title}",
        )

    signal = company.close_timing_signal or ""
    days = _close_window_days(signal)
    has_lead = bool(company.lead_investor)

    if days is not None and days <= th["close_window_days_immediate"]:
        return ("immediate", f"stated close window of {days} days: \"{signal.strip()}\"")
    if _ALLOCATION_RE.search(signal) and days is None:
        return (
            "immediate",
            f"an allocation or closing window is stated: \"{signal.strip()}\"",
        )
    if days is not None and days <= th["close_window_days_high"]:
        return (
            "high",
            f"actively raising with a stated close within {days} days"
            + (f", lead: {company.lead_investor}" if has_lead else ""),
        )
    if has_lead:
        return ("high", f"actively raising with a named lead ({company.lead_investor})")
    if company.raise_target:
        return ("standard", "raising, but no close date or lead investor is disclosed")
    return ("low", "no active raise is disclosed in the materials")


def next_action(urgency: Urgency, verdict: Verdict, consent_status: str) -> str:
    """The single next step, consistent with urgency and the verdict."""
    if urgency == "hold":
        if consent_status != "obtained":
            return "Record consent before any outreach or data-room request."
        return "Resolve the blocking finding before any outreach."
    if verdict.recommendation == "pass":
        return "Send a pass; no further diligence."
    if verdict.recommendation == "watch":
        return "Request the missing materials and re-screen; no meeting yet."
    if verdict.recommendation == "advance_with_conditions":
        return "Schedule the partner meeting; put the stated conditions on the agenda."
    return "Schedule the partner meeting."


def lead_id(company_name: str, raise_target: str | None, run_date: date) -> str:
    import hashlib

    basis = f"{company_name}{raise_target or ''}{run_date.isoformat()}"
    return hashlib.sha256(basis.encode("utf-8")).hexdigest()[:12]
