# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The projects HTTP surface, and moving a task between projects.

The rules themselves are the store's (``test_projects_repo``); these check they
arrive over HTTP as the right status with a sentence the UI can show.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from chief_of_staff.api.app import create_app
from chief_of_staff.api.deps import db_dep, settings_dep
from chief_of_staff.config import Settings
from chief_of_staff.storage.db import connect
from chief_of_staff.storage.migrate import migrate
from chief_of_staff.time_utils import isoformat, utc_now

TOKEN = "t" * 43
AUTH = {"Authorization": f"Bearer {TOKEN}"}


@pytest.fixture(autouse=True)
def stored_token(monkeypatch):
    monkeypatch.setattr("chief_of_staff.api.security.current_token", lambda: TOKEN)


@pytest.fixture
def settings(tmp_path):
    return Settings(data_dir=tmp_path, api_port=8765)


@pytest.fixture
def db(tmp_path):
    conn = connect(tmp_path / "cos.db")
    migrate(conn)
    return conn


@pytest.fixture
def client(settings, db):
    app = create_app(settings, with_scheduler=False)
    app.dependency_overrides[db_dep] = lambda: db
    app.dependency_overrides[settings_dep] = lambda: settings
    with TestClient(app, base_url="http://127.0.0.1:8765", headers=AUTH) as test_client:
        yield test_client


def add_task(
    db,
    key: str,
    *,
    project_key: str | None = None,
    status: str = "open",
    locked: int = 0,
    basis: str = "",
) -> None:
    now = isoformat(utc_now())
    db.execute(
        """
        INSERT INTO tasks (task_key, cluster_key, intent, title, detail, priority,
            rank_rationale, created_run, created_at, last_agent_run,
            last_refreshed_at, last_evidence_at, status,
            project_key, project_locked, project_basis)
        VALUES (?, ?, 'reply', 'A task', '', 50, '', 'r0', ?, 'r0', ?, ?, ?, ?, ?, ?)
        """,
        (
            key, f"c-{key}", now, now, now, status,
            project_key, locked, basis,
        ),
    )


def task(db, key: str):
    return db.execute("SELECT * FROM tasks WHERE task_key = ?", (key,)).fetchone()


class TestList:
    def test_a_fresh_install_has_only_administrative(self, client):
        body = client.get("/projects").json()
        assert body["other_open_task_count"] == 0
        assert [p["project_key"] for p in body["projects"]] == ["administrative"]
        admin = body["projects"][0]
        assert admin["name"] == "Administrative"
        assert admin["is_default"] is True
        assert admin["open_task_count"] == 0
        assert admin["created_at"] and admin["updated_at"]

    def test_counts_open_tasks_per_project_and_under_other(self, client, db):
        client.post("/projects", json={"name": "Zeta"})
        client.post("/projects", json={"name": "alpha"})
        add_task(db, "a1", project_key="administrative")
        add_task(db, "a2", project_key="administrative", status="likely_done")
        add_task(db, "a3", project_key="administrative", status="done")
        add_task(db, "z1", project_key="zeta")
        add_task(db, "o1")
        add_task(db, "o2")
        add_task(db, "o3", status="dismissed")

        body = client.get("/projects").json()
        counts = {p["project_key"]: p["open_task_count"] for p in body["projects"]}
        # Precedence order: the user's projects as created, then Administrative.
        assert [p["project_key"] for p in body["projects"]] == ["zeta", "alpha", "administrative"]
        assert [p["position"] for p in body["projects"]][:2] == [1, 2]
        assert counts == {"administrative": 2, "alpha": 0, "zeta": 1}
        assert body["other_open_task_count"] == 2


class TestCreateUpdateDelete:
    def test_create_returns_the_row(self, client):
        r = client.post("/projects", json={"name": "  Hiring  ", "instructions": " Recruiting "})
        assert r.status_code == 200, r.text
        row = r.json()
        assert row["project_key"] == "hiring"
        assert row["name"] == "Hiring"
        assert row["instructions"] == "Recruiting"
        assert row["is_default"] is False
        assert row["open_task_count"] == 0

    def test_instructions_default_to_empty(self, client):
        assert client.post("/projects", json={"name": "Hiring"}).json()["instructions"] == ""

    def test_update_renames_but_keeps_the_key(self, client, db):
        client.post("/projects", json={"name": "Hiring"})
        add_task(db, "h1", project_key="hiring")
        r = client.put("/projects/hiring", json={"name": "Recruiting", "instructions": "x"})
        assert r.status_code == 200, r.text
        row = r.json()
        assert (row["project_key"], row["name"], row["instructions"]) == (
            "hiring", "Recruiting", "x",
        )
        assert row["open_task_count"] == 1

    def test_update_may_keep_its_own_name(self, client):
        client.post("/projects", json={"name": "Hiring"})
        r = client.put("/projects/hiring", json={"name": "HIRING", "instructions": ""})
        assert r.status_code == 200, r.text

    def test_update_unknown_is_404(self, client):
        r = client.put("/projects/nope", json={"name": "X", "instructions": ""})
        assert r.status_code == 404
        assert "nope" in r.json()["detail"]

    def test_delete_unknown_is_404(self, client):
        assert client.post("/projects/nope/delete").status_code == 404

    def test_delete_returns_its_tasks_to_no_project_leaving_the_rest(self, client, db):
        client.post("/projects", json={"name": "Hiring"})
        add_task(db, "h1", project_key="hiring", locked=1, basis="abc")
        add_task(db, "h2", project_key="hiring", status="likely_done", basis="def")
        add_task(db, "h3", project_key="hiring", status="done")
        add_task(db, "a1", project_key="administrative", locked=1, basis="keep")

        r = client.post("/projects/hiring/delete")
        assert r.status_code == 200, r.text
        assert r.json() == {"project_key": "hiring", "tasks_affected": 3}

        for key in ("h1", "h2", "h3"):
            row = task(db, key)
            assert row["project_key"] is None
            assert row["project_locked"] == 0
            assert row["project_basis"] == ""
        assert task(db, "h2")["status"] == "likely_done"
        assert task(db, "h3")["status"] == "done"
        untouched = task(db, "a1")
        assert (untouched["project_key"], untouched["project_locked"]) == ("administrative", 1)
        assert untouched["project_basis"] == "keep"

        body = client.get("/projects").json()
        assert [p["project_key"] for p in body["projects"]] == ["administrative"]
        assert body["other_open_task_count"] == 2


class TestAdministrativeIsProtected:
    def test_rename_is_409(self, client):
        r = client.put("/projects/administrative", json={"name": "Admin", "instructions": ""})
        assert r.status_code == 409
        assert "Administrative" in r.json()["detail"]

    def test_reinstruct_is_409(self, client):
        r = client.put(
            "/projects/administrative", json={"name": "Administrative", "instructions": "x"}
        )
        assert r.status_code == 409

    def test_delete_is_409(self, client):
        assert client.post("/projects/administrative/delete").status_code == 409
        assert client.get("/projects").json()["projects"][0]["project_key"] == "administrative"


class TestNameRules:
    @pytest.mark.parametrize(
        "name",
        ["Unfiled", " unfiled ", "UNFILED", "", "   ", "x" * 61, "administrative", "HIRING"],
    )
    def test_create_refuses(self, client, name):
        client.post("/projects", json={"name": "Hiring"})
        r = client.post("/projects", json={"name": name})
        assert r.status_code == 422, r.text
        detail = r.json()["detail"]
        assert isinstance(detail, str) and detail

    def test_sixty_characters_is_fine(self, client):
        assert client.post("/projects", json={"name": "x" * 60}).status_code == 200

    @pytest.mark.parametrize("name", ["Unfiled", " unfiled ", "", "x" * 61, "Budget"])
    def test_update_refuses(self, client, name):
        client.post("/projects", json={"name": "Hiring"})
        client.post("/projects", json={"name": "Budget"})
        r = client.put("/projects/hiring", json={"name": name, "instructions": ""})
        assert r.status_code == 422, r.text
        assert isinstance(r.json()["detail"], str)

    def test_unfiled_names_the_reason(self, client):
        detail = client.post("/projects", json={"name": "Unfiled"}).json()["detail"]
        assert "reserved" in detail


class TestMovingATask:
    def test_edit_moves_and_locks(self, client, db):
        client.post("/projects", json={"name": "Hiring"})
        add_task(db, "t1")
        r = client.post("/tasks/t1/edit", json={"field": "project_key", "value": "hiring"})
        assert r.status_code == 200, r.text
        row = r.json()["task"]
        assert row["project_key"] == "hiring"
        assert row["project_locked"] is True
        assert task(db, "t1")["project_locked"] == 1

    @pytest.mark.parametrize("value", ["unfiled", "Unfiled", "other", "nope", 3])
    def test_edit_to_anything_but_a_project_is_422(self, client, db, value):
        add_task(db, "t1", project_key="administrative")
        r = client.post("/tasks/t1/edit", json={"field": "project_key", "value": value})
        assert r.status_code == 422, r.text
        assert isinstance(r.json()["detail"], str)
        row = task(db, "t1")
        assert (row["project_key"], row["project_locked"]) == ("administrative", 0)

    def test_edit_to_unfiled_is_an_explicit_locked_move(self, client, db):
        add_task(db, "t1", project_key="administrative")
        r = client.post("/tasks/t1/edit", json={"field": "project_key", "value": None})
        assert r.status_code == 200, r.text
        assert (r.json()["task"]["project_key"], r.json()["task"]["project_locked"]) == (
            None,
            True,
        )
        row = task(db, "t1")
        assert (row["project_key"], row["project_locked"]) == (None, 1)

    def test_edit_unknown_task_is_404(self, client):
        r = client.post(
            "/tasks/nope/edit", json={"field": "project_key", "value": "administrative"}
        )
        assert r.status_code == 404

    def test_unlock_hands_it_back_to_the_model(self, client, db):
        client.post("/projects", json={"name": "Hiring"})
        add_task(db, "t1", project_key="hiring", basis="abc")
        moved = client.post(
            "/tasks/t1/edit", json={"field": "project_key", "value": "administrative"}
        )
        assert moved.json()["task"]["project_key"] == "administrative"
        r = client.post("/tasks/t1/unlock", json={"field": "project_key"})
        assert r.status_code == 200, r.text
        row = r.json()["task"]
        assert row["project_locked"] is False
        assert row["project_key"] == "hiring"
        assert task(db, "t1")["project_basis"] == ""

    def test_task_lists_carry_the_project(self, client, db):
        add_task(db, "t1", project_key="administrative", locked=1)
        add_task(db, "t2")
        rows = {r["task_key"]: r for r in client.get("/tasks").json()}
        assert (rows["t1"]["project_key"], rows["t1"]["project_locked"]) == (
            "administrative", True,
        )
        assert (rows["t2"]["project_key"], rows["t2"]["project_locked"]) == (None, False)


class TestReorder:
    def test_reorder_sets_precedence_and_keeps_administrative_last(self, client):
        for name in ("Aurora", "Beacon", "Cobalt"):
            client.post("/projects", json={"name": name})
        r = client.post("/projects/reorder", json={"project_keys": ["cobalt", "aurora", "beacon"]})
        assert r.status_code == 200
        order = [p["project_key"] for p in r.json()["projects"]]
        assert order == ["cobalt", "aurora", "beacon", "administrative"]
        assert [p["project_key"] for p in client.get("/projects").json()["projects"]] == order

    @pytest.mark.parametrize(
        "keys",
        [["aurora"], ["aurora", "beacon", "beacon"], ["aurora", "beacon", "administrative"],
         ["aurora", "beacon", "ghost"]],
    )
    def test_an_incomplete_or_wrong_order_is_refused(self, client, keys):
        client.post("/projects", json={"name": "Aurora"})
        client.post("/projects", json={"name": "Beacon"})
        r = client.post("/projects/reorder", json={"project_keys": keys})
        assert r.status_code == 422
        assert isinstance(r.json()["detail"], str)

    def test_a_project_called_reorder_is_still_editable(self, client):
        assert client.post("/projects", json={"name": "Reorder"}).json()["project_key"] == "reorder"
        r = client.put("/projects/reorder", json={"name": "Reorder", "instructions": "x"})
        assert r.status_code == 200 and r.json()["instructions"] == "x"
