"""Web app routes: the auth gate, upload validation, and the consent default.

No API calls: the pipeline is stubbed. What is under test here is the shell -
that it refuses to run unprotected, rejects what it should, and never invents a
consent value the operator did not choose.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

FIXTURES = Path(__file__).parent / "fixtures"
TOKEN = "test-token-value"


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.setenv("IC_APP_TOKEN", TOKEN)
    monkeypatch.setenv("IC_COOKIE_SECURE", "0")
    monkeypatch.setenv("IC_WORK_DIR", str(tmp_path / "runs"))

    import importlib

    from fastapi.testclient import TestClient

    from webapp import app as app_module

    importlib.reload(app_module)
    return TestClient(app_module.app)


@pytest.fixture
def signed_in(client):
    client.post("/login", data={"token": TOKEN})
    return client


class TestAuthGate:
    def test_health_is_open(self, client):
        r = client.get("/healthz")
        assert r.status_code == 200
        assert r.json()["app_token_configured"] is True

    def test_root_redirects_when_signed_out(self, client):
        r = client.get("/", follow_redirects=False)
        assert r.status_code == 303
        assert r.headers["location"] == "/login"

    def test_upload_refused_when_signed_out(self, client):
        r = client.post("/review", files={"deck": ("d.pdf", b"x", "application/pdf")})
        assert r.status_code == 401

    def test_wrong_token_does_not_sign_in(self, client):
        r = client.post("/login", data={"token": "nope"}, follow_redirects=False)
        assert r.headers["location"] == "/login?error=1"
        assert client.get("/", follow_redirects=False).status_code == 303

    def test_correct_token_signs_in(self, client):
        r = client.post("/login", data={"token": TOKEN}, follow_redirects=False)
        assert r.status_code == 303
        assert r.headers["location"] == "/"
        assert client.get("/").status_code == 200

    def test_session_cookie_is_not_the_token(self, client):
        client.post("/login", data={"token": TOKEN})
        assert TOKEN not in client.cookies.get("ic_session", "")

    def test_logout_clears_the_session(self, signed_in):
        signed_in.post("/logout")
        assert signed_in.get("/", follow_redirects=False).status_code == 303


class TestClosedByDefault:
    """An unconfigured deployment must refuse uploads, not accept them."""

    @pytest.fixture
    def unconfigured(self, monkeypatch, tmp_path):
        monkeypatch.delenv("IC_APP_TOKEN", raising=False)
        monkeypatch.setenv("IC_WORK_DIR", str(tmp_path / "runs"))

        import importlib

        from fastapi.testclient import TestClient

        from webapp import app as app_module

        importlib.reload(app_module)
        return TestClient(app_module.app)

    def test_upload_route_is_unavailable(self, unconfigured):
        r = unconfigured.post("/review", files={"deck": ("d.pdf", b"x", "application/pdf")})
        assert r.status_code == 503
        assert "IC_APP_TOKEN" in r.json()["detail"]

    def test_login_page_explains_the_misconfiguration(self, unconfigured):
        r = unconfigured.get("/login")
        assert r.status_code == 200
        assert "not configured" in r.text.lower()

    def test_health_reports_it(self, unconfigured):
        assert unconfigured.get("/healthz").json()["app_token_configured"] is False


class TestUploadValidation:
    def test_unsupported_extension_is_rejected(self, signed_in):
        r = signed_in.post("/review", files={"deck": ("notes.txt", b"hi", "text/plain")})
        assert r.status_code == 400
        assert "unsupported type" in r.json()["detail"]

    def test_oversize_file_is_rejected(self, signed_in, monkeypatch):
        from webapp import app as app_module

        monkeypatch.setattr(app_module, "MAX_UPLOAD_BYTES", 1024)
        r = signed_in.post(
            "/review",
            files={"deck": ("big.pdf", b"x" * 4096, "application/pdf")},
        )
        assert r.status_code == 413

    def test_too_many_files_is_rejected(self, signed_in, monkeypatch):
        from webapp import app as app_module

        monkeypatch.setattr(app_module, "MAX_FILES", 2)
        pdf = ("s.pdf", b"x", "application/pdf")
        r = signed_in.post(
            "/review",
            files=[("deck", pdf), ("supporting", pdf), ("supporting", pdf)],
        )
        assert r.status_code == 400
        assert "at most" in r.json()["detail"]

    def test_filename_is_sanitised(self, signed_in):
        from webapp.app import safe_name

        # The directory part is discarded, then unsafe characters are folded.
        assert safe_name("../../etc/passwd") == "passwd"
        assert safe_name("a b/c;d.pdf") == "c_d.pdf"
        assert safe_name("deck v2 (final).pptx") == "deck_v2_final_.pptx"
        assert safe_name("") == "file"
        assert "/" not in safe_name("x/y/z.pdf")


class TestConsentHandling:
    def test_form_defaults_to_not_obtained(self, signed_in):
        html = signed_in.get("/").text
        assert 'value="not_obtained" selected' in html

    def test_pipeline_receives_the_chosen_consent_value(self, signed_in, monkeypatch):
        """The operator's choice is passed through verbatim, never inferred."""
        captured = {}

        def fake_run_review(deck, supporting, **kwargs):
            captured["consent"] = kwargs["meta"].consent_status
            captured["source"] = kwargs["meta"].consent_source
            raise RuntimeError("stop here: only the metadata is under test")

        from webapp import app as app_module

        monkeypatch.setattr(app_module, "run_review", fake_run_review)

        deck = FIXTURES / "messy" / "vaneer_deck.pdf"
        r = signed_in.post(
            "/review",
            files={"deck": (deck.name, deck.read_bytes(), "application/pdf")},
            data={"consent": "verbal_only", "consent_source": "call on 3 Mar"},
        )
        assert r.status_code == 202

        job_id = r.json()["job_id"]
        for _ in range(50):
            state = signed_in.get(f"/jobs/{job_id}.json").json()
            if state["status"] in ("done", "failed"):
                break
            import time

            time.sleep(0.1)
        assert captured["consent"] == "verbal_only"
        assert captured["source"] == "call on 3 Mar"

    def test_an_unknown_consent_value_falls_back_to_closed(self, signed_in, monkeypatch):
        captured = {}

        def fake_run_review(deck, supporting, **kwargs):
            captured["consent"] = kwargs["meta"].consent_status
            raise RuntimeError("stop")

        from webapp import app as app_module

        monkeypatch.setattr(app_module, "run_review", fake_run_review)

        deck = FIXTURES / "messy" / "vaneer_deck.pdf"
        r = signed_in.post(
            "/review",
            files={"deck": (deck.name, deck.read_bytes(), "application/pdf")},
            data={"consent": "definitely_fine_honestly"},
        )
        assert r.status_code == 202
        job_id = r.json()["job_id"]
        for _ in range(50):
            if signed_in.get(f"/jobs/{job_id}.json").json()["status"] in ("done", "failed"):
                break
            import time

            time.sleep(0.1)
        assert captured["consent"] == "not_obtained"


class TestInterfaceMatchesTheServer:
    """The page must not promise anything the pipeline does not do."""

    def test_accepted_types_come_from_the_router(self, signed_in):
        from ic_onepager.ingest.router import SUPPORTED_EXTS

        html = signed_in.get("/").text
        for ext in SUPPORTED_EXTS:
            assert ext in html, f"{ext} is supported but not offered in the UI"

    def test_no_unsupported_type_is_offered(self, signed_in):
        """The original design advertised .docx, which the pipeline cannot read."""
        html = signed_in.get("/").text
        accept = html.split('accept="', 1)[1].split('"', 1)[0]
        from ic_onepager.ingest.router import SUPPORTED_EXTS

        for ext in accept.split(","):
            assert ext in SUPPORTED_EXTS, f"UI offers {ext}, which is not supported"

    def test_size_limit_shown_matches_the_server(self, signed_in):
        from webapp import app as app_module

        html = signed_in.get("/").text
        assert f"const MAX_BYTES = {app_module.MAX_UPLOAD_BYTES};" in html

    def test_notified_address_is_the_configured_one(self, signed_in, monkeypatch):
        from ic_onepager.config import Settings, get_settings
        from webapp import app as app_module

        monkeypatch.setattr(
            app_module, "get_settings",
            lambda: Settings(ANTHROPIC_API_KEY="k", RESEND_API_KEY="re_x",
                             IC_EMAIL_TO="desk@example.com"),
        )
        html = signed_in.get("/").text
        assert "desk@example.com" in html

    def test_no_hardcoded_personal_address(self, signed_in):
        """The design shipped with a personal gmail address in the disclosure."""
        html = signed_in.get("/").text.lower()
        assert "gmail.com" not in html
        assert "mateo" not in html

    def test_unconfigured_email_says_nothing_is_sent(self, signed_in, monkeypatch):
        from ic_onepager.config import Settings
        from webapp import app as app_module

        monkeypatch.setattr(
            app_module, "get_settings",
            lambda: Settings(ANTHROPIC_API_KEY="k", RESEND_API_KEY=""),
        )
        html = signed_in.get("/").text
        assert "not configured" in html
        assert "emailed to" not in html

    def test_consent_stays_visible_not_collapsed(self, signed_in):
        """Consent is load-bearing, so it must not sit inside the <details>."""
        html = signed_in.get("/").text
        consent_at = html.index('class="consent"')
        details_at = html.index("<details")
        assert consent_at < details_at


class TestBranding:
    """The icon set is public, complete, and derived from one source asset."""

    ASSETS = [
        "favicon.ico", "favicon-16x16.png", "favicon-32x32.png",
        "apple-touch-icon.png", "icon-192.png", "icon-512.png",
        "site.webmanifest", "logo.png",
    ]

    @pytest.mark.parametrize("name", ASSETS)
    def test_asset_exists_on_disk(self, name):
        assert (Path("webapp/static") / name).exists(), f"{name} is missing"

    @pytest.mark.parametrize("name", ASSETS)
    def test_asset_is_served_without_signing_in(self, client, name):
        """A login page with a broken favicon looks broken."""
        r = client.get(f"/static/{name}")
        assert r.status_code == 200
        assert len(r.content) > 0

    def test_root_favicon_route(self, client):
        """Browsers request /favicon.ico at the root whatever the markup says."""
        r = client.get("/favicon.ico")
        assert r.status_code == 200
        assert r.headers["content-type"] == "image/x-icon"
        assert r.content[:4] == bytes([0, 0, 1, 0])  # ICO magic

    def test_icons_are_the_declared_sizes(self):
        from PIL import Image

        for name, expected in [
            ("favicon-16x16.png", (16, 16)),
            ("favicon-32x32.png", (32, 32)),
            ("apple-touch-icon.png", (180, 180)),
            ("icon-192.png", (192, 192)),
            ("icon-512.png", (512, 512)),
        ]:
            with Image.open(Path("webapp/static") / name) as img:
                assert img.size == expected, f"{name} is {img.size}, expected {expected}"

    def test_apple_icon_is_opaque(self):
        """iOS composites transparency onto black, which would swallow the mark."""
        from PIL import Image

        with Image.open(Path("webapp/static/apple-touch-icon.png")) as img:
            assert img.mode == "RGB", "apple-touch-icon must not carry an alpha channel"

    @pytest.mark.parametrize("page", ["/login"])
    def test_head_declares_every_icon(self, client, page):
        html = client.get(page).text
        for ref in ("/static/favicon.ico", "/static/favicon-32x32.png",
                    "/static/favicon-16x16.png", "/static/apple-touch-icon.png",
                    "/static/site.webmanifest", "theme-color"):
            assert ref in html, f"{ref} not referenced in <head>"

    def test_manifest_is_valid_and_points_at_real_files(self, client):
        manifest = client.get("/static/site.webmanifest").json()
        assert manifest["name"] and manifest["start_url"] == "/"
        for icon in manifest["icons"]:
            served = client.get(icon["src"])
            assert served.status_code == 200, f"{icon['src']} is declared but missing"

    def test_static_mount_does_not_expose_deal_material(self, client):
        """The public mount must not reach outside webapp/static."""
        for attempt in ("/static/../app.py", "/static/..%2Fapp.py",
                        "/static/../../.env"):
            assert client.get(attempt).status_code in (400, 404)


class TestJobLifecycle:
    def test_unknown_job_is_404(self, signed_in):
        assert signed_in.get("/jobs/deadbeefdeadbeef.json").status_code == 404
        assert signed_in.get("/jobs/deadbeefdeadbeef").status_code == 404

    def test_failure_is_surfaced_with_its_stage(self, signed_in, monkeypatch):
        from ic_onepager.pipeline import PipelineError
        from webapp import app as app_module

        def fake_run_review(deck, supporting, **kwargs):
            raise PipelineError("the deck could not be read", stage="ingest")

        monkeypatch.setattr(app_module, "run_review", fake_run_review)

        deck = FIXTURES / "messy" / "vaneer_deck.pdf"
        r = signed_in.post(
            "/review",
            files={"deck": (deck.name, deck.read_bytes(), "application/pdf")},
        )
        job_id = r.json()["job_id"]
        for _ in range(50):
            state = signed_in.get(f"/jobs/{job_id}.json").json()
            if state["status"] in ("done", "failed"):
                break
            import time

            time.sleep(0.1)
        assert state["status"] == "failed"
        assert "could not be read" in state["error"]
        assert state["error_stage"] == "ingest"

    def test_download_of_a_missing_file_is_404(self, signed_in, monkeypatch):
        from webapp import app as app_module

        def fake_run_review(deck, supporting, **kwargs):
            raise RuntimeError("stop")

        monkeypatch.setattr(app_module, "run_review", fake_run_review)
        deck = FIXTURES / "messy" / "vaneer_deck.pdf"
        r = signed_in.post(
            "/review",
            files={"deck": (deck.name, deck.read_bytes(), "application/pdf")},
        )
        job_id = r.json()["job_id"]
        assert signed_in.get(f"/jobs/{job_id}/files/nope.pdf").status_code == 404
