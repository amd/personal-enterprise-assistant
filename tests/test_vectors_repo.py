# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Vector storage, and what makes re-indexing incremental.

The property worth protecting is ``TestStaleness``. Embedding is the expensive
half of indexing, so a pass over an unchanged corpus must embed nothing. The
mechanism is ``content_hash`` stored on the vector: it records what the item
said when it was embedded, so "has this changed?" is answerable without asking
a model. Get it wrong in one direction and every pass re-embeds everything; get
it wrong in the other and edited items keep their stale vectors forever.
"""

from __future__ import annotations

import pytest

from chief_of_staff.search import build
from chief_of_staff.storage.db import connect
from chief_of_staff.storage.migrate import migrate
from chief_of_staff.storage.vectors_repo import ItemVectorsRepo, VectorWrite, pack, unpack

MODEL = "toy-embed"


@pytest.fixture
def repo(tmp_path):
    conn = connect(tmp_path / "cos.db")
    migrate(conn)
    add(conn, "a", "hash-1")
    add(conn, "b", "hash-1")
    return ItemVectorsRepo(conn)


def add(conn, key, content_hash):
    conn.execute(
        """
        INSERT INTO items (item_key, source, kind, external_id, cluster_key, title, body,
                           content_hash, first_seen_run, last_seen_run, last_seen_at)
        VALUES (?, 'outlook_mail', 'mail', ?, ?, ?, 'body', ?, 'r1', 'r1', '2026-09-29T00:00:00Z')
        """,
        (key, key, key, f"title {key}", content_hash),
    )


def pending_keys(repo, model=MODEL):
    return sorted(p.item_key for p in repo.pending(model))


class TestPacking:
    def test_a_vector_survives_the_round_trip(self):
        values = [0.5, -0.25, 0.125]
        assert unpack(pack(values)) == values

    def test_float32_is_the_stored_precision(self):
        """Not an accident to be fixed: float32 halves the storage and costs
        nothing a cosine ranking can detect."""
        [restored] = unpack(pack([0.1]))
        assert restored != 0.1
        assert abs(restored - 0.1) < 1e-7


class TestStaleness:
    def test_an_unembedded_item_is_pending(self, repo):
        assert pending_keys(repo) == ["a", "b"]

    def test_an_embedded_item_is_not(self, repo):
        repo.put_many([VectorWrite("a", "hash-1", [1.0, 0.0])], model=MODEL)
        assert pending_keys(repo) == ["b"]

    def test_changed_content_becomes_pending_again(self, repo):
        """The whole point. The vector still exists; it just no longer
        describes what the item says."""
        repo.put_many([VectorWrite("a", "hash-1", [1.0, 0.0])], model=MODEL)
        repo._conn.execute("UPDATE items SET content_hash = 'hash-2' WHERE item_key = 'a'")
        assert "a" in pending_keys(repo)

    def test_hybrid_search_uses_current_text_while_reembedding_is_pending(self, repo):
        conn = repo._conn
        conn.execute(
            "UPDATE items SET body = 'Thursday', content_hash = 'hash-2' WHERE item_key = 'a'"
        )
        repo.put_many([VectorWrite("a", "hash-2", [1.0, 0.0], loc="slide 7")], model=MODEL)
        search = build("hybrid", embed=lambda text: [[1.0, 0.0]], model=MODEL)

        [before] = search.search(conn, "Thursday", 10)
        assert before.loc == "slide 7"

        conn.execute(
            "UPDATE items SET body = 'Friday', content_hash = 'hash-3' WHERE item_key = 'a'"
        )

        assert search.search(conn, "Thursday", 10) == []
        [after] = search.search(conn, "Friday", 10)
        assert after.body == "Friday"
        assert after.loc == ""

    def test_another_model_has_its_own_coverage(self, repo):
        """Vectors from different models are not interchangeable, so embedding
        under one name leaves the other with nothing."""
        repo.put_many([VectorWrite("a", "hash-1", [1.0, 0.0])], model=MODEL)
        assert pending_keys(repo, "different-model") == ["a", "b"]

    def test_limit_bounds_a_pass(self, repo):
        assert len(repo.pending(MODEL, limit=1)) == 1


class TestStorage:
    def test_re_embedding_replaces_rather_than_duplicates(self, repo):
        repo.put_many([VectorWrite("a", "hash-1", [1.0, 0.0])], model=MODEL)
        repo._conn.execute("UPDATE items SET content_hash = 'hash-2' WHERE item_key = 'a'")
        repo.put_many([VectorWrite("a", "hash-2", [0.0, 1.0])], model=MODEL)
        stored = repo.load(MODEL)
        assert stored.keys == ["a"]
        assert unpack(stored.buffer) == [0.0, 1.0]

    def test_load_returns_empty_rather_than_raising(self, repo):
        """'Nothing embedded yet' is a state the backend reports, not a fault."""
        stored = repo.load(MODEL)
        assert stored.keys == []
        assert stored.buffer == b""
        assert stored.dim == 0

    def test_load_carries_the_location_and_modality_of_each_chunk(self, repo):
        """Ranking needs to know where a chunk came from and what kind it is.

        Both are per *row* and parallel to ``keys``: the whole point is that
        the backend can name the slide a hit came from, which it cannot do if
        the position is only known at write time.
        """
        repo.put_many(
            [
                VectorWrite("a", "hash-1", [1.0, 0.0], chunk_index=0, loc="slide 1"),
                VectorWrite("a", "hash-1", [0.0, 1.0], chunk_index=1, loc="slide 7"),
            ],
            model=MODEL,
        )
        stored = repo.load(MODEL)
        assert stored.locs == ["slide 1", "slide 7"]
        assert stored.chunk_indexes == [0, 1]
        # Defaulted rather than required: everything written before images
        # existed is text, and migration 012 says so for existing rows too.
        assert stored.modalities == ["text", "text"]

    def test_mixed_dimensions_under_one_model_are_refused(self, repo):
        """One model name must mean one geometry. Reshaping anyway would
        compare vectors that share no space and rank the result confidently."""
        repo.put_many([VectorWrite("a", "hash-1", [1.0, 0.0])], model=MODEL)
        repo.put_many([VectorWrite("b", "hash-1", [1.0, 0.0, 0.0])], model=MODEL)
        with pytest.raises(ValueError, match="mixed dimensions"):
            repo.load(MODEL)

    def test_writing_nothing_is_not_an_error(self, repo):
        assert repo.put_many([], model=MODEL) == 0

    def test_a_deleted_item_takes_its_vector_with_it(self, repo):
        repo.put_many([VectorWrite("a", "hash-1", [1.0, 0.0])], model=MODEL)
        repo._conn.execute("DELETE FROM items WHERE item_key = 'a'")
        assert repo.chunk_count(MODEL) == 0


class TestCoverage:
    def test_it_counts_only_current_vectors(self, repo):
        repo.put_many([VectorWrite("a", "hash-1", [1.0])], model=MODEL)
        assert repo.coverage(MODEL) == (1, 2)
        repo._conn.execute("UPDATE items SET content_hash = 'hash-9' WHERE item_key = 'a'")
        assert repo.coverage(MODEL) == (0, 2)
