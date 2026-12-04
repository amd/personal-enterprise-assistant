# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Does splitting the time out of the query fix the rank-8 miss?

The question the user actually asked -- *"find me that slide on Hybrid
Agentic Compute Fabric we were working on last week"* -- returned the right
deck at rank 8, behind weekly status briefings that do not contain the word
"fabric". The diagnosis was that `working`, `last` and `week` are read as
subject matter, so the ranker goes looking for documents about weeks.

This measures the two halves of the remedy separately, because they are
separate claims and either could be the one doing the work:

1. taking the time words out of the query string, and
2. applying the dates as a window instead.

Prints the target's rank under each, so "it helped" has a number.

    source .dev-docs/branch-env.sh && python -I .dev-docs/check_dates.py
"""

from __future__ import annotations

import sys

from chief_of_staff.cli import _embedder, get_settings
from chief_of_staff.search import DateRange, build
from chief_of_staff.storage.db import connect

for _s in (sys.stdout, sys.stderr):
    _s.reconfigure(encoding="utf-8", errors="replace")

TARGET = "AI Chief of Staff"

WHOLE = "find me that slide on Hybrid Agentic Compute Fabric we were working on last week"
TOPIC = "Hybrid Agentic Compute Fabric slide"

# Today is Sunday 2026-10-18, so "last week" is the 12th back to the 6th. Taken
# generously on purpose -- the tool's docstring tells the model to do the same,
# because a document someone worked on last week may have last been *saved*
# the Friday before.
LAST_WEEK = DateRange.parse(after="2026-10-06")


def rank_of(hits: list, title: str) -> str:
    for position, hit in enumerate(hits, start=1):
        if hit.title == title:
            return str(position)
    return f"not in {len(hits)}"


def show(label: str, hits: list) -> None:
    print(f"\n{label}")
    print(f"  target rank: {rank_of(hits, TARGET)} of {len(hits)} returned")
    for position, hit in enumerate(hits[:8], start=1):
        mark = "<-" if hit.title == TARGET else "  "
        when = (hit.when or "")[:10]
        print(f"  {position:2}. {mark} {hit.score:6.3f} {when} {hit.title[:52]}")


def main() -> None:
    router, model = _embedder()
    conn = connect(get_settings().db_path)
    backend = build("anchored", embed=router.embed, model=model)

    show("1. the whole sentence, no dates -- today's behaviour", backend.search(conn, WHOLE, 10))
    show("2. topic only, no dates", backend.search(conn, TOPIC, 10))
    show("3. topic only, after 2026-10-06", backend.search(conn, TOPIC, 10, dates=LAST_WEEK))
    show(
        "4. the whole sentence AND the window -- what the model would send if "
        "it added dates but did not strip the words",
        backend.search(conn, WHOLE, 10, dates=LAST_WEEK),
    )


if __name__ == "__main__":
    main()
