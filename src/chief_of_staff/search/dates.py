# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Restricting a search to a time window, before anything is ranked.

The case this exists for: *"find me that slide on Hybrid Agentic Compute
Fabric we were working on last week"*. Sent to the matcher whole, that question
reduces to seven content words, and three of them -- `working`, `last`, `week`
-- are the user saying **when**, not **what**. The ranker cannot tell the
difference, so it looks for documents about last weeks, and every weekly status
briefing in the corpus is about last weeks. Measured on the branch index: the
right deck came back at **rank 8**, behind two documents that do not contain
the word "fabric" at all.

So the time part has to leave the query string and arrive as a bound. That is
the conventional answer in retrieval and it is the only one available here --
no amount of better embedding makes "last week" mean a date, because it is not
a statement about subject matter at all.

**An item is in the window when its life overlaps the window**, not when some
single chosen timestamp falls inside it. The columns disagree about what they
mean per source, and the disagreement is load-bearing:

* `files` writes the file's mtime to both `created_at` and `updated_at`.
* `shared` writes Graph's `createdDateTime` and `lastModifiedDateTime`, which
  genuinely differ -- the deck above was created on the 8th and edited on the
  12th.
* `outlook_calendar` is the only source with `occurs_at`, and for a meeting
  that is the date a reader means.

Picking one column would therefore answer a different question per source.
Overlap asks the question the user asked: *was this thing alive in that
window?* A document created last year and edited last week passes "after last
Monday", which is exactly right for "we were working on it last week", and a
single-column rule on `created_at` would miss it.

None of these columns is a fetch timestamp -- verified on the branch index,
where `files`, `outlook_mail` and `teams` have `updated_at == created_at` for
every row and the other two carry real upstream stamps. `last_seen_at` is the
sync clock and is deliberately not consulted: filtering on it would mean
"things we happened to download recently", which is never what anyone asks.

Bounds are snapped to whole days (``after`` to midnight, ``before`` to the last
instant). Stamps are compared as strings -- they are all UTC ISO-8601 with a
trailing ``Z``, so that is ordering-correct -- but some carry fractional
seconds and some do not, which makes ``...:12.5Z`` sort *before* ``...:12Z``.
Snapping keeps every comparison a day away from any boundary, so the one-second
ambiguity can never decide a result.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime, time

from ..time_utils import isoformat

# The latest and earliest moments an item can be said to exist at, expressed
# over the three columns that carry real upstream time.
#
# `COALESCE` to a sentinel rather than to another column, because SQLite's
# scalar `max()` returns NULL if *any* argument is NULL -- so one missing
# column would erase the other two. The empty string sorts below every ISO
# stamp and "9999" above every one, which makes each sentinel invisible to the
# aggregate it sits in.
LATEST = "max(COALESCE({a}occurs_at, ''), COALESCE({a}updated_at, ''), COALESCE({a}created_at, ''))"
EARLIEST = (
    "min(COALESCE({a}occurs_at, '9999'), COALESCE({a}updated_at, '9999'), "
    "COALESCE({a}created_at, '9999'))"
)


@dataclass(frozen=True, slots=True)
class DateRange:
    """A half-open-ish window over when an item was current. Both ends optional."""

    after: datetime | None = None
    before: datetime | None = None

    @property
    def empty(self) -> bool:
        """True when this constrains nothing, so callers can skip the work."""
        return self.after is None and self.before is None

    @classmethod
    def parse(cls, after: str = "", before: str = "") -> DateRange | None:
        """Build from two date strings, or return ``None`` if neither is given.

        Accepts a bare ``YYYY-MM-DD`` as well as a full ISO stamp, because the
        caller is a language model reading a date off a system prompt and the
        short form is what it will write. Raises ``ValueError`` on anything
        else rather than ignoring it: a filter that silently did not apply is
        worse than one that failed, since the model would report a confident
        answer about the wrong period.
        """
        start = _bound(after, end_of_day=False)
        end = _bound(before, end_of_day=True)
        if start is None and end is None:
            return None
        return cls(after=start, before=end)

    def clause(self, alias: str = "") -> tuple[str, list[str]]:
        """``(" AND ...", params)`` to append to a WHERE over ``items``.

        Returns an empty string when there is nothing to add, so callers can
        concatenate unconditionally.
        """
        parts: list[str] = []
        params: list[str] = []
        prefix = f"{alias}." if alias else ""
        if self.after is not None:
            parts.append(f" AND {LATEST.format(a=prefix)} >= ?")
            params.append(isoformat(self.after))
        if self.before is not None:
            parts.append(f" AND {EARLIEST.format(a=prefix)} <= ?")
            params.append(isoformat(self.before))
        return "".join(parts), params

    def keys(self, conn: sqlite3.Connection) -> set[str]:
        """Every ``item_key`` inside the window.

        For the vector path, which has no SQL to add a clause to: it ranks a
        matrix of embeddings and never sees the items table until it fetches
        rows for the winners. Filtering there has to happen *before* the top-N
        is taken -- a filter applied afterwards would discard the matches the
        caller asked for and return fewer than it could have.

        One scan of a table this size is microseconds, and it buys the vector
        half the same window the keyword half gets from its WHERE.
        """
        where, params = self.clause()
        rows = conn.execute(
            f"SELECT item_key FROM items WHERE 1=1{where}", params  # noqa: S608
        ).fetchall()
        return {str(row[0]) for row in rows}


def _bound(value: str, *, end_of_day: bool) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(
            f"{text!r} is not a date. Use YYYY-MM-DD."
        ) from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    if parsed.time() == time.min:
        # A bare date. Read it as the whole day -- "before 2026-10-17" means
        # through the end of the 17th, not "by midnight as it began", which
        # would silently exclude the day the user named.
        return parsed.replace(hour=23, minute=59, second=59) if end_of_day else parsed
    return parsed
