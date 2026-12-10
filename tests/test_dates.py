# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Restricting a search to a window, and why the window is an overlap.

The question that forced this -- *"find me that slide on Hybrid Agentic
Compute Fabric we were working on last week"* -- came back with the right deck
at **rank 8**, behind weekly status briefings that do not contain the word
"fabric". `working`, `last` and `week` were being matched as subject matter.

Measured on the branch index after the split (`.dev-docs/check_dates.py`):

    the sentence as sent today                 rank 8
    subject only, no dates                     rank 3
    subject only, after 2026-10-06             rank 2
    the whole sentence plus the window         rank 2

Both halves earn their place, which is why both are tested: taking the time
words out moves it 8 -> 3, and the window moves it 3 -> 2. The fourth line is
the one that matters for robustness -- a model that adds the dates but forgets
to strip the words still gets rank 2.
"""

from __future__ import annotations

import json

import pytest

from chief_of_staff.search import DateRange, build
from chief_of_staff.search.indexer import index_vectors
from chief_of_staff.storage.db import connect
from chief_of_staff.storage.migrate import migrate

MODEL = "toy"


def add(conn, key, title, body="", *, created="", updated="", occurs=None,
        source="files"):
    conn.execute(
        """
        INSERT INTO items (item_key, source, kind, external_id, cluster_key, title, body,
                           created_at, updated_at, occurs_at,
                           content_hash, first_seen_run, last_seen_run, last_seen_at)
        VALUES (?, ?, 'doc', ?, ?, ?, ?, ?, ?, ?, ?, 'r1', 'r1', '2026-10-16T00:00:00Z')
        """,
        (key, source, key, key, title, body, created or None,
         updated or created or None, occurs, f"hash-{key}"),
    )


@pytest.fixture
def db(tmp_path):
    conn = connect(tmp_path / "cos.db")
    migrate(conn)
    return conn


class TestReadingTheDates:
    def test_no_dates_at_all_is_no_filter(self):
        """``None``, not an empty range, so every caller can skip the work with
        one check rather than reasoning about what an unbounded range means."""
        assert DateRange.parse("", "") is None

    def test_a_bare_date_is_the_whole_of_that_day(self, db):
        """"before the 17th" has to include the 17th. Read as midnight it would
        exclude the entire day the user named, and silently -- they would be
        told the thing does not exist."""
        add(db, "d1", "Deck", created="2026-10-17T14:00:00Z")
        assert DateRange.parse(before="2026-10-17").keys(db) == {"d1"}

    def test_a_date_that_is_not_a_date_is_refused(self):
        """Loudly, because the caller is a language model. A bound that was
        quietly dropped would produce a confident answer about the wrong
        period, which is worse than an error it can read and retry."""
        with pytest.raises(ValueError, match="not a date"):
            DateRange.parse(after="last Tuesday")


class TestAnItemIsInTheWindowIfItsLifeOverlaps:
    """Not "if its date is in the window" -- the columns mean different things
    per source, so picking one would ask a different question of each."""

    def test_a_document_created_long_ago_and_edited_inside_it_is_kept(self, db):
        """The exact shape of the deck behind this stage: created 8 October,
        edited the 12th. A rule on ``created_at`` alone would miss it, and
        "we were working on it last week" is a statement about the edit."""
        add(db, "d1", "Deck", created="2025-02-01T00:00:00Z",
            updated="2026-10-12T21:23:34Z")
        assert DateRange.parse(after="2026-10-06").keys(db) == {"d1"}

    def test_a_document_created_inside_it_and_untouched_since_is_kept(self, db):
        add(db, "d1", "Deck", created="2026-10-08T00:00:00Z")
        assert DateRange.parse(after="2026-10-06").keys(db) == {"d1"}

    def test_a_document_that_finished_before_it_is_dropped(self, db):
        add(db, "d1", "Deck", created="2026-01-21T00:00:00Z")
        assert DateRange.parse(after="2026-10-06").keys(db) == set()

    def test_a_meeting_is_judged_on_when_it_happens(self, db):
        """Calendar is the one source with ``occurs_at``, and for a meeting
        that is the date anybody means."""
        add(db, "e1", "Standup", source="outlook_calendar",
            created="2026-01-01T00:00:00Z", occurs="2026-10-14T09:00:00Z")
        assert DateRange.parse(after="2026-10-06").keys(db) == {"e1"}

    def test_a_missing_column_does_not_erase_the_others(self, db):
        """SQLite's ``max()`` returns NULL if any argument is NULL, so a
        NULL ``occurs_at`` -- which is every non-calendar row -- would wipe out
        both real timestamps and the item would match no window at all. The
        columns are nullable in the shipped schema, so this is the common case
        rather than a corner."""
        add(db, "d1", "Deck", created="2026-10-08T00:00:00Z")
        assert db.execute("SELECT occurs_at FROM items").fetchone()[0] is None
        assert DateRange.parse(after="2026-10-06").keys(db) == {"d1"}

    def test_both_ends_together_bracket_it(self, db):
        add(db, "early", "A", created="2026-09-01T00:00:00Z")
        add(db, "inside", "B", created="2026-10-08T00:00:00Z")
        add(db, "late", "C", created="2026-11-01T00:00:00Z")
        window = DateRange.parse(after="2026-10-06", before="2026-10-12")
        assert window.keys(db) == {"inside"}


def embedder(dim=4):
    """Everything means the same thing, so only the date filter can separate."""

    def embed(texts):
        return [[1.0, 0.0, 0.0, 0.0] for _ in texts]

    return embed


class TestEveryBackendHonoursIt:
    @pytest.fixture
    def corpus(self, db):
        add(db, "old", "Fabric roadmap", "hybrid agentic compute fabric",
            created="2026-01-21T00:00:00Z")
        add(db, "new", "Fabric deck", "hybrid agentic compute fabric",
            created="2026-10-08T00:00:00Z")
        index_vectors(db, embedder(), MODEL)
        return db

    @pytest.mark.parametrize("name", ["like", "fts5"])
    def test_the_keyword_backends_filter(self, corpus, name):
        backend = build(name)
        query = "fabric" if name == "fts5" else "hybrid agentic compute fabric"
        keys = [h.item_key for h in backend.search(corpus, query, 10)]
        assert sorted(keys) == ["new", "old"]
        window = DateRange.parse(after="2026-10-06")
        assert [h.item_key for h in backend.search(corpus, query, 10, dates=window)] == [
            "new"
        ]

    @pytest.mark.parametrize("name", ["vector", "hybrid", "anchored"])
    def test_the_vector_backends_filter(self, corpus, name):
        backend = build(name, embed=embedder(), model=MODEL)
        window = DateRange.parse(after="2026-10-06")
        keys = [h.item_key for h in backend.search(corpus, "fabric", 10, dates=window)]
        assert keys == ["new"]


class TestTheFilterIsAppliedBeforeTheTopNIsTaken:
    def test_asking_for_one_returns_the_best_one_in_the_window(self, db):
        """The reason ``dates`` is part of the backend contract rather than
        something a caller could do to the results.

        Here the out-of-window document is the better match. Filtered
        afterwards, "give me one result" would score it first, then discard it,
        and return nothing -- with no way to ask for the next one. The window
        has to reach the ranker.
        """
        add(db, "old", "Fabric", "hybrid agentic compute fabric mesh",
            created="2026-01-21T00:00:00Z")
        add(db, "new", "Fabric notes", "fabric",
            created="2026-10-08T00:00:00Z")
        index_vectors(db, embedder(), MODEL)

        backend = build("anchored", embed=embedder(), model=MODEL)
        window = DateRange.parse(after="2026-10-06")
        assert [h.item_key for h in backend.search(db, "fabric", 1, dates=window)] == [
            "new"
        ]


class TestWhatTheAgentSees:
    """``search_items`` is where a question becomes a subject and a window."""

    @pytest.fixture
    def tools(self, db):
        from chief_of_staff.agent.tools.read import build_read_tools

        add(db, "old", "Fabric roadmap", "hybrid agentic compute fabric",
            created="2026-01-21T00:00:00Z")
        index_vectors(db, embedder(), MODEL)
        by_name = {
            t.name: t
            for t in build_read_tools(db, backend=build("fts5"))
        }
        return by_name["search_items"]

    def test_a_window_that_matches_nothing_falls_back_and_says_so(self, tools):
        """An empty list reads to the model as "you do not have this", and it
        says so to the user -- which is how a deck sitting in the index came to
        be reported as "not synced yet". The fallback keeps the question
        answerable; the flag keeps the answer honest."""
        out = json.loads(tools.invoke({"query": "fabric", "after": "2026-10-06"}))
        assert [row["item_key"] for row in out] == ["old"]
        assert out[0]["outside_requested_dates"] is True

    def test_a_window_that_matches_is_not_flagged(self, tools):
        out = json.loads(tools.invoke({"query": "fabric", "after": "2026-01-01"}))
        assert "outside_requested_dates" not in out[0]

    def test_an_unparseable_date_is_reported_rather_than_ignored(self, tools):
        out = json.loads(tools.invoke({"query": "fabric", "after": "whenever"}))
        assert "error" in out
