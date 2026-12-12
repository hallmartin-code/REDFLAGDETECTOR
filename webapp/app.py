"""FastAPI front end for the IC screening pipeline.

The web app is a thin shell around `ic_onepager.pipeline.run_review`: identical
inputs produce identical artifacts whether the run is started here or from the
CLI. Nothing about the analysis lives in this module.

The app is deliberately open: there is no sign-in, and anyone who can reach
the URL can start a review. That is the owner's decision, taken knowing the
endpoint spends API budget and mails results to the configured inbox. The only
limits are structural - upload size, file count, and two concurrent runs.

A run takes minutes, so it happens on a worker thread and the browser polls.
"""

from __future__ import annotations

import logging
import os
import re
from pathlib import Path

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from ic_onepager.analyze.prompt import OperatorMetadata
from ic_onepager.config import get_settings
from ic_onepager.ingest.router import ARCHIVE_EXTS, DECK_EXTS, SUPPORTED_EXTS
from ic_onepager.lead.build import parse_submitter
from ic_onepager.pipeline import PipelineError, run_review

from .jobs import Job, JobStore

log = logging.getLogger(__name__)

BASE_DIR = Path(__file__).resolve().parent
TEMPLATES = Jinja2Templates(directory=str(BASE_DIR / "templates"))

MAX_UPLOAD_BYTES = int(os.environ.get("IC_MAX_UPLOAD_MB", "25")) * 1024 * 1024
MAX_FILES = int(os.environ.get("IC_MAX_FILES", "6"))
WORK_ROOT = Path(os.environ.get("IC_WORK_DIR", "/tmp/ic-onepager-runs"))

# The deck box takes presentations only: a spreadsheet reviewed as the deck
# makes a poor memo. Everything else belongs in the supporting box.
DECK_UPLOAD_EXTS = DECK_EXTS | ARCHIVE_EXTS

STATIC_DIR = BASE_DIR / "static"

store = JobStore(WORK_ROOT)
app = FastAPI(title="IC Screening One-Pager", docs_url=None, redoc_url=None)

# Brand mark and every icon derived from it.
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/favicon.ico", include_in_schema=False)
def favicon() -> FileResponse:
    """Browsers request /favicon.ico at the root whatever the markup says."""
    return FileResponse(
        STATIC_DIR / "favicon.ico",
        media_type="image/x-icon",
        headers={"Cache-Control": "public, max-age=604800"},
    )

_UNSAFE = re.compile(r"[^A-Za-z0-9._-]+")


def safe_name(name: str) -> str:
    cleaned = _UNSAFE.sub("_", Path(name or "file").name).strip("_")
    return cleaned or "file"


def unique_path(path: Path) -> Path:
    """Two uploads may share a name; the second must not overwrite the first."""
    candidate, n = path, 2
    while candidate.exists():
        candidate = path.with_name(f"{path.stem}_{n}{path.suffix}")
        n += 1
    return candidate


async def save_upload(upload: UploadFile, dest_dir: Path, allowed: set[str]) -> Path:
    ext = Path(upload.filename or "").suffix.lower()
    if ext not in allowed:
        hint = (
            ". Add it as a supporting document instead."
            if ext in SUPPORTED_EXTS else ""
        )
        raise HTTPException(
            status_code=400,
            detail=(
                f"{upload.filename!r} has unsupported type {ext or '(none)'}. "
                f"Supported: {', '.join(sorted(allowed))}{hint}"
            ),
        )
    dest = unique_path(dest_dir / safe_name(upload.filename or f"upload{ext}"))
    size = 0
    with dest.open("wb") as fh:
        while chunk := await upload.read(1024 * 1024):
            size += len(chunk)
            if size > MAX_UPLOAD_BYTES:
                fh.close()
                dest.unlink(missing_ok=True)
                raise HTTPException(
                    status_code=413,
                    detail=(
                        f"{upload.filename!r} exceeds the "
                        f"{MAX_UPLOAD_BYTES // (1024 * 1024)}MB per-file limit"
                    ),
                )
            fh.write(chunk)
    return dest


# --------------------------------------------------------------------------
# health and auth
# --------------------------------------------------------------------------
@app.get("/healthz", include_in_schema=False)
def healthz() -> JSONResponse:
    settings = get_settings()
    return JSONResponse({
        "ok": True,
        "model": settings.model,
        "api_key_configured": bool(settings.anthropic_api_key),
        "email_configured": settings.email_configured and settings.email_enabled,
        "active_jobs": store.active,
    })


# --------------------------------------------------------------------------
# review
# --------------------------------------------------------------------------
@app.get("/", response_class=HTMLResponse, include_in_schema=False)
def index(request: Request) -> HTMLResponse:
    settings = get_settings()
    return TEMPLATES.TemplateResponse(
        request, "index.html",
        {
            "model": settings.model,
            "api_key_configured": bool(settings.anthropic_api_key),
            "max_mb": MAX_UPLOAD_BYTES // (1024 * 1024),
            "max_bytes": MAX_UPLOAD_BYTES,
            "max_files": MAX_FILES,
            # The accepted types and the notified address are read from the
            # server rather than written into the page, so the interface cannot
            # promise something the pipeline does not do.
            "deck_exts": sorted(DECK_UPLOAD_EXTS),
            "supporting_exts": sorted(SUPPORTED_EXTS),
            # Nothing caps the request as a whole, so the most a run can carry
            # is every slot filled to the per-file limit.
            "max_total_mb": MAX_FILES * MAX_UPLOAD_BYTES // (1024 * 1024),
            "owners": settings.owner_names,
            "email_configured": settings.email_configured and settings.email_enabled,
            "email_to": ", ".join(settings.email_recipients),
        },
    )


def _execute(
    job: Job,
    deck_path: Path,
    supporting: list[Path],
    meta: OperatorMetadata,
    out_dir: Path,
    max_flags: int,
    strict: bool,
) -> None:
    job.stage = "analysing"
    try:
        outputs = run_review(
            deck_path,
            supporting,
            out_dir=out_dir,
            meta=meta,
            max_flags=max_flags,
            strict=strict,
        )
    except PipelineError as exc:
        exc.stage = exc.stage  # surfaced by the job runner
        raise

    analysis = outputs.analysis
    job.company_name = analysis.company.company_name
    job.warnings = list(outputs.warnings)
    job.files = {
        "onepager.pdf": outputs.onepager_pdf,
        "analysis.json": outputs.analysis_json,
        "lead.json": outputs.lead_json,
        "lead.csv": outputs.lead_csv,
    }
    job.summary = {
        "recommendation": analysis.verdict.recommendation,
        "one_line": analysis.verdict.one_line,
        "confidence": analysis.verdict.confidence,
        "coverage": analysis.data_coverage_pct,
        "findings": len(analysis.findings),
        "dropped": len(analysis.dropped_findings),
        "gaps": len(analysis.disclosure_gaps),
        "urgency": analysis.lead.urgency if analysis.lead else None,
        "consent": analysis.lead.consent_status if analysis.lead else None,
        "next_action": analysis.lead.next_action if analysis.lead else None,
        "strict_ok": outputs.strict_ok,
        "email": outputs.email.to_dict() if outputs.email else None,
        "top_findings": [
            {"priority": f.priority, "severity": f.severity, "title": f.title}
            for f in analysis.findings[:8]
        ],
    }


@app.post("/review", include_in_schema=False)
async def start_review(
    deck: UploadFile = File(...),
    supporting: list[UploadFile] = File(default=[]),
    submitter: str = Form(""),
    source_channel: str = Form(""),
    owner: str = Form(""),
    company: str = Form(""),
    max_flags: int = Form(8),
    strict: bool = Form(False),
) -> JSONResponse:
    settings = get_settings()
    if not settings.anthropic_api_key:
        raise HTTPException(
            503,
            "ANTHROPIC_API_KEY is not set on the server. Add it to the Railway "
            "service variables and redeploy.",
        )

    extras = [f for f in supporting if f and f.filename]
    if 1 + len(extras) > MAX_FILES:
        raise HTTPException(400, f"at most {MAX_FILES} files per run")

    job = store.create()
    uploads = job.workdir / "input"
    uploads.mkdir(parents=True, exist_ok=True)

    try:
        deck_path = await save_upload(deck, uploads, DECK_UPLOAD_EXTS)
        supporting_paths = [
            await save_upload(f, uploads, SUPPORTED_EXTS) for f in extras
        ]
    except HTTPException:
        store.discard(job.id)
        raise

    name, email = parse_submitter(submitter or None)
    meta = OperatorMetadata(
        submitter_name=name,
        submitter_email=email,
        source_channel=source_channel or None,
        # The consent field was removed from the form at the owner's request, so
        # the web path supplies none and it stays at its closed default. The
        # pipeline still refuses to infer consent from the upload itself; the
        # remaining ways to record it are the CLI's --consent flag and a
        # machine-readable declaration inside the materials.
        consent_status="not_obtained",
        consent_source=None,
        owner=owner or None,
        company_override=company or None,
        max_flags=max_flags,
    )

    store.submit(
        job, _execute, deck_path, supporting_paths, meta,
        job.workdir / "output", max(1, min(max_flags, 20)), strict,
    )
    return JSONResponse({"job_id": job.id, "poll": f"/jobs/{job.id}.json"}, status_code=202)


@app.get("/jobs/{job_id}.json", include_in_schema=False)
def job_json(job_id: str) -> JSONResponse:
    job = store.get(job_id)
    if job is None:
        raise HTTPException(404, "unknown or expired job")
    return JSONResponse(job.to_dict())


@app.get("/jobs/{job_id}", response_class=HTMLResponse, include_in_schema=False)
def job_page(request: Request, job_id: str) -> HTMLResponse:
    job = store.get(job_id)
    if job is None:
        raise HTTPException(404, "unknown or expired job")
    return TEMPLATES.TemplateResponse(request, "job.html", {"job": job})


@app.get("/jobs/{job_id}/files/{name}", include_in_schema=False)
def download(job_id: str, name: str) -> FileResponse:
    job = store.get(job_id)
    if job is None:
        raise HTTPException(404, "unknown or expired job")
    path = job.files.get(name)
    if path is None or not Path(path).exists():
        raise HTTPException(404, "no such file for this job")

    media = {
        ".pdf": "application/pdf",
        ".json": "application/json",
        ".csv": "text/csv",
    }.get(Path(path).suffix.lower(), "application/octet-stream")
    return FileResponse(path, media_type=media, filename=Path(path).name)
