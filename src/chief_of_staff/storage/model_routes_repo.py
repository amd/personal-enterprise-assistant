# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Which model actually served each task tag, last time one ran.

The configured assignment and the model that ran are two different facts. The
first is in ``ModelSettings.assignments`` and is trivially readable; the second
only existed inside a ``Completion`` for the length of one call. The gap
between them is the failure this project already treats as serious -- a tag
that falls through to the policy default runs on the wrong model and returns a
plausible answer -- so it is worth a table rather than a log line.

"Last used" on purpose, not a history. One row per tag, upserted. ``Tag`` is a
closed vocabulary, so the table is bounded at its size forever: no retention
job, no index, no growth to reason about. Anything wanting a time series should
read the event bus as it happens rather than turn this into one.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from ..time_utils import isoformat, utc_now
from .db import guard


@dataclass(frozen=True, slots=True)
class RouteUse:
    tag: str
    route_to: str
    matched_rule: str = ""
    default_used: bool = False
    at: str = ""

    @property
    def routed_correctly(self) -> bool:
        """Matches ``models.router.Completion.routed_correctly``.

        Duplicated rather than imported: this is a fact about a stored row,
        and storage importing the model layer to ask what a row means would be
        the wrong direction of dependency.
        """
        return bool(self.matched_rule) and not self.default_used


class ModelRoutesRepo:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn

    def record(
        self,
        tag: str,
        route_to: str,
        *,
        matched_rule: str = "",
        default_used: bool = False,
    ) -> None:
        """Note what served this tag, replacing whatever served it before.

        Takes the connection lock: the chat path shares one connection with the
        agent's read tools and the calendar gate, and LangGraph runs a turn's
        tool calls concurrently -- so a route trace written from a tool call
        can genuinely overlap another statement on the same connection.
        """
        with guard(self._conn):
            self._conn.execute(
                """
                INSERT INTO model_routes (tag, route_to, matched_rule, default_used, at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT (tag) DO UPDATE SET
                    route_to     = excluded.route_to,
                    matched_rule = excluded.matched_rule,
                    default_used = excluded.default_used,
                    at           = excluded.at
                """,
                (tag, route_to, matched_rule, int(default_used), isoformat(utc_now())),
            )

    def latest(self) -> dict[str, RouteUse]:
        """Every recorded tag, keyed by tag. Absent tags simply have no row."""
        with guard(self._conn):
            rows = self._conn.execute(
                "SELECT tag, route_to, matched_rule, default_used, at FROM model_routes"
            ).fetchall()
        return {
            str(row["tag"]): RouteUse(
                tag=str(row["tag"]),
                route_to=str(row["route_to"]),
                matched_rule=str(row["matched_rule"] or ""),
                default_used=bool(row["default_used"]),
                at=str(row["at"]),
            )
            for row in rows
        }
