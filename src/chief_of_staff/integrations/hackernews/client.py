# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Hacker News client, via Algolia's search API.

The prototype used the Firebase API, which returns a list of *ids* and then
needs one HTTP call per story -- 1 + N requests to build a list, serially. For
an interactive tool that is merely slow; inside a 7am run across several topics
it is a few hundred sequential round trips.

Algolia's endpoint returns whole story objects, filtered by date server-side, in
a single call per topic. Same data, no key, and the window filter means we never
fetch what we would immediately discard.
"""

from __future__ import annotations

import time
from typing import Any

import httpx

from ...errors import RateLimited, UpstreamError
from ...net.tls import ssl_context

ALGOLIA = "https://hn.algolia.com/api/v1"
SERVICE = "hackernews"

RETRY_STATUS = {429, 500, 502, 503, 504}
MAX_ATTEMPTS = 3
TIMEOUT_S = 20.0


class HackerNewsClient:
    def get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        last: Exception | None = None
        for attempt in range(MAX_ATTEMPTS):
            try:
                response = httpx.get(
                    f"{ALGOLIA}{path}",
                    params=params,
                    verify=ssl_context(),
                    timeout=TIMEOUT_S,
                    headers={"User-Agent": "chief-of-staff"},
                )
            except httpx.HTTPError as exc:
                last = UpstreamError(SERVICE, 0, str(exc))
                if attempt == MAX_ATTEMPTS - 1:
                    raise last from exc
                time.sleep(2.0**attempt)
                continue

            if response.status_code < 400:
                return response.json()

            if response.status_code == 429:
                raise RateLimited(SERVICE, retry_after=None, body=response.text[:200])

            last = UpstreamError(SERVICE, response.status_code, response.text[:200])
            if response.status_code not in RETRY_STATUS or attempt == MAX_ATTEMPTS - 1:
                raise last
            time.sleep(2.0**attempt)

        raise last or UpstreamError(SERVICE, 0, "request failed")

    def search_since(
        self, query: str, since_epoch: int, *, limit: int = 20
    ) -> list[dict[str, Any]]:
        """Stories matching ``query`` created after ``since_epoch``.

        ``search_by_date`` rather than ``search`` so the window is honoured
        exactly; relevance ordering would silently return older popular items
        that the briefing has already reported.

        The two search parameters are not tuning -- they are the difference
        between a usable result and noise. Measured on ``query="AMD"`` over one
        week, counting how many of the first six hits were about AMD:

        * defaults .......................... 0/6
        * ``typoTolerance=false`` ........... 4/6
        * ``+ restrictSearchableAttributes``  6/6

        Algolia is typo-tolerant by default, so a three-letter acronym matches
        "ad" and "and"; short topics are exactly what a work briefing uses.
        Restricting to the title trades some recall for precision on purpose:
        a false positive costs the user attention every single morning, while
        a false negative is invisible.
        """
        payload = self.get(
            "/search_by_date",
            params={
                "query": query,
                "tags": "story",
                "numericFilters": f"created_at_i>{since_epoch}",
                "hitsPerPage": str(max(1, min(limit, 100))),
                "typoTolerance": "false",
                "restrictSearchableAttributes": "title",
            },
        )
        hits = payload.get("hits") or []
        return [hit for hit in hits if isinstance(hit, dict)]
