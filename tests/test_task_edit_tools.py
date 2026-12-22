# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

import json
import sqlite3

import pytest

from chief_of_staff.agent.tools.tasks import build_task_tools, task_references
from chief_of_staff.briefing.extract import Candidate, Intent
from chief_of_staff.storage.db import connect
from chief_of_staff.storage.migrate import migrate
from chief_of_staff.storage.notes_repo import NotesRepo
from chief_of_staff.storage.projects_repo import ProjectsRepo
from chief_of_staff.storage.tasks_repo import TasksRepo, task_key


def test_create_project_task_preserves_user_fields_and_reuses_open_duplicate(tmp_path):
    conn = connect(tmp_path / "cos.db")
    migrate(conn)
    repo = TasksRepo(conn)
    project = ProjectsRepo(conn).create("Publishing")
    message = f"Create a task under {project.handle} to ship version 2.1, priority 81, due Friday"
    task, _ = build_task_tools(
        conn, thread_id="test", intent=lambda: "create", user_message=message,
    )
    args = {
        "action": "create", "title": "Ship version 2.1", "project_id": project.handle.lower(),
        "detail": "Check the package", "notes": "Save the build logs",
        "priority": 81, "due_at": "2027-01-08T10:00:00-05:00",
    }
    for change in ({"project_id": "UNKNOWN"}, {"title": " "}, {"priority": 100},
                   {"due_at": "2027-01-08"}, {"task_ref": "A999"}):
        assert "error" in json.loads(task.invoke(args | change))
    assert repo.count() == 0
    result = json.loads(task.invoke(args))
    assert result["project_id"] == project.handle
    handle, = result["created"]
    row = repo.get_by_handle(handle.lower())
    key = row["task_key"]
    assert row["project_key"] == project.project_key and row["project_locked"]
    note, = NotesRepo(conn).for_scope("task", key)
    assert note.content == "Save the build logs" and note.source_ref.startswith("chat:test:")
    assert row["user_touched_at"] and row["title_locked"] and row["detail_locked"]
    assert row["priority_locked"] and row["due_locked"]
    assert all(entry["actor"] == "user" for entry in repo.history_for(key))
    assert conn.execute("SELECT task_key FROM chat_task_focus").fetchone()[0] == key
    assert json.loads(task.invoke(args | {"title": "SHIP version 2.1"}))["existing"] == [handle]
    assert repo.count() == 1
    repo.upsert_many([Candidate(row["cluster_key"], Intent.DO, "Changed")], run_id="sync")
    assert not repo.assign_project(key, None, "basis")
    row = repo.get(key)
    assert row["title"] == "Ship version 2.1" and row["detail"] == "Check the package"
    assert row["priority"] == 81 and row["due_at"] == "2027-01-08T15:00:00Z"
    repo.set_status(key, "done")
    retry = json.loads(task.invoke(args | {"notes": "", "value": "Save the build logs"}))
    new = repo.get_by_handle(retry["created"][0])
    assert new["handle"] != handle
    assert NotesRepo(conn).for_scope("task", new["task_key"])[0].content == "Save the build logs"
    assert repo.get(key)["status"] == "done" and repo.count() == 2


def test_create_multiple_unfiled_tasks_requires_explicit_request(tmp_path):
    conn = connect(tmp_path / "cos.db")
    migrate(conn)
    args = {"action": "create", "title": ["Book a room", "Print badges"]}
    for label in ("none", "create", "create_many"):
        task, _ = build_task_tools(
            conn, thread_id="test", intent=lambda label=label: label,
            user_message="Create two tasks to book a room and print badges",
        )
        if label == "create_many":
            invalid = args | {"notes": ["First", "x" * 1201]}
            assert "error" in json.loads(task.invoke(invalid))
            assert TasksRepo(conn).count() == 0
            assert not conn.execute("SELECT 1 FROM saved_notes").fetchone()
            assert not conn.execute("SELECT 1 FROM task_handle_registry").fetchone()
        result = json.loads(task.invoke(args | {"notes": ["First", "Second"]}))
        if label != "create_many":
            assert "error" in result and TasksRepo(conn).count() == 0
    assert len(set(result["created"])) == 2
    for handle, expected in zip(result["created"], ["First", "Second"], strict=True):
        row = TasksRepo(conn).get_by_handle(handle)
        assert NotesRepo(conn).for_scope("task", row["task_key"])[0].content == expected
        assert row["project_key"] is None and row["project_locked"]
        assert not row["priority_locked"] and not row["due_locked"]


def test_explicit_handle_overrides_focus_and_unfiled_locks(tmp_path):
    conn = connect(tmp_path / "cos.db")
    migrate(conn)
    repo = TasksRepo(conn)
    repo.upsert_many(
        [Candidate("one", Intent.DO, "First"), Candidate("two", Intent.DO, "Second")], run_id="r"
    )
    first, second = task_key("one", Intent.DO), task_key("two", Intent.DO)
    row = repo.get(second)
    tools = {
        t.name: t
        for t in build_task_tools(
            conn,
            intent=lambda: "complete",
            thread_id="chat-test",
            focus_task_key=first,
            user_message=f"Mark {row['handle']} complete",
        )
    }
    tools["task"].invoke({"action": "complete", "task_ref": row["handle"].lower()})
    assert repo.get(second)["status"] == "done"
    assert repo.get(first)["status"] == "open"
    tools = {
        t.name: t
        for t in build_task_tools(
            conn,
            intent=lambda: "move",
            thread_id="chat-test",
            focus_task_key=first,
            user_message="Move it to Unfiled",
        )
    }
    tools["task"].invoke({"action": "move", "project_id": "Unfiled"})
    assert repo.get(first)["project_key"] is None
    assert repo.get(first)["project_locked"] == 1
    tools = {
        t.name: t
        for t in build_task_tools(
            conn,
            intent=lambda: "task_append",
            thread_id="chat-test",
            focus_task_key=first,
            user_message="Remember use stable builds",
        )
    }
    tools["note"].invoke(
        {"action": "append", "scope": "task", "topic": "decision", "content": "Use stable builds"}
    )
    assert NotesRepo(conn).for_scope("task", first)[0].content == "Use stable builds"


def test_add_note_extends_focused_task_once_and_preserves_the_source(tmp_path):
    conn = connect(tmp_path / "cos.db")
    migrate(conn)
    tasks = TasksRepo(conn)
    tasks.upsert_many(
        [Candidate("one", Intent.DO, "First"), Candidate("two", Intent.DO, "Second")], run_id="r"
    )
    first, second = task_key("one", Intent.DO), task_key("two", Intent.DO)
    notes = NotesRepo(conn)
    original = notes.upsert("task", first, "context", "Draft ready.", "mail:example")

    def save(
        message,
        *,
        scope="task",
        key=first,
        content="Review on Friday.",
        topic="context",
        action="append",
        allowed=True,
    ):
        tools = build_task_tools(
            conn,
            intent=lambda: f"task_{action}" if allowed else "none",
            thread_id="test",
            focus_task_key=first,
            user_message=message,
        )
        tool = next(t for t in tools if t.name == "note")
        return json.loads(
            tool.invoke(
                {
                    "task_ref": tasks.get(key)["handle"],
                    "scope": scope,
                    "topic": topic,
                    "action": action,
                    "content": content,
                }
            )
        )

    request = "Add a note to this task stating that the review is on Friday."
    assert "error" in save(request, key=second)
    assert "error" in save(request, scope="personal")
    for message in ("Add a meeting", "Do not add a note", 'They said "add a note"'):
        assert "error" in save(message, allowed=False)
    assert notes.for_scope("task", first) == [original]
    assert notes.for_scope("task", second) == []
    assert notes.for_scope("personal", "") == []

    handle = tasks.get(first)["handle"]
    named = f"{handle} needs to have a note added to it. Just note down that review is Friday."
    for message in (
        f"Does {handle} need a note?",
        f"{handle} needs a note added if approved.",
        f"{handle} needs a note added?",
        f"{handle} does not need a note added.",
        f'"{named}"',
        f"{handle} needs a note added. Also check {tasks.get(second)['handle']}.",
    ):
        assert "error" in save(message, allowed=False)
    assert "error" in save(named, key=second)
    assert "error" in save(named, scope="personal")
    assert "error" in save(named, scope="project")
    assert notes.for_scope("task", first) == [original]

    expected = "Draft ready.\nReview on Friday."
    assert save(named)["content"] == expected
    assert save(f"Task {handle}, please add a note that review is Friday.")["content"] == expected
    assert save(f"{handle} needs a note added: review is Friday.")["content"] == expected
    assert save(request)["content"] == expected
    assert save("Could you please add a note to this task?")["content"] == expected
    assert "error" in save(request, content="x" * 1200)
    (saved,) = notes.for_scope("task", first)
    assert saved.content == expected
    assert saved.id == original.id
    assert "mail:example" in saved.source_ref
    assert save("Add a note about the deadline", topic="deadline")["content"] == "Review on Friday."
    assert (
        save("Update the note", content="Rescheduled.", action="replace")["content"]
        == "Rescheduled."
    )


@pytest.mark.parametrize(
    "message_template",
    (
        "Mark task {handle} as done",
        "Mark {handle} as done",
        "Complete {handle}",
        "{handle} is done",
        "Task {handle} is complete.",
        "{handle} done!",
    ),
)
def test_mark_task_as_done_accepts_explicit_handle(tmp_path, message_template):
    """A direct command or an explicit status statement identifies one task."""
    conn = connect(tmp_path / "cos.db")
    migrate(conn)
    repo = TasksRepo(conn)
    repo.upsert_many([Candidate("one", Intent.DO, "First")], run_id="r")
    key = task_key("one", Intent.DO)
    row = repo.get(key)
    tools = {
        tool.name: tool
        for tool in build_task_tools(
            conn,
            intent=lambda: "complete",
            thread_id="chat-test",
            user_message=message_template.format(handle=row["handle"]),
        )
    }

    tools["task"].invoke({"action": "complete", "task_ref": row["handle"]})

    assert repo.get(key)["status"] == "done"


def test_joint_completion_validates_all_ids_and_ignores_focus(tmp_path):
    conn = connect(tmp_path / "cos.db")
    migrate(conn)
    repo = TasksRepo(conn)
    names = ("first", "second", "other")
    keys = [task_key(name, Intent.DO) for name in names]
    repo.upsert_many([Candidate(name, Intent.DO, name) for name in names], run_id="r")
    a, b, other = [repo.get(key)["handle"] for key in keys]

    def complete(message, label="complete_all", ref=None):
        tools = build_task_tools(
            conn, thread_id="test", intent=lambda: label, focus_task_key=keys[2],
            user_message=message,
        )
        task = next(t for t in tools if t.name == "task")
        return json.loads(task.invoke({"action": "complete", "task_ref": ref or [a, b]}))

    assert "error" in complete(f"{a} and Z99999999 are done")
    assert "error" in complete(f"{a} and {b} are done", ref=other)
    assert "error" in complete(f"{a} is done, check {b}", label="complete")
    assert "error" in complete(f"Are {a} and {b} done?", label="none")
    assert [repo.get(key)["status"] for key in keys] == ["open", "open", "open"]

    result = complete(f"> {other} is done\n{a.lower()} and {b} are done")
    assert result == {"tasks": [a, b], "status": "done"}
    assert [repo.get(key)["status"] for key in keys] == ["done", "done", "open"]
    timestamp = repo.get(keys[0])["completed_at"]
    complete(f"Mark {a} and {b} complete", ref=[a, b, a])
    assert repo.get(keys[0])["completed_at"] == timestamp


def test_all_task_actions_accept_the_same_id_list(tmp_path):
    conn = connect(tmp_path / "cos.db")
    migrate(conn)
    repo = TasksRepo(conn)
    names = ("first", "second", "other")
    keys = [task_key(name, Intent.DO) for name in names]
    repo.upsert_many([Candidate(name, Intent.DO, name) for name in names], run_id="r")
    a, b, other = [repo.get(key)["handle"] for key in keys]
    project = ProjectsRepo(conn).create("Planning")

    def invoke(action, message, ids, **args):
        tools = build_task_tools(
            conn, thread_id="test", intent=lambda: f"{action}_all", user_message=message,
        )
        task = next(t for t in tools if t.name == "task")
        return json.loads(task.invoke({"action": action, "task_ref": ids, **args}))

    for action in ("list", "get"):
        rows = invoke(action, f"Show {a} and {b}", [a.lower(), b, a])
        assert sorted(row["handle"] for row in rows) == sorted([a, b])
    msg = f"Set {a} and {b} to priority 87"
    for ids in ([a], [a, other], [a, b, "Z99999999"]):
        assert "error" in invoke("edit", msg, ids, field="priority", value="87")
    assert all(not repo.get(key)["priority_locked"] for key in keys)
    conn.execute(
        "CREATE TEMP TRIGGER fail_second BEFORE UPDATE OF priority ON tasks "
        "WHEN OLD.title = 'second' BEGIN SELECT RAISE(ABORT, 'write failed'); END"
    )
    with pytest.raises(sqlite3.IntegrityError, match="write failed"):
        invoke("edit", msg, [a, b], field="priority", value="87")
    assert all(not repo.get(key)["priority_locked"] for key in keys)
    conn.execute("DROP TRIGGER fail_second")
    assert invoke("edit", msg, [a, b], field="priority", value="87")["tasks"] == [a, b]
    assert [repo.get(key)["priority"] for key in keys[:2]] == [87, 87]
    msg = f"Move {a} and {b} to {project.handle}"
    assert invoke("move", msg, [a, b], project_id=project.handle)["project_id"] == project.handle
    assert all(repo.get(key)["project_key"] == project.project_key for key in keys[:2])
    assert not repo.get(keys[2])["project_locked"]
    assert not repo.get(keys[2])["priority_locked"]


@pytest.mark.parametrize("named", [False, True])
def test_direct_hold_update_is_only_a_task_blocker(tmp_path, named):
    conn = connect(tmp_path / "cos.db")
    migrate(conn)
    repo = TasksRepo(conn)
    task, _ = repo.create_manual("Check staging", None)
    other, _ = repo.create_manual("Book a room", None)
    reference = task["handle"] if named else "This task"
    _, note = build_task_tools(
        conn, thread_id="test", intent=lambda: "task_blocker",
        focus_task_key=other["task_key"] if named else task["task_key"],
        user_message=f"{reference} is on hold because the reviewer is away until 03/04",
    )
    args = {
        "action": "append", "topic": "blocker", "task_ref": task["handle"] if named else "",
        "content": "On hold because the reviewer is away until 03/04.",
    }
    for invalid in ({"scope": "personal"}, {"topic": "deadline"}, {"task_ref": other["handle"]}):
        assert "error" in json.loads(note.invoke(args | invalid))
    assert json.loads(note.invoke(args))["topic"] == "blocker"
    row = repo.get(task["task_key"])
    assert row["status"] == "open" and row["due_at"] is None
    assert repo.rank_facts(row)[2] == 25
    changed = json.loads(
        note.invoke(args | {"action": "replace", "content": "On hold until 03/06."})
    )
    assert changed["content"] == args["content"] + "\nOn hold until 03/06."
    for update, penalty in (
        ("No longer on hold.", 0), ("Waiting for access.", 20),
        (args["content"], 25), ("Review again next week.", 25),
    ):
        NotesRepo(conn).write_from_chat(
            "task", row["task_key"], "blocker", update, "chat:test", replace=False,
        )
        assert repo.rank_facts(row)[2] == penalty
    assert not NotesRepo(conn).for_scope("task", other["task_key"])


def test_chat_deletes_only_the_named_tasks_unique_note_created_today(tmp_path, monkeypatch):
    from datetime import datetime
    from zoneinfo import ZoneInfo

    conn = connect(tmp_path / "cos.db")
    migrate(conn)
    project = ProjectsRepo(conn).create("Planning")
    repo = TasksRepo(conn)
    task, _ = repo.create_manual("Check staging", project.project_key)
    other, _ = repo.create_manual("Book a room", None)
    key = task["task_key"]
    notes = NotesRepo(conn)
    shared = notes.upsert("project", project.project_key, "context", "Shared")
    old = notes.add_comment(key, "Yesterday, edited today")
    current = notes.upsert("task", key, "blocker", "Waiting for review")
    conn.executemany(
        "UPDATE saved_notes SET created_at=? WHERE id=?",
        [("2027-01-02T04:59:00Z", old.id), ("2027-01-02T05:01:00Z", current.id)],
    )
    zone = "America/New_York"
    monkeypatch.setattr(
        "chief_of_staff.agent.tools.tasks.local_now",
        lambda tz: datetime(2027, 1, 2, 10, tzinfo=ZoneInfo(tz)),
    )
    _, note = build_task_tools(
        conn, thread_id="test", intent=lambda: "task_delete_today", timezone=zone,
        user_message=f"Can you delete the note we created today for {task['handle']}?",
        focus_task_key=other["task_key"],
    )
    for invalid in ({"task_ref": other["handle"]}, {"scope": "project"}, {"scope": "personal"}):
        assert "error" in json.loads(note.invoke({"action": "delete", **invalid}))
    result = json.loads(note.invoke({"action": "delete", "task_ref": task["handle"]}))
    assert result["deleted"] == current.id
    assert "error" in json.loads(note.invoke({"action": "delete"}))
    assert [n.id for n in notes.for_scope("task", key)] == [old.id]
    assert notes.for_scope("project", project.project_key) == [shared]


def test_chat_delete_needs_one_unambiguous_authorized_note(tmp_path):
    conn = connect(tmp_path / "cos.db")
    migrate(conn)
    task, _ = TasksRepo(conn).create_manual("Prepare summary", None)
    key = task["task_key"]
    notes = NotesRepo(conn)
    first = notes.add_comment(key, "First")
    second = notes.add_comment(key, "Second")

    def delete(message, intent, **args):
        _, tool = build_task_tools(
            conn, thread_id="test", intent=lambda: intent, focus_task_key=key,
            user_message=message,
        )
        return json.loads(tool.invoke({"action": "delete", **args}))

    assert "error" in delete("What does the note say?", "none")
    assert "error" in delete("Delete today's note on this task", "task_delete_today")
    assert "error" in delete("Delete the note on this task", "task_delete", note_id=first.id)
    assert len(notes.for_scope("task", key)) == 2
    result = delete(f"Remove note #{second.id} from this task", "task_delete", note_id=second.id)
    assert result["deleted"] == second.id
    assert notes.for_scope("task", key) == [first]


def test_conversational_completion_requires_the_focused_task(tmp_path):
    conn = connect(tmp_path / "cos.db")
    migrate(conn)
    repo = TasksRepo(conn)
    repo.upsert_many(
        [Candidate("one", Intent.DO, "First"), Candidate("two", Intent.DO, "Second")], run_id="r"
    )
    first, second = task_key("one", Intent.DO), task_key("two", Intent.DO)

    def complete(focus, reference, message="OK, mark that as done please."):
        tools = build_task_tools(
            conn,
            intent=lambda: "complete",
            thread_id="test",
            focus_task_key=focus,
            user_message=message,
        )
        tool = next(t for t in tools if t.name == "task")
        return json.loads(tool.invoke({"action": "complete", "task_ref": reference}))

    assert "task ID" in complete("", first)["error"]
    assert "task ID" in complete(first, second)["error"]
    assert "task ID" in complete(first, first, f"{repo.get(second)['handle']} is done")["error"]
    assert repo.get(first)["status"] == "open"
    assert complete(first, "")["status"] == "done"
    assert repo.get(first)["status"] == "done"
    assert repo.get(second)["status"] == "open"


def test_unclear_task_does_not_edit_anything(tmp_path):
    conn = connect(tmp_path / "cos.db")
    migrate(conn)
    tools = {
        t.name: t for t in build_task_tools(conn, intent=lambda: "none", thread_id="chat-test")
    }
    assert (
        "explicit request" in json.loads(tools["task"].invoke({"action": "complete"}))["error"]
    )


def test_source_only_call_cannot_complete_or_move(tmp_path):
    conn = connect(tmp_path / "cos.db")
    migrate(conn)
    repo = TasksRepo(conn)
    repo.upsert_many([Candidate("one", Intent.DO, "First")], run_id="r")
    key = task_key("one", Intent.DO)
    tools = {
        t.name: t
        for t in build_task_tools(
            conn,
            intent=lambda: "none",
            thread_id="chat-test",
            focus_task_key=key,
            user_message="Summarize this email",
        )
    }
    tools["task"].invoke({"action": "complete"})
    tools["task"].invoke({"action": "move", "project_id": "Unfiled"})
    assert repo.get(key)["status"] == "open"
    assert repo.get(key)["project_locked"] == 0


def test_non_requests_and_ambiguous_destinations_never_edit(tmp_path):
    conn = connect(tmp_path / "cos.db")
    migrate(conn)
    repo = TasksRepo(conn)
    repo.upsert_many([Candidate("one", Intent.DO, "First")], run_id="r")
    key = task_key("one", Intent.DO)
    handle = repo.get(key)["handle"]
    for message in (
        f"{handle} is done?",
        f"{handle} is not done",
        f"{handle} is done if the build passes",
        f'"{handle} is done"',
        f"The email says {handle} is done",
        f"{handle} is done and another task is open",
        "Do not mark it complete",
        "Is it complete?",
        "Mark it not complete",
        "Mark it complete if the email confirms",
        "Complete the task list",
        "What is this task?",
        "Tell me about the task",
        "Mark task done",
        "Complete that report",
        "OK, mark that as done if approved",
        'The email said "mark it complete"',
    ):
        tools = {
            t.name: t
            for t in build_task_tools(
                conn,
                intent=lambda: "none",
                thread_id="chat-test",
                focus_task_key=key,
                user_message=message,
            )
        }
        tools["task"].invoke({"action": "complete"})
        assert repo.get(key)["status"] == "open"
    tools = {
        t.name: t
        for t in build_task_tools(
            conn,
            intent=lambda: "move",
            thread_id="chat-test",
            focus_task_key=key,
            user_message="Move it to Unfiled or Dashboard",
        )
    }
    tools["task"].invoke({"action": "move", "project_id": "Unfiled"})
    assert repo.get(key)["project_locked"] == 0


@pytest.mark.parametrize("code", [None, "P123"])
def test_belongs_to_moves_only_the_named_task_to_the_named_project(tmp_path, code):
    conn = connect(tmp_path / "cos.db")
    migrate(conn)
    projects = ProjectsRepo(conn)
    source = projects.create("Planning")
    destination = projects.create("Publishing", code=code)
    assert destination.code and destination.code != source.code
    tasks = TasksRepo(conn)
    tasks.upsert_many(
        [Candidate("one", Intent.DO, "First"), Candidate("two", Intent.DO, "Second")], run_id="r"
    )
    first, second = task_key("one", Intent.DO), task_key("two", Intent.DO)
    tasks.edit(first, "project_key", source.project_key)
    handle = tasks.get(first)["handle"]

    def move(message, project=destination.code, ref=handle, allowed=True):
        tools = build_task_tools(
            conn,
            intent=lambda: "move" if allowed else "none",
            thread_id="test",
            focus_task_key=second,
            user_message=message,
        )
        tool = next(t for t in tools if t.name == "task")
        return json.loads(tool.invoke({"action": "move", "task_ref": ref, "project_id": project}))

    request = f"{handle} belongs to {destination.code.lower()}"
    assert task_references(request, conn) == [handle]
    for message in (
        request + "?",
        f'"{request}"',
        request + " if approved",
        f"{handle} belongs to UNKNOWN",
        f"{handle} belongs to {source.code} or {destination.code}",
    ):
        assert "error" in move(message, allowed=False)
    assert "error" in move(request, project=source.code)
    assert "error" in move(request, ref=tasks.get(second)["handle"])
    assert tasks.get(first)["project_key"] == source.project_key
    assert move(request)["project_key"] == destination.project_key
    row = tasks.get(first)
    assert row["handle"] == handle and row["project_locked"]
    assert tasks.get(second)["project_key"] is None
    assert (
        move(f"Task {handle} belongs to project {source.code}.", project=source.code)["project_key"]
        == source.project_key
    )
    assert move(f"Move {handle} to {destination.code}")["project_key"] == destination.project_key

    admin = projects.get("administrative")
    result = move(f"Move {handle} to Project {admin.handle}.", project=admin.handle)
    assert result["task"] == handle
    assert result["project_id"] == admin.handle
    assert result["project_name"] == "Administrative"
    assert result["project_key"] == tasks.get(first)["project_key"] == "administrative"
    unfiled = move(f"Move {handle} to Unfiled", project="Unfiled")
    assert unfiled["project_id"] is None and unfiled["project_name"] == "Unfiled"


@pytest.mark.parametrize(
    "field,value,expected",
    [
        ("title", "A new title", "A new title"),
        ("detail", "Revised details", "Revised details"),
        ("priority", "87", 87),
        ("due_at", "2027-04-01T12:00:00+02:00", "2027-04-01T10:00:00Z"),
        ("priority", "100", None),
        ("priority", "0", None),
        ("due_at", "2027-04-01", None),
        ("title", " ", None),
    ],
)
def test_task_edit_validates_field_and_value(tmp_path, field, value, expected):
    conn = connect(tmp_path / "cos.db")
    migrate(conn)
    tasks = TasksRepo(conn)
    tasks.upsert_many([Candidate("one", Intent.DO, "Example")], run_id="r")
    key = task_key("one", Intent.DO)
    before = tasks.get(key)
    tools = build_task_tools(
        conn, thread_id="test", intent=lambda: "edit", focus_task_key=key,
        user_message=f"Set this task's {field} to {value}",
    )
    task = next(t for t in tools if t.name == "task")
    assert "error" in json.loads(task.invoke({"action": "complete"}))
    result = json.loads(task.invoke({"action": "edit", "field": field, "value": value}))
    if expected is None:
        assert "error" in result and tasks.get(key) == before
    else:
        assert tasks.get(key)[field] == expected
        assert tasks.get(key)["status"] == "open"


def test_note_read_cannot_overwrite_or_change_scope(tmp_path):
    conn = connect(tmp_path / "cos.db")
    migrate(conn)
    project = ProjectsRepo(conn).create("Example")
    tools = build_task_tools(
        conn, thread_id="test", intent=lambda: "project_append",
        user_message=f"Remember for project {project.handle} that meetings are weekly.",
    )
    note = next(t for t in tools if t.name == "note")
    args = {"scope": "project", "project_ref": project.handle}
    note.invoke({**args, "action": "append", "content": "Weekly"})
    assert "error" in json.loads(note.invoke({**args, "action": "replace", "content": "Never"}))
    assert json.loads(note.invoke({**args, "action": "get"}))[0]["content"] == "Weekly"
    assert "error" in json.loads(note.invoke({
        "action": "append", "scope": "personal", "content": "Never",
    }))
