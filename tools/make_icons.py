"""Generate the favicon set from the TEN Capital circle mark.

Run after replacing `webapp/static/logo.png`:

    python tools/make_icons.py [path/to/source.png]

Everything under webapp/static is derived from that one source, so the icons
cannot drift from the brand asset.
"""

from __future__ import annotations

import sys
from pathlib import Path

from PIL import Image

REPO = Path(__file__).resolve().parent.parent
STATIC = REPO / "webapp" / "static"
DEFAULT_SOURCE = STATIC / "logo.png"

# iOS ignores alpha on the home-screen icon and composites onto black, which
# would swallow the dark parts of the mark. Flatten onto the brand navy.
APPLE_BACKGROUND = (11, 21, 38, 255)  # --navy-950

PNG_SIZES = [
    (16, "favicon-16x16.png"),
    (32, "favicon-32x32.png"),
    (180, "apple-touch-icon.png"),
    (192, "icon-192.png"),
    (512, "icon-512.png"),
]
ICO_SIZES = [(16, 16), (32, 32), (48, 48)]


def build(source: Path) -> list[Path]:
    if not source.exists():
        raise SystemExit(f"source icon not found: {source}")

    src = Image.open(source).convert("RGBA")
    if src.width != src.height:
        print(f"warning: source is {src.size}, not square; it will be squashed")

    STATIC.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []

    if source.resolve() != DEFAULT_SOURCE.resolve():
        src.save(DEFAULT_SOURCE, optimize=True)
        written.append(DEFAULT_SOURCE)

    for size, name in PNG_SIZES:
        img = src.resize((size, size), Image.LANCZOS)
        if name == "apple-touch-icon.png":
            flat = Image.new("RGBA", img.size, APPLE_BACKGROUND)
            flat.alpha_composite(img)
            img = flat.convert("RGB")
        path = STATIC / name
        img.save(path, optimize=True)
        written.append(path)

    ico = STATIC / "favicon.ico"
    src.resize((48, 48), Image.LANCZOS).save(ico, format="ICO", sizes=ICO_SIZES)
    written.append(ico)
    return written


def main() -> None:
    source = Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_SOURCE
    for path in build(source):
        print(f"  {path.relative_to(REPO)}  {path.stat().st_size:,} B")


if __name__ == "__main__":
    main()
