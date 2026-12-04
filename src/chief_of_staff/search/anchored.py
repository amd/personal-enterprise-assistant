# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Meaning and words added together, and the cutoff that becomes possible.

``HybridBackend`` merges BM25 and cosine by rank, and ``reciprocal_rank_fusion``
argues the case: the two scores are on incomparable scales, so summing them is
arithmetic across a category error. That argument is correct about *those two
numbers* and it is what this backend had to answer before it could exist.

The answer is that neither of those numbers is used here. ``meaning`` returns
standard deviations and ``coverage`` returns a fraction of the query's words:
both dimensionless, both calibrated, and adding them is the ordinary thing to
do with two such quantities. DigUp measured the sum against rank fusion on two
evals and the sum won by a distance -- R@1 0.88 against 0.73 synthetic, 0.86
against 0.82 real (``Searcher.swift:175``).

The reason it was worth answering is the cutoff. Rank fusion discards *how
good* the top match was, so "keep what scores at least half of the best hit"
cannot be expressed in it: the best achievable fused score is about 1/61, and
half of that is roughly rank sixty, so the rule would keep everything forever.
Measured on the branch corpus, every backend returned a full ten results for
"lemon drizzle cake" and "when does my car insurance renew". Something has to
be able to say "nothing here answers that", and it needs a scale to say it on.
"""

from __future__ import annotations

import sqlite3
from collections import Counter
from dataclasses import replace

from ..storage.vectors_repo import VectorSet
from .base import Hit, clamp, normalise
from .dates import DateRange
from .keyword import Fts5Backend, coverage, terms
from .vector import VectorBackend

# Standard deviations above typical before meaning alone makes an item a
# candidate. DigUp's zGate, and the same value.
Z_GATE = 2.0

# ...but on this corpus z alone is not enough to qualify, which is the one
# place this departs from DigUp. "lemon drizzle cake" scores z=+3.33 against
# 581 work documents -- comfortably past the gate -- because standing out is a
# statement about the other vectors rather than about the question. So a
# meaning-only candidate must also contain some of what the user typed.
#
# The tightening is specific to how the results are used. DigUp shows a human a
# list annotated "Has your words", and a wrong row costs a glance. Here the
# rows become an LLM's context, where a confidently-retrieved irrelevant
# document is not ignored -- it gets summarised.
#
# **Two words, not one**, and that was measured rather than chosen. "Any word
# at all" was the first rule, and under it "lemon drizzle cake recipe" came
# back with a full ten results: this corpus is largely about a tool called
# Lemonade and does contain `.recipe` files, so plenty of documents hold one of
# those four words, and one word plus an impressive z was enough to qualify.
#
# Requiring two takes the same query to three results and costs the twelve real
# queries nothing at all -- coverage, MRR and hit rate are identical either
# way. One shared word between a question and a document is a coincidence that
# a corpus this size produces constantly; two is much rarer than it sounds.
#
# The three that remain genuinely contain half the query's content words, and
# the ranking is not wrong about them -- the question is simply not answerable
# here. Pushing further would mean tuning against one synthetic control.
MIN_ANCHOR_TERMS = 2

# Words alone are enough at half the query or better: an exact-phrase lookup
# usually has no interesting z, because the document that contains your words
# verbatim is not unusual in meaning, just right.
WORDS_ALONE = 0.5

# How much word overlap is worth against meaning. DigUp's `wordWeight`.
WORD_WEIGHT = 2.0

# Raised, so partial overlap counts for little and near-total overlap counts
# for a lot. Linear would let three words of nine -- which any document about
# the general subject has -- compete with a document that has all nine.
WORD_EXPONENT = 1.5

# Keep hits scoring at least this fraction of the top hit; fold the rest away.
# DigUp measured 0.5 cutting 26.2 results per query to 5.7 without ever folding
# an expected answer.
STRONG_RATIO = 0.5

# How deep the keyword half looks for candidates. The meaning half is not
# sliced at all -- `VectorBackend.ranked` scores every item -- so this is the
# only depth that needs choosing.
KEYWORD_DEPTH = 5

# How many items one cluster may contribute to a single answer.
#
# A cluster is a thread: one Teams meeting, one mail chain. Every message in
# it is its own item, they are all about the same thing, and they therefore
# all score alike -- so without a cap the best thread takes every slot.
# Measured on the real corpus: *"summarise the agent pc strategy work"*
# returned **ten results from one Teams thread** and none of the fifteen
# document clusters the question was about. The largest cluster here holds
# 203 items, enough to fill a ten-slot answer twenty times over.
#
# Measured across values on the document seed set:
#
#     cap  coverage    mrr   hits
#       1     0.753  0.812  1.000
#       2     0.739  0.799  1.000
#       3     0.739  0.792  1.000
#       5     0.732  0.785  1.000
#    none     0.716  0.771  0.917
#
# **Any cap restores the hit rate**, which is the defect. Below that the table
# is monotonic and cannot be read as "tighter is better", because `coverage`
# here *is* clusters-found over clusters-expected -- so a cap of one maximises
# it by definition, and at k=10 it can reach ten clusters where two reaches
# five. The metric rewards exactly what the knob controls.
#
# So two is a judgement the eval does not settle: a thread's own reply is
# often what completes its parent, and handing a model a question without its
# answer is a particular way to be useless. One would read better on this
# table and worse in the chat window. Worth revisiting against an
# answer-quality measurement rather than a retrieval one.
#
# This is not a substitute for duplicate suppression, which is about the same
# *document* arriving twice as a PDF and a Markdown file. This is about many
# genuinely distinct items that happen to belong to one conversation.
#
# "Give me everything in that thread" is a real question and this makes it
# unanswerable here -- which is why `search_items` tells the model to use
# `list_recent_items` for "all of something". Ranked retrieval is the wrong
# instrument for exhaustiveness in either case.
MAX_PER_CLUSTER = 2

# How far down the ranking to bother resolving clusters. Beyond this nothing
# could be shown even if every cluster above it were capped away, so the extra
# ids would be looked up to be discarded.
CLUSTER_LOOKUP_DEPTH = 200


def strong_count(scores: list[float], ratio: float = STRONG_RATIO) -> int:
    """How many of ``scores`` (best first) are worth showing.

    A *relative* cutoff, never an absolute one, and the distinction is the
    whole point. The scores that separate a good answer from a bad one move
    with the query: an exact lookup tops out far higher than an open question,
    and a fixed threshold either cuts the open question to nothing or lets the
    lookup through with twenty near-misses. Half of whatever the best hit
    scored adapts to both.

    Returns the count rather than the slice so a caller can report what it
    folded, which is the difference between "there were no other results" and
    "the others were much weaker".
    """
    if not scores or scores[0] <= 0:
        return len(scores)
    floor = scores[0] * ratio
    kept = 0
    for score in scores:
        if score < floor:
            break
        kept += 1
    return kept


def _cap_per_cluster(
    conn: sqlite3.Connection, scored: list[tuple[float, str]]
) -> list[tuple[float, str]]:
    """Drop a cluster's items past ``MAX_PER_CLUSTER``, keeping score order.

    Greedy over the sorted list, so a cluster keeps its *best* entries and the
    ordering of everything else is untouched -- an item is never promoted past
    something that outscored it, only past siblings it was always tied with.

    An item with no row (or no cluster) is treated as its own cluster rather
    than lumped with every other unknown under one key, which would cap them
    collectively and hide all but two.
    """
    if not scored:
        return scored
    head = scored[:CLUSTER_LOOKUP_DEPTH]
    keys = [key for _, key in head]
    placeholders = ",".join("?" * len(keys))
    rows = conn.execute(
        f"SELECT item_key, cluster_key FROM items WHERE item_key IN ({placeholders})",  # noqa: S608
        keys,
    ).fetchall()
    clusters = {str(r["item_key"]): str(r["cluster_key"] or "") for r in rows}

    taken: Counter[str] = Counter()
    out: list[tuple[float, str]] = []
    for score, key in head:
        cluster = clusters.get(key) or key
        if taken[cluster] >= MAX_PER_CLUSTER:
            continue
        taken[cluster] += 1
        out.append((score, key))
    return out


class AnchoredBackend:
    """Meaning, anchored to the words the user actually typed."""

    name = "anchored"

    def __init__(self, keyword: Fts5Backend, vector: VectorBackend) -> None:
        self._keyword = keyword
        self._vector = vector

    def search(
        self,
        conn: sqlite3.Connection,
        query: str,
        limit: int,
        *,
        dates: DateRange | None = None,
    ) -> list[Hit]:
        text = normalise(query)
        if not text:
            return []
        want = clamp(limit)

        # Both halves are given the window, so the candidate set is already
        # restricted before anything is scored. That matters most here: the
        # relative cutoff is a fraction of whatever the *best surviving* hit
        # scored, so filtering afterwards would measure the cutoff against a
        # document the caller had excluded.
        by_key, stored = self._vector.ranked(conn, text, dates=dates)
        lexical = {
            h.item_key: h
            for h in self._keyword.search(conn, text, want * KEYWORD_DEPTH, dates=dates)
        }
        if not by_key and not lexical:
            return []

        # Coverage is one indexed query per term, so it is asked only about
        # items that already stand a chance: everything the words found, plus
        # everything meaning rated highly enough to be worth anchoring. Asking
        # about all 857 items would be correct and pointless.
        candidates = set(lexical) | {k for k, (z, _) in by_key.items() if z >= Z_GATE}
        covered = coverage(conn, text, sorted(candidates))

        # The anchor is counted in *words*, not in the fraction, because the
        # fraction means different things at different query lengths: a third
        # of a three-word question is one word, and a third of a twelve-word
        # one is four. `terms` is what coverage divided by.
        asked = len(terms(text))
        anchor = min(MIN_ANCHOR_TERMS, asked) / asked if asked else 1.0

        scored: list[tuple[float, str]] = []
        for key in candidates:
            z = by_key.get(key, (0.0, 0))[0]
            words = covered.get(key, 0.0)
            if not (words >= WORDS_ALONE or (z >= Z_GATE and words >= anchor)):
                continue
            # max(z, 0): a below-average item that nonetheless contains every
            # word the user typed is a fine answer, and subtracting its z would
            # penalise it for the company it keeps.
            scored.append((max(z, 0.0) + WORD_WEIGHT * words**WORD_EXPONENT, key))

        scored.sort(key=lambda pair: (-pair[0], pair[1]))
        spread = _cap_per_cluster(conn, scored)
        # `strong_count` runs on the capped list, not the raw one. The top
        # score is the same either way -- the best hit is never capped away --
        # so the floor it computes is unchanged; what differs is that the
        # count then describes the list actually being returned.
        keep = spread[: strong_count([score for score, _ in spread])][:want]
        return self._hits(conn, keep, lexical, by_key, stored)

    def _hits(
        self,
        conn: sqlite3.Connection,
        keep: list[tuple[float, str]],
        lexical: dict[str, Hit],
        by_key: dict[str, tuple[float, int]],
        stored: VectorSet,
    ) -> list[Hit]:
        """Turn the surviving keys into rows, preferring the richer source.

        An item the meaning half found carries the chunk that matched -- its
        slide or page, and the passage to quote. One the words found carries
        neither, because BM25 matched the item as a whole. So the vector half's
        row is used where there is one, and the keyword hit is the fallback
        rather than the other way round.
        """
        semantic = [key for _, key in keep if key in by_key]
        rows = (
            self._vector._rows(conn, {k: by_key[k] for k in semantic}, stored)
            if semantic
            else []
        )
        enriched = {hit.item_key: hit for hit in rows}

        out = []
        for score, key in keep:
            hit = enriched.get(key) or lexical.get(key)
            if hit is not None:
                out.append(replace(hit, score=score, via=self.name))
        return out
