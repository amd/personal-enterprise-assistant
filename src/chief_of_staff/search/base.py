# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""What a retrieval backend is, so that more than one can exist.

Until now there was exactly one way to find an item -- a ``LIKE`` scan inlined
in a LangChain tool closure -- which made "is our retrieval any good?"
unanswerable without standing up an agent and a model. Everything here exists to
turn retrieval into something callable on its own, with a connection and a
string, so it can be measured.

``Hit`` deliberately carries the whole row rather than an id. The agent tool
renders source, title, author, url and a clipped body; making it re-query per
hit would turn one statement into n+1 on a connection that is already shared
with the calendar gate and LangGraph's concurrent tool calls.

Scores are **not comparable between backends**. BM25 returns a negative
magnitude, cosine returns 0..1, and ``LikeBackend`` has no ranking at all and
returns 0.0 for everything. Anything combining two backends must fuse *ranks*,
not scores -- see ``HybridBackend``.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Protocol, runtime_checkable

from .dates import DateRange

# The agent's tools cap at 50; the eval wants deeper lists to compute recall.
MAX_LIMIT = 200


@dataclass(frozen=True, slots=True)
class Hit:
    """One retrieved item, with enough of the row to render it."""

    item_key: str
    score: float = 0.0
    source: str = ""
    title: str = ""
    body: str = ""
    author: str | None = None
    url: str | None = None
    # Kept as two fields rather than merged, because they answer different
    # questions and merging them in storage is a bug this codebase has already
    # paid for: `occurs_at` is when the thing happens, `created_at` is when the
    # record came into being. A meeting has both and they differ.
    occurs_at: str | None = None
    created_at: str | None = None
    updated_at: str | None = None
    # Which backend produced this, for eval output and for debugging a hybrid
    # result where the interesting question is always "which half found it?".
    via: str = ""
    # Where inside the item the match was, ready to show: "slide 12", "page 7".
    # Empty when the backend cannot know -- keyword search matches the whole
    # body, and vectors written before migration 012 carry no position -- so a
    # renderer must treat it as optional rather than assume every hit can be
    # cited to a place.
    loc: str = ""
    # The passage that actually matched, when the backend knows which one it
    # was. Empty for keyword search, which matches the body as a whole. A
    # caller showing text to a model should prefer this over ``body``: on a
    # 200-slide deck they are rarely the same thing, and ``body`` starts at
    # slide one regardless of where the answer is.
    excerpt: str = ""
    # Why this item has no body, when something recorded a reason -- "protected
    # by a sensitivity label", "python-docx is not installed". Carried because
    # the alternative was measured on a reviewer: an item with an empty body
    # and no explanation reaches the model as `text: ""`, and the best it can
    # say is "the synced record has no document text", which reads as the
    # product not working. The reason was in the database the whole time.
    unreadable: str = ""

    @property
    def when(self) -> str | None:
        """The date a reader should put on this hit.

        A *presentation* choice, not a claim that the three fields mean the
        same thing -- which is why it lives here and not in the schema. Only
        calendar items carry `occurs_at`: every Teams message, mail and GitHub
        item has it NULL and its real timestamp in `created_at`. Handing the
        agent the raw field meant every non-calendar search result arrived
        dateless, so it could not tell a message from this morning from one
        three weeks old while answering "what did we decide about X".

        `updated_at` sits between them for one source and one reason. For
        mail, Teams and local files it equals `created_at` on every row, so it
        changes nothing. For a document somebody shared it is the real last-
        modified time, and the two genuinely differ -- the deck behind Stage 7
        was created on 8 October and edited on the 12th. Showing the creation
        date there contradicted the search that found it: a date window asks
        whether the item was *worked on* in the period, so a document returned
        for "last week" was being labelled with a date from January.
        """
        return self.occurs_at or self.updated_at or self.created_at


@runtime_checkable
class Backend(Protocol):
    """Anything that can turn a query string into ranked items."""

    name: str

    def search(
        self,
        conn: sqlite3.Connection,
        query: str,
        limit: int,
        *,
        dates: DateRange | None = None,
    ) -> list[Hit]:
        """Rank items for ``query``, optionally restricted to a time window.

        ``dates`` is part of the contract rather than a detail of one backend
        because it has to be applied *before* each one takes its top N. A
        caller cannot add it afterwards without throwing away results it then
        has no way to replace -- see ``dates.DateRange.keys``.
        """
        ...


def clamp(limit: int) -> int:
    return min(max(int(limit), 1), MAX_LIMIT)


def normalise(query: str) -> str:
    """Collapse whitespace. Shared so every backend agrees on what was asked."""
    return " ".join(str(query or "").split())


# -- rank fusion ----------------------------------------------------------

# Reciprocal rank fusion's usual constant. It damps the top of each list so one
# backend's confident first place cannot dominate the other's entire ranking.
RRF_K = 60


@dataclass
class Fused:
    hit: Hit
    score: float = 0.0
    sources: list[str] = field(default_factory=list)


def reciprocal_rank_fusion(
    rankings: Sequence[Sequence[Hit]], *, k: int = RRF_K
) -> list[Hit]:
    """Merge ranked lists by position, never by score.

    The scores are on incomparable scales -- BM25 is an unbounded negative,
    cosine is bounded 0..1 -- so any weighted sum of them would be arithmetic
    performed on a category error. Position is the only thing two backends
    genuinely agree on the meaning of.
    """
    merged: dict[str, Fused] = {}
    for ranking in rankings:
        for index, hit in enumerate(ranking):
            entry = merged.get(hit.item_key)
            if entry is None:
                entry = Fused(hit=hit)
                merged[hit.item_key] = entry
            elif hit.excerpt and not entry.hit.excerpt:
                # Keep the richer row. Only the vector half knows which chunk
                # matched, so it alone arrives with `loc` and `excerpt`; the
                # keyword half matched the body as a whole and carries neither.
                # Without this the winner is whichever list happened to rank
                # the item first, so a document found by *both* could lose its
                # slide number to a coin toss.
                entry.hit = hit
            entry.score += 1.0 / (k + index + 1)
            if hit.via and hit.via not in entry.sources:
                entry.sources.append(hit.via)

    ordered = sorted(merged.values(), key=lambda e: e.score, reverse=True)
    return [
        Hit(
            item_key=entry.hit.item_key,
            score=entry.score,
            source=entry.hit.source,
            title=entry.hit.title,
            body=entry.hit.body,
            author=entry.hit.author,
            url=entry.hit.url,
            occurs_at=entry.hit.occurs_at,
            created_at=entry.hit.created_at,
            updated_at=entry.hit.updated_at,
            via="+".join(entry.sources),
            # Named explicitly, and the reason this list is worth reading
            # twice: every field omitted here is silently dropped, and three
            # were. `hybrid` is the shipped default, so a deck retrieved by it
            # reached the model as the document's opening text with no slide
            # number -- the whole of what migration 012 exists to carry.
            loc=entry.hit.loc,
            excerpt=entry.hit.excerpt,
            unreadable=entry.hit.unreadable,
        )
        for entry in ordered
    ]
