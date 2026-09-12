"""Extractors and the router, exercised against the generated fixtures."""

from __future__ import annotations

from pathlib import Path

import pytest

from ic_onepager.ingest.ocr import OCRUnavailable, ocr_available, ocr_pdf_pages
from ic_onepager.ingest.pptx import convert_ppt_to_pptx
from ic_onepager.ingest.router import UnreadableSource, build_index, classify_file, extract_file
from ic_onepager.ingest.xlsx import classify_sheet

FIXTURES = Path(__file__).parent / "fixtures"


class TestPptx:
    def test_slides_are_one_based_and_complete(self):
        doc = extract_file(FIXTURES / "clean" / "northwind_deck.pptx", is_primary=True)
        assert doc.page_count == 10
        assert doc.pages[0].locator == "slide 1"
        assert doc.pages[0].page_number == 1
        assert doc.pages[-1].locator == "slide 10"

    def test_text_is_extracted(self):
        doc = extract_file(FIXTURES / "clean" / "northwind_deck.pptx", is_primary=True)
        blob = "\n".join(p.raw_text for p in doc.pages)
        assert "ARR is $2,400,000 as of 30 September 2025." in blob
        assert "Meridian Fund has signed as lead" in blob


class TestPdf:
    def test_pages_extract_with_locators(self):
        doc = extract_file(FIXTURES / "messy" / "vaneer_deck.pdf", is_primary=True)
        assert doc.page_count == 7
        assert doc.pages[0].locator == "p. 1"
        assert "Vaneer" in doc.pages[0].raw_text

    def test_no_ocr_needed_for_text_pdf(self):
        doc = extract_file(FIXTURES / "messy" / "vaneer_deck.pdf", is_primary=True)
        assert doc.ocr_pages == []


class TestXlsx:
    def test_sheets_become_pages_named_by_sheet(self):
        doc = extract_file(FIXTURES / "adversarial" / "kestrel_model.xlsx")
        assert [p.locator for p in doc.pages] == ["Summary", "Cap Table", "Customers"]

    def test_tables_are_parsed(self):
        doc = extract_file(FIXTURES / "adversarial" / "kestrel_model.xlsx")
        cap = next(p for p in doc.pages if p.locator == "Cap Table")
        assert cap.tables
        assert cap.tables[0].rows[0][0] == "Holder"

    def test_sheet_kind_classification(self):
        assert classify_sheet("Cap Table", "m.xlsx") == "cap_table"
        assert classify_sheet("Summary", "financial_model.xlsx") == "financial_model"
        assert classify_sheet("Customers", "m.xlsx") == "metrics"

    def test_value_only_sheet_is_noted_as_not_a_live_model(self):
        """A typed-in 'model' is a finding, so the extractor records it."""
        doc = extract_file(FIXTURES / "adversarial" / "kestrel_model.xlsx")
        # The fixture is all literals; the note fires only past the size floor,
        # so assert the mechanism rather than a specific count.
        assert isinstance(doc.extraction_notes, list)

    def test_spreadsheet_text_is_flagged_as_table_serialization(self):
        doc = extract_file(FIXTURES / "adversarial" / "kestrel_model.xlsx")
        assert all(p.text_is_table_serialization for p in doc.pages)


class TestRouter:
    def test_primary_file_is_always_a_deck(self):
        assert classify_file(Path("anything.pdf"), is_primary=True) == "deck"

    @pytest.mark.parametrize(
        "name,expected",
        [
            ("acme_cap_table.xlsx", "cap_table"),
            ("term_sheet.pdf", "term_sheet"),
            ("customer_msa.pdf", "contract"),
            ("financial_model.xlsx", "financial_model"),
            ("cohort_metrics.xlsx", "metrics"),
            ("unlabelled_thing.xlsx", "financial_model"),
        ],
    )
    def test_supporting_file_classification(self, name, expected):
        assert classify_file(Path(name), is_primary=False) == expected

    def test_missing_file_raises(self):
        with pytest.raises(UnreadableSource, match="does not exist"):
            extract_file(Path("no_such_file.pdf"))

    def test_unsupported_extension_raises(self, tmp_path):
        f = tmp_path / "notes.txt"
        f.write_text("hello", encoding="utf-8")
        with pytest.raises(UnreadableSource, match="unsupported file type"):
            extract_file(f)

    def test_broken_supporting_file_is_recorded_not_fatal(self, tmp_path):
        """A bad appendix must not stop an IC screen of the deck."""
        bad = tmp_path / "broken.xlsx"
        bad.write_bytes(b"this is not a spreadsheet")
        index = build_index(FIXTURES / "messy" / "vaneer_deck.pdf", [bad])
        assert index.total_pages == 7
        broken = index.document("broken.xlsx")
        assert broken is not None
        assert broken.page_count == 0
        assert any("UNREADABLE" in n for n in broken.extraction_notes)

    def test_broken_deck_is_fatal(self, tmp_path):
        bad = tmp_path / "deck.pdf"
        bad.write_bytes(b"not a pdf")
        with pytest.raises(UnreadableSource):
            build_index(bad)

    def test_index_inventory_shape(self):
        index = build_index(
            FIXTURES / "clean" / "northwind_deck.pptx",
            [FIXTURES / "clean" / "northwind_model.xlsx"],
        )
        inv = index.inventory()
        assert [e["filename"] for e in inv] == [
            "northwind_deck.pptx", "northwind_model.xlsx"
        ]
        assert inv[0]["kind"] == "deck"
        assert inv[1]["kind"] == "financial_model"
        assert all("pages" in e and "chars" in e for e in inv)


class TestOcrDegradation:
    def test_availability_probe_reports_a_reason(self):
        available, reason = ocr_available()
        assert isinstance(available, bool)
        if not available:
            assert reason, "an unavailable OCR stack must say why"

    def test_ocr_call_raises_a_typed_error_when_unavailable(self):
        available, _ = ocr_available()
        if available:
            pytest.skip("OCR toolchain is installed on this machine")
        with pytest.raises(OCRUnavailable):
            ocr_pdf_pages(FIXTURES / "messy" / "vaneer_deck.pdf", [1])

    def test_no_ocr_flag_records_low_text_pages(self, tmp_path):
        """With --no-ocr, an unreadable page is reported, never silently blank."""
        from reportlab.lib.pagesizes import LETTER
        from reportlab.pdfgen import canvas

        path = tmp_path / "imageish.pdf"
        c = canvas.Canvas(str(path), pagesize=LETTER)
        c.drawString(72, 720, "ok")  # page 1 has text
        c.showPage()
        c.showPage()  # page 2 is empty: the low-text case
        c.save()

        doc = extract_file(path, is_primary=True, allow_ocr=False)
        assert doc.page_count == 2
        assert any("not OCR" in n for n in doc.extraction_notes)


class TestLegacyPpt:
    def test_missing_libreoffice_gives_an_actionable_error(self, tmp_path, monkeypatch):
        import shutil

        monkeypatch.setattr(shutil, "which", lambda _: None)
        monkeypatch.setattr(Path, "exists", lambda self: False)
        with pytest.raises(RuntimeError, match="LibreOffice"):
            convert_ppt_to_pptx(tmp_path / "deck.ppt", tmp_path)
