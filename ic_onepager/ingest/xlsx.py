"""Spreadsheet extraction: values and formulas.

Two passes matter here. `data_only=True` gives the cached values an IC actually
reads; the formula pass reveals whether a "projection" is a model or a typed-in
number. A hardcoded cell in a formula column is a finding, so we record it.
"""

from __future__ import annotations

import logging
from pathlib import Path

import openpyxl
from openpyxl.utils import get_column_letter

from .index import ExtractedTable, Page, SourceDocument, SourceKind

log = logging.getLogger(__name__)

MAX_ROWS = 400
MAX_COLS = 40

CAP_TABLE_HINTS = ("cap table", "captable", "ownership", "equity", "shareholder")
MODEL_HINTS = ("model", "forecast", "projection", "p&l", "pnl", "income", "budget", "cash")


def _fmt(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip()


def classify_sheet(sheet_name: str, filename: str) -> SourceKind:
    blob = f"{sheet_name} {filename}".lower()
    if any(h in blob for h in CAP_TABLE_HINTS):
        return "cap_table"
    if any(h in blob for h in MODEL_HINTS):
        return "financial_model"
    return "metrics"


def extract_xlsx(path: Path, *, kind: SourceKind | None = None) -> SourceDocument:
    doc = SourceDocument(
        path=str(path),
        filename=path.name,
        kind=kind or "financial_model",
        ext=path.suffix.lower(),
    )

    values_wb = openpyxl.load_workbook(str(path), data_only=True, read_only=True)
    try:
        formula_wb = openpyxl.load_workbook(str(path), data_only=False, read_only=True)
    except Exception:
        formula_wb = None

    for idx, sheet_name in enumerate(values_wb.sheetnames, start=1):
        vsheet = values_wb[sheet_name]
        fsheet = formula_wb[sheet_name] if formula_wb is not None else None
        sheet_kind = kind or classify_sheet(sheet_name, path.name)

        rows: list[tuple[str, ...]] = []
        text_lines: list[str] = []
        formula_cells = 0
        constant_cells = 0
        hardcodes: list[str] = []

        # Read-only mode yields EmptyCell objects with no .coordinate, so
        # addresses are derived from the row/column index instead.
        vrows = list(vsheet.iter_rows(max_row=MAX_ROWS, max_col=MAX_COLS, values_only=True))
        frows = (
            list(fsheet.iter_rows(max_row=MAX_ROWS, max_col=MAX_COLS, values_only=True))
            if fsheet is not None
            else []
        )

        for r_i, vrow in enumerate(vrows):
            row_no = r_i + 1
            cells = [_fmt(v) for v in vrow]
            if not any(cells):
                continue
            # Trim trailing empties so the table does not carry dead columns.
            while cells and not cells[-1]:
                cells.pop()
            rows.append(tuple(cells))
            text_lines.append(f"{get_column_letter(1)}{row_no}: " + " | ".join(cells))

            if r_i < len(frows):
                frow = frows[r_i]
                row_has_formula = any(
                    isinstance(v, str) and v.startswith("=") for v in frow
                )
                for c_i, fval in enumerate(frow):
                    if isinstance(fval, str) and fval.startswith("="):
                        formula_cells += 1
                    elif isinstance(fval, (int, float)) and not isinstance(fval, bool):
                        constant_cells += 1
                        # A literal sitting inside a formula row is a candidate
                        # hardcode; we record the address, not a verdict.
                        if row_has_formula and len(hardcodes) < 25:
                            hardcodes.append(f"{get_column_letter(c_i + 1)}{row_no}")

        if not rows:
            continue

        table = ExtractedTable(
            source_file=path.name,
            locator=sheet_name,
            rows=tuple(rows),
            title=sheet_name,
        )
        page = Page(
            source_file=path.name,
            page_number=idx,
            locator=sheet_name,
            kind=sheet_kind,
            raw_text="\n".join(text_lines),
            tables=(table,),
            text_is_table_serialization=True,
        )
        doc.pages.append(page)

        if hardcodes:
            doc.extraction_notes.append(
                f"{sheet_name}: {len(hardcodes)} literal value(s) in formula rows "
                f"(possible hardcodes): {', '.join(hardcodes[:10])}"
                + (" ..." if len(hardcodes) > 10 else "")
            )
        if formula_cells == 0 and constant_cells > 20:
            doc.extraction_notes.append(
                f"{sheet_name}: no formulas found across {constant_cells} numeric "
                f"cells - sheet appears to be typed values, not a live model"
            )

    values_wb.close()
    if formula_wb is not None:
        formula_wb.close()
    return doc
