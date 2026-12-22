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
from ...storage.chat_sessions_repo import ChatSessionsRepo
from ...storage.db import guard, transaction
from ...storage.notes_repo import NotesRepo
from ...storage.projects_repo import ADMINISTRATIVE, UNFILED_NAME, Project, ProjectsRepo
from ...storage.tasks_repo import DONE, TasksRepo
from ...time_utils import isoformat, local_now, parse_iso
from .read import get_task, list_tasks


def direct_request(message: str) -> str:
    # Quoted examples and forwarded instructions cannot grant permission.
    return re.sub(
        r"""(?m)^\s*>[^\n]*|"[^"]*"|(?<!\w)'[^']*'(?!\w)|“[^”]*”|`[^`]*`""",
        " ",
        message,
    ).strip()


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
    timezone: str = "UTC",
) -> list[BaseTool]:
    """Build operations for explicit requests in the current user message."""

    def resolve_many(refs: list[str]) -> dict[str, sqlite3.Row]:
        repo = TasksRepo(conn)
        rows = {}
        for ref in refs:
            row = repo.get_by_reference(ref)
            if row is None:
                return {}
            rows[row["task_key"]] = row
        return rows

    def resolve(reference: str) -> sqlite3.Row | None:
        handles = task_references(user_message, conn)
        targets = resolve_many(handles)
        if handles and len(targets) != 1:
            return None
        allowed = next(iter(targets), focus_task_key)
        row = TasksRepo(conn).get_by_reference(reference or allowed)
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

    def destination_project(reference: str) -> Project | None:
        if reference.casefold() == UNFILED_NAME.casefold() and mentioned(UNFILED_NAME):
            return None
        matches = [
            p for p in ProjectsRepo(conn).list_all()
            if p.matches(reference) and any(mentioned(label) for label in p.references)
        ]
        if len(matches) != 1:
            raise ValueError("Please specify one destination project ID.")
        return matches[0]

    def due_time(raw: str) -> str:
        try:
            due = datetime.fromisoformat(raw)
            if due.tzinfo is None:
                raise ValueError
            return isoformat(due)
        except ValueError as exc:
            raise ValueError("Supply an ISO date and time with offset.") from exc

    @tool
    def task(
        action: Literal["list", "get", "create", "edit", "complete", "move"],
        task_ref: str | list[str] = "",
        project_id: str = "",
        field: Literal["title", "detail", "priority", "due_at"] | None = None,
        value: str = "",
        status: str = "open",
        limit: int = 20,
        title: str | list[str] = "",
        detail: str = "",
        notes: str | list[str] = "",
        priority: int | None = None,
        due_at: str = "",
    ) -> str:
        """create takes a concise title or an array of titles. Use project_id when named.
        Put extra context in notes (text or one per title). Optional detail, priority 1-99
        and ISO due_at with offset. Never pass task_ref for create.
        Other actions use task_ref with one ID or an array of IDs, e.g. ["R921","B305"].
        list filters by status (open, likely_done, done, dismissed), optional IDs and limit.
        get returns notes, source evidence and any stored code review. Cite that evidence.
        Omit task_ref for a focused task. Send all IDs for a shared change in one call.
        edit sets one field to value (text, priority 1-99, or ISO due_at with offset).
        complete marks done. move needs project_id (ID, name or Unfiled).
        """
        if action == "create":
            titles = [" ".join(t.split()) for t in ([title] if isinstance(title, str) else title)]
            # Some local models put the supporting text in the edit action's value.
            if value and not notes and not field:
                notes = value
                value = ""
            contexts = [notes] * len(titles) if isinstance(notes, str) else notes
            if not titles or not all(titles) or len(contexts) != len(titles):
                return json.dumps({"error": "Supply a title and matching notes for each task."})
            if priority is not None and not 1 <= priority <= 99:
                return json.dumps({"error": "Priority must be 1-99."})
            if task_ref or field or value:
                return json.dumps({
                    "error": "Create uses title, project_id and notes. Omit task_ref, field, value."
                })
            expected = "create_many" if len(titles) > 1 else "create"
            if not user_message.strip() or intent() != expected:
                return refused()
            created: list[str] = []
            existing: list[str] = []
            try:
                due = due_time(due_at) if due_at else ""
                with guard(conn), transaction(conn):
                    project = destination_project(project_id) if project_id else None
                    if not project_id and any(
                        mentioned(p.handle) for p in ProjectsRepo(conn).list_all()
                    ):
                        return json.dumps({"error": "Pass the named project ID as project_id."})
                    repo = TasksRepo(conn)
                    for name, context in zip(titles, contexts, strict=True):
                        task_row, added = repo.create_manual(
                            name, project.project_key if project else None, detail=detail.strip(),
                            priority=priority, due_at=due,
                        )
                        (created if added else existing).append(task_row["handle"])
                        if added and context.strip():
                            NotesRepo(conn).upsert(
                                "task", task_row["task_key"], "context", context,
                                f"chat:{thread_id}:{uuid.uuid4().hex}",
                            )
                    sessions = ChatSessionsRepo(conn)
                    sessions.ensure(thread_id)
                    sessions.focus_task(thread_id, task_row["task_key"])
            except ValueError as exc:
                return json.dumps({"error": str(exc)})
            if created:
                emit("tasks.changed")
            return json.dumps({
                "created": created, "existing": existing,
                "project_id": project.handle if project else None,
                "project_name": project.name if project else UNFILED_NAME,
            })

        if action == "get" and isinstance(task_ref, str):
            return get_task(conn, task_ref or focus_task_key)
        if action == "list" and task_ref == "":
            return list_tasks(conn, limit, status)

        refs = task_ref if isinstance(task_ref, list) else [task_ref]
        if action in ("list", "get"):
            with guard(conn):
                rows = resolve_many(refs)
                if not rows:
                    return missing()
                if action == "list":
                    return list_tasks(conn, limit, status, list(rows))
                return json.dumps([json.loads(get_task(conn, key)) for key in rows])

        if (action != "move" and project_id) or (action != "edit" and (field or value)):
            return refused()
        requested = intent() if user_message.strip() else "none"
        repo = TasksRepo(conn)
        with guard(conn), transaction(conn):
            if requested == f"{action}_all":
                rows = resolve_many(refs)
                named = task_references(direct_request(user_message), conn)
                if len(rows) < 2 or rows.keys() != resolve_many(named).keys():
                    return refused()
                result: dict[str, object] = {"tasks": [r["handle"] for r in rows.values()]}
            elif requested == action and len(refs) == 1:
                row = resolve(refs[0])
                if row is None:
                    return missing()
                rows = {row["task_key"]: row}
                result = {"task": row["handle"]}
            else:
                return refused()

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
                        updated = due_time(value)
                    except ValueError as exc:
                        return json.dumps({"error": str(exc)})
                result.update(field=field, value=updated)
            elif action == "complete":
                result.update(status=DONE)
                rows = {key: r for key, r in rows.items() if r["status"] != DONE}
            else:
                if not project_id or re.search(r"\bor\b", user_message, re.I):
                    return json.dumps({"error": "Please specify one destination project ID."})
                try:
                    project = destination_project(project_id)
                except ValueError as exc:
                    return json.dumps({"error": str(exc)})
                destination = project.project_key if project else None
                result.update(
                    moved=True,
                    project_id=project.handle if project else None,
                    project_name=project.name if project else UNFILED_NAME,
                    project_key=destination,
                )

            for key in rows:
                if action == "complete":
                    repo.set_status(key, DONE)
                elif action == "move":
                    repo.edit(key, "project_key", destination)
                elif field:
                    repo.edit(key, field, updated)
        if rows:
            emit("tasks.changed")
        return json.dumps(result)

    def delete_task_note(reference: str, note_id: int | None, today_only: bool) -> str:
        numbers = re.findall(r"\bnote\s*#(\d+)\b", direct_request(user_message), re.I)
        if len(numbers) > 1:
            return refused()
        now = local_now(timezone)
        with guard(conn), transaction(conn):
            row = resolve(reference)
            if row is None:
                return missing()
            notes = NotesRepo(conn)
            matches = notes.for_scope("task", row["task_key"], limit=None)
            if today_only:
                matches = [
                    n for n in matches
                    if parse_iso(n.created_at).astimezone(now.tzinfo).date() == now.date()
                ]
            # Only a number supplied by the user can disambiguate multiple notes.
            if numbers:
                matches = [n for n in matches if str(n.id) == numbers[0]]
            handle = row["handle"]
            if not matches:
                when = " created today" if today_only else ""
                message = f"I found no matching note{when} on {handle}. Nothing was deleted."
                return json.dumps({"error": "No matching note", "clarification": message})
            if len(matches) > 1:
                choices = "\n".join(f"- #{n.id} ({n.topic}) {n.content[:80]}" for n in matches[:5])
                return json.dumps({
                    "error": "Multiple matching notes",
                    "clarification": f"Which note on {handle} should I delete? "
                    f"Reply with Delete note #NUMBER from {handle}.\n{choices}",
                })
            target = matches[0]
            if note_id is not None and target.id != note_id:
                return refused()
            notes.remove(target)
        emit("tasks.changed")
        return json.dumps({"deleted": target.id, "task": handle, "topic": target.topic})

    @tool
    def note(
        action: Literal["get", "append", "replace", "delete"],
        note_id: int | None = None,
        scope: Literal["task", "project", "personal"] = "task",
        topic: str = "context",
        content: str = "",
        task_ref: str = "",
        project_ref: str = "",
    ) -> str:
        """get reads notes in one scope. append adds content. replace corrects a whole topic.
        delete needs only task_ref. It handles today's date and ambiguity automatically.
        Use task_ref for a task ID or omit for the focused task. For project scope use
        project_ref or the task's parent. Personal memory needs an explicit user request.
        Topics are context, decision, deadline, action_items, blocker, commitment, preference.
        Supply only new facts for append. For replace retain compatible existing facts.
        """
        if action != "get":
            requested = intent() if user_message.strip() else "none"
            if action == "delete":
                if scope != "task" or project_ref or content:
                    return refused()
                if requested not in {"task_delete", "task_delete_today"}:
                    return refused()
                return delete_task_note(task_ref, note_id, requested == "task_delete_today")
            if requested == "task_blocker" and scope == "task" and topic == "blocker":
                # A status update can add a fact, never erase previous blockers.
                action = "append"
            elif requested != f"{scope}_{action}":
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
                        {
                            "id": n.id, "created_at": n.created_at, "topic": n.topic,
                            "content": n.content, "source_ref": n.source_ref,
                        }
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
