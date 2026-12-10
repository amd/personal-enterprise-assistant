# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Filling the vector store, and the two ways a pass is allowed to degrade.

Both classes here were written after a live run failed, not before.

``TestRetry`` -- the first build against the real corpus lost all 663 items to
HTTP 500. The cause was not the batch size but a per-input one: llama-server's
physical batch is 512 tokens, so one long mail fails a request of one exactly
as it fails a request of thirty-two. Halving and retrying turned 32 lost items
into 32 shorter ones.

``TestReporting`` -- that same run printed "663 failed" and no reason, because
the reason went to ``events.emit``, which does nothing when no subscriber is
attached. The outcome now carries it.
"""

from __future__ import annotations

import pytest

from chief_of_staff.errors import UpstreamError
from chief_of_staff.search.indexer import (
    EMBED_CHARS,
    chunks_for,
    index_vectors,
    text_for,
)
from chief_of_staff.storage.db import connect
from chief_of_staff.storage.migrate import migrate
from chief_of_staff.storage.vectors_repo import ItemVectorsRepo

MODEL = "toy"


@pytest.fixture
def db(tmp_path):
    conn = connect(tmp_path / "cos.db")
    migrate(conn)
    for i in range(5):
        conn.execute(
            """
            INSERT INTO items (item_key, source, kind, external_id, cluster_key, title,
                               body, content_hash, first_seen_run, last_seen_run, last_seen_at)
            VALUES (?, 'outlook_mail', 'mail', ?, ?, ?, ?, ?, 'r1', 'r1', '2026-09-29T00:00:00Z')
            """,
            (f"i{i}", f"i{i}", f"i{i}", f"title {i}", "body " * 50, f"hash-{i}"),
        )
    return conn


def embedder(dim=3):
    return lambda texts: [[1.0] * dim for _ in texts]


class TestText:
    def test_the_title_leads_so_it_survives_truncation(self):
        """On a long thread the subject is often the only part naming the
        topic. Body-first composition would cut it on exactly those items."""
        text = text_for("The subject", "x" * 5000)
        assert text.startswith("The subject")

    def test_the_budget_is_well_under_the_servers_token_limit(self):
        """The limit moved, so this number moved with it.

        It was 900, sized for llama-server's 512-token physical batch (#22).
        `cos lemonade embed-setup` raises that batch per model, which puts the
        wall at the model's 2048-token context window -- and there it stays:
        `-c` is reserved by Lemonade and `--ctx-size` is ignored for a model
        whose catalogue entry says `max_context_window: 2048`.

        The densest real content measured here is GitHub code at 1.62
        chars/token (3,757 chars = 2,317 tokens), so the ceiling is ~3,300.
        Above it nothing errors: the retry halves the text and the index
        rebuilds quietly truncated, which at 4,000 cost 225 items their full
        body.
        """
        assert EMBED_CHARS <= 3_300


class TestChunking:
    def test_a_short_item_is_still_exactly_one_chunk(self):
        """Migration 006's objection to chunking, kept true.

        The median Teams message is 69 characters. Splitting those would turn
        one item into several near-duplicate hits meaning the same thing, which
        is worse than the truncation chunking fixes.
        """
        assert len(chunks_for("Chat with X", "ok sounds good")) == 1

    def test_a_long_body_is_split_rather_than_discarded(self):
        """The whole point: 68% of mail exceeded the old cap and lost the rest."""
        parts = chunks_for("Subject", "word " * 4000)
        assert len(parts) > 1

    def test_every_chunk_carries_the_title(self):
        """Chunk 7 of a quoted reply chain is otherwise context-free prose."""
        parts = chunks_for("Quarterly review", "word " * 4000)
        assert all(p.startswith("Quarterly review") for p in parts)

    def test_no_chunk_exceeds_the_budget(self):
        parts = chunks_for("Subject", "word " * 8000)
        assert all(len(p) <= EMBED_CHARS for p in parts)

    def test_the_whole_body_is_covered(self):
        """Nothing is dropped between chunks -- that was the old bug."""
        body = " ".join(f"token{i}" for i in range(3000))
        joined = "".join(chunks_for("S", body))
        for marker in ("token0", "token1500", "token2999"):
            assert marker in joined

    def test_chunks_overlap_so_a_split_sentence_survives(self):
        parts = chunks_for("", "word " * 4000)
        assert len(parts) > 1
        tail = parts[0][-100:]
        assert any(piece in parts[1] for piece in tail.split()[:3])

    def test_an_empty_body_does_not_produce_an_empty_chunk_list(self):
        assert len(chunks_for("Just a subject", "")) == 1

    def test_a_tiny_budget_still_terminates(self):
        """Overlap must never exceed forward progress, or this loops forever."""
        parts = chunks_for("T", "word " * 500, budget=120)
        assert len(parts) > 1


class TestIncremental:
    def test_a_pass_embeds_what_is_pending(self, db):
        outcome = index_vectors(db, embedder(), MODEL)
        assert outcome.embedded == 5 and outcome.ok

    def test_a_second_pass_does_nothing(self, db):
        index_vectors(db, embedder(), MODEL)
        assert index_vectors(db, embedder(), MODEL).embedded == 0

    def test_changed_content_is_picked_up_again(self, db):
        index_vectors(db, embedder(), MODEL)
        db.execute("UPDATE items SET content_hash = 'moved' WHERE item_key = 'i0'")
        assert index_vectors(db, embedder(), MODEL).embedded == 1


class TestRetry:
    def test_a_too_long_input_is_shortened_rather_than_lost(self, db):
        """The real failure: one dense item 500s the whole request."""
        calls: list[int] = []

        # Refuses the full text but accepts the halved one, which is the real
        # ratio: EMBED_CHARS halves to ~450 chars, about 210 tokens even at the
        # densest measured 2.1 chars/token -- comfortably inside the 512 limit.
        def picky(texts):
            calls.append(len(texts[0]))
            if len(texts[0]) > 200:
                raise UpstreamError("lemonade", 500, "input (938 tokens) is too large")
            return [[1.0] * 3 for _ in texts]

        outcome = index_vectors(db, picky, MODEL, batch_size=5)
        assert outcome.embedded == 5
        assert outcome.shortened == 5
        assert outcome.ok
        # Tried full length, then half.
        assert calls[1] == calls[0] // 2

    def test_persistent_physical_batch_overflow_does_not_drop_short_siblings(self, db):
        db.execute("UPDATE items SET body = ? WHERE item_key = 'i0'", ("界" * 1_000,))
        calls: list[list[str]] = []

        def capped(texts):
            calls.append(list(texts))
            if any(len(text.encode("utf-8")) > 512 for text in texts):
                raise UpstreamError("lemonade", 500, "physical batch size (n_ubatch) 512 exceeded")
            return embedder()(texts)

        outcome = index_vectors(db, capped, MODEL, batch_size=5)

        assert outcome.embedded == 5
        assert outcome.shortened == 1
        assert ItemVectorsRepo(db).coverage(MODEL) == (5, 5)
        assert len(calls) == 3
        assert text_for("title 1", "body " * 50) in calls[-1]

    def test_a_failure_that_survives_the_retry_is_counted(self, db):
        calls = 0

        def broken(texts):
            nonlocal calls
            calls += 1
            raise UpstreamError("lemonade", 500, "still too large")

        outcome = index_vectors(db, broken, MODEL, batch_size=5)
        assert outcome.failed == 5
        assert outcome.embedded == 0
        assert not outcome.ok
        assert calls == 2

    def test_one_bad_batch_does_not_stop_the_others(self, db):
        seen = {"n": 0}

        def flaky(texts):
            seen["n"] += 1
            if seen["n"] <= 2:  # first batch, and its retry
                raise UpstreamError("lemonade", 500, "nope")
            return [[1.0] * 3 for _ in texts]

        outcome = index_vectors(db, flaky, MODEL, batch_size=2)
        assert outcome.failed == 2
        assert outcome.embedded == 3


class TestReporting:
    def test_the_reason_travels_on_the_outcome(self, db):
        """`emit` is a no-op with no subscriber, so a CLI run reported a count
        and no cause at all."""

        def broken(texts):
            raise UpstreamError("lemonade", 500, "physical batch size exceeded")

        outcome = index_vectors(db, broken, MODEL)
        assert "physical batch" in outcome.error

    def test_a_clean_pass_reports_no_error(self, db):
        assert index_vectors(db, embedder(), MODEL).error == ""

    def test_coverage_agrees_with_the_outcome(self, db):
        index_vectors(db, embedder(), MODEL)
        assert ItemVectorsRepo(db).coverage(MODEL) == (5, 5)
