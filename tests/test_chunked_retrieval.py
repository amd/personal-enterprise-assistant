# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Chunked embeddings, and the two ways chunking can make retrieval worse.

Migration 006 stored one vector per item and justified it: items here are
"short enough to embed whole". Measured against the real corpus that was false
for 68% of mail and 72% of GitHub items -- only 34% of the stored characters
reached the index -- and true for Teams, whose median message is 69 characters.
So the fix had to be adaptive, and these tests pin both halves of that.

``TestShortItemsAreUntouched`` is the half that protects 006's actual
objection: chunking "would turn one item into several hits that all mean the
same thing". For a two-line Teams message that is still true, so those must
still produce exactly one vector.

``TestOneItemCannotFloodTheResults`` is the failure chunking introduces. Rows
are chunks now, so the fourteen best-scoring rows can all belong to one mail.
Taking the top `limit` *rows* would return one item where ten were asked for --
a regression invisible in any test written before chunking existed, because
every item had exactly one row.
"""

from __future__ import annotations

import numpy as np
import pytest

from chief_of_staff.search import build
from chief_of_staff.search.indexer import EMBED_CHARS, chunks_for, index_vectors
from chief_of_staff.search.vector import _best_per_item
from chief_of_staff.storage.db import connect
from chief_of_staff.storage.migrate import migrate
from chief_of_staff.storage.vectors_repo import ItemVectorsRepo

MODEL = "toy"
DIM = 4


@pytest.fixture
def db(tmp_path):
    return _fresh(tmp_path)


def _fresh(tmp_path):
    conn = connect(tmp_path / "cos.db")
    migrate(conn)
    return conn


def add(conn, key, title, body, *, source="outlook_mail"):
    conn.execute(
        """
        INSERT INTO items (item_key, source, kind, external_id, cluster_key, title,
                           body, content_hash, first_seen_run, last_seen_run, last_seen_at)
        VALUES (?, ?, 'mail', ?, ?, ?, ?, ?, 'r1', 'r1', '2026-09-29T00:00:00Z')
        """,
        (key, source, key, key, title, body, f"hash-{key}"),
    )


def embedder(dim=DIM):
    return lambda texts: [[1.0] * dim for _ in texts]


class TestShortItemsAreUntouched:
    def test_a_teams_message_is_one_vector(self, db):
        """006's objection, kept true. Median Teams message is 69 chars."""
        add(db, "t1", "Chat with X", "ok sounds good", source="teams")
        index_vectors(db, embedder(), MODEL)

        rows = db.execute("SELECT chunk_index FROM item_vectors WHERE item_key='t1'").fetchall()
        assert [r["chunk_index"] for r in rows] == [0]

    def test_a_long_mail_is_several(self, db):
        add(db, "m1", "Subject", "word " * 4000)
        index_vectors(db, embedder(), MODEL)

        count = db.execute(
            "SELECT COUNT(*) n FROM item_vectors WHERE item_key='m1'"
        ).fetchone()["n"]
        assert count > 1


class TestCoverageCountsItems:
    def test_a_multi_chunk_item_counts_once(self, db):
        """Otherwise status reads '2,250 of 1,161 embedded'."""
        add(db, "m1", "Subject", "word " * 4000)
        add(db, "t1", "Chat", "short", source="teams")
        index_vectors(db, embedder(), MODEL)

        current, total = ItemVectorsRepo(db).coverage(MODEL)
        assert (current, total) == (2, 2)
        assert ItemVectorsRepo(db).chunk_count(MODEL) > 2


class TestRewritingAnItemLeavesNoOrphans:
    def test_shrinking_an_item_drops_its_extra_chunks(self, db):
        """The bug a per-row upsert would have: twelve orphan vectors of
        deleted text, still matching queries, with the item marked current."""
        add(db, "m1", "Subject", "word " * 4000)
        index_vectors(db, embedder(), MODEL)
        before = ItemVectorsRepo(db).chunk_count(MODEL)
        assert before > 1

        db.execute("UPDATE items SET body = 'tiny', content_hash = 'moved' WHERE item_key='m1'")
        index_vectors(db, embedder(), MODEL)

        assert ItemVectorsRepo(db).chunk_count(MODEL) == 1


class TestPendingCountsItemsNotChunks:
    def test_a_multi_chunk_item_is_pending_once(self, db):
        """The join multiplied: a six-chunk mail came back six times.

        That embedded it six times, and put the same item in one batch twice --
        whose second copy restarted chunk numbering at zero and violated
        (item_key, chunk_index). Caught only because an item was re-indexed
        after its chunks existed, which no test did before chunking.
        """
        add(db, "m1", "Subject", "word " * 4000)
        index_vectors(db, embedder(), MODEL)
        assert ItemVectorsRepo(db).chunk_count(MODEL) > 1

        db.execute("UPDATE items SET content_hash = 'moved' WHERE item_key='m1'")
        assert [p.item_key for p in ItemVectorsRepo(db).pending(MODEL)] == ["m1"]

    def test_re_indexing_a_chunked_item_does_not_raise(self, db):
        add(db, "m1", "Subject", "word " * 4000)
        index_vectors(db, embedder(), MODEL)
        db.execute("UPDATE items SET content_hash = 'moved' WHERE item_key='m1'")

        assert index_vectors(db, embedder(), MODEL).embedded == 1

    def test_an_already_current_item_is_not_pending(self, db):
        add(db, "m1", "Subject", "word " * 4000)
        index_vectors(db, embedder(), MODEL)
        assert ItemVectorsRepo(db).pending(MODEL) == []


class TestOneItemCannotFloodTheResults:
    def test_the_best_chunk_represents_its_item(self):
        """Max-pool, not the top rows."""
        keys = ["long", "long", "long", "other"]
        scores = np.array([0.9, 0.8, 0.7, 0.6], dtype=np.float32)

        best = _best_per_item(keys, scores, want=2)
        assert list(best) == ["long", "other"]
        score, position = best["long"]
        assert score == pytest.approx(0.9)
        # The winning *row* comes back too, not just its score. That index is
        # how a hit learns which slide or page it came from; dropping it is
        # what used to make every citation point at the start of the document.
        assert position == 0

    def test_asking_for_two_returns_two_items_not_two_chunks(self):
        keys = ["a"] * 10 + ["b"]
        scores = np.array([0.9] * 10 + [0.1], dtype=np.float32)
        assert len(_best_per_item(keys, scores, want=2)) == 2

    def test_it_stops_once_it_has_enough(self):
        keys = [f"k{i}" for i in range(100)]
        scores = np.linspace(1.0, 0.0, 100, dtype=np.float32)
        assert len(_best_per_item(keys, scores, want=3)) == 3

    def test_a_long_item_does_not_crowd_out_a_short_one(self, db):
        """End to end through the real backend, not just the helper."""
        add(db, "long", "Subject", "word " * 4000)
        add(db, "short", "Chat", "brief note", source="teams")
        index_vectors(db, embedder(), MODEL)

        backend = build("vector", embed=embedder(), model=MODEL)
        hits = backend.search(db, "anything", 5)
        assert sorted(h.item_key for h in hits) == ["long", "short"]


class TestTheBatcherNeverSplitsAnItem:
    def test_an_items_chunks_are_written_together(self, tmp_path):
        """put_many deletes an item's chunks before inserting, so splitting an
        item across two calls would leave only the last chunk."""
        conn = _fresh(tmp_path)
        for i in range(4):
            add(conn, f"m{i}", f"Subject {i}", "word " * 4000)

        # A batch budget far smaller than one item's chunk count.
        index_vectors(conn, embedder(), MODEL, batch_size=2)

        for i in range(4):
            count = conn.execute(
                "SELECT COUNT(*) n FROM item_vectors WHERE item_key = ?", (f"m{i}",)
            ).fetchone()["n"]
            assert count == len(chunks_for(f"Subject {i}", "word " * 4000))


class TestChunkBudget:
    def test_nothing_sent_to_the_server_exceeds_the_budget(self):
        """The budget is what `cos lemonade embed-setup` makes room for."""
        for body in ("word " * 8000, "x" * 30_000, "para\n\n" * 2000):
            assert all(len(c) <= EMBED_CHARS for c in chunks_for("Title", body))
