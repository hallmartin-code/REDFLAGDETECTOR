"""Web app routes: open access, upload validation, and the consent default.

No API calls: the pipeline is stubbed. What is under test here is the shell -
that it is reachable without a sign-in, rejects what it should, and never
invents a consent value the operator did not choose.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.setenv("IC_WORK_DIR", str(tmp_path / "runs"))

    import importlib

    from fastapi.testclient import TestClient

    from webapp import app as app_module

    importlib.reload(app_module)
    return TestClient(app_module.app)


class TestOpenAccess:
    """There is no sign-in: every route is reachable by anyone with the URL."""

    def test_health_is_open(self, client):
        r = client.get("/healthz")
        assert r.status_code == 200
        assert r.json()["ok"] is True

    def test_upload_page_needs_no_sign_in(self, client):
        r = client.get("/", follow_redirects=False)
        assert r.status_code == 200
        assert "dropzone" in r.text

    def test_review_route_reaches_validation_not_a_gate(self, client):
        """A rejected upload must fail on its own merits, not on auth."""
        r = client.post("/review", files={"deck": ("x.txt", b"hi", "text/plain")})
        assert r.status_code == 400
        assert "unsupported type" in r.json()["detail"]

    def test_sign_in_routes_are_gone(self, client):
        for path in ("/login", "/logout"):
            assert client.get(path).status_code == 404
            assert client.post(path).status_code == 404

    def test_no_session_cookie_is_ever_set(self, client):
        client.get("/")
        assert "ic_session" not in client.cookies

    def test_a_leftover_token_variable_does_not_re_lock_the_app(
        self, monkeypatch, tmp_path
    ):
        """IC_APP_TOKEN may still be set in an old environment; it must be inert."""
        monkeypatch.setenv("IC_APP_TOKEN", "a-stale-value")
        monkeypatch.setenv("IC_WORK_DIR", str(tmp_path / "runs"))

        import importlib

        from fastapi.testclient import TestClient

        from webapp import app as app_module

        importlib.reload(app_module)
        open_client = TestClient(app_module.app)
        assert open_client.get("/", follow_redirects=False).status_code == 200


class TestUploadValidation:
    def test_unsupported_extension_is_rejected(self, client):
        r = client.post("/review", files={"deck": ("notes.txt", b"hi", "text/plain")})
        assert r.status_code == 400
        assert "unsupported type" in r.json()["detail"]

    def test_oversize_file_is_rejected(self, client, monkeypatch):
        from webapp import app as app_module

        monkeypatch.setattr(app_module, "MAX_UPLOAD_BYTES", 1024)
        r = client.post(
            "/review",
            files={"deck": ("big.pdf", b"x" * 4096, "application/pdf")},
        )
        assert r.status_code == 413

    def test_too_many_files_is_rejected(self, client, monkeypatch):
        from webapp import app as app_module

        monkeypatch.setattr(app_module, "MAX_FILES", 2)
        pdf = ("s.pdf", b"x", "application/pdf")
        r = client.post(
            "/review",
            files=[("deck", pdf), ("supporting", pdf), ("supporting", pdf)],
        )
        assert r.status_code == 400
        assert "at most" in r.json()["detail"]

    def test_filename_is_sanitised(self, client):
        from webapp.app import safe_name

        # The directory part is discarded, then unsafe characters are folded.
        assert safe_name("../../etc/passwd") == "passwd"
        assert safe_name("a b/c;d.pdf") == "c_d.pdf"
        assert safe_name("deck v2 (final).pptx") == "deck_v2_final_.pptx"
        assert safe_name("") == "file"
        assert "/" not in safe_name("x/y/z.pdf")


class TestConsentHandling:
    def test_form_defaults_to_not_obtained(self, client):
        html = client.get("/").text
        assert 'value="not_obtained" selected' in html

    def test_pipeline_receives_the_chosen_consent_value(self, client, monkeypatch):
        """The operator's choice is passed through verbatim, never inferred."""
        captured = {}

        def fake_run_review(deck, supporting, **kwargs):
            captured["consent"] = kwargs["meta"].consent_status
            captured["source"] = kwargs["meta"].consent_source
            raise RuntimeError("stop here: only the metadata is under test")

        from webapp import app as app_module

        monkeypatch.setattr(app_module, "run_review", fake_run_review)

        deck = FIXTURES / "messy" / "vaneer_deck.pdf"
        r = client.post(
            "/review",
            files={"deck": (deck.name, deck.read_bytes(), "application/pdf")},
            data={"consent": "verbal_only", "consent_source": "call on 3 Mar"},
        )
        assert r.status_code == 202

        job_id = r.json()["job_id"]
        for _ in range(50):
            state = client.get(f"/jobs/{job_id}.json").json()
            if state["status"] in ("done", "failed"):
                break
            import time

            time.sleep(0.1)
        assert captured["consent"] == "verbal_only"
        assert captured["source"] == "call on 3 Mar"

    def test_an_unknown_consent_value_falls_back_to_closed(self, client, monkeypatch):
        captured = {}

        def fake_run_review(deck, supporting, **kwargs):
            captured["consent"] = kwargs["meta"].consent_status
            raise RuntimeError("stop")

        from webapp import app as app_module

        monkeypatch.setattr(app_module, "run_review", fake_run_review)

        deck = FIXTURES / "messy" / "vaneer_deck.pdf"
        r = client.post(
            "/review",
            files={"deck": (deck.name, deck.read_bytes(), "application/pdf")},
            data={"consent": "definitely_fine_honestly"},
        )
        assert r.status_code == 202
        job_id = r.json()["job_id"]
        for _ in range(50):
            if client.get(f"/jobs/{job_id}.json").json()["status"] in ("done", "failed"):
                break
            import time

            time.sleep(0.1)
        assert captured["consent"] == "not_obtained"


class TestInterfaceMatchesTheServer:
    """The page must not promise anything the pipeline does not do."""

    def test_accepted_types_come_from_the_router(self, client):
        from ic_onepager.ingest.router import SUPPORTED_EXTS

        html = client.get("/").text
        for ext in SUPPORTED_EXTS:
            assert ext in html, f"{ext} is supported but not offered in the UI"

    def test_no_unsupported_type_is_offered(self, client):
        """The original design advertised .docx, which the pipeline cannot read."""
        html = client.get("/").text
        accept = html.split('accept="', 1)[1].split('"', 1)[0]
        from ic_onepager.ingest.router import SUPPORTED_EXTS

        for ext in accept.split(","):
            assert ext in SUPPORTED_EXTS, f"UI offers {ext}, which is not supported"

    def test_size_limit_shown_matches_the_server(self, client):
        from webapp import app as app_module

        html = client.get("/").text
        assert f"const MAX_BYTES = {app_module.MAX_UPLOAD_BYTES};" in html

    def test_notified_address_is_the_configured_one(self, client, monkeypatch):
        from ic_onepager.config import Settings, get_settings
        from webapp import app as app_module

        monkeypatch.setattr(
            app_module, "get_settings",
            lambda: Settings(ANTHROPIC_API_KEY="k", RESEND_API_KEY="re_x",
                             IC_EMAIL_TO="desk@example.com"),
        )
        html = client.get("/").text
        assert "desk@example.com" in html

    def test_no_hardcoded_personal_address(self, client):
        """The design shipped with a personal gmail address in the disclosure."""
        html = client.get("/").text.lower()
        assert "gmail.com" not in html
        assert "mateo" not in html

    def test_unconfigured_email_says_nothing_is_sent(self, client, monkeypatch):
        from ic_onepager.config import Settings
        from webapp import app as app_module

        monkeypatch.setattr(
            app_module, "get_settings",
            lambda: Settings(ANTHROPIC_API_KEY="k", RESEND_API_KEY=""),
        )
        html = client.get("/").text
        assert "not configured" in html
        assert "emailed to" not in html

    def test_consent_stays_visible_not_collapsed(self, client):
        """Consent is load-bearing, so it must not sit inside the <details>."""
        html = client.get("/").text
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

    @pytest.mark.parametrize("page", ["/"])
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
    def test_unknown_job_is_404(self, client):
        assert client.get("/jobs/deadbeefdeadbeef.json").status_code == 404
        assert client.get("/jobs/deadbeefdeadbeef").status_code == 404

    def test_failure_is_surfaced_with_its_stage(self, client, monkeypatch):
        from ic_onepager.pipeline import PipelineError
        from webapp import app as app_module

        def fake_run_review(deck, supporting, **kwargs):
            raise PipelineError("the deck could not be read", stage="ingest")

        monkeypatch.setattr(app_module, "run_review", fake_run_review)

        deck = FIXTURES / "messy" / "vaneer_deck.pdf"
        r = client.post(
            "/review",
            files={"deck": (deck.name, deck.read_bytes(), "application/pdf")},
        )
        job_id = r.json()["job_id"]
        for _ in range(50):
            state = client.get(f"/jobs/{job_id}.json").json()
            if state["status"] in ("done", "failed"):
                break
            import time

            time.sleep(0.1)
        assert state["status"] == "failed"
        assert "could not be read" in state["error"]
        assert state["error_stage"] == "ingest"

    def test_download_of_a_missing_file_is_404(self, client, monkeypatch):
        from webapp import app as app_module

        def fake_run_review(deck, supporting, **kwargs):
            raise RuntimeError("stop")

        monkeypatch.setattr(app_module, "run_review", fake_run_review)
        deck = FIXTURES / "messy" / "vaneer_deck.pdf"
        r = client.post(
            "/review",
            files={"deck": (deck.name, deck.read_bytes(), "application/pdf")},
        )
        job_id = r.json()["job_id"]
        assert client.get(f"/jobs/{job_id}/files/nope.pdf").status_code == 404
