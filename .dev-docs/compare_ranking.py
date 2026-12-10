# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Score every retrieval rule against the document seed set, side by side.

This is the A/B harness for Stage 2c. The absolute numbers are not the point
and some of them cannot reach 1.0 by construction -- "summarise the agent pc
strategy work" expects fifteen clusters and k is ten. What matters is that
every rule is scored on the same seeds with the same metric, so the comparison
between rows is sound even where a row's value is capped.

Read `noise` alongside `coverage` or the comparison is worthless. Coverage can
only be gamed one way: a rule that returns more scores at least as well, so
"return everything" is the optimum if nothing counts the cost. `noise` is the
mean number of results returned for the two control questions, which this
corpus genuinely cannot answer.

    source .dev-docs/branch-env.sh && python -I .dev-docs/compare_ranking.py
"""

from __future__ import annotations

from pathlib import Path

from chief_of_staff import evals, search
from chief_of_staff.cli import _embedder, get_settings
from chief_of_staff.storage.db import connect

SEEDS = Path(__file__).parent / "seeds-docs.json"
K = 10


def main() -> None:
    conn = connect(get_settings().db_path)
    seeds = evals.load(SEEDS)
    router, model = _embedder()
    embed = router.embed
    print(f"{len(seeds.queries)} queries, k={K}, model {model}\n")

    backends = [
        search.build("fts5"),
        search.build("vector", embed=embed, model=model),
        search.build("hybrid", embed=embed, model=model),
        search.build("anchored", embed=embed, model=model),
    ]

    print(f"{'backend':10} {'coverage':>9} {'mrr':>6} {'hits':>6} {'noise':>7}")
    reports = []
    for backend in backends:
        report = evals.run(conn, backend, seeds.queries, k=K)
        reports.append(report)
        if report.error:
            print(f"{backend.name:10} ERROR {report.error[:60]}")
            continue
        print(
            f"{backend.name:10} {report.coverage:>9.3f} {report.mrr:>6.3f} "
            f"{report.hit_rate:>6.3f} {report.noise:>7.1f}"
        )

    for report in reports:
        if report.error:
            continue
        print(f"\n--- {report.backend} ---")
        for score in report.answerable:
            flag = " " if score.hit else "!"
            print(
                f" {flag} {score.query_id:24} cov {score.coverage:.2f} "
                f"rr {score.reciprocal_rank:.2f}  ({len(score.found)}/"
                f"{len(score.found) + len(score.missing)})"
            )
        for score in report.controls:
            print(f"   {score.query_id:24} returned {score.returned}")


if __name__ == "__main__":
    main()
