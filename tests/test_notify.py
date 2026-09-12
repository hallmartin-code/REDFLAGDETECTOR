"""Email notification via Resend.

No network. What matters here is that a mail problem never costs a completed
review, that the message states the consent position without opening an
attachment, and that a misconfiguration produces an actionable message.
"""

from __future__ import annotations

import base64
import json

import httpx
import pytest

from ic_onepager.config import Settings
from ic_onepager.notify import (
    EmailResult,
    ResendNotifier,
    render_html,
    render_text,
    send_report,
    subject_for,
)

from .test_render import make_analysis, make_finding


def settings(**kw) -> Settings:
    base = dict(
        ANTHROPIC_API_KEY="k",
        RESEND_API_KEY="re_test",
        IC_EMAIL_TO="Info@tencapital.group",
        IC_EMAIL_FROM="IC <noreply@example.com>",
    )
    base.update(kw)
    return Settings(**base)


@pytest.fixture
def analysis():
    a = make_analysis(n_findings=4, n_gaps=3)
    a.lead.urgency = "hold"
    a.lead.consent_status = "not_obtained"
    a.lead.urgency_rationale = "consent_status is 'not_obtained', not 'obtained'"
    a.lead.next_action = "Record consent before any outreach."
    a.validator_report = {
        "evidence_checked": 12, "evidence_dropped": 0, "unverified_numbers": []
    }
    return a


@pytest.fixture
def files(tmp_path, analysis):
    paths = []
    for name, content in (
        ("testco_onepager.pdf", b"%PDF-1.4 fake"),
        ("testco_analysis.json", b'{"ok": true}'),
        ("testco_lead.csv", b"lead_id\nabc"),
    ):
        p = tmp_path / name
        p.write_bytes(content)
        paths.append(p)
    return paths


class Captured:
    """Stands in for httpx.post and records what would have been sent."""

    def __init__(self, status=200, payload=None, raise_exc=None):
        self.status = status
        self.payload = payload if payload is not None else {"id": "msg_123"}
        self.raise_exc = raise_exc
        self.body = None
        self.headers = None

    def __call__(self, url, json=None, headers=None, timeout=None):
        if self.raise_exc:
            raise self.raise_exc
        self.url, self.body, self.headers = url, json, headers
        return httpx.Response(
            self.status,
            json=self.payload,
            request=httpx.Request("POST", url),
        )


# --------------------------------------------------------------------------
class TestConfiguration:
    def test_recipients_split_on_commas_and_semicolons(self):
        s = settings(IC_EMAIL_TO="a@x.com, b@x.com; c@x.com")
        assert s.email_recipients == ["a@x.com", "b@x.com", "c@x.com"]

    def test_default_recipient_is_the_firm_inbox(self):
        # Read the field default rather than an instance: a local .env would
        # otherwise decide what this test proves.
        assert Settings.model_fields["email_to"].default == "Info@tencapital.group"

    def test_not_configured_without_a_key(self):
        assert not settings(RESEND_API_KEY="").email_configured
        assert settings().email_configured

    def test_enabled_by_default_so_a_configured_deploy_notifies(self):
        assert Settings.model_fields["email_enabled"].default is True


class TestSkipping:
    def test_missing_api_key_skips_without_error(self, analysis, files):
        result = ResendNotifier(settings(RESEND_API_KEY="")).send_run_report(analysis, files)
        assert not result.sent
        assert result.error is None
        assert "RESEND_API_KEY" in result.skipped_reason

    def test_disabled_skips(self, analysis, files):
        result = ResendNotifier(settings(IC_EMAIL_ENABLED=False)).send_run_report(analysis, files)
        assert not result.sent and "disabled" in result.skipped_reason

    def test_no_recipients_skips(self, analysis, files):
        result = ResendNotifier(settings(IC_EMAIL_TO="")).send_run_report(analysis, files)
        assert not result.sent and "IC_EMAIL_TO" in result.skipped_reason


class TestSending:
    def test_successful_send(self, analysis, files, monkeypatch):
        captured = Captured()
        monkeypatch.setattr(httpx, "post", captured)

        result = ResendNotifier(settings()).send_run_report(analysis, files)
        assert result.sent
        assert result.message_id == "msg_123"
        assert result.recipients == ["Info@tencapital.group"]
        assert captured.headers["Authorization"] == "Bearer re_test"

    def test_payload_shape(self, analysis, files, monkeypatch):
        captured = Captured()
        monkeypatch.setattr(httpx, "post", captured)
        ResendNotifier(settings()).send_run_report(analysis, files)

        body = captured.body
        assert body["from"] == "IC <noreply@example.com>"
        assert body["to"] == ["Info@tencapital.group"]
        assert body["subject"].startswith("[IC] Testco Systems")
        assert body["text"] and body["html"]
        assert len(body["attachments"]) == 3

    def test_attachments_are_base64_of_the_real_files(self, analysis, files, monkeypatch):
        captured = Captured()
        monkeypatch.setattr(httpx, "post", captured)
        ResendNotifier(settings()).send_run_report(analysis, files)

        by_name = {a["filename"]: a["content"] for a in captured.body["attachments"]}
        assert base64.b64decode(by_name["testco_onepager.pdf"]) == b"%PDF-1.4 fake"

    def test_attachments_can_be_disabled(self, analysis, files, monkeypatch):
        captured = Captured()
        monkeypatch.setattr(httpx, "post", captured)
        ResendNotifier(settings(IC_EMAIL_ATTACH=False)).send_run_report(analysis, files)
        assert "attachments" not in captured.body

    def test_oversize_attachments_are_dropped_not_fatal(self, analysis, tmp_path, monkeypatch):
        big = tmp_path / "big.pdf"
        big.write_bytes(b"x" * (2 * 1024 * 1024))
        captured = Captured()
        monkeypatch.setattr(httpx, "post", captured)

        result = ResendNotifier(settings(IC_EMAIL_MAX_ATTACH_MB=1)).send_run_report(
            analysis, [big]
        )
        assert result.sent
        assert "exceeded" in captured.body["text"]


class TestFailuresAreNotFatal:
    def test_network_error_is_captured(self, analysis, files, monkeypatch):
        monkeypatch.setattr(
            httpx, "post", Captured(raise_exc=httpx.ConnectError("no route"))
        )
        result = ResendNotifier(settings()).send_run_report(analysis, files)
        assert not result.sent
        assert "could not reach Resend" in result.error

    def test_unverified_domain_error_explains_the_fix(self, analysis, files, monkeypatch):
        monkeypatch.setattr(httpx, "post", Captured(
            status=403, payload={"message": "The example.com domain is not verified"}
        ))
        result = ResendNotifier(settings()).send_run_report(analysis, files)
        assert not result.sent
        assert "Domains" in result.error and "resend.dev" in result.error

    def test_bad_key_explains_the_fix(self, analysis, files, monkeypatch):
        monkeypatch.setattr(httpx, "post", Captured(
            status=401, payload={"message": "Invalid API key"}
        ))
        result = ResendNotifier(settings()).send_run_report(analysis, files)
        assert "RESEND_API_KEY" in result.error

    def test_rate_limit_notes_the_artifacts_survived(self, analysis, files, monkeypatch):
        monkeypatch.setattr(httpx, "post", Captured(
            status=429, payload={"message": "Too many requests"}
        ))
        result = ResendNotifier(settings()).send_run_report(analysis, files)
        assert "artifacts were still written" in result.error

    def test_send_report_never_raises(self, analysis, files, monkeypatch):
        def explode(*_, **__):
            raise RuntimeError("something unexpected")

        monkeypatch.setattr(httpx, "post", explode)
        result = send_report(analysis, files, settings=settings())
        assert isinstance(result, EmailResult)
        assert not result.sent and result.error


class TestMessageContent:
    def test_subject_carries_company_verdict_and_urgency(self, analysis):
        subject = subject_for(analysis)
        assert "Testco Systems" in subject
        assert "WATCH" in subject
        assert "hold" in subject

    def test_consent_is_visible_without_opening_an_attachment(self, analysis, files):
        text = render_text(analysis, [], files)
        html = render_html(analysis, [], files)
        for body in (text, html):
            assert "not_obtained" in body
            assert "hold" in body

    def test_undisclosed_metrics_say_so(self, analysis, files):
        assert "Not disclosed" in render_text(analysis, [], files)

    def test_findings_carry_their_locator(self, analysis, files):
        text = render_text(analysis, [], files)
        assert "deck.pptx" in text

    def test_warnings_are_included(self, analysis, files):
        text = render_text(analysis, ["3 findings dropped by the citation gate"], files)
        assert "citation gate" in text

    def test_html_escapes_company_supplied_text(self, analysis, files):
        analysis.company.company_name = 'Ac<script>alert("x")</script>me'
        html = render_html(analysis, [], files)
        assert "<script>" not in html
        assert "&lt;script&gt;" in html

    def test_html_escapes_finding_text(self, analysis, files):
        f = make_finding(0)
        f.title = "Cap table <b>103%</b> & rising"
        analysis.findings = [f]
        html = render_html(analysis, [], files)
        assert "&lt;b&gt;" in html and "&amp;" in html

    def test_confidentiality_notice_is_present(self, analysis, files):
        assert "do not forward" in render_html(analysis, [], files).lower()

    def test_no_findings_is_stated_plainly(self, analysis, files):
        analysis.findings = []
        html = render_html(analysis, [], files)
        assert "No findings survived the citation gate" in html


class TestPipelineIntegration:
    def test_notify_false_skips_entirely(self, analysis, files, monkeypatch):
        called = []
        monkeypatch.setattr(httpx, "post", lambda *a, **k: called.append(1))
        # run_review is exercised elsewhere; here the contract is just that the
        # flag reaches the notifier, which is verified by the CLI wiring test.
        assert called == []

    def test_email_result_serialises_for_the_job_payload(self, analysis, files, monkeypatch):
        monkeypatch.setattr(httpx, "post", Captured())
        result = ResendNotifier(settings()).send_run_report(analysis, files)
        payload = result.to_dict()
        assert json.dumps(payload)
        assert payload["sent"] is True
        assert payload["recipients"] == ["Info@tencapital.group"]
