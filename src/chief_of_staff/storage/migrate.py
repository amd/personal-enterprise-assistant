# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Forward-only numbered migrations.

Files are ``migrations/NNN_name.sql``, applied in numeric order, each in its own
transaction, recorded in ``schema_migrations``. No down-migrations: for a local
desktop database, restoring from a backup is a better answer than a reverse
script nobody tested.
"""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from ..time_utils import isoformat, utc_now
from .db import guard, transaction

MIGRATIONS_DIR = Path(__file__).parent / "migrations"
_NAME_RE = re.compile(r"^(\d+)_(.+)\.sql$")


@dataclass(frozen=True, slots=True)
class Migration:
    version: int
    name: str
    path: Path

    @property
    def sql(self) -> str:
        return self.path.read_text(encoding="utf-8")


def discover(directory: Path = MIGRATIONS_DIR) -> list[Migration]:
    found: list[Migration] = []
    for path in sorted(directory.glob("*.sql")):
        match = _NAME_RE.match(path.name)
        if not match:
            continue
        found.append(Migration(int(match.group(1)), match.group(2), path))
    found.sort(key=lambda m: m.version)

    versions = [m.version for m in found]
    if len(versions) != len(set(versions)):
        raise RuntimeError(f"Duplicate migration version in {directory}")
    return found


def _word_at(sql: str, i: int, word: str) -> bool:
    """Whether ``word`` begins at ``i`` on both word boundaries, case-insensitively.

    Boundary-checked so ``ENDS_AT`` is not mistaken for ``END``.
    """
    end = i + len(word)
    if sql[i:end].upper() != word:
        return False
    before = sql[i - 1] if i else " "
    after = sql[end] if end < len(sql) else " "
    return not _is_word_char(before) and not _is_word_char(after)


def _is_word_char(ch: str) -> bool:
    return ch.isalnum() or ch == "_"


def _is_trigger(current: list[str]) -> bool:
    return "CREATE TRIGGER" in "".join(current).upper()


def split_statements(sql: str) -> list[str]:
    """Split a script into statements on top-level semicolons.

    ``sqlite3.executescript`` cannot be used here: it issues an implicit COMMIT
    before running, which silently discards the surrounding transaction and
    leaves the migration non-atomic. Splitting and executing statement by
    statement keeps each migration inside one real transaction.

    Handles line comments, single-quoted literals, and ``BEGIN ... END``
    trigger bodies. The last of those is why this is not a ``str.split(";")``:
    a trigger body is full of semicolons that do not end the statement, so
    splitting naively hands SQLite the fragment ``CREATE TRIGGER x ... BEGIN
    INSERT INTO y VALUES (1)`` and it fails with an incomplete-input error that
    names neither the trigger nor the migration.
    """
    statements: list[str] = []
    current: list[str] = []
    in_string = False
    # Inside a trigger body, semicolons separate the body's own statements.
    in_body = False
    i = 0

    while i < len(sql):
        ch = sql[i]

        if in_string:
            current.append(ch)
            if ch == "'":
                # '' is an escaped quote, not a terminator
                if i + 1 < len(sql) and sql[i + 1] == "'":
                    current.append(sql[i + 1])
                    i += 2
                    continue
                in_string = False
            i += 1
            continue

        if ch == "'":
            in_string = True
            current.append(ch)
            i += 1
            continue

        if ch == "-" and sql.startswith("--", i):
            end = sql.find("\n", i)
            i = len(sql) if end == -1 else end
            continue

        # `BEGIN` only opens a body when this statement is a trigger. Guarding
        # on that keeps the word harmless anywhere else it might legitimately
        # appear, rather than swallowing the rest of the file.
        if not in_body and _word_at(sql, i, "BEGIN") and _is_trigger(current):
            in_body = True
            current.append("BEGIN")
            i += len("BEGIN")
            continue

        if in_body and _word_at(sql, i, "END"):
            in_body = False
            current.append("END")
            i += len("END")
            continue

        if ch == ";" and not in_body:
            statement = "".join(current).strip()
            if statement:
                statements.append(statement)
            current = []
            i += 1
            continue

        current.append(ch)
        i += 1

    trailing = "".join(current).strip()
    if trailing:
        statements.append(trailing)
    return statements


def _ensure_table(conn: sqlite3.Connection) -> None:
    conn.execute(
        """CREATE TABLE IF NOT EXISTS schema_migrations (
             version    INTEGER PRIMARY KEY,
             name       TEXT NOT NULL,
             applied_at TEXT NOT NULL
           )"""
    )


def applied_versions(conn: sqlite3.Connection) -> set[int]:
    _ensure_table(conn)
    return {row["version"] for row in conn.execute("SELECT version FROM schema_migrations")}


def pending(conn: sqlite3.Connection, directory: Path = MIGRATIONS_DIR) -> list[Migration]:
    done = applied_versions(conn)
    return [m for m in discover(directory) if m.version not in done]


def migrate(conn: sqlite3.Connection, directory: Path = MIGRATIONS_DIR) -> list[Migration]:
    """Apply every pending migration. Returns those applied."""
    _ensure_table(conn)
    done: list[Migration] = []
    for migration in pending(conn, directory):
        with transaction(conn):
            for statement in split_statements(migration.sql):
                conn.execute(statement)
            if migration.name == "project_handles":
                _fill_project_handles(conn)
            if migration.name == "random_task_handles":
                from .tasks_repo import TasksRepo

                TasksRepo(conn).backfill_random_handles()
            conn.execute(
                "INSERT INTO schema_migrations (version, name, applied_at) VALUES (?,?,?)",
                (migration.version, migration.name, isoformat(utc_now())),
            )
        done.append(migration)
    if 30 in applied_versions(conn):
        repair_missing_handles(conn)
    return done


def _fill_project_handles(conn: sqlite3.Connection) -> None:
    from .projects_repo import new_project_handle

    for row in conn.execute("SELECT project_key FROM projects WHERE handle IS NULL").fetchall():
        conn.execute(
            "UPDATE projects SET handle = ? WHERE project_key = ?",
            (new_project_handle(conn), row["project_key"]),
        )


def repair_missing_handles(conn: sqlite3.Connection) -> None:
    """Older clients can still insert rows without IDs after migration 030."""
    from .tasks_repo import TasksRepo

    with guard(conn):
        # Match the two handle indexes and avoid taking a write lock on healthy stores.
        if not conn.execute(
            "SELECT 1 FROM tasks WHERE lower(handle) IS NULL "
            "UNION ALL SELECT 1 FROM projects WHERE handle IS NULL LIMIT 1"
        ).fetchone():
            return
        with transaction(conn):
            TasksRepo(conn).backfill_random_handles()
            _fill_project_handles(conn)
