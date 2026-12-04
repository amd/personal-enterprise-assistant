# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Can main's corpus reach the anchor at all?

Stage 2d would make `anchored` the default. Everything measured so far was on
*this* branch's corpus, which is 62% documents, against a seed set written for
documents -- the home ground of the thing being tested. Main's corpus is mail
and Teams, and the gate has never been run against it.

`AnchoredBackend` keeps an item only if it contains **two distinct content
words** of the query (or half of them, whichever is smaller). That threshold
was chosen here, where the median item is a slide or a PDF page. The risk on
main is structural rather than statistical: an item that holds fewer than two
distinct content words *of its own* cannot pass a two-word anchor no matter
what anybody asks. Those items are unreachable, and no seed set is needed to
find them -- which is why this runs before the expensive measurement rather
than after it.

Read-only against main's real database. It opens with `mode=ro` and makes no
model call, so it is safe to run while main is in use.

    python -I .dev-docs/check_anchor_reach.py
"""

from __future__ import annotations

import os
import sqlite3
import statistics
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from chief_of_staff.search.anchored import MIN_ANCHOR_TERMS  # noqa: E402
from chief_of_staff.search.keyword import terms  # noqa: E402

for _s in (sys.stdout, sys.stderr):
    _s.reconfigure(encoding="utf-8", errors="replace")

MAIN_DB = Path(
    os.environ.get("COS_MAIN_DB")
    or Path.home() / "AppData/Local/ChiefOfStaff/cos.db"
)


def pct(n: int, total: int) -> str:
    return f"{100.0 * n / total:5.1f}%" if total else "    --"


def main() -> None:
    if not MAIN_DB.exists():
        print(f"No database at {MAIN_DB}")
        return
    conn = sqlite3.connect(f"file:{MAIN_DB.as_posix()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row

    rows = conn.execute("SELECT source, title, body FROM items").fetchall()
    print(f"{MAIN_DB}\n{len(rows)} items\n")

    by_source: dict[str, list[int]] = {}
    lengths: dict[str, list[int]] = {}
    unreachable: Counter[str] = Counter()
    totals: Counter[str] = Counter()

    for row in rows:
        source = str(row["source"])
        # Exactly what the gate counts: `coverage` divides by `terms(query)`
        # and matches against the item's indexed text, which is title + body.
        content = terms(f"{row['title']} {row['body']}")
        by_source.setdefault(source, []).append(len(content))
        lengths.setdefault(source, []).append(len(str(row["body"] or "")))
        totals[source] += 1
        if len(content) < MIN_ANCHOR_TERMS:
            unreachable[source] += 1

    print(f"Anchor needs {MIN_ANCHOR_TERMS} distinct content words in the item.\n")
    print(f"{'source':18} {'items':>6} {'body chars':>12} {'content words':>16} "
          f"{'< 2 words':>10} {'< 5 words':>10}")
    print(f"{'':18} {'':>6} {'median':>12} {'median':>16} {'unreachable':>10} {'':>10}")

    for source in sorted(totals, key=lambda s: -totals[s]):
        counts = by_source[source]
        thin = sum(1 for c in counts if c < 5)
        print(
            f"{source:18} {totals[source]:6} "
            f"{int(statistics.median(lengths[source])):12} "
            f"{int(statistics.median(counts)):16} "
            f"{pct(unreachable[source], totals[source]):>10} "
            f"{pct(thin, totals[source]):>10}"
        )

    every = [c for counts in by_source.values() for c in counts]
    print(
        f"\n{'ALL':18} {len(every):6} "
        f"{int(statistics.median([x for v in lengths.values() for x in v])):12} "
        f"{int(statistics.median(every)):16} "
        f"{pct(sum(unreachable.values()), len(every)):>10} "
        f"{pct(sum(1 for c in every if c < 5), len(every)):>10}"
    )

    print("\nThe question this answers is only the structural one: an item")
    print("below the threshold cannot be returned by `anchored` for any query.")
    print("It says nothing about whether the *right* item usually clears it --")
    print("that needs real questions, and controls, against this corpus.")

    worst = sorted(totals, key=lambda s: -unreachable[s] / max(totals[s], 1))[:2]
    print("\nExamples from the two worst sources:")
    for source in worst:
        if not unreachable[source]:
            continue
        sample = conn.execute(
            "SELECT title, body FROM items WHERE source = ? LIMIT 400", (source,)
        ).fetchall()
        shown = 0
        for row in sample:
            if len(terms(f"{row['title']} {row['body']}")) < MIN_ANCHOR_TERMS:
                text = " ".join(f"{row['title']} {row['body']}".split())[:70]
                print(f"  [{source}] {text!r}")
                shown += 1
            if shown == 3:
                break


if __name__ == "__main__":
    main()
