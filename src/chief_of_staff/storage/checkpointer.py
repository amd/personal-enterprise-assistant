# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""LangGraph conversation state, in the same database as everything else.

One file means a pending calendar approval and the conversation that produced
it cannot get out of step with each other -- which they could if the chat
history lived in memory and the proposal lived on disk. A restart between
proposing and approving is a normal thing to happen, not an edge case.

The connection is its own, and that is the point rather than an accident. The
checkpointer writes on every superstep of every turn, so sharing the
application's connection would put a long, chatty writer in the middle of the
briefing pipeline's transactions. WAL plus a busy timeout handles the
contention; a second connection is what keeps the two from queueing behind each
other in the first place.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from langgraph.checkpoint.sqlite import SqliteSaver

from .db import connect


def build_checkpointer(path: Path) -> tuple[SqliteSaver, sqlite3.Connection]:
    """A saver and the connection it owns.

    The connection is returned so the caller can close it. SqliteSaver does not
    own its connection's lifetime, and a long-lived process that builds one per
    conversation otherwise leaks file handles until it hits the OS limit --
    which shows up as a corrupt-looking database error, not a handle error.
    """
    conn = connect(path)
    saver = SqliteSaver(conn)
    saver.setup()
    return saver, conn


@contextmanager
def open_checkpointer(path: Path) -> Iterator[SqliteSaver]:
    """A saver for the length of one request, closed afterwards.

    ``build_checkpointer`` hands back the connection precisely because the
    caller has to close it, and a *per-request* caller that forgets is the
    worst version of that leak: reading a transcript is cheap and frequent, so
    a browser left on the chat list would exhaust the process's file handles in
    minutes -- and SQLite reports that as a corrupt-database error, which sends
    you looking in entirely the wrong place.
    """
    saver, conn = build_checkpointer(path)
    try:
        yield saver
    finally:
        conn.close()
