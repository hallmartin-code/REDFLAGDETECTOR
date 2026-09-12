"""ExtractionIndex and the normalization policy that the citation gate rests on."""

from __future__ import annotations

import pytest

from ic_onepager.ingest.index import (
    TIER_CASEFOLD,
    TIER_EXACT,
    TIER_NORMALIZED,
    TIER_NOT_FOUND,
    ExtractedTable,
    ExtractionIndex,
    Page,
    SourceDocument,
    normalize_text,
)


def make_page(text: str, **kw) -> Page:
    defaults = dict(
        source_file="deck.pdf", page_number=3, locator="p. 3", kind="deck", raw_text=text
    )
    defaults.update(kw)
    return Page(**defaults)


class TestNormalize:
    def test_collapses_whitespace_runs(self):
        assert normalize_text("a  \n  b\tc") == "a b c"

    def test_folds_smart_punctuation(self):
        assert normalize_text("“team” — it’s fine") == '"team" - it\'s fine'

    def test_folds_ligatures(self):
        assert normalize_text("ﬁve ofﬂine") == "five offline"

    def test_strips_zero_width(self):
        assert normalize_text("AR​R") == "ARR"

    def test_preserves_digits_and_order(self):
        assert normalize_text("$1,200,000 up 41%") == "$1,200,000 up 41%"


class TestMatchTier:
    def test_exact_substring(self):
        page = make_page("ARR is $1.2M as of June.")
        assert page.match_tier("ARR is $1.2M") == TIER_EXACT

    def test_line_wrapped_quote_is_normalized_not_exact(self):
        page = make_page("ARR is $1.2M\nand growing fast.")
        assert page.match_tier("ARR is $1.2M and growing fast.") == TIER_NORMALIZED

    def test_smart_quote_drift_is_normalized(self):
        page = make_page("The “team” is five people.")
        assert page.match_tier('The "team" is five people.') == TIER_NORMALIZED

    def test_case_drift_is_casefold_tier(self):
        page = make_page("ARR is $1.2M")
        assert page.match_tier("arr is $1.2m") == TIER_CASEFOLD

    def test_fabricated_number_is_not_found(self):
        page = make_page("ARR is $1.2M")
        assert page.match_tier("ARR is $9.9M") == TIER_NOT_FOUND

    def test_blank_quote_is_not_found(self):
        assert make_page("anything").match_tier("   ") == TIER_NOT_FOUND

    def test_speaker_notes_are_searchable(self):
        page = make_page("Slide body", notes="Burn is $410k per month.")
        assert page.match_tier("Burn is $410k per month.") == TIER_EXACT

    def test_table_text_is_searchable(self):
        table = ExtractedTable(
            source_file="m.xlsx",
            locator="Cap Table",
            rows=(("Option pool", "Reserved", "1200000", "0.12"),),
        )
        page = make_page("", tables=(table,))
        assert page.match_tier("Option pool | Reserved | 1200000 | 0.12") == TIER_EXACT


class TestIndexSearch:
    @pytest.fixture
    def index(self) -> ExtractionIndex:
        doc = SourceDocument(path="d.pdf", filename="deck.pdf", kind="deck", ext=".pdf")
        doc.pages = [
            make_page("ARR is $4.1M as of June 2025.", page_number=2, locator="slide 2"),
            make_page("Runway is 4 months.", page_number=4, locator="slide 4"),
        ]
        sheet = SourceDocument(path="m.xlsx", filename="m.xlsx", kind="financial_model", ext=".xlsx")
        sheet.pages = [
            make_page(
                "A1: ARR | 3200000",
                source_file="m.xlsx",
                page_number=1,
                locator="Cap Table",
                kind="cap_table",
            )
        ]
        return ExtractionIndex([doc, sheet])

    def test_find_returns_strictest_tier_first(self, index):
        hits = index.find("ARR is $4.1M")
        assert hits and hits[0].tier == TIER_EXACT
        assert hits[0].locator == "slide 2"

    def test_find_scoped_to_source_file(self, index):
        assert index.find("ARR", source_file="m.xlsx")
        assert not index.find("Runway is 4 months.", source_file="m.xlsx")

    def test_verify_accepts_correct_citation(self, index):
        tier, page = index.verify("Runway is 4 months.", "deck.pdf", "slide 4")
        assert tier == TIER_EXACT and page.locator == "slide 4"

    def test_verify_finds_quote_on_a_different_page_when_locator_is_wrong(self, index):
        tier, page = index.verify("Runway is 4 months.", "deck.pdf", "slide 9")
        assert tier == TIER_EXACT
        assert page.locator == "slide 4"  # caller can repair the locator

    def test_verify_rejects_fabricated_quote(self, index):
        tier, page = index.verify("Runway is 22 months.", "deck.pdf", "slide 4")
        assert tier == TIER_NOT_FOUND and page is None

    def test_spreadsheet_cell_locator_resolves_to_its_sheet(self, index):
        tier, page = index.verify("ARR | 3200000", "m.xlsx", "Cap Table!B14")
        assert tier == TIER_EXACT and page.locator == "Cap Table"
