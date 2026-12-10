# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Retrieval, and the ways each backend is allowed to be wrong.

The class that matters most is ``TestLikeIsTheBaseline``. ``LikeBackend`` is
not here because anyone should use it -- it is here because the eval needs an
honest floor, and a floor that quietly improved would make every later
comparison meaningless. Its defects are pinned on purpose.

``TestHostileInput`` exists because FTS5's MATCH argument is a query *language*,
not a string. A mail subject is user-controlled text arriving from a stranger,
and "Re: Q3 -- status?" is a syntax error rather than a search.
"""

from __future__ import annotations

import pytest

from chief_of_staff import search
from chief_of_staff.errors import ConfigError
from chief_of_staff.search import Hit, reciprocal_rank_fusion
from chief_of_staff.search.keyword import match_expression
from chief_of_staff.storage.db import connect
from chief_of_staff.storage.migrate import migrate
from chief_of_staff.storage.vectors_repo import ItemVectorsRepo, VectorWrite

CORPUS = {
    "a": ("Router change", "Fernando asked about the routing modification by Wednesday"),
    "b": ("Team lunch", "lunch on Thursday at noon"),
    "c": ("Budget", "quarterly numbers need approval"),
}


def add(conn, key, title, body, content_hash="h"):
    conn.execute(
        """
        INSERT INTO items (item_key, source, kind, external_id, cluster_key, title, body,
                           content_hash, first_seen_run, last_seen_run, last_seen_at)
        VALUES (?, 'outlook_mail', 'mail', ?, ?, ?, ?, ?, 'r1', 'r1', '2026-09-29T00:00:00Z')
        """,
        (key, key, key, title, body, f"{content_hash}-{key}"),
    )


@pytest.fixture
def db(tmp_path):
    conn = connect(tmp_path / "cos.db")
    migrate(conn)
    for key, (title, body) in CORPUS.items():
        add(conn, key, title, body)
    return conn


def keys(hits):
    return [hit.item_key for hit in hits]


class TestLikeIsTheBaseline:
    def test_it_matches_a_contiguous_substring(self, db):
        assert keys(search.LikeBackend().search(db, "router change", 10)) == ["a"]

    def test_it_cannot_match_words_that_are_not_adjacent(self, db):
        """The defect that motivated all of this. Both words are in item `a`;
        LIKE searches for the whole query as one substring, so it finds
        nothing -- a phrase search wearing a keyword search's clothes."""
        assert search.LikeBackend().search(db, "Fernando Wednesday", 10) == []

    def test_it_does_not_rank(self, db):
        """Scores stay 0.0. Inventing one would credit the baseline with
        judgement it does not have, and flatter it in the eval."""
        hits = search.LikeBackend().search(db, "lunch", 10)
        assert hits and all(hit.score == 0.0 for hit in hits)


class TestFts5:
    def test_it_finds_words_that_are_not_adjacent(self, db):
        assert keys(search.Fts5Backend().search(db, "Fernando Wednesday", 10)) == ["a"]

    def test_a_missing_term_does_not_lose_the_match(self, db):
        """Tokens are ORed, not ANDed. Measured: AND scored 0.38 coverage on
        the synthetic seed set and missed 'when is the team lunch' entirely,
        because AND demands the item also contain 'when' and 'is'."""
        assert "b" in keys(search.Fts5Backend().search(db, "when is the team lunch", 10))

    def test_better_matches_rank_higher(self, db):
        hits = search.Fts5Backend().search(db, "lunch Thursday", 10)
        assert hits[0].item_key == "b"
        assert hits[0].score >= hits[-1].score

    def test_an_unmigrated_database_names_its_remedy(self, tmp_path):
        bare = connect(tmp_path / "bare.db")
        bare.execute("CREATE TABLE items (item_key TEXT, title TEXT, body TEXT)")
        with pytest.raises(ConfigError, match="cos db migrate"):
            search.Fts5Backend().search(bare, "anything", 10)


class TestHostileInput:
    @pytest.mark.parametrize(
        "query",
        ['Re: Q3 -- status?', 'a "quoted" thing', "NOT AND OR", "wild*card", "col:filter", "-neg"],
    )
    def test_query_syntax_never_reaches_the_parser(self, db, query):
        """Every one of these is valid FTS5 syntax meaning something other than
        what the user typed, or a parse error. None may raise."""
        search.Fts5Backend().search(db, query, 10)

    def test_an_empty_query_returns_nothing_rather_than_everything(self, db):
        assert search.Fts5Backend().search(db, "   ", 10) == []
        assert search.LikeBackend().search(db, "", 10) == []

    def test_tokens_are_quoted_and_ored(self):
        assert match_expression("router change") == '"router" OR "change"'
        assert match_expression('bad" input') == '"bad" OR "input"'


class TestWhen:
    """Every search result must reach the model with a usable date.

    Measured on the live store: `occurs_at` is NULL for 194 of 194 Teams
    items, 79 of 79 mails and 424 of 424 GitHub items -- only calendar entries
    carry it, because it means "when the thing happens" and a chat message has
    no such time. Handing the raw field to the agent dated every non-calendar
    hit as null, so it could not tell a message from this morning from one
    three weeks old while answering "what did we decide about X".

    The two fields stay separate on the Hit. Merging them in storage is a bug
    this codebase has already paid for once -- a two-week OOO block reporting
    its October end date as the time it was last modified -- so `when` is a
    presentation choice and nothing more.
    """

    def test_a_message_is_dated_by_when_the_record_was_made(self, db):
        db.execute("UPDATE items SET created_at = '2026-09-30T04:19:00Z' WHERE item_key = 'a'")
        [hit] = [h for h in search.Fts5Backend().search(db, "router", 10) if h.item_key == "a"]
        assert hit.occurs_at is None
        assert hit.when == "2026-09-30T04:19:00Z"

    def test_a_calendar_item_is_dated_by_when_it_happens(self, db):
        """occurs_at wins where both exist: the meeting time is the answer,
        not when the invite was sent."""
        db.execute(
            "UPDATE items SET occurs_at = '2026-10-01T14:00:00Z', "
            "created_at = '2026-09-01T09:00:00Z' WHERE item_key = 'b'"
        )
        [hit] = [h for h in search.Fts5Backend().search(db, "lunch", 10) if h.item_key == "b"]
        assert hit.when == "2026-10-01T14:00:00Z"

    def test_both_fields_survive_rank_fusion(self, db):
        """Fusion rebuilds the Hit, so a field added to it has to be carried
        through or hybrid search silently loses the date."""
        fused = reciprocal_rank_fusion(
            [[Hit("x", 1.0, occurs_at=None, created_at="2026-09-30T04:19:00Z", via="fts5")]]
        )
        assert fused[0].when == "2026-09-30T04:19:00Z"

    def test_nothing_known_is_none_not_a_guess(self, db):
        [hit] = [h for h in search.Fts5Backend().search(db, "budget", 10) if h.item_key == "c"]
        assert hit.when is None


class TestVector:
    def test_nothing_embedded_returns_nothing(self, db):
        """Not an error: the remedy is an index pass. Falling back to keyword
        hits here would report another backend's opinion as this one's."""
        backend = search.VectorBackend(lambda texts: [[1.0, 0.0]], "absent-model")
        assert backend.search(db, "router", 10) == []

    def test_a_dimension_mismatch_refuses_rather_than_reshapes(self, db):
        ItemVectorsRepo(db).put_many(
            [VectorWrite("a", "h-a", [1.0, 0.0, 0.0])], model="three-dim"
        )
        backend = search.VectorBackend(lambda texts: [[1.0, 0.0]], "three-dim")
        with pytest.raises(ValueError, match="different model"):
            backend.search(db, "router", 10)

    def test_it_ranks_by_cosine(self, db):
        vectors = {"a": [1.0, 0.0], "b": [0.0, 1.0], "c": [0.7, 0.7]}
        ItemVectorsRepo(db).put_many(
            [VectorWrite(k, f"h-{k}", v) for k, v in vectors.items()], model="toy"
        )
        backend = search.VectorBackend(lambda texts: [[1.0, 0.0]], "toy")
        assert keys(backend.search(db, "anything", 3)) == ["a", "c", "b"]

    def test_a_zero_vector_sorts_last_rather_than_producing_nan(self, db):
        ItemVectorsRepo(db).put_many(
            [
                VectorWrite("a", "h-a", [0.0, 0.0]),
                VectorWrite("b", "h-b", [1.0, 0.0]),
            ],
            model="toy",
        )
        backend = search.VectorBackend(lambda texts: [[1.0, 0.0]], "toy")
        assert keys(backend.search(db, "anything", 2))[0] == "b"


class TestFusion:
    def test_it_merges_on_rank_not_score(self):
        """The scores here are wildly different scales -- which is the point.
        BM25's -12.4 must not overwhelm cosine's 0.9."""
        bm25 = [Hit("x", -12.4, via="fts5"), Hit("y", -3.0, via="fts5")]
        cosine = [Hit("y", 0.9, via="vector"), Hit("z", 0.8, via="vector")]
        fused = reciprocal_rank_fusion([bm25, cosine])
        # `y` is first in one list and second in the other; `x` only leads one.
        assert fused[0].item_key == "y"
        assert {h.item_key for h in fused} == {"x", "y", "z"}

    def test_it_records_which_backends_agreed(self):
        fused = reciprocal_rank_fusion(
            [[Hit("y", 1.0, via="fts5")], [Hit("y", 0.9, via="vector")]]
        )
        assert fused[0].via == "fts5+vector"

    def test_it_keeps_the_slide_number_and_the_passage(self):
        """`hybrid` is the shipped default, and this rebuilds every `Hit` field
        by field -- so anything omitted here is silently dropped on the way to
        the model. `loc` and `excerpt` were, which is the whole of what
        migration 012 exists to carry: a deck retrieved by the default backend
        arrived as the document's opening text with no slide number."""
        found = Hit("deck", 0.9, via="vector", loc="slide 27", excerpt="the fabric diagram")
        assert reciprocal_rank_fusion([[found]])[0].loc == "slide 27"
        assert reciprocal_rank_fusion([[found]])[0].excerpt == "the fabric diagram"

    def test_the_half_that_knows_where_the_match_was_wins(self):
        """Only the vector half resolves a chunk; the keyword half matched the
        body as a whole and carries neither field. Whichever list ranked the
        item first used to win, so a document found by *both* lost its slide
        number to a coin toss."""
        bm25 = [Hit("deck", -2.0, via="fts5")]
        cosine = [Hit("deck", 0.9, via="vector", loc="slide 27", excerpt="passage")]
        assert reciprocal_rank_fusion([bm25, cosine])[0].loc == "slide 27"
        assert reciprocal_rank_fusion([cosine, bm25])[0].loc == "slide 27"

    def test_it_keeps_the_reason_a_document_is_empty(self):
        hit = Hit("doc", 0.5, via="fts5", unreadable="python-docx is not installed")
        assert reciprocal_rank_fusion([[hit]])[0].unreadable == "python-docx is not installed"


class TestWhyAnItemHasNoText:
    """A document found but not read must say which.

    Both connectors that can fail record the reason -- "protected by a
    sensitivity label", "python-docx is not installed" -- and until a reviewer
    asked five questions about five such files, none of it left the database.
    What reached the model was `text: ""`, so the best it could say was "the
    synced record has no document text", which reads as the product not
    working rather than as one file it could not open.
    """

    def labelled(self, conn, key="doc"):
        add(conn, key, "Linux", "")
        conn.execute(
            "UPDATE items SET source='files', raw_json=? WHERE item_key=?",
            ('{"unextractable": "protected by a sensitivity label"}', key),
        )
        return conn

    def test_keyword_search_carries_it(self, db):
        self.labelled(db)
        [hit] = search.Fts5Backend().search(db, "Linux", 10)
        assert hit.unreadable == "protected by a sensitivity label"

    def test_an_ordinary_item_carries_nothing(self, db):
        [hit] = search.Fts5Backend().search(db, "router change", 10)
        assert hit.unreadable == ""

    def test_a_row_with_no_raw_json_is_not_an_error(self, db):
        """Five of six sources never write the key, and two of those predate
        it. A missing reason is "no reason recorded", not a crash."""
        add(db, "bare", "Standup", "notes from the standup")
        [hit] = search.Fts5Backend().search(db, "standup", 10)
        assert hit.unreadable == ""


class TestBuild:
    def test_the_named_backends_all_exist(self):
        for name in ("like", "fts5"):
            assert search.build(name).name == name

    def test_vector_without_an_embedder_is_refused(self):
        """Not silently downgraded to keyword search. 'Semantic search is on'
        quietly meaning BM25 is the shape of failure this codebase keeps
        writing constraints about."""
        with pytest.raises(ConfigError, match="needs an embedding model"):
            search.build("vector")

    def test_an_unknown_name_lists_the_real_ones(self):
        with pytest.raises(ConfigError, match="fts5"):
            search.build("elasticsearch")
