# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

import json

import pytest

from chief_of_staff.agent.tools.tasks import build_task_tools, task_references
from chief_of_staff.briefing.extract import Candidate, Intent
from chief_of_staff.storage.db import connect
from chief_of_staff.storage.migrate import migrate
from chief_of_staff.storage.notes_repo import NotesRepo
from chief_of_staff.storage.projects_repo import ProjectsRepo
from chief_of_staff.storage.tasks_repo import TasksRepo, task_key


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
            thread_id="chat-test",
            focus_task_key=first,
            user_message=f"Mark {row['handle']} complete",
        )
    }
    tools["complete_task"].invoke({"task_ref": row["handle"].lower()})
    assert repo.get(second)["status"] == "done"
    assert repo.get(first)["status"] == "open"
    tools = {
        t.name: t
        for t in build_task_tools(
            conn,
            thread_id="chat-test",
            focus_task_key=first,
            user_message="Move it to Unfiled",
        )
    }
    tools["move_task"].invoke({})
    assert repo.get(first)["project_key"] is None
    assert repo.get(first)["project_locked"] == 1
    tools = {
        t.name: t
        for t in build_task_tools(
            conn,
            thread_id="chat-test",
            focus_task_key=first,
            user_message="Remember use stable builds",
        )
    }
    tools["save_note"].invoke(
        {"scope": "task", "topic": "decision", "content": "Use stable builds"}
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

    def save(message, *, scope="task", key=first, content="Review on Friday.", topic="context"):
        tools = build_task_tools(conn, thread_id="test", focus_task_key=first, user_message=message)
        tool = next(t for t in tools if t.name == "save_note")
        return json.loads(
            tool.invoke(
                {
                    "task_ref": tasks.get(key)["handle"],
                    "scope": scope,
                    "topic": topic,
                    "content": content,
                }
            )
        )

    request = "Add a note to this task stating that the review is on Friday."
    assert "error" in save(request, key=second)
    assert "error" in save(request, scope="personal")
    for message in ("Add a meeting", "Do not add a note", 'They said "add a note"'):
        assert "error" in save(message)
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
        assert "error" in save(message)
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
    assert save("Update the note", content="Rescheduled.")["content"] == "Rescheduled."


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
            thread_id="chat-test",
            user_message=message_template.format(handle=row["handle"]),
        )
    }

    tools["complete_task"].invoke({"task_ref": row["handle"]})

    assert repo.get(key)["status"] == "done"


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
            thread_id="test",
            focus_task_key=focus,
            user_message=message,
        )
        tool = next(t for t in tools if t.name == "complete_task")
        return json.loads(tool.invoke({"task_ref": reference}))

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
    tools = {t.name: t for t in build_task_tools(conn, thread_id="chat-test")}
    assert "explicit request" in json.loads(tools["complete_task"].invoke({}))["error"]


def test_source_only_call_cannot_complete_or_move(tmp_path):
    conn = connect(tmp_path / "cos.db")
    migrate(conn)
    repo = TasksRepo(conn)
    repo.upsert_many([Candidate("one", Intent.DO, "First")], run_id="r")
    key = task_key("one", Intent.DO)
    tools = {
        t.name: t
        for t in build_task_tools(
            conn, thread_id="chat-test", focus_task_key=key, user_message="Summarize this email"
        )
    }
    tools["complete_task"].invoke({})
    tools["move_task"].invoke({})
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
                conn, thread_id="chat-test", focus_task_key=key, user_message=message
            )
        }
        tools["complete_task"].invoke({})
        assert repo.get(key)["status"] == "open"
    tools = {
        t.name: t
        for t in build_task_tools(
            conn,
            thread_id="chat-test",
            focus_task_key=key,
            user_message="Move it to Unfiled or Dashboard",
        )
    }
    tools["move_task"].invoke({})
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

    def move(message, project=destination.code, ref=handle):
        tools = build_task_tools(
            conn, thread_id="test", focus_task_key=second, user_message=message
        )
        tool = next(t for t in tools if t.name == "move_task")
        return json.loads(tool.invoke({"task_ref": ref, "project_key": project}))

    request = f"{handle} belongs to {destination.code.lower()}"
    assert task_references(request) == [handle]
    for message in (
        request + "?",
        f'"{request}"',
        request + " if approved",
        f"{handle} belongs to UNKNOWN",
        f"{handle} belongs to {source.code} or {destination.code}",
    ):
        assert "error" in move(message)
    assert "error" in move(request, project=source.code)
    assert "error" in move(request, ref=tasks.get(second)["handle"])
    assert tasks.get(first)["project_key"] == source.project_key
    assert move(request)["project_key"] == destination.project_key
    row = tasks.get(first)
    assert row["handle"] == handle and row["project_locked"]
    assert tasks.get(second)["project_key"] is None
    assert (
        move(f"Task {handle} belongs to project {source.code}.", project=None)["project_key"]
        == source.project_key
    )
    assert move(f"Move {handle} to {destination.code}")["project_key"] == destination.project_key

    admin = projects.get("administrative")
    result = move(f"Move {handle} to Project {admin.handle}.", project=admin.handle)
    assert result["task"] == handle
    assert result["project_id"] == admin.handle
    assert result["project_name"] == "Administrative"
    assert result["project_key"] == tasks.get(first)["project_key"] == "administrative"
    unfiled = move(f"Move {handle} to Unfiled", project=None)
    assert unfiled["project_id"] is None and unfiled["project_name"] == "Unfiled"
