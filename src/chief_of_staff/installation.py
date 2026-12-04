# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Data preservation for upgrades, shared by scripted and frozen installs."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path
from uuid import uuid4

from .time_utils import utc_now


def backup_database(database: Path) -> Path | None:
    """Snapshot SQLite, including its WAL, before an installer migrates it.

    Failure propagates to the installer. A failed snapshot must never look like
    a recoverable backup, and a fresh install must not create an empty database.
    """
    if not database.is_file():
        return None
    directory = database.parent / "backup"
    directory.mkdir(parents=True, exist_ok=True)
    stamp = utc_now().strftime("%Y%m%dT%H%M%SZ")
    destination = directory / f"{database.stem}-before-install-{stamp}-{uuid4().hex[:8]}.db"
    partial = destination.with_suffix(".partial")
    try:
        with closing(sqlite3.connect(f"{database.as_uri()}?mode=ro", uri=True)) as source:
            with closing(sqlite3.connect(partial)) as target:
                source.backup(target)
                if target.execute("PRAGMA quick_check").fetchone() != ("ok",):
                    raise sqlite3.DatabaseError("Installer backup failed SQLite quick_check")
        partial.replace(destination)
    except BaseException:
        partial.unlink(missing_ok=True)
        raise
    return destination
