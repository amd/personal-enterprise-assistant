# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

from __future__ import annotations

import pytest

from chief_of_staff.storage.db import connect
from chief_of_staff.storage.migrate import migrate
from chief_of_staff.storage.notes_repo import NotesRepo


@pytest.fixture
def notes(tmp_path):
    conn = connect(tmp_path / "cos.db")
    migrate(conn)
    return NotesRepo(conn)


def test_a_newer_source_replaces_the_same_topic_out_of_order(notes):
    notes.upsert(
        "task", "task-a", "deadline", "Finish on Wednesday", "mail:1", "2026-12-10T00:00:00Z"
    )
    notes.upsert(
        "task", "task-a", "deadline", "Finish on Thursday", "mail:2", "2026-12-11T00:00:00Z"
    )
    notes.upsert(
        "task", "task-a", "deadline", "Finish on Tuesday", "mail:0", "2026-12-09T00:00:00Z"
    )
    notes.upsert(
        "task", "task-a", "action_items", "Ask QA to verify it", "mail:2", "2026-12-11T00:00:00Z"
    )

    found = {note.topic: note for note in notes.for_scope("task", "task-a")}
    assert (
        found["deadline"].content,
        found["deadline"].source_at,
        found["deadline"].source_ref,
    ) == (
        "Finish on Thursday",
        "2026-12-11T00:00:00.000000Z",
        "mail:2",
    )
    assert found["action_items"].content == "Ask QA to verify it"


def test_relevant_notes_keep_personal_project_and_task_context_separate(notes):
    notes.upsert("personal", "", "preference", "Prefer Thursday reviews", "chat:1")
    notes.upsert("project", "dashboard", "context", "Dashboard deploys on Thursdays", "mail:2")
    notes.upsert("task", "task-a", "action_items", "Verify the release candidate", "mail:3")

    found = notes.relevant(task_key="task-a", project_key="dashboard")
    assert {(note.scope, note.content) for note in found} == {
        ("personal", "Prefer Thursday reviews"),
        ("project", "Dashboard deploys on Thursdays"),
        ("task", "Verify the release candidate"),
    }


def test_fractional_seconds_sort_after_the_same_whole_second(notes):
    notes.upsert(
        "task", "task-a", "decision", "Use the old plan", "mail:1", "2026-12-11T00:00:00Z"
    )
    notes.upsert(
        "task",
        "task-a",
        "decision",
        "Use the corrected plan",
        "chat:1",
        "2026-12-11T00:00:00.250000Z",
    )

    [note] = notes.for_scope("task", "task-a")
    assert note.content == "Use the corrected plan"


def test_a_project_note_is_not_rebound_when_the_project_key_is_reused(notes):
    notes.upsert("project", "dashboard", "context", "Old dashboard history", "mail:1")

    assert notes.for_scope("project", "dashboard-2") == []
    assert [note.content for note in notes.for_scope("project", "dashboard")] == [
        "Old dashboard history"
    ]


def test_administrative_tasks_do_not_receive_shared_project_notes(notes):
    notes.upsert("project", "administrative", "context", "Employee A review", "mail:a")
    notes.upsert("task", "employee-b", "action_items", "Submit B's timesheet", "mail:b")

    found = notes.relevant(task_key="employee-b", project_key="administrative")
    assert [(note.scope, note.content) for note in found] == [
        ("task", "Submit B's timesheet")
    ]
