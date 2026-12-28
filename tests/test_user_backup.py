# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""What the user wrote survives an update: ``storage/user_backup.py`` and ``cos backup``.

The installer runs ``cos backup create`` on every update, after installing the
new version and before migrating. So the properties that matter are about the
database the *previous* version left: the backup must read an older schema,
must not change it, and must not stop an install that has nothing to protect.
"""

from __future__ import annotations

import re
import sqlite3
from pathlib import Path

import pytest
from typer.testing import CliRunner

from chief_of_staff import __version__
from chief_of_staff.briefing.extract import Candidate, Intent
from chief_of_staff.cli import app
from chief_of_staff.config import get_settings
from chief_of_staff.storage.db import close_thread_connection, connect
from chief_of_staff.storage.migrate import applied_versions, discover, migrate
from chief_of_staff.storage.projects_repo import ADMINISTRATIVE, ProjectsRepo
from chief_of_staff.storage.tasks_repo import TasksRepo, task_key
from chief_of_staff.storage.user_backup import (
    backup_dir,
    is_empty,
    list_backups,
    read_snapshot,
    restore_snapshot,
    take_snapshot,
    write_snapshot,
)

runner = CliRunner()
CLUSTER = "jira:ORCH-1"


def _migrated(path: Path, up_to: int | None = None) -> sqlite3.Connection:
    conn = connect(path)
    if up_to is None:
        migrate(conn)
        return conn
    older = path.parent / f"migrations-{up_to}"
    older.mkdir(exist_ok=True)
    for m in discover():
        if m.version <= up_to:
            (older / m.path.name).write_text(m.sql, encoding="utf-8")
    migrate(conn, older)
    return conn


def _with_projects(conn: sqlite3.Connection) -> str:
    projects = ProjectsRepo(conn)
    projects.create("Bluefin", "Anything about Bluefin", code="B")
    projects.create("Orchid", "Anything about Orchid")
    projects.reorder(["orchid", "bluefin"])
    item = "jira:issue:ORCH-1"
    conn.execute(
        """
        INSERT INTO items (item_key, source, kind, external_id, cluster_key, title,
                           content_hash, first_seen_run, last_seen_run, last_seen_at)
        VALUES (?, 'jira', 'issue', 'ORCH-1', ?, 't', 'h', 'r0', 'r0', '2026-11-06T00:00:00Z')
        """,
        (item, CLUSTER),
    )
    tasks = TasksRepo(conn)
    tasks.upsert_many([Candidate(CLUSTER, Intent.DO, "Task", "why", (item,))], run_id="r1")
    key = task_key(CLUSTER, Intent.DO)
    tasks.edit(key, "project_key", "bluefin")
    return key


class TestSnapshot:
    def test_holds_projects_in_order_and_manual_moves(self, tmp_path):
        conn = _migrated(tmp_path / "cos-v2.db")
        key = _with_projects(conn)
        data = take_snapshot(conn, from_version="0.1.29", reason="install")
        users = [p["project_key"] for p in data["projects"] if not p["is_default"]]
        assert users == ["orchid", "bluefin"]
        assert data["moves"] == [{"task_key": key, "project_key": "bluefin", "title": "Task"}]
        assert (data["app_version"], data["from_version"], data["reason"]) == (
            __version__,
            "0.1.29",
            "install",
        )

    def test_a_database_from_before_projects_has_nothing_to_back_up(self, tmp_path):
        conn = _migrated(tmp_path / "cos-v2.db", up_to=12)
        data = take_snapshot(conn)
        assert data["projects"] == [] and data["moves"] == []
        assert is_empty(data)

    def test_a_database_from_before_project_order_is_read(self, tmp_path):
        conn = _migrated(tmp_path / "cos-v2.db", up_to=13)
        conn.execute(
            "INSERT INTO projects (project_key, name, instructions, created_at, updated_at)"
            " VALUES ('orchid', 'Orchid', 'x', 'c', 'u')"
        )
        data = take_snapshot(conn)
        orchid = next(p for p in data["projects"] if p["project_key"] == "orchid")
        assert orchid["position"] == 0 and not is_empty(data)

    def test_only_administrative_is_empty(self, tmp_path):
        assert is_empty(take_snapshot(_migrated(tmp_path / "cos-v2.db")))

    def test_file_name_has_a_timestamp_and_the_version_installed(self, tmp_path):
        conn = _migrated(tmp_path / "cos-v2.db")
        _with_projects(conn)
        data = take_snapshot(conn)
        first = write_snapshot(data, tmp_path / "backup")
        second = write_snapshot(data, tmp_path / "backup")
        pattern = rf"backup-\d{{8}}T\d{{6}}Z(-\d+)?-to-v{re.escape(__version__)}\.json"
        assert re.fullmatch(pattern, first.name)
        assert first != second, "two backups in one second must not overwrite each other"
        assert list_backups(tmp_path / "backup") == sorted([first, second])
        assert read_snapshot(first)["projects"] == data["projects"]


class TestRestore:
    def test_round_trip_into_a_fresh_database(self, tmp_path):
        old = _migrated(tmp_path / "old.db")
        key = _with_projects(old)
        data = take_snapshot(old)

        fresh = _migrated(tmp_path / "new.db")
        report = restore_snapshot(fresh, data)
        assert sorted(report.created) == ["Bluefin", "Orchid"]
        assert [p.project_key for p in ProjectsRepo(fresh).list_all()] == [
            "orchid",
            "bluefin",
            ADMINISTRATIVE,
        ]
        restored = ProjectsRepo(fresh).get("bluefin")
        assert restored.code == "B"
        assert restored.handle == ProjectsRepo(old).get("bluefin").handle
        assert report.moves_missing_task == 1

        _with_tasks_only(fresh)
        assert restore_snapshot(fresh, data).moves_restored == 1
        row = TasksRepo(fresh).get(key)
        assert (row["project_key"], row["project_locked"]) == ("bluefin", 1)


def _with_tasks_only(conn: sqlite3.Connection) -> None:
    item = "jira:issue:ORCH-1"
    conn.execute(
        """
        INSERT INTO items (item_key, source, kind, external_id, cluster_key, title,
                           content_hash, first_seen_run, last_seen_run, last_seen_at)
        VALUES (?, 'jira', 'issue', 'ORCH-1', ?, 't', 'h', 'r0', 'r0', '2026-11-06T00:00:00Z')
        """,
        (item, CLUSTER),
    )
    TasksRepo(conn).upsert_many(
        [Candidate(CLUSTER, Intent.DO, "Task", "why", (item,))], run_id="r1"
    )


@pytest.fixture
def data_dir(tmp_path, monkeypatch):
    """`cos` reads the data directory from the environment, through a cached
    `get_settings()`; both are pointed here and put back afterwards."""
    home = tmp_path / "ChiefOfStaff"
    home.mkdir()
    monkeypatch.setenv("COS_DATA_DIR", str(home))
    get_settings.cache_clear()
    yield home
    get_settings.cache_clear()


class TestCli:
    def test_a_first_install_has_no_database_and_succeeds(self, data_dir):
        result = runner.invoke(app, ["backup", "create", "--reason", "install"])
        assert result.exit_code == 0, result.output
        assert "nothing to back up" in " ".join(result.output.split())
        assert not backup_dir(data_dir).exists()

    def test_nothing_written_by_the_user_writes_no_file(self, data_dir):
        _migrated(data_dir / "cos-v2.db").close()
        result = runner.invoke(app, ["backup", "create"])
        assert result.exit_code == 0, result.output
        assert "Nothing to back up" in result.output
        assert list_backups(backup_dir(data_dir)) == []

    def test_create_writes_the_file_and_never_migrates(self, data_dir):
        conn = _migrated(data_dir / "cos-v2.db", up_to=13)
        conn.execute(
            "INSERT INTO projects (project_key, name, instructions, created_at, updated_at)"
            " VALUES ('orchid', 'Orchid', 'Anything about Orchid', 'c', 'u')"
        )
        before = applied_versions(conn)
        conn.close()

        result = runner.invoke(
            app, ["backup", "create", "--reason", "install", "--from-version", "0.1.29"]
        )
        assert result.exit_code == 0, result.output

        (written,) = list_backups(backup_dir(data_dir))
        data = read_snapshot(written)
        assert (data["from_version"], data["reason"], data["schema_version"]) == (
            "0.1.29",
            "install",
            13,
        )
        assert [p["name"] for p in data["projects"] if not p["is_default"]] == ["Orchid"]
        check = connect(data_dir / "cos-v2.db")
        assert applied_versions(check) == before, "a backup must leave the schema alone"
        check.close()

    def test_restore_puts_projects_back_into_a_recreated_database(self, data_dir):
        conn = _migrated(data_dir / "cos-v2.db")
        _with_projects(conn)
        conn.close()
        assert runner.invoke(app, ["backup", "create"]).exit_code == 0
        # `cos`'s startup reads stored settings through a cached per-thread
        # connection; a real process exits and drops it, a test has to.
        close_thread_connection()
        for path in data_dir.glob("cos-v2.db*"):
            path.unlink()

        result = runner.invoke(app, ["backup", "restore"])
        assert result.exit_code == 0, result.output
        assert "projects created: Orchid, Bluefin" in result.output
        assert "run a sync, then restore again" in result.output
        fresh = connect(data_dir / "cos-v2.db")
        assert [p.name for p in ProjectsRepo(fresh).list_all()] == [
            "Orchid",
            "Bluefin",
            "Administrative",
        ]
        fresh.close()

    def test_list(self, data_dir):
        assert "No backups" in runner.invoke(app, ["backup", "list"]).output
        conn = _migrated(data_dir / "cos-v2.db")
        _with_projects(conn)
        conn.close()
        runner.invoke(app, ["backup", "create", "--from-version", "0.1.29"])
        listed = runner.invoke(app, ["backup", "list"])
        assert listed.exit_code == 0 and "0.1.29" in listed.output
