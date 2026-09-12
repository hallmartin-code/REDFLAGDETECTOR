"""Typer entrypoint.

Exit codes: 0 success - 1 bad input or unreadable source - 2 validation failure
under --strict - 3 API/model failure.
"""

from __future__ import annotations

import logging
from pathlib import Path

import typer
from rich.console import Console
from rich.table import Table

from .config import get_settings
from .ingest.router import UnreadableSource, build_index

app = typer.Typer(
    name="ic-onepager",
    help="Skeptical IC screening memo from a pitch deck and supporting documents.",
    add_completion=False,
    no_args_is_help=True,
)
console = Console()
err = Console(stderr=True)

EXIT_OK = 0
EXIT_BAD_INPUT = 1
EXIT_VALIDATION = 2
EXIT_API = 3


def _setup_logging(debug: bool) -> None:
    logging.basicConfig(
        level=logging.DEBUG if debug else logging.WARNING,
        format="%(levelname)s %(name)s: %(message)s",
    )


@app.command("inspect")
def inspect_cmd(
    file: Path = typer.Argument(..., help="Deck or supporting document to inspect."),
    supporting: list[Path] = typer.Argument(None, help="Additional documents."),
    facts: bool = typer.Option(False, "--facts", help="Also print the COMPUTED FACTS block."),
    no_ocr: bool = typer.Option(False, "--no-ocr", help="Never OCR low-text pages."),
    show_text: bool = typer.Option(False, "--show-text", help="Dump extracted text per page."),
    debug: bool = typer.Option(False, "--debug"),
) -> None:
    """Extraction debugging: per-page character counts, tables, and OCR flags."""
    _setup_logging(debug)
    try:
        index = build_index(file, list(supporting or []), allow_ocr=not no_ocr)
    except UnreadableSource as exc:
        err.print(f"[red]Cannot read source:[/red] {exc}")
        raise typer.Exit(EXIT_BAD_INPUT)

    for doc in index.documents:
        header = f"[bold]{doc.filename}[/bold]  ({doc.kind}, {doc.page_count} pages)"
        if doc.converted_from:
            header += f"  [dim]converted from {Path(doc.converted_from).name}[/dim]"
        console.print()
        console.print(header)

        table = Table(show_header=True, header_style="bold", box=None, pad_edge=False)
        table.add_column("locator", style="cyan", no_wrap=True)
        table.add_column("chars", justify="right")
        table.add_column("tables", justify="right")
        table.add_column("notes", justify="right")
        table.add_column("ocr", justify="center")
        table.add_column("first line", overflow="ellipsis", max_width=54)

        for page in doc.pages:
            first = (page.raw_text.strip().splitlines() or [""])[0]
            low = page.char_count < 40
            table.add_row(
                page.locator,
                f"[yellow]{page.char_count}[/yellow]" if low else str(page.char_count),
                str(len(page.tables)) if page.tables else "-",
                str(len(page.notes)) if page.notes else "-",
                "[magenta]yes[/magenta]" if page.ocr_used else "-",
                first,
            )
        console.print(table)

        if doc.extraction_notes:
            for note in doc.extraction_notes:
                console.print(f"  [yellow]note[/yellow] {note}")

        if show_text:
            for page in doc.pages:
                console.print(f"\n[dim]--- {doc.filename} {page.locator} ---[/dim]")
                console.print(page.raw_text or "[dim](no text)[/dim]")

    console.print(
        f"\n[bold]Total:[/bold] {len(index.documents)} document(s), "
        f"{index.total_pages} page(s), OCR used: {index.ocr_used}"
    )

    if facts:
        from .analyze.prompt import render_computed_facts
        from .compute.pipeline import compute_all

        bundle = compute_all(index)
        console.print()
        console.print(render_computed_facts(bundle))


@app.command("schema")
def schema_cmd() -> None:
    """Print the JSON schema the model must conform to."""
    import json

    from .models import ModelResponse

    console.print_json(json.dumps(ModelResponse.model_json_schema()))


@app.command("review")
def review_cmd(
    deck: Path = typer.Argument(
        ...,
        help="Pitch deck (.pdf, .pptx, .ppt) or a .zip containing it.",
    ),
    supporting: list[Path] = typer.Argument(
        None, help="Supporting documents, or archives of them."
    ),
    out: Path = typer.Option(Path("./output"), "--out", help="Output directory."),
    company: str = typer.Option(None, "--company", help="Override detected company name."),
    submitter: str = typer.Option(None, "--submitter", help='"Name <email>".'),
    source_channel: str = typer.Option(None, "--source-channel"),
    consent: str = typer.Option("not_obtained", "--consent"),
    consent_source: str = typer.Option(None, "--consent-source"),
    owner: str = typer.Option(None, "--owner"),
    model: str = typer.Option(None, "--model"),
    max_flags: int = typer.Option(8, "--max-flags"),
    strict: bool = typer.Option(False, "--strict"),
    no_ocr: bool = typer.Option(False, "--no-ocr"),
    no_email: bool = typer.Option(
        False, "--no-email", help="Do not send the result email for this run."
    ),
    debug: bool = typer.Option(False, "--debug"),
    workdir: Path = typer.Option(None, "--workdir"),
) -> None:
    """Run the full review and emit the one-pager, analysis, and lead record."""
    _setup_logging(debug)

    from .analyze.prompt import OperatorMetadata
    from .lead.build import parse_submitter
    from .pipeline import PipelineError, run_review

    if debug and workdir is None:
        workdir = out / "_debug"

    name, email = parse_submitter(submitter)
    meta = OperatorMetadata(
        submitter_name=name,
        submitter_email=email,
        source_channel=source_channel,
        consent_status=consent,
        consent_source=consent_source,
        owner=owner,
        company_override=company,
        max_flags=max_flags,
    )

    try:
        outputs = run_review(
            deck,
            list(supporting or []),
            out_dir=out,
            meta=meta,
            model=model,
            max_flags=max_flags,
            strict=strict,
            allow_ocr=not no_ocr,
            workdir=workdir,
            company_override=company,
            notify=not no_email,
        )
    except PipelineError as exc:
        err.print(f"[red]Failed at the {exc.stage} stage:[/red] {exc}")
        raise typer.Exit(exc.exit_code)

    analysis = outputs.analysis
    console.print()
    console.print(
        f"[bold]{analysis.company.company_name}[/bold]  "
        f"[cyan]{analysis.verdict.recommendation}[/cyan]  "
        f"(confidence {analysis.verdict.confidence}, "
        f"coverage {analysis.data_coverage_pct}%)"
    )
    console.print(f"  {analysis.verdict.one_line}")

    table = Table(show_header=True, header_style="bold", box=None, pad_edge=False)
    table.add_column("pri", justify="right")
    table.add_column("severity")
    table.add_column("domain", no_wrap=True)
    table.add_column("finding", overflow="ellipsis", max_width=60)
    for f in analysis.findings[:max_flags]:
        table.add_row(str(f.priority), f.severity, f.domain.value, f.title)
    if analysis.findings:
        console.print()
        console.print(table)

    if outputs.warnings:
        console.print()
        for w in outputs.warnings:
            console.print(f"  [yellow]warning[/yellow] {w}")

    console.print()
    for path in outputs.files:
        console.print(f"  [green]wrote[/green] {path}")

    # `email` above is the submitter address; this is the send result.
    email_result = outputs.email
    if email_result is not None:
        if email_result.sent:
            console.print(
                f"  [green]emailed[/green] {', '.join(email_result.recipients)}"
                + (f" (id {email_result.message_id})" if email_result.message_id else "")
            )
        elif email_result.error:
            err.print(f"  [red]email failed[/red] {email_result.error}")
        elif email_result.skipped_reason:
            console.print(f"  [dim]email skipped: {email_result.skipped_reason}[/dim]")

    if analysis.lead:
        console.print(
            f"\n  lead {analysis.lead.lead_id} · urgency "
            f"[bold]{analysis.lead.urgency}[/bold] · consent "
            f"{analysis.lead.consent_status}"
        )
        console.print(f"  next action: {analysis.lead.next_action}")

    if strict and not outputs.strict_ok:
        err.print(
            "\n[red]--strict:[/red] the validator reported unresolved issues "
            "(see validator_report in the analysis JSON)"
        )
        raise typer.Exit(EXIT_VALIDATION)
    raise typer.Exit(EXIT_OK)


def main() -> None:  # pragma: no cover
    app()


if __name__ == "__main__":  # pragma: no cover
    main()
