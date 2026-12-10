# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""How much is shared with this account, and in what shape?

The volume decides the design. "Everything shared with me" could be forty
documents or forty thousand, and the difference is whether a connector can
fetch the lot each pass or needs a cursor, a cap and a prioritisation rule.
Guessing would be choosing an architecture on a hunch, and this is the same
question `survey_images.py` answered before image indexing was written.

Also establishes the three things the connector needs and the documentation
does not make obvious: whether `sharedWithMe` returns enough metadata to skip
an unchanged file without downloading it, whether it paginates, and whether
the items carry a usable web URL for citations.

    source .dev-docs/branch-env.sh && python -I .dev-docs/survey_shared.py
"""

from __future__ import annotations

import sys
from collections import Counter
from pathlib import Path

from chief_of_staff.integrations.graph.client import GraphClient

for _s in (sys.stdout, sys.stderr):
    _s.reconfigure(encoding="utf-8", errors="replace")

# What the files connector already knows how to read.
EXTRACTABLE = {".pptx", ".docx", ".pdf", ".xlsx", ".md", ".txt", ".pptm"}


def main() -> None:
    client = GraphClient()
    try:
        payload = client.get("/me/drive/sharedWithMe")
    except Exception as exc:
        print(f"sharedWithMe failed: {type(exc).__name__}: {exc}"[:400])
        return

    items = payload.get("value", [])
    print(f"first page: {len(items)} items")
    print(f"next page?  {'yes' if payload.get('@odata.nextLink') else 'no'}")
    if not items:
        return

    print("\n--- one raw item, to see what metadata arrives ---")
    sample = items[0]
    for key in sorted(sample):
        value = sample[key]
        if isinstance(value, dict):
            value = {k: str(v)[:40] for k, v in list(value.items())[:6]}
        print(f"  {key}: {str(value)[:160]}")

    kinds: Counter[str] = Counter()
    owners: Counter[str] = Counter()
    total_bytes = 0
    extractable = 0
    dated = 0
    sized = 0
    with_url = 0

    for item in items:
        remote = item.get("remoteItem") or item
        name = str(remote.get("name") or item.get("name") or "")
        suffix = Path(name).suffix.lower()
        kinds[suffix or "(folder)" if remote.get("folder") else suffix or "(none)"] += 1
        if suffix in EXTRACTABLE:
            extractable += 1
        size = remote.get("size") or 0
        if size:
            sized += 1
            total_bytes += int(size)
        if remote.get("lastModifiedDateTime"):
            dated += 1
        if remote.get("webUrl") or item.get("webUrl"):
            with_url += 1
        owner = ((remote.get("createdBy") or {}).get("user") or {}).get("displayName")
        if owner:
            owners[owner] += 1

    print(f"\nextractable documents : {extractable} of {len(items)}")
    print(f"carry lastModified    : {dated}  (needed to skip unchanged files)")
    print(f"carry size            : {sized}  (the other half of the fingerprint)")
    print(f"carry a webUrl        : {with_url}  (needed for citations)")
    print(f"total bytes on page   : {total_bytes / 1e6:,.1f} MB")
    print(f"\nby extension: {dict(kinds.most_common(12))}")
    print(f"top sharers : {dict(owners.most_common(6))}")


if __name__ == "__main__":
    main()
