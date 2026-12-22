# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""What the API does once a caller is through the door.

``TestApprovalsOverHttp`` is the important class. The calendar gate's
guarantees were tested directly in ``test_calendar_gate``; these check they
survive the transport -- that a refusal arrives as a refusal rather than a 500,
that approving and applying stay separate, and that a rejected proposal cannot
be applied through an endpoint just because it is a different door to the same
room.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Literal

import pytest
from fastapi.testclient import TestClient
from freezegun import freeze_time

from chief_of_staff.api.app import create_app
from chief_of_staff.api.deps import db_dep, gate_dep, settings_dep
from chief_of_staff.briefing.extract import Candidate, Intent
from chief_of_staff.calendar.args import Action
from chief_of_staff.calendar.gate import CalendarGate
from chief_of_staff.config import Settings
from chief_of_staff.connectors.base import Item
from chief_of_staff.storage.db import connect
from chief_of_staff.storage.items_repo import ItemsRepo
from chief_of_staff.storage.migrate import migrate
from chief_of_staff.storage.org_chain_repo import OrgChainRepo
from chief_of_staff.storage.tasks_repo import DONE, TasksRepo, task_key
from chief_of_staff.time_utils import isoformat, local_now, utc_now

TOKEN = "t" * 43
ME = "me@example.com"
MINE = "AAMkEventMine01"
TASK = "t" * 32
SOON = utc_now() + timedelta(days=1)
AUTH = {"Authorization": f"Bearer {TOKEN}"}


class FakeGraph:
    def __init__(self, fail: Exception | None = None):
        self.calls: list[tuple[str, str, object]] = []
        self._fail = fail

    def request(self, method, path, *, params=None, json_body=None, extra_headers=None):
        self.calls.append((method, path, json_body))
        if method == "GET":
            if path == "/me/calendarView":
                return {"value": []}
            return {
                "id": MINE, "isOrganizer": True, "subject": "Design review",
                "organizer": {"emailAddress": {"address": ME}},
                "start": {"dateTime": isoformat(SOON), "timeZone": "UTC"},
                "end": {"dateTime": isoformat(SOON + timedelta(hours=1)), "timeZone": "UTC"},
                "attendees": [{"emailAddress": {"address": "colleague@example.com"}}],
            }
        if self._fail:
            raise self._fail
        return {"id": "AAMkCreated0001"}

    def get(self, path, **kwargs):
        return self.request("GET", path, **kwargs)

    def me(self):
        return {"mail": ME}

    @property
    def writes(self):
        return [c for c in self.calls if c[0] != "GET"]


@pytest.fixture(autouse=True)
def stored_token(monkeypatch):
    monkeypatch.setattr(
        "chief_of_staff.api.security.current_token", lambda: TOKEN
    )


@pytest.fixture
def settings(tmp_path):
    return Settings(data_dir=tmp_path, api_port=8765, approval_ttl_hours=24)


@pytest.fixture
def db(tmp_path):
    conn = connect(tmp_path / "cos.db")
    migrate(conn)
    conn.execute(
        """
        INSERT INTO items (item_key, source, kind, external_id, cluster_key, title,
            body, author, content_hash, first_seen_run, last_seen_run, last_seen_at,
            occurs_at, ends_at, signals_json, raw_json)
        VALUES (?, 'outlook_calendar','event',?,?,'Design review','Agenda',
                'me@example.com','h','r0','r0',?,?,?,?,?)
        """,
        (
            f"outlook_calendar:event:{MINE}", MINE, f"calendar:{MINE}",
            isoformat(utc_now()), isoformat(SOON), isoformat(SOON + timedelta(hours=1)),
            json.dumps({"i_authored": True}),
            json.dumps({"attendees": ["colleague@example.com"], "is_cancelled": False}),
        ),
    )
    conn.execute(
        """
        INSERT INTO tasks (task_key, cluster_key, intent, title, detail, priority,
            rank_rationale, created_run, created_at, last_agent_run,
            last_refreshed_at, last_evidence_at)
        VALUES (?, 'c1', 'reply', 'Answer Dana', 'He asked twice', 80,
                'manager, awaiting you', 'r0', ?, 'r0', ?, ?)
        """,
        (TASK, isoformat(utc_now()), isoformat(utc_now()), isoformat(utc_now())),
    )
    return conn


@pytest.fixture
def graph():
    return FakeGraph()


@pytest.fixture
def gate(db, settings, graph):
    return CalendarGate(db, client=graph, settings=settings, me=ME)


@pytest.fixture
def client(settings, db, gate):
    app = create_app(settings, with_scheduler=False)
    app.dependency_overrides[db_dep] = lambda: db
    app.dependency_overrides[settings_dep] = lambda: settings
    app.dependency_overrides[gate_dep] = lambda: gate
    with TestClient(app, base_url="http://127.0.0.1:8765") as test_client:
        yield test_client


def propose(gate, action=Action.CANCEL, payload=None):
    return gate.propose(
        action,
        payload or {"event_id": MINE},
        thread_id="thread-1",
        batch_id="batch-1",
    )


class TestSupportLogs:
    url = "/support/logs/export"

    def test_desktop_action_restricts_payload(self, client, monkeypatch):
        recorded = []
        monkeypatch.setattr(
            "chief_of_staff.api.routes.system.record",
            lambda event, **data: recorded.append((event, data)),
        )
        url = "/internal/desktop-action"
        body = dict(action="open_log", request_id="a" * 32, outcome="timeout", duration_ms=5000)
        assert client.post(url, json=body).status_code == 401
        for bad in (
            {"action": "private"}, {"request_id": "secret"}, {"outcome": "private"},
            {"section": "sensitive"},
        ):
            assert client.post(url, json={**body, **bad}, headers=AUTH).status_code == 422
        assert client.post(url, json={**body, "path": "private"}, headers=AUTH).status_code == 204
        assert recorded == [("desktop.action", body)]

    def test_authenticated_snapshots(self, client, settings, tmp_path, monkeypatch):
        assert client.post(self.url).status_code == 401
        downloads = tmp_path / "Downloads"
        downloads.mkdir()
        monkeypatch.setattr("chief_of_staff.api.routes.system._downloads", lambda: downloads)
        settings.log_dir.mkdir(exist_ok=True)
        stamp = utc_now().strftime("%Y-%m-%d %H:%M:%S,000Z")
        for suffix, label in [(".1", "previous"), ("", "current")]:
            (settings.log_dir / f"cos.log{suffix}").write_text(f"{stamp} INFO    test: {label}\n")
        (settings.log_dir / "diagnostics.log").write_text("private")
        first = Path(client.post(self.url, headers=AUTH).json()["path"])
        with (settings.log_dir / "cos.log").open("a") as active:
            active.write(f"{stamp} INFO    test: next sync\n")
        assert "next sync" not in first.read_text()
        paths = {first, Path(client.post(self.url, headers=AUTH).json()["path"])}
        assert list(downloads.iterdir()) == [first]
        assert paths == {downloads / "Chief-of-Staff-support.log"}
        for path in paths:
            assert path.parent == downloads
            assert path.read_text().splitlines() == [
                f"{stamp} INFO    test: previous", f"{stamp} INFO    test: current",
                f"{stamp} INFO    test: next sync",
            ]

    def test_empty_and_write_failure(self, client, settings, tmp_path, monkeypatch):
        monkeypatch.setattr(
            "chief_of_staff.api.routes.system._downloads", lambda: tmp_path / "missing"
        )
        empty = client.post(self.url, headers=AUTH)
        assert empty.status_code == 404
        assert "24 hours" in empty.text
        settings.log_dir.mkdir(exist_ok=True)
        stamp = utc_now().strftime("%Y-%m-%d %H:%M:%S,000Z")
        (settings.log_dir / "cos.log").write_text(f"{stamp} INFO    test: current\n")
        failure = client.post(self.url, headers=AUTH)
        assert failure.status_code == 500
        assert "missing" not in failure.text


class TestApprovalsOverHttp:
    def test_pending_proposals_are_listed_with_a_rendered_preview(self, client, gate):
        propose(gate)
        rows = client.get("/approvals", headers=AUTH).json()
        assert len(rows) == 1
        assert "cannot be undone" in rows[0]["preview"]["warnings"][0]
        assert "Notifies" in rows[0]["text"]

    def test_the_expiry_is_reported_and_is_the_enforced_one(self, client, gate):
        proposal = propose(gate)
        body = client.get(f"/approvals/{proposal.proposal_id}", headers=AUTH).json()
        assert body["expires_at"] > body["created_at"]

    def test_approving_does_not_write(self, client, gate, graph):
        """Approve and apply are separate, so a UI can show 'applying...'."""
        proposal = propose(gate)
        response = client.post(
            f"/approvals/{proposal.proposal_id}/approve", headers=AUTH, json={}
        )
        assert response.status_code == 200
        assert response.json()["status"] == "approved"
        assert graph.writes == []

    def test_applying_writes_once(self, client, gate, graph):
        proposal = propose(gate)
        client.post(f"/approvals/{proposal.proposal_id}/approve", headers=AUTH, json={})
        body = client.post(
            f"/approvals/{proposal.proposal_id}/apply", headers=AUTH
        ).json()
        assert body["status"] == "applied"
        assert len(graph.writes) == 1

    def test_applying_an_unapproved_proposal_is_a_conflict_not_a_crash(
        self, client, gate, graph
    ):
        proposal = propose(gate)
        response = client.post(f"/approvals/{proposal.proposal_id}/apply", headers=AUTH)
        assert response.status_code == 409
        assert graph.writes == []

    def test_a_rejected_proposal_cannot_be_applied(self, client, gate, graph):
        proposal = propose(gate)
        client.post(f"/approvals/{proposal.proposal_id}/reject", headers=AUTH)
        assert (
            client.post(
                f"/approvals/{proposal.proposal_id}/apply", headers=AUTH
            ).status_code
            == 409
        )
        assert graph.writes == []

    def test_applying_twice_writes_once(self, client, gate, graph):
        proposal = propose(gate)
        client.post(f"/approvals/{proposal.proposal_id}/approve", headers=AUTH, json={})
        client.post(f"/approvals/{proposal.proposal_id}/apply", headers=AUTH)
        second = client.post(f"/approvals/{proposal.proposal_id}/apply", headers=AUTH)
        assert second.status_code == 409
        assert len(graph.writes) == 1

    def test_an_unknown_proposal_is_a_404(self, client):
        assert client.get("/approvals/prop-nope", headers=AUTH).status_code == 404

    def test_editing_at_approval_reprices_the_preview(self, client, gate):
        proposal = propose(
            gate,
            Action.UPDATE,
            {"event_id": MINE, "subject": "Design review"},
        )
        body = client.post(
            f"/approvals/{proposal.proposal_id}/approve",
            headers=AUTH,
            json={"edits": {"event_id": MINE, "subject": "Design review (30m)"}},
        ).json()
        assert body["status"] == "edited"
        assert "30m" in body["text"]

    def test_invalid_edits_are_422_not_500(self, client, gate):
        proposal = propose(gate)
        response = client.post(
            f"/approvals/{proposal.proposal_id}/approve",
            headers=AUTH,
            json={"edits": {"event_id": "nope"}},
        )
        assert response.status_code == 422

    def test_an_edit_naming_a_predicate_is_refused(self, client, gate):
        """The no-selector rule holds through the transport too."""
        proposal = propose(gate)
        response = client.post(
            f"/approvals/{proposal.proposal_id}/approve",
            headers=AUTH,
            json={"edits": {"event_id": MINE, "when": "today"}},
        )
        assert response.status_code == 422
        assert "more than one event" in response.json()["detail"]

    def test_a_graph_failure_is_a_502_and_is_recorded(self, settings, db):
        graph = FakeGraph(fail=RuntimeError("Graph said no"))
        gate = CalendarGate(db, client=graph, settings=settings, me=ME)
        app = create_app(settings, with_scheduler=False)
        app.dependency_overrides[db_dep] = lambda: db
        app.dependency_overrides[settings_dep] = lambda: settings
        app.dependency_overrides[gate_dep] = lambda: gate
        with TestClient(app, base_url="http://127.0.0.1:8765") as client:
            proposal = propose(gate)
            client.post(
                f"/approvals/{proposal.proposal_id}/approve", headers=AUTH, json={}
            )
            response = client.post(
                f"/approvals/{proposal.proposal_id}/apply", headers=AUTH
            )
        assert response.status_code == 502
        assert gate.proposals.get(proposal.proposal_id).status == "failed"


class TestTasksOverHttp:
    def test_task_detail_carries_relevant_saved_notes(self, client, db):
        from chief_of_staff.storage.notes_repo import NotesRepo
        from chief_of_staff.storage.projects_repo import ProjectsRepo

        project = ProjectsRepo(db).create("Dashboard")
        db.execute(
            "UPDATE tasks SET project_key = ? WHERE task_key = ?", (project.project_key, TASK)
        )
        notes = NotesRepo(db)
        notes.upsert("personal", "", "preference", "Prefer Thursday reviews", "chat:1")
        notes.upsert("project", project.project_key, "decision", "Ship after sign-off", "mail:1")
        notes.upsert("task", TASK, "action_items", "Verify the release candidate", "mail:2")

        body = client.get(f"/tasks/{TASK}", headers=AUTH).json()
        assert {(note["scope"], note["topic"]) for note in body["notes"]} == {
            ("personal", "preference"),
            ("project", "decision"),
            ("task", "action_items"),
        }

    def test_task_comments_are_independent_and_deletion_checks_the_version(self, client, db):
        from chief_of_staff.storage.notes_repo import NotesRepo

        url = f"/tasks/{TASK}/notes"
        repo = NotesRepo(db)
        original = repo.upsert("task", TASK, "context", "Keep this")
        for bad in ("  ", "x" * 1201):
            assert client.post(url, headers=AUTH, json={"content": bad}).status_code == 422
        for n in range(9):
            response = client.post(url, headers=AUTH, json={"content": f"Line {n}\nSecond line"})
            assert response.status_code == 201
        notes = client.get(f"/tasks/{TASK}", headers=AUTH).json()["notes"]
        assert len(notes) == 10
        comment = response.json()
        assert comment["scope"] == "task" and comment["topic"] == "comment"
        assert comment["content"] == "Line 8\nSecond line"
        remove = f"{url}/{comment['id']}"
        params = {"updated_at": comment["updated_at"]}
        updated = client.put(url, headers=AUTH, json={**comment, "content": "Corrected"}).json()
        assert client.delete(remove, headers=AUTH, params=params).status_code == 409
        params = {"updated_at": updated["updated_at"]}
        assert client.delete(remove, headers=AUTH, params=params).status_code == 204
        assert client.delete(remove, headers=AUTH, params=params).status_code == 404
        remaining = client.get(f"/tasks/{TASK}", headers=AUTH).json()["notes"]
        assert len(remaining) == 9 and any(n["id"] == original.id for n in remaining)

    def test_remove_only_current_shared_note_and_ignore_replayed_source(self, client, db):
        from chief_of_staff.storage.notes_repo import NotesRepo
        from chief_of_staff.storage.projects_repo import ProjectsRepo

        key = ProjectsRepo(db).create("Planning").project_key
        repo = NotesRepo(db)
        args = ("project", key, "context", "Old plan", "mail:1", "2026-01-01T00:00:00Z")
        note = repo.upsert(*args)
        url = f"/tasks/{TASK}/notes/{note.id}"
        params = {"updated_at": note.updated_at}
        assert client.delete(url, headers=AUTH, params=params).status_code == 404
        db.execute("UPDATE tasks SET project_key = ? WHERE task_key = ?", (key, TASK))
        assert client.delete(url, headers=AUTH, params=params).status_code == 204
        repo.upsert(*args)
        assert repo.for_scope("project", key) == []

    def test_user_can_correct_a_current_task_note(self, client, db):
        from chief_of_staff.storage.notes_repo import NotesRepo

        original = NotesRepo(db).upsert(
            "task", TASK, "deadline", "Finish on Wednesday", "mail:1", "2026-12-10T00:00:00Z"
        )

        response = client.put(
            f"/tasks/{TASK}/notes",
            headers=AUTH,
            json={
                "id": original.id,
                "content": "Finish on Thursday",
                "updated_at": original.updated_at,
            },
        )

        assert response.status_code == 200
        first = response.json()
        assert first["content"] == "Finish on Thursday"
        assert first["source_ref"] == "user (based on mail:1)"
        assert first["id"] == original.id
        assert first["updated_at"] > original.updated_at
        again = client.put(
            f"/tasks/{TASK}/notes",
            headers=AUTH,
            json={
                "id": original.id,
                "content": "Finish on Thursday\nConfirm the handoff.",
                "updated_at": first["updated_at"],
            },
        )
        assert again.status_code == 200
        assert again.json()["content"] == "Finish on Thursday\nConfirm the handoff."
        assert again.json()["updated_at"] > first["updated_at"]
        saved = NotesRepo(db).for_scope("task", TASK)[0]
        assert saved.content == "Finish on Thursday\nConfirm the handoff."
        assert saved.source_ref == "user (based on mail:1)"

    def test_note_correction_rejects_a_stale_task_or_project_note(self, client, db):
        from chief_of_staff.storage.notes_repo import NotesRepo
        from chief_of_staff.storage.projects_repo import ProjectsRepo

        notes = NotesRepo(db)
        original = notes.upsert("task", TASK, "deadline", "Finish on Wednesday", "mail:1")
        edited = client.put(
            f"/tasks/{TASK}/notes",
            headers=AUTH,
            json={
                "id": original.id,
                "content": "Finish on Thursday",
                "updated_at": original.updated_at,
            },
        ).json()
        stale = client.put(
            f"/tasks/{TASK}/notes",
            headers=AUTH,
            json={
                "id": original.id,
                "content": "Finish on Friday",
                "updated_at": original.updated_at,
            },
        )
        assert stale.status_code == 409

        old_project = ProjectsRepo(db).create("Old project")
        new_project = ProjectsRepo(db).create("New project")
        db.execute(
            "UPDATE tasks SET project_key = ? WHERE task_key = ?", (old_project.project_key, TASK)
        )
        stale_project_note = notes.upsert(
            "project", old_project.project_key, "deadline", "Old date", "mail:2"
        )
        db.execute(
            "UPDATE tasks SET project_key = ? WHERE task_key = ?", (new_project.project_key, TASK)
        )
        unavailable = client.put(
            f"/tasks/{TASK}/notes",
            headers=AUTH,
            json={
                "id": stale_project_note.id,
                "content": "Wrong task",
                "updated_at": stale_project_note.updated_at,
            },
        )
        assert unavailable.status_code == 404
        assert edited["id"] == original.id

    @staticmethod
    def _add_task(db, key: str, *, priority: int = 50, status: str = "open") -> None:
        now = isoformat(utc_now())
        db.execute(
            """
            INSERT INTO tasks (task_key, cluster_key, intent, title, detail, priority,
                rank_rationale, status, created_run, created_at, last_agent_run,
                last_refreshed_at, last_evidence_at)
            VALUES (?, ?, 'reply', ?, '', ?, '', ?, 'r0', ?, 'r0', ?, ?)
            """,
            (key, f"cluster-{key}", key, priority, status, now, now, now),
        )

    @staticmethod
    def _add_source(
        db,
        task_key: str,
        item_key: str,
        *,
        created_at: str | None,
        occurs_at: str | None = None,
    ) -> None:
        db.execute(
            """
            INSERT INTO items (item_key, source, kind, external_id, cluster_key, title,
                body, content_hash, first_seen_run, last_seen_run, last_seen_at,
                created_at, occurs_at)
            VALUES (?, 'test', 'message', ?, ?, ?, '', ?, 'r0', 'r0', ?, ?, ?)
            """,
            (
                item_key,
                item_key,
                f"cluster-{task_key}",
                item_key,
                f"hash-{item_key}",
                isoformat(utc_now()),
                created_at,
                occurs_at,
            ),
        )
        db.execute(
            "INSERT INTO task_evidence (task_key, item_key, first_run, last_run)"
            " VALUES (?, ?, 'r0', 'r0')",
            (task_key, item_key),
        )

    def test_tasks_are_listed_highest_priority_first(self, client):
        rows = client.get("/tasks", headers=AUTH).json()
        assert rows[0]["title"] == "Answer Dana"

    @freeze_time("2026-12-14T12:00:00Z")
    def test_task_age_uses_the_earliest_source_and_keeps_undated_tasks(self, client, db):
        """A newer reply and a repeat sighting cannot replace the request's age."""
        now = datetime(2026, 12, 14, 12, tzinfo=UTC)
        old, cutoff, recent, undated, same_second = (
            "age-old",
            "age-cutoff",
            "age-recent",
            "age-unknown",
            "age-same-second",
        )
        for key in (old, cutoff, recent, undated, same_second):
            self._add_task(db, key)

        self._add_source(
            db,
            old,
            "age-old-request",
            created_at=isoformat(now - timedelta(days=6)),
        )
        # A reply and a resync happen today. Neither is the request's origin.
        self._add_source(db, old, "age-old-reply", created_at=isoformat(now))
        db.execute(
            "UPDATE items SET last_seen_at = ? WHERE item_key = 'age-old-request'",
            (isoformat(now),),
        )
        self._add_source(
            db,
            cutoff,
            "age-cutoff-request",
            created_at=isoformat(now - timedelta(days=5)),
        )
        self._add_source(
            db,
            recent,
            "age-recent-request",
            created_at=isoformat(now - timedelta(days=2)),
        )
        # A calendar slot is not evidence of when its invitation was created.
        self._add_source(
            db,
            undated,
            "age-unknown-request",
            created_at=None,
            occurs_at=isoformat(now - timedelta(days=20)),
        )
        # `...00.100000Z` sorts before `...00Z` as text, even though it is later.
        self._add_source(
            db,
            same_second,
            "age-same-second-later",
            created_at="2026-12-08T12:00:00.100000Z",
        )
        self._add_source(
            db,
            same_second,
            "age-same-second-earlier",
            created_at="2026-12-08T12:00:00Z",
        )

        # A completed task survives a real source and task resync while its
        # age continues to come from the original item.
        completed_cluster = "cluster-age-completed"
        completed_item = Item(
            source="test",
            kind="message",
            external_id="age-completed-source",
            title="age-completed-source",
            created_at=now - timedelta(days=6),
        )
        items = ItemsRepo(db)
        items.upsert_many(
            [completed_item],
            cluster_keys={completed_item.item_key: completed_cluster},
            run_id="initial",
        )
        candidate = Candidate(
            cluster_key=completed_cluster,
            intent=Intent.REPLY,
            title="age-completed",
            why="requested",
            item_keys=(completed_item.item_key,),
        )
        tasks = TasksRepo(db)
        tasks.upsert_many([candidate], run_id="initial")
        completed = task_key(completed_cluster, Intent.REPLY)
        assert tasks.set_status(completed, DONE)
        before = tasks.get(completed)
        assert before is not None
        before_status = (before["status"], before["completed_at"])
        before_history = [dict(row) for row in tasks.history_for(completed)]
        items.upsert_many(
            [completed_item],
            cluster_keys={completed_item.item_key: completed_cluster},
            run_id="repeat",
        )
        tasks.upsert_many([candidate], run_id="repeat")

        rows = {row["task_key"]: row for row in client.get("/tasks?limit=200", headers=AUTH).json()}
        assert rows[old]["first_seen_at"] == "2026-12-08T12:00:00Z"
        assert rows[undated]["first_seen_at"] is None
        assert rows[same_second]["first_seen_at"] == "2026-12-08T12:00:00Z"

        filtered = {
            row["task_key"]
            for row in client.get("/tasks?max_age_days=5&limit=200", headers=AUTH).json()
        }
        assert {cutoff, recent, undated} <= filtered
        assert old not in filtered

        # Omitting the age limit is the All time selection.
        restored = {
            row["task_key"] for row in client.get("/tasks?limit=200", headers=AUTH).json()
        }
        assert {old, cutoff, recent, undated, same_second} <= restored

        done_filtered = {
            row["task_key"]
            for row in client.get(
                "/tasks?status_filter=done&max_age_days=5&limit=200", headers=AUTH
            ).json()
        }
        assert completed not in done_filtered
        done_all_time = {
            row["task_key"]
            for row in client.get("/tasks?status_filter=done&limit=200", headers=AUTH).json()
        }
        assert completed in done_all_time
        after = tasks.get(completed)
        assert after is not None
        assert (after["status"], after["completed_at"]) == before_status
        assert [dict(row) for row in tasks.history_for(completed)] == before_history

    @freeze_time("2026-12-14T12:00:00Z")
    def test_task_age_comparison_keeps_the_exact_cutoff_and_normalizes_offsets(self, client, db):
        now = datetime(2026, 12, 14, 12, tzinfo=UTC)
        exact, older = "age-exact", "age-older"
        for key in (exact, older):
            self._add_task(db, key, status="done")

        # This is exactly five days before ``now`` despite its -05:00 offset.
        self._add_source(db, exact, "age-exact-source", created_at="2026-12-09T07:00:00-05:00")
        self._add_source(
            db,
            older,
            "age-older-source",
            created_at=isoformat(now - timedelta(days=5, microseconds=1)),
        )

        rows = client.get(
            "/tasks?status_filter=done&max_age_days=5&limit=200", headers=AUTH
        ).json()
        assert [row["task_key"] for row in rows] == [exact]
        assert rows[0]["first_seen_at"] == "2026-12-09T12:00:00Z"

    @freeze_time("2026-12-14T12:00:00Z")
    def test_task_age_ignores_malformed_dates_and_filters_before_the_limit(self, client, db):
        now = datetime(2026, 12, 14, 12, tzinfo=UTC)
        old_high, old_next, eligible_high, eligible_next, malformed = (
            "age-old-high",
            "age-old-next",
            "age-eligible-high",
            "age-eligible-next",
            "age-malformed",
        )
        for key, priority in (
            (old_high, 99),
            (old_next, 98),
            (eligible_high, 97),
            (eligible_next, 96),
            (malformed, 95),
        ):
            self._add_task(db, key, priority=priority, status="done")

        for key in (old_high, old_next):
            self._add_source(
                db, key, f"{key}-source", created_at=isoformat(now - timedelta(days=6))
            )
        for key in (eligible_high, eligible_next):
            self._add_source(
                db, key, f"{key}-source", created_at=isoformat(now - timedelta(days=2))
            )
        self._add_source(db, malformed, "age-malformed-a", created_at="not a timestamp")
        self._add_source(db, malformed, "age-malformed-b", created_at="  ")
        # This parses until converting its offset to UTC underflows year 1.
        self._add_source(
            db, malformed, "age-malformed-c", created_at="0001-01-01T00:00:00+14:00"
        )

        limited = client.get(
            "/tasks?status_filter=done&max_age_days=5&limit=2", headers=AUTH
        ).json()
        assert [row["task_key"] for row in limited] == [eligible_high, eligible_next]

        all_rows = {
            row["task_key"]: row
            for row in client.get("/tasks?status_filter=done&limit=200", headers=AUTH).json()
        }
        assert {old_high, old_next, eligible_high, eligible_next, malformed} <= all_rows.keys()
        assert all_rows[malformed]["first_seen_at"] is None
        assert client.get("/tasks?max_age_days=0", headers=AUTH).status_code == 422

    def test_a_listed_task_carries_where_it_came_from(self, client, db):
        """A title is not identifying: three separate threads legitimately
        produce three "Respond to Jeremy's message" rows, and what tells them
        apart is the source and what was actually said."""
        db.execute(
            """
            INSERT INTO items (item_key, source, kind, external_id, cluster_key, title,
                body, author, url, content_hash, first_seen_run, last_seen_run, last_seen_at)
            VALUES ('teams:message:m9','teams','message','m9','c1','Chat with Okoye, Sam',
                    'I need so much help with Lemonade','Okoye, Sam','https://teams/x',
                    'h','r0','r0','2026-09-24T00:00:00Z')
            """
        )
        db.execute(
            "INSERT INTO task_evidence (task_key, item_key, first_run, last_run)"
            " VALUES (?, 'teams:message:m9', 'r0', 'r0')",
            (TASK,),
        )
        context = client.get("/tasks", headers=AUTH).json()[0]["context"]
        assert context["source"] == "teams"
        assert context["author"] == "Okoye, Sam"
        assert "Lemonade" in context["snippet"]
        assert context["url"] == "https://teams/x"

    def test_a_task_with_no_surviving_evidence_has_no_context(self, client):
        """The link table cascades on item delete, so this is reachable --
        and a missing source must read as absent, not as an empty string."""
        assert client.get("/tasks", headers=AUTH).json()[0]["context"] is None

    def test_a_task_carries_its_evidence_and_history(self, client):
        body = client.get(f"/tasks/{TASK}", headers=AUTH).json()
        assert set(body) == {
            "task", "evidence", "history", "signals", "chain", "review", "notes",
        }

    def test_the_list_says_which_rows_have_a_review(self, client):
        """A flag, not the review. Without it no row can mark itself and the
        reviews sit unfindable behind expanding rows at random -- which is
        exactly how the first cut of this shipped."""
        assert all(row["has_review"] == 0 for row in client.get("/tasks", headers=AUTH).json())

    def test_a_task_that_is_not_a_pull_request_has_no_review(self, client):
        """Null, not an empty review. Most review-intent tasks are documents
        and mails with no code to read, and a blank review block in the UI
        reads as something that failed rather than something not applicable."""
        assert client.get(f"/tasks/{TASK}", headers=AUTH).json()["review"] is None

    def test_a_task_with_nobody_in_the_chain_says_so(self, client):
        """Null, not an invented relation. Most tasks come from outside the
        reporting chain and the row must not imply otherwise."""
        assert client.get(f"/tasks/{TASK}", headers=AUTH).json()["chain"] is None

    def test_task_names_the_relationship_for_its_evidence_account(self, client, db):
        directory = OrgChainRepo(db)
        directory.replace([(ME, "Legacy Manager", 1, "manager")])
        directory.replace([(ME, "Account Peer", 2, "peer")], namespace="account/one")
        item_key = f"outlook_calendar:event:{MINE}"
        db.execute(
            "INSERT INTO task_evidence(task_key,item_key,first_run,last_run) VALUES(?,?,'r','r')",
            (TASK, item_key),
        )

        def chain():
            return client.get(f"/tasks/{TASK}", headers=AUTH).json()["chain"]

        assert chain()["name"] == "Legacy Manager"
        for namespace, expected in [("account/one", "Account Peer"), ("account/two", None)]:
            db.execute(
                "UPDATE items SET raw_json=json_set(raw_json,'$.cos_namespace',?) WHERE item_key=?",
                (namespace, item_key),
            )
            member = chain()
            assert (member["name"] if member else None) == expected

    def test_completing_a_task_sticks(self, client):
        client.post(
            f"/tasks/{TASK}/status", headers=AUTH, json={"status": "done"}
        )
        assert client.get(f"/tasks/{TASK}", headers=AUTH).json()["task"]["status"] == "done"

    def test_an_unknown_status_is_422(self, client):
        response = client.post(
            f"/tasks/{TASK}/status", headers=AUTH, json={"status": "banana"}
        )
        assert response.status_code == 422

    def test_editing_locks_the_field(self, client):
        client.post(
            f"/tasks/{TASK}/edit", headers=AUTH, json={"field": "title", "value": "Mine"}
        )
        task = client.get(f"/tasks/{TASK}", headers=AUTH).json()["task"]
        assert task["title"] == "Mine"
        assert task["title_locked"] == 1

    def test_only_editable_fields_are_accepted(self, client):
        """`status` is user-owned but goes through its own route; `priority`
        is editable. Anything else would let the API write a column the
        resync statement owns."""
        response = client.post(
            f"/tasks/{TASK}/edit",
            headers=AUTH,
            json={"field": "evidence_hash", "value": "x"},
        )
        assert response.status_code == 422

    def test_unlocking_hands_the_field_back(self, client):
        client.post(
            f"/tasks/{TASK}/edit", headers=AUTH, json={"field": "title", "value": "Mine"}
        )
        client.post(f"/tasks/{TASK}/unlock", headers=AUTH, json={"field": "title"})
        assert client.get(f"/tasks/{TASK}", headers=AUTH).json()["task"]["title_locked"] == 0

    def test_a_missing_task_is_a_404(self, client):
        assert client.get("/tasks/nope", headers=AUTH).status_code == 404

    def test_a_task_handle_resolves_case_insensitively_for_read_and_edits(self, client, db):
        db.execute("UPDATE tasks SET handle = 'D078' WHERE task_key = ?", (TASK,))
        db.execute(
            "INSERT INTO task_handle_registry (handle, task_key) VALUES ('D078', ?)", (TASK,)
        )

        assert client.get("/tasks/d078", headers=AUTH).json()["task"]["task_key"] == TASK
        changed = client.post("/tasks/D078/status", headers=AUTH, json={"status": "done"})
        assert changed.status_code == 200
        assert changed.json()["task"]["task_key"] == TASK


class TestStatusAndBriefing:
    def test_no_briefing_yet_is_a_404_with_advice(self, client):
        response = client.get("/briefing", headers=AUTH)
        assert response.status_code == 404
        assert "sync" in response.json()["detail"].lower()

    def test_running_identity_is_authenticated_and_optional(self, client, monkeypatch):
        monkeypatch.setattr("getpass.getuser", lambda: "sample-user")
        assert client.get("/status", headers=AUTH).json()["running_as"] == "sample-user"
        assert "running_as" not in client.get("/health").json()

        def unavailable():
            raise OSError

        monkeypatch.setattr("getpass.getuser", unavailable)
        assert client.get("/status", headers=AUTH).json()["running_as"] is None

    def test_status_reports_what_the_ui_needs(self, client):
        body = client.get("/status", headers=AUTH).json()
        assert body["counts"]["tasks"] == 1
        assert body["scheduler_running"] is False
        assert "briefing_due" in body

    def test_status_reports_how_much_of_the_store_is_searchable(self, client):
        """How far behind the semantic index is, which the event stream cannot
        answer.

        `index_batch_limit` is 500, so a first install of ~1,100 items is
        indexed over about three passes -- and between them no sync is
        running, the live stage log is empty, and the index is still most of
        the way behind. That gap is precisely when a new user is trying the
        product out and getting thin answers, so it needs a signal that
        outlives a run.
        """
        body = client.get("/status", headers=AUTH).json()
        assert set(body["index"]) == {"embedded", "total", "model", "batch_limit", "on_sync"}
        assert body["index"]["total"] >= body["index"]["embedded"] >= 0

    def test_status_reports_configured_index_batch_policy(self, client, settings):
        settings.index_batch_limit = 123
        settings.index_on_sync = False
        index = client.get("/status", headers=AUTH).json()["index"]
        assert index["batch_limit"] == 123
        assert index["on_sync"] is False

    def test_status_reports_whether_a_sync_is_in_flight(self, client):
        """The Resync button's "busy" state has to survive a page reload, which
        SSE cannot do -- a fresh mount has no event history. `sync_running` is
        the field it polls for that, so its shape and its idle value both
        matter: a key that is missing, or a truthy non-bool, would make the
        button either always spin or never notice a real run.
        """
        body = client.get("/status", headers=AUTH).json()
        assert "sync_running" in body
        assert isinstance(body["sync_running"], bool)
        assert body["sync_running"] is False

    def test_status_sync_running_reads_the_real_lock(self, client):
        """`sync_running` must report the process-wide lock itself, not a
        second boolean that merely tries to track it -- two independently
        maintained flags drift, silently, the first time one update path is
        missed. `service_status` is declared `def` (not `async def`), so
        FastAPI runs it in the anyio threadpool -- a different thread from
        this test body -- which is exactly why holding the lock here and
        reading it from the request proves the endpoint looked at the one
        true lock rather than a thread-local copy of it.
        """
        from chief_of_staff.scheduler import jobs

        with jobs._running:
            body = client.get("/status", headers=AUTH).json()
            assert body["sync_running"] is True
        body = client.get("/status", headers=AUTH).json()
        assert body["sync_running"] is False

    def test_sync_progress_serves_the_kept_snapshot(self, client):
        from chief_of_staff.storage import stage_log

        stage_log.clear_progress()
        assert client.get("/sync/progress", headers=AUTH).json() is None

        log = stage_log.StageLog(run_id="run-mid")
        with log.span("fetch"):
            pass
        body = client.get("/sync/progress", headers=AUTH).json()
        assert body["run_id"] == "run-mid"
        assert [s["stage"] for s in body["stages"]] == ["fetch"]
        stage_log.clear_progress()

    def test_sources_are_reported_for_explaining_a_thin_briefing(self, client):
        body = client.get("/sources", headers=AUTH).json()
        assert "sources" in body and "briefing_hour" in body

    def test_sources_carries_each_connectors_own_health(self, client, db):
        """A failed source is flagged while the others keep contributing, so
        the per-source row is what makes a thin briefing explainable rather
        than mysterious."""
        db.execute(
            "INSERT INTO source_state (source, consecutive_failures, last_error) "
            "VALUES ('jira', 3, 'token expired')"
        )
        [jira] = [s for s in client.get("/sources", headers=AUTH).json()["sources"]]
        assert jira["source"] == "jira"
        assert jira["consecutive_failures"] == 3
        assert jira["last_error"] == "token expired"

    @pytest.mark.parametrize(("error", "message"), [
        ("OneNote discovery failed: Not signed in.", "not connected"),
        ("AuthError: Not signed in.", "not connected"),
        ("AuthError: Graph returned 401: HTTP 503", "not connected"),
        ("UpstreamError: graph HTTP 503: token expired", "unavailable. We'll try again next sync."),
        ("sharedWithMe failed: graph HTTP 504: timeout", "unavailable. We'll try again next sync."),
        ("graph HTTP 429: token expired", "rate limited"),
        ("graph HTTP 500: credential expired", "the service had an error"),
    ])
    def test_account_health_uses_safe_sync_errors(self, client, db, error, message):
        db.execute(
            "INSERT INTO source_state (source, consecutive_failures, last_error) "
            "VALUES ('account/work/id/hash/onenote', 1, ?)", (error,),
        )
        [row] = client.get("/sources", headers=AUTH).json()["sources"]
        assert row["last_error"] == message
        assert db.execute("SELECT last_error FROM source_state").fetchone()[0] == error

    def test_runs_come_back_newest_first(self, client, db):
        stamps = (("r-old", "2026-09-01T07:00:00Z"), ("r-new", "2026-09-29T07:00:00Z"))
        for run_id, started in stamps:
            db.execute(
                "INSERT INTO runs (run_id, trigger, started_at, outcome, "
                "window_start, window_end, lookback_hours) "
                "VALUES (?, 'schedule', ?, 'ok', ?, ?, 24)",
                (run_id, started, started, started),
            )
        runs = client.get("/runs", headers=AUTH).json()
        assert [r["run_id"] for r in runs] == ["r-new", "r-old"]

    def test_the_runs_limit_is_clamped(self, client):
        """The caller supplies this; a huge one must not become a huge query."""
        assert client.get("/runs?limit=100000", headers=AUTH).status_code == 200


class TestTaskLocks:
    """Editing a field locks it so the agent stops overwriting it, and
    unlocking hands it back. These columns are user-owned and no resync
    statement names them, which is why an edit survives every later briefing.
    """

    def test_editing_sets_the_lock(self, client):
        body = client.post(
            f"/tasks/{TASK}/edit", headers=AUTH, json={"field": "title", "value": "Mine"}
        ).json()
        assert body["task"]["title"] == "Mine"
        assert body["task"]["title_locked"] == 1

    def test_unlocking_clears_it(self, client):
        client.post(
            f"/tasks/{TASK}/edit", headers=AUTH, json={"field": "title", "value": "Mine"}
        )
        body = client.post(
            f"/tasks/{TASK}/unlock", headers=AUTH, json={"field": "title"}
        ).json()
        assert body["task"]["title_locked"] == 0
        # Unlocking hands the field back to the agent; it does not revert it.
        assert body["task"]["title"] == "Mine"

    def test_an_unknown_field_is_refused(self, client):
        response = client.post(
            f"/tasks/{TASK}/unlock", headers=AUTH, json={"field": "task_key"}
        )
        assert response.status_code == 422

    def test_unlocking_a_missing_task_is_404(self, client):
        response = client.post(
            f"/tasks/{'z' * 32}/unlock", headers=AUTH, json={"field": "title"}
        )
        assert response.status_code == 404


THEIRS = "AAMkEventTheirs1"
# Within the connector's own 14-day fetch horizon, so it is a realistic row
# to find in the store -- unlike something 30 days out, which the connector
# would never have fetched in the first place.
WITHIN_WINDOW = SOON + timedelta(days=10)
# Past the horizon. Included only to prove the route excludes it; nothing
# this far out would actually exist in a real database.
BEYOND_WINDOW = SOON + timedelta(days=20)


class TestCalendarOverHttp:
    def _seed(
        self,
        db,
        event_id: str,
        *,
        when,
        organized: bool,
        cancelled: bool,
        ends: datetime | Literal["same"] | None = "same",
    ) -> None:
        ends_at = None if ends is None else (when + timedelta(hours=1) if ends == "same" else ends)
        db.execute(
            """
            INSERT INTO items (item_key, source, kind, external_id, cluster_key, title,
                body, author, content_hash, first_seen_run, last_seen_run, last_seen_at,
                occurs_at, ends_at, signals_json, raw_json)
            VALUES (?, 'outlook_calendar','event',?,?,?,'',
                    'someone@example.com','h','r0','r0',?,?,?,?,?)
            """,
            (
                f"outlook_calendar:event:{event_id}", event_id, f"calendar:{event_id}",
                "Canceled: Old Sync" if cancelled else "Second event",
                isoformat(utc_now()), isoformat(when),
                isoformat(ends_at) if ends_at is not None else None,
                json.dumps({"i_authored": organized, "is_recent": False}),
                json.dumps({"attendees": [], "is_cancelled": cancelled, "conflicts_with": []}),
            ),
        )

    def test_events_in_the_window_are_listed(self, client, db):
        self._seed(db, THEIRS, when=WITHIN_WINDOW, organized=False, cancelled=False)
        rows = client.get("/calendar/events", headers=AUTH).json()
        ids = {r["event_id"] for r in rows}
        assert MINE in ids and THEIRS in ids
        assert len({r["handle"] for r in rows if r["handle"].startswith("ME")}) == len(rows)

    def test_an_event_in_progress_right_now_is_still_listed(self, client, db):
        """A meeting that started ten minutes ago and runs for another twenty
        must still show as busy -- a day view built on this list would
        otherwise draw the current slot as free while you're sitting in it."""
        self._seed(
            db, THEIRS,
            when=utc_now() - timedelta(minutes=10),
            organized=False, cancelled=False,
        )
        rows = client.get("/calendar/events", headers=AUTH).json()
        assert THEIRS in {r["event_id"] for r in rows}

    def test_an_event_that_already_ended_today_is_still_listed(self, client, db, settings):
        """The panel draws a 24-hour clock face whose hours above the
        now-line are today's completed meetings, so the read must not filter
        by end time."""
        now = utc_now()
        day_start = local_now(settings.timezone).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        # The end is pinned to the past rather than derived from the start:
        # deriving it (ends = when + 1h) makes this an *in-progress* fixture in
        # the first hour of the local day, and the test would then pass with the
        # dropped `ends_at >= now` clause restored.
        ended_at = now - timedelta(minutes=1)
        started_at = max(day_start, now - timedelta(hours=3))
        if started_at >= ended_at:
            pytest.skip("runs inside the first minute of the local day")
        self._seed(db, THEIRS, when=started_at, organized=False, cancelled=False, ends=ended_at)
        rows = client.get("/calendar/events", headers=AUTH).json()
        assert THEIRS in {r["event_id"] for r in rows}

    def test_a_finished_event_with_no_end_time_started_earlier_today_is_listed(
        self, client, db, settings
    ):
        day_start = local_now(settings.timezone).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        finished = max(day_start, utc_now() - timedelta(hours=3))
        self._seed(db, THEIRS, when=finished, organized=False, cancelled=False, ends=None)
        rows = client.get("/calendar/events", headers=AUTH).json()
        assert THEIRS in {r["event_id"] for r in rows}

    def test_an_event_from_yesterday_is_excluded(self, client, db, settings):
        """Proves the start-of-today floor still holds -- this did not
        become "show everything"."""
        day_start = local_now(settings.timezone).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        self._seed(
            db, THEIRS, when=day_start - timedelta(hours=1), organized=False, cancelled=False
        )
        rows = client.get("/calendar/events", headers=AUTH).json()
        assert THEIRS not in {r["event_id"] for r in rows}

    def test_events_past_the_addressable_horizon_are_excluded(self, client, db):
        """Nothing the connector would not have fetched shows up here either --
        the display set and the gate's containment set are the same set."""
        self._seed(db, THEIRS, when=BEYOND_WINDOW, organized=False, cancelled=False)
        rows = client.get("/calendar/events", headers=AUTH).json()
        assert THEIRS not in {r["event_id"] for r in rows}

    def test_a_narrower_window_can_be_requested(self, client, db):
        self._seed(db, THEIRS, when=WITHIN_WINDOW, organized=False, cancelled=False)
        rows = client.get("/calendar/events?days=1", headers=AUTH).json()
        ids = {r["event_id"] for r in rows}
        assert THEIRS not in ids, "ten days out is past a one-day request"

    def test_the_requested_window_cannot_exceed_the_addressable_one(self, client, db):
        """A caller cannot ask past the horizon the gate itself honours."""
        self._seed(db, THEIRS, when=BEYOND_WINDOW, organized=False, cancelled=False)
        rows = client.get("/calendar/events?days=9999", headers=AUTH).json()
        assert THEIRS not in {r["event_id"] for r in rows}

    def test_organizer_and_cancellation_flags_are_exposed(self, client, db):
        self._seed(db, THEIRS, when=WITHIN_WINDOW, organized=False, cancelled=True)
        rows = {r["event_id"]: r for r in client.get("/calendar/events", headers=AUTH).json()}
        assert rows[MINE]["you_organize_it"] is True
        assert rows[MINE]["is_cancelled"] is False
        assert rows[THEIRS]["you_organize_it"] is False
        assert rows[THEIRS]["is_cancelled"] is True

    def test_events_are_ordered_by_start_time(self, client, db):
        self._seed(db, THEIRS, when=WITHIN_WINDOW, organized=False, cancelled=False)
        rows = client.get("/calendar/events", headers=AUTH).json()
        starts = [r["starts_at"] for r in rows]
        assert starts == sorted(starts)

    def test_requires_a_token(self, client):
        assert client.get("/calendar/events").status_code == 401

    def test_all_day_is_exposed_so_the_agenda_need_not_guess(self, client, db):
        """An OOO block's duration looks nothing like a real meeting's; the
        connector already knows which is which, so the route reports it
        rather than making the UI infer it from start/end timing."""
        db.execute(
            """
            INSERT INTO items (item_key, source, kind, external_id, cluster_key, title,
                body, author, content_hash, first_seen_run, last_seen_run, last_seen_at,
                occurs_at, ends_at, signals_json, raw_json)
            VALUES (?, 'outlook_calendar','event',?,?,'BenC OOO: PTO','',
                    'sender@example.com','h','r0','r0',?,?,?,?,?)
            """,
            (
                f"outlook_calendar:event:{THEIRS}", THEIRS, f"calendar:{THEIRS}",
                isoformat(utc_now()), isoformat(WITHIN_WINDOW), isoformat(WITHIN_WINDOW),
                json.dumps({"i_authored": False, "is_recent": False}),
                json.dumps({"attendees": [], "is_cancelled": False, "is_all_day": True}),
            ),
        )
        rows = {r["event_id"]: r for r in client.get("/calendar/events", headers=AUTH).json()}
        assert rows[THEIRS]["is_all_day"] is True
        assert rows[MINE]["is_all_day"] is False

    def test_propose_cancel_creates_a_pending_proposal_and_writes_nothing(self, client, graph):
        response = client.post(
            f"/calendar/events/{MINE}/propose-cancel", headers=AUTH, json={"comment": ""}
        )
        assert response.status_code == 200
        body = response.json()
        assert body["status"] == "pending"
        assert graph.writes == []

    def test_propose_cancel_on_an_unknown_event_is_404(self, client):
        response = client.post(
            "/calendar/events/AAMkFromAnEmail1/propose-cancel", headers=AUTH, json={}
        )
        assert response.status_code == 404

    def test_propose_cancel_then_approve_then_apply_round_trips(self, client, graph):
        proposal_id = client.post(
            f"/calendar/events/{MINE}/propose-cancel", headers=AUTH, json={"comment": "Not needed"}
        ).json()["proposal_id"]
        client.post(f"/approvals/{proposal_id}/approve", headers=AUTH, json={})
        applied = client.post(f"/approvals/{proposal_id}/apply", headers=AUTH).json()
        assert applied["status"] == "applied"
        _method, path, body = graph.writes[0]
        assert path.endswith("/cancel")
        assert body == {"Comment": "Not needed"}

    def test_propose_cancel_requires_a_token(self, client):
        assert client.post(f"/calendar/events/{MINE}/propose-cancel", json={}).status_code == 401
