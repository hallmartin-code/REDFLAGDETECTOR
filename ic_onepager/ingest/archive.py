"""Safe expansion of an uploaded .zip into the documents it carries.

An archive from a public endpoint is untrusted input, and zip is a format with
sharp edges. Each of these is handled explicitly rather than left to chance:

  * **Path traversal (zip slip).** A member named `../../etc/passwd` must not
    write outside the destination. Every member is resolved and checked to be
    inside the target directory; absolute paths and drive letters are refused.
  * **Declared sizes lie.** The central directory's `file_size` is attacker
    controlled, so it is used as a first filter only. The real defence is the
    streaming cap: extraction stops the moment a member exceeds its budget.
  * **Zip bombs.** A member that expands far beyond its stored size is refused
    on ratio, which catches the classic highly-compressible payload.
  * **Nesting.** Archives inside archives are skipped, not recursed.

Anything refused is reported by name and reason. A zip that yields nothing
usable fails loudly rather than producing an empty, confident review.
"""

from __future__ import annotations

import logging
import zipfile
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from ..config import Settings, get_settings

log = logging.getLogger(__name__)

ARCHIVE_EXTS = {".zip"}

# Read in chunks so a lying size header cannot force a large allocation.
_CHUNK = 64 * 1024

# Archive noise that carries no analysable content.
_JUNK_DIRS = {"__MACOSX", ".git", ".svn", "node_modules", "__pycache__"}
_JUNK_PREFIXES = ("._", ".DS_Store", "Thumbs.db", "~$")

# Filename hints used to pick the primary deck out of several candidates.
_DECK_HINTS = ("deck", "pitch", "presentation", "overview", "teaser", "memo")


class ArchiveError(RuntimeError):
    """The archive is unusable: unreadable, empty of documents, or hostile."""


@dataclass
class ExtractedArchive:
    files: list[Path] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)  # "name: reason"
    notes: list[str] = field(default_factory=list)

    @property
    def count(self) -> int:
        return len(self.files)


def is_archive(path: Path | str) -> bool:
    return Path(path).suffix.lower() in ARCHIVE_EXTS


def _is_junk(name: str) -> bool:
    parts = PurePosixPath(name.replace("\\", "/")).parts
    if any(p in _JUNK_DIRS for p in parts):
        return True
    leaf = parts[-1] if parts else name
    return leaf.startswith(_JUNK_PREFIXES)


def _safe_destination(name: str, dest_dir: Path) -> Path | None:
    """Resolve a member to a path inside dest_dir, or None if it escapes."""
    raw = name.replace("\\", "/")
    pure = PurePosixPath(raw)
    if pure.is_absolute() or raw.startswith("/"):
        return None
    # Windows drive prefixes ("C:foo") and UNC-ish names are refused outright.
    if len(raw) > 1 and raw[1] == ":":
        return None
    if any(part == ".." for part in pure.parts):
        return None

    # Flatten into a single directory: the archive's own layout carries no
    # meaning for us, and flattening removes a whole class of path surprises.
    leaf = pure.name
    if not leaf:
        return None
    candidate = (dest_dir / leaf).resolve()
    try:
        candidate.relative_to(dest_dir.resolve())
    except ValueError:
        return None
    return candidate


def _unique(path: Path) -> Path:
    """Avoid collisions once the archive's directory structure is flattened."""
    if not path.exists():
        return path
    stem, suffix = path.stem, path.suffix
    for n in range(2, 1000):
        candidate = path.with_name(f"{stem}_{n}{suffix}")
        if not candidate.exists():
            return candidate
    raise ArchiveError(f"too many files named like {path.name}")


def extract_archive(
    archive: Path,
    dest_dir: Path,
    *,
    settings: Settings | None = None,
    supported_exts: set[str] | None = None,
) -> ExtractedArchive:
    settings = settings or get_settings()
    if supported_exts is None:
        from .router import DOCUMENT_EXTS

        supported_exts = DOCUMENT_EXTS

    archive = Path(archive)
    dest_dir = Path(dest_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)

    result = ExtractedArchive()
    budget = settings.archive_max_total_bytes
    written_total = 0

    try:
        zf = zipfile.ZipFile(archive)
    except zipfile.BadZipFile as exc:
        raise ArchiveError(f"{archive.name} is not a readable zip archive ({exc})") from exc

    with zf:
        if zf.testzip() is not None:
            raise ArchiveError(f"{archive.name} contains a corrupt member")

        members = [i for i in zf.infolist() if not i.is_dir()]
        if len(members) > settings.archive_max_files:
            raise ArchiveError(
                f"{archive.name} holds {len(members)} files; the limit is "
                f"{settings.archive_max_files}"
            )

        for info in members:
            name = info.filename

            if _is_junk(name):
                continue  # silently: archive noise is not a user-facing decision

            ext = PurePosixPath(name.replace("\\", "/")).suffix.lower()
            if ext in ARCHIVE_EXTS:
                result.skipped.append(f"{name}: nested archives are not expanded")
                continue
            if ext not in supported_exts:
                result.skipped.append(f"{name}: unsupported type {ext or '(none)'}")
                continue

            destination = _safe_destination(name, dest_dir)
            if destination is None:
                # Refused, and worth saying out loud: this is an attack shape,
                # not a malformed-but-innocent archive.
                log.warning("refusing unsafe archive member %r in %s", name, archive.name)
                result.skipped.append(f"{name}: unsafe path, refused")
                continue

            # First filter on the declared size, which is cheap but untrusted.
            if info.file_size > budget - written_total:
                result.skipped.append(
                    f"{name}: declared size would exceed the "
                    f"{settings.archive_max_total_mb}MB expansion budget"
                )
                continue
            if info.compress_size > 0:
                ratio = info.file_size / info.compress_size
                if ratio > settings.archive_max_ratio:
                    log.warning(
                        "refusing %r: expands %.0fx, over the %dx limit",
                        name, ratio, settings.archive_max_ratio,
                    )
                    result.skipped.append(
                        f"{name}: expands {ratio:.0f}x, over the "
                        f"{settings.archive_max_ratio}x limit"
                    )
                    continue

            destination = _unique(destination)
            remaining = budget - written_total
            written = 0
            try:
                with zf.open(info) as src, destination.open("wb") as out:
                    while chunk := src.read(_CHUNK):
                        written += len(chunk)
                        # The real defence: stop on what actually arrives, not
                        # on what the header claimed would arrive.
                        if written > remaining:
                            raise ArchiveError(
                                f"{name} exceeded the "
                                f"{settings.archive_max_total_mb}MB expansion budget "
                                f"while extracting"
                            )
                        out.write(chunk)
            except ArchiveError:
                destination.unlink(missing_ok=True)
                raise
            except Exception as exc:
                destination.unlink(missing_ok=True)
                result.skipped.append(f"{name}: could not be extracted ({exc})")
                continue

            written_total += written
            result.files.append(destination)

    if not result.files:
        detail = f"; skipped: {'; '.join(result.skipped[:5])}" if result.skipped else ""
        raise ArchiveError(
            f"{archive.name} contains no readable documents "
            f"({', '.join(sorted(supported_exts))}){detail}"
        )

    result.files.sort(key=lambda p: p.name.lower())
    result.notes.append(
        f"expanded {archive.name}: {len(result.files)} document(s)"
        + (f", {len(result.skipped)} skipped" if result.skipped else "")
    )
    return result


def choose_deck(files: list[Path]) -> tuple[Path, list[Path]]:
    """Pick the primary deck from an expanded archive.

    Deterministic by construction: a named-like-a-deck presentation beats an
    unnamed one, a shallower path beats a deeper one, a larger file beats a
    smaller one, and the filename breaks any remaining tie. Two runs over the
    same archive therefore choose the same deck.
    """
    if not files:
        raise ArchiveError("no files to choose a deck from")

    from .router import DECK_EXTS

    candidates = [p for p in files if p.suffix.lower() in DECK_EXTS] or list(files)

    def rank(path: Path) -> tuple:
        name = path.name.lower()
        hinted = any(h in name for h in _DECK_HINTS)
        try:
            size = path.stat().st_size
        except OSError:
            size = 0
        return (0 if hinted else 1, len(path.parts), -size, name)

    deck = min(candidates, key=rank)
    return deck, [p for p in files if p != deck]
