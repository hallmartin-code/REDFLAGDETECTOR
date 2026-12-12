"""Settings, model selection, and brand tokens.

Brand defaults are neutral greys on purpose. Guessing a hex value for someone
else's brand produces a document that looks official and is wrong, so the real
tokens must be supplied through the environment or not at all.
"""

from __future__ import annotations

from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

PACKAGE_ROOT = Path(__file__).resolve().parent
REPO_ROOT = PACKAGE_ROOT.parent
PROMPTS_DIR = REPO_ROOT / "prompts"


class BrandTokens(BaseSettings):
    """Visual identity. Neutral unless explicitly overridden."""

    model_config = SettingsConfigDict(env_prefix="IC_BRAND_", env_file=".env", extra="ignore")

    wordmark: str = "TEN CAPITAL"
    logo_path: Path | None = None

    ink: str = "#1A1A1A"  # primary text
    ink_muted: str = "#6B6B6B"  # locators, "Not disclosed"
    rule: str = "#D4D4D4"  # hairlines
    band: str = "#F2F2F2"  # header/zone fills

    # Severity chips. Fill density varies with severity so the ladder survives
    # greyscale printing; hue alone is not load-bearing.
    sev_critical: str = "#7A1620"
    sev_high: str = "#A8471A"
    sev_medium: str = "#6E6012"
    sev_low: str = "#4A4A4A"

    footer_note: str = (
        "Analysis generated from founder-supplied materials. Not investment advice."
    )

    @property
    def is_customised(self) -> bool:
        return self.logo_path is not None


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    anthropic_api_key: str = Field(default="", alias="ANTHROPIC_API_KEY")
    model: str = Field(default="claude-opus-5", alias="IC_MODEL")
    max_tokens: int = Field(default=16000, alias="IC_MAX_TOKENS")

    # Determinism is a requirement. Where the model still accepts sampling
    # parameters we pin temperature to 0; on the current Opus/Fable/Sonnet-5
    # generation the parameter was removed from the API and sending it is a
    # 400, so it is omitted there. See client._accepts_temperature.
    temperature: float | None = 0.0

    # Thinking depth. This is an analytical task over a long payload, so the
    # default is deliberately not the cheapest setting.
    effort: str = Field(default="high", alias="IC_EFFORT")

    # Context budget for EXTRACTED CONTENT before chunked multi-pass kicks in.
    content_char_budget: int = Field(default=420_000, alias="IC_CONTENT_BUDGET")

    request_timeout_s: float = Field(default=600.0, alias="IC_TIMEOUT")
    max_retries: int = Field(default=2, alias="IC_MAX_RETRIES")

    default_max_flags: int = 8
    output_dir: Path = Path("./output")

    # -- archive expansion ----------------------------------------------
    # An uploaded .zip is untrusted input on a public endpoint, so expansion
    # is bounded on three axes: how many members, how much they expand to in
    # total, and how far any single member expands relative to its stored
    # size. The last one is what catches a zip bomb.
    archive_max_files: int = Field(default=50, alias="IC_ARCHIVE_MAX_FILES")
    archive_max_total_mb: int = Field(default=200, alias="IC_ARCHIVE_MAX_TOTAL_MB")
    archive_max_ratio: int = Field(default=200, alias="IC_ARCHIVE_MAX_RATIO")

    @property
    def archive_max_total_bytes(self) -> int:
        return self.archive_max_total_mb * 1024 * 1024

    # Names offered in the web form's Owner dropdown, comma-separated. Empty
    # leaves Owner as free text.
    owners: str = Field(default="", alias="IC_OWNERS")

    @property
    def owner_names(self) -> list[str]:
        return [n.strip() for n in self.owners.split(",") if n.strip()]

    # -- email notification (Resend) ------------------------------------
    resend_api_key: str = Field(default="", alias="RESEND_API_KEY")
    email_enabled: bool = Field(default=True, alias="IC_EMAIL_ENABLED")
    email_to: str = Field(default="Info@tencapital.group", alias="IC_EMAIL_TO")
    email_from: str = Field(
        default="TEN Capital IC Screening <noreply@tencapital.group>",
        alias="IC_EMAIL_FROM",
    )
    email_reply_to: str = Field(default="", alias="IC_EMAIL_REPLY_TO")
    email_attach_files: bool = Field(default=True, alias="IC_EMAIL_ATTACH")
    email_max_attachment_mb: int = Field(default=15, alias="IC_EMAIL_MAX_ATTACH_MB")
    email_timeout_s: float = Field(default=30.0, alias="IC_EMAIL_TIMEOUT")

    @property
    def email_recipients(self) -> list[str]:
        """IC_EMAIL_TO may carry several comma- or semicolon-separated addresses."""
        raw = self.email_to.replace(";", ",")
        return [part.strip() for part in raw.split(",") if part.strip()]

    @property
    def email_configured(self) -> bool:
        return bool(self.resend_api_key and self.email_recipients)

    @property
    def prompts_dir(self) -> Path:
        return PROMPTS_DIR

    def require_api_key(self) -> str:
        if not self.anthropic_api_key:
            raise RuntimeError(
                "ANTHROPIC_API_KEY is not set. Export it or put it in a .env file "
                "next to pyproject.toml."
            )
        return self.anthropic_api_key


_settings: Settings | None = None
_brand: BrandTokens | None = None


def get_settings() -> Settings:
    global _settings
    if _settings is None:
        _settings = Settings()
    return _settings


def get_brand() -> BrandTokens:
    global _brand
    if _brand is None:
        _brand = BrandTokens()
    return _brand
