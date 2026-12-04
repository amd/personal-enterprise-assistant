# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The eval harness, and whether the fixture it ships with is worth running.

``TestTheSyntheticSetDiscriminates`` is the unusual one: it tests the *fixture*
rather than the code. A seed set that every backend aces measures nothing, and
the first version of this one did exactly that -- 0.81 coverage at k=1, because
a twelve-item corpus leaves nowhere for a wrong answer to hide. Distractors
fixed it, and this pins that they stay effective. Without it, someone tidying
the corpus could silently turn the eval into a formality.
"""

from __future__ import annotations

from typing import ClassVar

import pytest

from chief_of_staff import evals, search
from chief_of_staff.errors import ConfigError
from chief_of_staff.evals import SeedQuery, score_one
from chief_of_staff.storage.db import connect
from chief_of_staff.storage.migrate import migrate


class TestScoring:
    def test_coverage_is_the_fraction_of_expected_items_found(self):
        seed = SeedQuery("q", "anything", ("a", "b"))
        assert score_one(seed, ["a", "z"], k=10).coverage == 0.5

    def test_items_below_k_do_not_count(self):
        """Coverage at k means at k. An answer ranked 11th did not arrive."""
        seed = SeedQuery("q", "anything", ("a",))
        assert score_one(seed, ["z"] * 10 + ["a"], k=10).coverage == 0.0

    def test_reciprocal_rank_rewards_the_top(self):
        seed = SeedQuery("q", "anything", ("a",))
        assert score_one(seed, ["a", "z"], k=10).reciprocal_rank == 1.0
        assert score_one(seed, ["z", "a"], k=10).reciprocal_rank == 0.5

    def test_nothing_found_is_zero_not_an_error(self):
        score = score_one(SeedQuery("q", "x", ("a",)), ["z"], k=10)
        assert score.reciprocal_rank == 0.0
        assert score.missing == ("a",)
        assert not score.hit


class TestExpectingAThreadRatherThanAMessage:
    """Real mail is the reason this exists.

    One Outlook thread is one item per reply. A thread with thirteen replies
    can have thirteen nearly identical rows, and a question about it is
    answered by any of them. Naming one reply scores a miss when retrieval
    returns a sibling; naming all thirteen lets one thread eat a top-10
    expectation by itself. Both make the number noise rather than a measure.
    """

    CLUSTERS: ClassVar[dict[str, str]] = {
        "msg1": "thread:a",
        "msg2": "thread:a",
        "other": "thread:b",
    }

    def test_any_message_of_the_expected_thread_counts(self):
        seed = SeedQuery("q", "x", ("thread:a",))
        assert score_one(seed, ["msg2"], k=10, cluster_of=self.CLUSTERS).coverage == 1.0

    def test_two_messages_of_one_thread_are_one_answer(self):
        """Otherwise a thread of thirteen reports coverage of 13.0 for a
        question a single reply answered."""
        seed = SeedQuery("q", "x", ("thread:a",))
        score = score_one(seed, ["msg1", "msg2"], k=10, cluster_of=self.CLUSTERS)
        assert score.coverage == 1.0
        assert score.found == ("thread:a",)

    def test_flooding_is_still_punished(self):
        """The property that keeps this from being a free pass.

        Ten replies from one thread satisfy one expectation and occupy ten
        slots, so the second expected thread cannot fit -- which is exactly
        the cost a reader pays for a result list full of one conversation.
        """
        seed = SeedQuery("q", "x", ("thread:a", "thread:b"))
        flooded = ["msg1", "msg2"] * 5
        assert score_one(seed, flooded, k=10, cluster_of=self.CLUSTERS).coverage == 0.5

    def test_an_item_key_still_works(self):
        """Expectations are a mix: a one-of-a-kind document is named directly,
        and only conversations need naming by thread."""
        seed = SeedQuery("q", "x", ("other",))
        assert score_one(seed, ["other"], k=10, cluster_of=self.CLUSTERS).coverage == 1.0

    def test_without_clusters_nothing_changes(self):
        """A self-contained seed set builds a corpus with no clusters at all."""
        seed = SeedQuery("q", "x", ("a",))
        assert score_one(seed, ["a"], k=10).coverage == 1.0


class TestControlsAreScoredSeparately:
    """A query this corpus cannot answer measures the opposite thing.

    Coverage can only be gamed one way: anything that returns more scores at
    least as well, so a backend reaches 1.0 by answering every question with
    the whole corpus. Controls are the counterweight, and they only work if
    they are kept out of the average -- scored as coverage 1.0 ("asked for
    nothing, got it") they would reward the very behaviour they exist to catch.
    """

    def test_a_control_does_not_inflate_coverage(self):
        from chief_of_staff.evals.harness import QueryScore, Report

        report = Report(
            backend="x",
            k=10,
            scores=(
                QueryScore("real", "", coverage=0.0, reciprocal_rank=0.0, missing=("a",)),
                QueryScore("control", "", coverage=1.0, reciprocal_rank=0.0, returned=8),
            ),
        )
        assert report.coverage == 0.0
        assert report.noise == 8.0
        assert [s.query_id for s in report.leaks] == ["control"]

    def test_a_silent_control_is_the_goal(self):
        from chief_of_staff.evals.harness import QueryScore, Report

        silent = QueryScore("c", "", coverage=1.0, reciprocal_rank=0.0, returned=0)
        report = Report(backend="x", k=10, scores=(silent,))
        assert report.noise == 0.0
        assert report.leaks == ()

    def test_an_empty_expectation_is_satisfied(self):
        """Asked for nothing, got nothing. The alternative is dividing by zero."""
        assert score_one(SeedQuery("q", "x", ()), [], k=10).coverage == 1.0


class TestReport:
    def test_a_backend_that_cannot_run_is_an_error_not_a_zero(self, tmp_path):
        """Zero would sit in the comparison table looking like a backend that
        ran and was bad. 'Never ran' and 'ran badly' are different findings
        with different remedies."""

        class Broken:
            name = "broken"

            def search(self, conn, query, limit):
                raise RuntimeError("no index")

        conn = connect(tmp_path / "t.db")
        migrate(conn)
        report = evals.run(conn, Broken(), [SeedQuery("q", "x", ("a",))])
        assert report.error and "no index" in report.error
        assert report.scores == ()

    def test_hit_rate_and_coverage_can_disagree(self):
        """A backend can post decent coverage while failing a third of queries
        outright, by doing well on the multi-answer ones. That is a different
        product than the average suggests, which is why both are reported."""
        from chief_of_staff.evals.harness import QueryScore, Report

        report = Report(
            backend="x",
            k=10,
            scores=(
                QueryScore("q1", "", coverage=1.0, reciprocal_rank=1.0, found=("a",)),
                # `missing` spelled out rather than defaulted: a query that
                # expected something and found none of it is not the same
                # score as a control that expected nothing, and only these two
                # fields distinguish them. `score_one` always fills it in.
                QueryScore("q2", "", coverage=0.0, reciprocal_rank=0.0, missing=("b",)),
            ),
        )
        assert report.coverage == 0.5
        assert report.hit_rate == 0.5
        assert [s.query_id for s in report.misses] == ["q2"]


class TestSeedFiles:
    def test_the_shipped_set_loads_and_brings_its_own_corpus(self):
        seeds = evals.load()
        assert seeds.self_contained
        assert len(seeds.queries) >= 8
        assert len(seeds.corpus) >= 25

    def test_every_expected_key_exists_in_the_corpus(self):
        """A seed file whose answers are not in its own corpus scores every
        backend at zero and looks exactly like broken retrieval."""
        seeds = evals.load()
        present = {item.item_key for item in seeds.corpus}
        wanted = {key for seed in seeds.queries for key in seed.expected}
        assert wanted <= present

    def test_a_missing_file_says_so(self, tmp_path):
        with pytest.raises(ConfigError, match="No seed file"):
            evals.load(tmp_path / "absent.json")

    def test_check_against_reports_keys_the_database_lacks(self, tmp_path):
        conn = connect(tmp_path / "t.db")
        migrate(conn)
        seeds = evals.load()
        assert evals.check_against(conn, seeds)  # empty database: everything missing


class TestTheSyntheticSetDiscriminates:
    """Guards the fixture, not the code. See the module docstring."""

    @pytest.fixture
    def scored(self, tmp_path):
        seeds = evals.load()
        conn = evals.materialise(seeds, tmp_path)
        return lambda name, k: evals.run(conn, search.build(name), seeds.queries, k=k)

    def test_the_substring_baseline_does_badly(self, scored):
        assert scored("like", 3).coverage < 0.3

    def test_bm25_does_well(self, scored):
        assert scored("fts5", 3).coverage > 0.7

    def test_there_is_a_gap_worth_measuring(self, scored):
        """If this ever narrows, the corpus has drifted into being too easy or
        too hard and the numbers stop meaning anything."""
        assert scored("fts5", 3).coverage - scored("like", 3).coverage > 0.4

    def test_it_is_not_saturated_at_k1(self, scored):
        """Room left at the top. A set everything aces ranks nothing."""
        assert scored("fts5", 1).coverage < 0.8

    def test_something_is_still_unsolved(self, scored):
        """Headroom for a semantic backend to prove itself. If BM25 ever
        answers every query, this set can no longer justify embeddings."""
        assert scored("fts5", 3).misses
