# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The Hacker News connector, and the scopes that drive it.

The search parameters tested here are not cosmetic. Measured on ``query="AMD"``
over one week, the first six hits were 0/6 about AMD with Algolia's defaults and
6/6 with typo tolerance off and matching restricted to the title. A briefing
that reports the wrong stories every morning is worse than one that reports
none, so the assertions pin the parameters rather than the results.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from chief_of_staff.connectors.base import AuthState, FetchContext, Outcome, ScopeRef
from chief_of_staff.connectors.hackernews import MIN_POINTS, HackerNewsConnector
from chief_of_staff.connectors.registry import safe_fetch
from chief_of_staff.errors import UpstreamError
from chief_of_staff.time_utils import Window

NOW = datetime(2026, 9, 24, 15, 0, tzinfo=UTC)
WINDOW = Window(NOW - timedelta(hours=24), NOW, 24, "default")


def ctx(*scopes: ScopeRef, max_items: int = 50) -> FetchContext:
    return FetchContext(window=WINDOW, me="", scopes=scopes, max_items=max_items)


def hit(**over) -> dict:
    payload = {
        "objectID": "1001",
        "title": "AMD ships something",
        "author": "someone",
        "points": 120,
        "num_comments": 45,
        "created_at": "2026-09-24T09:00:00Z",
        "url": "https://example.com/article",
    }
    payload.update(over)
    return payload


class FakeClient:
    def __init__(self, by_topic=None, *, raises=None):
        self._by_topic = by_topic or {}
        self._raises = raises
        self.calls: list[tuple[str, int]] = []
        self.params: dict = {}

    def search_since(self, query, since_epoch, *, limit=20):
        self.calls.append((query, since_epoch))
        if self._raises:
            raise self._raises
        return self._by_topic.get(query, [])


def connector(client) -> HackerNewsConnector:
    made = HackerNewsConnector.__new__(HackerNewsConnector)
    made._client = client  # type: ignore[assignment]
    return made


class TestSearchParameters:
    """Pinned because the defaults are actively wrong for short topics."""

    def test_typo_tolerance_is_disabled_and_title_restricted(self):
        import inspect

        from chief_of_staff.integrations.hackernews.client import HackerNewsClient

        source = inspect.getsource(HackerNewsClient.search_since)
        assert '"typoTolerance": "false"' in source
        assert '"restrictSearchableAttributes": "title"' in source

    def test_searches_by_date_not_relevance(self):
        """Relevance ordering returns older popular stories the briefing has
        already reported."""
        import inspect

        from chief_of_staff.integrations.hackernews.client import HackerNewsClient

        assert "/search_by_date" in inspect.getsource(HackerNewsClient.search_since)


class TestFetch:
    def test_no_topics_is_skipped(self):
        result = connector(FakeClient()).fetch(ctx())
        assert result.outcome is Outcome.SKIPPED

    def test_window_start_becomes_the_epoch_filter(self):
        client = FakeClient()
        connector(client).fetch(ctx(ScopeRef("topic", "AMD")))
        assert client.calls[0] == ("AMD", int(WINDOW.start.timestamp()))

    def test_low_score_stories_are_dropped(self):
        client = FakeClient({"AMD": [hit(points=MIN_POINTS - 1)]})
        result = connector(client).fetch(ctx(ScopeRef("topic", "AMD")))
        assert result.items == []
        assert result.stats["below_min_points"] == 1

    def test_story_at_the_threshold_is_kept(self):
        client = FakeClient({"AMD": [hit(points=MIN_POINTS)]})
        assert connector(client).fetch(ctx(ScopeRef("topic", "AMD"))).items

    def test_a_story_matching_two_topics_appears_once(self):
        """Deduped by HN id, attributed to the heavier topic -- otherwise the
        briefing reports the same story twice with different framing."""
        shared = hit()
        client = FakeClient({"AMD": [shared], "GPU": [shared]})
        result = connector(client).fetch(
            ctx(ScopeRef("topic", "AMD", weight=2.0), ScopeRef("topic", "GPU", weight=1.0))
        )
        assert len(result.items) == 1
        assert result.items[0].raw["topic"] == "AMD"
        assert result.items[0].raw["topic_weight"] == 2.0

    def test_heavier_topic_wins_regardless_of_order(self):
        shared = hit()
        client = FakeClient({"GPU": [shared], "AMD": [shared]})
        result = connector(client).fetch(
            ctx(ScopeRef("topic", "GPU", weight=1.0), ScopeRef("topic", "AMD", weight=3.0))
        )
        assert result.items[0].raw["topic"] == "AMD"

    def test_items_are_ordered_by_weight_then_points(self):
        client = FakeClient(
            {
                "AMD": [hit(objectID="a", points=10)],
                "GPU": [hit(objectID="b", points=500)],
            }
        )
        result = connector(client).fetch(
            ctx(ScopeRef("topic", "AMD", weight=5.0), ScopeRef("topic", "GPU", weight=1.0))
        )
        assert [i.external_id for i in result.items] == ["a", "b"]

    def test_url_points_at_the_discussion_not_the_article(self):
        """The comments are what gets summarised; the article is in raw."""
        client = FakeClient({"AMD": [hit()]})
        item = connector(client).fetch(ctx(ScopeRef("topic", "AMD"))).items[0]
        assert item.url == "https://news.ycombinator.com/item?id=1001"
        assert item.raw["article_url"] == "https://example.com/article"

    def test_one_failing_topic_is_partial(self):
        class Selective(FakeClient):
            def search_since(self, query, since_epoch, *, limit=20):
                if query == "bad":
                    raise UpstreamError("hackernews", 500, "x")
                return [hit()]

        result = connector(Selective()).fetch(
            ctx(ScopeRef("topic", "bad"), ScopeRef("topic", "AMD"))
        )
        assert result.outcome is Outcome.PARTIAL
        assert len(result.items) == 1


class TestSignals:
    def test_every_personal_signal_is_false(self):
        """There is no "me" on Hacker News. Inventing a signal here would
        corrupt ranking against the sources that have real ones."""
        client = FakeClient({"AMD": [hit()]})
        signals = connector(client).fetch(ctx(ScopeRef("topic", "AMD"))).items[0].signals
        assert signals.is_recent
        for field in ("i_authored", "awaiting_me", "mentions_me", "from_chain", "has_deadline"):
            assert getattr(signals, field) is False, field
        assert signals.chain_distance is None


class TestAuth:
    def test_unconfigured_is_not_an_error(self):
        made = connector(FakeClient())
        made.is_configured = lambda: False  # type: ignore[method-assign]
        assert made.check_auth().state is AuthState.NOT_CONFIGURED

    def test_configured_needs_no_credentials(self):
        made = connector(FakeClient())
        made.is_configured = lambda: True  # type: ignore[method-assign]
        status = made.check_auth()
        assert status.state is AuthState.OK
        assert status.account == "public"


class TestNeverRaises:
    @pytest.mark.parametrize("exc", [SystemExit(1), RuntimeError("boom"), TimeoutError("slow")])
    def test_any_failure_becomes_a_result(self, exc):
        result = safe_fetch(connector(FakeClient(raises=exc)), ctx(ScopeRef("topic", "AMD")))
        assert not result.ok
        assert type(exc).__name__ in result.error
