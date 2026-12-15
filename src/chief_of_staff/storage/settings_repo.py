# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The ``settings`` table: machine config the user can change while it runs.

``config.Settings`` is loaded from the environment and a TOML file and is then
fixed for the life of the process. One part of it is not. The PRD fixes each
task type's model *per install*, not per build -- so the moment a model picker
exists, the choice it makes has to outlive the process that made it, and the
only store this application has that does is SQLite.

The table was created by migration 001 and, until recently, never written to.
This module is its only writer, and it holds three keys: the model assignment
overrides described below, the voice dictation settings
(``chief_of_staff.voice``), which are stored whole rather than as overrides for
the reason recorded there, and when the user first started a sync
(``FIRST_SYNC_KEY``).

**Only overridden tags are stored.** The alternative -- writing the whole
assignment table on the first change -- would freeze today's defaults into
every install that ever touched the picker, so a later release that moves
``classify`` onto a better local model would reach nobody. A row here means
"the user chose this"; its absence means "whatever the build says".

The value is a ``ModelSpec`` dump rather than a bare model name, because a
model name is not enough to place a call: which provider registration serves
it, which budget parameter its deployment accepts and whether its wire format
can be routed at all are all part of the choice. Storing the name alone would
require re-deriving those at load time, from a Lemonade that may not be
running yet.
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any
from uuid import UUID, uuid4

from ..time_utils import isoformat, utc_now
from .db import guard, transaction

ASSIGNMENTS_KEY = "models.assignments"
ROUTING_PROFILES_KEY = "models.routing_profiles"

# The embedding call's host override (`ModelSettings.embedding_host`) -- not
# part of any `ModelSpec`, since embeddings have no `Tag`, so it gets its own
# key rather than riding inside `ASSIGNMENTS_KEY`.
EMBEDDING_HOST_KEY = "models.embedding_host"

# Voice dictation's four fields, stored whole. Unlike the assignment table
# above, this is not an override set: see ``chief_of_staff.voice`` for why a
# hotkey is a thing a build must not change out from under someone.
VOICE_KEY = "voice"

# When the user first started a sync themselves. Until it is set, no scheduled
# job syncs: a fresh install would otherwise run over a half-configured set of
# accounts while onboarding is still open. See `scheduler.jobs.first_sync_started`.
FIRST_SYNC_KEY = "sync.first_started"

# Random once per local database. It identifies an exported report without
# carrying account names, source content, or a machine name.
USAGE_EXPORT_SOURCE_ID_KEY = "usage_export.source_id"


class SettingsRepo:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn

    # -- generic key/value ------------------------------------------------

    def get(self, key: str) -> Any:
        """The stored value, or ``None`` when nothing was ever written.

        A row whose JSON no longer parses is treated as absent rather than
        raised on: this is read during startup, and a settings file that
        cannot be understood must not be the reason the service will not
        start. The user loses an override and gets the build's default, which
        is the outcome they had before they ever set one.
        """
        row = self._conn.execute(
            "SELECT value_json FROM settings WHERE key = ?", (key,)
        ).fetchone()
        if row is None:
            return None
        try:
            return json.loads(row["value_json"])
        except (ValueError, TypeError):
            return None

    def set(self, key: str, value: Any) -> None:
        # No explicit commit: the connection runs in autocommit mode
        # (``db.connect`` sets ``isolation_level=None``) and committing here
        # would end a caller's ``transaction()`` early rather than join it.
        self._conn.execute(
            """
            INSERT INTO settings (key, value_json, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT (key) DO UPDATE SET
                value_json = excluded.value_json,
                updated_at = excluded.updated_at
            """,
            (key, json.dumps(value, sort_keys=True), isoformat(utc_now())),
        )

    # -- model assignments ------------------------------------------------

    def assignment_overrides(self) -> dict[str, dict[str, Any]]:
        """Stored ``ModelSpec`` dumps, keyed by tag value.

        Anything that is not a dict of dicts is discarded wholesale. Half-
        applying a malformed override would leave the process in a state no
        config file describes, which is harder to explain than ignoring it.
        """
        stored = self.get(ASSIGNMENTS_KEY)
        if not isinstance(stored, dict):
            return {}
        return {
            str(tag): dict(spec)
            for tag, spec in stored.items()
            if isinstance(spec, dict)
        }

    def set_assignment_override(self, tag: str, spec: dict[str, Any]) -> None:
        overrides = self.assignment_overrides()
        overrides[tag] = spec
        self.set(ASSIGNMENTS_KEY, overrides)

    def clear_assignment_override(self, tag: str) -> None:
        """Hand a tag back to the build's default."""
        overrides = self.assignment_overrides()
        if overrides.pop(tag, None) is not None:
            self.set(ASSIGNMENTS_KEY, overrides)

    def clear_assignment_overrides(self) -> None:
        """Remove the pre-routing flat assignment table after it is migrated."""
        if self.assignment_overrides():
            self.set(ASSIGNMENTS_KEY, {})

    # -- routing profiles -------------------------------------------------

    def routing_profiles(self) -> dict[str, Any]:
        """The selected profile and its private per-profile model state."""
        stored = self.get(ROUTING_PROFILES_KEY)
        return dict(stored) if isinstance(stored, dict) else {}

    def set_routing_profiles(self, state: dict[str, Any]) -> None:
        self.set(ROUTING_PROFILES_KEY, state)

    # -- embedding host override -------------------------------------------

    def embedding_host_override(self) -> str:
        stored = self.get(EMBEDDING_HOST_KEY)
        return stored if isinstance(stored, str) else ""

    def set_embedding_host_override(self, host: str) -> None:
        self.set(EMBEDDING_HOST_KEY, host)

    def clear_embedding_host_override(self) -> None:
        self.set(EMBEDDING_HOST_KEY, "")

    # -- first sync --------------------------------------------------------

    def first_sync_started_at(self) -> str:
        """When the first sync was started, or "" if it never was."""
        stored = self.get(FIRST_SYNC_KEY)
        return stored if isinstance(stored, str) else ""

    def mark_first_sync_started(self) -> None:
        """Record the first sync. Only the first call writes."""
        if not self.first_sync_started_at():
            self.set(FIRST_SYNC_KEY, isoformat(utc_now()))

    # -- usage export ------------------------------------------------------

    def usage_export_source_id(self) -> str:
        """Return one stable random identifier for this local database."""
        with guard(self._conn):
            if existing := self._stored_usage_export_source_id():
                return existing
            if self._conn.in_transaction:
                source_id = str(uuid4())
                self.set(USAGE_EXPORT_SOURCE_ID_KEY, source_id)
                return source_id
            # Take the write lock before the second read. A different connection
            # may have initialized the identifier while this one waited.
            with transaction(self._conn):
                if existing := self._stored_usage_export_source_id():
                    return existing
                source_id = str(uuid4())
                self.set(USAGE_EXPORT_SOURCE_ID_KEY, source_id)
                return source_id

    def _stored_usage_export_source_id(self) -> str | None:
        value = self.get(USAGE_EXPORT_SOURCE_ID_KEY)
        if not isinstance(value, str):
            return None
        try:
            return str(UUID(value))
        except ValueError:
            return None
