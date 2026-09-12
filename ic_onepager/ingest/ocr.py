"""OCR fallback for image-only PDF pages.

OCR is optional and frequently unavailable. When it is, we say so loudly and
carry on with an explicit extraction note rather than pretending the page was
blank - an unread page must never look like a page with nothing on it.
"""

from __future__ import annotations

import logging
from pathlib import Path

log = logging.getLogger(__name__)

OCR_DPI = 300


class OCRUnavailable(RuntimeError):
    """Raised when the OCR toolchain is not installed or not reachable."""


def ocr_available() -> tuple[bool, str]:
    """(available, reason_if_not)."""
    try:
        import pytesseract  # noqa: F401
    except ImportError:
        return False, "pytesseract is not installed (pip install 'ic-onepager[ocr]')"
    try:
        import pdf2image  # noqa: F401
    except ImportError:
        return False, "pdf2image is not installed (pip install 'ic-onepager[ocr]')"

    import pytesseract

    try:
        pytesseract.get_tesseract_version()
    except Exception as exc:
        return False, f"the tesseract binary is not on PATH ({exc})"
    return True, ""


def ocr_pdf_pages(path: Path, page_numbers: list[int]) -> dict[int, str]:
    """OCR the given 1-based pages. Raises OCRUnavailable if the stack is absent."""
    ok, reason = ocr_available()
    if not ok:
        raise OCRUnavailable(reason)

    import pdf2image
    import pytesseract

    results: dict[int, str] = {}
    for number in page_numbers:
        try:
            images = pdf2image.convert_from_path(
                str(path), dpi=OCR_DPI, first_page=number, last_page=number
            )
        except Exception as exc:
            raise OCRUnavailable(f"page rasterization failed ({exc})") from exc
        if not images:
            continue
        text = pytesseract.image_to_string(images[0]) or ""
        results[number] = text.strip()
    return results
