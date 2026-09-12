"""Zip expansion.

The endpoint is public, so an uploaded archive is hostile input until proven
otherwise. Most of these tests are attacks, not happy paths.
"""

from __future__ import annotations

import random
import zipfile
from pathlib import Path

import pytest

from ic_onepager.config import Settings
from ic_onepager.ingest.archive import (
    ArchiveError,
    choose_deck,
    extract_archive,
    is_archive,
)
from ic_onepager.ingest.router import ARCHIVE_EXTS, DOCUMENT_EXTS, SUPPORTED_EXTS

FIXTURES = Path(__file__).parent / "fixtures"
DECK = FIXTURES / "adversarial" / "kestrel_deck.pptx"
MODEL = FIXTURES / "adversarial" / "kestrel_model.xlsx"


def settings(**kw) -> Settings:
    base = dict(ANTHROPIC_API_KEY="k")
    base.update(kw)
    return Settings(**base)


def make_zip(path: Path, entries: dict[str, bytes | Path], compress=zipfile.ZIP_DEFLATED) -> Path:
    with zipfile.ZipFile(path, "w", compress) as z:
        for name, payload in entries.items():
            if isinstance(payload, Path):
                z.write(payload, name)
            else:
                z.writestr(name, payload)
    return path


class TestExtensionSets:
    def test_zip_is_uploadable_but_not_a_document(self):
        assert ".zip" in SUPPORTED_EXTS
        assert ".zip" in ARCHIVE_EXTS
        assert ".zip" not in DOCUMENT_EXTS

    def test_is_archive(self):
        assert is_archive(Path("a.zip")) and is_archive("B.ZIP")
        assert not is_archive(Path("a.pdf"))

    def test_extract_file_refuses_an_archive(self, tmp_path):
        """Archives are expanded upstream; the extractor must never see one."""
        from ic_onepager.ingest.router import UnreadableSource, extract_file

        z = make_zip(tmp_path / "a.zip", {"deck.pptx": DECK})
        with pytest.raises(UnreadableSource, match="expanded before extraction"):
            extract_file(z)


class TestHappyPath:
    def test_documents_are_extracted_and_flattened(self, tmp_path):
        z = make_zip(tmp_path / "a.zip", {
            "Co/deck.pptx": DECK,
            "Co/financials/model.xlsx": MODEL,
        })
        result = extract_archive(z, tmp_path / "out")
        assert sorted(p.name for p in result.files) == ["deck.pptx", "model.xlsx"]
        assert all(p.parent == (tmp_path / "out") for p in result.files)

    def test_unsupported_members_are_skipped_with_a_reason(self, tmp_path):
        z = make_zip(tmp_path / "a.zip", {
            "deck.pptx": DECK,
            "notes.txt": b"hello",
            "logo.png": b"\x89PNG",
        })
        result = extract_archive(z, tmp_path / "out")
        assert [p.name for p in result.files] == ["deck.pptx"]
        assert any("notes.txt" in s and "unsupported" in s for s in result.skipped)

    def test_archive_noise_is_dropped_silently(self, tmp_path):
        """__MACOSX and friends are not a user-facing decision."""
        z = make_zip(tmp_path / "a.zip", {
            "deck.pptx": DECK,
            "__MACOSX/._deck.pptx": b"junk",
            ".DS_Store": b"junk",
            "~$deck.pptx": b"lock file",
        })
        result = extract_archive(z, tmp_path / "out")
        assert [p.name for p in result.files] == ["deck.pptx"]
        assert result.skipped == []

    def test_name_collisions_after_flattening_are_kept_separate(self, tmp_path):
        z = make_zip(tmp_path / "a.zip", {
            "a/deck.pptx": DECK,
            "b/deck.pptx": DECK,
        })
        result = extract_archive(z, tmp_path / "out")
        assert len(result.files) == 2
        assert len({p.name for p in result.files}) == 2

    def test_results_are_ordered_deterministically(self, tmp_path):
        entries = {"z.pptx": DECK, "a.xlsx": MODEL, "m.pdf": FIXTURES / "messy" / "vaneer_deck.pdf"}
        first = [p.name for p in extract_archive(
            make_zip(tmp_path / "1.zip", entries), tmp_path / "o1").files]
        second = [p.name for p in extract_archive(
            make_zip(tmp_path / "2.zip", entries), tmp_path / "o2").files]
        assert first == second == sorted(first)


class TestHostileArchives:
    def test_path_traversal_is_refused(self, tmp_path):
        """Zip slip: a member must never write outside the destination."""
        z = make_zip(tmp_path / "evil.zip", {
            "deck.pptx": DECK,
            "../../escaped.pptx": DECK,
        })
        result = extract_archive(z, tmp_path / "out")
        assert not (tmp_path / "escaped.pptx").exists()
        assert not (tmp_path.parent / "escaped.pptx").exists()
        assert [p.name for p in result.files] == ["deck.pptx"]

    def test_absolute_paths_are_refused(self, tmp_path):
        z = make_zip(tmp_path / "evil.zip", {
            "deck.pptx": DECK,
            "/tmp/absolute.pptx": DECK,
        })
        result = extract_archive(z, tmp_path / "out")
        names = [p.name for p in result.files]
        assert all(p.resolve().is_relative_to((tmp_path / "out").resolve())
                   for p in result.files)
        assert "deck.pptx" in names

    def test_a_zip_bomb_is_refused_on_ratio(self, tmp_path):
        """A highly compressible member is the classic bomb shape."""
        z = make_zip(tmp_path / "bomb.zip", {
            "deck.pptx": DECK,
            "bomb.pdf": b"\0" * (8 * 1024 * 1024),
        })
        result = extract_archive(z, tmp_path / "out", settings=settings())
        assert [p.name for p in result.files] == ["deck.pptx"]
        assert any("expands" in s and "bomb.pdf" in s for s in result.skipped)

    def test_total_expansion_budget_is_enforced(self, tmp_path):
        z = make_zip(tmp_path / "big.zip", {"deck.pptx": DECK, "model.xlsx": MODEL})
        with pytest.raises(ArchiveError, match="expansion budget"):
            # A budget below the real content forces the streaming cap to fire.
            extract_archive(z, tmp_path / "out",
                            settings=settings(IC_ARCHIVE_MAX_TOTAL_MB=0))

    def test_the_budget_is_cumulative_across_members(self, tmp_path):
        """One member may fit; the next must be judged against what is left."""
        # Seeded random bytes: genuinely incompressible, so the ratio check
        # passes and the cumulative budget is what refuses the second member.
        big = random.Random(0).randbytes(700_000)
        z = make_zip(tmp_path / "pair.zip", {
            "deck.pptx": DECK,
            "a.pdf": big,
            "b.pdf": big,
        })
        result = extract_archive(z, tmp_path / "out",
                                 settings=settings(IC_ARCHIVE_MAX_TOTAL_MB=1))
        names = [p.name for p in result.files]
        assert "deck.pptx" in names
        # 1MB budget cannot hold both ~700KB members.
        assert not ("a.pdf" in names and "b.pdf" in names)
        assert any("budget" in s for s in result.skipped)

    def test_extraction_never_writes_outside_the_destination(self, tmp_path):
        """Whatever a member is called, the bytes land in one known directory."""
        z = make_zip(tmp_path / "odd.zip", {
            "deck.pptx": DECK,
            "../../../a.pptx": DECK,
            "/etc/b.pptx": DECK,
            "C:evil.pptx": DECK,
        })
        out = (tmp_path / "out").resolve()
        result = extract_archive(z, out)
        for path in result.files:
            assert path.resolve().is_relative_to(out)
        assert not list(tmp_path.glob("*.pptx"))

    def test_too_many_members_is_refused(self, tmp_path):
        entries = {f"f{i}.pptx": DECK for i in range(6)}
        z = make_zip(tmp_path / "many.zip", entries)
        with pytest.raises(ArchiveError, match="the limit is 3"):
            extract_archive(z, tmp_path / "out",
                            settings=settings(IC_ARCHIVE_MAX_FILES=3))

    def test_nested_archives_are_not_recursed(self, tmp_path):
        inner = make_zip(tmp_path / "inner.zip", {"deck.pptx": DECK})
        z = make_zip(tmp_path / "outer.zip", {"deck.pptx": DECK, "inner.zip": inner})
        result = extract_archive(z, tmp_path / "out")
        assert [p.name for p in result.files] == ["deck.pptx"]
        assert any("nested archives" in s for s in result.skipped)

    def test_a_corrupt_archive_fails_clearly(self, tmp_path):
        bad = tmp_path / "bad.zip"
        bad.write_bytes(b"this is not a zip file at all")
        with pytest.raises(ArchiveError, match="not a readable zip"):
            extract_archive(bad, tmp_path / "out")

    def test_an_archive_with_no_documents_fails_loudly(self, tmp_path):
        """Better to fail than to review an empty document set confidently."""
        z = make_zip(tmp_path / "empty.zip", {"a.txt": b"x", "b.png": b"y"})
        with pytest.raises(ArchiveError, match="no readable documents"):
            extract_archive(z, tmp_path / "out")


class TestDeckSelection:
    def test_a_presentation_beats_a_spreadsheet(self, tmp_path):
        z = make_zip(tmp_path / "a.zip", {"model.xlsx": MODEL, "something.pptx": DECK})
        deck, rest = choose_deck(extract_archive(z, tmp_path / "out").files)
        assert deck.name == "something.pptx"
        assert [p.name for p in rest] == ["model.xlsx"]

    def test_a_deck_named_like_a_deck_wins(self, tmp_path):
        z = make_zip(tmp_path / "a.zip", {
            "appendix.pptx": DECK,
            "pitch_deck.pptx": DECK,
        })
        deck, _ = choose_deck(extract_archive(z, tmp_path / "out").files)
        assert deck.name == "pitch_deck.pptx"

    def test_falls_back_to_a_spreadsheet_when_there_is_no_presentation(self, tmp_path):
        z = make_zip(tmp_path / "a.zip", {"model.xlsx": MODEL})
        deck, rest = choose_deck(extract_archive(z, tmp_path / "out").files)
        assert deck.name == "model.xlsx"
        assert rest == []

    def test_selection_is_deterministic(self, tmp_path):
        entries = {"a.pptx": DECK, "b.pptx": DECK, "c.pdf": FIXTURES / "messy" / "vaneer_deck.pdf"}
        picks = set()
        for i in range(3):
            out = tmp_path / f"o{i}"
            picks.add(choose_deck(
                extract_archive(make_zip(tmp_path / f"{i}.zip", entries), out).files
            )[0].name)
        assert len(picks) == 1


class TestPipelineIntegration:
    def test_a_zip_deck_is_expanded_before_ingestion(self, tmp_path, monkeypatch):
        """run_review must see documents, never the archive."""
        from ic_onepager import pipeline

        seen = {}

        def fake_build_index(deck, supporting, **kw):
            seen["deck"] = Path(deck).name
            seen["supporting"] = sorted(Path(p).name for p in supporting)
            raise pipeline.UnreadableSource("stop: ingestion inputs captured")

        monkeypatch.setattr(pipeline, "build_index", fake_build_index)

        z = make_zip(tmp_path / "bundle.zip", {
            "pitch_deck.pptx": DECK,
            "financials/model.xlsx": MODEL,
        })
        with pytest.raises(pipeline.PipelineError):
            pipeline.run_review(z, out_dir=tmp_path / "out", notify=False)

        assert seen["deck"] == "pitch_deck.pptx"
        assert seen["supporting"] == ["model.xlsx"]

    def test_the_deck_choice_is_reported(self, tmp_path):
        from ic_onepager.pipeline import _expand_archives

        z = make_zip(tmp_path / "bundle.zip", {
            "pitch_deck.pptx": DECK,
            "model.xlsx": MODEL,
        })
        deck, supporting, notes = _expand_archives(
            z, [], out_dir=tmp_path, run_id="test",
            settings=settings(), workdir=tmp_path / "wd",
        )
        assert deck.name == "pitch_deck.pptx"
        assert [p.name for p in supporting] == ["model.xlsx"]
        assert any("treating pitch_deck.pptx as the deck" in n for n in notes)

    def test_a_supporting_archive_is_expanded_too(self, tmp_path):
        from ic_onepager.pipeline import _expand_archives

        extras = make_zip(tmp_path / "extras.zip", {"model.xlsx": MODEL})
        deck, supporting, notes = _expand_archives(
            DECK, [extras], out_dir=tmp_path, run_id="t",
            settings=settings(), workdir=tmp_path / "wd",
        )
        assert deck == DECK
        assert [p.name for p in supporting] == ["model.xlsx"]

    def test_non_archive_inputs_are_untouched(self, tmp_path):
        from ic_onepager.pipeline import _expand_archives

        deck, supporting, notes = _expand_archives(
            DECK, [MODEL], out_dir=tmp_path, run_id="t",
            settings=settings(), workdir=None,
        )
        assert deck == DECK and supporting == [MODEL] and notes == []
