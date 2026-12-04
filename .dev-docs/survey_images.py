# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""How many embedded pictures are in the indexed corpus, and how big?

The number decides the design. Images cannot be embedded from what is in the
database -- `items` holds extracted *text* -- so either the bytes are stored
somewhere, or the file is re-opened at index time. Which of those is
reasonable depends entirely on how much there is, and guessing would be
choosing an architecture on a hunch.

Also counts what would be *skipped*: pictures too small to be anything but an
icon or a bullet, and formats the vision encoder cannot read.

    source .dev-docs/branch-env.sh && python -I .dev-docs/survey_images.py
"""

from __future__ import annotations

import sys
from collections import Counter
from pathlib import Path

from chief_of_staff.cli import get_settings
from chief_of_staff.storage.db import connect

for _s in (sys.stdout, sys.stderr):
    _s.reconfigure(encoding="utf-8", errors="replace")

# Below this, a picture is a bullet glyph, a rule, or a logo fragment. Chosen
# as a starting point and reported either side of, so the real cut is a
# measurement rather than this guess.
SMALL_BYTES = 8_000


def pptx_images(path: Path):
    from pptx import Presentation

    for number, slide in enumerate(Presentation(str(path)).slides, start=1):
        for shape in slide.shapes:
            try:
                image = shape.image
            except (AttributeError, ValueError):
                continue  # a placeholder with no picture in it
            yield f"slide {number}", image.ext.lower(), len(image.blob)


def pdf_images(path: Path):
    from pypdf import PdfReader

    for number, page in enumerate(PdfReader(str(path)).pages, start=1):
        try:
            for image in page.images:
                yield f"page {number}", Path(image.name).suffix.lstrip(".").lower(), len(image.data)
        except Exception:
            continue  # a damaged or unsupported image stream


def main() -> None:
    conn = connect(get_settings().db_path)
    rows = conn.execute(
        "SELECT item_key, kind, title FROM items WHERE source = 'files' "
        "AND kind IN ('pptx', 'pdf')"
    ).fetchall()
    print(f"{len(rows)} decks and PDFs indexed\n")

    formats: Counter[str] = Counter()
    total = small = failed = 0
    byte_total = 0
    per_doc: list[tuple[int, str]] = []
    biggest = 0

    for row in rows:
        path = Path(str(row["item_key"]).split(":", 2)[2])
        if not path.is_file():
            continue
        reader = pptx_images if row["kind"] == "pptx" else pdf_images
        count = 0
        try:
            for _loc, ext, size in reader(path):
                total += 1
                count += 1
                formats[ext] += 1
                byte_total += size
                biggest = max(biggest, size)
                if size < SMALL_BYTES:
                    small += 1
        except Exception as exc:
            failed += 1
            print(f"  !! {str(row['title'])[:40]}: {type(exc).__name__}")
        if count:
            per_doc.append((count, str(row["title"])[:46]))

    print(f"pictures        : {total:,} across {len(per_doc)} documents")
    print(f"  under {SMALL_BYTES:,}B : {small:,}  ({small / max(total, 1):.0%}) -- icons, rules, bullets")
    print(f"  worth embedding: {total - small:,}")
    print(f"total bytes     : {byte_total / 1e6:,.1f} MB   (largest {biggest / 1e6:.1f} MB)")
    print(f"unreadable docs : {failed}")
    print(f"formats         : {dict(formats.most_common())}")
    print("\nheaviest documents:")
    for count, title in sorted(per_doc, reverse=True)[:8]:
        print(f"  {count:>4}  {title}")


if __name__ == "__main__":
    main()
