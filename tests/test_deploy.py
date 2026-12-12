"""Deployment configuration.

Two build failures motivated these. The first was self-inflicted: overriding the
nixpacks install phase with a bare `python -m pip` broke the build, because the
nix interpreter has no pip until the Python provider's own commands have run.
The second was worse and silent: .gitignore does not apply to a Docker build
context, so `COPY . /app/.` would have baked the local .env into the image.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent


def read(name: str) -> str:
    path = REPO / name
    assert path.exists(), f"{name} is missing from the repo"
    return path.read_text(encoding="utf-8")


def lines(name: str) -> list[str]:
    return [
        ln.strip() for ln in read(name).splitlines()
        if ln.strip() and not ln.strip().startswith("#")
    ]


class TestSecretsStayOutOfTheImage:
    """The build context must never carry a real key."""

    @pytest.mark.parametrize("ignore_file", [".dockerignore", ".railwayignore"])
    def test_env_is_excluded(self, ignore_file):
        assert ".env" in lines(ignore_file), (
            f"{ignore_file} must exclude .env; .gitignore does not cover the "
            f"build context"
        )

    @pytest.mark.parametrize("ignore_file", [".dockerignore", ".railwayignore"])
    def test_example_env_is_still_included(self, ignore_file):
        assert "!.env.example" in lines(ignore_file)

    @pytest.mark.parametrize("ignore_file", [".dockerignore", ".railwayignore"])
    def test_keys_and_vcs_are_excluded(self, ignore_file):
        content = lines(ignore_file)
        for pattern in ("*.pem", "*.key", ".git"):
            assert pattern in content, f"{ignore_file} should exclude {pattern}"

    # Matched against the real key shapes. A loose prefix match is useless
    # here: "re_" alone hits pre_money_valuation and half the test names.
    KEY_PATTERNS = [
        # sk-ant-api03-<long random>
        re.compile(r"(?<![A-Za-z0-9_-])sk-ant-api\d{2}-[A-Za-z0-9_-]{40,}"),
        # re_<id>_<secret>
        re.compile(r"(?<![A-Za-z0-9_-])re_[A-Za-z0-9]{6,}_[A-Za-z0-9]{20,}"),
    ]
    SKIP_DIRS = {".git", ".debug", "__pycache__", ".pytest_cache", "output", ".venv"}
    SKIP_SUFFIXES = {".png", ".ico", ".pdf", ".xlsx", ".pptx", ".webmanifest", ".pyc"}

    def _scan(self, text: str) -> list[str]:
        return [m.group(0) for p in self.KEY_PATTERNS for m in p.finditer(text)]

    def test_the_detector_actually_catches_a_real_key_shape(self):
        """A scanner that matches nothing would pass this suite silently."""
        # Synthetic keys of the real shape. Never paste a live key here: the
        # scan below would find it, which is the whole point of the scan.
        fake_anthropic = "sk-ant-api03-" + "A1b2C3d4_-" * 9
        fake_resend = "re_" + "AbCdEf12" + "_" + "ZyXwVuTsRqPoNmLkJiHgFe"
        assert self._scan(f"ANTHROPIC_API_KEY={fake_anthropic}")
        assert self._scan(f"RESEND_API_KEY={fake_resend}")

    def test_the_detector_does_not_fire_on_ordinary_code(self):
        for benign in (
            "pre_money_valuation", "test_bare_scaled_number",
            "collapse_disclosure_gaps_to_blocking_only",
            "RESEND_API_KEY=re_...", "ANTHROPIC_API_KEY=sk-ant-api03-...",
        ):
            assert not self._scan(benign), f"false positive on {benign!r}"

    def test_no_live_key_in_any_file_the_build_would_copy(self):
        offenders = []
        for path in REPO.rglob("*"):
            if not path.is_file() or path.name == ".env":
                continue  # .env is excluded from the context and holds the real keys
            if set(path.relative_to(REPO).parts) & self.SKIP_DIRS:
                continue
            if path.suffix in self.SKIP_SUFFIXES:
                continue
            try:
                text = path.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            for hit in self._scan(text):
                offenders.append(f"{path.relative_to(REPO)}: {hit[:18]}...")
        assert not offenders, f"live-looking keys found: {offenders}"


class TestNixpacks:
    def test_install_phase_is_not_overridden(self):
        """Overriding install breaks pip; let the Python provider do it."""
        config = read("nixpacks.toml")
        assert "[phases.install]" not in config, (
            "do not override the install phase: the nix interpreter has no pip "
            "module until the Python provider's own commands have run"
        )

    def test_ocr_binaries_are_installed(self):
        config = read("nixpacks.toml")
        assert "tesseract-ocr" in config
        assert "poppler-utils" in config

    def test_apt_packages_extend_rather_than_replace(self):
        """The '...' sentinel keeps the provider's own packages."""
        config = read("nixpacks.toml")
        apt = re.search(r"aptPkgs\s*=\s*\[(.*?)\]", config, re.S)
        assert apt, "aptPkgs not found"
        assert '"..."' in apt.group(1), (
            'aptPkgs must start with "..." or it replaces the provider packages'
        )


class TestStartCommand:
    def _procfile_web(self) -> str:
        for line in lines("Procfile"):
            if line.startswith("web:"):
                return line.split(":", 1)[1].strip()
        pytest.fail("Procfile has no web process")

    def test_railway_json_and_procfile_agree(self):
        railway = json.loads(read("railway.json"))
        assert railway["deploy"]["startCommand"] == self._procfile_web()

    def test_binds_all_interfaces_and_the_injected_port(self):
        command = self._procfile_web()
        assert "--host 0.0.0.0" in command, "must bind 0.0.0.0 inside a container"
        assert "$PORT" in command or "${PORT" in command, "must use Railway's $PORT"

    def test_points_at_the_real_app(self):
        assert "webapp.app:app" in self._procfile_web()

    def test_the_app_exposes_no_sign_in(self):
        """The owner removed the gate; nothing may quietly reintroduce it."""
        from webapp.app import app

        routes = {getattr(r, "path", None) for r in app.routes}
        assert "/login" not in routes
        assert "/logout" not in routes

    def test_healthcheck_path_exists_in_the_app(self):
        railway = json.loads(read("railway.json"))
        path = railway["deploy"]["healthcheckPath"]
        from webapp.app import app

        routes = {getattr(r, "path", None) for r in app.routes}
        assert path in routes, f"healthcheckPath {path} is not a route"


class TestRuntimeAssetsSurviveTheBuild:
    """Files the app reads at runtime must not be excluded from the image."""

    REQUIRED = [
        "prompts/ic_reviewer.md",
        "prompts/rubric.json",
        "webapp/templates/base.html",
        "webapp/templates/index.html",
        "webapp/templates/job.html",
        "webapp/static/favicon.ico",
        "webapp/static/site.webmanifest",
        "requirements.txt",
    ]

    @pytest.mark.parametrize("rel", REQUIRED)
    def test_file_exists(self, rel):
        assert (REPO / rel).exists(), f"{rel} is required at runtime"

    @pytest.mark.parametrize("rel", REQUIRED)
    def test_file_is_not_ignored(self, rel):
        """No ignore rule may match a path the running app needs."""
        patterns = lines(".dockerignore")
        name = Path(rel).name
        for pattern in patterns:
            if pattern.startswith("!"):
                continue
            bare = pattern.rstrip("/")
            assert bare != rel, f"{rel} is excluded by {pattern!r}"
            assert bare != name, f"{rel} is excluded by {pattern!r}"
            # Directory prefixes, e.g. "tests/" must not shadow "prompts/..."
            if pattern.endswith("/"):
                assert not rel.startswith(bare + "/"), f"{rel} is under ignored {pattern!r}"


class TestRequirements:
    def test_every_third_party_import_is_pinned(self):
        """A missing pin fails at boot on Railway, not here."""
        requirements = read("requirements.txt").lower()
        # import name -> distribution name on PyPI
        needed = {
            "anthropic": "anthropic",
            "pdfplumber": "pdfplumber",
            "pptx": "python-pptx",
            "docx": "python-docx",
            "openpyxl": "openpyxl",
            "reportlab": "reportlab",
            "pydantic": "pydantic",
            "pydantic_settings": "pydantic-settings",
            "typer": "typer",
            "rich": "rich",
            "fastapi": "fastapi",
            "uvicorn": "uvicorn",
            "jinja2": "jinja2",
            "httpx": "httpx",
            "PIL": "pillow",
            "multipart": "python-multipart",
        }
        for _import_name, dist in needed.items():
            assert dist in requirements, f"{dist} is imported but not pinned"

    def test_everything_is_pinned_exactly(self):
        """Determinism extends to the versions that produce the output."""
        for line in lines("requirements.txt"):
            assert "==" in line, f"unpinned requirement: {line}"

    def test_pandas_is_not_a_dependency(self):
        """Nothing uses it; it is ~50MB of build time on every deploy."""
        assert "pandas" not in read("requirements.txt").lower()

    def test_python_version_is_pinned_and_supported(self):
        version = read("runtime.txt").strip()
        assert version.startswith("python-3.")
        minor = int(version.split(".")[1])
        assert minor >= 11, "pyproject requires 3.11+"
