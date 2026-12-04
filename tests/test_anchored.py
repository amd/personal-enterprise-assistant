# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Meaning plus words, and the cutoff that only works because of the sum.

The property worth protecting is in ``TestItKnowsWhenToSayNothing``. Every
other backend here returns a full ten results for "lemon drizzle cake recipe"
against a corpus of work documents, because every backend has a best hit
whether or not any hit is good. Measured on the live branch index:

    backend     coverage    mrr   hits   noise
    fts5           0.603  0.552  0.833    10.0
    vector         0.684  0.708  0.917    10.0
    hybrid         0.721  0.694  1.000    10.0
    anchored       0.753  0.806  1.000     1.5

`noise` is results returned for two questions the corpus cannot answer. It is
the number that cannot be gamed by returning more, which is why it is reported
next to coverage rather than instead of it.

``TestTheCutoffIsRelative`` is the half that makes it possible. An absolute
score threshold cannot work: the scores that separate good from bad move with
the query, so a threshold that trims a lookup guts an open question. Half of
whatever the best hit scored adapts to both.
"""

from __future__ import annotations

import pytest

from chief_of_staff.search import build
from chief_of_staff.search.anchored import strong_count
from chief_of_staff.search.indexer import index_vectors
from chief_of_staff.storage.db import connect
from chief_of_staff.storage.migrate import migrate

MODEL = "toy"


def add(conn, key, title, body, source="files"):
    conn.execute(
        """
        INSERT INTO items (item_key, source, kind, external_id, cluster_key, title, body,
                           content_hash, first_seen_run, last_seen_run, last_seen_at)
        VALUES (?, ?, 'doc', ?, ?, ?, ?, ?, 'r1', 'r1', '2026-10-16T00:00:00Z')
        """,
        (key, source, key, key, title, body, f"hash-{key}"),
    )


def embedder(mapping=None, dim=4):
    """An embedder with a fixed, inspectable geometry.

    Texts are matched by substring to a vector, so a test can say "this
    document means the same as that query" without a model. Anything unmatched
    gets a vector orthogonal to everything else, which is what an unrelated
    document looks like.
    """
    mapping = mapping or {}

    def embed(texts):
        out = []
        for text in texts:
            vector = [0.0] * dim
            vector[3] = 1.0
            for needle, axis in mapping.items():
                if needle.lower() in text.lower():
                    vector = [0.0] * dim
                    vector[axis] = 1.0
                    break
            out.append(vector)
        return out

    return embed


@pytest.fixture
def db(tmp_path):
    conn = connect(tmp_path / "cos.db")
    migrate(conn)
    return conn


class TestItKnowsWhenToSayNothing:
    def test_a_question_the_corpus_cannot_answer_returns_nothing(self, db):
        """The whole reason this backend exists.

        The document is the closest thing in the corpus to the query and will
        be every other backend's confident first result. It shares no word with
        the question, so it is not an answer to it.
        """
        add(db, "d1", "Memory bandwidth", "The ceiling on this part.")
        index_vectors(db, embedder(), MODEL)

        backend = build("anchored", embed=embedder(), model=MODEL)
        assert backend.search(db, "lemon drizzle cake recipe", 10) == []

    def test_one_shared_word_is_not_enough(self, db):
        """Measured, not assumed: "any word at all" let ten results through on
        the real corpus, because one shared word between a four-word question
        and a document is a coincidence a corpus produces constantly."""
        add(db, "d1", "Bandwidth memo", "Nothing about cake here.")
        index_vectors(db, embedder(), MODEL)

        backend = build("anchored", embed=embedder(), model=MODEL)
        assert backend.search(db, "lemon drizzle cake recipe", 10) == []

    def test_two_shared_words_let_it_through(self, db):
        add(db, "d1", "Lemon and cake", "A document about lemon and cake.")
        index_vectors(db, embedder(), MODEL)

        backend = build("anchored", embed=embedder(), model=MODEL)
        assert [h.item_key for h in backend.search(db, "lemon drizzle cake recipe", 10)] == ["d1"]

    def test_a_one_word_query_still_works(self, db):
        """The anchor is `min(2, terms)`, so a single-word search is not made
        impossible by a rule written for four-word ones."""
        add(db, "d1", "Lemonade", "All about lemonade.")
        index_vectors(db, embedder(), MODEL)

        backend = build("anchored", embed=embedder(), model=MODEL)
        assert [h.item_key for h in backend.search(db, "lemonade", 10)] == ["d1"]


class TestTheCutoffIsRelative:
    def test_it_keeps_what_scores_at_least_half_the_best(self):
        assert strong_count([10.0, 6.0, 4.9, 1.0]) == 2

    def test_it_stops_at_the_first_weak_one(self):
        """A prefix, not a filter. The list is sorted, so a hit below the floor
        means everything after it is too -- and taking the floor as a filter
        would let a later tie creep back in."""
        assert strong_count([10.0, 1.0, 9.0]) == 1

    def test_an_all_strong_list_is_kept_whole(self):
        assert strong_count([10.0, 9.0, 8.0]) == 3

    def test_nothing_in_nothing_out(self):
        assert strong_count([]) == 0

    def test_a_zero_top_score_keeps_everything(self):
        """Half of zero is zero, which would cut nothing or everything
        depending on the comparison. Degenerate input, explicit answer."""
        assert strong_count([0.0, 0.0]) == 2

    def test_the_cutoff_adapts_to_the_query(self):
        """The reason it is a ratio. These two lists would need different
        absolute thresholds; the same ratio handles both."""
        assert strong_count([100.0, 60.0, 10.0]) == 2
        assert strong_count([1.0, 0.6, 0.1]) == 2


class TestWordsAndMeaningBothCount:
    def test_a_document_with_every_word_wins_without_a_good_vector(self, db):
        """Words alone qualify at half the query or better. An exact lookup
        usually has no remarkable z -- the document holding your words verbatim
        is not unusual in meaning, just right."""
        add(db, "exact", "Quarterly bandwidth review", "Quarterly bandwidth review.")
        add(db, "vague", "Other", "Unrelated prose.")
        index_vectors(db, embedder({"Other": 0}), MODEL)

        backend = build("anchored", embed=embedder({"Unrelated": 0}), model=MODEL)
        hits = backend.search(db, "quarterly bandwidth review", 10)
        assert [h.item_key for h in hits] == ["exact"]

    def test_the_score_is_reported_not_the_cosine(self, db):
        """`Hit.score` carries the combined score, so a caller can see how far
        ahead the top hit was -- which is what `strong_count` acts on."""
        add(db, "d1", "Bandwidth ceiling", "Bandwidth ceiling discussion.")
        index_vectors(db, embedder(), MODEL)

        backend = build("anchored", embed=embedder(), model=MODEL)
        [hit] = backend.search(db, "bandwidth ceiling", 10)
        assert hit.score > 0
        assert hit.via == "anchored"


class TestItDoesNotLoseThePassage:
    def test_a_hit_keeps_the_location_the_vector_half_found(self, db):
        """Stage 2b's citation chain has to survive the fusion. A hit that
        arrives through a different code path than `VectorBackend.search` must
        still know which slide it came from, or every citation silently
        reverts to the top of the document."""
        add(db, "deck", "Roadmap", "[slide 1] intro\n\n" + "[slide 7] bandwidth ceiling " * 300)
        index_vectors(db, embedder(), MODEL)

        backend = build("anchored", embed=embedder(), model=MODEL)
        [hit] = backend.search(db, "bandwidth ceiling roadmap", 10)
        assert hit.loc.startswith("slide")
        assert hit.excerpt


class TestAnEmptyIndexIsNotAnError:
    def test_no_vectors_still_answers_from_words(self, db):
        """Degrading to the lexical half is right: the words are real evidence
        even with nothing embedded. Raising here would make the agent's search
        tool fail on a fresh install."""
        add(db, "d1", "Bandwidth ceiling", "Bandwidth ceiling discussion.")

        backend = build("anchored", embed=embedder(), model=MODEL)
        assert [h.item_key for h in backend.search(db, "bandwidth ceiling", 10)] == ["d1"]

    def test_an_empty_query_returns_nothing(self, db):
        add(db, "d1", "Anything", "Anything at all.")
        backend = build("anchored", embed=embedder(), model=MODEL)
        assert backend.search(db, "   ", 10) == []


class TestOneThreadCannotTakeTheWholeAnswer:
    """A cluster is a thread: one meeting, one mail chain. Every message in it
    is its own item and they all score alike, so the best thread takes every
    slot unless something stops it.

    Measured on the real corpus before this existed: *"summarise the agent pc
    strategy work"* returned **ten results from one Teams thread** and none of
    the fifteen document clusters the question was about. The largest cluster
    there holds 203 items.
    """

    def add_thread(self, db, cluster, count, title, body):
        for n in range(count):
            key = f"{cluster}-{n}"
            db.execute(
                """
                INSERT INTO items (item_key, source, kind, external_id, cluster_key,
                                   title, body, content_hash, first_seen_run,
                                   last_seen_run, last_seen_at)
                VALUES (?, 'teams', 'message', ?, ?, ?, ?, ?, 'r1', 'r1',
                        '2026-10-16T00:00:00Z')
                """,
                (key, key, cluster, title, body, f"hash-{key}"),
            )

    def test_a_thread_is_capped_so_other_clusters_survive(self, db):
        self.add_thread(db, "thread:big", 8, "Agent PC Strategy", "agent pc strategy work")
        add(db, "doc1", "Agent PC plan", "agent pc strategy work", source="files")
        add(db, "doc2", "Agent PC roadmap", "agent pc strategy work", source="files")
        index_vectors(db, embedder(), MODEL)

        backend = build("anchored", embed=embedder(), model=MODEL)
        hits = backend.search(db, "agent pc strategy work", 10)
        from chief_of_staff.search.anchored import MAX_PER_CLUSTER

        from_thread = [h for h in hits if h.item_key.startswith("thread:big")]
        assert len(from_thread) <= MAX_PER_CLUSTER
        # The documents the question was about are reachable again.
        assert {"doc1", "doc2"} <= {h.item_key for h in hits}

    def test_the_best_of_a_thread_is_what_survives(self, db):
        """Greedy over the sorted list, so a cluster keeps its top entries and
        nothing is promoted past something that outscored it."""
        self.add_thread(db, "thread:big", 6, "Bandwidth", "memory bandwidth ceiling")
        index_vectors(db, embedder(), MODEL)
        backend = build("anchored", embed=embedder(), model=MODEL)
        hits = backend.search(db, "memory bandwidth ceiling", 10)
        scores = [h.score for h in hits]
        assert scores == sorted(scores, reverse=True)

    def test_items_without_a_cluster_are_not_capped_together(self, db):
        """An unknown cluster must not become one bucket that hides all but
        two of everything in it."""
        add(db, "a", "Bandwidth one", "memory bandwidth ceiling", source="files")
        add(db, "b", "Bandwidth two", "memory bandwidth ceiling", source="files")
        add(db, "c", "Bandwidth three", "memory bandwidth ceiling", source="files")
        db.execute("UPDATE items SET cluster_key = ''")
        index_vectors(db, embedder(), MODEL)
        backend = build("anchored", embed=embedder(), model=MODEL)
        assert len(backend.search(db, "memory bandwidth ceiling", 10)) == 3
