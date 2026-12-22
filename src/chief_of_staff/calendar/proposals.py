# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Storage for pending calendar changes.

A proposal is a durable record that the agent asked for something and the user
has not yet said yes. It lives in SQLite rather than in the agent's memory
because the PRD requires an approval to survive a restart -- and because an
approval that exists only in a conversation cannot be audited afterwards.

Two properties are worth stating plainly, because both are enforced in SQL
rather than by the caller remembering to check:

**A proposal can only be decided once.** Every transition names the states it
is legal from, in the ``WHERE`` clause, and the caller checks ``rowcount``. Two
clients approving the same proposal is one approval and one no-op, not two.

**Applying claims the row before the write happens.** ``claim()`` sets
``applied_at`` in the same statement that checks it is null, so the Graph call
is only ever made by the client that won. A crash between the claim and the
result leaves a row that is visibly stuck and *not* re-appliable, which is the
right way round: a meeting that failed to be created is a thing the user can
see and retry, and a meeting created twice is a thing they have to apologise
for.
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from ..time_utils import isoformat, utc_now

PENDING = "pending"
APPROVED = "approved"
REJECTED = "rejected"
EDITED = "edited"
APPLIED = "applied"
FAILED = "failed"
EXPIRED = "expired"

# ``edited`` is an approval that changed the arguments first. It is appliable
# for that reason, and kept distinct from ``approved`` so the audit trail shows
# that what ran is not what was proposed.
APPLIABLE = (APPROVED, EDITED)

# The statements below spell their state guards out literally rather than
# building an IN clause from this tuple -- SQL assembled with an f-string is
# indistinguishable, to a reader or a linter, from SQL assembled with a value.
# This assert is what keeps the two in step.
assert len(APPLIABLE) == 2, "the claim statement hard-codes two appliable states"


@dataclass(frozen=True, slots=True)
class Proposal:
    proposal_id: str
    thread_id: str
    batch_id: str
    action_index: int
    tool_name: str
    args: dict[str, Any]
    args_hash: str
    preview: dict[str, Any]
    status: str
    created_at: str
    decided_at: str | None = None
    applied_at: str | None = None
    graph_event_id: str | None = None
    result: dict[str, Any] | None = None

    @property
    def is_appliable(self) -> bool:
        return self.status in APPLIABLE and self.applied_at is None

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> Proposal:
        return cls(
            proposal_id=row["proposal_id"],
            thread_id=row["thread_id"],
            batch_id=row["batch_id"],
            action_index=row["action_index"],
            tool_name=row["tool_name"],
            args=json.loads(row["args_json"]),
            args_hash=row["args_hash"],
            preview=json.loads(row["preview_json"]),
            status=row["status"],
            created_at=row["created_at"],
            decided_at=row["decided_at"],
            applied_at=row["applied_at"],
            graph_event_id=row["graph_event_id"],
            result=json.loads(row["result_json"]) if row["result_json"] else None,
        )


class ProposalsRepo:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn

    # -- writing ----------------------------------------------------------

    def insert(
        self,
        *,
        thread_id: str,
        batch_id: str,
        action_index: int,
        tool_name: str,
        args: dict[str, Any],
        args_hash: str,
        preview: dict[str, Any],
    ) -> Proposal:
        proposal_id = f"prop-{uuid.uuid4().hex[:16]}"
        self._conn.execute(
            """
            INSERT INTO calendar_proposals (
                proposal_id, thread_id, batch_id, action_index, tool_name,
                args_json, args_hash, preview_json, status, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                proposal_id,
                thread_id,
                batch_id,
                action_index,
                tool_name,
                json.dumps(args, sort_keys=True),
                args_hash,
                json.dumps(preview),
                PENDING,
                isoformat(utc_now()),
            ),
        )
        found = self.get(proposal_id)
        assert found is not None
        return found

    def decide(
        self,
        proposal_id: str,
        status: str,
        *,
        args: dict[str, Any] | None = None,
        args_hash: str | None = None,
        preview: dict[str, Any] | None = None,
    ) -> bool:
        """Record a user decision. Returns False if it was already decided.

        ``args`` is passed only for :data:`EDITED`, and the hash is rewritten
        with it: an approval is a statement about specific arguments, so
        changing them without changing the hash would leave the gate checking
        a signature of something nobody approved.
        """
        if args is not None:
            cursor = self._conn.execute(
                """
                UPDATE calendar_proposals
                   SET status = ?, decided_at = ?, args_json = ?,
                       args_hash = ?, preview_json = ?
                 WHERE proposal_id = ? AND status = ?
                """,
                (
                    status,
                    isoformat(utc_now()),
                    json.dumps(args, sort_keys=True),
                    args_hash,
                    json.dumps(preview or {}),
                    proposal_id,
                    PENDING,
                ),
            )
        else:
            cursor = self._conn.execute(
                """
                UPDATE calendar_proposals
                   SET status = ?, decided_at = ?
                 WHERE proposal_id = ? AND status = ?
                """,
                (status, isoformat(utc_now()), proposal_id, PENDING),
            )
        return cursor.rowcount == 1

    def claim(self, proposal_id: str) -> bool:
        """Take exclusive ownership of applying this proposal.

        The null check and the write are one statement, so exactly one caller
        can win. See the module docstring for why the claim precedes the Graph
        call rather than following it.
        """
        cursor = self._conn.execute(
            """
            UPDATE calendar_proposals
               SET applied_at = ?
             WHERE proposal_id = ?
               AND status IN (?, ?)
               AND applied_at IS NULL
            """,
            (isoformat(utc_now()), proposal_id, *APPLIABLE),
        )
        return cursor.rowcount == 1

    def finish(
        self,
        proposal_id: str,
        *,
        status: str,
        graph_event_id: str | None = None,
        result: dict[str, Any] | None = None,
    ) -> None:
        """Record the outcome of a claimed proposal. Always reached, both ways."""
        self._conn.execute(
            """
            UPDATE calendar_proposals
               SET status = ?, graph_event_id = ?, result_json = ?
             WHERE proposal_id = ?
            """,
            (status, graph_event_id, json.dumps(result or {}, default=str), proposal_id),
        )

    def invalidate(self, proposal_id: str, reason: str) -> bool:
        """Retire an approved proposal whose meeting changed before its write."""
        cursor = self._conn.execute(
            """
            UPDATE calendar_proposals
               SET status = ?, result_json = ?
             WHERE proposal_id = ?
               AND status IN (?, ?)
               AND applied_at IS NULL
            """,
            (EXPIRED, json.dumps({"error": reason}), proposal_id, APPROVED, EDITED),
        )
        return cursor.rowcount == 1

    def expire_older_than(self, hours: int) -> int:
        """Retire approvals nobody acted on.

        The clock runs from the decision when there is one: a proposal approved
        on Monday and never applied is as stale by Friday as one that was never
        looked at, and firing it then would surprise the person who approved it.
        """
        cutoff = isoformat(utc_now() - timedelta(hours=hours))
        cursor = self._conn.execute(
            """
            UPDATE calendar_proposals
               SET status = ?
             WHERE status IN (?, ?, ?)
               AND applied_at IS NULL
               AND COALESCE(decided_at, created_at) < ?
            """,
            (EXPIRED, PENDING, APPROVED, EDITED, cutoff),
        )
        return cursor.rowcount

    # -- reading ----------------------------------------------------------

    def get(self, proposal_id: str) -> Proposal | None:
        row = self._conn.execute(
            "SELECT * FROM calendar_proposals WHERE proposal_id = ?", (proposal_id,)
        ).fetchone()
        return Proposal.from_row(row) if row else None

    def pending(self, *, thread_id: str | None = None, limit: int = 50) -> list[Proposal]:
        sql = "SELECT * FROM calendar_proposals WHERE status = ?"
        params: list[Any] = [PENDING]
        if thread_id:
            sql += " AND thread_id = ?"
            params.append(thread_id)
        sql += " ORDER BY created_at, action_index LIMIT ?"
        params.append(limit)
        return [Proposal.from_row(row) for row in self._conn.execute(sql, params)]

    def batch(self, batch_id: str) -> list[Proposal]:
        return [
            Proposal.from_row(row)
            for row in self._conn.execute(
                "SELECT * FROM calendar_proposals WHERE batch_id = ? ORDER BY action_index",
                (batch_id,),
            )
        ]

    def recent(self, limit: int = 20) -> list[Proposal]:
        return [
            Proposal.from_row(row)
            for row in self._conn.execute(
                "SELECT * FROM calendar_proposals ORDER BY created_at DESC LIMIT ?",
                (limit,),
            )
        ]

    def counts_by_status(self) -> dict[str, int]:
        return {
            str(row["status"]): int(row["n"])
            for row in self._conn.execute(
                "SELECT status, COUNT(*) AS n FROM calendar_proposals GROUP BY status"
            )
        }


def summarise(proposals: Iterable[Proposal]) -> str:
    """One line per proposal, for a CLI listing."""
    return "\n".join(
        f"  {p.proposal_id}  {p.status:<9} {p.tool_name:<16} "
        f"{p.preview.get('headline', '')}"
        for p in proposals
    )
