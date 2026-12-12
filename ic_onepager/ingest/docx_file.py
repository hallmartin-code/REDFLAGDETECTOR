"""Word extraction via python-docx.

A .docx stores no page numbers, so the text is cut at paragraph boundaries into
numbered parts and cited as "part 3". ("section 3" would read as a clause of the
contract.)

The body is walked as XML rather than through `document.paragraphs`, which skips
text inside tracked insertions and content controls. Both are routine in
contracts, and a clause that silently vanished would be reported as undisclosed.
"""

from __future__ import annotations

from pathlib import Path
from typing import Iterator

from docx import Document
from docx.oxml import parse_xml
from docx.oxml.ns import qn

from .index import ExtractedTable, Page, SourceDocument, SourceKind

PART_CHARS = 3000

# Deleted or moved-away text, and the duplicate copy Word keeps of a text box.
_SKIP = {
    qn("w:del"),
    qn("w:moveFrom"),
    "{http://schemas.openxmlformats.org/markup-compatibility/2006}Fallback",
}
_LITERAL = {
    qn("w:tab"): "\t",
    qn("w:br"): "\n",
    qn("w:cr"): "\n",
    qn("w:noBreakHyphen"): "-",
    qn("w:pPr"): "",  # formatting; its tab stops are also named w:tab
}


def _text(el) -> str:
    """Visible text under an element, with tracked changes read as accepted."""
    if el.tag in _SKIP:
        return ""
    if el.tag == qn("w:t"):
        return el.text or ""
    if el.tag in _LITERAL:
        return _LITERAL[el.tag]
    inner = "".join(_text(child) for child in el)
    # Paragraphs nested in a cell or text box must not run together.
    return inner + "\n" if el.tag == qn("w:p") else inner


def _find(el, *tags: str) -> Iterator:
    """Outermost descendants with one of `tags`, in order.

    Looks through wrappers such as content controls, but not inside a match, so
    a nested table stays part of the cell that holds it.
    """
    for child in el:
        if child.tag in _SKIP:
            continue
        if child.tag in tags:
            yield child
        else:
            yield from _find(child, *tags)


def _table_rows(tbl) -> tuple[tuple[str, ...], ...]:
    rows = (
        tuple(" ".join(_text(tc).split()) for tc in _find(tr, qn("w:tc")))
        for tr in _find(tbl, qn("w:tr"))
    )
    return tuple(r for r in rows if any(r))


def _notes(document) -> list[str]:
    """Footnotes and endnotes, which python-docx does not expose."""
    out: list[str] = []
    for rel in document.part.rels.values():
        if rel.is_external or not rel.reltype.endswith(("/footnotes", "/endnotes")):
            continue
        out.extend(_text(note) for note in parse_xml(rel.target_part.blob))
    return out


def extract_docx(path: Path, *, kind: SourceKind = "other") -> SourceDocument:
    document = Document(str(path))
    body = document.element.body
    doc = SourceDocument(
        path=str(path), filename=path.name, kind=kind, ext=path.suffix.lower()
    )

    # Each part is (paragraphs, tables); a block that would overfill one starts
    # the next, so no paragraph or table is ever split.
    parts: list[tuple[list[str], list[tuple[tuple[str, ...], ...]]]] = []
    room = 0

    def part_for(length: int):
        nonlocal room
        if not parts or length > room:
            parts.append(([], []))
            room = PART_CHARS
        room -= length
        return parts[-1]

    def add_text(value: str) -> None:
        value = value.strip()
        if value:
            part_for(len(value))[0].append(value)

    for block in _find(body, qn("w:p"), qn("w:tbl")):
        if block.tag == qn("w:p"):
            add_text(_text(block))
        elif rows := _table_rows(block):
            part_for(sum(len(c) for row in rows for c in row))[1].append(rows)
    for note in _notes(document):
        add_text(note)

    for number, (text, tables) in enumerate(parts, start=1):
        locator = f"part {number}"
        doc.pages.append(
            Page(
                source_file=path.name,
                page_number=number,
                locator=locator,
                kind=kind,
                raw_text="\n".join(text),
                tables=tuple(
                    ExtractedTable(
                        source_file=path.name,
                        locator=locator,
                        rows=rows,
                        title=f"table {i}",
                    )
                    for i, rows in enumerate(tables, start=1)
                ),
            )
        )

    if next(body.iter(qn("w:ins"), qn("w:del")), None) is not None:
        doc.extraction_notes.append(
            "contains unaccepted tracked changes; read as if all were accepted"
        )
    return doc
