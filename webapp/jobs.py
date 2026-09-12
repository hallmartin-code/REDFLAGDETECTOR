"""In-process job store for review runs.

A review takes minutes, largely waiting on the model, so it cannot be done
inside the request that starts it: browsers and proxies both give up first.
Runs execute on a small thread pool and the browser polls for status.

This store is deliberately in-memory and per-process. Railway containers have
ephemeral disk and can restart at any time, so a job that survives a restart
would be a lie. Anything the user needs to keep, they download.
"""

from __future__ import annotations

import logging
import shutil
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

log = logging.getLogger(__name__)

JobStatus = Literal["queued", "running", "done", "failed"]

# A finished job's files are kept only long enough to be downloaded.
JOB_TTL_SECONDS = 60 * 60 * 6
MAX_CONCURRENT_RUNS = 2


@dataclass
class Job:
    id: str
    status: JobStatus = "queued"
    stage: str = "queued"
    created_at: float = field(default_factory=time.time)
    finished_at: float | None = None
    company_name: str | None = None
    workdir: Path | None = None
    files: dict[str, Path] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    summary: dict = field(default_factory=dict)
    error: str | None = None
    error_stage: str | None = None

    @property
    def elapsed(self) -> float:
        return (self.finished_at or time.time()) - self.created_at

    @property
    def expired(self) -> bool:
        return time.time() - self.created_at > JOB_TTL_SECONDS

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "status": self.status,
            "stage": self.stage,
            "elapsed_seconds": round(self.elapsed, 1),
            "company_name": self.company_name,
            "files": sorted(self.files),
            "warnings": self.warnings,
            "summary": self.summary,
            "error": self.error,
            "error_stage": self.error_stage,
        }


class JobStore:
    def __init__(self, base_dir: Path, max_workers: int = MAX_CONCURRENT_RUNS) -> None:
        self.base_dir = Path(base_dir)
        self.base_dir.mkdir(parents=True, exist_ok=True)
        self._jobs: dict[str, Job] = {}
        self._lock = threading.Lock()
        self._pool = ThreadPoolExecutor(
            max_workers=max_workers, thread_name_prefix="ic-review"
        )

    def create(self) -> Job:
        job_id = uuid.uuid4().hex[:16]
        workdir = self.base_dir / job_id
        workdir.mkdir(parents=True, exist_ok=True)
        job = Job(id=job_id, workdir=workdir)
        with self._lock:
            self._jobs[job_id] = job
        self.sweep()
        return job

    def get(self, job_id: str) -> Job | None:
        with self._lock:
            job = self._jobs.get(job_id)
        if job and job.expired:
            self.discard(job_id)
            return None
        return job

    def submit(self, job: Job, fn, *args, **kwargs) -> None:
        def runner() -> None:
            job.status = "running"
            job.stage = "ingesting"
            try:
                fn(job, *args, **kwargs)
                job.status = "done"
                job.stage = "complete"
            except Exception as exc:  # a failed run must not kill the worker
                log.exception("job %s failed", job.id)
                job.status = "failed"
                job.error = str(exc)
                job.error_stage = getattr(exc, "stage", job.stage)
            finally:
                job.finished_at = time.time()

        self._pool.submit(runner)

    def discard(self, job_id: str) -> None:
        with self._lock:
            job = self._jobs.pop(job_id, None)
        if job and job.workdir and job.workdir.exists():
            shutil.rmtree(job.workdir, ignore_errors=True)

    def sweep(self) -> int:
        """Remove expired jobs and their files. Returns how many went."""
        with self._lock:
            stale = [jid for jid, j in self._jobs.items() if j.expired]
        for jid in stale:
            self.discard(jid)
        # Also clear orphaned directories left by a previous process.
        cutoff = time.time() - JOB_TTL_SECONDS
        for path in self.base_dir.iterdir():
            try:
                if path.is_dir() and path.stat().st_mtime < cutoff:
                    with self._lock:
                        known = path.name in self._jobs
                    if not known:
                        shutil.rmtree(path, ignore_errors=True)
            except OSError:
                continue
        return len(stale)

    @property
    def active(self) -> int:
        with self._lock:
            return sum(1 for j in self._jobs.values() if j.status in ("queued", "running"))


def utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()
