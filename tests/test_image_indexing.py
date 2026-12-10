# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Pictures as vectors beside the text of the same document.

A picture is stored as another chunk of the document it came from, not as an
item of its own. That keeps one document one result -- max-pooling in
``_best_per_item`` already picks whichever chunk matched best, and it should
not matter whether that chunk was a paragraph or a diagram.

Three things have to hold for that to work, and each is a quiet failure if it
does not:

* An image row must be distinguishable from a text row **by index as well as
  by modality**, because `(item_key, chunk_index)` is unique and both count
  from zero.
* The scale that per-modality z-scoring is computed from has to read an
  image's ordinal in its own numbering space, or the image modality has no
  rows to average and silently borrows the text mean -- undoing the one thing
  images needed from ranking.
* A picture must never be given an excerpt. `_excerpt` re-derives text by
  chunk index, so an image row would quote an unrelated passage as though it
  were what matched.
"""

from __future__ import annotations

import numpy as np
import pytest

from chief_of_staff.connectors.files_images import Picture
from chief_of_staff.search import build
from chief_of_staff.search.indexer import IMAGE_CHUNK_BASE, index_vectors
from chief_of_staff.search.vector import DOC_STEP, _sets_scale
from chief_of_staff.storage.db import connect
from chief_of_staff.storage.migrate import migrate

MODEL = "toy"
DIM = 4


@pytest.fixture
def db(tmp_path):
    conn = connect(tmp_path / "cos.db")
    migrate(conn)
    add(conn, "deck", "Roadmap deck", "[slide 1] opening remarks")
    return conn


def add(conn, key, title, body, source="files"):
    conn.execute(
        """
        INSERT INTO items (item_key, source, kind, external_id, cluster_key, title, body,
                           content_hash, first_seen_run, last_seen_run, last_seen_at)
        VALUES (?, ?, 'pptx', ?, ?, ?, ?, ?, 'r1', 'r1', '2026-10-17T00:00:00Z')
        """,
        (key, source, key, key, title, body, f"hash-{key}"),
    )


def embedder(dim=DIM):
    return lambda texts: [[1.0] * dim for _ in texts]


def three_pictures(_item):
    return [Picture(loc=f"slide {n}", data=f"image-{n}".encode(), ordinal=i)
            for i, n in enumerate((4, 9, 12))]


def image_embedder(blobs):
    # A different vector per picture, so a test can tell them apart.
    return [[float(len(b)), 0.0, 0.0, float(i)] for i, b in enumerate(blobs)]


class TestPicturesAreStoredBesideTheText:
    def test_they_are_written_as_image_rows(self, db):
        index_vectors(db, embedder(), MODEL, pictures=three_pictures, embed_images=image_embedder)
        rows = db.execute(
            "SELECT chunk_index, loc, modality FROM item_vectors "
            "WHERE modality = 'image' ORDER BY chunk_index"
        ).fetchall()
        assert [r["loc"] for r in rows] == ["slide 4", "slide 9", "slide 12"]

    def test_their_indexes_cannot_collide_with_text(self, db):
        """`(item_key, chunk_index)` is unique and both start at zero, so a
        shared numbering space makes the first picture of every document a
        constraint violation."""
        index_vectors(db, embedder(), MODEL, pictures=three_pictures, embed_images=image_embedder)
        indexes = [
            r["chunk_index"]
            for r in db.execute(
                "SELECT chunk_index FROM item_vectors WHERE modality='image' ORDER BY chunk_index"
            )
        ]
        assert indexes == [IMAGE_CHUNK_BASE, IMAGE_CHUNK_BASE + 1, IMAGE_CHUNK_BASE + 2]

    def test_the_text_of_the_same_item_survives(self, db):
        """`put_many` deletes an item's rows before inserting, so writing
        pictures in a second call would delete the text written by the first."""
        index_vectors(db, embedder(), MODEL, pictures=three_pictures, embed_images=image_embedder)
        kinds = {
            r["modality"]
            for r in db.execute("SELECT modality FROM item_vectors WHERE item_key='deck'")
        }
        assert kinds == {"text", "image"}

    def test_they_are_counted_separately(self, db):
        outcome = index_vectors(
            db, embedder(), MODEL, pictures=three_pictures, embed_images=image_embedder
        )
        assert outcome.images == 3
        assert outcome.chunks > outcome.images


class TestAPictureIsNeverWorthLosingTheTextFor:
    def test_a_model_that_cannot_see_still_indexes_the_text(self, db):
        def blind(_blobs):
            raise RuntimeError("Failed to tokenize prompt")

        outcome = index_vectors(db, embedder(), MODEL, pictures=three_pictures, embed_images=blind)
        assert outcome.embedded == 1
        assert outcome.images == 0
        assert db.execute("SELECT COUNT(*) n FROM item_vectors").fetchone()["n"] > 0

    def test_an_unreadable_document_still_indexes_the_text(self, db):
        def broken(_item):
            raise OSError("corrupt zip")

        outcome = index_vectors(db, embedder(), MODEL, pictures=broken, embed_images=image_embedder)
        assert outcome.embedded == 1
        assert outcome.images == 0

    def test_a_short_vector_list_is_refused_rather_than_mispaired(self, db):
        """Pairing pictures to vectors by position means a short reply would
        attach picture 3's vector to picture 1 -- a wrong answer rather than a
        missing one."""
        outcome = index_vectors(
            db, embedder(), MODEL, pictures=three_pictures, embed_images=lambda b: [[1.0] * DIM]
        )
        assert outcome.images == 0

    def test_without_a_picture_source_nothing_changes(self, db):
        """The ordinary case for mail and chat: no pictures, no image calls,
        no behaviour change at all."""
        outcome = index_vectors(db, embedder(), MODEL)
        assert outcome.images == 0
        assert outcome.embedded == 1


class TestAPassWithoutPicturesDeletesThem:
    """The trap behind the optional parameter, and why no scheduled job may
    leave it out.

    ``put_many`` deletes every existing row for an item before inserting, so a
    pass that embeds an item's text *without* supplying its pictures removes
    the pictures. The parameter being optional reads like "index text only
    this time"; it actually means "undo image indexing".

    Found by watching real counts rather than by reading: image vectors fell
    from 1,354 to 1,224 while a CLI build was still adding them, because the
    sync scheduler was running its own text-only pass in the background.
    """

    def test_re_indexing_without_a_picture_source_removes_the_images(self, db):
        index_vectors(db, embedder(), MODEL, pictures=three_pictures, embed_images=image_embedder)
        assert self.images(db) == 3

        # The item changes, so it becomes pending again -- exactly what a sync
        # does -- and this pass is given no pictures.
        db.execute("UPDATE items SET content_hash = 'moved' WHERE item_key = 'deck'")
        index_vectors(db, embedder(), MODEL)

        assert self.images(db) == 0, (
            "a text-only pass silently deleted the pictures; every caller that "
            "can re-index an item must supply the picture source"
        )

    def test_supplying_it_keeps_them_across_a_re_index(self, db):
        index_vectors(db, embedder(), MODEL, pictures=three_pictures, embed_images=image_embedder)
        db.execute("UPDATE items SET content_hash = 'moved' WHERE item_key = 'deck'")
        index_vectors(db, embedder(), MODEL, pictures=three_pictures, embed_images=image_embedder)
        assert self.images(db) == 3

    @staticmethod
    def images(conn) -> int:
        return conn.execute(
            "SELECT COUNT(*) n FROM item_vectors WHERE modality = 'image'"
        ).fetchone()["n"]


class TestTheScaleReadsEachModalityInItsOwnSpace:
    def test_an_images_ordinal_is_not_its_stored_index(self):
        """Compared raw, every image exceeds DOC_STEP and is excluded from the
        mean -- leaving the image modality with nothing to average, so it
        borrows the text mean and the modality gap comes back. Silently."""
        modalities = np.array(["text", "image", "image"])
        indexes = [0, IMAGE_CHUNK_BASE, IMAGE_CHUNK_BASE + 1]
        assert list(_sets_scale(indexes, modalities)) == [True, True, True]

    def test_a_long_documents_pictures_still_stop_counting(self):
        """The cap applies to pictures too: a deck's fiftieth image should no
        more set the scale than its fiftieth paragraph."""
        modalities = np.array(["image", "image"])
        indexes = [IMAGE_CHUNK_BASE + DOC_STEP, IMAGE_CHUNK_BASE + DOC_STEP + 1]
        assert list(_sets_scale(indexes, modalities)) == [True, False]


class TestAPictureHitQuotesNothing:
    def test_it_keeps_the_slide_but_has_no_excerpt(self, db):
        """The location is what a reader needs from a picture; an excerpt
        would be text from somewhere else in the document entirely."""
        index_vectors(db, embedder(), MODEL, pictures=three_pictures, embed_images=image_embedder)
        # Query straight at one picture's vector so it wins its item.
        backend = build("vector", embed=lambda t: [[9.0, 0.0, 0.0, 1.0]], model=MODEL)
        [hit] = backend.search(db, "anything", 5)
        assert hit.loc.startswith("slide")
        assert hit.excerpt == ""
