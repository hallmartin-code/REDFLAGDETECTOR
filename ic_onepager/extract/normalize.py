"""Currency, percentage, multiple and period normalization.

Everything here is deterministic string-to-number work. No inference: a string
that does not clearly denote a quantity returns None rather than a guess.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

# --------------------------------------------------------------------------
# units
# --------------------------------------------------------------------------
USD = "usd"
PCT = "pct"  # stored as a fraction: 61% -> 0.61
MULTIPLE = "x"
COUNT = "count"
MONTHS = "months"

_SCALES = {
    "k": 1e3, "thousand": 1e3,
    "m": 1e6, "mm": 1e6, "million": 1e6,
    "b": 1e9, "bn": 1e9, "billion": 1e9,
    "t": 1e12, "trillion": 1e12,
}

_MONEY_RE = re.compile(
    r"(?P<cur>[$€£])\s?(?P<num>\d[\d,]*(?:\.\d+)?)\s*"
    r"(?P<scale>k|m|mm|b|bn|t|thousand|million|billion|trillion)?\b",
    re.IGNORECASE,
)
_BARE_SCALED_RE = re.compile(
    r"\b(?P<num>\d[\d,]*(?:\.\d+)?)\s*(?P<scale>k|m|mm|b|bn|thousand|million|billion)\b",
    re.IGNORECASE,
)
_PCT_RE = re.compile(r"(?P<num>-?\d[\d,]*(?:\.\d+)?)\s*%")
_MULT_RE = re.compile(r"\b(?P<num>\d+(?:\.\d+)?)\s*x\b", re.IGNORECASE)
_PLAIN_NUM_RE = re.compile(r"\b(?P<num>\d[\d,]*(?:\.\d+)?)\b")


@dataclass(frozen=True)
class ParsedNumber:
    value: float
    unit: str
    raw: str
    start: int = -1
    end: int = -1


def _to_float(text: str) -> float | None:
    try:
        return float(text.replace(",", ""))
    except ValueError:
        return None


def parse_money(text: str) -> ParsedNumber | None:
    """First currency amount in `text`, scaled. '$4.1M' -> 4_100_000."""
    m = _MONEY_RE.search(text)
    if m:
        base = _to_float(m.group("num"))
        if base is None:
            return None
        scale = _SCALES.get((m.group("scale") or "").lower(), 1.0)
        return ParsedNumber(base * scale, USD, m.group(0).strip(), m.start(), m.end())
    return None


def parse_scaled_number(text: str) -> ParsedNumber | None:
    """A scaled quantity with no currency symbol, e.g. '9.2 billion'."""
    m = _BARE_SCALED_RE.search(text)
    if not m:
        return None
    base = _to_float(m.group("num"))
    if base is None:
        return None
    scale = _SCALES.get(m.group("scale").lower(), 1.0)
    return ParsedNumber(base * scale, USD, m.group(0).strip(), m.start(), m.end())


def parse_percent(text: str) -> ParsedNumber | None:
    """'61%' -> 0.61. Only an explicit percent sign counts."""
    m = _PCT_RE.search(text)
    if not m:
        return None
    base = _to_float(m.group("num"))
    if base is None:
        return None
    return ParsedNumber(base / 100.0, PCT, m.group(0).strip(), m.start(), m.end())


def parse_fraction_or_percent(text: str) -> ParsedNumber | None:
    """Percent if signed; otherwise a bare decimal in [0, 1.5] read as a fraction.

    Spreadsheets store 0.61 where a slide writes 61%. The 1.5 ceiling keeps a
    headcount or a share count from being mistaken for a ratio.
    """
    pct = parse_percent(text)
    if pct is not None:
        return pct
    m = _PLAIN_NUM_RE.search(text.strip())
    if not m:
        return None
    value = _to_float(m.group("num"))
    if value is None or not (0.0 <= value <= 1.5):
        return None
    if "." not in m.group("num"):
        return None  # a bare integer is not a fraction
    return ParsedNumber(value, PCT, m.group(0), m.start(), m.end())


def iter_money(text: str) -> list[ParsedNumber]:
    out: list[ParsedNumber] = []
    for m in _MONEY_RE.finditer(text):
        base = _to_float(m.group("num"))
        if base is None:
            continue
        scale = _SCALES.get((m.group("scale") or "").lower(), 1.0)
        out.append(ParsedNumber(base * scale, USD, m.group(0).strip(), m.start(), m.end()))
    return out


def iter_scaled(text: str) -> list[ParsedNumber]:
    out: list[ParsedNumber] = []
    for m in _BARE_SCALED_RE.finditer(text):
        base = _to_float(m.group("num"))
        if base is None:
            continue
        scale = _SCALES.get(m.group("scale").lower(), 1.0)
        out.append(ParsedNumber(base * scale, USD, m.group(0).strip(), m.start(), m.end()))
    return out


def iter_percent(text: str) -> list[ParsedNumber]:
    out: list[ParsedNumber] = []
    for m in _PCT_RE.finditer(text):
        base = _to_float(m.group("num"))
        if base is None:
            continue
        out.append(ParsedNumber(base / 100.0, PCT, m.group(0).strip(), m.start(), m.end()))
    return out


def iter_fraction_or_percent(text: str) -> list[ParsedNumber]:
    """Explicit percentages, else bare decimals in [0, 1.5] read as fractions."""
    pcts = iter_percent(text)
    if pcts:
        return pcts
    out: list[ParsedNumber] = []
    for m in _PLAIN_NUM_RE.finditer(text):
        token = m.group("num")
        if "." not in token:
            continue
        value = _to_float(token)
        if value is None or not (0.0 <= value <= 1.5):
            continue
        out.append(ParsedNumber(value, PCT, token, m.start(), m.end()))
    return out


def iter_multiple(text: str) -> list[ParsedNumber]:
    out: list[ParsedNumber] = []
    for m in _MULT_RE.finditer(text):
        base = _to_float(m.group("num"))
        if base is None:
            continue
        out.append(ParsedNumber(base, MULTIPLE, m.group(0).strip(), m.start(), m.end()))
    return out


def iter_count(text: str) -> list[ParsedNumber]:
    out: list[ParsedNumber] = []
    for m in _PLAIN_NUM_RE.finditer(text):
        value = _to_float(m.group("num"))
        if value is None:
            continue
        out.append(ParsedNumber(value, COUNT, m.group("num"), m.start(), m.end()))
    return out


def parse_multiple(text: str) -> ParsedNumber | None:
    m = _MULT_RE.search(text)
    if not m:
        return None
    base = _to_float(m.group("num"))
    if base is None:
        return None
    return ParsedNumber(base, MULTIPLE, m.group(0).strip(), m.start(), m.end())


def parse_count(text: str) -> ParsedNumber | None:
    m = _PLAIN_NUM_RE.search(text)
    if not m:
        return None
    value = _to_float(m.group("num"))
    if value is None:
        return None
    return ParsedNumber(value, COUNT, m.group(0), m.start(), m.end())


# --------------------------------------------------------------------------
# periods
# --------------------------------------------------------------------------
_MONTHS = {
    "january": 1, "jan": 1, "february": 2, "feb": 2, "march": 3, "mar": 3,
    "april": 4, "apr": 4, "may": 5, "june": 6, "jun": 6, "july": 7, "jul": 7,
    "august": 8, "aug": 8, "september": 9, "sep": 9, "sept": 9, "october": 10,
    "oct": 10, "november": 11, "nov": 11, "december": 12, "dec": 12,
}
_MONTH_ALT = "|".join(sorted(_MONTHS, key=len, reverse=True))

_FY_RE = re.compile(r"\bFY\s?(?P<year>20\d{2})\b", re.IGNORECASE)
_QTR_RE = re.compile(r"\bQ(?P<q>[1-4])\s*(?:FY)?\s*(?P<year>20\d{2})\b", re.IGNORECASE)
_DMY_RE = re.compile(
    rf"\b(?P<day>\d{{1,2}})\s+(?P<month>{_MONTH_ALT})\s+(?P<year>20\d{{2}})\b", re.IGNORECASE
)
_MY_RE = re.compile(rf"\b(?P<month>{_MONTH_ALT})\s+(?P<year>20\d{{2}})\b", re.IGNORECASE)
_ISO_RE = re.compile(r"\b(?P<year>20\d{2})-(?P<month>\d{2})(?:-(?P<day>\d{2}))?\b")
_YEAR_RE = re.compile(r"\b(?P<year>20\d{2})\b")


def parse_period(text: str) -> str | None:
    """Canonical period label, or None. Never invents a period for undated text.

    Canonical forms: 'FY2025', 'Q3-2025', '2025-09'. A bare year becomes
    'FY<year>' so a slide saying 2025 and a model column headed FY2025 land in
    the same ledger bucket.
    """
    m = _QTR_RE.search(text)
    if m:
        return f"Q{m.group('q')}-{m.group('year')}"
    m = _FY_RE.search(text)
    if m:
        return f"FY{m.group('year')}"
    m = _DMY_RE.search(text)
    if m:
        return f"{m.group('year')}-{_MONTHS[m.group('month').lower()]:02d}"
    m = _ISO_RE.search(text)
    if m:
        return f"{m.group('year')}-{int(m.group('month')):02d}"
    m = _MY_RE.search(text)
    if m:
        return f"{m.group('year')}-{_MONTHS[m.group('month').lower()]:02d}"
    m = _YEAR_RE.search(text)
    if m:
        return f"FY{m.group('year')}"
    return None


def period_year(period: str | None) -> int | None:
    if not period:
        return None
    m = re.search(r"(20\d{2})", period)
    return int(m.group(1)) if m else None


# --------------------------------------------------------------------------
# display
# --------------------------------------------------------------------------
def fmt_money(value: float | None) -> str:
    if value is None:
        return "Not disclosed"
    a = abs(value)
    if a >= 1e9:
        return f"${value / 1e9:.2f}B".replace(".00B", "B")
    if a >= 1e6:
        return f"${value / 1e6:.2f}M".replace(".00M", "M")
    if a >= 1e3:
        return f"${value / 1e3:.0f}K"
    return f"${value:,.0f}"


def fmt_pct(value: float | None, *, decimals: int = 1) -> str:
    if value is None:
        return "Not disclosed"
    return f"{value * 100:.{decimals}f}%".replace(".0%", "%")


def fmt_months(value: float | None) -> str:
    if value is None:
        return "Not disclosed"
    return f"{value:.1f} months"


def fmt_multiple(value: float | None) -> str:
    if value is None:
        return "Not disclosed"
    return f"{value:.1f}x"


def fmt_count(value: float | None) -> str:
    if value is None:
        return "Not disclosed"
    return f"{value:,.0f}"
