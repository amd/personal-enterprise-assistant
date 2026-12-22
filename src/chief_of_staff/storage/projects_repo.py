# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The user's projects: what a task is part of.

Not to be confused with ``known_projects`` in ``briefing/collect.py``,
``dedupe/identity.py`` and ``dedupe/refs.py`` -- those are *Jira* project keys.

Two names are special, and both rules are enforced here rather than in the UI,
so no caller can get around them:

* **Administrative** is a real, seeded project (``is_default = 1``). It cannot be
  renamed, re-instructed or deleted -- :class:`ProjectProtected`, a 409.
* **Unfiled** is not a project at all. It is what a task with
  ``project_key = NULL`` is shown under. The name is reserved so the UI can never
  show two groups called Unfiled -- :class:`ProjectNameError`, a 422.

``project_key`` is a slug taken from the title at creation and never changed;
a rename changes ``name`` only.
"""

from __future__ import annotations

import hashlib
import re
import secrets
import sqlite3
from dataclasses import dataclass

from ..time_utils import isoformat, utc_now

ADMINISTRATIVE = "administrative"
UNFILED_NAME = "Unfiled"
MAX_NAME_LENGTH = 60
MAX_CODE_LENGTH = 12

_SLUG_RE = re.compile(r"[^a-z0-9]+")
_CODE_RE = re.compile(r"^[A-Z0-9]+$")


class ProjectError(Exception):
    """Base for every refusal this module makes."""


class ProjectNameError(ProjectError):
    """A name the rules refuse. The message is shown to the user inline."""


class ProjectCodeError(ProjectError):
    """A visible project code that is malformed or already in use."""


class ProjectProtected(ProjectError):
    """An attempt to change or delete Administrative."""


class ProjectOrderError(ProjectError):
    """A reorder that does not list every user project exactly once."""


class ProjectNotFound(ProjectError):
    """No project has this key."""


@dataclass(frozen=True, slots=True)
class Project:
    project_key: str
    name: str
    code: str
    handle: str
    instructions: str
    is_default: bool
    created_at: str
    updated_at: str
    position: int = 0

    @property
    def references(self) -> tuple[str, ...]:
        return self.handle, self.code, self.project_key, self.name

    def matches(self, reference: str) -> bool:
        return any(reference.casefold() == label.casefold() for label in self.references)

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> Project:
        return cls(
            project_key=row["project_key"],
            name=row["name"],
            code=row["code"] or row["handle"],
            handle=row["handle"],
            instructions=row["instructions"],
            is_default=bool(row["is_default"]),
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            position=int(row["position"]),
        )


def new_project_handle(conn: sqlite3.Connection) -> str:
    """Mix letters and digits, keeping task references (one letter + digits) distinct."""
    while True:
        handle = "".join(secrets.choice("ABCDEFGHJKLMNPQRSTUVWXYZ23456789") for _ in range(4))
        if not 1 <= sum(c.isdigit() for c in handle) <= 2:
            continue
        if project_id_available(conn, handle):
            return handle


def project_id_available(conn: sqlite3.Connection, value: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM projects WHERE handle = ?1 OR code = ?1 COLLATE NOCASE "
        "OR name = ?1 COLLATE NOCASE OR project_key = ?1 COLLATE NOCASE",
        (value,),
    ).fetchone() is None


def slugify(name: str) -> str:
    slug = _SLUG_RE.sub("-", name.strip().lower()).strip("-")
    return slug or "project"


def projects_digest(projects: list[Project]) -> str:
    """A fingerprint of every project's name, instructions and precedence.

    Half of a task's ``project_basis``: when the user creates, edits, deletes or
    reorders a project this moves, and every unlocked open task becomes due for
    re-assignment, because the set of answers it was judged against changed.
    ``projects`` must be in precedence order (``ProjectsRepo.list_all``); the
    order is part of what is hashed, because it decides overlaps.
    """
    parts = [f"{p.project_key}\x1f{p.name}\x1f{p.instructions}" for p in projects]
    return hashlib.sha256("\x1e".join(parts).encode()).hexdigest()[:16]


def project_basis(evidence_hash: str, digest: str) -> str:
    """What ``tasks.project_basis`` holds after the model assigns a task."""
    return hashlib.sha256(f"{evidence_hash}\x00{digest}".encode()).hexdigest()[:16]


class ProjectsRepo:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn

    # -- reads ------------------------------------------------------------

    def list_all(self) -> list[Project]:
        """Every project in precedence order: the user's, by position, then
        Administrative. When an item fits more than one, the earlier one wins."""
        rows = self._conn.execute(
            "SELECT * FROM projects ORDER BY is_default, position, lower(name), project_key"
        )
        return [Project.from_row(row) for row in rows]

    def get(self, project_key: str) -> Project | None:
        row = self._conn.execute(
            "SELECT * FROM projects WHERE project_key = ?", (project_key,)
        ).fetchone()
        return None if row is None else Project.from_row(row)

    def exists(self, project_key: str) -> bool:
        return self.get(project_key) is not None

    def keys(self) -> set[str]:
        rows = self._conn.execute("SELECT project_key FROM projects")
        return {row["project_key"] for row in rows}

    def digest(self) -> str:
        return projects_digest(self.list_all())

    def open_task_counts(self) -> tuple[dict[str, int], int]:
        """Open tasks per project, and the open tasks with no project (Unfiled).

        "Open" is what the task list shows: the same predicate as
        ``TasksRepo.open_tasks``.
        """
        per_project: dict[str, int] = {}
        unassigned = 0
        rows = self._conn.execute(
            """
            SELECT project_key, COUNT(*) AS n FROM board_tasks
             WHERE status IN ('open', 'likely_done') AND suppressed = 0
             GROUP BY project_key
            """
        )
        for row in rows:
            if row["project_key"] is None:
                unassigned = int(row["n"])
            else:
                per_project[row["project_key"]] = int(row["n"])
        return per_project, unassigned

    def task_count(self, project_key: str) -> int:
        """Every task carrying this project, whatever its status."""
        row = self._conn.execute(
            "SELECT COUNT(*) AS n FROM tasks WHERE project_key = ?", (project_key,)
        ).fetchone()
        return int(row["n"])

    # -- writes -----------------------------------------------------------

    def create(self, name: str, instructions: str = "", code: str | None = None) -> Project:
        clean = self._validate_name(name)
        key = self._unique_key(slugify(clean))
        handle = new_project_handle(self._conn)
        project_code = handle if code is None else self._validate_code(code)
        now = isoformat(utc_now())
        # A new project goes to the bottom of the user's list: it never takes
        # precedence over one the user has already ranked.
        self._conn.execute(
            """
            INSERT INTO projects (project_key, name, code, handle, instructions, is_default,
                                  created_at, updated_at, position)
            VALUES (?, ?, ?, ?, ?, 0, ?, ?,
                    (SELECT COALESCE(MAX(position), 0) + 1 FROM projects WHERE is_default = 0))
            """,
            (key, clean, project_code, handle, instructions.strip(), now, now),
        )
        self._conn.execute(
            "INSERT INTO project_key_registry (project_key) VALUES (?)", (key,)
        )
        project = self.get(key)
        assert project is not None
        return project

    def update(
        self,
        project_key: str,
        name: str,
        instructions: str = "",
        code: str | None = None,
    ) -> Project:
        existing = self.get(project_key)
        if existing is None:
            raise ProjectNotFound(f"No project {project_key!r}.")
        if existing.is_default and (
            name.strip().casefold() != existing.name.casefold()
            or instructions.strip() != existing.instructions
        ):
            raise ProjectProtected(
                f"{existing.name} is built in and cannot be renamed or re-instructed."
            )
        clean = self._validate_name(name, exclude=existing.project_key)
        project_code = (
            existing.code if code is None else self._validate_code(code, exclude=project_key)
        )
        self._conn.execute(
            "UPDATE projects SET name = ?, code = ?, instructions = ?, updated_at = ? "
            "WHERE project_key = ?",
            (clean, project_code, instructions.strip(), isoformat(utc_now()), project_key),
        )
        project = self.get(project_key)
        assert project is not None
        return project

    def delete(self, project_key: str) -> int:
        """Delete a project; its tasks go back to no project, unlocked.

        ``project_basis`` is cleared too, so the next sync re-assigns them.
        Nothing else on the row changes -- status and completion are
        the user's and stay. Returns the number of tasks affected.
        """
        self._require_mutable(project_key)
        cursor = self._conn.execute(
            """
            UPDATE tasks SET project_key = NULL, project_locked = 0, project_basis = ''
             WHERE project_key = ?
            """,
            (project_key,),
        )
        affected = cursor.rowcount
        self._conn.execute("DELETE FROM projects WHERE project_key = ?", (project_key,))
        return affected

    def reorder(self, project_keys: list[str]) -> list[Project]:
        """Set the user's projects' precedence, highest first.

        ``project_keys`` must name every user project exactly once. Administrative
        is not in it: it always ranks after them. Raises ``ProjectOrderError``
        otherwise, so a stale list from a second window cannot silently drop a
        project to the bottom.
        """
        expected = {p.project_key for p in self.list_all() if not p.is_default}
        given = list(project_keys)
        if ADMINISTRATIVE in given:
            raise ProjectOrderError("Administrative always comes last and cannot be reordered.")
        if len(given) != len(set(given)) or set(given) != expected:
            raise ProjectOrderError(
                "The order must list every one of your projects exactly once. "
                "Reload the list and try again."
            )
        now = isoformat(utc_now())
        for position, key in enumerate(given, start=1):
            self._conn.execute(
                "UPDATE projects SET position = ?, updated_at = ? WHERE project_key = ?",
                (position, now, key),
            )
        return self.list_all()

    # -- rules ------------------------------------------------------------

    def _require_mutable(self, project_key: str) -> Project:
        project = self.get(project_key)
        if project is None:
            raise ProjectNotFound(f"No project {project_key!r}.")
        if project.is_default:
            raise ProjectProtected(
                f"{project.name} is built in and cannot be renamed, re-instructed or deleted."
            )
        return project

    def _validate_name(self, name: str, *, exclude: str | None = None) -> str:
        clean = name.strip()
        if not clean:
            raise ProjectNameError("A project needs a title.")
        if len(clean) > MAX_NAME_LENGTH:
            raise ProjectNameError(
                f"A project title can be at most {MAX_NAME_LENGTH} characters."
            )
        if clean.casefold() == UNFILED_NAME.casefold():
            raise ProjectNameError(
                '"Unfiled" is reserved for tasks that belong to no project.'
            )
        for project in self.list_all():
            if project.project_key == exclude:
                continue
            if project.name.strip().casefold() == clean.casefold():
                raise ProjectNameError(f'A project called "{project.name}" already exists.')
        return clean

    def _unique_key(self, base: str) -> str:
        rows = self._conn.execute("SELECT project_key FROM project_key_registry")
        taken = {str(row["project_key"]) for row in rows}
        if base not in taken:
            return base
        n = 2
        while f"{base}-{n}" in taken:
            n += 1
        return f"{base}-{n}"

    def _validate_code(self, code: str, *, exclude: str | None = None) -> str:
        clean = code.strip().upper()
        if clean == UNFILED_NAME.upper():
            raise ProjectCodeError("Unfiled is reserved for tasks without a project.")
        if not clean or len(clean) > MAX_CODE_LENGTH or _CODE_RE.fullmatch(clean) is None:
            raise ProjectCodeError(
                f"A project code must use 1 to {MAX_CODE_LENGTH} letters or digits."
            )
        row = self._conn.execute(
            "SELECT project_key FROM projects WHERE lower(code) = lower(?1) OR handle = ?1",
            (clean,),
        ).fetchone()
        if row is not None and row["project_key"] != exclude:
            raise ProjectCodeError(f'A project code "{clean}" is already in use.')
        return clean
