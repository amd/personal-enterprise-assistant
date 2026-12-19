# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Back up what the user wrote, so an update can never lose it.

Most of ``cos-v2.db`` is rebuilt by the next sync -- mail, chats, tasks, rankings.
What the user typed cannot be: their **projects** (title, instructions, priority
order) and the **tasks they moved by hand** (``project_locked = 1``). This
module writes those to a small JSON file, and puts them back.

Two callers, one format:

* ``install.ps1`` runs ``cos backup create`` on every update, after installing
  the new version and *before* ``cos db migrate`` touches the database. Files go
  to ``<data dir>/backup/backup-<UTC timestamp>-to-v<version>.json``, where the
  version is the one being installed.
* ``scripts/projects_snapshot.py``, the developer's tool for testing a
  recreated database, writes the same format to a temporary directory.

**Reading is schema-tolerant on purpose.** The backup runs against whatever
database the *previous* version left -- possibly before projects existed
(migration 013), or before they had an order (014). A missing table or column
means nothing to back up from it, never an error that blocks the update.

New sections are added beside ``projects`` and ``moves``; ``FORMAT`` changes
only when an existing section changes shape.

Restoring is additive and keeps keys. A project already present under the same
key is updated to the backup's title, instructions and position; projects not
in the backup are left alone. A backup project whose title now belongs to a
different project is skipped and reported, since titles must be unique.
Administrative is recorded for reference but never restored: every migrated
database seeds it, and its instructions are fixed. Manual moves are matched by
``task_key`` -- derived from the source thread and the task's intent, not its
wording -- so a task rebuilt by a resync gets the same key; right after a fresh
database there are no tasks yet, so restore, sync, and restore again. Restore
is safe to repeat.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .. import __version__
from ..time_utils import isoformat, utc_now
from .migrate import applied_versions
from .projects_repo import ADMINISTRATIVE, new_project_handle, project_id_available
from .tasks_repo import TasksRepo

FORMAT = 1
BACKUP_DIR_NAME = "backup"
FILE_PREFIX = "backup-"


@dataclass
class RestoreReport:
    created: list[str] = field(default_factory=list)
    updated: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    moves_restored: int = 0
    moves_unchanged: int = 0
    moves_missing_task: int = 0
    moves_missing_project: int = 0


def backup_dir(data_dir: Path) -> Path:
    return data_dir / BACKUP_DIR_NAME


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {str(row[1]) for row in conn.execute(f"PRAGMA table_info({table})")}


def take_snapshot(
    conn: sqlite3.Connection,
    *,
    db_path: Path | None = None,
    from_version: str = "",
    reason: str = "",
) -> dict[str, Any]:
    """Everything user-authored in ``conn``, as a JSON-ready dict. Reads only."""
    project_cols = _columns(conn, "projects")
    projects: list[dict[str, Any]] = []
    if project_cols:
        code = "code" if "code" in project_cols else "NULL AS code"
        handle = "handle" if "handle" in project_cols else "NULL AS handle"
        position = "position" if "position" in project_cols else "0 AS position"
        projects = [
            dict(row)
            for row in conn.execute(
                f"""
                SELECT project_key, name, instructions, is_default, {position}, {handle}, {code},
                       created_at, updated_at
                  FROM projects ORDER BY is_default, position, lower(name)
                """  # noqa: S608 -- the only interpolation is a fixed column choice
            )
        ]
    moves: list[dict[str, Any]] = []
    if "project_locked" in _columns(conn, "tasks"):
        moves = [
            dict(row)
            for row in conn.execute(
                """
                SELECT task_key, project_key, title FROM tasks
                 WHERE project_locked = 1 AND project_key IS NOT NULL
                 ORDER BY task_key
                """
            )
        ]
    return {
        "format": FORMAT,
        "taken_at": isoformat(utc_now()),
        "app_version": __version__,
        "from_version": from_version,
        "reason": reason,
        "db": str(db_path) if db_path else "",
        "schema_version": max(applied_versions(conn), default=0),
        "projects": projects,
        "moves": moves,
    }


def user_project_count(snapshot: dict[str, Any]) -> int:
    return sum(1 for p in snapshot.get("projects", []) if not p.get("is_default"))


def is_empty(snapshot: dict[str, Any]) -> bool:
    """Nothing the user wrote: no projects of their own and no manual moves."""
    return user_project_count(snapshot) == 0 and not snapshot.get("moves")


def write_snapshot(snapshot: dict[str, Any], directory: Path) -> Path:
    """Write to ``directory`` as ``backup-<UTC timestamp>-to-v<version>.json``.

    The timestamp leads so a plain name sort is a time sort; the version names
    the release being installed, which is the one this backup protects against.
    """
    directory.mkdir(parents=True, exist_ok=True)
    stamp = utc_now().strftime("%Y%m%dT%H%M%SZ")
    version = str(snapshot.get("app_version") or __version__)
    out = directory / f"{FILE_PREFIX}{stamp}-to-v{version}.json"
    n = 1
    while out.exists():
        n += 1
        out = directory / f"{FILE_PREFIX}{stamp}-{n}-to-v{version}.json"
    write_snapshot_to(snapshot, out)
    return out


def write_snapshot_to(snapshot: dict[str, Any], out: Path) -> Path:
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(snapshot, indent=2, ensure_ascii=False), encoding="utf-8")
    return out


def list_backups(directory: Path) -> list[Path]:
    """Oldest first."""
    if not directory.is_dir():
        return []
    return sorted(directory.glob(f"{FILE_PREFIX}*.json"))


def read_snapshot(path: Path) -> dict[str, Any]:
    data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return data


def restore_snapshot(
    conn: sqlite3.Connection, snapshot: dict[str, Any], *, dry_run: bool = False
) -> RestoreReport:
    """Put projects and manual moves back. ``conn`` must be fully migrated."""
    if snapshot.get("format") != FORMAT:
        raise ValueError(f"Unsupported backup format {snapshot.get('format')!r}.")
    report = RestoreReport()
    conn.execute("BEGIN IMMEDIATE")
    try:
        _restore_projects(conn, snapshot.get("projects", []), report)
        _restore_moves(conn, snapshot.get("moves", []), report)
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    conn.execute("ROLLBACK" if dry_run else "COMMIT")
    return report


def _restore_projects(
    conn: sqlite3.Connection, projects: list[dict[str, Any]], report: RestoreReport
) -> None:
    now = isoformat(utc_now())
    for p in projects:
        key, name = p["project_key"], p["name"]
        if p.get("is_default") or key == ADMINISTRATIVE:
            continue
        clash = conn.execute(
            "SELECT project_key FROM projects WHERE lower(name) = lower(?) AND project_key != ?",
            (name, key),
        ).fetchone()
        if clash is not None:
            report.skipped.append(f"{name} (title already used by {clash['project_key']!r})")
            continue
        exists = conn.execute("SELECT 1 FROM projects WHERE project_key = ?", (key,)).fetchone()
        if exists:
            conn.execute(
                """
                UPDATE projects SET name = ?, instructions = ?, position = ?, updated_at = ?
                 WHERE project_key = ?
                """,
                (name, p.get("instructions", ""), int(p.get("position", 0)), now, key),
            )
            report.updated.append(name)
        else:
            handle = p.get("handle")
            if not handle or not project_id_available(conn, handle):
                handle = new_project_handle(conn)
            code = p.get("code")
            if not code or not project_id_available(conn, code):
                code = handle
            conn.execute(
                """
                INSERT INTO projects (project_key, name, instructions, is_default, position,
                                      created_at, updated_at, handle, code)
                VALUES (?, ?, ?, 0, ?, ?, ?, ?, ?)
                """,
                (
                    key,
                    name,
                    p.get("instructions", ""),
                    int(p.get("position", 0)),
                    p.get("created_at") or now,
                    now,
                    handle,
                    code,
                ),
            )
            conn.execute("INSERT OR IGNORE INTO project_key_registry VALUES (?)", (key,))
            report.created.append(name)


def _restore_moves(
    conn: sqlite3.Connection, moves: list[dict[str, Any]], report: RestoreReport
) -> None:
    tasks = TasksRepo(conn)
    for move in moves:
        task_key, project_key = move["task_key"], move["project_key"]
        row = tasks.get(task_key)
        if row is None:
            report.moves_missing_task += 1
            continue
        if (
            conn.execute(
                "SELECT 1 FROM projects WHERE project_key = ?", (project_key,)
            ).fetchone()
            is None
        ):
            report.moves_missing_project += 1
            continue
        if row["project_key"] == project_key and row["project_locked"]:
            report.moves_unchanged += 1
            continue
        tasks.edit(task_key, "project_key", project_key, actor="system")
        report.moves_restored += 1
