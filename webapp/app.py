"""FastAPI front end for the IC screening pipeline.

The web app is a thin shell around `ic_onepager.pipeline.run_review`: identical
inputs produce identical artifacts whether the run is started here or from the
CLI. Nothing about the analysis lives in this module.

Two properties matter operationally:
  * Uploaded material is confidential. The app refuses to serve anything until
    IC_APP_TOKEN is set, so a forgotten deployment is closed rather than open.
  * A run takes minutes, so it happens on a worker thread and the browser polls.
"""

from __future__ import annotations

import hmac
import logging
import os
import re
import secrets
from pathlib import Path

from fastapi import (
    Cookie,
    Depends,
    FastAPI,
    File,
    Form,
    HTTPException,
    Request,
    UploadFile,
    status,
)
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from ic_onepager.analyze.prompt import OperatorMetadata
from ic_onepager.config import get_settings
from ic_onepager.ingest.router import SUPPORTED_EXTS
from ic_onepager.lead.build import VALID_CONSENT, parse_submitter
from ic_onepager.pipeline import PipelineError, run_review

from .jobs import Job, JobStore

log = logging.getLogger(__name__)

BASE_DIR = Path(__file__).resolve().parent
TEMPLATES = Jinja2Templates(directory=str(BASE_DIR / "templates"))

MAX_UPLOAD_BYTES = int(os.environ.get("IC_MAX_UPLOAD_MB", "25")) * 1024 * 1024
MAX_FILES = int(os.environ.get("IC_MAX_FILES", "6"))
WORK_ROOT = Path(os.environ.get("IC_WORK_DIR", "/tmp/ic-onepager-runs"))
COOKIE_NAME = "ic_session"

STATIC_DIR = BASE_DIR / "static"

store = JobStore(WORK_ROOT)
app = FastAPI(title="IC Screening One-Pager", docs_url=None, redoc_url=None)

# Public assets: the brand mark and every icon derived from it. Served without
# authentication - they carry no deal material, and a login page with a missing
# favicon looks broken.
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


def app_token() -> str | None:
    token = os.environ.get("IC_APP_TOKEN", "").strip()
    return token or None


def _session_value(token: str) -> str:
    """Cookie value derived from the token, so the token itself is not stored."""
    import hashlib

    return hashlib.sha256(f"ic-session:{token}".encode()).hexdigest()


def require_auth(ic_session: str | None = Cookie(default=None)) -> None:
    token = app_token()
    if token is None:
        # Refusing to run unprotected is deliberate: the alternative is a public
        # endpoint that accepts confidential decks.
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=(
                "IC_APP_TOKEN is not set. Set it in the Railway service variables "
                "to enable the app; it will not serve uploads unprotected."
            ),
        )
    if not ic_session or not hmac.compare_digest(ic_session, _session_value(token)):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="not signed in")


def safe_name(name: str) -> str:
    cleaned = _UNSAFE.sub("_", Path(name or "file").name).strip("_")
    return cleaned or "file"


async def save_upload(upload: UploadFile, dest_dir: Path) -> Path:
    ext = Path(upload.filename or "").suffix.lower()
    if ext not in SUPPORTED_EXTS:
        raise HTTPException(
            status_code=400,
            detail=(
                f"{upload.filename!r} has unsupported type {ext or '(none)'}. "
                f"Supported: {', '.join(sorted(SUPPORTED_EXTS))}"
            ),
        )
    dest = dest_dir / safe_name(upload.filename or f"upload{ext}")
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
        "app_token_configured": app_token() is not None,
        "active_jobs": store.active,
    })


@app.get("/login", response_class=HTMLResponse, include_in_schema=False)
def login_form(request: Request, error: str | None = None) -> HTMLResponse:
    return TEMPLATES.TemplateResponse(
        request, "login.html",
        {"error": error, "configured": app_token() is not None},
    )


@app.post("/login", include_in_schema=False)
def login(token: str = Form(...)) -> RedirectResponse:
    expected = app_token()
    if expected is None:
        raise HTTPException(503, "IC_APP_TOKEN is not set on the server")
    if not secrets.compare_digest(token.strip(), expected):
        return RedirectResponse("/login?error=1", status_code=303)

    response = RedirectResponse("/", status_code=303)
    response.set_cookie(
        COOKIE_NAME,
        _session_value(expected),
        httponly=True,
        samesite="lax",
        secure=os.environ.get("IC_COOKIE_SECURE", "1") == "1",
        max_age=60 * 60 * 12,
    )
    return response


@app.post("/logout", include_in_schema=False)
def logout() -> RedirectResponse:
    response = RedirectResponse("/login", status_code=303)
    response.delete_cookie(COOKIE_NAME)
    return response


# --------------------------------------------------------------------------
# review
# --------------------------------------------------------------------------
@app.get("/", response_class=HTMLResponse, include_in_schema=False)
def index(request: Request, ic_session: str | None = Cookie(default=None)) -> HTMLResponse:
    token = app_token()
    if token is None or not ic_session or not hmac.compare_digest(
        ic_session, _session_value(token)
    ):
        return RedirectResponse("/login", status_code=303)

    settings = get_settings()
    accepted = sorted(SUPPORTED_EXTS)
    return TEMPLATES.TemplateResponse(
        request, "index.html",
        {
            "consent_options": VALID_CONSENT,
            "model": settings.model,
            "api_key_configured": bool(settings.anthropic_api_key),
            "max_mb": MAX_UPLOAD_BYTES // (1024 * 1024),
            "max_bytes": MAX_UPLOAD_BYTES,
            "max_files": MAX_FILES,
            # The accepted types and the notified address are read from the
            # server rather than written into the page, so the interface cannot
            # promise something the pipeline does not do.
            "accept_list": accepted,
            "accept_attr": ",".join(accepted),
            "accept_pretty": " &middot; ".join(f"<b>{e}</b>" for e in accepted),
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


@app.post("/review", include_in_schema=False, dependencies=[Depends(require_auth)])
async def start_review(
    deck: UploadFile = File(...),
    supporting: list[UploadFile] = File(default=[]),
    submitter: str = Form(""),
    source_channel: str = Form(""),
    consent: str = Form("not_obtained"),
    consent_source: str = Form(""),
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
        deck_path = await save_upload(deck, uploads)
        supporting_paths = [await save_upload(f, uploads) for f in extras]
    except HTTPException:
        store.discard(job.id)
        raise

    name, email = parse_submitter(submitter or None)
    meta = OperatorMetadata(
        submitter_name=name,
        submitter_email=email,
        source_channel=source_channel or None,
        # Consent is taken only from this explicit field and defaults closed.
        consent_status=consent if consent in VALID_CONSENT else "not_obtained",
        consent_source=consent_source or None,
        owner=owner or None,
        company_override=company or None,
        max_flags=max_flags,
    )

    store.submit(
        job, _execute, deck_path, supporting_paths, meta,
        job.workdir / "output", max(1, min(max_flags, 20)), strict,
    )
    return JSONResponse({"job_id": job.id, "poll": f"/jobs/{job.id}.json"}, status_code=202)


@app.get("/jobs/{job_id}.json", include_in_schema=False,
         dependencies=[Depends(require_auth)])
def job_json(job_id: str) -> JSONResponse:
    job = store.get(job_id)
    if job is None:
        raise HTTPException(404, "unknown or expired job")
    return JSONResponse(job.to_dict())


@app.get("/jobs/{job_id}", response_class=HTMLResponse, include_in_schema=False,
         dependencies=[Depends(require_auth)])
def job_page(request: Request, job_id: str) -> HTMLResponse:
    job = store.get(job_id)
    if job is None:
        raise HTTPException(404, "unknown or expired job")
    return TEMPLATES.TemplateResponse(request, "job.html", {"job": job})


@app.get("/jobs/{job_id}/files/{name}", include_in_schema=False,
         dependencies=[Depends(require_auth)])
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
