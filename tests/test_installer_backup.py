# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""An upgrade must retain an independently readable pre-migration database."""

import sqlite3
from pathlib import Path

import pytest

from chief_of_staff.installation import backup_database


def test_backup_includes_uncheckpointed_wal_and_preserves_original(tmp_path: Path):
    database = tmp_path / "cos-v2.db"
    with sqlite3.connect(database) as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("CREATE TABLE tasks (title TEXT)")
        conn.execute("INSERT INTO tasks VALUES ('keep my task')")
        conn.commit()
        backup = backup_database(database)
        assert backup is not None
        with sqlite3.connect(backup) as saved:
            assert saved.execute("SELECT title FROM tasks").fetchall() == [("keep my task",)]
        assert conn.execute("SELECT count(*) FROM tasks").fetchone() == (1,)


def test_fresh_install_does_not_create_an_empty_database(tmp_path: Path):
    database = tmp_path / "cos-v2.db"
    assert backup_database(database) is None
    assert not database.exists()


def test_repeated_upgrades_do_not_overwrite_backups(tmp_path: Path):
    database = tmp_path / "cos-v2.db"
    with sqlite3.connect(database) as conn:
        conn.execute("CREATE TABLE tasks (title TEXT)")
    first = backup_database(database)
    second = backup_database(database)
    assert first != second
    assert first is not None and first.is_file()
    assert second is not None and second.is_file()


def test_backup_failure_is_fatal_and_does_not_leave_a_partial_backup(tmp_path: Path):
    database = tmp_path / "cos-v2.db"
    database.write_bytes(b"this is not SQLite")
    with pytest.raises(sqlite3.DatabaseError):
        backup_database(database)
    assert not list((tmp_path / "backup").glob("*.db"))
