# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The calendar connector.

Two behaviours here are load-bearing and easy to regress:

``TestEventTime`` pins the UTC assumption. Graph returns a naive timestamp next
to a *Windows* zone name, so anything that parses the timestamp without pinning
the zone produces a plausible-looking time that is wrong by the offset. The
connector asks for UTC and refuses anything else rather than guessing.

``TestConflicts`` covers the one calendar signal worth ranking on. It is a pure
interval comparison, which means it can be tested exhaustively and never needs
a model.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from chief_of_staff.connectors.base import FetchContext, Item
from chief_of_staff.connectors.outlook_calendar import (
    ADDRESSABLE_LOOKAHEAD_DAYS,
    BODY_CHARS,
    BRIEFING_LOOKAHEAD_HOURS,
    OutlookCalendarConnector,
    _event_time,
    find_conflicts,
)
from chief_of_staff.connectors.registry import safe_fetch
from chief_of_staff.time_utils import Window

NOW = datetime(2026, 9, 24, 15, 0, tzinfo=UTC)
WINDOW = Window(NOW - timedelta(hours=24), NOW, 24, "default")
ME = "you@example.com"


def ctx(**kwargs) -> FetchContext:
    return FetchContext(window=WINDOW, me=ME, **kwargs)


def event(
    *,
    organizer: str = "a@example.com",
    attendees: tuple[str, ...] = (ME,),
    response: str = "accepted",
    start: str = "2026-09-24T16:00:00.0000000",
    end: str = "2026-09-24T17:00:00.0000000",
    is_organizer: bool = False,
    **extra,
) -> dict:
    payload = {
        "id": extra.pop("id", "e1"),
        "subject": extra.pop("subject", "Design review"),
        "start": {"dateTime": start, "timeZone": "UTC"},
        "end": {"dateTime": end, "timeZone": "UTC"},
        "organizer": {"emailAddress": {"address": organizer, "name": "Org"}},
        "attendees": [{"emailAddress": {"address": a}} for a in attendees],
        "responseStatus": {"response": response},
        "isOrganizer": is_organizer,
        "bodyPreview": "agenda",
    }
    payload.update(extra)
    return payload


def item_of(payload: dict, *, briefing_end=None, **kwargs) -> Item:
    connector = OutlookCalendarConnector.__new__(OutlookCalendarConnector)
    response = str(payload.get("responseStatus", {}).get("response", "")).lower()
    context = ctx(**kwargs)
    horizon = briefing_end or (
        context.window.end + timedelta(hours=BRIEFING_LOOKAHEAD_HOURS)
    )
    return connector._to_item(payload, context, response, horizon)


class FakeGraph:
    """Enough of GraphClient to drive fetch() without a network."""

    def __init__(self, events: list[dict]) -> None:
        self._events = events
        self.params: dict = {}
        self.headers: dict = {}

    def paged(self, _path, *, params=None, extra_headers=None, max_items=200):
        self.params = params or {}
        self.headers = extra_headers or {}
        return self._events[:max_items]


class TestEventTime:
    def test_parses_utc_to_aware(self):
        parsed = _event_time({"dateTime": "2026-09-24T16:00:00.0000000", "timeZone": "UTC"})
        assert parsed == datetime(2026, 9, 24, 16, 0, tzinfo=UTC)
        assert parsed.tzinfo is not None

    def test_truncates_seven_digit_fraction(self):
        """Graph emits 7 fractional digits; fromisoformat accepts at most 6."""
        assert _event_time({"dateTime": "2026-09-24T16:00:00.1234567", "timeZone": "UTC"})

    def test_accepts_missing_fraction(self):
        assert _event_time({"dateTime": "2026-09-24T16:00:00", "timeZone": "UTC"})

    def test_rejects_non_utc_rather_than_guessing(self):
        """A Windows zone name cannot be parsed, and guessing is wrong by the
        offset in a way that still looks plausible."""
        with pytest.raises(ValueError, match="Expected UTC"):
            _event_time({"dateTime": "2026-09-24T16:00:00", "timeZone": "Pacific Standard Time"})

    @pytest.mark.parametrize("slot", [None, {}, {"dateTime": ""}])
    def test_missing_time_is_none(self, slot):
        assert _event_time(slot) is None


class TestSignals:
    def test_unanswered_invitation_is_awaiting_me(self):
        assert item_of(event(response="notResponded")).signals.awaiting_me

    @pytest.mark.parametrize("response", ["none", "notResponded", "NOTRESPONDED"])
    def test_both_spellings_of_no_response(self, response):
        """Graph spells 'no response' differently depending on how the event
        was created."""
        assert item_of(event(response=response)).signals.awaiting_me

    # Measured on a real calendar: the bare "unanswered" test fired on 6 of 10
    # events and 3 were wrong. Graph reports every OOO block, holiday and
    # cancelled meeting as notResponded forever, because nobody ever responds
    # to them.
    def test_an_all_day_block_is_not_awaiting_me(self):
        """Someone else's PTO is information about them, never your action."""
        payload = event(response="notResponded", subject="BenC OOO: PTO", isAllDay=True)
        assert not item_of(payload).signals.awaiting_me

    def test_a_cancelled_meeting_is_not_awaiting_me(self):
        """A cancellation frees a slot -- worth surfacing, never an action."""
        payload = event(response="notResponded", isCancelled=True)
        assert not item_of(payload).signals.awaiting_me

    @pytest.mark.parametrize("show_as", ["free", "oof", "workingElsewhere", "FREE"])
    def test_non_committing_events_are_not_awaiting_me(self, show_as):
        """An organizer who marks an event free is broadcasting, not asking."""
        payload = event(response="notResponded", showAs=show_as)
        assert not item_of(payload).signals.awaiting_me

    @pytest.mark.parametrize("show_as", ["busy", "tentative"])
    def test_a_real_invitation_still_is_awaiting_me(self, show_as):
        """The fix must not silence the three events that were correct."""
        payload = event(response="notResponded", showAs=show_as)
        assert item_of(payload).signals.awaiting_me

    def test_cancelled_events_are_still_kept_as_items(self):
        """Not an action, but still news the briefing should carry."""
        payload = event(response="notResponded", isCancelled=True)
        assert item_of(payload).raw["is_cancelled"]

    def test_accepted_is_not_awaiting_me(self):
        assert not item_of(event(response="accepted")).signals.awaiting_me

    def test_organizer_is_not_awaiting_me(self):
        """Graph reports the organizer's own response as 'organizer', which is
        not a pending action."""
        item = item_of(event(organizer=ME, response="organizer", is_organizer=True))
        assert item.signals.i_authored
        assert not item.signals.awaiting_me

    def test_explicit_attendee_role_overrides_matching_address(self):
        assert not item_of(event(organizer=ME, is_organizer=False)).signals.i_authored

    def test_organizer_detected_by_address_when_flag_absent(self):
        payload = event(organizer=ME, response="organizer")
        payload.pop("isOrganizer")
        assert item_of(payload).signals.i_authored

    def test_has_deadline_is_never_set(self):
        """Every event has a start time, so a deadline flag would be true of
        all of them and rank nothing."""
        payload = event(subject="Ship by Friday", bodyPreview="due ASAP")
        assert not item_of(payload).signals.has_deadline

    def test_chain_distance_from_organizer(self):
        item = item_of(event(organizer="boss@example.com"), chain={"boss@example.com": 1})
        assert item.signals.from_chain
        assert item.signals.chain_distance == 1

    def test_off_chain_organizer(self):
        item = item_of(event(organizer="vendor@example.com"))
        assert not item.signals.from_chain
        assert item.signals.chain_distance is None


class TestMapping:
    def test_span_goes_on_occurs_and_ends(self):
        item = item_of(event())
        assert item.occurs_at == datetime(2026, 9, 24, 16, 0, tzinfo=UTC)
        assert item.ends_at == datetime(2026, 9, 24, 17, 0, tzinfo=UTC)

    def test_record_dates_are_not_the_meeting_slot(self):
        """A two-week OOO created last month changed once and happens later.
        Conflating the two reported the block's end date as "when it changed"
        -- caught on the first live fetch."""
        item = item_of(
            event(
                createdDateTime="2026-08-01T09:00:00Z",
                lastModifiedDateTime="2026-08-02T09:00:00Z",
            )
        )
        assert item.created_at == datetime(2026, 8, 1, 9, 0, tzinfo=UTC)
        assert item.updated_at == datetime(2026, 8, 2, 9, 0, tzinfo=UTC)
        assert item.occurs_at == datetime(2026, 9, 24, 16, 0, tzinfo=UTC)

    def test_missing_record_dates_are_none_not_invented(self):
        item = item_of(event())
        assert item.created_at is None
        assert item.updated_at is None

    def test_recurring_occurrence_clusters_under_its_series(self):
        item = item_of(event(seriesMasterId="series-1"))
        assert item.thread_key == "series-1"

    def test_single_event_has_no_thread(self):
        assert item_of(event()).thread_key is None

    def test_body_is_capped(self):
        payload = event(body={"contentType": "text", "content": "x" * (BODY_CHARS * 2)})
        assert len(item_of(payload).body) == BODY_CHARS

    def test_falls_back_to_preview(self):
        assert item_of(event()).body == "agenda"

    def test_item_key_shape(self):
        assert item_of(event()).item_key == "outlook_calendar:event:e1"


class TestConflicts:
    def _item(self, ext_id: str, start_h: int, end_h: int, *, all_day: bool = False) -> Item:
        return Item(
            source="outlook_calendar",
            kind="event",
            external_id=ext_id,
            title=f"Meeting {ext_id}",
            occurs_at=datetime(2026, 9, 24, start_h, tzinfo=UTC),
            ends_at=datetime(2026, 9, 24, end_h, tzinfo=UTC),
            raw={"is_all_day": all_day},
        )

    def test_overlap_is_mutual(self):
        conflicts = find_conflicts([self._item("a", 14, 15), self._item("b", 14, 15)])
        assert conflicts["a"] == ["Meeting b"]
        assert conflicts["b"] == ["Meeting a"]

    def test_partial_overlap_counts(self):
        assert find_conflicts([self._item("a", 14, 16), self._item("b", 15, 17)])

    def test_back_to_back_is_not_a_conflict(self):
        """A 2-3 and a 3-4 meeting are a normal day, not a double booking."""
        assert find_conflicts([self._item("a", 14, 15), self._item("b", 15, 16)]) == {}

    def test_disjoint_is_not_a_conflict(self):
        assert find_conflicts([self._item("a", 9, 10), self._item("b", 14, 15)]) == {}

    def test_all_day_events_are_excluded(self):
        """An all-day event overlaps everything, which would mark the whole day
        as conflicted and say nothing."""
        events = [self._item("all", 0, 23, all_day=True), self._item("b", 14, 15)]
        assert find_conflicts(events) == {}

    def test_three_way_overlap(self):
        conflicts = find_conflicts(
            [self._item("a", 14, 16), self._item("b", 14, 16), self._item("c", 15, 16)]
        )
        assert sorted(conflicts["a"]) == ["Meeting b", "Meeting c"]
        assert len(conflicts) == 3

    def test_items_without_times_are_skipped(self):
        bare = Item(source="s", kind="event", external_id="x", title="t")
        assert find_conflicts([bare, self._item("a", 14, 15)]) == {}


class TestFetch:
    def _connector(self, events: list[dict]) -> tuple[OutlookCalendarConnector, FakeGraph]:
        fake = FakeGraph(events)
        connector = OutlookCalendarConnector.__new__(OutlookCalendarConnector)
        connector._client = fake  # type: ignore[assignment]
        return connector, fake

    def test_window_runs_forward_from_now(self):
        """The briefing prepares the day ahead; ctx.window is a lookback."""
        connector, fake = self._connector([])
        connector.fetch(ctx())
        assert fake.params["startDateTime"] == "2026-09-24T15:00:00Z"
        assert BRIEFING_LOOKAHEAD_HOURS == 24

    def test_the_fetch_reaches_past_the_briefing_horizon(self):
        """An event the agent cannot see is one it cannot move or cancel.

        The gate resolves every event id against the stored set, so the fetch
        window *is* the set of events a user can ask the agent to change.
        """
        connector, fake = self._connector([])
        connector.fetch(ctx())
        assert fake.params["endDateTime"] == "2026-10-08T15:00:00Z"
        assert ADDRESSABLE_LOOKAHEAD_DAYS == 14

    def test_requests_utc_and_text(self):
        connector, fake = self._connector([])
        connector.fetch(ctx())
        assert 'outlook.timezone="UTC"' in fake.headers["Prefer"]
        assert 'outlook.body-content-type="text"' in fake.headers["Prefer"]

    def test_declined_events_are_filtered(self):
        connector, _ = self._connector(
            [event(id="a", response="declined"), event(id="b", response="accepted")]
        )
        result = connector.fetch(ctx())
        assert [i.external_id for i in result.items] == ["b"]
        assert result.stats["filtered_declined"] == 1

    def test_cancelled_events_are_kept(self):
        """A cancellation is news -- it frees a slot the user planned around."""
        connector, _ = self._connector([event(isCancelled=True)])
        result = connector.fetch(ctx())
        assert result.items[0].raw["is_cancelled"]

    def test_conflicts_are_attached_to_items(self):
        connector, _ = self._connector(
            [
                event(id="a", subject="A", start="2026-09-24T16:00:00", end="2026-09-24T17:00:00"),
                event(id="b", subject="B", start="2026-09-24T16:30:00", end="2026-09-24T17:30:00"),
            ]
        )
        result = connector.fetch(ctx())
        assert result.stats["conflicts"] == 2
        assert result.items[0].raw["conflicts_with"] == ["B"]

    def test_non_conflicting_items_keep_their_raw(self):
        connector, _ = self._connector([event(id="a", subject="A")])
        result = connector.fetch(ctx())
        assert "conflicts_with" not in result.items[0].raw
        assert result.items[0].raw["attendee_count"] == 1


class TestNeverRaises:
    """The contract every connector owes the 7am run."""

    @pytest.mark.parametrize(
        "exc", [SystemExit(1), RuntimeError("boom"), TimeoutError("slow"), ValueError("bad")]
    )
    def test_fetch_failure_becomes_a_result(self, exc):
        class Failing(FakeGraph):
            def paged(self, *a, **k):
                raise exc

        connector = OutlookCalendarConnector.__new__(OutlookCalendarConnector)
        connector._client = Failing([])  # type: ignore[assignment]
        result = safe_fetch(connector, ctx())
        assert not result.ok
        assert type(exc).__name__ in result.error

    def test_malformed_timezone_does_not_escape(self):
        """A Graph response that ignored our Prefer header must degrade to a
        flagged source, not take down the run."""
        bad = event()
        bad["start"] = {"dateTime": "2026-09-24T16:00:00", "timeZone": "Pacific Standard Time"}
        connector = OutlookCalendarConnector.__new__(OutlookCalendarConnector)
        connector._client = FakeGraph([bad])  # type: ignore[assignment]
        result = safe_fetch(connector, ctx())
        assert not result.ok
        assert "Expected UTC" in result.error


class TestTwoHorizons:
    """The fetch reaches two weeks; the briefing still covers one day.

    Widening the fetch is what makes "move my meeting next Tuesday" possible,
    because the gate can only address events that were stored. Doing it without
    the second half would put every meeting for the next fortnight into
    tomorrow's briefing as an `attend` task -- the same mistake as a signal
    that is true of everything, arriving by a different route.
    """

    def _at(self, hours: int) -> Item:
        start = NOW + timedelta(hours=hours)
        return item_of(
            event(
                id=f"e{hours}",
                start=start.strftime("%Y-%m-%dT%H:%M:%S"),
                end=(start + timedelta(minutes=30)).strftime("%Y-%m-%dT%H:%M:%S"),
            )
        )

    def test_an_event_today_is_in_the_briefing(self):
        assert self._at(3).signals.is_recent is True

    def test_an_event_next_week_is_stored_but_not_recent(self):
        assert self._at(24 * 6).signals.is_recent is False

    def test_the_boundary_is_the_briefing_horizon(self):
        assert self._at(23).signals.is_recent is True
        assert self._at(25).signals.is_recent is False

    def test_a_far_future_event_is_not_a_task_candidate(self):
        from chief_of_staff.briefing.extract import (
            is_beyond_briefing_horizon,
            is_task_candidate,
        )

        far = self._at(24 * 6)
        assert far.signals.mentions_me or far.signals.i_authored, "has a personal signal"
        assert is_beyond_briefing_horizon([far]) is True
        assert is_task_candidate([far]) is False

    def test_a_near_event_still_is_one(self):
        from chief_of_staff.briefing.extract import is_task_candidate

        assert is_task_candidate([self._at(3)]) is True

    def test_a_cluster_mixing_near_and_far_still_counts(self):
        """One foot inside the day is enough; the near item is real work."""
        from chief_of_staff.briefing.extract import is_beyond_briefing_horizon

        assert is_beyond_briefing_horizon([self._at(3), self._at(24 * 6)]) is False

    def test_other_sources_are_untouched_by_the_rule(self):
        """Every other connector bounds itself and marks is_recent always."""
        from chief_of_staff.briefing.extract import is_beyond_briefing_horizon
        from chief_of_staff.connectors.base import Item as BaseItem
        from chief_of_staff.connectors.base import Signals

        mail = BaseItem(
            source="outlook_mail", kind="message", external_id="m1", title="Hi",
            signals=Signals(is_recent=False, awaiting_me=True),
        )
        assert is_beyond_briefing_horizon([mail]) is False

    def test_conflicts_are_only_reported_inside_the_briefing_window(self):
        """Being double-booked a week on Tuesday is true, and not news."""
        far = (NOW + timedelta(days=6)).strftime("%Y-%m-%dT%H:%M:%S")
        far_end = (NOW + timedelta(days=6, hours=1)).strftime("%Y-%m-%dT%H:%M:%S")
        connector = OutlookCalendarConnector.__new__(OutlookCalendarConnector)
        connector._client = FakeGraph(
            [
                event(id="x", start=far, end=far_end),
                event(id="y", start=far, end=far_end),
            ]
        )
        result = connector.fetch(ctx())
        assert result.stats["conflicts"] == 0
        assert result.stats["in_briefing_window"] == 0

    def test_the_stats_report_both_counts(self):
        near = (NOW + timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%S")
        far = (NOW + timedelta(days=6)).strftime("%Y-%m-%dT%H:%M:%S")
        connector = OutlookCalendarConnector.__new__(OutlookCalendarConnector)
        connector._client = FakeGraph(
            [event(id="near", start=near), event(id="far", start=far)]
        )
        result = connector.fetch(ctx())
        assert result.stats["fetched"] == 2
        assert result.stats["in_briefing_window"] == 1
