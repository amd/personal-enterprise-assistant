# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Does ranking on `meaning` move anything, on the real index?

The safety claim behind Stage 2's first commit is that z-scoring is an affine
transform of the cosines, so a text-only corpus ranks identically. That is
provable on paper and pinned by a property test, but the index is live and the
cost of being wrong is "text retrieval silently changed for every user" -- so
it is worth one run against the real 581 documents rather than only the
argument.

Prints the top-10 by each rule and the first position where they differ.

    source .dev-docs/branch-env.sh && python -I .dev-docs/check_rank_neutral.py
"""

from __future__ import annotations

import numpy as np

from chief_of_staff.cli import _embedder, get_settings
from chief_of_staff.search.vector import _sets_scale, cosine, meaning
from chief_of_staff.storage.db import connect
from chief_of_staff.storage.vectors_repo import ItemVectorsRepo

QUERIES = [
    "how is inference benchmark performance measured",
    "OEM customer engagement status",
    "what did we decide about the memory bandwidth bottleneck",
    "npu driver release schedule",
    "lemon drizzle cake",
]


def main() -> None:
    settings = get_settings()
    conn = connect(settings.db_path)
    router, model = _embedder()
    embed = router.embed
    stored = ItemVectorsRepo(conn).load(model)
    print(f"{len(stored.keys)} vectors, dim {stored.dim}, model {model}")

    matrix = np.frombuffer(stored.buffer, dtype="<f4").reshape(len(stored.keys), stored.dim)
    modalities = np.asarray(stored.modalities)
    scale = _sets_scale(stored.chunk_indexes, modalities)
    print(f"modalities: {dict(zip(*np.unique(modalities, return_counts=True)))}")
    print(f"rows setting the scale: {int(scale.sum())} of {len(scale)}")

    for text in QUERIES:
        raw = cosine(matrix, np.asarray(embed([text])[0], dtype=np.float32))
        z = meaning(raw, modalities, scale)
        by_cosine, by_z = np.argsort(-raw), np.argsort(-z)
        differs = next(
            (i for i in range(len(raw)) if by_cosine[i] != by_z[i]), None
        )
        print(
            f"\n{text!r}\n  top cosine {raw[by_cosine[0]]:.3f}  top z {z[by_z[0]]:+.2f}"
            f"  first divergence: {differs if differs is not None else 'none'}"
        )


if __name__ == "__main__":
    main()
