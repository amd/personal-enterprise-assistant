# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Persisting fetched items, and keeping what they used to say.

Two properties the rest of the system leans on:

**Re-seeing an unchanged item costs nothing.** ``content_hash`` decides, so a
fetch that returns yesterday's forty emails writes forty timestamp updates and
no history. That is what makes running every hour, or catching up after a long
weekend, cheap rather than quadratic.

**Superseded content survives.** When an item's substance changes, the previous
title and body move to ``item_revisions`` before the new ones land. Without it
"what did they add to that thread?" is unanswerable — the old text is simply
gone, and the user's own briefing from yesterday cites text that no longer
exists anywhere.

Nothing here touches tasks. An item changing is an observation; deciding what
that means is the task store's job, and keeping the two apart is what lets a
resync update evidence without disturbing a checkbox.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass

from ..connectors.base import Item
from ..time_utils import isoformat, utc_now
from .db import transaction
from .settings_repo import SettingsRepo


@dataclass(frozen=True, slots=True)
class WriteResult:
    """What one persist pass did. Counts, not rows -- callers report these."""

    inserted: int = 0
    updated: int = 0
    unchanged: int = 0
    revisions: int = 0

    @property
    def total(self) -> int:
        return self.inserted + self.updated + self.unchanged


# Every column the writer sets on an insert.
_COLUMNS = (
    "item_key, source, kind, external_id, cluster_key, thread_key, url, title, "
    "body, author, scope, created_at, updated_at, occurs_at, ends_at, "
    "content_hash, signals_json, raw_json, first_seen_run, last_seen_run, "
    "last_seen_at, revision"
)

# Derived, not hardcoded: adding a column to _COLUMNS without updating a magic
# number would produce a placeholder-count error at runtime, on the 7am run.
_PLACEHOLDERS = ",".join("?" * len(_COLUMNS.split(",")))


def _stamp(value: object) -> str | None:
    """A datetime as the only format written to SQLite, or None."""
    if value is None:
        return None
    return isoformat(value)  # type: ignore[arg-type]


class ItemsRepo:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn

    @property
    def connection(self) -> sqlite3.Connection:
        return self._conn

    @contextmanager
    def atomic(self) -> Iterator[None]:
        """Commit everything inside, or none of it.

        Exposed because exactly one caller needs it -- `briefing.persist`,
        whose two writes must land together (see its docstring). Offered as a
        scope rather than by folding the pair into one method, because the
        clustering that decides what to write is pure and belongs outside any
        transaction: computing it under the write lock is what the sync used
        to do to six minutes of model calls.

        Nested inside an outer transaction this would fail -- SQLite has no
        nested BEGIN -- which is the point. Reintroducing a pass-wide
        transaction above this would raise here rather than silently
        restoring the lock-holding behaviour it replaced.
        """
        with transaction(self._conn):
            yield

    def imap_cursor(self, key: str) -> int:
        value = SettingsRepo(self._conn).get(key)
        return value if isinstance(value, int) and value > 0 else 0

    def refresh_gmail_flags(self, unread: dict[str, bool]) -> None:
        self._conn.executemany(
            """UPDATE items SET signals_json = json_set(signals_json, '$.is_unread', json(?))
               WHERE source = 'gmail' AND external_id = ?
                 AND json_extract(signals_json, '$.is_unread') IS NOT ?""",
            ((json.dumps(value), external_id, value) for external_id, value in unread.items()),
        )

    def advance_imap_cursor(self, key: str, uid: int) -> None:
        # The caller holds the same write transaction as the fetched items.
        if uid > self.imap_cursor(key):
            SettingsRepo(self._conn).set(key, uid)

    # -- reads ------------------------------------------------------------

    def cluster_keys_for(self, item_keys: Iterable[str]) -> dict[str, str]:
        """Existing cluster assignments, so clustering can keep them stable."""
        keys = list(item_keys)
        if not keys:
            return {}
        out: dict[str, str] = {}
        # Chunked: SQLite's variable limit is 999 by default and a wide
        # catch-up run can exceed it.
        for start in range(0, len(keys), 500):
            chunk = keys[start : start + 500]
            placeholders = ",".join("?" * len(chunk))
            rows = self._conn.execute(
                # Safe interpolation: `placeholders` is a run of "?" characters
                # and every value is bound. No caller data reaches the SQL text.
                "SELECT item_key, cluster_key FROM items "  # noqa: S608
                f"WHERE item_key IN ({placeholders})",
                chunk,
            )
            out.update({row["item_key"]: row["cluster_key"] for row in rows})
        return out

    def known_jira_projects(self) -> frozenset[str]:
        """Project keys seen from Jira itself.

        Turns reference extraction from a shape guess into an exact test: a
        ``FOO-123`` in an email is only a Jira key if FOO is a real project.
        """
        rows = self._conn.execute(
            "SELECT DISTINCT scope FROM items WHERE source = 'jira' AND scope <> ''"
        )
        return frozenset(str(row["scope"]).upper() for row in rows)

    def recent_messages(self, cluster: str, item: Item) -> list[tuple[bool, str]]:
        """Include earlier syncs from this account's thread, in source order."""
        return [
            (bool(row["mine"]), row["body"] or "")
            for row in self._conn.execute(
                """SELECT json_extract(signals_json, '$.i_authored') AS mine,
                          substr(body, 1, 1500) AS body FROM items
                    WHERE cluster_key=? AND source=? AND thread_key=?
                    ORDER BY julianday(coalesce(updated_at,created_at)) DESC, item_key DESC
                    LIMIT 8""",
                (cluster, item.source, item.thread_key),
            )
        ]

    def get(self, item_key: str) -> sqlite3.Row | None:
        cursor = self._conn.execute("SELECT * FROM items WHERE item_key = ?", (item_key,))
        row: sqlite3.Row | None = cursor.fetchone()
        return row

    def count(self) -> int:
        return int(self._conn.execute("SELECT COUNT(*) AS n FROM items").fetchone()["n"])

    def revisions_for(self, item_key: str) -> list[sqlite3.Row]:
        return list(
            self._conn.execute(
                "SELECT * FROM item_revisions WHERE item_key = ? ORDER BY revision",
                (item_key,),
            )
        )

    def calendar_events_overlapping(
        self, starts_at: str, ends_at: str, *, limit: int, namespace: str | None = None
    ) -> list[str]:
        """Cached Outlook event ids whose stored slots intersect a calendar view."""
        if limit <= 0:
            return []
        return [
            str(row["external_id"])
            for row in self._conn.execute(
                """
                SELECT external_id
                  FROM items
                 WHERE source = 'outlook_calendar'
                   AND json_extract(raw_json, '$.cos_namespace') IS ?
                   AND kind = 'event'
                   AND calendar_deleted = 0
                   AND json_extract(raw_json, '$.response') IS NOT 'declined'
                   AND occurs_at IS NOT NULL
                   AND ends_at IS NOT NULL
                   AND occurs_at <= ?
                   AND ends_at >= ?
                 ORDER BY occurs_at, external_id
                 LIMIT ?
                """,
                (namespace, ends_at, starts_at, limit),
            )
        ]

    # -- writes -----------------------------------------------------------

    def upsert_many(
        self, items: Iterable[Item], *, cluster_keys: dict[str, str], run_id: str
    ) -> WriteResult:
        """Write items, recording a revision wherever content changed."""
        now = isoformat(utc_now())
        inserted = updated = unchanged = revisions = 0

        for item in items:
            cluster_key = cluster_keys.get(item.item_key, item.item_key)
            existing = self.get(item.item_key)

            if existing is None:
                self._insert(item, cluster_key, run_id, now)
                inserted += 1
                continue

            if existing["content_hash"] == item.content_hash:
                # Same substance. Touch the sighting and refresh the derived
                # signals, but write no history -- an unchanged item stays one
                # cheap UPDATE.
                self._touch(item, run_id, now)
                unchanged += 1
                continue

            self._archive(existing, run_id, now, item)
            self._update(item, cluster_key, run_id, now, int(existing["revision"]) + 1)
            updated += 1
            revisions += 1

        return WriteResult(
            inserted=inserted, updated=updated, unchanged=unchanged, revisions=revisions
        )

    def mark_calendar_deleted(self, external_ids: Iterable[str]) -> int:
        """Hide confirmed-deleted events without removing their evidence or history."""
        changed = 0
        for external_id in dict.fromkeys(external_ids):
            cursor = self._conn.execute(
                """
                UPDATE items
                   SET calendar_deleted = 1
                 WHERE source = 'outlook_calendar'
                   AND kind = 'event'
                   AND external_id = ?
                   AND calendar_deleted = 0
                """,
                (external_id,),
            )
            changed += cursor.rowcount
        return changed

    def record_aliases(self, aliases: dict[str, str], *, reason: str = "merge") -> int:
        """Point superseded cluster keys at the survivor.

        Merges are recorded, never applied by rewriting ``items.cluster_key`` --
        rewriting re-keys every task on that cluster, which is how a completed
        task comes back.
        """
        if not aliases:
            return 0
        now = isoformat(utc_now())
        self._conn.executemany(
            """
            INSERT INTO cluster_alias (from_key, to_key, reason, at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT (from_key) DO UPDATE SET to_key = excluded.to_key, at = excluded.at
            """,
            [(src, dst, reason, now) for src, dst in aliases.items() if src != dst],
        )
        return len(aliases)

    def aliases(self) -> dict[str, str]:
        return {
            row["from_key"]: row["to_key"]
            for row in self._conn.execute("SELECT from_key, to_key FROM cluster_alias")
        }

    # -- internals --------------------------------------------------------

    def _insert(self, item: Item, cluster_key: str, run_id: str, now: str) -> None:
        self._conn.execute(
            # Safe interpolation: both are module constants -- a fixed column
            # list and a run of "?". Every value is bound.
            f"INSERT INTO items ({_COLUMNS}) VALUES ({_PLACEHOLDERS})",  # noqa: S608
            (
                item.item_key,
                item.source,
                item.kind,
                item.external_id,
                cluster_key,
                item.thread_key,
                item.url,
                item.title,
                item.body,
                item.author,
                item.scope,
                _stamp(item.created_at),
                _stamp(item.updated_at),
                _stamp(item.occurs_at),
                _stamp(item.ends_at),
                item.content_hash,
                json.dumps(item.signals.as_dict()),
                json.dumps(item.raw, default=str),
                run_id,
                run_id,
                now,
                1,
            ),
        )

    def _touch(self, item: Item, run_id: str, now: str) -> None:
        """Record a sighting of unchanged content, refreshing derived fields.

        Signals are refreshed here and deliberately excluded from
        ``content_hash``. They are a *derived view* of the item, not part of
        its substance: they change when our own signal logic changes, not when
        the source does.

        Both halves of that matter. Including them in the hash would make every
        signal tweak rewrite every item and archive a revision for each,
        filling the history with changes nobody made. Leaving them stale
        instead was the bug this replaced -- a fix to `awaiting_me` landed,
        every test passed, and the stored items kept their old signals forever
        because the content had not changed.
        """
        self._conn.execute(
            """
            UPDATE items
               SET last_seen_run = ?, last_seen_at = ?, signals_json = ?, raw_json = ?,
                   calendar_deleted = 0
             WHERE item_key = ?
            """,
            (
                run_id,
                now,
                json.dumps(item.signals.as_dict()),
                json.dumps(item.raw, default=str),
                item.item_key,
            ),
        )

    def _update(
        self, item: Item, cluster_key: str, run_id: str, now: str, revision: int
    ) -> None:
        # cluster_key is set but never *changed* here: cluster_keys already
        # carries the established key for an item we have seen before, so this
        # writes back the same value. Merges go to cluster_alias instead.
        self._conn.execute(
            """
            UPDATE items SET
                cluster_key = ?, thread_key = ?, url = ?, title = ?, body = ?,
                author = ?, scope = ?, created_at = ?, updated_at = ?,
                occurs_at = ?, ends_at = ?, content_hash = ?, signals_json = ?,
                raw_json = ?, last_seen_run = ?, last_seen_at = ?, revision = ?,
                calendar_deleted = 0
            WHERE item_key = ?
            """,
            (
                cluster_key,
                item.thread_key,
                item.url,
                item.title,
                item.body,
                item.author,
                item.scope,
                _stamp(item.created_at),
                _stamp(item.updated_at),
                _stamp(item.occurs_at),
                _stamp(item.ends_at),
                item.content_hash,
                json.dumps(item.signals.as_dict()),
                json.dumps(item.raw, default=str),
                run_id,
                now,
                revision,
                item.item_key,
            ),
        )

    def _archive(
        self, existing: sqlite3.Row, run_id: str, now: str, incoming: Item
    ) -> None:
        """Move the outgoing content to history before it is overwritten."""
        self._conn.execute(
            """
            INSERT INTO item_revisions (
                item_key, revision, title, body, content_hash, signals_json,
                source_updated_at, observed_at, superseded_at, superseded_by_run,
                body_delta_chars
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (item_key, revision) DO NOTHING
            """,
            (
                existing["item_key"],
                int(existing["revision"]),
                existing["title"],
                existing["body"],
                existing["content_hash"],
                existing["signals_json"],
                existing["updated_at"],
                existing["last_seen_at"],
                now,
                run_id,
                # Signed: negative means text was removed, which reads very
                # differently from an edit that added a paragraph.
                len(incoming.body) - len(existing["body"] or ""),
            ),
        )
