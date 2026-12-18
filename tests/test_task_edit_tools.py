# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

import json

from chief_of_staff.agent.tools.tasks import build_task_tools
from chief_of_staff.briefing.extract import Candidate, Intent
from chief_of_staff.storage.db import connect
from chief_of_staff.storage.migrate import migrate
from chief_of_staff.storage.notes_repo import NotesRepo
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
    for message in (
        "Do not mark it complete",
        "Is it complete?",
        "Mark it not complete",
        "Mark it complete if the email confirms",
        "Complete the task list",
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
