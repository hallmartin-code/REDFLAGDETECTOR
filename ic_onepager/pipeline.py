"""The end-to-end run: ingest -> extract -> compute -> prompt -> model ->
validate -> rank -> render -> lead.

One function, shared by the CLI and the web app, so both produce byte-identical
artifacts from the same inputs. Every intermediate is written to the workdir
when debug is on, which is what makes a finding traceable back to the exact
input the model saw.
"""

from __future__ import annotations

import json
import logging
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from .analyze.client import ModelCallError, call_model, dump_raw
from .analyze.prompt import OperatorMetadata, build_passes, load_system_prompt
from .analyze.rank import rank_findings
from .analyze.validate import data_coverage_pct, validate
from .compute.pipeline import compute_all
from .config import Settings, get_brand, get_settings
from .ingest.archive import ArchiveError, choose_deck, extract_archive, is_archive
from .ingest.router import UnreadableSource, build_index
from .lead.build import build_lead
from .lead.writers import (
    slugify,
    write_analysis_json,
    write_lead_csv,
    write_lead_json,
)
from .models import Analysis, RunMetadata
from .notify import EmailResult, send_report
from .render.onepager import render_onepager

log = logging.getLogger(__name__)


class PipelineError(RuntimeError):
    """A stage failed. `stage` names which one."""

    def __init__(self, message: str, stage: str, exit_code: int = 1) -> None:
        super().__init__(message)
        self.stage = stage
        self.exit_code = exit_code


@dataclass
class RunOutputs:
    analysis: Analysis
    onepager_pdf: Path | None = None
    analysis_json: Path | None = None
    lead_json: Path | None = None
    lead_csv: Path | None = None
    strict_ok: bool = True
    warnings: list[str] = field(default_factory=list)
    email: EmailResult | None = None

    @property
    def files(self) -> list[Path]:
        return [
            p for p in (self.onepager_pdf, self.analysis_json, self.lead_json, self.lead_csv)
            if p is not None
        ]


def _expand_archives(
    deck: Path,
    supporting: list[Path],
    *,
    out_dir: Path,
    run_id: str,
    settings: Settings,
    workdir: Path | None,
) -> tuple[Path, list[Path], list[str]]:
    """Replace any .zip with the documents inside it.

    When the deck itself is an archive, the primary deck is chosen from its
    contents and everything else becomes supporting material. The choice is
    recorded, because "which file did it treat as the deck" is the first thing
    someone will ask when the output looks wrong.
    """
    notes: list[str] = []
    if not is_archive(deck) and not any(is_archive(p) for p in supporting):
        return deck, supporting, notes

    scratch = (workdir or out_dir) / f"_archive_{run_id}"

    expanded_supporting: list[Path] = []
    for path in supporting:
        if not is_archive(path):
            expanded_supporting.append(path)
            continue
        result = extract_archive(path, scratch / path.stem, settings=settings)
        expanded_supporting.extend(result.files)
        notes.extend(result.notes)
        notes.extend(f"{path.name}: skipped {s}" for s in result.skipped)

    if is_archive(deck):
        result = extract_archive(deck, scratch / deck.stem, settings=settings)
        chosen, rest = choose_deck(result.files)
        notes.extend(result.notes)
        notes.extend(f"{deck.name}: skipped {s}" for s in result.skipped)
        notes.append(
            f"{deck.name}: treating {chosen.name} as the deck"
            + (f"; {len(rest)} file(s) as supporting material" if rest else "")
        )
        return chosen, rest + expanded_supporting, notes

    return deck, expanded_supporting, notes


def _dump(workdir: Path | None, name: str, text: str) -> None:
    if workdir is None:
        return
    workdir.mkdir(parents=True, exist_ok=True)
    (workdir / name).write_text(text, encoding="utf-8")


def run_review(
    deck: Path,
    supporting: list[Path] | None = None,
    *,
    out_dir: Path = Path("./output"),
    meta: OperatorMetadata | None = None,
    settings: Settings | None = None,
    model: str | None = None,
    max_flags: int = 8,
    strict: bool = False,
    allow_ocr: bool = True,
    workdir: Path | None = None,
    company_override: str | None = None,
    notify: bool = True,
) -> RunOutputs:
    settings = settings or get_settings()
    meta = meta or OperatorMetadata()
    if company_override:
        meta.company_override = company_override
    meta.max_flags = max_flags

    supporting = list(supporting or [])
    run_id = uuid.uuid4().hex[:12]
    started = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    warnings: list[str] = []

    # -- expand archives -------------------------------------------------
    # A .zip may arrive as the deck itself or alongside it. Expansion happens
    # before anything else so the rest of the pipeline only ever sees documents.
    try:
        deck, supporting, archive_notes = _expand_archives(
            deck, supporting, out_dir=Path(out_dir), run_id=run_id,
            settings=settings, workdir=workdir,
        )
    except ArchiveError as exc:
        raise PipelineError(str(exc), stage="ingest", exit_code=1) from exc
    warnings.extend(archive_notes)

    # -- ingest ----------------------------------------------------------
    try:
        index = build_index(deck, supporting, allow_ocr=allow_ocr, workdir=workdir)
    except UnreadableSource as exc:
        raise PipelineError(str(exc), stage="ingest", exit_code=1) from exc

    if index.total_pages == 0:
        raise PipelineError(
            f"{deck.name} produced no extractable text. If it is a scanned deck, "
            f"install the OCR extras and re-run without --no-ocr.",
            stage="ingest", exit_code=1,
        )
    for doc in index.documents:
        for note in doc.extraction_notes:
            if "UNREADABLE" in note or "could not be OCR" in note:
                warnings.append(f"{doc.filename}: {note}")

    _dump(workdir, "01_inventory.json", json.dumps(index.inventory(), indent=2))

    # -- compute ---------------------------------------------------------
    bundle = compute_all(index)
    _dump(workdir, "02_computed.json", json.dumps(bundle.to_dict(), indent=2))

    # -- prompt ----------------------------------------------------------
    passes = build_passes(index, bundle, meta, char_budget=settings.content_char_budget)
    _dump(workdir, "03_system_prompt.md", load_system_prompt())
    for p in passes:
        _dump(workdir, f"04_prompt_pass{p.index}.txt", p.text)

    # -- model -----------------------------------------------------------
    try:
        call = call_model(passes, settings=settings, model=model)
    except ModelCallError as exc:
        raise PipelineError(str(exc), stage="model", exit_code=3) from exc
    _dump(workdir, "05_raw_model.json", dump_raw(call.raw_json))

    # -- validate + rank -------------------------------------------------
    result = validate(call.response, index, bundle, strict=strict)
    ranked = rank_findings(result.findings)
    _dump(workdir, "06_validator.json", json.dumps(result.report.to_dict(), indent=2))

    if result.dropped:
        warnings.append(
            f"{len(result.dropped)} finding(s) dropped by the citation gate; "
            f"see dropped_findings in the analysis JSON"
        )
    if result.report.unverified_numbers:
        warnings.append(
            f"{len(result.report.unverified_numbers)} number(s) in the model's prose "
            f"could not be traced to a computed fact or a source document"
        )
    if result.report.domains_missing:
        warnings.append(
            f"domains not assessed: {', '.join(result.report.domains_missing)}"
        )

    company = call.response.company
    if meta.company_override:
        company = company.model_copy(update={"company_name": meta.company_override})

    analysis = Analysis(
        run=RunMetadata(
            run_id=run_id,
            run_timestamp=started,
            model=model or settings.model,
            deck_file=deck.name,
            supporting_files=[p.name for p in supporting],
            document_inventory=index.inventory(),
            ocr_used=index.ocr_used,
            passes=call.passes,
            pages_by_pass=call.pages_by_pass,
            input_tokens=call.input_tokens,
            output_tokens=call.output_tokens,
            prompt_sha256=call.prompt_sha256,
            schema_retries=call.schema_retries,
            model_notes=call.notes,
        ),
        company=company,
        verdict=call.response.verdict,
        findings=ranked,
        domain_assessments=call.response.domain_assessments,
        disclosure_gaps=call.response.disclosure_gaps,
        computed_facts=[f.to_dict() for f in bundle.facts],
        contradictions=[c.to_dict() for c in bundle.contradictions],
        dropped_findings=result.dropped,
        validator_report=result.report.to_dict(),
        data_coverage_pct=data_coverage_pct(call.response),
    )

    # -- lead ------------------------------------------------------------
    analysis.lead = build_lead(analysis, meta, index=index)

    # -- render ----------------------------------------------------------
    out_dir = Path(out_dir)
    stem = slugify(company.company_name)
    pdf_path = out_dir / f"{stem}_onepager.pdf"

    render = render_onepager(
        analysis, pdf_path, brand=get_brand(), max_flags=max_flags
    )
    analysis.omitted_from_pdf = render.omitted
    if not render.fitted:
        warnings.append(
            "content exceeded one page even after the full overflow ladder; "
            "the most reduced layout was drawn"
        )

    # -- write -----------------------------------------------------------
    analysis_path = write_analysis_json(analysis, out_dir / f"{stem}_analysis.json")
    lead_json_path = write_lead_json(analysis.lead, out_dir / f"{stem}_lead.json")
    lead_csv_path = write_lead_csv(analysis.lead, out_dir / f"{stem}_lead.csv")

    outputs = RunOutputs(
        analysis=analysis,
        onepager_pdf=render.path,
        analysis_json=analysis_path,
        lead_json=lead_json_path,
        lead_csv=lead_csv_path,
        strict_ok=result.report.strict_ok,
        warnings=warnings,
    )

    # -- notify ----------------------------------------------------------
    # Last, and never fatal: the artifacts above are the deliverable, and a
    # mail problem must not cost the operator a completed review.
    if notify:
        email = send_report(analysis, outputs.files, warnings, settings=settings)
        outputs.email = email
        if email.error:
            warnings.append(f"result email not sent: {email.error}")
        elif email.skipped_reason:
            log.info("email skipped: %s", email.skipped_reason)
        else:
            log.info("result email sent to %s", ", ".join(email.recipients))
        _dump(workdir, "07_email.json", json.dumps(email.to_dict(), indent=2))

    return outputs
