# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Which pictures inside a document are worth embedding.

Text extraction is blind to roughly a fifth of a slide deck -- on one real
corpus, 22% of slides carried under 40 characters of extractable text, and
what was on them was a diagram, a chart or a screenshot. So pictures are
indexed. The question this module answers is *which*, and every filter here
has to be a fact about images rather than a fact about one person's files:
the numbers were chosen against a survey, but a 32x32 picture is furniture on
anybody's machine.

``TestDimensionsWithoutAnImageLibrary`` is the load-bearing one. Pillow is not
a dependency, so the width and height come from parsing two file headers by
hand -- and a wrong answer there silently changes what gets indexed, in a
direction nobody would notice: a misread JPEG either floods the index with
bullet glyphs or drops every diagram in the corpus.
"""

from __future__ import annotations

import struct
import zlib

import pytest

from chief_of_staff.connectors.files_images import (
    MAX_BYTES,
    MIN_EDGE,
    Picture,
    dimensions,
    pictures_for_item,
    worth_embedding,
)


def png(width: int, height: int, *, pad: int = 0) -> bytes:
    """A structurally valid PNG header, which is all the parser reads."""
    ihdr = struct.pack(">II", width, height) + bytes([8, 2, 0, 0, 0])
    chunk = struct.pack(">I", len(ihdr)) + b"IHDR" + ihdr
    chunk += struct.pack(">I", zlib.crc32(b"IHDR" + ihdr))
    return b"\x89PNG\r\n\x1a\n" + chunk + b"\x00" * pad


def jpeg(width: int, height: int, *, pad: int = 0, preamble: bool = True) -> bytes:
    """A JPEG with an APP0 segment before the frame header, as real ones have."""
    out = b"\xff\xd8"
    if preamble:
        app0 = b"JFIF\x00\x01\x02\x00\x00\x01\x00\x01\x00\x00"
        out += b"\xff\xe0" + struct.pack(">H", len(app0) + 2) + app0
    sof = bytes([8]) + struct.pack(">HH", height, width) + bytes([3])
    out += b"\xff\xc0" + struct.pack(">H", len(sof) + 2) + sof
    return out + b"\x00" * pad


class TestDimensionsWithoutAnImageLibrary:
    def test_it_reads_a_png(self):
        assert dimensions(png(1920, 1080)) == (1920, 1080)

    def test_it_reads_a_jpeg(self):
        assert dimensions(jpeg(800, 600)) == (800, 600)

    def test_it_walks_past_earlier_jpeg_segments(self):
        """The frame header is rarely the first segment. A parser that assumed
        it was would read JFIF's version bytes as a picture's size."""
        assert dimensions(jpeg(123, 456, preamble=True)) == (123, 456)

    def test_jpeg_height_comes_before_width(self):
        """The one field order that is easy to get backwards, and which no
        square test image can catch."""
        assert dimensions(jpeg(width=400, height=200)) == (400, 200)

    def test_an_unreadable_header_is_not_guessed_at(self):
        """None means "do not embed". Guessing would hand the encoder
        something it cannot decode, at seven times the cost of a text chunk."""
        for blob in (b"", b"GIF89a", b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff"):
            assert dimensions(blob) is None


class TestWhatIsWorthEmbedding:
    def test_a_diagram_sized_png_is_kept(self):
        assert worth_embedding(png(1280, 720), "png")

    def test_a_bullet_glyph_is_not(self):
        """Dimensions, not bytes. A decorative gradient can out-weigh a
        photograph of a whiteboard, so bytes measure compression rather than
        whether anything is depicted."""
        assert not worth_embedding(png(16, 16, pad=200_000), "png")

    def test_a_banner_thinner_than_the_minimum_is_not(self):
        """`min(width, height)`, so a 2000x20 rule is excluded on its height.
        A rule is wide and says nothing."""
        assert not worth_embedding(png(2000, MIN_EDGE - 1), "png")

    def test_a_format_the_encoder_cannot_read_is_refused(self):
        """A real corpus held jp2, wmf and gif. A vector metafile has no
        pixels to send at all."""
        for extension in ("jp2", "wmf", "emf", "gif", "svg"):
            assert not worth_embedding(png(900, 900), extension)

    def test_the_extension_may_carry_a_dot(self):
        """pypdf reports image names as filenames, python-pptx reports bare
        extensions. Both reach the same filter."""
        assert worth_embedding(png(900, 900), ".png")

    def test_a_photograph_at_full_camera_resolution_is_refused(self):
        assert not worth_embedding(png(4000, 3000, pad=MAX_BYTES + 1), "png")

    def test_a_png_header_that_lies_is_refused(self):
        """Claiming to be a PNG is not the same as being one."""
        assert not worth_embedding(b"\x89PNG\r\n\x1a\n" + b"\x00" * 50, "png")


class TestTheItemKeyIsParsedSafely:
    def test_a_windows_path_survives_its_colons(self):
        """The bug a plain `split(":")` would have: `C:\\Users\\...` contains a
        colon, so an unbounded split truncates the path at the drive letter --
        and `C` resolves relative to the working directory, which exists about
        as often as it does not.
        """
        import chief_of_staff.connectors.files_images as module

        seen: list[tuple[str, str]] = []
        original = module.pictures_of
        module.pictures_of = lambda path, kind: seen.append((str(path), kind)) or []
        try:
            pictures_for_item(
                type("P", (), {"item_key": r"files:pptx:C:\Users\me\A Deck.pptx"})()
            )
        finally:
            module.pictures_of = original
        assert seen == [(r"C:\Users\me\A Deck.pptx", "pptx")]

    def test_an_item_from_another_source_has_no_pictures(self):
        assert pictures_for_item(type("P", (), {"item_key": "outlook_mail:message:x"})()) == []

    def test_something_without_a_key_is_not_an_error(self):
        """The indexer hands this every pending item, including mail."""
        assert pictures_for_item(object()) == []
        assert pictures_for_item(type("P", (), {"item_key": ""})()) == []


class TestPicture:
    def test_the_ordinal_is_position_among_kept_pictures(self):
        """Not position in the document. The ordinal becomes a chunk index, so
        it has to stay stable; numbering by raw position would renumber every
        later picture when one earlier one changes size past a threshold."""
        picture = Picture(loc="slide 7", data=b"x", ordinal=3)
        assert (picture.loc, picture.ordinal) == ("slide 7", 3)

    def test_it_is_frozen(self):
        with pytest.raises(AttributeError):
            Picture(loc="slide 1", data=b"x", ordinal=0).ordinal = 1  # type: ignore[misc]
