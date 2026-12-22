# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The task store, and the guarantee that resync never undoes your work.

Three properties, each structural rather than careful:

**No duplicates.** ``task_key`` is ``sha256(cluster_key | intent)`` -- a stable
cluster and a closed-vocabulary intent, never a word the model chose. Running
the pipeline ten times over drifting inputs cannot produce an eleventh task,
because there is no free text anywhere in the key.

**Your edits survive.** The resync statement does not *name* the user-owned
columns. Not "is careful not to overwrite them" -- it cannot reference them,
so no code path in the briefing can clear a checkbox. Fields you have edited
are additionally protected by a ``*_locked`` flag, which is read in a CASE to
decide whether the agent's new value applies at all.

**Dismissed never resurrects.** It follows from the first two: ``status`` is
user-owned, so a dismissed task that reappears in tomorrow's extraction is the
same row, still dismissed. There is no separate tombstone to get wrong.

The split is worth stating plainly, because every method here honours it:

* agent-owned always -- ``rank_rationale``, ``agent_priority``, ``evidence_hash``
* agent-owned unless locked -- ``title``, ``detail``, ``priority``, ``due_at``
* association-owned unless locked -- ``project_key`` (with ``project_basis``),
  written only by ``assign_project``, never by the resync statement
* user-owned always -- ``status``, ``completed_at``,
  ``suppressed``, every ``*_locked``, ``user_touched_at``
"""

from __future__ import annotations

import hashlib
import json
import secrets
import sqlite3
import string
from collections.abc import Iterable
from dataclasses import dataclass

from ..briefing.extract import Candidate, Intent
from ..briefing.ownership import (
    MESSAGES,
    acknowledgement,
    dependency_penalty,
    excludes_work,
)
from ..connectors.base import Item
from ..connectors.text import contribution
from ..time_utils import isoformat, utc_now
from .projects_repo import project_basis

# Columns no resync statement may assign to. The tripwire in test_tasks_repo
# parses RESYNC_SQL and fails if any of these appears as an assignment target.
USER_OWNED = frozenset(
    {
        "status",
        "completed_at",
        "suppressed",
        "title_locked",
        "detail_locked",
        "priority_locked",
        "due_locked",
        "project_locked",
        "user_touched_at",
    }
)

# Fields the user can edit, and the lock each edit sets.
LOCKS = {
    "title": "title_locked",
    "detail": "detail_locked",
    "priority": "priority_locked",
    "due_at": "due_locked",
    "project_key": "project_locked",
}

# Never assigned by RESYNC_SQL either: only the association stage writes the
# project, through ``assign_project``, which checks the lock itself.
ASSOCIATION_OWNED = frozenset({"project_key", "project_basis"})

OPEN = "open"
DONE = "done"
DISMISSED = "dismissed"
LIKELY_DONE = "likely_done"

_HANDLE_LETTERS = string.ascii_uppercase
_SHORT_HANDLE_ATTEMPTS = 32

# A locked field keeps the user's value; an unlocked one takes the agent's.
# The lock columns are *read* here and never assigned -- that distinction is
# what lets the tripwire be a simple check on the SET clause.
RESYNC_SQL = """
UPDATE tasks SET
    title             = CASE WHEN title_locked    = 1 THEN title    ELSE ? END,
    detail            = CASE WHEN detail_locked   = 1 THEN detail   ELSE ? END,
    priority          = CASE WHEN priority_locked = 1 THEN priority ELSE ? END,
    rank_rationale    = ?,
    agent_priority    = ?,
    evidence_hash     = ?,
    last_agent_run    = ?,
    last_refreshed_at = ?,
    last_evidence_at  = ?,
    source_deleted    = 0,
    revision          = revision + 1
WHERE task_key = ?
"""


def task_key(cluster_key: str, intent: Intent | str) -> str:
    """Identity: a cluster and an intent from a closed vocabulary.

    Deliberately not a hash of the title. A model asked twice phrases the same
    task two ways, and a key derived from phrasing would make every rerun a new
    task. Nothing the model writes reaches this function.
    """
    value = intent.value if isinstance(intent, Intent) else str(intent)
    digest = hashlib.sha256(f"{cluster_key}\x00{value}".encode())
    return digest.hexdigest()[:32]


def evidence_hash(item_keys: Iterable[str]) -> str:
    """A fingerprint of the items backing a task, order-independent."""
    joined = "\x00".join(sorted(set(item_keys)))
    return hashlib.sha256(joined.encode()).hexdigest()[:16]


@dataclass(frozen=True, slots=True)
class TaskWrite:
    created: int = 0
    refreshed: int = 0
    evidence_added: int = 0

    @property
    def total(self) -> int:
        return self.created + self.refreshed


class TasksRepo:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn

    @property
    def conn(self) -> sqlite3.Connection:
        return self._conn

    # -- reads ------------------------------------------------------------

    def get(self, key: str) -> sqlite3.Row | None:
        row: sqlite3.Row | None = self._conn.execute(
            "SELECT * FROM tasks WHERE task_key = ?", (key,)
        ).fetchone()
        return row

    def get_by_handle(self, handle: str) -> sqlite3.Row | None:
        """Look up a short human-facing handle case-insensitively."""
        row: sqlite3.Row | None = self._conn.execute(
            "SELECT * FROM tasks WHERE lower(handle) = lower(?1) OR task_key IN "
            "(SELECT task_key FROM task_handle_registry WHERE handle = ?1 AND is_alias = 1)",
            (handle.strip(),),
        ).fetchone()
        return row

    def get_by_reference(self, reference: str) -> sqlite3.Row | None:
        """Resolve an internal task key or a published handle."""
        return self.get(reference) or self.get_by_handle(reference)

    def count(self, *, status: str | None = None) -> int:
        if status is None:
            return int(self._conn.execute("SELECT COUNT(*) n FROM tasks").fetchone()["n"])
        return int(
            self._conn.execute(
                "SELECT COUNT(*) n FROM tasks WHERE status = ?", (status,)
            ).fetchone()["n"]
        )

    def open_tasks(self, limit: int | None = 50) -> list[sqlite3.Row]:
        """What the briefing shows: not done, not dismissed, not suppressed.

        ``limit=None`` is unbounded, not "a very large number" -- the ranking
        pass needs every open task rescored every run, because the ordering
        here is by *last* run's ``priority``. A task whose signals improved
        this run but whose stored priority still put it outside a numeric cap
        would never be selected to be rescored, and so could never climb back
        in: a trap that gets stricter the longer it is left unbounded, not
        looser (confirmed live -- a task with `awaiting_me` newly true stayed
        stuck at a stale priority of 50, ranked 182nd of 228, because the
        scoring pass itself only ever looked at the top 100 by the value it
        was trying to correct).
        """
        query = """
            SELECT * FROM board_tasks
             WHERE status IN ('open', 'likely_done')
               AND suppressed = 0
             ORDER BY (rank_penalty > 0), priority DESC, last_evidence_at DESC
        """
        if limit is None:
            return list(self._conn.execute(query))
        return list(self._conn.execute(query + " LIMIT ?", (limit,)))

    def evidence_for(self, key: str) -> list[sqlite3.Row]:
        """The items behind a task, not just the keys that point at them.

        Joined rather than returned raw: ``task_evidence`` holds only
        ``item_key``/``role``/``excerpt``, and ``excerpt`` is never written by
        the pipeline, so the bare table says nothing a reader can use. The
        caller wants the source, the title and the URL -- which live on
        ``items`` -- so the join happens once here instead of at every call
        site. Same shape the agent's read tool already uses.
        """
        return list(
            self._conn.execute(
                """
                SELECT i.item_key, i.source, i.title, i.author, i.url,
                       i.occurs_at, i.created_at, i.body, e.role, e.excerpt,
                       COALESCE(json_extract(i.raw_json, '$.cos_namespace'), '') AS namespace
                  FROM task_evidence e
                  JOIN items i ON i.item_key = e.item_key
                 WHERE e.task_key = ?
                 ORDER BY e.role DESC, i.last_seen_at DESC
                """,
                (key,),
            )
        )

    def history_for(self, key: str) -> list[sqlite3.Row]:
        return list(
            self._conn.execute(
                "SELECT * FROM task_history WHERE task_key = ? ORDER BY id", (key,)
            )
        )

    # -- resync -----------------------------------------------------------

    def upsert_many(self, candidates: Iterable[Candidate], *, run_id: str) -> TaskWrite:
        """Apply an extraction pass. Never touches a user-owned column."""
        now = isoformat(utc_now())
        created = refreshed = evidence_added = 0

        for candidate in candidates:
            key = task_key(candidate.cluster_key, candidate.intent)
            fingerprint = evidence_hash(candidate.item_keys)
            existing = self.get(key)

            if existing is None:
                self._insert(key, candidate, fingerprint, run_id, now)
                created += 1
            else:
                self._refresh(key, candidate, fingerprint, run_id, now, existing)
                refreshed += 1

            evidence_added += self._link_evidence(key, candidate.item_keys, run_id)

        return TaskWrite(
            created=created, refreshed=refreshed, evidence_added=evidence_added
        )

    def create_manual(
        self, title: str, project_key: str | None, *, detail: str = "",
        priority: int | None = None, due_at: str = "",
    ) -> tuple[sqlite3.Row, bool]:
        """Called inside the chat write transaction. A retry must not change an open match."""
        existing = self._conn.execute(
            "SELECT * FROM board_tasks WHERE status IN ('open','likely_done') "
            "AND suppressed=0 AND project_key IS ? AND title = ? COLLATE NOCASE LIMIT 1",
            (project_key, title),
        ).fetchone()
        if existing is not None:
            return existing, False

        cluster = f"manual:{secrets.token_hex(16)}"
        key = task_key(cluster, Intent.DO)
        self._insert(
            key, Candidate(cluster, Intent.DO, title), evidence_hash(()),
            cluster, isoformat(utc_now()), actor="user",
        )
        self.edit(key, "project_key", project_key)
        if detail:
            self.edit(key, "detail", detail)
        if priority is not None:
            self.edit(key, "priority", priority)
        if due_at:
            self.edit(key, "due_at", due_at)
        row = self.get(key)
        assert row is not None
        return row, True

    def _insert(
        self, key: str, candidate: Candidate, fingerprint: str, run_id: str, now: str,
        *, actor: str = "agent",
    ) -> None:
        handle = self._allocate_handle(key)
        self._conn.execute(
            """
            INSERT INTO tasks (
                task_key, handle, cluster_key, intent, title, detail, rank_rationale,
                evidence_hash, created_run, created_at, last_agent_run,
                last_refreshed_at, last_evidence_at, title_locked
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                key,
                handle,
                candidate.cluster_key,
                candidate.intent.value,
                candidate.title,
                candidate.why,
                candidate.why,
                fingerprint,
                run_id,
                now,
                run_id,
                now,
                now,
                actor == "user",
            ),
        )
        self._record(key, "created", None, candidate.title, actor=actor, run_id=run_id)

    def backfill_random_handles(self) -> None:
        """Replace sequential IDs and fill gaps left by older writers."""
        rows = self._conn.execute(
            "SELECT task_key FROM tasks WHERE lower(handle) IS NULL OR handle IN "
            "(SELECT handle FROM task_handle_registry WHERE is_alias = 1) ORDER BY rowid"
        ).fetchall()
        for row in rows:
            key = row["task_key"]
            self._conn.execute(
                "UPDATE tasks SET handle = ? WHERE task_key = ?", (self._allocate_handle(key), key)
            )

    def _allocate_handle(self, key: str) -> str:
        """Reserve a permanent opaque handle and retry database collisions."""
        existing = self._conn.execute(
            "SELECT handle FROM task_handle_registry WHERE task_key = ? AND is_alias = 0", (key,)
        ).fetchone()
        if existing is not None:
            return str(existing["handle"])
        for attempt in range(128):
            handle = self._handle_candidate(attempt)
            try:
                self._conn.execute(
                    "INSERT INTO task_handle_registry (handle, task_key) VALUES (?, ?)",
                    (handle, key),
                )
            except sqlite3.IntegrityError:
                existing = self._conn.execute(
                    "SELECT handle FROM task_handle_registry WHERE task_key = ? AND is_alias = 0",
                    (key,),
                ).fetchone()
                if existing is not None:
                    return str(existing["handle"])
                continue
            return handle
        raise RuntimeError("Could not allocate a unique task handle.")

    @staticmethod
    def _handle_candidate(attempt: int) -> str:
        if attempt < _SHORT_HANDLE_ATTEMPTS:
            return f"{secrets.choice(_HANDLE_LETTERS)}{secrets.randbelow(1000):03d}"
        digits = 4 + ((attempt - _SHORT_HANDLE_ATTEMPTS) // 32)
        return f"{secrets.choice(_HANDLE_LETTERS)}{secrets.randbelow(10**digits):0{digits}d}"

    def _refresh(
        self,
        key: str,
        candidate: Candidate,
        fingerprint: str,
        run_id: str,
        now: str,
        existing: sqlite3.Row,
    ) -> None:
        self._conn.execute(
            RESYNC_SQL,
            (
                candidate.title,
                candidate.why,
                int(existing["agent_priority"]),
                candidate.why,
                int(existing["agent_priority"]),
                fingerprint,
                run_id,
                now,
                now,
                key,
            ),
        )
        # History records what actually changed, which means reading the lock
        # rather than assuming the new value landed.
        if not existing["title_locked"] and existing["title"] != candidate.title:
            self._record(
                key, "title", existing["title"], candidate.title, actor="agent", run_id=run_id
            )

    def _link_evidence(self, key: str, item_keys: Iterable[str], run_id: str) -> int:
        added = 0
        for item_key in item_keys:
            cursor = self._conn.execute(
                """
                INSERT INTO task_evidence (task_key, item_key, first_run, last_run)
                VALUES (?, ?, ?, ?)
                ON CONFLICT (task_key, item_key) DO UPDATE SET last_run = excluded.last_run
                """,
                (key, item_key, run_id, run_id),
            )
            # rowcount is 1 for both insert and update here, so compare runs.
            if cursor.rowcount and self._is_new_evidence(key, item_key, run_id):
                added += 1
        return added

    def _is_new_evidence(self, key: str, item_key: str, run_id: str) -> bool:
        row = self._conn.execute(
            "SELECT first_run FROM task_evidence WHERE task_key = ? AND item_key = ?",
            (key, item_key),
        ).fetchone()
        return bool(row) and row["first_run"] == run_id

    def link_thread_updates(self, grouped: dict[str, list[Item]], run_id: str) -> None:
        """A reply can retire an ask even when it produces no candidate."""
        for row in self._conn.execute(
            """SELECT DISTINCT t.task_key, t.cluster_key, i.source, i.thread_key
                 FROM tasks t JOIN task_evidence e USING(task_key) JOIN items i USING(item_key)
                WHERE t.status IN ('open','likely_done') AND t.suppressed=0
                  AND i.thread_key IS NOT NULL"""
        ).fetchall():
            keys = (
                item.item_key for item in grouped.get(row["cluster_key"], [])
                if item.source in MESSAGES and item.source == row["source"]
                and item.thread_key == row["thread_key"]
            )
            self._conn.executemany(
                """INSERT INTO task_evidence (task_key, item_key, first_run, last_run)
                   VALUES (?, ?, ?, ?) ON CONFLICT(task_key,item_key) DO NOTHING""",
                ((row["task_key"], k, run_id, run_id) for k in keys),
            )

    def apply_ranking(
        self, ranked: Iterable[tuple[str, int, str, int, int]], *, run_id: str
    ) -> int:
        """Write agent priorities and rationales.

        ``agent_priority`` is always the agent's, so it records what the
        pipeline thought regardless of locks. ``priority`` is what the user
        sees, and a user who has set it keeps it -- same CASE guard as the
        resync statement, for the same reason.
        """
        applied = 0
        for key, priority, rationale, baseline, penalty in ranked:
            cursor = self._conn.execute(
                """
                UPDATE tasks SET
                    rank_baseline = ?, rank_penalty = ?, agent_excluded = 0,
                    agent_priority = ?,
                    rank_rationale = ?,
                    priority = CASE WHEN priority_locked = 1 THEN priority ELSE ? END,
                    last_agent_run = ?
                WHERE task_key = ?
                """,
                (baseline, penalty, priority, rationale, priority, run_id, key),
            )
            applied += cursor.rowcount
        return applied

    def ranking_inputs(self) -> Iterable[tuple[sqlite3.Row, dict[str, object], int]]:
        """Reconsider even previously filtered suggestions, using source time."""
        rows = self._conn.execute(
            "SELECT * FROM tasks WHERE status IN ('open','likely_done') AND suppressed=0 "
            "ORDER BY priority DESC, last_evidence_at DESC"
        ).fetchall()
        for task in rows:
            signals, excluded, penalty = self.rank_facts(task)
            if excluded and not task["user_touched_at"]:
                self._conn.execute(
                    "UPDATE tasks SET agent_excluded=1 WHERE task_key=? AND agent_excluded=0",
                    (task["task_key"],),
                )
                continue
            yield task, signals, penalty

    def rank_facts(self, task: sqlite3.Row) -> tuple[dict[str, object], bool, int]:
        """Current signals, suggestion exclusion and dependency deduction."""
        key = task["task_key"]
        evidence = self._conn.execute(
            """SELECT i.source, i.signals_json, substr(i.body,1,1500) AS body,
                      julianday(coalesce(i.updated_at,i.created_at)) AS stamp
                 FROM task_evidence e JOIN items i USING(item_key)
                WHERE e.task_key=? ORDER BY stamp DESC, i.item_key DESC LIMIT 8""", (key,)
        ).fetchall()
        evidence = [
            row for row in evidence if row["source"] not in MESSAGES
            or not acknowledgement(contribution(row["body"] or ""))
        ]
        signals = json.loads(evidence[0]["signals_json"] or "{}") if evidence else {}
        messages = [
            (bool(json.loads(row["signals_json"] or "{}").get("i_authored")),
             contribution(row["body"] or ""))
            for row in evidence if row["source"] in MESSAGES
        ]
        excluded = bool(messages) and len(messages) == len(evidence) and excludes_work(
            messages, task["title"], task["intent"]
        )
        body = contribution(evidence[0]["body"] or "") if evidence else ""
        if excluded or signals.get("i_authored"):
            signals["awaiting_me"] = False
        if excluded or task["due_locked"] or "no deadline" in body.lower():
            signals["has_deadline"] = False
        blocker = self._conn.execute(
            """SELECT content FROM saved_notes WHERE scope='task' AND scope_key=?
                  AND topic='blocker' AND content<>'' AND julianday(source_at) >= coalesce(?,0)""",
            (key, evidence[0]["stamp"] if evidence else None),
        ).fetchone()
        penalty = (
            dependency_penalty(blocker["content"], note_history=True)
            if blocker else dependency_penalty(body)
        )
        return signals, excluded, penalty

    # -- user actions -----------------------------------------------------

    def set_status(self, key: str, status: str, *, actor: str = "user") -> bool:
        """The user's call, and the only path that writes ``status``."""
        existing = self.get(key)
        if existing is None:
            return False
        now = isoformat(utc_now())
        completed = now if status in (DONE, LIKELY_DONE) else None
        self._conn.execute(
            """
            UPDATE tasks
               SET status = ?, completed_at = ?, user_touched_at = ?
             WHERE task_key = ?
            """,
            (status, completed, now, key),
        )
        self._record(key, "status", existing["status"], status, actor=actor)
        return True

    def edit(self, key: str, field: str, value: object, *, actor: str = "user") -> bool:
        """Edit a field and lock it, so resync stops proposing its own value.

        The lock is the whole mechanism: without it the next run would
        helpfully restore the agent's wording, and the user would learn that
        editing does nothing.
        """
        if field not in LOCKS:
            raise ValueError(f"{field!r} is not user-editable. Editable: {sorted(LOCKS)}")
        if field == "project_key":
            # NULL is an explicit Unfiled assignment and must be locked so a
            # later sync does not immediately classify the task again.
            if value is not None and (
                not isinstance(value, str) or not self._project_exists(value)
            ):
                raise ValueError(f"{value!r} is not a project.")
        existing = self.get(key)
        if existing is None:
            return False

        now = isoformat(utc_now())
        snapshot = (
            "project_before_override = CASE WHEN project_locked = 0 THEN project_key "
            "ELSE project_before_override END, " if field == "project_key" else ""
        )
        self._conn.execute(
            f"UPDATE tasks SET {snapshot}{field} = ?, {LOCKS[field]} = 1, user_touched_at = ? "  # noqa: S608
            "WHERE task_key = ?",
            (value, now, key),
        )
        self._record(key, field, existing[field], value, actor=actor)
        return True

    def unlock(self, key: str, field: str) -> bool:
        """Hand a field back to the agent."""
        if field not in LOCKS:
            raise ValueError(f"{field!r} is not lockable.")
        # Restore the last automatic placement immediately. Leave it due for
        # reassessment on sync, and keep a retried unlock idempotent.
        extra = (
            ", project_key = CASE WHEN project_locked = 1 THEN project_before_override "
            "ELSE project_key END, project_before_override = NULL, project_basis = ''"
            if field == "project_key" else ""
        )
        cursor = self._conn.execute(
            f"UPDATE tasks SET {LOCKS[field]} = 0{extra} WHERE task_key = ?",  # noqa: S608
            (key,),
        )
        return cursor.rowcount > 0

    # -- projects ---------------------------------------------------------

    def _project_exists(self, project_key: str) -> bool:
        row = self._conn.execute(
            "SELECT 1 FROM projects WHERE project_key = ?", (project_key,)
        ).fetchone()
        return row is not None

    def due_for_association(self, digest: str) -> list[sqlite3.Row]:
        """Open, unlocked tasks whose ``project_basis`` is stale.

        ``digest`` is ``ProjectsRepo.digest()``. A task is due when the hash of
        its evidence and the current projects differs from the one stamped when
        it was last assigned -- so it is assigned once, re-judged when its
        cluster gains evidence or the projects change, and otherwise left alone.
        On the first sync after migration 013 that is every open task.
        """
        rows = self._conn.execute(
            """
            SELECT * FROM tasks
             WHERE status IN ('open', 'likely_done')
               AND suppressed = 0
               AND project_locked = 0
             ORDER BY priority DESC, last_evidence_at DESC
            """
        )
        return [
            row
            for row in rows
            if row["project_basis"] != project_basis(row["evidence_hash"], digest)
        ]

    def assign_project(
        self, key: str, project_key: str | None, basis: str, *, run_id: str | None = None
    ) -> bool:
        """The model's assignment. A user's lock wins, even one landing mid-run.

        ``project_key`` must already be validated against the closed set of
        project keys (``None`` is "no project", shown as Unfiled). Returns whether
        the row was written.
        """
        existing = self.get(key)
        # The project may have been deleted since the caller read the set;
        # writing it would violate the foreign key, so the row is left as is.
        cursor = self._conn.execute(
            """
            UPDATE tasks SET project_key = ?, project_basis = ?
             WHERE task_key = ? AND project_locked = 0
               AND (? IS NULL OR EXISTS (SELECT 1 FROM projects WHERE project_key = ?))
            """,
            (project_key, basis, key, project_key, project_key),
        )
        written = cursor.rowcount > 0
        if written and existing is not None and existing["project_key"] != project_key:
            self._record(
                key, "project_key", existing["project_key"], project_key,
                actor="agent", run_id=run_id,
            )
        return written

    def suppress(self, key: str, *, suppressed: bool = True) -> bool:
        cursor = self._conn.execute(
            "UPDATE tasks SET suppressed = ?, user_touched_at = ? WHERE task_key = ?",
            (int(suppressed), isoformat(utc_now()), key),
        )
        return cursor.rowcount > 0

    # -- history ----------------------------------------------------------

    def _record(
        self,
        key: str,
        field: str,
        old: object,
        new: object,
        *,
        actor: str,
        run_id: str | None = None,
    ) -> None:
        self._conn.execute(
            """
            INSERT INTO task_history (task_key, at, actor, field, old_value, new_value, run_id)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                key,
                isoformat(utc_now()),
                actor,
                field,
                None if old is None else str(old),
                None if new is None else str(new),
                run_id,
            ),
        )
