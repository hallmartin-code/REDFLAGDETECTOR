"""Font resolution for the one-pager.

This is a correctness concern, not a cosmetic one. Evidence quotes are lifted
verbatim from founder decks, so they carry curly quotes, en and em dashes,
ligatures and the odd non-Latin character. The PDF base-14 fonts are limited to
WinAnsi, and anything outside it silently becomes a black box or the wrong
glyph - which corrupts the one column of the document that has to be exact.

Resolution order:
  1. Inter, if a TTF is reachable (the house font named by the spec).
  2. Bitstream Vera, which ships inside the reportlab wheel, so it is present
     on any machine that can run this app - including a Railway container with
     no system fonts installed.
  3. Helvetica, the base-14 last resort. Reached only if the wheel is stripped;
     text is folded to WinAnsi-safe equivalents in that case.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont

log = logging.getLogger(__name__)

# Folds applied only when the fallback font cannot represent a character.
_WINANSI_FOLDS = {
    "\u2018": "'", "\u2019": "'", "\u201a": "'", "\u201b": "'",
    "\u201c": '"', "\u201d": '"', "\u201e": '"', "\u201f": '"',
    "\u2013": "-", "\u2014": "-", "\u2012": "-", "\u2015": "-", "\u2212": "-",
    "\u2026": "...", "\u00b7": "-", "\u2022": "*", "\u25cf": "*", "\u25aa": "*",
    "\ufb01": "fi", "\ufb02": "fl", "\ufb00": "ff", "\ufb03": "ffi", "\ufb04": "ffl",
    "\u00a0": " ", "\u202f": " ", "\u2009": " ", "\u200a": " ",
}


@dataclass(frozen=True)
class FontSet:
    regular: str
    bold: str
    unicode_safe: bool
    source: str

    def fold(self, text: str) -> str:
        """Make text representable. A no-op when the font handles Unicode."""
        if self.unicode_safe or not text:
            return text
        out = "".join(_WINANSI_FOLDS.get(ch, ch) for ch in text)
        return out.encode("cp1252", errors="replace").decode("cp1252")


_CACHED: FontSet | None = None

_INTER_CANDIDATES = [
    Path("assets/fonts/Inter-Regular.ttf"),
    Path("/usr/share/fonts/truetype/inter/Inter-Regular.ttf"),
    Path("C:/Windows/Fonts/Inter-Regular.ttf"),
]


def _try_register(name: str, regular: Path, bold: Path) -> bool:
    try:
        pdfmetrics.registerFont(TTFont(name, str(regular)))
        pdfmetrics.registerFont(TTFont(f"{name}-Bold", str(bold)))
        pdfmetrics.registerFontFamily(name, normal=name, bold=f"{name}-Bold")
        return True
    except Exception as exc:
        log.debug("could not register %s: %s", name, exc)
        return False


def resolve_fonts() -> FontSet:
    """Best available font set. Cached: registration is process-global."""
    global _CACHED
    if _CACHED is not None:
        return _CACHED

    # 1. Inter
    for candidate in _INTER_CANDIDATES:
        bold = candidate.with_name(candidate.name.replace("Regular", "Bold"))
        if candidate.exists() and bold.exists():
            if _try_register("Inter", candidate, bold):
                _CACHED = FontSet("Inter", "Inter-Bold", True, str(candidate))
                return _CACHED

    # 2. Bitstream Vera, bundled with reportlab
    try:
        import reportlab

        fonts_dir = Path(reportlab.__file__).parent / "fonts"
        vera, vera_bd = fonts_dir / "Vera.ttf", fonts_dir / "VeraBd.ttf"
        if vera.exists() and vera_bd.exists() and _try_register("Vera", vera, vera_bd):
            _CACHED = FontSet("Vera", "Vera-Bold", True, str(vera))
            return _CACHED
    except Exception as exc:
        log.debug("Vera unavailable: %s", exc)

    # 3. Base-14 Helvetica. Always present; not Unicode-safe.
    log.warning(
        "falling back to Helvetica: characters outside WinAnsi will be folded "
        "to approximations in the rendered PDF"
    )
    _CACHED = FontSet("Helvetica", "Helvetica-Bold", False, "base-14")
    return _CACHED


def reset_cache() -> None:
    """Test hook; font registration is otherwise process-global."""
    global _CACHED
    _CACHED = None
