# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""What the conversation agent can and cannot do.

The interesting tests here are about the *shape* of the tool list rather than
about any tool's behaviour. An agent that reads attacker-written text every
turn is contained by what it was handed, so the list itself is the thing to
assert on. Calendar changes always require separate approval.

``TestRefusalsAreReturned`` covers the other half. The gate raises for every
rule it enforces, and an exception through a tool call ends the conversation --
so what the user would see is a traceback instead of "I can't do that, you
don't organise that meeting". Each refusal has to come back as a tool result
the model can read out.
"""

from __future__ import annotations

import json
import threading
from datetime import timedelta

import pytest

from chief_of_staff.agent.tools.calendar import build_calendar_tools
from chief_of_staff.agent.tools.read import SNIPPET, build_read_tools
from chief_of_staff.agent.tools.tasks import build_task_tools
from chief_of_staff.agent.tools.web import build_web_tools
from chief_of_staff.calendar.gate import CalendarGate, describe, expires_at
from chief_of_staff.config import Settings
from chief_of_staff.errors import UpstreamError
from chief_of_staff.search import build
from chief_of_staff.storage.db import connect
from chief_of_staff.storage.migrate import migrate
from chief_of_staff.storage.vectors_repo import ItemVectorsRepo, VectorWrite
from chief_of_staff.time_utils import isoformat, parse_iso, utc_now

ME = "me@example.com"
MINE = "AAMkEventMine01"
TASK = "t" * 32
THEIRS = "AAMkEventTheirs1"
SOON = utc_now() + timedelta(days=1)


class FakeGraph:
    def __init__(self):
        self.calls = []

    def request(self, method, path, *, params=None, json_body=None, extra_headers=None):
        self.calls.append((method, path, json_body))
        if path == "/me/calendarView":
            return {"value": []}
        if method == "GET" and MINE in path:
            return {
                "id": MINE, "isOrganizer": True, "subject": "Design review",
                "start": {"dateTime": isoformat(SOON), "timeZone": "UTC"},
                "end": {"dateTime": isoformat(SOON + timedelta(hours=1)), "timeZone": "UTC"},
                "attendees": [{"emailAddress": {"address": "colleague@example.com"}}],
            }
        return {"id": "AAMkCreated0001", "isOrganizer": MINE in path}

    def get(self, path, **kwargs):
        return self.request("GET", path, **kwargs)

    def me(self):
        return {"mail": ME}

    @property
    def writes(self):
        return [c for c in self.calls if c[0] != "GET"]


@pytest.fixture
def db(tmp_path):
    conn = connect(tmp_path / "cos.db")
    migrate(conn)
    for event_id, mine, title in [
        (MINE, True, "Design review"),
        (THEIRS, False, "Someone else's meeting"),
    ]:
        conn.execute(
            """
            INSERT INTO items (
                item_key, source, kind, external_id, cluster_key, title, body,
                author, content_hash, first_seen_run, last_seen_run, last_seen_at,
                occurs_at, ends_at, signals_json, raw_json
            ) VALUES (?, 'outlook_calendar', 'event', ?, ?, ?, ?, ?, 'h', 'r0', 'r0', ?, ?, ?, ?, ?)
            """,
            (
                f"outlook_calendar:event:{event_id}", event_id, f"calendar:{event_id}",
                title, "Agenda: " + "x" * 2000, "organiser@example.com",
                isoformat(utc_now()), isoformat(SOON),
                isoformat(SOON + timedelta(hours=1)),
                json.dumps({"i_authored": mine, "awaiting_me": not mine}),
                json.dumps({"attendees": ["colleague@example.com"], "is_cancelled": False,
                            "location": "Ashland"}),
            ),
        )
    conn.execute(
        """
        INSERT INTO tasks (task_key, cluster_key, intent, title, detail, priority,
            rank_rationale, created_run, created_at, last_agent_run,
            last_refreshed_at, last_evidence_at)
        VALUES (?, ?, 'reply', 'Answer Dana', 'He asked twice', 80,
                'manager, awaiting you', 'r0', ?, 'r0', ?, ?)
        """,
        (TASK, f"calendar:{MINE}", isoformat(utc_now()), isoformat(utc_now()),
         isoformat(utc_now())),
    )
    conn.execute(
        "INSERT INTO task_evidence (task_key, item_key, role, excerpt, first_run, last_run) "
        "VALUES (?, ?, 'primary', 'Can you confirm by Friday?', 'r0', 'r0')",
        (TASK, f"outlook_calendar:event:{MINE}"),
    )
    return conn


@pytest.fixture
def gate(db):
    return CalendarGate(db, client=FakeGraph(), settings=Settings(), me=ME)


@pytest.fixture
def tools(db, gate):
    everything = build_read_tools(db) + build_calendar_tools(
        gate, thread_id="thread-1", batch_id="batch-1"
    )
    everything += build_task_tools(db, thread_id="thread-1", intent=lambda: "none")
    everything += build_web_tools(db, thread_id="thread-1")
    return {t.name: t for t in everything}


class TestTheToolListIsTheSecurityPosture:
    def test_the_agent_gets_exactly_these_tools(self, tools):
        """A change here is a change to what a compromised turn can reach."""
        actions = {
            "task": {"list", "get", "create", "edit", "complete", "move"},
            "note": {"get", "append", "replace", "delete"},
            "activity": {"search", "recent"},
            "calendar": {"upcoming", "pending", "find", "assign_project"},
            "briefing": {"latest"},
            "propose_calendar": {
                "create", "update", "move", "cancel", "accept", "tentative", "decline"
            },
            "web": {"search"},
        }
        assert set(tools) == set(actions)
        for name, tool in tools.items():
            action = tool.args["action"]
            assert set(action.get("enum", [action.get("const")])) == actions[name]

    def test_no_tool_can_apply_a_proposal(self, tools):
        """Approving is the user's, and it is not reachable from a tool call."""
        assert not [name for name in tools if "apply" in name or "approve" in name]

    def test_no_tool_mutates_a_calendar(self, tools):
        """Every verb the agent can reach is a read or a proposal."""
        mutating = [
            name
            for name in tools
            if any(verb in name for verb in ("create", "update", "cancel", "delete", "send"))
            and not name.startswith("propose_")
        ]
        assert mutating == []

    def test_no_filesystem_or_shell_tool_is_offered(self, tools):
        """The reason this is create_agent and not create_deep_agent."""
        forbidden = {"read_file", "write_file", "edit_file", "delete", "execute", "ls", "glob"}
        assert set(tools) & forbidden == set()

    def test_proposing_does_not_write_to_graph(self, tools, gate):
        tools["propose_calendar"].invoke(
            {
                "action": "create", "subject": "Sync",
                "starts_at": isoformat(SOON),
                "ends_at": isoformat(SOON + timedelta(minutes=30)),
            }
        )
        assert gate._client.writes == []
        assert len(gate.proposals.pending()) == 1


    @pytest.mark.parametrize("action", ["update", "cancel"])
    def test_existing_event_changes_only_create_pending_proposals(self, action, tools, gate):
        args = {"action": action, "event_id": MINE}
        if action == "update":
            args["subject"] = "New subject"
        result = json.loads(tools["propose_calendar"].invoke(args))
        pending = json.loads(tools["calendar"].invoke({"action": "pending"}))
        assert pending[0]["proposal_id"] == result["proposal_id"]
        assert not gate._client.writes

    def test_recent_activity_is_filtered_and_limited(self, tools):
        rows = json.loads(tools["activity"].invoke({
            "action": "recent", "source": "outlook_calendar", "limit": 1,
        }))
        assert len(rows) == 1 and rows[0]["source"] == "outlook_calendar"


class TestRefusalsAreReturned:
    def _refusal(self, tool, payload) -> str:
        reply = json.loads(tool.invoke(payload))
        assert "refused" in reply, reply
        return str(reply["refused"])

    def test_an_unknown_event_is_refused_not_raised(self, tools):
        text = self._refusal(
            tools["propose_calendar"], {"action": "cancel", "event_id": "AAMkFromEmail1"}
        )
        assert "not one of the meetings" in text

    def test_someone_elses_meeting_is_refused_not_raised(self, tools):
        text = self._refusal(tools["propose_calendar"], {"action": "cancel", "event_id": THEIRS})
        assert "do not organise" in text

    def test_a_naive_timestamp_is_refused_not_raised(self, tools):
        text = self._refusal(
            tools["propose_calendar"],
            {"action": "create", "subject": "Sync", "starts_at": "2026-09-25T14:00:00",
             "ends_at": "2026-09-25T14:30:00"},
        )
        assert "timezone" in text

    def test_a_refusal_leaves_nothing_stored(self, tools, gate):
        self._refusal(tools["propose_calendar"], {"action": "cancel", "event_id": THEIRS})
        assert gate.proposals.pending() == []


class TestReadToolsSeeOnlyTheStore:
    def test_tasks_come_back_with_their_reason(self, tools):
        rows = json.loads(tools["task"].invoke({"action": "list"}))
        assert rows[0]["title"] == "Answer Dana"
        assert rows[0]["why"] == "manager, awaiting you"

    def test_a_task_carries_the_evidence_that_justifies_it(self, tools):
        task = json.loads(tools["task"].invoke({"action": "get", "task_ref": TASK}))
        assert task["evidence"][0]["text"] == "Can you confirm by Friday?"
        assert task["evidence"][0]["source"] == "outlook_calendar"

    def test_a_missing_task_is_an_answer_not_a_crash(self, tools):
        assert "error" in json.loads(tools["task"].invoke({"action": "get", "task_ref": "nope"}))

    def test_bodies_are_truncated(self, tools):
        """A long injected payload is more convincing than a short one."""
        rows = json.loads(tools["activity"].invoke({"action": "search", "query": "Agenda"}))
        assert rows and all(len(row["text"]) <= SNIPPET + 3 for row in rows)

    def test_upcoming_events_carry_the_ids_the_gate_accepts(self, tools):
        events = json.loads(tools["calendar"].invoke({"action": "upcoming"}))
        ids = {e["event_id"] for e in events}
        assert ids == {MINE, THEIRS}
        assert next(e for e in events if e["event_id"] == MINE)["you_organise_it"]

    def test_upcoming_means_upcoming(self, tools, db):
        """It had no time filter at all, so it returned the *oldest* events.

        `ORDER BY occurs_at LIMIT 20` over a store holding weeks of history
        answers "what is on tomorrow" with entries from three weeks ago. Found
        live: the agent said the view "returned September entries rather than
        Sunday's schedule" and declined to answer, which is the right
        behaviour and the wrong question to have to ask.
        """
        db.execute(
            "UPDATE items SET occurs_at = '2026-01-02T10:00:00Z', "
            "ends_at = '2026-01-02T11:00:00Z' WHERE external_id = ?",
            (THEIRS,),
        )
        events = json.loads(tools["calendar"].invoke({"action": "upcoming"}))

        assert {e["event_id"] for e in events} == {MINE}

    def test_limits_are_clamped_not_trusted(self, tools):
        """The model supplies these; a huge one must not become a huge query."""
        rows = json.loads(tools["task"].invoke({"action": "list", "limit": 10_000}))
        assert len(rows) <= 50

    def test_a_search_hit_reaches_the_model_with_a_date(self, tools, db):
        """`occurs_at` is NULL for every Teams message, mail and GitHub item
        in the real store -- only calendar entries carry it. Returning the raw
        field left the agent unable to tell a message from this morning from
        one three weeks old while answering "what did we decide about X"."""
        db.execute(
            "UPDATE items SET occurs_at = NULL, created_at = '2026-09-30T04:19:00Z' "
            "WHERE source != 'outlook_calendar'"
        )
        rows = json.loads(tools["activity"].invoke({"action": "search", "query": "Agenda"}))
        assert rows, "expected at least one hit to check"
        assert all(row["when"] for row in rows)

    def test_search_keeps_keyword_matches_when_query_embedding_fails(self, db):
        newest = f"outlook_calendar:event:{MINE}"
        oldest = f"outlook_calendar:event:{THEIRS}"
        db.executemany(
            "UPDATE items SET occurs_at = ? WHERE item_key = ?",
            [("2026-10-02T10:00:00Z", newest), ("2026-10-01T10:00:00Z", oldest)],
        )
        ItemVectorsRepo(db).put_many([VectorWrite(oldest, "h", [1.0, 0.0])], model="test")

        def unavailable(_texts):
            raise UpstreamError("lemonade", 500, "model unavailable")

        backend = build("hybrid", embed=unavailable, model="test")
        tools = {tool.name: tool for tool in build_read_tools(db, backend=backend)}
        find = tools["activity"].invoke

        [dated] = json.loads(find({"action": "search", "query": "Agenda", "after": "2026-10-02"}))
        assert dated["item_key"] == newest
        assert "outside_requested_dates" not in dated

        undated = json.loads(find({"action": "search", "query": "Agenda", "after": "2026-10-03"}))
        assert {row["item_key"] for row in undated} == {newest, oldest}
        assert all(row["outside_requested_dates"] for row in undated)

    def test_a_document_that_could_not_be_read_says_why(self, tools, db):
        """Measured on a reviewer, not imagined. Five documents indexed as
        titles produced five answers of the form "the synced record has no
        document text" -- true, useless, and indistinguishable from the
        feature being broken. The reason was in `raw_json` the whole time."""
        db.execute(
            """
            INSERT INTO items (item_key, source, kind, external_id, cluster_key,
                               title, body, content_hash, first_seen_run,
                               last_seen_run, last_seen_at, created_at, raw_json)
            VALUES ('files:docx:Linux', 'files', 'docx', 'Linux', 'Linux',
                    'Linux', '', 'h-linux', 'r1', 'r1', '2026-10-29T00:00:00Z',
                    '2026-10-29T00:00:00Z', ?)
            """,
            ('{"unextractable": "python-docx is not installed"}',),
        )
        rows = json.loads(tools["activity"].invoke({"action": "search", "query": "Linux"}))
        found = [r for r in rows if r["item_key"] == "files:docx:Linux"]
        assert found, "the document is in the store and must be findable"
        assert found[0]["not_readable"] == "python-docx is not installed"
        assert found[0]["text"] == ""

    def test_a_readable_item_is_not_annotated(self, tools):
        """Omitted rather than sent empty, so the model is never invited to
        explain an absence that is not there."""
        rows = json.loads(tools["activity"].invoke({"action": "search", "query": "Agenda"}))
        assert rows and not any("not_readable" in row for row in rows)

    def test_an_empty_store_is_stated(self, tmp_path):
        conn = connect(tmp_path / "empty.db")
        migrate(conn)
        tools = {t.name: t for t in build_read_tools(conn)}
        assert "error" in json.loads(tools["briefing"].invoke({"action": "latest"}))


class TestTheProjectIsVisibleButNotWritable:
    """#22 section 7: chat sees a task's project; moving it is #158."""

    def test_no_project_reads_as_other(self, tools):
        listed = json.loads(tools["task"].invoke({"action": "list"}))
        assert listed[0]["project"] == {"project_key": None, "name": "Unfiled"}
        one = json.loads(tools["task"].invoke({"action": "get", "task_ref": TASK}))
        assert one["project"] == {"project_key": None, "name": "Unfiled"}

    def test_an_assigned_project_carries_id_key_and_name(self, db, tools):
        db.execute("UPDATE tasks SET project_key = 'administrative' WHERE task_key = ?", (TASK,))
        handle = db.execute("SELECT handle FROM projects WHERE is_default = 1").fetchone()[0]
        expected = {"project_key": "administrative", "project_id": handle, "name": "Administrative"}
        assert json.loads(tools["task"].invoke({"action": "list"}))[0]["project"] == expected
        assert (
            json.loads(tools["task"].invoke({"action": "get", "task_ref": TASK}))["project"]
            == expected
        )

    def test_no_tool_touches_projects(self, tools):
        assert not [name for name in tools if "project" in name]


class TestConcurrentToolCalls:
    def test_parallel_reads_do_not_misuse_the_connection(self, tools):
        """LangGraph runs a turn's tool calls concurrently.

        Before storage.db.guard existed this raised `InterfaceError: bad
        parameter or other API misuse` -- a message that points at the
        parameters, which are fine, rather than at the overlap, which is not.
        """
        errors: list[str] = []

        def hammer() -> None:
            try:
                for _ in range(25):
                    tools["task"].invoke({"action": "get", "task_ref": TASK})
                    tools["activity"].invoke({"action": "search", "query": "Agenda"})
                    tools["calendar"].invoke({"action": "upcoming"})
            except Exception as exc:
                errors.append(f"{type(exc).__name__}: {exc}")

        threads = [threading.Thread(target=hammer) for _ in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        assert errors == []

    def test_parallel_proposals_all_land(self, gate, db):
        """Two changes proposed in one turn are two rows, not one and a crash."""
        errors: list[str] = []

        def propose(index: int) -> None:
            tools = {
                t.name: t
                for t in build_calendar_tools(gate, thread_id="t", batch_id="batch-x")
            }
            try:
                tools["propose_calendar"].invoke(
                    {
                        "action": "create", "subject": f"Sync {index}",
                        "starts_at": isoformat(SOON),
                        "ends_at": isoformat(SOON + timedelta(minutes=30)),
                    }
                )
            except Exception as exc:
                errors.append(f"{type(exc).__name__}: {exc}")

        threads = [threading.Thread(target=propose, args=(i,)) for i in range(5)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        assert errors == []
        assert len(gate.proposals.batch("batch-x")) == 5


class TestExpiry:
    def test_the_displayed_expiry_is_the_enforced_one(self, gate):
        """It showed created_at, labelled Expires. A user plans around that."""
        from chief_of_staff.calendar.args import Action

        proposal = gate.propose(
            Action.CANCEL,
            {"event_id": MINE},
            thread_id="t",
            batch_id="b",
        )
        deadline = expires_at(proposal, 24)
        assert deadline - parse_iso(proposal.created_at) == timedelta(hours=24)

    def test_the_clock_restarts_at_the_decision(self, gate):
        """Matches _is_stale: an approval sat on for a day is what expires."""
        from chief_of_staff.calendar.args import Action

        proposal = gate.propose(
            Action.CANCEL, {"event_id": MINE}, thread_id="t", batch_id="b"
        )
        approved = gate.approve(proposal.proposal_id)
        assert expires_at(approved, 24) == parse_iso(approved.decided_at) + timedelta(hours=24)

    def test_describe_shows_a_real_deadline(self, gate):
        from chief_of_staff.calendar.args import Action

        proposal = gate.propose(
            Action.CANCEL, {"event_id": MINE}, thread_id="t", batch_id="b"
        )
        text = describe(proposal, ttl_hours=24, tz="UTC")
        assert proposal.created_at not in text
        assert "Expires:" in text


def test_meeting_references_and_details(db, tools):
    calendar = tools["calendar"]
    result = json.loads(calendar.invoke({"action": "find", "subject": "design"}))
    assert len(result) == 1
    meeting = result[0]
    handle = meeting["handle"]
    assert handle.startswith("ME") and meeting["attendees"] == ["colleague@example.com"]
    assert meeting["details"].startswith("Agenda:")
    assert json.loads(calendar.invoke({"action": "find", "event_id": handle.lower()})) == result
    when = SOON.strftime("%Y-%m-%dT%H:%M")
    assert len(json.loads(calendar.invoke({"action": "find", "starts_at": when}))) == 2
    db.execute("UPDATE items SET title='Moved' WHERE external_id=?", (MINE,))
    moved = json.loads(calendar.invoke({"action": "find", "event_id": handle}))
    assert moved[0]["subject"] == "Moved"
    db.execute("UPDATE items SET occurs_at=? WHERE external_id=?",
               (isoformat(utc_now() - timedelta(minutes=5)), MINE))
    ongoing = json.loads(calendar.invoke({"action": "find", "subject": "Moved"}))
    assert ongoing[0]["handle"] == handle
    db.execute("UPDATE items SET calendar_deleted=1 WHERE external_id=?", (MINE,))
    assert json.loads(calendar.invoke({"action": "find", "event_id": handle})) == []


def test_meeting_association_respects_manual_moves_and_unfiled(db, tools):
    from chief_of_staff.briefing.associate import associate_tasks
    from chief_of_staff.models.router import Completion
    from chief_of_staff.storage.calendar_events import file_meeting
    from chief_of_staff.storage.projects_repo import ProjectsRepo
    from chief_of_staff.storage.tasks_repo import TasksRepo

    projects = ProjectsRepo(db)
    project = projects.create("Design")
    alternate = projects.create("Other")

    class Router:
        def complete(self, tag, prompt, **kwargs):
            return Completion(tag=tag, text=json.dumps({str(i): project.project_key
                                                       for i in range(1, 4)}))

    def lookup():
        return json.loads(tools["calendar"].invoke({"action": "find", "subject": "Design"}))[0]

    associate_tasks(TasksRepo(db), Router(), run_id="r1")
    assert lookup()["project_id"] == project.handle
    handle = lookup()["handle"]
    for destination in (alternate.handle, "Unfiled"):
        message = f"Assign {handle} to {destination}"
        result = file_meeting(db, handle, destination, message)
        assert result["assigned"] == handle
        assert result["project_id"] == (alternate.handle if destination != "Unfiled" else "")
        db.execute("UPDATE items SET content_hash = content_hash || '1'")
        associate_tasks(TasksRepo(db), Router(), run_id="r2")
        assert lookup()["project_id"] == (alternate.handle if destination != "Unfiled" else None)


@pytest.mark.parametrize("ambiguous", [True, False])
def test_chat_cannot_choose_an_arbitrary_occurrence(db, gate, tmp_path, ambiguous):
    from langchain_core.messages import AIMessage
    from tests.test_chat_stamp_write_path import ScriptedModel

    from chief_of_staff.agent.conversation import Conversation
    from chief_of_staff.storage.checkpointer import open_checkpointer

    def call(name, **args):
        return AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": name}])

    query = {"starts_at": isoformat(SOON)} if ambiguous else {"subject": "Design review"}
    model = ScriptedModel(script=[
        call("calendar", action="find", **query),
        call("propose_calendar", action="cancel", event_id="ME001"),
        AIMessage(content="Check the proposal."),
    ])
    with open_checkpointer(tmp_path / "meeting.db") as saver:
        chat = Conversation(
            db, model, gate=gate, settings=Settings(data_dir=tmp_path),
            checkpointer=saver, thread_id="meeting",
        )
        request = (
            f"Cancel the meeting at {isoformat(SOON)}" if ambiguous else "Cancel Design review"
        )
        reply = chat.ask(request)
        assert len(reply.proposals) == (0 if ambiguous else 1)
        if ambiguous:
            assert "one meeting" in reply.text
        else:
            assert reply.proposals[0].preview["notifies"] == ["colleague@example.com"]


def test_move_by_handle_preserves_duration_and_rejects_naive_time(tools, gate):
    move = tools["propose_calendar"]
    args = {"action": "move", "event_id": "ME001"}
    assert "refused" in json.loads(move.invoke({**args, "starts_at": "2027-01-05T14:00"}))
    start = SOON + timedelta(hours=4)
    result = json.loads(move.invoke({**args, "starts_at": isoformat(start)}))
    proposal = gate.proposals.get(result["proposal_id"])
    assert proposal.args["event_id"] == MINE
    assert proposal.args["ends_at"] == isoformat(start + timedelta(hours=1))
    assert proposal.status == "pending"
