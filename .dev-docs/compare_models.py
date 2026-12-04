# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Head-to-head: does EmbeddingGemma 2 actually discriminate better than nomic?

The question is not "which scores higher" -- cosine scales are not comparable
across models. It is **separation**: how far a real answer sits above the
corpus, versus how far a question with *no* answer in the corpus sits above it.
A model that ranks correctly but cannot tell "I found it" from "I found
nothing" will happily feed an unrelated deck into an answer.

So every query is scored as a z against that model's own distribution, and the
figure of merit is the gap between the worst REAL query and the best NONE
query. Positive means a single threshold separates them; negative means no
threshold exists and the model cannot be trusted to decline.

Both models are served by the same locally built llama-server (b11461) so the
only variable is the model.
"""

from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

import httpx
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
for _stream in (sys.stdout, sys.stderr):
    _stream.reconfigure(encoding="utf-8", errors="replace")

from chief_of_staff.config import get_settings  # noqa: E402
from chief_of_staff.search.indexer import embeddable_chunks  # noqa: E402

SAMPLE = 200

# EmbeddingGemma is trained with task prefixes and is used without them at your
# peril; DigUp embeds documents as "title: ... | text: ..." and queries as
# "task: search result | query: ...". nomic-embed-text-v1 has its own pair.
STYLES = {
    "gemma": {
        "port": 18200,
        "doc": lambda title, text: f"title: {title or 'none'} | text: {text}",
        "query": lambda q: f"task: search result | query: {q}",
    },
    "nomic": {
        "port": 18201,
        "doc": lambda title, text: f"search_document: {text}",
        "query": lambda q: f"search_query: {q}",
    },
}

REAL = [
    "status update for our OEM customer engagements",
    "how do we measure inference benchmark performance",
    "competitive comparison against other vendors",
    "which fixes are required before the next release",
    "getting started guide for running models locally",
    "which customers are blocked and why",
    "notes from the working group on benchmark specifications",
    "plans for agent frameworks on the edge",
]
NONE = [
    "recipe for lemon drizzle cake with buttercream",
    "my flight booking to Lisbon next Tuesday",
    "the plumber is coming to fix the kitchen sink",
    "kindergarten enrolment forms for my daughter",
    "best fertiliser for tomato plants in clay soil",
    "the dog needs his vaccination booster",
    "tuning a classical guitar by ear",
    "how long to roast a leg of lamb",
]


def embed(port: int, texts: list[str]) -> np.ndarray:
    out: list[list[float]] = []
    with httpx.Client(timeout=600) as client:
        for start in range(0, len(texts), 16):
            batch = texts[start : start + 16]
            reply = client.post(
                f"http://127.0.0.1:{port}/v1/embeddings",
                json={"input": batch, "model": "m"},
            )
            reply.raise_for_status()
            rows = sorted(reply.json()["data"], key=lambda r: r["index"])
            out.extend(r["embedding"] for r in rows)
    matrix = np.asarray(out, dtype=np.float32)
    norms = np.linalg.norm(matrix, axis=1, keepdims=True)
    return matrix / np.where(norms == 0, 1, norms)


def main() -> None:
    conn = sqlite3.connect(f"file:{get_settings().db_path.as_posix()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        "SELECT title, body FROM items WHERE source='files' AND body != '' "
        "ORDER BY length(body) DESC LIMIT ?",
        (SAMPLE,),
    ).fetchall()
    print(f"corpus: {len(rows)} documents from the real index\n")

    results = {}
    for name, style in STYLES.items():
        docs = [(r["title"], embeddable_chunks(r["title"], r["body"])[0][1]) for r in rows]
        matrix = embed(style["port"], [style["doc"](t, c) for t, c in docs])

        zs: dict[str, list[float]] = {"REAL": [], "NONE": []}
        tops: dict[str, list[float]] = {"REAL": [], "NONE": []}
        for label, queries in (("REAL", REAL), ("NONE", NONE)):
            for query in queries:
                vector = embed(style["port"], [style["query"](query)])[0]
                scores = matrix @ vector
                zs[label].append(float((scores.max() - scores.mean()) / scores.std()))
                tops[label].append(float(scores.max()))
        results[name] = (zs, tops)

    for name, (zs, tops) in results.items():
        print(f"=== {name} ===")
        # Two candidate decision rules. The absolute one turns out to be the
        # one that matters: z asks "does anything stand out", which stays true
        # for a query with no answer, because everything is uniformly low and
        # the maximum of a flat distribution still beats its mean.
        for label, values in (
            ("z-score      ", zs),
            ("absolute cos ", tops),
        ):
            worst_real = min(values["REAL"])
            best_none = max(values["NONE"])
            gap = worst_real - best_none
            verdict = "SEPARABLE" if gap > 0 else "NOT separable"
            print(
                f"  {label} worst REAL {worst_real:6.3f}  best NONE {best_none:6.3f}"
                f"   margin {gap:+.3f}  {verdict}"
            )
        mid = (min(tops["REAL"]) + max(tops["NONE"])) / 2
        print(f"  REAL cos: {' '.join(f'{v:.3f}' for v in sorted(tops['REAL']))}")
        print(f"  NONE cos: {' '.join(f'{v:.3f}' for v in sorted(tops['NONE']))}")
        if min(tops["REAL"]) > max(tops["NONE"]):
            print(f"  -> a cosine floor of {mid:.3f} answers all 8 and declines all 8\n")
        else:
            print("  -> no cosine floor separates them\n")


if __name__ == "__main__":
    main()
