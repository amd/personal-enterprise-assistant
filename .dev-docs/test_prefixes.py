# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Does EmbeddingGemma 2's task prefix change the ranking, on the real miss?

The model is trained for *asymmetric* retrieval: a query carries
`task: search result | query: ...` and a document carries
`title: ... | text: ...`. We send both raw, which the model card says "still
works but reduces precision". That is a claim worth a number rather than a
shrug, because the alternative costs a full re-embed of the corpus.

Scoped to a subset on purpose. Re-embedding 1,085 items to answer "would this
help?" is an hour of GPU to find out; a few dozen documents that include the
known miss and the documents that beat it answer the same question in a
minute, and wrongly only if the effect does not generalise -- which a seed-set
run afterwards would catch.

    source .dev-docs/branch-env.sh && python -I .dev-docs/test_prefixes.py
"""

from __future__ import annotations

import sys

import numpy as np

from chief_of_staff.cli import _embedder, get_settings
from chief_of_staff.search.indexer import embeddable_chunks
from chief_of_staff.storage.db import connect

for _s in (sys.stdout, sys.stderr):
    _s.reconfigure(encoding="utf-8", errors="replace")

QUERY = "find me that slide on Hybrid Agentic Compute Fabric we were working on last week"
TARGET = "AI Chief of Staff"

# The documents that beat the target, plus a spread of others, so the subset
# is not rigged in the target's favour.
COMPETITORS = [
    "Agentic AI Workshop",
    "Assistant Proof of Concept",
    "Client Status Briefings",
    "AI Vision and Roadmap Review",
    "AI Assistant Requirements Status",
    "Software Enablement Workshop",
    "Weekly Status Briefings",
    "Driver Enablement Workshop",
    "AI Hardware Workshop",
]


def unit(vectors: list[list[float]]) -> np.ndarray:
    matrix = np.asarray(vectors, dtype=np.float32)
    norms = np.linalg.norm(matrix, axis=1, keepdims=True)
    return matrix / np.where(norms == 0, 1, norms)


def rank_of(scores: dict[str, float], title: str) -> int:
    ordered = sorted(scores, key=lambda t: -scores[t])
    return ordered.index(title) + 1


def main() -> None:
    router, model = _embedder()
    conn = connect(get_settings().db_path)

    wanted = [TARGET, *COMPETITORS]
    rows = conn.execute(
        "SELECT title, body FROM items WHERE title IN (%s)" % ",".join("?" * len(wanted)),
        wanted,
    ).fetchall()
    print(f"{len(rows)} documents in the subset, model {model}\n")

    plain: dict[str, float] = {}
    prefixed: dict[str, float] = {}

    query_plain = unit(router.embed([QUERY]))[0]
    query_prefixed = unit(router.embed([f"task: search result | query: {QUERY}"]))[0]

    for row in rows:
        title, body = str(row["title"]), str(row["body"])
        chunks = [text for _, text in embeddable_chunks(title, body)]
        # Only the first few chunks: this is about the prefix, not about
        # re-measuring max-pooling over a whole deck.
        chunks = chunks[:12]

        a = unit(router.embed(chunks))
        plain[title] = float(np.max(a @ query_plain))

        # The documented document form. `embeddable_chunks` already prepends
        # the title as "{title}\n\n{text}", so the title is stripped back off
        # before being re-attached the way the model expects.
        shaped = [f"title: {title} | text: {c.split(chr(10) + chr(10), 1)[-1]}" for c in chunks]
        b = unit(router.embed(shaped))
        prefixed[title] = float(np.max(b @ query_prefixed))

    print(f"{'document':44} {'plain':>7} {'prefix':>7}")
    for title in sorted(plain, key=lambda t: -plain[t]):
        print(f"{title[:44]:44} {plain[title]:7.3f} {prefixed[title]:7.3f}")

    print(f"\ntarget rank, as sent today : {rank_of(plain, TARGET)} of {len(plain)}")
    print(f"target rank, with prefixes : {rank_of(prefixed, TARGET)} of {len(prefixed)}")

    # Separation between the target and the best competitor: the number that
    # decides whether the right answer is reachable at all.
    for name, scores in (("plain", plain), ("prefix", prefixed)):
        best_other = max(s for t, s in scores.items() if t != TARGET)
        print(f"{name:>6}: target {scores[TARGET]:.3f} vs best other {best_other:.3f} "
              f"-> margin {scores[TARGET] - best_other:+.3f}")


if __name__ == "__main__":
    main()
