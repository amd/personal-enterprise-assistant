# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""User-chosen scopes: which repos, projects, chats and topics are in play.

Four sources are useless without this. A GitHub connector with no repositories
fetches nothing; a Hacker News connector with no topics has no opinion about
what matters. Hardcoding a list would make the app about one person's interests,
which is exactly the portability failure this project exists to fix.

Scopes are *user config*, not machine config, so they live in the database
rather than in ``Settings`` -- they are chosen during onboarding, edited from
the UI later, and must survive a reinstall alongside the tasks that reference
them.

``prompt`` and ``weight`` are carried but unused until M4. They exist because
the PRD lets a user say "this repo matters more" and "for this project, care
about regressions" -- attaching that to the scope is what keeps it out of a
global prompt that every source would otherwise pay for.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from ..connectors.base import ScopeRef


@dataclass(frozen=True, slots=True)
class Scope:
    source: str
    kind: str  # "repo" | "project" | "chat" | "topic" | "folder"
    value: str  # the identifier the connector queries with
    label: str = ""  # human-facing name, if different
    enabled: bool = True
    prompt: str = ""  # per-scope guidance, applied in M4
    weight: float = 1.0

    @property
    def id(self) -> str:
        """Deterministic, so re-adding the same scope is idempotent."""
        return f"{self.source}:{self.kind}:{self.value}"


class ScopesRepo:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn

    def add(self, scope: Scope) -> Scope:
        """Insert or update. Re-adding an existing scope updates its label and
        weight rather than failing -- the UI edits by re-adding."""
        self._conn.execute(
            """
            INSERT INTO scopes (id, source, kind, value, label, enabled, prompt, weight)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (source, kind, value) DO UPDATE SET
                label = excluded.label,
                enabled = excluded.enabled,
                prompt = excluded.prompt,
                weight = excluded.weight
            """,
            (
                scope.id,
                scope.source,
                scope.kind,
                scope.value,
                scope.label,
                int(scope.enabled),
                scope.prompt,
                scope.weight,
            ),
        )
        return scope

    def remove(self, source: str, kind: str, value: str) -> bool:
        cursor = self._conn.execute(
            "DELETE FROM scopes WHERE source = ? AND kind = ? AND value = ?",
            (source, kind, value),
        )
        return cursor.rowcount > 0

    def set_enabled(self, source: str, kind: str, value: str, enabled: bool) -> bool:
        """Disable rather than delete: a paused scope keeps its prompt and weight."""
        cursor = self._conn.execute(
            "UPDATE scopes SET enabled = ? WHERE source = ? AND kind = ? AND value = ?",
            (int(enabled), source, kind, value),
        )
        return cursor.rowcount > 0

    def list(self, source: str | None = None, *, enabled_only: bool = False) -> list[Scope]:
        sql = "SELECT * FROM scopes"
        clauses: list[str] = []
        params: list[object] = []
        if source is not None:
            clauses.append("source = ?")
            params.append(source)
        if enabled_only:
            clauses.append("enabled = 1")
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY source, kind, value"

        return [
            Scope(
                source=row["source"],
                kind=row["kind"],
                value=row["value"],
                label=row["label"] or "",
                enabled=bool(row["enabled"]),
                prompt=row["prompt"],
                weight=row["weight"],
            )
            for row in self._conn.execute(sql, params)
        ]

    def refs_for(self, source: str) -> tuple[ScopeRef, ...]:
        """The enabled scopes for a source, ready for ``FetchContext.scopes``.

        Returns the connector-facing ``ScopeRef`` rather than the storage
        ``Scope`` so connectors never depend on the database layer.
        """
        return tuple(
            ScopeRef(kind=scope.kind, value=scope.value, weight=scope.weight)
            for scope in self.list(source, enabled_only=True)
        )
