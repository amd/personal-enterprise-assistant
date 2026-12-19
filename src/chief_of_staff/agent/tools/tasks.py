# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Explicit user operations shared with the task board."""

from __future__ import annotations

import json
import re
import sqlite3
import uuid
from collections.abc import Callable
from datetime import datetime
from typing import Literal

from langchain_core.tools import BaseTool, tool

from ...events import emit
from ...storage.db import guard
from ...storage.notes_repo import NotesRepo
from ...storage.projects_repo import ADMINISTRATIVE, UNFILED_NAME, ProjectsRepo
from ...storage.tasks_repo import DONE, TasksRepo
from ...time_utils import isoformat
from .read import get_task, list_tasks


def task_references(message: str, conn: sqlite3.Connection) -> list[str]:
    """Ignore legacy project codes shaped like task IDs unless a task also owns the ID."""
    refs = re.findall(r"\b[A-Za-z][0-9]{3,}\b", message)
    if not refs:
        return []
    codes = {p.code.upper() for p in ProjectsRepo(conn).list_all()}
    return [r for r in refs if r.upper() not in codes or TasksRepo(conn).get_by_handle(r)]


def build_task_tools(
    conn: sqlite3.Connection,
    *,
    thread_id: str,
    intent: Callable[[], str],
    focus_task_key: str = "",
    user_message: str = "",
) -> list[BaseTool]:
    """Build operations for explicit requests in the current user message."""

    def resolve(reference: str) -> sqlite3.Row | None:
        repo = TasksRepo(conn)
        handles = task_references(user_message, conn)
        targets = {
            str(row["task_key"])
            for handle in handles
            if (row := repo.get_by_handle(handle)) is not None
        }
        if len(targets) > 1 or any(repo.get_by_handle(h) is None for h in handles):
            return None
        allowed = next(iter(targets), focus_task_key)
        row = repo.get_by_reference(reference or allowed)
        return row if row is not None and row["task_key"] == allowed else None

    def mentioned(label: str) -> bool:
        return bool(re.search(r"(?<!\w)" + re.escape(label) + r"(?!\w)", user_message, re.I))

    def refused() -> str:
        return json.dumps({
            "error": "No matching explicit request.",
            "clarification": "Please clarify which task or note you want to change and how.",
        })

    def missing() -> str:
        return json.dumps({"error": "Please specify the task ID."})

    @tool
    def task(
        action: Literal["list", "get", "edit", "complete", "move"],
        task_ref: str = "",
        project_id: str = "",
        field: Literal["title", "detail", "priority", "due_at"] | None = None,
        value: str = "",
        status: str = "open",
        limit: int = 20,
    ) -> str:
        """Use list with status (open, likely_done, done, dismissed) and limit.
        For other actions use task_ref (task ID or key), or omit for the focused task.
        get returns notes, source evidence and any stored code review. Cite that evidence.
        edit sets one field to value (text, priority 1-99, or ISO due_at with offset).
        complete marks done. move needs project_id (ID, name or Unfiled).
        """
        if action == "list":
            return list_tasks(conn, limit, status)
        if action == "get":
            return get_task(conn, task_ref or focus_task_key)
        if (action != "move" and project_id) or (action != "edit" and (field or value)):
            return refused()
        if not user_message.strip() or intent() != action:
            return refused()
        with guard(conn):
            row = resolve(task_ref)
            if row is None:
                return missing()
            if action == "edit":
                if not field or not value.strip():
                    return json.dumps({"error": "Specify a field and its new value."})
                updated: str | int = value.strip()
                if field == "priority":
                    if not value.isdecimal() or len(value) > 2 or not 1 <= int(value) <= 99:
                        return json.dumps({"error": "Priority must be 1-99."})
                    updated = int(value)
                if field == "due_at":
                    try:
                        due = datetime.fromisoformat(value)
                        if due.tzinfo is None:
                            raise ValueError
                        updated = isoformat(due)
                    except ValueError:
                        return json.dumps({"error": "Supply an ISO date and time with offset."})
                if not TasksRepo(conn).edit(row["task_key"], field, updated):
                    return missing()
                emit("tasks.changed")
                return json.dumps({"task": row["handle"], "field": field, "value": updated})
            if action == "complete":
                TasksRepo(conn).set_status(str(row["task_key"]), DONE)
                emit("tasks.changed")
                return json.dumps({"task": row["handle"], "status": DONE})

            if not project_id or re.search(r"\bor\b", user_message, re.I):
                return json.dumps({"error": "Please specify one destination project ID."})
            project = None
            if project_id.casefold() == UNFILED_NAME.casefold():
                if not mentioned(UNFILED_NAME):
                    return refused()
            else:
                matches = [
                    p
                    for p in ProjectsRepo(conn).list_all()
                    if p.matches(project_id) and any(mentioned(label) for label in p.references)
                ]
                if len(matches) != 1:
                    return json.dumps({"error": "Please specify the destination project ID."})
                project = matches[0]
            destination = project.project_key if project else None
            if not TasksRepo(conn).edit(str(row["task_key"]), "project_key", destination):
                return missing()
            emit("tasks.changed")
            return json.dumps(
                {
                    "moved": True,
                    "task": row["handle"],
                    "project_id": project.handle if project else None,
                    "project_name": project.name if project else UNFILED_NAME,
                    "project_key": destination,
                }
            )

    @tool
    def note(
        action: Literal["get", "append", "replace"],
        scope: Literal["task", "project", "personal"] = "task",
        topic: str = "context",
        content: str = "",
        task_ref: str = "",
        project_ref: str = "",
    ) -> str:
        """get reads notes in one scope. append adds content. replace corrects a whole topic.
        Use task_ref for a task ID or omit for the focused task. For project scope use
        project_ref or the task's parent. Personal memory needs an explicit user request.
        Topics are context, decision, deadline, action_items, blocker, commitment, preference.
        Supply only new facts for append. For replace retain compatible existing facts.
        """
        if action != "get" and (not user_message.strip() or intent() != f"{scope}_{action}"):
            return refused()
        if (scope != "project" and project_ref) or (scope == "personal" and task_ref):
            return refused()
        with guard(conn):
            key = ""
            if scope == "project" and project_ref:
                matches = [p for p in ProjectsRepo(conn).list_all() if p.matches(project_ref)]
                if len(matches) != 1 or matches[0].project_key == ADMINISTRATIVE:
                    return json.dumps({"error": "Please specify a project ID."})
                project = matches[0]
                if not any(mentioned(label) for label in project.references):
                    return refused()
                key = project.project_key
            elif scope != "personal":
                row = resolve(task_ref)
                if row is None:
                    return missing()
                key = str(row["task_key"])
                if scope == "project":
                    if row["project_key"] in (None, ADMINISTRATIVE):
                        return json.dumps({"error": "This task has no shared project notes."})
                    key = str(row["project_key"])
            notes = NotesRepo(conn)
            if action == "get":
                return json.dumps(
                    [
                        {"topic": n.topic, "content": n.content, "source_ref": n.source_ref}
                        for n in notes.for_scope(scope, key)
                    ]
                )
            source = f"chat:{thread_id}:{uuid.uuid4().hex}"
            try:
                saved = notes.write_from_chat(
                    scope, key, topic, content, source, replace=action == "replace"
                )
            except ValueError as exc:
                return json.dumps({"error": str(exc)})
            emit("tasks.changed")
            return json.dumps(
                {"scope": saved.scope, "topic": saved.topic, "content": saved.content}
            )

    return [task, note]
