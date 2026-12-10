# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""What OneNote actually returns on this account, before any connector exists.

The same discipline as `survey_shared.py`: find out what is there and how big
it is, so the connector's rules come from the data rather than from a guess.

The one thing already known and worth re-proving here is that **`/me/onenote`
is not the whole story**. It returns personal notebooks only, and silently --
no error, no hint that anything is missing. On this account the notebook that
matters is a shared one, so a connector built on `/me` alone would ship,
succeed, and index almost nothing.

What this established, on 2026-10-23:

* `/me/onenote/notebooks` -> **1** notebook. `getRecentNotebooks` -> **7**,
  across three SharePoint sites.
* **The site-wide page listing cannot be used.** Two of the three sites
  refused it: `422 20258 "Sync of this section is not supported"` and
  `400 20266 "The number of maximum sections is exceeded ... we recommend
  getting pages for one section at a time"`. Graph names the remedy itself.
* Walking notebook -> section -> page instead, **all 76 sections succeeded**
  and returned **759 pages** where the site-wide call returned 35. The slow
  route is the only correct one.
* A page's content is HTML with simple entities (`&#39; &amp; &gt; &quot;`),
  absolutely-positioned `div`s around nearly every line, and `img` tags.
  17,019 characters was typical.
* **Fetching is throttled.** One page takes 0.4-0.6s; three hundred took
  1,922s -- about 6s each, nine tenths of it backoff. That is what
  `MAX_FETCHED_PER_RUN` is sized against, and why it is 60 rather than 300:
  the sync runs every 30 minutes, so a 32-minute source would block every
  other one behind single-flight.

    source .dev-docs/branch-env.sh && python -I .dev-docs/survey_onenote.py
"""

from __future__ import annotations

import re
import sys
from collections import Counter
from urllib.parse import unquote, urlparse

from chief_of_staff.integrations.graph.client import GraphClient

for _s in (sys.stdout, sys.stderr):
    _s.reconfigure(encoding="utf-8", errors="replace")


def site_from(web_url: str) -> tuple[str, str]:
    """``(host, /sites/Name)`` out of a oneNoteWebUrl, or ``("", "")``.

    `getRecentNotebooks` returns no id usable against `/me/onenote`, only this
    URL -- so the site path has to be read back out of it before anything can
    be fetched.
    """
    parsed = urlparse(unquote(web_url or ""))
    match = re.match(r"(/sites/[^/]+)", parsed.path or "")
    return (parsed.netloc, match.group(1)) if match else ("", "")


def main() -> None:
    graph = GraphClient()

    print("=== /me/onenote/notebooks  (personal only)")
    try:
        mine = graph.paged("/me/onenote/notebooks", max_items=100)
    except Exception as exc:
        mine = []
        print("  failed:", str(exc)[:160])
    for nb in mine:
        print(f"  {str(nb.get('displayName'))[:60]:62} {nb.get('id', '')[:34]}")
    print(f"  -> {len(mine)} notebooks")

    print("\n=== getRecentNotebooks(includePersonalNotebooks=true)")
    try:
        recent = graph.get(
            "/me/onenote/notebooks/getRecentNotebooks(includePersonalNotebooks=true)"
        ).get("value", [])
    except Exception as exc:
        recent = []
        print("  failed:", str(exc)[:160])

    sites: dict[tuple[str, str], str] = {}
    for nb in recent:
        url = (nb.get("links") or {}).get("oneNoteWebUrl", {}).get("href", "")
        host, path = site_from(url)
        where = f"{host}{path}" if host else "(personal)"
        print(f"  {str(nb.get('displayName'))[:46]:48} {where[:56]}")
        if host:
            sites[(host, path)] = str(nb.get("displayName"))
    print(f"  -> {len(recent)} notebooks, {len(sites)} distinct SharePoint sites")

    print("\n=== pages per site")
    total_pages = 0
    sizes: Counter[str] = Counter()
    sample = None
    for (host, path), name in sites.items():
        try:
            site = graph.get(f"/sites/{host}:{path}")
            site_id = site["id"]
            pages = graph.paged(f"/sites/{site_id}/onenote/pages", max_items=400)
        except Exception as exc:
            print(f"  {name[:40]:42} failed: {str(exc)[:70]}")
            continue
        total_pages += len(pages)
        sizes[name] = len(pages)
        print(f"  {name[:40]:42} {len(pages):4} pages   site={site_id[:40]}")
        if pages and sample is None:
            sample = (site_id, pages[0])

    print(f"\n  -> {total_pages} pages across {len(sizes)} sites")

    if sample is None:
        print("\nNo page to sample; stopping.")
        return

    site_id, page = sample
    print("\n=== one page, as the connector would see it")
    for key in ("id", "title", "createdDateTime", "lastModifiedDateTime"):
        print(f"  {key:22} {str(page.get(key))[:70]}")
    print(f"  {'oneNoteWebUrl':22} {str((page.get('links') or {}).get('oneNoteWebUrl', {}).get('href'))[:70]}")
    parent = (page.get("parentSection") or {}).get("displayName")
    print(f"  {'parentSection':22} {parent}")

    print("\n=== its content")
    try:
        html = graph.get(f"/sites/{site_id}/onenote/pages/{page['id']}/content")
    except Exception as exc:
        print("  failed:", str(exc)[:200])
        return
    # `request` returns {"raw": ...} for a non-JSON body, which HTML is.
    body = html.get("raw", "") if isinstance(html, dict) else str(html)
    print(f"  {len(body)} characters of HTML")
    print("  entities present:", sorted(set(re.findall(r"&#?\w{2,8};", body)))[:12])
    print("  tags present:", [t for t, _ in Counter(re.findall(r"<(\w+)", body)).most_common(12)])
    print("\n  first 400 characters:")
    print("   ", body[:400].replace("\n", "\n    "))


if __name__ == "__main__":
    main()
