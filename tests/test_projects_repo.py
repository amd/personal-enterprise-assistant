# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Projects (#22): the store, its name rules, and how a task carries a project.

The rules are tested here, at the repository, because that is where they are
enforced -- the routes only translate the exceptions into 409/422.
"""

from __future__ import annotations

import sqlite3

import pytest

from chief_of_staff.briefing.extract import Candidate, Intent
from chief_of_staff.storage.db import connect
from chief_of_staff.storage.migrate import migrate
from chief_of_staff.storage.projects_repo import (
    ADMINISTRATIVE,
    ProjectCodeError,
    ProjectNameError,
    ProjectNotFound,
    ProjectOrderError,
    ProjectProtected,
    ProjectsRepo,
    project_basis,
    slugify,
)
from chief_of_staff.storage.tasks_repo import (
    DONE,
    LIKELY_DONE,
    TasksRepo,
    task_key,
)

CLUSTER = "jira:ORCH-1"
ITEMS = ("jira:issue:ORCH-1",)


@pytest.fixture
def conn(tmp_path):
    db = connect(tmp_path / "cos.db")
    migrate(db)
    db.execute(
        """
        INSERT INTO items (item_key, source, kind, external_id, cluster_key, title,
                           content_hash, first_seen_run, last_seen_run, last_seen_at)
        VALUES ('jira:issue:ORCH-1', 'jira', 'issue', 'ORCH-1', ?, 't', 'h',
                'r0', 'r0', '2026-09-24T00:00:00Z')
        """,
        (CLUSTER,),
    )
    return db


@pytest.fixture
def projects(conn):
    return ProjectsRepo(conn)


@pytest.fixture
def tasks(conn):
    return TasksRepo(conn)


def _task(tasks: TasksRepo, intent: Intent = Intent.REPLY) -> str:
    tasks.upsert_many(
        [Candidate(cluster_key=CLUSTER, intent=intent, title="t", why="w", item_keys=ITEMS)],
        run_id="r1",
    )
    return task_key(CLUSTER, intent)


class TestAdministrative:
    def test_a_fresh_install_has_exactly_administrative(self, projects):
        listed = projects.list_all()
        assert [p.project_key for p in listed] == [ADMINISTRATIVE]
        assert listed[0].name == "Administrative"
        assert listed[0].is_default
        assert "timesheets" in listed[0].instructions

    def test_it_cannot_be_renamed(self, projects):
        with pytest.raises(ProjectProtected):
            projects.update(ADMINISTRATIVE, "Admin", "x")

    def test_it_cannot_be_re_instructed(self, projects):
        with pytest.raises(ProjectProtected):
            projects.update(ADMINISTRATIVE, "Administrative", "something else")

    def test_it_cannot_be_deleted(self, projects):
        with pytest.raises(ProjectProtected):
            projects.delete(ADMINISTRATIVE)
        assert projects.exists(ADMINISTRATIVE)


class TestNameRules:
    def test_the_stored_name_is_trimmed(self, projects):
        assert projects.create("  Lemonade  ", "agents").name == "Lemonade"

    def test_key_is_a_slug_of_the_title(self, projects):
        assert projects.create("Lemonade SDK!").project_key == "lemonade-sdk"

    @pytest.mark.parametrize("name", ["", "   ", "x" * 61])
    def test_empty_or_long_names_are_refused(self, projects, name):
        with pytest.raises(ProjectNameError):
            projects.create(name)

    def test_sixty_characters_is_allowed(self, projects):
        assert projects.create("x" * 60)

    @pytest.mark.parametrize("name", ["Unfiled", " unfiled ", "UNFILED"])
    def test_unfiled_is_reserved(self, projects, name):
        with pytest.raises(ProjectNameError, match="reserved"):
            projects.create(name)

    @pytest.mark.parametrize("name", ["lemonade", " Lemonade ", "LEMONADE"])
    def test_duplicates_are_refused_case_insensitively(self, projects, name):
        projects.create("Lemonade")
        with pytest.raises(ProjectNameError, match="already exists"):
            projects.create(name)

    def test_administrative_is_a_taken_name(self, projects):
        with pytest.raises(ProjectNameError):
            projects.create("administrative")

    def test_renaming_to_unfiled_is_refused(self, projects):
        key = projects.create("Lemonade").project_key
        with pytest.raises(ProjectNameError):
            projects.update(key, "unfiled")

    def test_renaming_to_its_own_name_is_fine(self, projects):
        key = projects.create("Lemonade").project_key
        assert projects.update(key, " lemonade ", "new").name == "lemonade"

    def test_rename_keeps_the_key(self, projects):
        key = projects.create("Lemonade").project_key
        assert projects.update(key, "Lemonade Server").project_key == key

    def test_project_handles_are_unique_and_stable(self, tmp_path, monkeypatch):
        choices = iter("D4G8H5J6H5J6M8K7T1237K2M")
        monkeypatch.setattr("secrets.choice", lambda _: next(choices))
        db = connect(tmp_path / "handles.db")
        migrate(db)
        projects = ProjectsRepo(db)
        assert projects.get(ADMINISTRATIVE).handle == "D4G8"
        first = projects.create("Planning", code="M8K7")
        second = projects.create("Publishing")
        assert second.handle == "7K2M"
        assert projects.update(second.project_key, "Published").handle == second.handle
        with pytest.raises(ProjectCodeError):
            projects.update(first.project_key, first.name, code="7k2m")

    def test_project_code_survives_a_rename_and_can_be_configured(self, projects):
        project = projects.create("Dashboard", code="D")
        assert project.code == "D"

        renamed = projects.update(project.project_key, "Release dashboard", code=None)
        assert renamed.code == "D"

        changed = projects.update(project.project_key, "Release dashboard", code="R")
        assert changed.code == "R"

    def test_deleted_project_code_can_be_reused_without_reusing_project_identity(self, projects):
        first = projects.create("Dashboard", code="D")
        projects.delete(first.project_key)

        replacement = projects.create("Dashboard", code="D")
        assert replacement.project_key != first.project_key
        assert replacement.code == "D"

    def test_colliding_slugs_get_a_suffix(self, projects):
        assert projects.create("Lemonade!").project_key == "lemonade"
        assert projects.create("Lemonade?").project_key == "lemonade-2"

    def test_a_title_with_no_slug_characters_still_gets_a_key(self):
        assert slugify("!!!") == "project"

    def test_update_of_a_missing_project(self, projects):
        with pytest.raises(ProjectNotFound):
            projects.update("nope", "x")


class TestTaskProject:
    def test_a_new_task_has_no_project(self, tasks):
        row = tasks.get(_task(tasks))
        assert row["project_key"] is None
        assert row["project_locked"] == 0
        assert row["project_basis"] == ""

    def test_editing_the_project_locks_it(self, tasks, projects):
        key = _task(tasks)
        lemonade = projects.create("Lemonade").project_key
        assert tasks.edit(key, "project_key", lemonade)
        row = tasks.get(key)
        assert (row["project_key"], row["project_locked"]) == (lemonade, 1)

    @pytest.mark.parametrize("value", ["", "unfiled", "other", "nope"])
    def test_editing_to_a_non_project_is_refused(self, tasks, value):
        key = _task(tasks)
        with pytest.raises(ValueError):
            tasks.edit(key, "project_key", value)

    def test_explicit_move_to_unfiled_locks_the_assignment(self, tasks, projects):
        key = _task(tasks)
        tasks.assign_project(key, ADMINISTRATIVE, "basis")

        assert tasks.edit(key, "project_key", None)
        row = tasks.get(key)
        assert (row["project_key"], row["project_locked"]) == (None, 1)
        assert not tasks.assign_project(key, ADMINISTRATIVE, "new-basis")


class TestTaskHandles:
    def test_upgrade_randomizes_only_sequential_ids_and_preserves_chat_refs(
        self, tmp_path, monkeypatch
    ):
        import json
        from shutil import copyfile

        from chief_of_staff.agent.tools.read import build_read_tools
        from chief_of_staff.storage.migrate import MIGRATIONS_DIR

        db = connect(tmp_path / "upgrade.db")
        for path in MIGRATIONS_DIR.glob("*.sql"):
            if int(path.name[:3]) < 30:
                copyfile(path, tmp_path / path.name)
        migrate(db, tmp_path)
        tasks = TasksRepo(db)
        for key, handle in [("first", "T001"), ("second", "B957"), ("third", None)]:
            db.execute(
                """INSERT INTO tasks (task_key, cluster_key, intent, title, handle,
                                      created_run, created_at, last_agent_run, last_refreshed_at,
                                      last_evidence_at)
                   VALUES (?, ?, 'do', 'Example', ?, 'r', 'now', 'r', 'now', 'now')""",
                (task_key(key, Intent.DO), key, handle),
            )
            if handle:
                db.execute(
                    "INSERT INTO task_handle_registry VALUES (?, ?)",
                    (handle, task_key(key, Intent.DO)),
                )
        candidates = iter(["T001", "B957", "R841", "G357"])
        monkeypatch.setattr(
            TasksRepo, "_handle_candidate", staticmethod(lambda _: next(candidates))
        )
        key = task_key("first", Intent.DO)
        migrate(db)
        assert tasks.get(key)["handle"] == "R841"
        assert tasks.get_by_handle("t001")["task_key"] == key
        assert tasks.get_by_handle("B957")["task_key"] == task_key("second", Intent.DO)
        assert tasks.get_by_handle("G357")["task_key"] == task_key("third", Intent.DO)
        get_task = next(t for t in build_read_tools(db) if t.name == "get_task")
        assert json.loads(get_task.invoke({"task_key": "T001"}))["handle"] == "R841"
        db.execute("DELETE FROM tasks WHERE task_key = ?", (key,))
        tasks.upsert_many([Candidate("first", Intent.DO, "First")], run_id="again")
        assert tasks.get(key)["handle"] == "R841"

    def test_new_tasks_get_a_stable_case_insensitive_handle(self, tasks):
        key = _task(tasks)
        row = tasks.get(key)
        assert row is not None
        assert row["handle"]
        assert tasks.get_by_handle(str(row["handle"]).lower())["task_key"] == key

        _task(tasks)
        assert tasks.get(key)["handle"] == row["handle"]

    def test_a_returning_task_keeps_its_original_handle(self, tasks):
        key = _task(tasks)
        handle = tasks.get(key)["handle"]
        tasks.conn.execute("DELETE FROM tasks WHERE task_key = ?", (key,))

        _task(tasks)
        assert tasks.get(key)["handle"] == handle

    def test_collision_growth_keeps_the_letter_and_number_shape(self, tasks, monkeypatch):
        for attempt in range(32):
            tasks.conn.execute(
                "INSERT INTO task_handle_registry (handle, task_key) VALUES (?, ?)",
                (f"A{attempt:03d}", f"retired-{attempt}"),
            )

        monkeypatch.setattr(
            TasksRepo,
            "_handle_candidate",
            staticmethod(lambda attempt: f"A{attempt:03d}" if attempt < 32 else "B0000"),
        )
        key = _task(tasks)
        assert tasks.get(key)["handle"] == "B0000"

    def test_a_lock_wins_over_the_model(self, tasks, projects):
        key = _task(tasks)
        lemonade = projects.create("Lemonade").project_key
        tasks.edit(key, "project_key", lemonade)
        assert not tasks.assign_project(key, ADMINISTRATIVE, "b")
        assert tasks.get(key)["project_key"] == lemonade

    def test_resync_does_not_touch_the_project(self, tasks, projects):
        key = _task(tasks)
        tasks.assign_project(key, ADMINISTRATIVE, "basis")
        _task(tasks)
        row = tasks.get(key)
        assert (row["project_key"], row["project_basis"]) == (ADMINISTRATIVE, "basis")

    def test_unlock_clears_the_basis_so_the_next_sync_reassigns(self, tasks, projects):
        key = _task(tasks)
        digest = projects.digest()
        basis = project_basis(tasks.get(key)["evidence_hash"], digest)
        tasks.assign_project(key, ADMINISTRATIVE, basis)
        assert tasks.due_for_association(digest) == []
        tasks.edit(key, "project_key", ADMINISTRATIVE)
        tasks.unlock(key, "project_key")
        row = tasks.get(key)
        assert row["project_locked"] == 0
        assert [r["task_key"] for r in tasks.due_for_association(digest)] == [key]

    @pytest.mark.parametrize("delete_original", [False, True])
    def test_unlock_restores_automatic_project_after_multiple_moves(
        self, tasks, projects, delete_original
    ):
        key = _task(tasks)
        original = projects.create("Original").project_key
        other = projects.create("Other project").project_key
        tasks.assign_project(key, original, "basis")
        tasks.edit(key, "project_key", ADMINISTRATIVE)
        tasks.edit(key, "project_key", other)
        if delete_original:
            projects.delete(original)
        for _ in range(2):
            tasks.unlock(key, "project_key")
            assert tasks.get(key)["project_key"] == (None if delete_original else original)


class TestDueForAssociation:
    def test_every_open_task_is_due_at_first(self, tasks, projects):
        key = _task(tasks)
        assert [r["task_key"] for r in tasks.due_for_association(projects.digest())] == [key]

    def test_nothing_is_due_once_stamped(self, tasks, projects):
        key = _task(tasks)
        digest = projects.digest()
        tasks.assign_project(key, None, project_basis(tasks.get(key)["evidence_hash"], digest))
        assert tasks.due_for_association(digest) == []

    def test_a_project_change_makes_it_due_again(self, tasks, projects):
        key = _task(tasks)
        digest = projects.digest()
        tasks.assign_project(key, None, project_basis(tasks.get(key)["evidence_hash"], digest))
        projects.create("Lemonade", "agents")
        assert len(tasks.due_for_association(projects.digest())) == 1

    def test_locked_and_closed_tasks_are_not_due(self, tasks, projects):
        key = _task(tasks)
        done = _task(tasks, Intent.REVIEW)
        tasks.set_status(done, DONE)
        tasks.edit(key, "project_key", ADMINISTRATIVE)
        assert tasks.due_for_association(projects.digest()) == []


class TestDelete:
    def test_tasks_go_back_to_unfiled_unlocked_and_due(self, tasks, projects):
        key = _task(tasks)
        lemonade = projects.create("Lemonade").project_key
        tasks.edit(key, "project_key", lemonade)
        tasks.set_status(key, LIKELY_DONE)
        completed_at = tasks.get(key)["completed_at"]

        assert projects.delete(lemonade) == 1

        row = tasks.get(key)
        assert row["project_key"] is None
        assert row["project_locked"] == 0
        assert row["project_basis"] == ""
        assert row["status"] == LIKELY_DONE
        assert row["completed_at"] == completed_at
        assert not projects.exists(lemonade)

    def test_open_task_counts(self, tasks, projects):
        a = _task(tasks)
        _task(tasks, Intent.REVIEW)
        tasks.assign_project(a, ADMINISTRATIVE, "b")
        per_project, other = projects.open_task_counts()
        assert per_project == {ADMINISTRATIVE: 1}
        assert other == 1


def test_a_task_cannot_point_at_a_missing_project(conn):
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            """
            INSERT INTO tasks (task_key, cluster_key, intent, title, created_run, created_at,
                               last_agent_run, last_refreshed_at, last_evidence_at, project_key)
            VALUES ('k', 'c', 'reply', 't', 'r', 'x', 'r', 'x', 'x', 'ghost')
            """
        )


class TestPrecedence:
    def test_new_projects_go_to_the_bottom_and_administrative_is_last(self, projects):
        projects.create("Zeta")
        projects.create("Alpha")
        assert [p.project_key for p in projects.list_all()] == ["zeta", "alpha", ADMINISTRATIVE]

    def test_reorder(self, projects):
        for name in ("Aurora", "Beacon"):
            projects.create(name)
        projects.reorder(["beacon", "aurora"])
        assert [p.project_key for p in projects.list_all()] == ["beacon", "aurora", ADMINISTRATIVE]

    @pytest.mark.parametrize(
        "keys",
        [[], ["aurora"], ["aurora", "aurora", "beacon"], ["aurora", "beacon", ADMINISTRATIVE]],
    )
    def test_a_partial_order_is_refused(self, projects, keys):
        projects.create("Aurora")
        projects.create("Beacon")
        with pytest.raises(ProjectOrderError):
            projects.reorder(keys)

    def test_reordering_makes_tasks_due_again(self, tasks, projects):
        projects.create("Aurora")
        projects.create("Beacon")
        key = _task(tasks)
        digest = projects.digest()
        tasks.assign_project(key, None, project_basis(tasks.get(key)["evidence_hash"], digest))
        assert tasks.due_for_association(digest) == []
        projects.reorder(["beacon", "aurora"])
        assert len(tasks.due_for_association(projects.digest())) == 1
