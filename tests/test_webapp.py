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
    # /review answers 503 before validating anything when no key is set. Nothing
    # here reaches the API: run_review is stubbed wherever a job starts.
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setattr("ic_onepager.config._settings", None)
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

    @pytest.mark.parametrize("name", ["model.xlsx", "cap.csv", "contract.docx"])
    def test_a_supporting_type_is_refused_as_the_deck(self, client, name):
        r = client.post("/review", files={"deck": (name, b"x", "application/octet-stream")})
        assert r.status_code == 400
        assert "supporting document" in r.json()["detail"]

    def test_files_sharing_a_name_do_not_overwrite_each_other(self, client, monkeypatch):
        import threading

        from webapp import app as app_module

        seen, ran = {}, threading.Event()

        def fake_run_review(deck, supporting, **kwargs):
            seen["contents"] = [p.read_bytes() for p in (deck, *supporting)]
            ran.set()
            raise RuntimeError("stop")

        monkeypatch.setattr(app_module, "run_review", fake_run_review)
        r = client.post("/review", files=[
            ("deck", ("a.pdf", b"the deck", "application/pdf")),
            ("supporting", ("a.pdf", b"first", "application/pdf")),
            ("supporting", ("a.pdf", b"second", "application/pdf")),
        ])
        assert r.status_code == 202
        assert ran.wait(5)
        assert seen["contents"] == [b"the deck", b"first", b"second"]

    def test_filename_is_sanitised(self, client):
        from webapp.app import safe_name

        # The directory part is discarded, then unsafe characters are folded.
        assert safe_name("../../etc/passwd") == "passwd"
        assert safe_name("a b/c;d.pdf") == "c_d.pdf"
        assert safe_name("deck v2 (final).pptx") == "deck_v2_final_.pptx"
        assert safe_name("") == "file"
        assert "/" not in safe_name("x/y/z.pdf")


class TestConsentWithoutAForm:
    """The consent field was removed from the UI; the guarantee behind it was not.

    With nothing to supply a value, consent stays at its closed default, so web
    runs report `not_obtained` and their leads go to hold. What must not happen
    is the app inferring consent from the fact that someone uploaded a deck.
    """

    def _capture_meta(self, client, monkeypatch, **form):
        captured = {}

        def fake_run_review(deck, supporting, **kwargs):
            captured["meta"] = kwargs["meta"]
            raise RuntimeError("stop: only the metadata is under test")

        from webapp import app as app_module

        monkeypatch.setattr(app_module, "run_review", fake_run_review)

        deck = FIXTURES / "messy" / "vaneer_deck.pdf"
        r = client.post(
            "/review",
            files={"deck": (deck.name, deck.read_bytes(), "application/pdf")},
            data=form,
        )
        assert r.status_code == 202
        job_id = r.json()["job_id"]
        for _ in range(60):
            if client.get(f"/jobs/{job_id}.json").json()["status"] in ("done", "failed"):
                break
            import time

            time.sleep(0.1)
        return captured["meta"]

    def test_the_form_has_no_consent_field(self, client):
        html = client.get("/").text
        assert 'name="consent"' not in html
        assert 'name="consent_source"' not in html

    def test_an_upload_is_never_read_as_consent(self, client, monkeypatch):
        meta = self._capture_meta(client, monkeypatch)
        assert meta.consent_status == "not_obtained"
        assert meta.consent_source is None

    def test_a_posted_consent_value_is_ignored(self, client, monkeypatch):
        """The field is gone; a crafted POST must not reinstate it."""
        meta = self._capture_meta(
            client, monkeypatch, consent="obtained", consent_source="trust me"
        )
        assert meta.consent_status == "not_obtained"
        assert meta.consent_source is None

    def test_a_declaration_in_the_materials_is_still_honoured(self):
        """The remaining non-CLI path to consent still works."""
        from ic_onepager.ingest.index import ExtractionIndex, Page, SourceDocument
        from ic_onepager.lead.build import resolve_consent

        page = Page(source_file="deck.pptx", page_number=1, locator="slide 1",
                    kind="deck", raw_text="consent_to_share: obtained")
        doc = SourceDocument(path="d", filename="deck.pptx", kind="deck",
                             ext=".pptx", pages=[page])
        status, source = resolve_consent("not_obtained", None, ExtractionIndex([doc]))
        assert status == "obtained"
        assert "deck.pptx slide 1" in source

    def test_web_runs_therefore_hold(self):
        """The visible consequence of removing the field, pinned as a test."""
        from ic_onepager.analyze.prompt import OperatorMetadata
        from ic_onepager.lead.build import build_lead

        from .test_render import make_analysis

        analysis = make_analysis(n_findings=2)
        analysis.company.raise_target = "$6M"
        lead = build_lead(analysis, OperatorMetadata())  # web-path defaults
        assert lead.consent_status == "not_obtained"
        assert lead.urgency == "hold"
        assert "consent" in lead.next_action.lower()


class TestInterfaceMatchesTheServer:
    """The page must not promise anything the pipeline does not do."""

    def test_accepted_types_come_from_the_router(self, client):
        from ic_onepager.ingest.router import SUPPORTED_EXTS

        html = client.get("/").text
        for ext in SUPPORTED_EXTS:
            assert ext in html, f"{ext} is supported but not offered in the UI"

    def test_no_unsupported_type_is_offered(self, client):
        """The page once advertised types the pipeline could not read."""
        html = client.get("/").text
        accept = html.split('accept="', 1)[1].split('"', 1)[0]
        from ic_onepager.ingest.router import SUPPORTED_EXTS

        for ext in accept.split(","):
            assert ext in SUPPORTED_EXTS, f"UI offers {ext}, which is not supported"

    def test_the_deck_box_offers_presentations_only(self, client):
        html = client.get("/").text
        deck_accept = html.split('name="deck"', 1)[1].split('accept="', 1)[1].split('"', 1)[0]
        assert set(deck_accept.split(",")) == {".pdf", ".ppt", ".pptx", ".zip"}

    def test_owner_is_a_dropdown_once_names_are_configured(self, client, monkeypatch):
        from ic_onepager.config import Settings
        from webapp import app as app_module

        def with_owners(names):
            monkeypatch.setattr(
                app_module, "get_settings",
                lambda: Settings(ANTHROPIC_API_KEY="k", IC_OWNERS=names),
            )
            return client.get("/").text

        assert '<input id="owner"' in with_owners("")
        html = with_owners("Ann Example, Bo Example")
        assert '<select id="owner"' in html
        assert "<option>Ann Example</option>" in html
        assert "<option>Bo Example</option>" in html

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
    def test_asset_is_served(self, client, name):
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
