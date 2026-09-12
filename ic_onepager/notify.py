"""Email the result of a run via Resend.

Two rules shape this module:

  * A notification failure must never fail a review. The artifacts are the
    deliverable; the email is how someone hears about them. Every failure is
    caught, recorded on the run, and surfaced as a warning.
  * The email carries founder-supplied confidential material, so it goes only
    to the configured internal recipients and it states the consent position
    prominently - a reader must not have to open the attachments to learn that
    a lead is on hold.
"""

from __future__ import annotations

import base64
import logging
from dataclasses import dataclass, field
from pathlib import Path

import httpx

from .config import Settings, get_settings
from .models import Analysis

log = logging.getLogger(__name__)

RESEND_ENDPOINT = "https://api.resend.com/emails"

SEVERITY_COLOUR = {
    "critical": "#7a1620",
    "high": "#a8471a",
    "medium": "#6e6012",
    "low": "#4a4a4a",
}
URGENCY_COLOUR = {
    "hold": "#7a1620",
    "immediate": "#a8471a",
    "high": "#6e6012",
    "standard": "#4a4a4a",
    "low": "#6b6b6b",
}


@dataclass
class EmailResult:
    sent: bool = False
    message_id: str | None = None
    recipients: list[str] = field(default_factory=list)
    attachments: list[str] = field(default_factory=list)
    skipped_reason: str | None = None
    error: str | None = None

    def to_dict(self) -> dict:
        return {
            "sent": self.sent,
            "message_id": self.message_id,
            "recipients": self.recipients,
            "attachments": self.attachments,
            "skipped_reason": self.skipped_reason,
            "error": self.error,
        }


def _esc(value: object) -> str:
    text = "" if value is None else str(value)
    return (
        text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        .replace('"', "&quot;")
    )


def _fact(analysis: Analysis, key: str) -> str:
    for f in analysis.computed_facts:
        if f.get("key") == key:
            return f.get("display") or "Not disclosed"
    return "Not disclosed"


def subject_for(analysis: Analysis) -> str:
    company = analysis.company.company_name or "Unknown company"
    rec = analysis.verdict.recommendation.replace("_", " ").upper()
    urgency = analysis.lead.urgency if analysis.lead else "unknown"
    return f"[IC] {company} - {rec} - urgency {urgency}"


# --------------------------------------------------------------------------
# bodies
# --------------------------------------------------------------------------
def render_text(analysis: Analysis, warnings: list[str], files: list[Path]) -> str:
    c, v = analysis.company, analysis.verdict
    lead = analysis.lead
    descriptor = " / ".join(x for x in (c.sector, c.stage, c.location) if x)

    lines = [
        f"{c.company_name}",
        descriptor or "(sector, stage and location not disclosed)",
        f"Run {analysis.run.run_timestamp} using {analysis.run.model}",
        "",
        f"VERDICT: {v.recommendation.replace('_', ' ').upper()} "
        f"(confidence {v.confidence}, domain coverage {analysis.data_coverage_pct}%)",
        v.one_line,
        "",
    ]
    if v.conditions:
        lines.append("Conditions: " + "; ".join(v.conditions))
        lines.append("")

    if lead:
        lines += [
            f"LEAD: urgency {lead.urgency} - consent {lead.consent_status}",
            f"Next action: {lead.next_action}",
            f"Rationale: {lead.urgency_rationale}",
            "",
        ]

    lines += [
        "METRICS",
        f"  Raise        {_fact(analysis, 'raise_target')}",
        f"  Pre-money    {_fact(analysis, 'pre_money')}",
        f"  ARR/revenue  {_fact(analysis, 'current_revenue')}",
        f"  Growth       {_fact(analysis, 'revenue_growth_pct')}",
        f"  Runway       {_fact(analysis, 'runway_months')}",
        f"  Burn         {_fact(analysis, 'burn_monthly')}",
        "",
        f"FINDINGS ({len(analysis.findings)} after the citation gate"
        + (f", {len(analysis.dropped_findings)} dropped)" if analysis.dropped_findings else ")"),
    ]
    for f in analysis.findings[:10]:
        ev = f.evidence[0] if f.evidence else None
        cite = f" [{ev.source_file} {ev.locator}]" if ev else ""
        lines.append(f"  [{f.priority:3}] {f.severity.upper():8} {f.title}{cite}")
    if len(analysis.findings) > 10:
        lines.append(f"  ... and {len(analysis.findings) - 10} more in the analysis JSON")

    blocking = [g.item for g in analysis.disclosure_gaps if g.blocks_stage]
    other = [g.item for g in analysis.disclosure_gaps if not g.blocks_stage]
    if blocking or other:
        lines += ["", "DISCLOSURE GAPS"]
        for item in blocking:
            lines.append(f"  BLOCKING  {item}")
        for item in other:
            lines.append(f"            {item}")

    asks = [f.diligence_ask for f in analysis.findings if f.diligence_ask][:3]
    if asks:
        lines += ["", "DILIGENCE ASKS"]
        lines += [f"  {i}. {a}" for i, a in enumerate(asks, start=1)]

    if warnings:
        lines += ["", "WARNINGS"]
        lines += [f"  - {w}" for w in warnings]

    if files:
        lines += ["", "ATTACHED"]
        lines += [f"  {p.name}" for p in files]

    lines += [
        "",
        "Analysis generated from founder-supplied materials. Not investment advice.",
    ]
    return "\n".join(lines)


def render_html(analysis: Analysis, warnings: list[str], files: list[Path]) -> str:
    c, v = analysis.company, analysis.verdict
    lead = analysis.lead
    descriptor = " &middot; ".join(_esc(x) for x in (c.sector, c.stage, c.location) if x)

    def row(label: str, value: str) -> str:
        return (
            f'<tr><td style="padding:4px 10px 4px 0;color:#6b6b6b;'
            f'font-size:12px;white-space:nowrap">{label}</td>'
            f'<td style="padding:4px 0;font-size:13px">{value}</td></tr>'
        )

    findings_rows = ""
    for f in analysis.findings[:10]:
        ev = f.evidence[0] if f.evidence else None
        cite = f"{_esc(ev.source_file)} {_esc(ev.locator)}" if ev else "&mdash;"
        colour = SEVERITY_COLOUR.get(f.severity, "#4a4a4a")
        findings_rows += (
            '<tr>'
            f'<td style="padding:7px 8px 7px 0;font-size:12px;color:#6b6b6b;'
            f'border-top:1px solid #e6e6e6;text-align:right">{f.priority}</td>'
            f'<td style="padding:7px 8px;border-top:1px solid #e6e6e6">'
            f'<span style="background:{colour};color:#fff;font-size:10px;'
            f'font-weight:700;padding:2px 6px;border-radius:3px;letter-spacing:.04em">'
            f'{_esc(f.severity.upper())}</span></td>'
            f'<td style="padding:7px 8px;border-top:1px solid #e6e6e6;font-size:13px">'
            f'<strong>{_esc(f.title)}</strong><br>'
            f'<span style="color:#555;font-size:12px">{_esc(f.concern)}</span>'
            + (f'<br><span style="color:#333;font-size:12px"><strong>{_esc(f.quantification)}</strong></span>'
               if f.quantification else "")
            + f'<br><span style="color:#8a8a8a;font-size:11px">{cite}</span></td>'
            '</tr>'
        )
    if len(analysis.findings) > 10:
        findings_rows += (
            f'<tr><td colspan="3" style="padding:7px 0;font-size:12px;color:#6b6b6b;'
            f'border-top:1px solid #e6e6e6">and {len(analysis.findings) - 10} more '
            f'in the analysis JSON</td></tr>'
        )
    if not analysis.findings:
        findings_rows = (
            '<tr><td colspan="3" style="padding:10px 0;font-size:13px;color:#6b6b6b">'
            'No findings survived the citation gate.</td></tr>'
        )

    gap_items = "".join(
        f'<li style="margin:3px 0">'
        + (f'<strong>{_esc(g.item)}</strong> <span style="color:#7a1620;font-size:11px">'
           f'BLOCKS STAGE</span>' if g.blocks_stage else _esc(g.item))
        + "</li>"
        for g in sorted(analysis.disclosure_gaps, key=lambda g: not g.blocks_stage)
    )

    asks = [f.diligence_ask for f in analysis.findings if f.diligence_ask][:3]
    ask_items = "".join(f'<li style="margin:3px 0">{_esc(a)}</li>' for a in asks)

    metric_cells = "".join(
        f'<td style="padding:8px 12px 8px 0;vertical-align:top">'
        f'<div style="font-size:10px;color:#6b6b6b;letter-spacing:.05em">{label}</div>'
        f'<div style="font-size:14px;font-weight:700;color:#1a1a1a">{_esc(_fact(analysis, key))}</div>'
        f'</td>'
        for label, key in (
            ("RAISE", "raise_target"), ("PRE-MONEY", "pre_money"),
            ("ARR / REV", "current_revenue"), ("GROWTH", "revenue_growth_pct"),
            ("RUNWAY", "runway_months"), ("BURN", "burn_monthly"),
        )
    )

    urgency = lead.urgency if lead else "unknown"
    urgency_colour = URGENCY_COLOUR.get(urgency, "#4a4a4a")
    consent = lead.consent_status if lead else "unknown"

    warn_block = ""
    if warnings:
        items = "".join(f'<li style="margin:3px 0">{_esc(w)}</li>' for w in warnings)
        warn_block = (
            '<h3 style="font-size:12px;letter-spacing:.06em;color:#6b6b6b;'
            'margin:24px 0 6px">WARNINGS</h3>'
            f'<ul style="margin:0;padding-left:18px;font-size:12px;color:#555">{items}</ul>'
        )

    vr = analysis.validator_report or {}
    gate_line = (
        f"{vr.get('evidence_checked', 0)} quotes checked, "
        f"{vr.get('evidence_dropped', 0)} dropped, "
        f"{len(vr.get('unverified_numbers', []))} untraceable figures"
    )

    return f"""<!doctype html>
<html><body style="margin:0;padding:0;background:#f6f6f6">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0"
       style="background:#f6f6f6;padding:20px 12px">
<tr><td align="center">
<table role="presentation" width="640" cellpadding="0" cellspacing="0"
       style="max-width:640px;width:100%;background:#ffffff;border:1px solid #e0e0e0;
              border-radius:8px;padding:24px;font-family:-apple-system,BlinkMacSystemFont,
              'Segoe UI',Roboto,Helvetica,Arial,sans-serif;color:#1a1a1a">

<tr><td style="border-bottom:1px solid #e0e0e0;padding-bottom:12px">
  <div style="font-size:11px;letter-spacing:.09em;color:#6b6b6b;font-weight:600">
    TEN CAPITAL &middot; IC SCREENING</div>
  <div style="font-size:21px;font-weight:700;margin-top:4px">{_esc(c.company_name)}</div>
  <div style="font-size:12px;color:#6b6b6b;margin-top:2px">{descriptor or
    "sector, stage and location not disclosed"}</div>
</td></tr>

<tr><td style="padding:16px 0">
  <table role="presentation" width="100%" cellpadding="0" cellspacing="0"
         style="background:#f4f4f4;border-radius:6px;padding:14px">
  <tr><td>
    <div style="font-size:13px;font-weight:700;letter-spacing:.05em;color:#1a1a1a">
      {_esc(v.recommendation.replace('_', ' ').upper())}
      <span style="color:#6b6b6b;font-weight:400">&middot; confidence {_esc(v.confidence)}
      &middot; domain coverage {analysis.data_coverage_pct}%</span>
    </div>
    <div style="font-size:14px;margin-top:6px;line-height:1.45">{_esc(v.one_line)}</div>
    {'<div style="font-size:12px;color:#555;margin-top:6px">Conditions: '
     + _esc('; '.join(v.conditions)) + '</div>' if v.conditions else ''}
  </td></tr></table>
</td></tr>

<tr><td style="padding-bottom:8px">
  <table role="presentation" width="100%" cellpadding="0" cellspacing="0">
    <tr><td style="padding:10px 12px;background:{urgency_colour};border-radius:6px;color:#fff">
      <span style="font-size:11px;letter-spacing:.06em;opacity:.85">LEAD</span>
      <span style="font-size:13px;font-weight:700;margin-left:8px">
        urgency {_esc(urgency)} &middot; consent {_esc(consent)}</span>
      <div style="font-size:12px;margin-top:5px;opacity:.95">
        {_esc(lead.next_action if lead else '')}</div>
      <div style="font-size:11px;margin-top:3px;opacity:.8">
        {_esc(lead.urgency_rationale if lead else '')}</div>
    </td></tr>
  </table>
</td></tr>

<tr><td style="padding:10px 0 4px">
  <table role="presentation" cellpadding="0" cellspacing="0" width="100%"><tr>{metric_cells}</tr></table>
</td></tr>

<tr><td>
  <h3 style="font-size:12px;letter-spacing:.06em;color:#6b6b6b;margin:20px 0 2px">
    RED FLAGS</h3>
  <table role="presentation" width="100%" cellpadding="0" cellspacing="0">{findings_rows}</table>
</td></tr>

{'<tr><td><h3 style="font-size:12px;letter-spacing:.06em;color:#6b6b6b;margin:24px 0 6px">'
 'DISCLOSURE GAPS</h3><ul style="margin:0;padding-left:18px;font-size:12px;color:#333">'
 + gap_items + '</ul></td></tr>' if gap_items else ''}

{'<tr><td><h3 style="font-size:12px;letter-spacing:.06em;color:#6b6b6b;margin:24px 0 6px">'
 'DILIGENCE ASKS</h3><ol style="margin:0;padding-left:18px;font-size:12px;color:#333">'
 + ask_items + '</ol></td></tr>' if ask_items else ''}

<tr><td>{warn_block}</td></tr>

<tr><td style="border-top:1px solid #e0e0e0;margin-top:20px;padding-top:12px">
  <table role="presentation" width="100%" cellpadding="0" cellspacing="0">
    {row("Citation gate", _esc(gate_line))}
    {row("Attached", _esc(", ".join(p.name for p in files)) or "&mdash;")}
    {row("Model", _esc(analysis.run.model))}
    {row("Sources", _esc(", ".join(
        f"{e.get('filename')} ({e.get('pages')} pp)"
        for e in analysis.run.document_inventory)))}
    {row("Lead id", _esc(lead.lead_id if lead else "&mdash;"))}
    {row("Run", _esc(analysis.run.run_timestamp))}
  </table>
  <div style="font-size:11px;color:#8a8a8a;margin-top:12px">
    Analysis generated from founder-supplied materials. Not investment advice.
    This message contains confidential material; do not forward outside the firm.
  </div>
</td></tr>

</table></td></tr></table></body></html>"""


# --------------------------------------------------------------------------
# sending
# --------------------------------------------------------------------------
class ResendNotifier:
    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()

    @property
    def configured(self) -> bool:
        return bool(self.settings.resend_api_key and self.settings.email_to)

    def _attachments(self, files: list[Path]) -> tuple[list[dict], list[str], str | None]:
        payload: list[dict] = []
        names: list[str] = []
        budget = self.settings.email_max_attachment_mb * 1024 * 1024
        total = 0
        for path in files:
            if not path or not Path(path).exists():
                continue
            data = Path(path).read_bytes()
            total += len(data)
            if total > budget:
                return payload, names, (
                    f"attachments exceeded {self.settings.email_max_attachment_mb}MB; "
                    f"{Path(path).name} and any later files were omitted"
                )
            payload.append({
                "filename": Path(path).name,
                "content": base64.b64encode(data).decode("ascii"),
            })
            names.append(Path(path).name)
        return payload, names, None

    def send_run_report(
        self,
        analysis: Analysis,
        files: list[Path],
        warnings: list[str] | None = None,
    ) -> EmailResult:
        warnings = list(warnings or [])

        if not self.settings.email_enabled:
            return EmailResult(skipped_reason="email notifications are disabled")
        if not self.settings.resend_api_key:
            return EmailResult(skipped_reason="RESEND_API_KEY is not set")
        recipients = self.settings.email_recipients
        if not recipients:
            return EmailResult(skipped_reason="IC_EMAIL_TO is not set")

        attachments, names, attach_warning = ([], [], None)
        if self.settings.email_attach_files:
            attachments, names, attach_warning = self._attachments(files)
            if attach_warning:
                warnings.append(attach_warning)

        body = {
            "from": self.settings.email_from,
            "to": recipients,
            "subject": subject_for(analysis),
            "text": render_text(analysis, warnings, [Path(f) for f in files if f]),
            "html": render_html(analysis, warnings, [Path(f) for f in files if f]),
        }
        if attachments:
            body["attachments"] = attachments
        if self.settings.email_reply_to:
            body["reply_to"] = self.settings.email_reply_to

        try:
            response = httpx.post(
                RESEND_ENDPOINT,
                json=body,
                headers={
                    "Authorization": f"Bearer {self.settings.resend_api_key}",
                    "Content-Type": "application/json",
                },
                timeout=self.settings.email_timeout_s,
            )
        except httpx.HTTPError as exc:
            return EmailResult(
                recipients=recipients, attachments=names,
                error=f"could not reach Resend: {exc}",
            )

        if response.status_code >= 400:
            return EmailResult(
                recipients=recipients, attachments=names,
                error=_explain(response),
            )

        try:
            message_id = response.json().get("id")
        except ValueError:
            message_id = None
        return EmailResult(
            sent=True, message_id=message_id,
            recipients=recipients, attachments=names,
        )


def _explain(response: httpx.Response) -> str:
    """Turn a Resend error into something the operator can act on."""
    try:
        payload = response.json()
        detail = payload.get("message") or payload.get("error") or response.text
    except ValueError:
        detail = response.text
    detail = str(detail)[:400]

    hint = ""
    lowered = detail.lower()
    if "domain is not verified" in lowered or "not verified" in lowered:
        hint = (
            " - the sending domain in IC_EMAIL_FROM must be verified in Resend "
            "(Domains -> Add Domain), or use onboarding@resend.dev for testing"
        )
    elif response.status_code in (401, 403):
        hint = " - check RESEND_API_KEY"
    elif response.status_code == 422:
        hint = " - check the from address and recipient list"
    elif response.status_code == 429:
        hint = " - Resend rate limit; the artifacts were still written"
    return f"Resend returned {response.status_code}: {detail}{hint}"


def send_report(
    analysis: Analysis,
    files: list[Path],
    warnings: list[str] | None = None,
    settings: Settings | None = None,
) -> EmailResult:
    """Send, never raise. A notification problem is not an analysis problem."""
    try:
        return ResendNotifier(settings).send_run_report(analysis, files, warnings)
    except Exception as exc:  # defence in depth around the whole notifier
        log.exception("email notification failed")
        return EmailResult(error=f"notification failed: {exc}")
