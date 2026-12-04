# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Hacker News connector: industry news matching configured topics.

The odd one out, and worth being explicit about why. Every other source carries
personal signal -- someone addressed you, assigned you, invited you. Hacker News
carries none: there is no "me" on HN, so ``awaiting_me``, ``from_chain`` and
``i_authored`` are false for every item and always will be.

That makes ranking entirely a function of *topic* and *popularity*, which is
what the scope ``weight`` is for. A story is in the briefing because the user
said this subject matters, not because HN thought it was interesting.

Deliberately topic-scoped rather than front-page: a work briefing that dumps the
day's general HN front page has stopped being about the user's work.
"""

from __future__ import annotations

from typing import Any

from ..errors import CosError
from ..integrations.hackernews.client import HackerNewsClient
from ..time_utils import parse_iso
from .base import (
    AuthState,
    AuthStatus,
    FetchContext,
    FetchResult,
    Item,
    Outcome,
    Signals,
)
from .registry import register
from .text import clean_text

SOURCE = "hackernews"

BODY_CHARS = 4_000
PER_TOPIC = 20

# Below this, a story has not been read by enough people to be signal yet. HN's
# front page turns over fast and low-score new posts are mostly noise.
MIN_POINTS = 5


class HackerNewsConnector:
    name = SOURCE
    # Public, anonymous API. There is nothing to sign in to -- its
    # NOT_CONFIGURED state is about which topics to watch, not credentials.
    credential = "none"

    def __init__(self, client: HackerNewsClient | None = None) -> None:
        self._client = client or HackerNewsClient()

    # -- contract ---------------------------------------------------------

    def is_configured(self) -> bool:
        from ..config import get_settings
        from ..storage.db import get_connection
        from ..storage.scopes_repo import ScopesRepo

        try:
            settings = get_settings()
            repo = ScopesRepo(get_connection(settings.db_path))
            return bool([s for s in repo.list(SOURCE, enabled_only=True) if s.kind == "topic"])
        except CosError:
            return False

    def check_auth(self) -> AuthStatus:
        """Nothing to authenticate. Configuration is the only question."""
        if not self.is_configured():
            return AuthStatus(
                source=SOURCE,
                state=AuthState.NOT_CONFIGURED,
                detail="No topics configured.",
                remedy='cos scopes add hackernews topic "local LLM inference"',
            )
        return AuthStatus(source=SOURCE, state=AuthState.OK, account="public")

    def fetch(self, ctx: FetchContext) -> FetchResult:
        topics = ctx.of_kind("topic")
        if not topics:
            return FetchResult(
                source=SOURCE, outcome=Outcome.SKIPPED, error="No topics configured."
            )

        since = int(ctx.window.start.timestamp())
        weights = {scope.value: scope.weight for scope in ctx.scopes if scope.kind == "topic"}

        # One story can match several topics. Keyed by HN id so it appears once,
        # attributed to the highest-weighted topic that found it.
        by_id: dict[str, Item] = {}
        failures: list[str] = []
        below_threshold = 0

        for topic in topics:
            try:
                hits = self._client.search_since(topic, since, limit=PER_TOPIC)
            except CosError as exc:
                failures.append(f"{topic}: {exc}")
                continue

            for hit in hits:
                if int(hit.get("points") or 0) < MIN_POINTS:
                    below_threshold += 1
                    continue
                item = self._to_item(hit, topic, weights.get(topic, 1.0))
                existing = by_id.get(item.external_id)
                if existing is None or item.raw["topic_weight"] > existing.raw["topic_weight"]:
                    by_id[item.external_id] = item

        items = sorted(
            by_id.values(),
            key=lambda i: (i.raw["topic_weight"], i.raw["points"]),
            reverse=True,
        )[: ctx.max_items]

        outcome = Outcome.OK
        if failures:
            outcome = Outcome.PARTIAL if items else Outcome.FAILED

        return FetchResult(
            source=SOURCE,
            items=items,
            outcome=outcome,
            error="; ".join(failures)[:500],
            stats={
                "topics": len(topics),
                "topics_failed": len(failures),
                "below_min_points": below_threshold,
                "min_points": MIN_POINTS,
            },
        )

    # -- mapping ----------------------------------------------------------

    def _to_item(self, hit: dict[str, Any], topic: str, weight: float) -> Item:
        hn_id = str(hit.get("objectID") or "")
        created = hit.get("created_at")
        # Ask HN and Show HN posts carry their text here; link posts do not.
        body = clean_text(hit.get("story_text"))

        return Item(
            source=SOURCE,
            kind="story",
            external_id=hn_id,
            title=str(hit.get("title") or "(untitled)"),
            # The HN discussion, not the linked article: the comments are what
            # the briefing is summarising, and the article URL is in raw.
            url=f"https://news.ycombinator.com/item?id={hn_id}",
            body=body[:BODY_CHARS],
            author=str(hit.get("author") or ""),
            scope=topic,
            created_at=parse_iso(created) if created else None,
            updated_at=parse_iso(created) if created else None,
            thread_key=None,
            # Every signal here is false, and that is the honest answer -- see
            # the module docstring. Inventing one would corrupt ranking for the
            # sources that have real signal.
            signals=Signals(is_recent=True),
            raw={
                "topic": topic,
                "topic_weight": weight,
                "points": int(hit.get("points") or 0),
                "num_comments": int(hit.get("num_comments") or 0),
                "article_url": hit.get("url") or "",
            },
        )


@register(SOURCE)
def _build() -> HackerNewsConnector:
    return HackerNewsConnector()
