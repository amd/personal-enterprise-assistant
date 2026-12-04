# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Index one OneNote notebook now, rather than over the next dozen syncs.

`OneNoteConnector.MAX_FETCHED_PER_RUN` is 60 because Graph throttles the
content API and the sync runs every 30 minutes -- a source that outlasts the
interval makes single-flight refuse the next sync. That is right for the
scheduler and wrong for "show me this working", where the 764-page backlog
would take a dozen passes and the notebook under test might not be in the
first few.

So this takes one notebook by name and fetches all of it, reusing the
connector's own section walk and item builder rather than reimplementing them
-- the point is to exercise the shipped code, not a copy of it.

Pass the exact notebook title shown in OneNote, in quotes. The default is "Team Notes".

    source .dev-docs/branch-env.sh
    python -I .dev-docs/backfill_onenote.py "Team Notes"
"""

from __future__ import annotations

import sys
import time

from chief_of_staff.briefing.collect import persist
from chief_of_staff.cli import get_settings
from chief_of_staff.connectors.onenote import OneNoteConnector, _to_item, to_text
from chief_of_staff.storage.db import connect
from chief_of_staff.storage.items_repo import ItemsRepo

for _s in (sys.stdout, sys.stderr):
    _s.reconfigure(encoding="utf-8", errors="replace")


def main() -> None:
    wanted = sys.argv[1] if len(sys.argv) > 1 else "Team Notes"
    conn = OneNoteConnector()
    graph = conn._graph()

    roots = ["/me/onenote", *(f"/sites/{s}/onenote" for s in conn._sites())]
    sections = [s for root in roots for s in conn._sections(root) if s["notebook"] == wanted]
    if not sections:
        print(f"No notebook called {wanted!r}. Seen:")
        for root in roots:
            for s in conn._sections(root):
                print("   ", s["notebook"])
        return

    print(f"{wanted}: {len(sections)} sections")
    pages = [(s, p) for s in sections for p in conn._pages(s)]
    print(f"{len(pages)} pages. Fetching -- Graph throttles this, allow ~6s each.\n")

    items = []
    failed = 0
    started = time.monotonic()
    for index, (section, page) in enumerate(pages, start=1):
        try:
            html = conn._content(section["root"], str(page["id"]))
        except Exception as exc:
            failed += 1
            print(f"  {index:4}/{len(pages)}  FAILED {str(page.get('title'))[:40]}: {str(exc)[:70]}")
            continue
        item = _to_item(section, page, to_text(html))
        items.append(item)
        if index % 10 == 0 or index == len(pages):
            rate = (time.monotonic() - started) / index
            left = int(rate * (len(pages) - index))
            print(f"  {index:4}/{len(pages)}  {len(item.body):6} chars  ~{left}s left  {str(item.title)[:38]}")

    store = connect(get_settings().db_path)
    write, clusters, _ = persist(items, ItemsRepo(store), run_id="onenote-backfill")
    print(f"\n{len(items)} pages fetched, {failed} failed")
    print(f"stored: {write.inserted} new, {write.updated} updated, {clusters} clusters")
    print(f"text: {sum(len(i.body) for i in items):,} characters")
    print("\nNow run:  cos index build")


if __name__ == "__main__":
    main()
