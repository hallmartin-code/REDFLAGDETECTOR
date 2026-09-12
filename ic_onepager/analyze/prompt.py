"""Assemble the user payload the model sees.

Block order is fixed and every block is delimited, so a reviewer can read the
payload and know exactly what the model was and was not given. Nothing is ever
truncated silently: if content exceeds the budget, the payload is split into
document-scoped passes and each pass records which pages it carried.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field

from ..compute.pipeline import ComputeBundle
from ..config import PROMPTS_DIR, get_settings
from ..ingest.index import ExtractionIndex, SourceDocument
from ..models import DOMAIN_LABELS, Domain, ModelResponse

RULE = "=" * 78


@dataclass
class OperatorMetadata:
    """What the operator told us. Never inferred from the documents."""

    submitter_name: str | None = None
    submitter_email: str | None = None
    submitter_org: str | None = None
    source_channel: str | None = None
    consent_status: str = "not_obtained"
    consent_source: str | None = None
    owner: str | None = None
    company_override: str | None = None
    max_flags: int = 8


@dataclass
class PromptPass:
    """One model call's worth of payload."""

    index: int
    total: int
    documents: list[str]
    pages: list[str]
    text: str


def load_system_prompt() -> str:
    path = PROMPTS_DIR / "ic_reviewer.md"
    if not path.exists():
        raise FileNotFoundError(
            f"System prompt not found at {path}. It is a required asset, not a default."
        )
    return path.read_text(encoding="utf-8")


# --------------------------------------------------------------------------
# blocks
# --------------------------------------------------------------------------
def render_document_inventory(index: ExtractionIndex) -> str:
    lines = [RULE, "DOCUMENT INVENTORY", RULE]
    for entry in index.inventory():
        bits = [
            f"- {entry['filename']}",
            f"kind={entry['kind']}",
            f"pages={entry['pages']}",
            f"chars={entry['chars']:,}",
            f"tables={entry['tables']}",
        ]
        if entry["ocr_pages"]:
            bits.append(f"OCR_PAGES={entry['ocr_pages']}")
        if entry["converted_from"]:
            bits.append("converted_from_legacy_ppt=true")
        lines.append("  ".join(bits))
        for note in entry["notes"]:
            lines.append(f"    note: {note}")
    if not index.documents:
        lines.append("(no documents)")
    return "\n".join(lines)


def render_extracted_content(documents: list[SourceDocument]) -> str:
    lines = [RULE, "EXTRACTED CONTENT", RULE]
    lines.append(
        "Every chunk keeps its locator. Quote only from this block; a quote that "
        "does not appear here verbatim will be rejected by the citation gate."
    )
    for doc in documents:
        lines.append("")
        lines.append(f"### FILE: {doc.filename}  (kind={doc.kind})")
        if not doc.pages:
            lines.append("(no extractable content)")
            for note in doc.extraction_notes:
                lines.append(f"[extraction note] {note}")
            continue
        for page in doc.pages:
            flag = " [OCR]" if page.ocr_used else ""
            lines.append("")
            lines.append(f"--- {doc.filename} | {page.locator}{flag} ---")
            lines.append(page.raw_text.strip() or "(no text on this page)")
            if page.notes:
                lines.append(f"[speaker notes | {page.locator}]")
                lines.append(page.notes.strip())
    return "\n".join(lines)


def render_parsed_tables(documents: list[SourceDocument]) -> str:
    lines = [RULE, "PARSED TABLES", RULE]
    any_table = False
    for doc in documents:
        for page in doc.pages:
            for table in page.tables:
                any_table = True
                title = f" ({table.title})" if table.title else ""
                lines.append("")
                lines.append(f"--- {doc.filename} | {table.locator}{title} ---")
                for row in table.rows:
                    lines.append(" | ".join(row))
    if not any_table:
        lines.append("(no tables parsed from the supplied materials)")
    return "\n".join(lines)


def render_computed_facts(bundle: ComputeBundle) -> str:
    lines = [RULE, "COMPUTED FACTS", RULE]
    lines.append(
        "These are calculated by the application, not by you. Use them as given. "
        "An 'unavailable' entry means the input was not disclosed - report it as a "
        "disclosure gap, do not estimate it."
    )
    lines.append("")
    for fact in bundle.facts:
        if fact.available:
            lines.append(f"* {fact.label}: {fact.display}")
            if fact.formula:
                lines.append(f"    formula: {fact.formula}")
            for i in fact.inputs:
                lines.append(f'    input: {i.label} = {i.display}  [{i.citation}]  "{i.quote}"')
            if fact.note:
                lines.append(f"    note: {fact.note}")
        else:
            lines.append(f"* {fact.label}: unavailable - {fact.unavailable_reason}")
    if not bundle.facts:
        lines.append("(no facts computed)")
    return "\n".join(lines)


def render_contradictions(bundle: ComputeBundle) -> str:
    lines = [RULE, "DETECTED CONTRADICTIONS", RULE]
    lines.append(
        "Found deterministically by cross-document comparison before you were "
        "called. Each is a measured delta, not an interpretation. Report the "
        "material ones as findings in the inconsistent_statements domain, citing "
        "both sides."
    )
    lines.append("")
    if not bundle.contradictions:
        lines.append("(none detected)")
        return "\n".join(lines)
    for i, c in enumerate(bundle.contradictions, start=1):
        lines.append(f"{i}. [{c.kind}] {c.summary}")
        lines.append(f"   delta: {c.delta}")
        for s in c.sources:
            lines.append(f'   source: {s.display}  [{s.source_file} {s.locator}]  "{s.quote}"')
    return "\n".join(lines)


def render_operator_metadata(meta: OperatorMetadata) -> str:
    lines = [RULE, "OPERATOR METADATA", RULE]
    lines.append(
        "Supplied by the operator running this review, not read from the documents. "
        "Consent state is recorded here and must never be inferred from the fact "
        "that materials were shared."
    )
    lines.append("")
    lines.append(f"submitter_name: {meta.submitter_name or 'not supplied'}")
    lines.append(f"submitter_email: {meta.submitter_email or 'not supplied'}")
    lines.append(f"submitter_org: {meta.submitter_org or 'not supplied'}")
    lines.append(f"source_channel: {meta.source_channel or 'not supplied'}")
    lines.append(f"consent_status: {meta.consent_status}")
    lines.append(f"consent_source: {meta.consent_source or 'none recorded'}")
    lines.append(f"owner: {meta.owner or 'not assigned'}")
    if meta.company_override:
        lines.append(f"company_name_override: {meta.company_override}")
    lines.append(f"max_flags_for_pdf: {meta.max_flags}")
    return "\n".join(lines)


def render_domain_checklist() -> str:
    lines = [RULE, "REQUIRED DOMAIN COVERAGE", RULE]
    lines.append(
        "Return exactly one domain_assessments entry for each of the twelve keys "
        "below. status is 'findings', 'no_material_issue', or 'cannot_assess'; for "
        "'cannot_assess' the note must name the specific missing input."
    )
    lines.append("")
    for domain in Domain:
        lines.append(f"- {domain.value}  ({DOMAIN_LABELS[domain]})")
    return "\n".join(lines)


def render_schema() -> str:
    schema = ModelResponse.model_json_schema()
    lines = [RULE, "SCHEMA", RULE]
    lines.append(
        "Return a single JSON object conforming to this schema. No prose outside "
        "the JSON. Do not set `priority` - it is computed by the application and "
        "any value you supply is discarded."
    )
    lines.append("")
    lines.append(
        "HARD LIMITS - a payload breaking any of these is rejected outright:\n"
        "  * finding.title       <= 80 characters. State the problem in a short\n"
        "                          phrase; the detail belongs in `concern`.\n"
        "  * verdict.one_line    <= 160 characters.\n"
        "  * evidence.quote      <= 240 characters. Quote the shortest span that\n"
        "                          establishes the point.\n"
        "  * every domain in REQUIRED DOMAIN COVERAGE appears exactly once in\n"
        "    domain_assessments."
    )
    lines.append("")
    lines.append(json.dumps(schema, indent=2, sort_keys=True))
    return "\n".join(lines)


# --------------------------------------------------------------------------
# assembly
# --------------------------------------------------------------------------
def _static_blocks(bundle: ComputeBundle, meta: OperatorMetadata, index: ExtractionIndex) -> list[str]:
    """Blocks repeated in every pass so each call is independently answerable."""
    return [
        render_document_inventory(index),
        render_computed_facts(bundle),
        render_contradictions(bundle),
        render_operator_metadata(meta),
        render_domain_checklist(),
    ]


def build_passes(
    index: ExtractionIndex,
    bundle: ComputeBundle,
    meta: OperatorMetadata,
    *,
    char_budget: int | None = None,
) -> list[PromptPass]:
    """One pass if the content fits, otherwise one pass per document group.

    Splitting is by document, never mid-page, so a locator always refers to
    content the model actually saw in that pass.
    """
    budget = char_budget or get_settings().content_char_budget
    static = _static_blocks(bundle, meta, index)
    static_len = sum(len(b) for b in static) + len(render_schema())

    def compose(docs: list[SourceDocument], idx: int, total: int) -> PromptPass:
        body = "\n\n".join(
            [
                *static,
                render_extracted_content(docs),
                render_parsed_tables(docs),
                render_schema(),
            ]
        )
        if total > 1:
            header = (
                f"{RULE}\nPASS {idx} OF {total}\n{RULE}\n"
                f"This pass carries these documents: {', '.join(d.filename for d in docs)}.\n"
                f"Assess only what this pass contains; other documents are covered in "
                f"other passes. COMPUTED FACTS and DETECTED CONTRADICTIONS span all "
                f"documents and are repeated in full here.\n"
            )
            body = header + "\n" + body
        return PromptPass(
            index=idx,
            total=total,
            documents=[d.filename for d in docs],
            pages=[f"{d.filename} {p.locator}" for d in docs for p in d.pages],
            text=body,
        )

    content_len = len(render_extracted_content(index.documents)) + len(
        render_parsed_tables(index.documents)
    )
    if static_len + content_len <= budget or len(index.documents) <= 1:
        return [compose(index.documents, 1, 1)]

    # Group documents greedily into passes that fit the remaining budget.
    room = max(budget - static_len, 20_000)
    groups: list[list[SourceDocument]] = []
    current: list[SourceDocument] = []
    current_len = 0
    for doc in index.documents:
        doc_len = len(render_extracted_content([doc])) + len(render_parsed_tables([doc]))
        if current and current_len + doc_len > room:
            groups.append(current)
            current, current_len = [], 0
        current.append(doc)
        current_len += doc_len
    if current:
        groups.append(current)

    return [compose(g, i, len(groups)) for i, g in enumerate(groups, start=1)]


def build_user_payload(
    index: ExtractionIndex,
    bundle: ComputeBundle,
    meta: OperatorMetadata,
    *,
    char_budget: int | None = None,
) -> str:
    """Single-pass payload. Convenience for the common case and for debugging."""
    passes = build_passes(index, bundle, meta, char_budget=char_budget)
    return passes[0].text
