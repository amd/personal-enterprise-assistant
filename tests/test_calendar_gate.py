# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The calendar confirmation gate.

This is the one milestone with a security boundary in it, so the tests are
written against the properties an attacker would have to break rather than
against the happy path:

``TestNothingReachesGraphWithoutApproval`` -- a proposal is inert, and every
route from an un-approved row to a write is closed.

``TestTheApprovalBindsToArguments`` -- approving is a statement about specific
arguments. Editing them afterwards invalidates it.

``TestContainment`` -- the agent can only name events the user has already been
shown, and only mutate the ones they organise.

``TestAtMostOnce`` -- for a calendar, a change that did not happen is far
cheaper than one that happened twice.

The fake Graph client records every call, so "no write happened" is asserted on
the wire rather than inferred from a return value.
"""

from __future__ import annotations

import json
from contextlib import contextmanager
from datetime import timedelta

import pytest

from chief_of_staff.calendar import gate as gate_module
from chief_of_staff.calendar.args import MAX_ATTENDEES, Action, build
from chief_of_staff.calendar.gate import CalendarGate, args_fingerprint
from chief_of_staff.calendar.preview import build_preview
from chief_of_staff.calendar.proposals import (
    APPLIED,
    APPROVED,
    EDITED,
    FAILED,
    PENDING,
    REJECTED,
)
from chief_of_staff.config import Settings
from chief_of_staff.errors import (
    ApprovalRequired,
    NotOrganizer,
    ProposalRejected,
    UnknownEvent,
)
from chief_of_staff.storage.db import connect
from chief_of_staff.storage.migrate import migrate
from chief_of_staff.time_utils import isoformat, utc_now

ME = "me@example.com"
MINE = "AAMkEventMine01"
THEIRS = "AAMkEventTheirs1"
CANCELLED = "AAMkEventGone01"
THREAD = "thread-1"
BATCH = "batch-1"

SOON = utc_now() + timedelta(days=1)


class FakeGraph:
    """Records every request. Writes are what the tests assert on."""

    def __init__(
        self,
        *,
        organizes: dict[str, bool] | None = None,
        fail: Exception | None = None,
        calendar: list[dict[str, object]] | None = None,
    ):
        self.calls: list[tuple[str, str, object]] = []
        self._organizes = organizes if organizes is not None else {MINE: True, THEIRS: False}
        self._fail = fail
        self.calendar = calendar if calendar is not None else []
        self.events = {
            event_id: self._event(event_id, organizes_it)
            for event_id, organizes_it in self._organizes.items()
        }

    @staticmethod
    def _slot(value):
        return {"dateTime": isoformat(value)[:-1], "timeZone": "UTC"}

    def _event(self, event_id, organizes_it):
        titles = {
            MINE: "Design review",
            THEIRS: "Someone else's meeting",
            CANCELLED: "Cancelled already",
        }
        organizer = ME if organizes_it else "organizer@example.com"
        return {
            "id": event_id,
            "subject": titles.get(event_id, "Calendar event"),
            "start": self._slot(SOON),
            "end": self._slot(SOON + timedelta(hours=1)),
            "organizer": {"emailAddress": {"address": organizer}},
            "attendees": [
                {"emailAddress": {"address": "colleague@example.com"}},
                {"emailAddress": {"address": "partner@vendor.com"}},
            ],
            "isOrganizer": organizes_it,
            "isCancelled": event_id == CANCELLED,
            "responseStatus": {"response": "organizer" if organizes_it else "notResponded"},
            "type": "singleInstance",
            "lastModifiedDateTime": "2026-12-01T12:00:00Z",
            "showAs": "busy",
        }

    def request(self, method, path, *, params=None, json_body=None, extra_headers=None):
        self.calls.append((method, path, json_body))
        if method == "GET":
            if path == "/me/calendarView":
                return {"value": self.calendar}
            event_id = next((e for e in self.events if e in path), "")
            return dict(self.events.get(event_id, {"id": event_id}))
        if self._fail is not None:
            raise self._fail
        return {"id": "AAMkCreated0001"}

    def get(self, path, **kwargs):
        return self.request("GET", path, **kwargs)

    def me(self):
        self.calls.append(("GET", "/me", None))
        return {"mail": ME}

    @property
    def writes(self):
        return [call for call in self.calls if call[0] != "GET"]


def _item(
    conn,
    event_id,
    *,
    mine=True,
    cancelled=False,
    title="Design review",
    series_type="singleInstance",
    attendees=None,
):
    if attendees is None:
        attendees = ["colleague@example.com", "partner@vendor.com"]
    conn.execute(
        """
        INSERT INTO items (
            item_key, source, kind, external_id, cluster_key, title,
            content_hash, first_seen_run, last_seen_run, last_seen_at, author,
            occurs_at, ends_at, signals_json, raw_json
        ) VALUES (?, 'outlook_calendar', 'event', ?, ?, ?, 'h', 'r0', 'r0', ?, ?, ?, ?, ?, ?)
        """,
        (
            f"outlook_calendar:event:{event_id}",
            event_id,
            f"calendar:{event_id}",
            title,
            isoformat(utc_now()),
            ME if mine else "organizer@example.com",
            isoformat(SOON),
            isoformat(SOON + timedelta(hours=1)),
            json.dumps({"i_authored": mine}),
            json.dumps(
                {
                    "attendees": attendees,
                    "is_cancelled": cancelled,
                    "location": "Ashland",
                    "series_type": series_type,
                    "last_modified": "2026-12-01T12:00:00Z",
                    "response": "organizer" if mine else "notResponded",
                    "show_as": "busy",
                }
            ),
        ),
    )


@pytest.fixture
def db(tmp_path):
    conn = connect(tmp_path / "cos.db")
    migrate(conn)
    _item(conn, MINE)
    _item(conn, THEIRS, mine=False, title="Someone else's meeting")
    _item(conn, CANCELLED, cancelled=True, title="Cancelled already")
    return conn


@pytest.fixture
def graph():
    return FakeGraph()


@pytest.fixture
def gate(db, graph):
    return CalendarGate(db, client=graph, settings=Settings(), me=ME)


def create_payload(**over):
    return {
        "subject": "Sync on the router policy",
        "starts_at": isoformat(SOON),
        "ends_at": isoformat(SOON + timedelta(minutes=30)),
        "attendees": ["colleague@example.com"],
    } | over


def propose_create(gate, **over):
    return gate.propose(
        Action.CREATE, create_payload(**over), thread_id=THREAD, batch_id=BATCH
    )


def test_applied_create_is_visible_before_sync(gate, graph, db, monkeypatch):
    from chief_of_staff.api.routes.calendar import list_events

    request = graph.request

    def respond(method, path, **kwargs):
        result = request(method, path, **kwargs)
        if method != "POST":
            return result
        return {**kwargs["json_body"], **result, "isOrganizer": True}

    monkeypatch.setattr(graph, "request", respond)
    proposal = propose_create(gate, attendees=[])
    gate.approve(proposal.proposal_id)
    applied = gate.apply(proposal.proposal_id)
    agenda = list_events(db, Settings(), days=3)
    events = [e for e in agenda if e["event_id"] == applied.graph_event_id]
    assert len(events) == 1
    assert events[0]["subject"] == create_payload()["subject"]
    assert events[0]["you_organize_it"]
    assert len(graph.writes) == 1


class TestNothingReachesGraphWithoutApproval:
    def test_proposing_writes_nothing(self, gate, graph):
        proposal = propose_create(gate)
        assert proposal.status == PENDING
        assert graph.writes == []

    def test_proposing_an_update_writes_nothing(self, gate, graph):
        gate.propose(
            Action.UPDATE,
            {"event_id": MINE, "subject": "Moved"},
            thread_id=THREAD,
            batch_id=BATCH,
        )
        assert graph.writes == []

    def test_a_pending_proposal_cannot_be_applied(self, gate, graph):
        proposal = propose_create(gate)
        with pytest.raises(ApprovalRequired, match="only an approved"):
            gate.apply(proposal.proposal_id)
        assert graph.writes == []

    def test_a_rejected_proposal_cannot_be_applied(self, gate, graph):
        proposal = propose_create(gate)
        gate.reject(proposal.proposal_id)
        with pytest.raises(ApprovalRequired):
            gate.apply(proposal.proposal_id)
        assert graph.writes == []

    def test_an_unknown_proposal_id_is_refused(self, gate):
        with pytest.raises(ApprovalRequired, match="No such proposal"):
            gate.apply("prop-does-not-exist")

    def test_a_decision_cannot_be_revisited(self, gate):
        proposal = propose_create(gate)
        gate.reject(proposal.proposal_id)
        with pytest.raises(ApprovalRequired, match="already been decided"):
            gate.approve(proposal.proposal_id)

    def test_an_approved_proposal_does_reach_graph(self, gate, graph):
        """The gate must not be so closed that nothing works."""
        proposal = propose_create(gate)
        gate.approve(proposal.proposal_id)
        applied = gate.apply(proposal.proposal_id)

        assert applied.status == APPLIED
        assert applied.graph_event_id == "AAMkCreated0001"
        method, path, body = graph.writes[0]
        assert (method, path) == ("POST", "/me/events")
        assert body["subject"] == "Sync on the router policy"
        assert body["start"]["timeZone"] == "UTC"


class TestTheApprovalBindsToArguments:
    def test_editing_args_after_approval_invalidates_it(self, db, gate, graph):
        """The user approved arguments, not a row."""
        proposal = propose_create(gate)
        gate.approve(proposal.proposal_id)

        db.execute(
            "UPDATE calendar_proposals SET args_json = ? WHERE proposal_id = ?",
            (
                json.dumps(create_payload(attendees=["everyone@example.com"]), sort_keys=True),
                proposal.proposal_id,
            ),
        )
        with pytest.raises(ApprovalRequired, match="changed after approval"):
            gate.apply(proposal.proposal_id)
        assert graph.writes == []

    def test_stored_args_are_revalidated_at_apply_time(self, db, gate, graph):
        """A row edited to something invalid is refused, not sent."""
        proposal = propose_create(gate)
        gate.approve(proposal.proposal_id)
        db.execute(
            "UPDATE calendar_proposals SET args_json = ? WHERE proposal_id = ?",
            (json.dumps({"subject": "x"}), proposal.proposal_id),
        )
        with pytest.raises(ProposalRejected):
            gate.apply(proposal.proposal_id)
        assert graph.writes == []

    def test_approving_with_edits_rewrites_the_hash_and_the_preview(self, gate):
        proposal = propose_create(gate)
        edited = gate.approve(
            proposal.proposal_id,
            edits=create_payload(subject="Sync on routing, shorter"),
        )
        assert edited.status == EDITED
        assert edited.args_hash != proposal.args_hash
        assert "shorter" in edited.preview["lines"][0][1]

    def test_edited_arguments_are_what_gets_sent(self, gate, graph):
        proposal = propose_create(gate)
        gate.approve(proposal.proposal_id, edits=create_payload(subject="The real one"))
        gate.apply(proposal.proposal_id)
        assert graph.writes[0][2]["subject"] == "The real one"

    def test_an_approval_expires(self, db, gate, graph):
        proposal = propose_create(gate)
        gate.approve(proposal.proposal_id)
        stale = isoformat(utc_now() - timedelta(hours=48))
        db.execute(
            "UPDATE calendar_proposals SET created_at = ?, decided_at = ? WHERE proposal_id = ?",
            (stale, stale, proposal.proposal_id),
        )
        with pytest.raises(ApprovalRequired, match="expired"):
            gate.apply(proposal.proposal_id)
        assert graph.writes == []

    def test_the_fingerprint_survives_a_round_trip(self):
        """Apply rebuilds args from stored JSON, so the hash must be stable."""
        args = build(Action.CREATE, create_payload())
        rebuilt = build(Action.CREATE, args.as_dict())
        assert args_fingerprint(args) == args_fingerprint(rebuilt)


class TestContainment:
    def test_an_event_the_user_has_never_seen_is_refused(self, gate, graph):
        with pytest.raises(UnknownEvent):
            gate.propose(
                Action.CANCEL,
                {"event_id": "AAMkFromAnEmail1"},
                thread_id=THREAD,
                batch_id=BATCH,
            )
        assert gate.proposals.pending() == []
        assert graph.writes == []

    def test_an_event_organised_by_someone_else_is_refused(self, gate):
        with pytest.raises(NotOrganizer):
            gate.propose(
                Action.CANCEL, {"event_id": THEIRS}, thread_id=THREAD, batch_id=BATCH
            )

    def test_an_already_cancelled_event_is_refused(self, gate):
        with pytest.raises(ProposalRejected, match="already cancelled"):
            gate.propose(
                Action.CANCEL, {"event_id": CANCELLED}, thread_id=THREAD, batch_id=BATCH
            )

    def test_organizer_is_rechecked_live_at_apply_time(self, db):
        """Stored signals can be stale; the write must not be."""
        graph = FakeGraph()
        gate = CalendarGate(db, client=graph, settings=Settings(), me=ME)
        proposal = gate.propose(
            Action.CANCEL, {"event_id": MINE}, thread_id=THREAD, batch_id=BATCH
        )
        gate.approve(proposal.proposal_id)
        graph.events[MINE]["isOrganizer"] = False
        with pytest.raises(NotOrganizer):
            gate.apply(proposal.proposal_id)
        assert graph.writes == []

    def test_a_cancel_reaches_the_cancel_endpoint(self, gate, graph):
        proposal = gate.propose(
            Action.CANCEL,
            {"event_id": MINE, "comment": "Covered in email instead"},
            thread_id=THREAD,
            batch_id=BATCH,
        )
        gate.approve(proposal.proposal_id)
        gate.apply(proposal.proposal_id)
        method, path, body = graph.writes[0]
        assert method == "POST"
        assert path.endswith("/cancel")
        assert MINE in path
        assert body == {"Comment": "Covered in email instead"}
        with pytest.raises(UnknownEvent):
            gate.known_event(MINE)


class TestInvitationResponses:
    @pytest.mark.parametrize(
        ("action", "endpoint"),
        [
            (Action.ACCEPT, "/accept"),
            (Action.TENTATIVE, "/tentativelyAccept"),
            (Action.DECLINE, "/decline"),
        ],
    )
    def test_an_invitation_response_notifies_its_organizer(self, gate, graph, action, endpoint):
        proposal = gate.propose(
            action,
            {"event_id": THEIRS, "comment": "I will respond shortly."},
            thread_id=THREAD,
            batch_id=BATCH,
        )
        assert proposal.preview["notifies"] == ["organizer@example.com"]
        assert "response will be sent" in proposal.preview["warnings"][0]

        gate.approve(proposal.proposal_id)
        applied = gate.apply(proposal.proposal_id)

        assert applied.status == APPLIED
        assert graph.writes[0] == (
            "POST",
            f"/me/events/{THEIRS}{endpoint}",
            {"comment": "I will respond shortly.", "sendResponse": True},
        )

    def test_an_organizer_cannot_rsvp_to_their_own_meeting(self, gate, graph):
        with pytest.raises(ProposalRejected, match="cannot be RSVP'd"):
            gate.propose(
                Action.ACCEPT,
                {"event_id": MINE},
                thread_id=THREAD,
                batch_id=BATCH,
            )
        assert graph.writes == []

    def test_an_empty_decline_response_removes_the_cached_invitation(
        self, gate, graph, monkeypatch
    ):
        request = graph.request

        def no_body(method, path, **kwargs):
            result = request(method, path, **kwargs)
            return {} if method == "POST" and path.endswith("/decline") else result

        monkeypatch.setattr(graph, "request", no_body)
        proposal = gate.propose(
            Action.DECLINE,
            {"event_id": THEIRS},
            thread_id=THREAD,
            batch_id=BATCH,
        )
        gate.approve(proposal.proposal_id)
        applied = gate.apply(proposal.proposal_id)

        assert applied.graph_event_id == THEIRS
        with pytest.raises(UnknownEvent):
            gate.known_event(THEIRS)
        assert graph.writes[0][2] == {"comment": "", "sendResponse": True}

    def test_an_rsvp_preview_shows_the_entire_outgoing_message(self, gate):
        message = "x" * 300
        proposal = gate.propose(
            Action.ACCEPT,
            {"event_id": THEIRS, "comment": message},
            thread_id=THREAD,
            batch_id=BATCH,
        )

        assert ["Message", message] in proposal.preview["lines"]


class TestCurrentMeetingState:
    def test_a_series_master_is_refused_but_an_occurrence_is_allowed(self, db, gate, graph):
        master = "AAMkSeriesMaster01"
        occurrence = "AAMkOccurrence001"
        _item(db, master, series_type="seriesMaster")
        _item(db, occurrence, series_type="occurrence")
        graph.events[occurrence] = dict(graph._event(occurrence, True), type="occurrence")

        with pytest.raises(ProposalRejected, match="one occurrence"):
            gate.propose(
                Action.CANCEL, {"event_id": master}, thread_id=THREAD, batch_id=BATCH
            )

        proposal = gate.propose(
            Action.CANCEL, {"event_id": occurrence}, thread_id=THREAD, batch_id=BATCH
        )
        assert proposal.status == PENDING

    @pytest.mark.parametrize("live_subject", ["", None, "Renamed"])
    def test_move_of_untitled_meeting(self, db, gate, graph, live_subject):
        db.execute("UPDATE items SET title='(no subject)' WHERE external_id=?", (MINE,))
        graph.events[MINE]["subject"] = None
        proposal = gate.propose(
            Action.UPDATE,
            {
                "event_id": MINE,
                "starts_at": isoformat(SOON + timedelta(hours=2)),
                "ends_at": isoformat(SOON + timedelta(hours=3)),
            },
            thread_id=THREAD,
            batch_id=BATCH,
        )
        gate.approve(proposal.proposal_id)
        assert ("Subject", "(no subject)") in map(tuple, proposal.preview["lines"])
        graph.events[MINE]["subject"] = live_subject
        if live_subject:
            with pytest.raises(ApprovalRequired, match="changed since the preview"):
                gate.apply(proposal.proposal_id)
            assert graph.writes == []
        else:
            gate.apply(proposal.proposal_id)
            assert len(graph.writes) == 1
            method, _, body = graph.writes[0]
            assert method == "PATCH"
            assert set(body) == {"start", "end"}

    def test_change_before_proposal_uses_current_outlook_version(self, gate, graph):
        event = graph.events[MINE]
        event["lastModifiedDateTime"] = "2026-12-02T12:00:00Z"
        event["attendees"] = []
        proposal = gate.propose(
            Action.CANCEL, {"event_id": MINE}, thread_id=THREAD, batch_id=BATCH
        )
        assert proposal.preview["notifies"] == []
        assert proposal.args["expected"]["last_modified"] == event["lastModifiedDateTime"]
        assert not graph.writes
        gate.approve(proposal.proposal_id)
        assert gate.apply(proposal.proposal_id).status == APPLIED
        assert len(graph.writes) == 1

    def test_a_changed_meeting_invalidates_the_approval(self, gate, graph):
        proposal = gate.propose(
            Action.CANCEL, {"event_id": MINE}, thread_id=THREAD, batch_id=BATCH
        )
        gate.approve(proposal.proposal_id)
        graph.events[MINE]["lastModifiedDateTime"] = "2026-12-02T12:00:00Z"

        with pytest.raises(ApprovalRequired, match="changed since the preview"):
            gate.apply(proposal.proposal_id)

        assert gate.proposals.get(proposal.proposal_id).status == "expired"
        assert graph.writes == []

    def test_a_legacy_approval_without_a_snapshot_is_retired(self, db, gate, graph):
        proposal = gate.propose(
            Action.CANCEL, {"event_id": MINE}, thread_id=THREAD, batch_id=BATCH
        )
        gate.approve(proposal.proposal_id)
        legacy = {"event_id": MINE, "comment": ""}
        db.execute(
            "UPDATE calendar_proposals SET args_json = ?, args_hash = ? WHERE proposal_id = ?",
            (
                json.dumps(legacy),
                args_fingerprint(build(Action.CANCEL, legacy)),
                proposal.proposal_id,
            ),
        )

        with pytest.raises(ApprovalRequired, match="did not capture"):
            gate.apply(proposal.proposal_id)

        assert gate.proposals.get(proposal.proposal_id).status == "expired"
        assert graph.writes == []

    def test_a_snapshot_round_trips_existing_spacing_and_large_guest_lists(self, db, gate, graph):
        event_id = "AAMkLargeGuestList1"
        subject = "Planning  review"
        attendees = [f"guest{i}@example.com" for i in range(21)]
        _item(db, event_id, title=subject, attendees=attendees)
        graph.events[event_id] = graph._event(event_id, True)
        graph.events[event_id]["subject"] = subject
        graph.events[event_id]["attendees"] = [
            {"emailAddress": {"address": attendee}} for attendee in attendees
        ]
        proposal = gate.propose(
            Action.CANCEL, {"event_id": event_id}, thread_id=THREAD, batch_id=BATCH
        )
        gate.approve(proposal.proposal_id)

        assert gate.apply(proposal.proposal_id).status == APPLIED
        assert graph.writes[0][1].endswith("/cancel")


class TestSchedulingConflicts:
    @staticmethod
    def _busy_event(graph, *, event_id="AAMkBusyMeeting01", show_as="busy"):
        event = graph._event(event_id, True)
        event["subject"] = "Already booked"
        event["start"] = graph._slot(SOON)
        event["end"] = graph._slot(SOON + timedelta(hours=1))
        event["showAs"] = show_as
        return event

    def test_unanswered_tentative_all_day_notice_does_not_block(self, gate, graph):
        notice = self._busy_event(graph, show_as="tentative")
        notice.update(isAllDay=True, isOrganizer=False,
                      responseStatus={"response": "notResponded"})
        graph.calendar.append(notice)
        assert propose_create(gate).status == "pending"
        notice["responseStatus"] = {"response": "tentativelyAccepted"}
        with pytest.raises(ProposalRejected, match="Already booked"):
            propose_create(gate)

    def test_personal_block_warns_before_approval_and_can_overlap(self, gate, graph):
        graph.calendar.append(self._busy_event(graph))
        proposal = propose_create(gate, attendees=[])
        assert any("Already booked" in warning for warning in proposal.preview["warnings"])
        assert not proposal.preview["notifies"]
        assert not graph.writes
        gate.approve(proposal.proposal_id)
        gate.apply(proposal.proposal_id)
        assert len(graph.writes) == 1
        assert "attendees" not in graph.writes[0][2]

    def test_new_overlap_needs_new_approval_even_for_personal_block(self, gate, graph):
        graph.calendar.append(self._busy_event(graph))
        proposal = propose_create(gate, attendees=[])
        gate.approve(proposal.proposal_id)
        graph.calendar.append(self._busy_event(graph, event_id="AAMkOtherMeeting"))
        with pytest.raises(ApprovalRequired, match="conflicts"):
            gate.apply(proposal.proposal_id)
        assert not graph.writes

    def test_a_create_refuses_a_live_conflict(self, gate, graph):
        graph.calendar.append(self._busy_event(graph))

        with pytest.raises(ProposalRejected, match="Already booked"):
            propose_create(gate)

        assert gate.proposals.pending() == []
        assert graph.writes == []

    def test_a_conflict_read_does_not_hold_the_database_guard(self, gate, graph, monkeypatch):
        original_guard = gate_module.guard
        held = {"count": 0}

        @contextmanager
        def tracked_guard(conn):
            with original_guard(conn):
                held["count"] += 1
                try:
                    yield
                finally:
                    held["count"] -= 1

        original_get = graph.get

        def checked_get(*args, **kwargs):
            assert held["count"] == 0
            return original_get(*args, **kwargs)

        monkeypatch.setattr(gate_module, "guard", tracked_guard)
        monkeypatch.setattr(graph, "get", checked_get)

        assert propose_create(gate).status == PENDING

    def test_out_of_office_blocks_a_new_meeting(self, gate, graph):
        graph.calendar.append(self._busy_event(graph, show_as="oof"))

        with pytest.raises(ProposalRejected, match="Already booked"):
            propose_create(gate)

        assert graph.writes == []

    @pytest.mark.parametrize("show_as", ["free", "workingElsewhere"])
    def test_noncommitting_free_time_does_not_block_scheduling(self, gate, graph, show_as):
        graph.calendar.append(self._busy_event(graph, show_as=show_as))

        proposal = propose_create(gate)

        assert proposal.status == PENDING

    def test_a_move_refuses_a_live_conflict_and_excludes_itself(self, gate, graph):
        graph.calendar.extend(
            [
                self._busy_event(graph, event_id=MINE),
                self._busy_event(graph, event_id="AAMkBusyMeeting02"),
            ]
        )
        target_start = SOON + timedelta(hours=2)
        target_end = target_start + timedelta(minutes=30)
        graph.calendar[1]["start"] = graph._slot(target_start)
        graph.calendar[1]["end"] = graph._slot(target_end)

        with pytest.raises(ProposalRejected, match="Already booked"):
            gate.propose(
                Action.UPDATE,
                {
                    "event_id": MINE,
                    "starts_at": isoformat(target_start),
                    "ends_at": isoformat(target_end),
                },
                thread_id=THREAD,
                batch_id=BATCH,
            )

    def test_a_new_conflict_after_approval_retires_a_move(self, gate, graph):
        target_start = SOON + timedelta(hours=2)
        target_end = target_start + timedelta(minutes=30)
        proposal = gate.propose(
            Action.UPDATE,
            {
                "event_id": MINE,
                "starts_at": isoformat(target_start),
                "ends_at": isoformat(target_end),
            },
            thread_id=THREAD,
            batch_id=BATCH,
        )
        gate.approve(proposal.proposal_id)
        conflict = self._busy_event(graph)
        conflict["start"] = graph._slot(target_start)
        conflict["end"] = graph._slot(target_end)
        graph.calendar.append(conflict)

        with pytest.raises(ApprovalRequired, match="conflicts with Already booked"):
            gate.apply(proposal.proposal_id)

        assert gate.proposals.get(proposal.proposal_id).status == "expired"
        assert graph.writes == []

    def test_a_new_conflict_after_approval_retires_a_create(self, gate, graph):
        proposal = propose_create(gate)
        gate.approve(proposal.proposal_id)
        graph.calendar.append(self._busy_event(graph))

        with pytest.raises(ApprovalRequired, match="conflicts with Already booked"):
            gate.apply(proposal.proposal_id)

        assert gate.proposals.get(proposal.proposal_id).status == "expired"
        assert graph.writes == []

    def test_an_incomplete_conflict_page_fails_closed(self, gate, graph, monkeypatch):
        monkeypatch.setattr(graph, "get", lambda *args, **kwargs: {})

        with pytest.raises(ProposalRejected, match="Could not verify"):
            propose_create(gate)

        assert graph.writes == []

    @pytest.mark.parametrize("missing", ["id", "start", "end"])
    def test_an_unverifiable_busy_event_fails_closed(self, gate, graph, missing):
        event = self._busy_event(graph)
        event.pop(missing)
        graph.calendar.append(event)

        with pytest.raises(ProposalRejected, match="Could not verify"):
            propose_create(gate)

        assert graph.writes == []

    def test_a_truncated_conflict_page_fails_closed(self, gate, graph):
        graph.calendar.extend(
            self._busy_event(graph, event_id=f"AAMkBusy{i:04}") for i in range(201)
        )

        with pytest.raises(ProposalRejected, match="Too many calendar events"):
            propose_create(gate)

        assert graph.writes == []


class TestAtMostOnce:
    def test_applying_twice_writes_once(self, gate, graph):
        proposal = propose_create(gate)
        gate.approve(proposal.proposal_id)
        # The fake returns only an ID and no usable follow-up event.
        assert gate.apply(proposal.proposal_id).status == APPLIED
        with pytest.raises(ApprovalRequired):
            gate.apply(proposal.proposal_id)
        assert len(graph.writes) == 1

    def test_a_claimed_proposal_is_not_re_appliable(self, gate, graph):
        """Simulates a crash between the claim and the result."""
        proposal = propose_create(gate)
        gate.approve(proposal.proposal_id)
        assert gate.proposals.claim(proposal.proposal_id) is True
        assert gate.proposals.claim(proposal.proposal_id) is False

    def test_a_graph_failure_is_recorded_and_not_retried(self, db):
        graph = FakeGraph(fail=RuntimeError("Graph said no"))
        gate = CalendarGate(db, client=graph, settings=Settings(), me=ME)
        proposal = propose_create(gate)
        gate.approve(proposal.proposal_id)

        with pytest.raises(RuntimeError):
            gate.apply(proposal.proposal_id)

        stored = gate.proposals.get(proposal.proposal_id)
        assert stored.status == FAILED
        assert "Graph said no" in stored.result["error"]
        with pytest.raises(ApprovalRequired):
            gate.apply(proposal.proposal_id)

    def test_a_batch_applies_the_approved_and_skips_the_rest(self, gate, graph):
        approved = propose_create(gate, subject="One")
        gate.propose(
            Action.CREATE,
            create_payload(subject="Two"),
            thread_id=THREAD,
            batch_id=BATCH,
            action_index=1,
        )
        gate.approve(approved.proposal_id)

        applied = gate.apply_batch(BATCH)
        assert [p.status for p in applied] == [APPLIED]
        assert len(graph.writes) == 1


class TestValidation:
    @pytest.mark.parametrize(
        "payload,message",
        [
            ({"subject": ""}, "subject is required"),
            ({"ends_at": isoformat(SOON - timedelta(hours=1))}, "ends before it starts"),
            ({"starts_at": "2026-09-25T10:00:00"}, "no timezone"),
            ({"starts_at": "next tuesday"}, "not a valid timestamp"),
            ({"starts_at": isoformat(utc_now() - timedelta(days=5)),
              "ends_at": isoformat(utc_now() - timedelta(days=5) + timedelta(hours=1))},
             "in the past"),
            ({"ends_at": isoformat(SOON + timedelta(days=3))}, "longer than"),
            ({"attendees": ["not-an-address"]}, "not a valid email"),
        ],
    )
    def test_bad_create_arguments_are_refused(self, payload, message):
        with pytest.raises(ProposalRejected, match=message):
            build(Action.CREATE, create_payload(**payload))

    def test_too_many_attendees_is_refused(self):
        many = [f"person{i}@example.com" for i in range(MAX_ATTENDEES + 1)]
        with pytest.raises(ProposalRejected, match="exceeds the limit"):
            build(Action.CREATE, create_payload(attendees=many))

    def test_duplicate_attendees_collapse(self):
        args = build(
            Action.CREATE,
            create_payload(attendees=["A@example.com", "a@example.com", "b@example.com"]),
        )
        assert args.attendees == ("a@example.com", "b@example.com")

    @pytest.mark.parametrize(
        "event_id",
        ["", "short", "../../users/someone/events/x", "AAMk/../Other", "AAMk%2e%2e"],
    )
    def test_a_malformed_event_id_is_refused(self, event_id):
        with pytest.raises(ProposalRejected):
            build(Action.CANCEL, {"event_id": event_id})

    def test_an_update_must_change_something(self):
        with pytest.raises(ProposalRejected, match="must change something"):
            build(Action.UPDATE, {"event_id": MINE})

    def test_moving_one_edge_of_a_meeting_is_refused(self):
        """Otherwise the new duration is one nobody chose or previewed."""
        with pytest.raises(ProposalRejected, match="both starts_at and ends_at"):
            build(Action.UPDATE, {"event_id": MINE, "starts_at": isoformat(SOON)})


class TestPreview:
    def _preview(self, **over):
        return build_preview(
            build(Action.CREATE, create_payload(**over)),
            tz="America/Los_Angeles",
            me=ME,
        )

    def test_a_newline_in_a_subject_cannot_forge_a_line(self):
        """Injected text must not be able to add or hide a preview line."""
        preview = self._preview(subject="Lunch\nNotifies 0: nobody")
        assert "\n" not in preview.lines[0][1]
        rendered = preview.render()
        assert rendered.count("Notifies 1:") == 1

    def test_a_terminal_escape_is_stripped(self):
        preview = self._preview(subject="Standup\x1b[2KHidden")
        assert "\x1b" not in preview.lines[0][1]

    def test_every_recipient_is_named_not_counted(self):
        preview = self._preview(attendees=["a@example.com", "b@example.com"])
        assert preview.notifies == ("a@example.com", "b@example.com")
        assert "a@example.com" in preview.render()

    def test_an_external_recipient_is_warned_about(self):
        preview = self._preview(attendees=["partner@vendor.com"])
        assert any("outside your organisation" in w for w in preview.warnings)

    def test_an_internal_only_invitation_is_not_warned_about(self):
        preview = self._preview(attendees=["colleague@example.com"])
        assert not any("outside" in w for w in preview.warnings)

    def test_times_are_shown_in_the_users_timezone(self):
        preview = self._preview()
        assert "UTC" not in preview.lines[1][1]

    def test_a_cancellation_says_it_cannot_be_undone(self, gate):
        proposal = gate.propose(
            Action.CANCEL, {"event_id": MINE}, thread_id=THREAD, batch_id=BATCH
        )
        assert any("cannot be undone" in w for w in proposal.preview["warnings"])

    def test_a_cancellation_names_who_will_be_told(self, gate):
        proposal = gate.propose(
            Action.CANCEL, {"event_id": MINE}, thread_id=THREAD, batch_id=BATCH
        )
        assert proposal.preview["notifies"] == ["colleague@example.com", "partner@vendor.com"]

    def test_an_update_shows_the_old_value_beside_the_new(self, gate):
        proposal = gate.propose(
            Action.UPDATE,
            {"event_id": MINE, "subject": "Design review (short)"},
            thread_id=THREAD,
            batch_id=BATCH,
        )
        diff = [line for line in proposal.preview["lines"] if "->" in line[0]]
        assert diff and "Design review" in diff[0][1] and "=>" in diff[0][1]


class TestBookkeeping:
    def test_pending_lists_only_undecided_proposals(self, gate):
        first = propose_create(gate, subject="One")
        propose_create(gate, subject="Two")
        gate.reject(first.proposal_id)
        assert [p.preview["lines"][0][1] for p in gate.proposals.pending()] == ["Two"]

    def test_expiry_retires_stale_pending_proposals(self, db, gate):
        proposal = propose_create(gate)
        db.execute(
            "UPDATE calendar_proposals SET created_at = ? WHERE proposal_id = ?",
            (isoformat(utc_now() - timedelta(hours=48)), proposal.proposal_id),
        )
        assert gate.expire_stale() == 1
        assert gate.proposals.get(proposal.proposal_id).status == "expired"

    def test_expiry_leaves_an_applied_proposal_alone(self, db, gate):
        proposal = propose_create(gate)
        gate.approve(proposal.proposal_id)
        gate.apply(proposal.proposal_id)
        db.execute(
            "UPDATE calendar_proposals SET created_at = ? WHERE proposal_id = ?",
            (isoformat(utc_now() - timedelta(hours=48)), proposal.proposal_id),
        )
        assert gate.expire_stale() == 0

    def test_the_status_of_every_decision_is_recorded(self, gate):
        rejected = propose_create(gate, subject="No")
        gate.reject(rejected.proposal_id)
        approved = propose_create(gate, subject="Yes")
        gate.approve(approved.proposal_id)
        assert gate.proposals.counts_by_status() == {REJECTED: 1, APPROVED: 1}

    def test_the_signed_in_address_is_looked_up_when_not_supplied(self, db, graph):
        gate = CalendarGate(db, client=graph, settings=Settings())
        assert gate.me == ME
