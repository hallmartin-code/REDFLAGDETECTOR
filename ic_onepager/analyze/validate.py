"""The citation gate, the arithmetic re-check, and domain-coverage conformance.

This is the module that makes the output trustworthy. It assumes the model may
have fabricated anything, and it re-checks every quote against the extraction
index before the finding is allowed near the PDF. Nothing is repaired silently:
a dropped finding is written to `dropped_findings` with the reason, and a
repaired locator records what it was repaired from.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from ..compute.pipeline import ComputeBundle
from ..ingest.index import (
    TIER_CASEFOLD,
    TIER_NAMES,
    TIER_NORMALIZED,
    TIER_NOT_FOUND,
    ExtractionIndex,
)
from ..models import (
    Domain,
    DroppedFinding,
    Evidence,
    Finding,
    ModelResponse,
)

MAX_QUOTE_CHARS = 240

# Numbers below this are too common (counts, small ordinals) for an unsourced
# appearance to mean anything; checking them produces noise, not signal.
_MIN_INTERESTING_NUMBER = 3


@dataclass
class ValidationReport:
    findings_in: int = 0
    findings_out: int = 0
    evidence_checked: int = 0
    evidence_dropped: int = 0
    locators_repaired: int = 0
    tier_counts: dict[str, int] = field(default_factory=dict)
    unverified_numbers: list[dict] = field(default_factory=list)
    domains_missing: list[str] = field(default_factory=list)
    domains_duplicated: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    @property
    def strict_ok(self) -> bool:
        """Under --strict nothing may have been dropped or left unverified."""
        return (
            self.evidence_dropped == 0
            and not self.unverified_numbers
            and not self.domains_missing
            and self.tier_counts.get(TIER_NAMES[TIER_CASEFOLD], 0) == 0
        )

    def to_dict(self) -> dict:
        return {
            "findings_in": self.findings_in,
            "findings_out": self.findings_out,
            "evidence_checked": self.evidence_checked,
            "evidence_dropped": self.evidence_dropped,
            "locators_repaired": self.locators_repaired,
            "match_tiers": self.tier_counts,
            "unverified_numbers": self.unverified_numbers,
            "domains_missing": self.domains_missing,
            "domains_duplicated": self.domains_duplicated,
            "notes": self.notes,
            "strict_ok": self.strict_ok,
        }


@dataclass
class ValidationResult:
    findings: list[Finding]
    dropped: list[DroppedFinding]
    report: ValidationReport


# --------------------------------------------------------------------------
# citation gate
# --------------------------------------------------------------------------
def _check_evidence(
    ev: Evidence, index: ExtractionIndex, report: ValidationReport
) -> tuple[Evidence | None, str | None]:
    """Verify one Evidence. Returns (kept_evidence_or_None, reason_if_dropped)."""
    report.evidence_checked += 1

    if len(ev.quote) > MAX_QUOTE_CHARS:
        return None, f"quote exceeds {MAX_QUOTE_CHARS} characters"

    if index.document(ev.source_file) is None:
        known = ", ".join(d.filename for d in index.documents) or "(none)"
        return None, f"cites unknown source file '{ev.source_file}'; supplied files: {known}"

    tier, page = index.verify(ev.quote, ev.source_file, ev.locator)
    if tier == TIER_NOT_FOUND or page is None:
        return None, (
            f"quote not found anywhere in {ev.source_file}: {ev.quote[:90]!r}"
        )

    report.tier_counts[TIER_NAMES[tier]] = report.tier_counts.get(TIER_NAMES[tier], 0) + 1

    kept = ev.model_copy(update={"match_tier": TIER_NAMES[tier]})
    # The quote is real but the citation points at the wrong page: repair the
    # locator to where the text actually is, and record the original.
    if page.locator.casefold() != ev.locator.strip().casefold():
        kept = kept.model_copy(
            update={"locator": page.locator, "locator_repaired_from": ev.locator}
        )
        report.locators_repaired += 1
    if page.source_file != ev.source_file:
        kept = kept.model_copy(update={"source_file": page.source_file})
    return kept, None


def apply_citation_gate(
    findings: list[Finding],
    index: ExtractionIndex,
    report: ValidationReport,
    *,
    strict: bool = False,
) -> tuple[list[Finding], list[DroppedFinding]]:
    kept: list[Finding] = []
    dropped: list[DroppedFinding] = []

    for finding in findings:
        good: list[Evidence] = []
        reasons: list[str] = []
        for ev in finding.evidence:
            checked, reason = _check_evidence(ev, index, report)
            if checked is None:
                report.evidence_dropped += 1
                reasons.append(reason or "unverifiable")
                continue
            if strict and checked.match_tier == TIER_NAMES[TIER_CASEFOLD]:
                report.evidence_dropped += 1
                reasons.append(
                    f"quote matched only when ignoring case, refused under --strict: "
                    f"{ev.quote[:90]!r}"
                )
                continue
            good.append(checked)

        if not good:
            dropped.append(
                DroppedFinding(
                    finding_id=finding.id,
                    title=finding.title,
                    domain=finding.domain,
                    reason="; ".join(reasons) or "no verifiable evidence",
                    offending_quote=finding.evidence[0].quote if finding.evidence else None,
                    cited_locator=finding.evidence[0].locator if finding.evidence else None,
                )
            )
            continue

        if reasons:
            report.notes.append(
                f"{finding.id}: {len(reasons)} evidence item(s) dropped, "
                f"{len(good)} kept - {reasons[0]}"
            )
        kept.append(finding.model_copy(update={"evidence": good}))

    return kept, dropped


# --------------------------------------------------------------------------
# arithmetic re-check
# --------------------------------------------------------------------------
_NUM_RE = re.compile(r"-?\d[\d,]*(?:\.\d+)?")


def _numbers_in(text: str) -> list[str]:
    return [m.group(0) for m in _NUM_RE.finditer(text or "")]


def _canon(token: str) -> str:
    t = token.replace(",", "").rstrip("0").rstrip(".")
    return t or "0"


# "slide 8", "p. 12", "Cap Table!B14" - addresses, not claims about the company.
_LOCATOR_REF = re.compile(
    r"\b(?:slide|page|p\.|pp\.|sheet|tab|row|cell)\s*\d+|![A-Z]{1,3}\d+",
    re.IGNORECASE,
)


def _as_float(token: str) -> float | None:
    try:
        return float(token.replace(",", ""))
    except ValueError:
        return None


def _known_values(bundle: ComputeBundle, index: ExtractionIndex) -> set[float]:
    """Every quantity the application computed or that appears in the sources.

    Values are collected as numbers, not as display strings: the model may
    restate a computed "$3.90M" as "3,900,000", and that is the same fact. Both
    the fraction and the percentage reading of a ratio are registered, since
    0.61 in a model and 61% on a slide are one number.
    """
    known: set[float] = set()

    def add(value: float | None) -> None:
        if value is None:
            return
        known.add(round(value, 4))
        # A ratio written as a percentage, and vice versa: 0.61 and 61.
        known.add(round(value * 100, 4))
        known.add(round(value / 100, 4))
        # A figure written in scaled shorthand: $5,200,000 restated as "$5.2M"
        # is the source number, not a new one.
        for scale in (1e3, 1e6, 1e9):
            scaled = value / scale
            if scaled >= 0.001:
                known.add(round(scaled, 4))

    def add_text(text: str) -> None:
        for token in _numbers_in(text):
            add(_as_float(token))

    for fact in bundle.facts:
        add(fact.value)
        add_text(fact.display)
        add_text(fact.formula or "")
        for i in fact.inputs:
            add_text(i.display)
            add_text(i.quote)
    for c in bundle.contradictions:
        add_text(c.summary)
        add_text(c.delta)
        for s in c.sources:
            add(s.value)
            add_text(s.quote)
        # The gap between two conflicting figures is the quantity a finding
        # actually cites ("$900,000 unaccounted for"). It is computed here, so
        # the model repeating it is reporting, not doing arithmetic of its own.
        values = [s.value for s in c.sources if s.value is not None]
        for i, a in enumerate(values):
            for b in values[i + 1:]:
                add(abs(a - b))
    for page in index.pages():
        add_text(page.searchable_raw)
    return known


def recheck_arithmetic(
    findings: list[Finding],
    bundle: ComputeBundle,
    index: ExtractionIndex,
    report: ValidationReport,
) -> None:
    """Flag numbers in model prose that came from neither the sources nor compute/.

    The model is forbidden from doing arithmetic. This does not re-derive its
    claims - it checks that every figure it printed can be traced to a computed
    fact or to the documents, which is the property that actually matters.
    """
    known = _known_values(bundle, index)
    for finding in findings:
        quoted = " ".join(ev.quote for ev in finding.evidence)
        for field_name in ("quantification", "concern", "claim", "title"):
            text = getattr(finding, field_name, None)
            if not text:
                continue
            # Citations name slides and cells; those digits address the source,
            # they do not assert anything about the company.
            text = _LOCATOR_REF.sub(" ", text)
            for token in _numbers_in(text):
                value = _as_float(token)
                if value is None or abs(value) < _MIN_INTERESTING_NUMBER:
                    continue
                if round(value, 4) in known:
                    continue
                if token in quoted:
                    continue
                report.unverified_numbers.append(
                    {
                        "finding_id": finding.id,
                        "field": field_name,
                        "number": token,
                        "reason": (
                            "not present in COMPUTED FACTS, the detected "
                            "contradictions, or any source document"
                        ),
                    }
                )


# --------------------------------------------------------------------------
# domain coverage
# --------------------------------------------------------------------------
def check_domain_coverage(response: ModelResponse, report: ValidationReport) -> None:
    seen: dict[str, int] = {}
    for entry in response.domain_assessments:
        seen[entry.domain.value] = seen.get(entry.domain.value, 0) + 1
    for domain in Domain:
        if domain.value not in seen:
            report.domains_missing.append(domain.value)
    report.domains_duplicated = [k for k, v in seen.items() if v > 1]


def data_coverage_pct(response: ModelResponse) -> int:
    """Share of the twelve domains that were assessable at all."""
    total = len(Domain)
    if not response.domain_assessments:
        return 0
    assessable = sum(
        1 for e in response.domain_assessments if e.status != "cannot_assess"
    )
    return round(100 * assessable / total)


# --------------------------------------------------------------------------
def validate(
    response: ModelResponse,
    index: ExtractionIndex,
    bundle: ComputeBundle,
    *,
    strict: bool = False,
) -> ValidationResult:
    report = ValidationReport(findings_in=len(response.findings))
    check_domain_coverage(response, report)
    kept, dropped = apply_citation_gate(response.findings, index, report, strict=strict)
    recheck_arithmetic(kept, bundle, index, report)
    report.findings_out = len(kept)
    return ValidationResult(findings=kept, dropped=dropped, report=report)
