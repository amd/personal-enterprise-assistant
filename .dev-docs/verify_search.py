# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""End-to-end check of document retrieval, through the real search path.

Goes through ``search.build`` rather than reimplementing cosine, so what this
measures is what the agent's ``search_items`` tool will actually return. Two
questions:

1. Do real questions find the right documents?
2. Does the absolute-cosine floor measured on a 200-document sample still
   separate answerable from unanswerable questions now that the corpus is
   581 documents and 6,037 chunks? A threshold that only holds at small
   corpus size is not a threshold.
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
for _stream in (sys.stdout, sys.stderr):
    _stream.reconfigure(encoding="utf-8", errors="replace")

from chief_of_staff.api.paths import bundle_root  # noqa: E402
from chief_of_staff.auth.secrets import SecretStore  # noqa: E402
from chief_of_staff.config import get_settings  # noqa: E402
from chief_of_staff.models.lemonade import Bundle, LemonadeSupervisor  # noqa: E402
from chief_of_staff.search import build, embedder_for  # noqa: E402
from chief_of_staff.storage.db import get_connection  # noqa: E402
from chief_of_staff.storage.vectors_repo import ItemVectorsRepo  # noqa: E402

REAL = [
    "status update for our OEM customer engagements",
    "how do we measure inference benchmark performance",
    "competitive comparison against other vendors",
    "which fixes are required before the next release",
    "getting started guide for running models locally",
    "notes from the working group on benchmark specifications",
]
NONE = [
    "recipe for lemon drizzle cake with buttercream",
    "my flight booking to Lisbon next Tuesday",
    "the plumber is coming to fix the kitchen sink",
    "best fertiliser for tomato plants in clay soil",
    "how long to roast a leg of lamb",
    "tuning a classical guitar by ear",
]


def main() -> None:
    settings = get_settings()
    supervisor = LemonadeSupervisor(
        Bundle(bundle_root()),
        api_key=SecretStore().ensure_random("lemonade.api_key"),
        preferred_port=settings.lemonade.preferred_port,
        attach_ports=tuple(settings.lemonade.attach_ports),
    )
    existing = supervisor.find_existing()
    if existing is None or not existing.base_url:
        raise SystemExit("branch Lemonade not reachable -- source .dev-docs/branch-env.sh")
    embed, model = embedder_for(settings, existing.base_url)
    conn = get_connection(settings.db_path)

    print("=== 1. do real questions find the right documents? (hybrid backend) ===\n")
    backend = build("hybrid", embed=embed, model=model)
    for query in REAL:
        hits = backend.search(conn, query, limit=3)
        print(f'  "{query}"')
        for hit in hits:
            where = Path(hit.url.replace("file:///", "")).parent.name if hit.url else ""
            print(f"      {hit.title[:52]:54} {where[:26]}")
        if not hits:
            print("      (nothing)")
        print()

    print("=== 2. does the cosine floor separate the two groups in this index? ===\n")
    stored = ItemVectorsRepo(conn).load(model)
    if not stored.keys:
        raise SystemExit("Index documents before measuring cosine separation.")
    matrix = np.frombuffer(stored.buffer, dtype=np.float32).reshape(len(stored.keys), stored.dim)
    norms = np.linalg.norm(matrix, axis=1)
    norms = np.where(norms == 0, 1, norms)

    tops: dict[str, list[float]] = {"REAL": [], "NONE": []}
    for label, queries in (("REAL", REAL), ("NONE", NONE)):
        for query in queries:
            # The same prompt the stored vectors were built under -- an
            # asymmetric model scored with the wrong side of the pair measures
            # nothing.
            vector = np.asarray(embed([query])[0], dtype=np.float32)
            scores = (matrix @ vector) / (norms * np.linalg.norm(vector))
            tops[label].append(float(scores.max()))

    worst_real, best_none = min(tops["REAL"]), max(tops["NONE"])
    print(f"  REAL cos: {' '.join(f'{v:.3f}' for v in sorted(tops['REAL']))}")
    print(f"  NONE cos: {' '.join(f'{v:.3f}' for v in sorted(tops['NONE']))}")
    print(f"\n  worst answerable {worst_real:.3f}   best unanswerable {best_none:.3f}"
          f"   margin {worst_real - best_none:+.3f}")
    if worst_real > best_none:
        print(f"  -> a floor of {(worst_real + best_none) / 2:.3f} is correct on all "
              f"{len(REAL) + len(NONE)} queries")
    else:
        print("  -> NO floor separates them at this corpus size")


if __name__ == "__main__":
    main()
