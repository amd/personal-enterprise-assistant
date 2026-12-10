# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Would weighting coverage by word rarity help, or only sound like it would?

`coverage` counts every content word the same, so matching `week` (198 of
1,085 items) is worth exactly as much as matching `fabric` (23). That is an
obvious-looking defect and the obvious-looking fix is inverse document
frequency: weight each term by how rare it is, so the word that identifies the
answer counts for more than the commonest word in the corpus.

Worth a number before it is worth code. Two reasons to doubt it:

* On the query that motivated the whole stage, the top four candidates all
  have coverage **1.000** -- they contain every content word, `fabric`
  included. No reweighting can separate items that are already tied at the
  ceiling; what separates them is z, and z is a different problem.
* The frequencies are not far enough apart for smoothed IDF to do much.
  23 against 198 is less than one decade, so the weights come out around
  4.8 against 2.7 rather than the orders of magnitude IDF is built for.

So this patches a weighted `coverage` into the anchored backend and re-runs
the document seed set against the unweighted one. If the numbers do not move,
that is the answer and it is worth as much as a success.

    source .dev-docs/branch-env.sh && python -I .dev-docs/test_idf.py
"""

from __future__ import annotations

import math
import sqlite3
import sys
from collections.abc import Sequence
from pathlib import Path

from chief_of_staff import evals, search
from chief_of_staff.cli import _embedder, get_settings
from chief_of_staff.search import anchored
from chief_of_staff.search.keyword import _pattern, terms
from chief_of_staff.storage.db import connect

for _s in (sys.stdout, sys.stderr):
    _s.reconfigure(encoding="utf-8", errors="replace")

SEEDS = Path(__file__).parent / "seeds-docs.json"
K = 10


def weights(conn: sqlite3.Connection, words: Sequence[str]) -> dict[str, float]:
    """Smoothed IDF per term, normalised to sum to 1.

    Normalised so the result stays a fraction of the query the way the
    unweighted version is: `WORDS_ALONE`, `WORD_EXPONENT` and the anchor are
    all written against a 0..1 scale, and an unnormalised weight would change
    what every one of them means at the same time as changing the ranking --
    which would make the measurement unreadable.
    """
    total = conn.execute("SELECT COUNT(*) FROM items").fetchone()[0]
    raw: dict[str, float] = {}
    for word in words:
        df = conn.execute(
            "SELECT COUNT(*) FROM items_fts WHERE items_fts MATCH ?",
            (_pattern(conn, word),),
        ).fetchone()[0]
        raw[word] = math.log((total + 1) / (df + 1)) + 1.0
    scale = sum(raw.values()) or 1.0
    return {word: value / scale for word, value in raw.items()}


def weighted_coverage(
    conn: sqlite3.Connection, query: str, item_keys: Sequence[str]
) -> dict[str, float]:
    words = terms(query)
    if not words or not item_keys:
        return {}
    share = weights(conn, words)
    placeholders = ",".join("?" * len(item_keys))
    found: dict[str, float] = {}
    for word in words:
        rows = conn.execute(
            f"""
            SELECT DISTINCT i.item_key
              FROM items_fts
              JOIN items i ON i.rowid = items_fts.rowid
             WHERE items_fts MATCH ? AND i.item_key IN ({placeholders})
            """,  # noqa: S608
            (_pattern(conn, word), *item_keys),
        ).fetchall()
        for row in rows:
            key = str(row["item_key"])
            found[key] = found.get(key, 0.0) + share[word]
    return found


class SplitAnchored(anchored.AnchoredBackend):
    """Rarity in the *score*, plain word counting in the *gate*.

    The first run patched both at once and the result was unreadable as a test
    of the idea: the gate is written against a 0..1 share of the query, so
    reweighting it silently retunes `MIN_ANCHOR_TERMS` and `WORDS_ALONE` at the
    same time as the ranking. An item matching two common words drops below the
    anchor and vanishes -- which cuts noise, but by refusing to answer.

    This is the proposal as it would actually be built: the gate still asks
    "how many of the user's words are in here", and only the ordering knows
    that some words are worth more than others.
    """

    name = "split"

    def search(self, conn, query, limit, *, dates=None):
        from chief_of_staff.search.base import clamp, normalise
        from chief_of_staff.search.keyword import coverage as plain

        text = normalise(query)
        if not text:
            return []
        want = clamp(limit)

        by_key, stored = self._vector.ranked(conn, text, dates=dates)
        lexical = {
            h.item_key: h
            for h in self._keyword.search(
                conn, text, want * anchored.KEYWORD_DEPTH, dates=dates
            )
        }
        if not by_key and not lexical:
            return []

        candidates = set(lexical) | {
            k for k, (z, _) in by_key.items() if z >= anchored.Z_GATE
        }
        uniform = plain(conn, text, sorted(candidates))
        rare = weighted_coverage(conn, text, sorted(candidates))

        asked = len(terms(text))
        anchor = min(anchored.MIN_ANCHOR_TERMS, asked) / asked if asked else 1.0

        scored = []
        for key in candidates:
            z = by_key.get(key, (0.0, 0))[0]
            gate = uniform.get(key, 0.0)
            if not (
                gate >= anchored.WORDS_ALONE
                or (z >= anchored.Z_GATE and gate >= anchor)
            ):
                continue
            words = rare.get(key, 0.0)
            scored.append(
                (
                    max(z, 0.0)
                    + anchored.WORD_WEIGHT * words**anchored.WORD_EXPONENT,
                    key,
                )
            )

        scored.sort(key=lambda pair: (-pair[0], pair[1]))
        keep = scored[: anchored.strong_count([s for s, _ in scored])][:want]
        return self._hits(conn, keep, lexical, by_key, stored)


def report(conn, backend, seeds, label: str) -> dict[str, float]:
    result = evals.run(conn, backend, seeds.queries, k=K)
    print(
        f"{label:12} {result.coverage:>9.3f} {result.mrr:>6.3f} "
        f"{result.hit_rate:>6.3f} {result.noise:>7.1f}"
    )
    return {s.query_id: s.reciprocal_rank for s in result.answerable}


def main() -> None:
    conn = connect(get_settings().db_path)
    seeds = evals.load(SEEDS)
    router, model = _embedder()
    backend = search.build("anchored", embed=router.embed, model=model)

    print("term rarity in this corpus, for the query that started it:")
    total = conn.execute("SELECT COUNT(*) FROM items").fetchone()[0]
    question = "hybrid agentic compute fabric working last week"
    for word, weight in weights(conn, terms(question)).items():
        df = conn.execute(
            "SELECT COUNT(*) FROM items_fts WHERE items_fts MATCH ?",
            (_pattern(conn, word),),
        ).fetchone()[0]
        print(f"  {word:10} in {df:4} of {total}   weight {weight:.3f}")

    print(f"\n{len(seeds.queries)} queries, k={K}\n")
    print(f"{'coverage is':12} {'coverage':>9} {'mrr':>6} {'hits':>6} {'noise':>7}")
    base = report(conn, backend, seeds, "uniform")

    original = anchored.coverage
    anchored.coverage = weighted_coverage
    try:
        report(conn, backend, seeds, "rarity")
    finally:
        anchored.coverage = original

    split = report(
        conn,
        SplitAnchored(backend._keyword, backend._vector),
        seeds,
        "rarity/score",
    )

    # Which queries actually moved. An aggregate over fourteen questions can
    # shift by a whole metric point because one answer slid from first to
    # second, and "one query moved one place" is a different finding from
    # "the ranking got worse".
    print("\nper query, uniform -> rarity in the score:")
    for query_id, before in base.items():
        after = split.get(query_id, 0.0)
        if abs(after - before) > 1e-9:
            print(f"  {query_id:24} rr {before:.2f} -> {after:.2f}")


if __name__ == "__main__":
    main()
