# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Scoring a retrieval backend against queries whose answers are known.

The metric is Apple's **result coverage**: of the items a query was supposed to
surface, how many actually came back in the top k. It is recall@k under another
name, and it is named here the way the source named it rather than dressed up
as two metrics by also reporting recall.

Three numbers, because one hides the interesting failures:

* ``coverage`` -- of everything expected, how much was found. The headline.
* ``hit_rate`` -- fraction of queries that found *anything*. A backend can post
  respectable coverage by doing well on a few multi-answer queries while
  returning nothing at all for a third of the set, and that is a different
  product than the average suggests.
* ``mrr`` -- how near the top the first correct answer landed. Coverage treats
  position 1 and position 20 alike; a user reading a chat answer does not.

Precision is deliberately absent. The seed sets here mark the items a query
*should* surface, not every item that is arguably relevant, so anything else in
the top k is unjudged rather than wrong -- and scoring it as wrong would punish
a backend for finding something nobody thought to label.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

from ..search import Backend


@dataclass(frozen=True, slots=True)
class SeedQuery:
    """A question, and the items that answer it."""

    id: str
    query: str
    expected: tuple[str, ...]
    note: str = ""


@dataclass(frozen=True, slots=True)
class QueryScore:
    query_id: str
    query: str
    coverage: float
    reciprocal_rank: float
    found: tuple[str, ...] = ()
    missing: tuple[str, ...] = ()
    # What actually came back, in rank order. Carried so a score can be
    # inspected rather than believed: "coverage 0.88" is not reviewable, and
    # the interesting question about a miss is always what beat the right
    # answer, which only the ranked list can say.
    top: tuple[str, ...] = ()
    returned: int = 0

    @property
    def hit(self) -> bool:
        return bool(self.found)

    @property
    def answerable(self) -> bool:
        """Whether this seed expected anything at all.

        Derived from ``found`` and ``missing`` -- together they are exactly the
        expectation -- rather than stored again. A control, which expects
        nothing, is the only score where both are empty.
        """
        return bool(self.found or self.missing)


@dataclass(frozen=True, slots=True)
class Report:
    backend: str
    k: int
    scores: tuple[QueryScore, ...] = field(default_factory=tuple)
    error: str = ""

    @property
    def answerable(self) -> tuple[QueryScore, ...]:
        """The seeds that expect something, which are the only ones coverage,
        MRR and hit rate have an opinion about."""
        return tuple(s for s in self.scores if s.answerable)

    @property
    def controls(self) -> tuple[QueryScore, ...]:
        """Seeds that expect nothing: questions this corpus cannot answer."""
        return tuple(s for s in self.scores if not s.answerable)

    @property
    def coverage(self) -> float:
        return _mean([s.coverage for s in self.answerable])

    @property
    def mrr(self) -> float:
        return _mean([s.reciprocal_rank for s in self.answerable])

    @property
    def hit_rate(self) -> float:
        return _mean([1.0 if s.hit else 0.0 for s in self.answerable])

    @property
    def noise(self) -> float:
        """Results returned per query that should have returned none.

        The counterweight to coverage, and without it the headline numbers can
        only go one way: anything that returns more scores at least as well,
        so a backend reaches coverage 1.0 by answering every question with the
        whole corpus. This is the number that stops that, and it is the one a
        cutoff is tuned against.

        Kept out of ``coverage`` rather than folded in as a 1.0. A control
        scored as perfect coverage says "asked for nothing, got it" no matter
        how much it actually returned -- true as arithmetic, and exactly
        backwards as a measurement.
        """
        return _mean([float(s.returned) for s in self.controls])

    @property
    def misses(self) -> tuple[QueryScore, ...]:
        """Queries that returned nothing expected -- where to look first."""
        return tuple(s for s in self.answerable if not s.hit)

    @property
    def leaks(self) -> tuple[QueryScore, ...]:
        """Controls that returned anything at all."""
        return tuple(s for s in self.controls if s.returned)


def _mean(values: Sequence[float]) -> float:
    return sum(values) / len(values) if values else 0.0


def score_one(
    seed: SeedQuery,
    retrieved: Sequence[str],
    k: int,
    cluster_of: Mapping[str, str] | None = None,
) -> QueryScore:
    """Compare one ranked list of item keys against what was expected.

    ``expected`` may name an item key **or a cluster key**, and a retrieved
    item matches on either. That is not a convenience -- without it the metric
    is mostly noise on real mail. One Outlook thread is one item per reply:
    a discussion with eleven replies produces eleven similar rows,
    and a question about it is answered by any of them. Naming one reply would
    score a miss when retrieval returned a sibling, and naming all eleven would
    make a single thread consume a top-10 expectation on its own.

    Flooding is still punished, and correctly: eleven replies that all map to
    one expected cluster count once, so the other nine slots they occupied are
    nine expected clusters that did not fit. That is exactly the cost a reader
    pays for it.
    """
    top = list(retrieved[:k])
    expected = set(seed.expected)
    clusters = cluster_of or {}

    def matches(key: str) -> str | None:
        """Which expectation this hit satisfies, if any."""
        if key in expected:
            return key
        cluster = clusters.get(key)
        return cluster if cluster in expected else None

    # Dedupe by *expectation*, not by hit: two replies from one thread satisfy
    # one expectation between them, and counting both would report coverage
    # above 1.0 for a query answered by a single thread.
    satisfied: list[str] = []
    for key in top:
        hit = matches(key)
        if hit is not None and hit not in satisfied:
            satisfied.append(hit)
    found = satisfied

    rank = next((i + 1 for i, key in enumerate(top) if matches(key)), 0)
    return QueryScore(
        query_id=seed.id,
        query=seed.query,
        # An empty expectation scores 1.0: the query asked for nothing and got
        # it. Dividing by zero here would be the alternative.
        coverage=len(found) / len(expected) if expected else 1.0,
        reciprocal_rank=1.0 / rank if rank else 0.0,
        found=tuple(found),
        missing=tuple(sorted(expected - set(found))),
        top=tuple(top),
        returned=len(top),
    )


def run(
    conn: sqlite3.Connection,
    backend: Backend,
    seeds: Sequence[SeedQuery],
    *,
    k: int = 10,
) -> Report:
    """Score a backend over every seed query.

    A backend that cannot run at all -- no vectors built, no FTS index -- is
    reported as an error rather than as a score of zero. Zero would put it in
    the comparison table looking like a backend that ran and was bad, which is
    a different conclusion entirely.
    """
    cluster_of = _clusters(conn)
    scores: list[QueryScore] = []
    for seed in seeds:
        try:
            hits = backend.search(conn, seed.query, k)
        except Exception as exc:
            return Report(backend=backend.name, k=k, error=str(exc)[:300])
        scores.append(score_one(seed, [h.item_key for h in hits], k, cluster_of))
    return Report(backend=backend.name, k=k, scores=tuple(scores))


def _clusters(conn: sqlite3.Connection) -> dict[str, str]:
    """``item_key -> cluster_key`` for the whole store, read once per run.

    Once rather than per hit: a seed set of twenty queries at k=10 is 200
    lookups against a table the whole eval already depends on being small, and
    the alternative is an n+1 inside the scoring loop.

    A missing ``items`` table is not an error here. A self-contained seed set
    builds its own corpus with no clusters at all, and clusterless scoring is
    exactly right for it -- every expectation is an item key.
    """
    try:
        rows = conn.execute("SELECT item_key, cluster_key FROM items").fetchall()
    except sqlite3.Error:
        return {}
    return {str(r["item_key"]): str(r["cluster_key"]) for r in rows if r["cluster_key"]}
