# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Pictures embedded in documents, and which of them are worth a vector.

Text extraction is blind to roughly a fifth of a slide deck. Measured on one
real corpus: 22% of slides and 15% of PDF pages carry under 40 characters of
extractable text, and what is on them is an architecture diagram, a chart or a
screenshot -- which is most of what a deck is *for*. A question about the
routing architecture cannot reach the slide that draws it.

Pictures are read **at index time, never stored**. The same corpus held 638 MB
of embedded images across 5,795 pictures, which is an order of magnitude more
than the extracted text of every document in it; a `BLOB` column would make the
database mostly pictures nobody queries. Re-opening the file costs one read of
something the crawler already decided had changed.

Everything here is bounded by a property of *images*, not by a property of any
one corpus. The numbers below came from a survey, but each one answers a
question that has a defensible answer regardless of whose documents they are:
a 32x32 picture cannot be a diagram on anyone's machine, and a deck with 800
pictures should not be allowed to drown a query on anyone's machine either.
"""

from __future__ import annotations

import struct
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

#: What the vision encoder reads. Deliberately an allowlist: a survey of one
#: real corpus found jp2, wmf and gif alongside png and jpeg, and handing an
#: encoder a format it cannot decode wastes a request that costs seven times a
#: text chunk. Vector formats (wmf, emf) are excluded on principle rather than
#: on measurement -- they are line art rendered by the document, and there are
#: no pixels here to send.
READABLE = frozenset({"png", "jpg", "jpeg"})

#: Smaller than this in either direction and a picture is furniture: a bullet
#: glyph, a rule, a logo fragment, a gradient swatch. Expressed in **pixels**
#: rather than bytes on purpose -- bytes measure compression, and a photograph
#: of a whiteboard can compress smaller than a decorative gradient. 64px is
#: below any diagram, chart or screenshot that a human could read.
MIN_EDGE = 64

#: A single picture larger than this is a scan or a photograph at full camera
#: resolution. Sent as-is it dominates a batch; the encoder downsamples to its
#: own input size anyway, so the bytes past this point buy nothing.
MAX_BYTES = 4_000_000

#: Pictures per document. The reason is the same as `search.vector.DOC_STEP`:
#: one deck in a surveyed corpus held 806 pictures, which is more vectors than
#: most *documents* contribute, and a single file that can place 800 candidates
#: in front of every query is a file that decides what the index is about.
#: Taken in document order, so a deck's early slides -- which is where its
#: argument is -- are the ones that survive.
MAX_PER_DOCUMENT = 40


@dataclass(frozen=True, slots=True)
class Picture:
    """One embeddable image, and where in the document it came from."""

    #: Display-ready, matching the text extractor's markers: "slide 7", "page 3".
    loc: str
    data: bytes
    #: Position among this document's *kept* pictures, which is what gives the
    #: vector a stable chunk index across re-indexing passes.
    ordinal: int


def _png_size(blob: bytes) -> tuple[int, int] | None:
    """Width and height from a PNG's IHDR, which is always the first chunk."""
    if len(blob) < 24 or blob[:8] != b"\x89PNG\r\n\x1a\n":
        return None
    width, height = struct.unpack(">II", blob[16:24])
    return int(width), int(height)


def _jpeg_size(blob: bytes) -> tuple[int, int] | None:
    """Width and height from a JPEG's first frame header.

    Walks the segment chain rather than scanning for a magic byte pair: `0xFF`
    occurs constantly inside entropy-coded data, so a scan finds a marker in
    the middle of the image and reads two arbitrary numbers as dimensions.
    """
    if len(blob) < 4 or blob[:2] != b"\xff\xd8":
        return None
    index = 2
    while index + 9 < len(blob):
        if blob[index] != 0xFF:
            return None
        marker = blob[index + 1]
        # SOF0..SOF15, excluding the four that are not frame headers.
        if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
            height, width = struct.unpack(">HH", blob[index + 5 : index + 9])
            return int(width), int(height)
        if marker in (0xD8, 0xD9) or 0xD0 <= marker <= 0xD7:
            index += 2
            continue
        length = struct.unpack(">H", blob[index + 2 : index + 4])[0]
        if length < 2:
            return None
        index += 2 + length
    return None


def dimensions(blob: bytes) -> tuple[int, int] | None:
    """Pixel size, read from the header alone.

    No image library. Pillow is not a dependency and would be a heavy one to
    add for two integers that both formats put in a fixed place. Returns None
    when the header is not one we can read, and the caller treats that as "do
    not embed" -- guessing would send the encoder something it cannot decode.
    """
    return _png_size(blob) or _jpeg_size(blob)


def worth_embedding(blob: bytes, extension: str) -> bool:
    """Whether this picture could carry meaning a query might ask for."""
    if extension.lower().lstrip(".") not in READABLE:
        return False
    if not blob or len(blob) > MAX_BYTES:
        return False
    size = dimensions(blob)
    if size is None:
        return False
    return min(size) >= MIN_EDGE


def from_pptx(path: Path) -> Iterator[tuple[str, bytes, str]]:
    """``(loc, bytes, extension)`` for every picture on every slide."""
    from pptx import Presentation

    for number, slide in enumerate(Presentation(str(path)).slides, start=1):
        for shape in slide.shapes:
            try:
                image = shape.image
            except (AttributeError, ValueError):
                # A picture *placeholder* with nothing dropped into it. Common
                # in template slides and not an error.
                continue
            yield f"slide {number}", image.blob, image.ext


def from_pdf(path: Path) -> Iterator[tuple[str, bytes, str]]:
    """``(loc, bytes, extension)`` for every embedded image in every page.

    Embedded images only. A *page* rendered to a bitmap would also catch
    diagrams drawn as vector operations, which is the other half of the
    problem, but rendering needs a native engine (pymupdf or pdfium) and this
    needs none.
    """
    from pypdf import PdfReader

    for number, page in enumerate(PdfReader(str(path)).pages, start=1):
        try:
            images = list(page.images)
        except Exception:  # noqa: S112 -- see below
            # pypdf raises a wide range of things on a malformed image stream.
            # Nothing is logged on purpose: a corrupt page is ordinary in a
            # corpus of real PDFs (one survey hit it on dozens), and a line per
            # occurrence would bury the index pass's actual output. One bad
            # page must not cost the other forty.
            continue
        for image in images:
            try:
                yield f"page {number}", image.data, Path(image.name).suffix
            except Exception:  # noqa: S112 -- same reasoning as the page above
                continue


def pictures_for_item(item: object) -> list[Picture]:
    """Pictures for a pending item, or none if it is not a local document.

    The indexer calls this through a plain callable and never imports this
    module, which is what keeps it from learning that a `files` item key
    encodes a path. Parsing that key here is not a leak: this module *is* the
    files connector, and the format is its own.

    Takes `object` rather than `Pending` so that `search.indexer` does not
    have to import from `connectors` to describe its own parameter -- the only
    field read is `item_key`, and anything without one is simply not ours.
    """
    key = str(getattr(item, "item_key", "") or "")
    # "<source>:<kind>:<rest>". Split three ways: a Windows path contains
    # colons, and splitting on all of them truncates at the drive letter --
    # which resolves to a relative path that happens to exist about as often
    # as it does not.
    parts = key.split(":", 2)
    if len(parts) != 3:
        return []
    source, kind, rest = parts

    if source == "files":
        # The key holds the path itself.
        return pictures_of(Path(rest), kind)

    if source == "shared":
        # The key holds a Graph id, and the bytes are in the download cache --
        # which is the reason that cache exists at all. A shared document that
        # has not been downloaded, or whose cached copy has been pruned, has
        # no pictures rather than being an error: its text is already indexed,
        # and the next fetch will bring the file back.
        from ..config import get_settings
        from .shared_cache import cached_path

        try:
            path = cached_path(Path(get_settings().data_dir), rest, kind)
        except Exception:
            return []
        return pictures_of(path, kind)

    return []


def pictures_of(path: Path, kind: str) -> list[Picture]:
    """The pictures worth embedding from one document, in document order.

    Never raises. A document whose pictures cannot be read still has its text
    indexed, and the whole pass must not stop for it -- the same reasoning that
    makes `Connector.fetch` unable to raise. One surveyed corpus had nine
    documents whose containers `python-pptx` refuses to open at all while their
    text had extracted fine through another path.
    """
    readers = {"pptx": from_pptx, "pdf": from_pdf}
    reader = readers.get(kind)
    if reader is None or not path.is_file():
        return []

    kept: list[Picture] = []
    try:
        for loc, blob, extension in reader(path):
            if len(kept) >= MAX_PER_DOCUMENT:
                break
            if worth_embedding(blob, extension):
                kept.append(Picture(loc=loc, data=blob, ordinal=len(kept)))
    except Exception:
        # Deliberately broad, and deliberately silent about the kind: a
        # corrupt zip, a truncated stream and an unsupported container all
        # have the same correct answer here, which is "this document has no
        # pictures we can use".
        return kept
    return kept
