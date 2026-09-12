"""Emit the lead record as JSON and CSV, and the analysis as JSON."""

from __future__ import annotations

import csv
import json
import re
from pathlib import Path

from ..models import Analysis, LeadRecord

# Column order is fixed so a CSV appended across runs stays aligned.
CSV_COLUMNS = [
    "lead_id", "run_date", "user_name", "user_email", "user_org", "source_channel",
    "company_name", "company_website", "sector", "stage", "location", "founders",
    "raise_target", "instrument", "pre_money_valuation", "amount_committed",
    "use_of_funds", "major_flags", "flag_count_by_severity", "urgency",
    "urgency_rationale", "consent_status", "consent_source", "next_action", "owner",
]

_SLUG_STRIP = re.compile(r"[^a-z0-9]+")


def slugify(name: str) -> str:
    """A filesystem-safe stem for the output files."""
    slug = _SLUG_STRIP.sub("_", (name or "company").strip().lower()).strip("_")
    return slug or "company"


def _flatten(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, list):
        return "; ".join(str(v) for v in value)
    if isinstance(value, dict):
        return "; ".join(f"{k}={v}" for k, v in sorted(value.items()))
    return str(value)


def write_lead_json(lead: LeadRecord, path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(lead.model_dump(mode="json"), indent=2, sort_keys=False),
        encoding="utf-8",
    )
    return path


def write_lead_csv(lead: LeadRecord, path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = lead.model_dump(mode="json")
    row = {col: _flatten(data.get(col)) for col in CSV_COLUMNS}
    # newline="" per the csv module contract; utf-8-sig so Excel reads it cleanly.
    with path.open("w", newline="", encoding="utf-8-sig") as fh:
        writer = csv.DictWriter(fh, fieldnames=CSV_COLUMNS)
        writer.writeheader()
        writer.writerow(row)
    return path


def write_analysis_json(analysis: Analysis, path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(analysis.model_dump(mode="json"), indent=2, sort_keys=False),
        encoding="utf-8",
    )
    return path
