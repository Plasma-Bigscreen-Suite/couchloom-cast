"""Side-by-side sheets: the design reference on the left, the rendered screen on the right.

    python tools/compare.py SCREENS_DIR REFERENCE_DIR OUT_DIR

Pairs files by name (T02-receiver-home.png with T02-receiver-home.png), scales both to half size
and labels them. Needs Pillow (a test tool, not a dependency of the app).
"""

from __future__ import annotations

import sys
from pathlib import Path


def sheet(reference: Path, rendered: Path, out: Path) -> None:
    from PIL import Image, ImageDraw

    width, height, band = 960, 540, 36
    canvas = Image.new("RGB", (width * 2 + 12, height + band), (12, 17, 24))
    draw = ImageDraw.Draw(canvas)
    for column, (label, path) in enumerate((("Reference", reference), ("Couchloom Cast TV", rendered))):
        picture = Image.open(path).convert("RGB").resize((width, height), Image.LANCZOS)
        x = column * (width + 12)
        canvas.paste(picture, (x, band))
        draw.text((x + 12, 10), f"{label}: {path.name}", fill=(245, 248, 250))
    out.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(out, optimize=True)


def main(argv: list[str]) -> int:
    screens, references, out = (Path(a) for a in argv[:3])
    missing = 0
    for rendered in sorted(screens.glob("T*.png")):
        reference = references / rendered.name
        if not reference.is_file():
            missing += 1
            continue
        sheet(reference, rendered, out / rendered.name)
        print(out / rendered.name)
    return 1 if missing else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
