"""Deterministic arithmetic: normalization, figure harvesting, metrics, conflicts."""

from __future__ import annotations

from pathlib import Path

import pytest

from ic_onepager.compute.captable import compute_cap_table, parse_cap_table
from ic_onepager.compute.consistency import ClaimLedger, detect_all, detect_metric_conflicts
from ic_onepager.compute.metrics import compute_metrics, ltv_cac, runway
from ic_onepager.compute.pipeline import compute_all
from ic_onepager.extract.figures import Figure, harvest
from ic_onepager.extract.normalize import (
    fmt_money,
    parse_money,
    parse_percent,
    parse_period,
    parse_scaled_number,
)
from ic_onepager.ingest.index import ExtractedTable, ExtractionIndex, Page, SourceDocument
from ic_onepager.ingest.router import build_index

FIXTURES = Path(__file__).parent / "fixtures"


def fig(metric, value, unit="usd", period=None, kind="deck", locator="slide 1", file="d.pptx"):
    return Figure(
        metric=metric, value=value, unit=unit, period=period,
        raw_text=f"{metric} {value}", matched_label=metric,
        source_file=file, locator=locator, source_kind=kind,
    )


# --------------------------------------------------------------------------
class TestNormalizeNumbers:
    @pytest.mark.parametrize(
        "text,expected",
        [
            ("$1,200,000", 1_200_000),
            ("$1.2M", 1_200_000),
            ("$410k", 410_000),
            ("$4.1M", 4_100_000),
            ("$9.2 billion", 9_200_000_000),
            ("$500", 500),
        ],
    )
    def test_money_scales(self, text, expected):
        parsed = parse_money(text)
        assert parsed is not None and parsed.value == pytest.approx(expected)

    def test_bare_scaled_number(self):
        assert parse_scaled_number("9.2 billion").value == pytest.approx(9.2e9)

    def test_percent_becomes_fraction(self):
        assert parse_percent("61%").value == pytest.approx(0.61)

    def test_no_number_returns_none(self):
        assert parse_money("no figures here") is None

    @pytest.mark.parametrize(
        "text,expected",
        [
            ("FY2025", "FY2025"),
            ("30 September 2025", "2025-09"),
            ("Q3 2025", "Q3-2025"),
            ("2025-06-30", "2025-06"),
            ("June 2025", "2025-06"),
        ],
    )
    def test_periods(self, text, expected):
        assert parse_period(text) == expected

    def test_undated_text_has_no_period(self):
        assert parse_period("revenue grew a lot") is None

    def test_fmt_money_is_stable(self):
        assert fmt_money(24_000_000) == "$24M"
        assert fmt_money(None) == "Not disclosed"


# --------------------------------------------------------------------------
class TestPositionalAssociation:
    """The label owns the number next to it, not the first number in the line."""

    def _harvest_chunk(self, text: str) -> list[Figure]:
        page = Page(
            source_file="d.pptx", page_number=1, locator="slide 1",
            kind="deck", raw_text=text,
        )
        doc = SourceDocument(path="d", filename="d.pptx", kind="deck", ext=".pptx", pages=[page])
        return harvest(ExtractionIndex([doc]))

    def test_pre_money_is_not_the_raise_amount(self):
        figs = self._harvest_chunk(
            "Raising $6,000,000 on a priced Series A at $24,000,000 pre-money."
        )
        pre = [f for f in figs if f.metric == "pre_money"]
        raise_ = [f for f in figs if f.metric == "raise_target"]
        assert pre and pre[0].value == pytest.approx(24_000_000)
        assert raise_ and raise_[0].value == pytest.approx(6_000_000)

    def test_top3_is_not_the_top_customer_share(self):
        figs = self._harvest_chunk("Largest customer is 11% of revenue; top 3 are 27%.")
        top1 = [f for f in figs if f.metric == "top_customer_pct"]
        top3 = [f for f in figs if f.metric == "top3_customer_pct"]
        assert top1 and top1[0].value == pytest.approx(0.11)
        assert top3 and top3[0].value == pytest.approx(0.27)


# --------------------------------------------------------------------------
class TestRunway:
    def test_runway_is_cash_over_burn(self):
        fact = runway([fig("cash_on_hand", 1_640_000), fig("burn_monthly", 410_000)])
        assert fact.available and fact.value == pytest.approx(4.0)
        assert fact.display == "4.0 months"
        assert len(fact.inputs) == 2

    def test_runway_uses_the_latest_period_not_the_first_row(self):
        """Reading last year's cash against last year's burn hides a short runway."""
        figs = [
            fig("cash_on_hand", 4_100_000, period="FY2024", kind="financial_model"),
            fig("cash_on_hand", 1_640_000, period="FY2025", kind="financial_model"),
            fig("burn_monthly", 340_000, period="FY2024", kind="financial_model"),
            fig("burn_monthly", 410_000, period="FY2025", kind="financial_model"),
        ]
        assert runway(figs).value == pytest.approx(4.0)

    def test_missing_input_is_unavailable_not_zero(self):
        fact = runway([fig("cash_on_hand", 1_000_000)])
        assert not fact.available
        assert fact.value is None
        assert "monthly net burn" in fact.unavailable_reason
        assert fact.display == "Not disclosed"

    def test_zero_burn_does_not_divide(self):
        fact = runway([fig("cash_on_hand", 1e6), fig("burn_monthly", 0)])
        assert not fact.available


class TestDilution:
    def test_dilution_and_post_money(self):
        facts = compute_metrics([fig("raise_target", 6e6), fig("pre_money", 24e6)])
        post = next(f for f in facts if f.key == "post_money")
        dil = next(f for f in facts if f.key == "round_dilution_pct")
        assert post.value == pytest.approx(30e6)
        assert dil.value == pytest.approx(0.20)

    def test_implied_multiple(self):
        facts = compute_metrics(
            [fig("raise_target", 6e6), fig("pre_money", 24e6), fig("arr", 2.4e6)]
        )
        mult = next(f for f in facts if f.key == "implied_revenue_multiple")
        assert mult.value == pytest.approx(10.0)

    def test_no_valuation_means_unavailable(self):
        facts = compute_metrics([fig("raise_target", 6e6)])
        dil = next(f for f in facts if f.key == "round_dilution_pct")
        assert not dil.available and "pre-money" in dil.unavailable_reason


class TestLtvCac:
    def test_ratio_from_components(self):
        fact = ltv_cac([fig("ltv", 30_000), fig("cac", 8_900)])
        assert fact.value == pytest.approx(30_000 / 8_900)

    def test_stated_ratio_contradicting_components_is_noted(self):
        fact = ltv_cac(
            [fig("ltv", 30_000), fig("cac", 10_000), fig("ltv_cac_ratio", 9.0, unit="x")]
        )
        assert fact.value == pytest.approx(3.0)
        assert fact.note and "does not match" in fact.note

    def test_unavailable_without_inputs(self):
        fact = ltv_cac([fig("cac", 8_900)])
        assert not fact.available


# --------------------------------------------------------------------------
class TestCapTable:
    def _index_with_cap_table(self, rows):
        table = ExtractedTable(
            source_file="m.xlsx", locator="Cap Table", rows=tuple(rows), title="Cap Table"
        )
        page = Page(
            source_file="m.xlsx", page_number=1, locator="Cap Table", kind="cap_table",
            raw_text=table.as_text(), tables=(table,), text_is_table_serialization=True,
        )
        doc = SourceDocument(path="m", filename="m.xlsx", kind="cap_table", ext=".xlsx", pages=[page])
        return ExtractionIndex([doc])

    def test_ownership_total_and_founder_stake(self):
        index = self._index_with_cap_table([
            ("Holder", "Class", "Shares", "Ownership %"),
            ("Dr. A", "Common", "2400000", "0.24"),
            ("Co-founder (departed)", "Common", "1400000", "0.14"),
            ("SAFE holders (as converted)", "Preferred", "5000000", "0.50"),
            ("Option pool", "Reserved", "1500000", "0.15"),
            ("Total", "", "10300000", "1.03"),
        ])
        facts = compute_cap_table(index, [])
        total = next(f for f in facts if f.key == "ownership_total_pct")
        founder = next(f for f in facts if f.key == "founder_ownership_pct")
        dead = next(f for f in facts if f.key == "dead_equity_pct")
        assert total.value == pytest.approx(1.03)
        assert "does not sum to 100%" in total.note
        assert founder.value == pytest.approx(0.38)
        assert "flag threshold" in founder.note
        assert dead.value == pytest.approx(0.14)

    def test_clean_cap_table_has_no_note(self):
        index = self._index_with_cap_table([
            ("Holder", "Class", "Shares", "Ownership %"),
            ("Founder A", "Common", "3200000", "0.32"),
            ("Founder B", "Common", "2600000", "0.26"),
            ("Seed investors", "Preferred", "2400000", "0.24"),
            ("Option pool", "Reserved", "1200000", "0.12"),
            ("Advisors", "Common", "600000", "0.06"),
            ("Total", "", "10000000", "1.00"),
        ])
        facts = compute_cap_table(index, [])
        total = next(f for f in facts if f.key == "ownership_total_pct")
        assert total.value == pytest.approx(1.0)
        assert total.note is None

    def test_absent_cap_table_is_reported_as_absent(self):
        facts = compute_cap_table(ExtractionIndex([]), [])
        total = next(f for f in facts if f.key == "ownership_total_pct")
        assert not total.available
        assert "no cap table" in total.unavailable_reason


# --------------------------------------------------------------------------
class TestContradictionTypes:
    """The planted conflicts in the adversarial fixture, by type."""

    @pytest.fixture(scope="class")
    def adversarial(self):
        index = build_index(
            FIXTURES / "adversarial" / "kestrel_deck.pptx",
            [FIXTURES / "adversarial" / "kestrel_model.xlsx"],
        )
        return index, compute_all(index)

    def _kinds(self, bundle):
        return {c.kind for c in bundle.contradictions}

    def test_metric_conflict_arr_deck_vs_model(self, adversarial):
        _, bundle = adversarial
        arr = [c for c in bundle.contradictions if c.metric == "arr"]
        assert arr, "deck ARR $4.1M vs model ARR $3.2M was not detected"
        assert "$900K apart" in arr[0].delta
        assert len(arr[0].sources) == 2  # both sides quotable

    def test_ownership_total_conflict(self, adversarial):
        _, bundle = adversarial
        assert "ownership_total" in self._kinds(bundle)

    def test_runway_vs_milestone_conflict(self, adversarial):
        _, bundle = adversarial
        hits = [c for c in bundle.contradictions if c.kind == "runway_vs_milestone"]
        assert hits and "18 months" in hits[0].summary

    def test_raise_vs_use_of_funds_conflict(self, adversarial):
        _, bundle = adversarial
        hits = [c for c in bundle.contradictions if c.kind == "raise_vs_use_of_funds"]
        assert hits and "$900K unaccounted for" in hits[0].delta

    def test_four_distinct_types_detected(self, adversarial):
        _, bundle = adversarial
        assert len(self._kinds(bundle)) >= 4

    def test_every_contradiction_carries_quotable_sources(self, adversarial):
        _, bundle = adversarial
        index, _ = adversarial
        for c in bundle.contradictions:
            assert c.sources, f"{c.kind} has no sources"
            for s in c.sources:
                tier, _ = index.verify(s.quote, s.source_file, s.locator)
                assert tier < 99, f"unverifiable quote in {c.kind}: {s.quote!r}"


class TestNoFalsePositives:
    def test_clean_fixture_has_no_contradictions(self):
        index = build_index(
            FIXTURES / "clean" / "northwind_deck.pptx",
            [FIXTURES / "clean" / "northwind_model.xlsx"],
        )
        bundle = compute_all(index)
        assert bundle.contradictions == [], [c.summary for c in bundle.contradictions]

    def test_clean_fixture_computes_the_expected_headline_numbers(self):
        index = build_index(
            FIXTURES / "clean" / "northwind_deck.pptx",
            [FIXTURES / "clean" / "northwind_model.xlsx"],
        )
        bundle = compute_all(index)
        expected = {
            "runway_months": 17.98,
            "pre_money": 24_000_000,
            "post_money": 30_000_000,
            "round_dilution_pct": 0.20,
            "implied_revenue_multiple": 10.0,
            "top3_customer_pct": 0.27,
            "ownership_total_pct": 1.0,
        }
        for key, value in expected.items():
            fact = bundle.fact(key)
            assert fact is not None and fact.available, f"{key} unavailable"
            assert fact.value == pytest.approx(value, rel=1e-3), key

    def test_messy_fixture_yields_gaps_not_invented_numbers(self):
        index = build_index(FIXTURES / "messy" / "vaneer_deck.pdf")
        bundle = compute_all(index)
        assert bundle.contradictions == []
        assert bundle.available_facts == []
        assert all(f.unavailable_reason for f in bundle.facts)


class TestQuotesAreVerifiable:
    """Every quote the pipeline emits must survive the citation gate.

    Computed-fact inputs and contradiction sources are rendered into the prompt
    as quoted evidence, and the model is invited to cite them. If one of those
    strings is not findable in the index, the gate drops a finding that was
    actually true - so the invariant is checked here, not discovered later.
    """

    @pytest.mark.parametrize("folder,deck,extra", [
        ("clean", "northwind_deck.pptx", ["northwind_model.xlsx"]),
        ("adversarial", "kestrel_deck.pptx", ["kestrel_model.xlsx"]),
    ])
    def test_all_emitted_quotes_resolve(self, folder, deck, extra):
        index = build_index(
            FIXTURES / folder / deck, [FIXTURES / folder / e for e in extra]
        )
        bundle = compute_all(index)
        for fact in bundle.facts:
            for i in fact.inputs:
                tier, _ = index.verify(i.quote, i.source_file, i.locator)
                assert tier < 99, f"{fact.key} input quote unverifiable: {i.quote!r}"
        for c in bundle.contradictions:
            for s in c.sources:
                tier, _ = index.verify(s.quote, s.source_file, s.locator)
                assert tier < 99, f"{c.kind} source quote unverifiable: {s.quote!r}"


class TestDeterminism:
    def test_two_runs_produce_identical_output(self):
        results = []
        for _ in range(2):
            index = build_index(
                FIXTURES / "adversarial" / "kestrel_deck.pptx",
                [FIXTURES / "adversarial" / "kestrel_model.xlsx"],
            )
            bundle = compute_all(index)
            results.append(
                (
                    [(f.key, f.value) for f in bundle.facts],
                    [(c.kind, c.summary) for c in bundle.contradictions],
                )
            )
        assert results[0] == results[1]
