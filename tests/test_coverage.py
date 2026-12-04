# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Word coverage: the anchor that keeps a semantic hit tied to the question.

Meaning retrieval cannot tell "this document answers your question" from "this
document is the least unlike your question". Measured on the real branch index,
*"lemon drizzle cake"* scores z = +3.33 against 581 work documents -- as far
above the distribution as a genuine query -- because standing out is a fact
about the other vectors, not about the question. The only thing that
distinguishes the two cases is whether the words the user chose actually occur
anywhere.

So coverage is a gate, not a ranking signal, and that is what shapes it:

* It is a **fraction**, which BM25 is not. "Half your words are in here" can be
  compared to a threshold; "-8.3" cannot.
* It weighs every term the same, which is why ``TestStopwordsAreDropped``
  matters more here than it would in ranking. BM25 discounts "the" to nearly
  nothing on its own; a fraction cannot, so the noise has to be removed before
  counting or a definite article buys an item past the gate.
"""

from __future__ import annotations

import pytest

from chief_of_staff.search.keyword import coverage, terms
from chief_of_staff.storage.db import connect
from chief_of_staff.storage.migrate import migrate


@pytest.fixture
def db(tmp_path):
    conn = connect(tmp_path / "cos.db")
    migrate(conn)
    add(conn, "both", "Memory bandwidth", "The bandwidth ceiling on this memory part.")
    add(conn, "one", "Bandwidth notes", "Nothing here about the other thing.")
    add(conn, "neither", "Lunch", "Thursday, the usual place.")
    return conn


def add(conn, key, title, body):
    conn.execute(
        """
        INSERT INTO items (item_key, source, kind, external_id, cluster_key, title, body,
                           content_hash, first_seen_run, last_seen_run, last_seen_at)
        VALUES (?, 'files', 'doc', ?, ?, ?, ?, ?, 'r1', 'r1', '2026-10-16T00:00:00Z')
        """,
        (key, key, key, title, body, f"hash-{key}"),
    )


class TestTerms:
    def test_it_keeps_the_words_that_carry_subject(self):
        assert terms("what did we decide about the memory bandwidth") == [
            "decide",
            "memory",
            "bandwidth",
        ]

    def test_asking_for_a_summary_is_not_a_subject(self):
        """"summarise the roadmap" is about the roadmap. Leaving "summarise"
        in would halve the coverage of every document that answers it."""
        assert terms("summarise the roadmap") == ["roadmap"]

    def test_a_repeated_word_counts_once(self):
        """Otherwise "budget for the budget review" is two thirds covered by an
        item that only ever says "budget"."""
        assert terms("budget for the budget review") == ["budget", "review"]

    def test_punctuation_does_not_make_a_different_word(self):
        assert terms("roadmap, please -- the roadmap!") == ["roadmap"]

    def test_a_query_of_nothing_but_stopwords_has_no_terms(self):
        """Which makes its coverage empty rather than 1.0. A query that asks
        for nothing must not be treated as fully answered by everything."""
        assert terms("what is it about") == []


class TestStopwordsAreDropped:
    def test_an_article_does_not_buy_coverage(self, db):
        """The failure this prevents, stated directly.

        Every item here contains "the". Counting it would give all three
        non-zero coverage and wave them past a `coverage > 0` anchor -- on a
        query whose actual subject appears in only two of them.
        """
        scores = coverage(db, "the memory bandwidth", ["both", "one", "neither"])
        assert "neither" not in scores

    def test_naming_the_format_does_not_match_every_document(self, db):
        """"find the document about lunch" is asking for a document, not for
        items containing the word "document"."""
        assert terms("find the document about lunch") == ["lunch"]


class TestCoverage:
    def test_it_is_the_share_of_terms_present(self, db):
        scores = coverage(db, "memory bandwidth", ["both", "one"])
        assert scores["both"] == pytest.approx(1.0)
        assert scores["one"] == pytest.approx(0.5)

    def test_an_item_with_none_of_the_words_is_absent(self, db):
        assert coverage(db, "memory bandwidth", ["neither"]) == {}

    def test_it_looks_at_the_whole_item_not_one_passage(self, db):
        """Coverage is a property of the document, which is what makes it a
        sound anchor for a hit that matched on chunk 14: the words may well be
        in the title or an earlier section."""
        scores = coverage(db, "bandwidth ceiling", ["both"])
        assert scores["both"] == pytest.approx(1.0)

    def test_a_word_form_the_index_lacks_falls_back_to_a_prefix(self, db):
        """``items_fts`` has no stemmer -- migration 005 takes FTS5's default
        tokenizer -- so "ceiling" does not find "ceilings" on its own.

        Without the fallback, phrasing a query in the singular when the
        document says the plural scores zero coverage, and the anchor then
        gates out a match the semantic half found correctly. That is the gate
        doing harm rather than work.
        """
        add(db, "plural", "Regressions", "Several regressions were discussed.")
        assert coverage(db, "regression", ["plural"]).get("plural") == pytest.approx(1.0)

    def test_a_word_the_index_has_as_written_stays_whole(self, db):
        """The other half of the rule, and the reason it is conditional.

        "cat" must not reach "catalogue" just because prefixes are available;
        the fallback is for word forms, not for wildcards. Here "memory" is in
        the index as typed, so it is never widened -- and "memo", which is not,
        would be.
        """
        add(db, "longer", "Memorandum", "A memorandum about nothing.")
        assert "longer" not in coverage(db, "memory", ["both", "longer"])

    def test_the_word_form_is_decided_corpus_wide_not_per_candidate(self, db):
        """Subtle, and the rule that makes a coverage figure mean one thing.

        "ceiling" appears as written in the fixture, so it is never widened --
        even when the item being scored is not the one that has it, and even
        though widening would help that item. Deciding per candidate would let
        the same word count as an exact match in one document and a prefix
        match in another, inside a single figure that is then compared against
        a single threshold.
        """
        add(db, "plural", "Ceilings", "Several ceilings were discussed.")
        assert "plural" not in coverage(db, "ceiling", ["plural"])
        assert coverage(db, "ceiling", ["both"])["both"] == pytest.approx(1.0)

    def test_asking_about_no_items_is_not_an_error(self, db):
        assert coverage(db, "memory", []) == {}

    def test_a_subjectless_query_covers_nothing(self, db):
        """Guards the divide-by-len(terms): no terms must mean no coverage,
        not one divided by zero and not a free pass."""
        assert coverage(db, "what is it", ["both", "one"]) == {}
