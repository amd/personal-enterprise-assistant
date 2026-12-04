# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""scripts/projects_snapshot.py: projects survive a recreated database (#22)."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

from chief_of_staff.briefing.extract import Candidate, Intent
from chief_of_staff.storage.db import connect
from chief_of_staff.storage.migrate import migrate
from chief_of_staff.storage.projects_repo import ADMINISTRATIVE, ProjectsRepo
from chief_of_staff.storage.tasks_repo import TasksRepo, task_key

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "projects_snapshot.py"
_spec = importlib.util.spec_from_file_location("projects_snapshot", SCRIPT)
assert _spec and _spec.loader
snap = importlib.util.module_from_spec(_spec)
sys.modules["projects_snapshot"] = snap
_spec.loader.exec_module(snap)

CLUSTERS = ("jira:ORCH-1", "jira:ORCH-2")


def _db(path: Path):
    conn = connect(path)
    migrate(conn)
    return conn


def _sync(conn) -> list[str]:
    """What a sync does to the task table: the same clusters give the same keys."""
    tasks = TasksRepo(conn)
    keys = []
    for cluster in CLUSTERS:
        item = cluster.replace("jira:", "jira:issue:")
        conn.execute(
            """
            INSERT OR IGNORE INTO items (item_key, source, kind, external_id, cluster_key, title,
                               content_hash, first_seen_run, last_seen_run, last_seen_at)
            VALUES (?, 'jira', 'issue', ?, ?, 't', 'h', 'r0', 'r0', '2026-11-06T00:00:00Z')
            """,
            (item, cluster, cluster),
        )
        tasks.upsert_many(
            [Candidate(cluster, Intent.DO, f"Task {cluster}", "why", (item,))], run_id="r1"
        )
        keys.append(task_key(cluster, Intent.DO))
    return keys


@pytest.fixture
def original(tmp_path):
    conn = _db(tmp_path / "before" / "cos-v2.db")
    projects = ProjectsRepo(conn)
    projects.create("Bluefin", "Anything about Bluefin")
    projects.create("Orchid", "Anything about Orchid, also written Orkid")
    projects.reorder(["orchid", "bluefin"])
    keys = _sync(conn)
    TasksRepo(conn).edit(keys[0], "project_key", "bluefin")
    TasksRepo(conn).assign_project(keys[1], "orchid", "model-basis")
    return conn


def test_a_snapshot_holds_projects_in_order_and_only_manual_moves(original, tmp_path):
    data = snap.take_snapshot(original)
    users = [p for p in data["projects"] if not p["is_default"]]
    assert [p["project_key"] for p in users] == ["orchid", "bluefin"]
    assert users[0]["instructions"] == "Anything about Orchid, also written Orkid"
    assert [(m["task_key"], m["project_key"]) for m in data["moves"]] == [
        (task_key(CLUSTERS[0], Intent.DO), "bluefin")
    ]
    path = snap.write_snapshot(data, tmp_path / "s.json")
    assert json.loads(path.read_text(encoding="utf-8"))["format"] == snap.FORMAT


def test_round_trip_through_a_recreated_database(original, tmp_path):
    data = snap.take_snapshot(original)
    fresh = _db(tmp_path / "after" / "cos-v2.db")

    first = snap.restore_snapshot(fresh, data)
    assert sorted(first.created) == ["Bluefin", "Orchid"]
    assert first.moves_missing_task == 1

    listed = ProjectsRepo(fresh).list_all()
    assert [p.project_key for p in listed] == ["orchid", "bluefin", ADMINISTRATIVE]
    assert listed[0].instructions == "Anything about Orchid, also written Orkid"

    keys = _sync(fresh)
    second = snap.restore_snapshot(fresh, data)
    assert second.moves_restored == 1 and second.moves_missing_task == 0
    assert sorted(second.updated) == ["Bluefin", "Orchid"]
    row = TasksRepo(fresh).get(keys[0])
    assert (row["project_key"], row["project_locked"]) == ("bluefin", 1)
    # The model's assignment was not saved; the next sync recomputes it.
    assert TasksRepo(fresh).get(keys[1])["project_key"] is None

    third = snap.restore_snapshot(fresh, data)
    assert third.moves_restored == 0 and third.moves_unchanged == 1


def test_a_dry_run_changes_nothing(original, tmp_path):
    fresh = _db(tmp_path / "after" / "cos-v2.db")
    report = snap.restore_snapshot(fresh, snap.take_snapshot(original), dry_run=True)
    assert sorted(report.created) == ["Bluefin", "Orchid"]
    assert [p.project_key for p in ProjectsRepo(fresh).list_all()] == [ADMINISTRATIVE]


def test_a_title_taken_by_another_project_is_skipped(original, tmp_path):
    fresh = _db(tmp_path / "after" / "cos-v2.db")
    # The same title under a different key: titles are unique, so it is skipped.
    ProjectsRepo(fresh).create("orchid")
    fresh.execute("UPDATE projects SET project_key = 'orchid-x' WHERE project_key = 'orchid'")
    report = snap.restore_snapshot(fresh, snap.take_snapshot(original))
    assert report.created == ["Bluefin"]
    assert report.skipped and report.skipped[0].startswith("Orchid")


def test_administrative_is_never_rewritten(original, tmp_path):
    data = snap.take_snapshot(original)
    for p in data["projects"]:
        if p["project_key"] == ADMINISTRATIVE:
            p["instructions"] = "tampered"
    fresh = _db(tmp_path / "after" / "cos-v2.db")
    snap.restore_snapshot(fresh, data)
    admin = ProjectsRepo(fresh).get(ADMINISTRATIVE)
    assert admin is not None and admin.instructions != "tampered"


def test_the_cli_backs_up_and_restores(original, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(snap, "SNAPSHOT_DIR", tmp_path / "snaps")
    db_path = tmp_path / "before" / "cos-v2.db"
    assert snap.main(["--db", str(db_path), "backup"]) == 0
    assert "2 project(s) and 1 manual move(s)" in capsys.readouterr().out
    newest = snap.newest_snapshot(tmp_path / "snaps")
    assert newest is not None

    fresh = tmp_path / "after" / "cos-v2.db"
    _db(fresh).close()
    monkeypatch.setattr(snap, "newest_snapshot", lambda directory=None: newest)
    assert snap.main(["--db", str(fresh), "restore"]) == 0
    out = capsys.readouterr().out
    assert "projects created: Bluefin, Orchid" in out or "projects created: Orchid, Bluefin" in out
    assert "run a sync, then restore again" in out
