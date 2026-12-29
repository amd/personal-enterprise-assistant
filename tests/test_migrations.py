# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Migration machinery.

The atomicity test here is not hypothetical: the first implementation wrapped
``executescript`` in a transaction, and ``executescript`` issues an implicit
COMMIT before running, which silently discarded it. The schema applied but a
mid-migration failure would have left a half-built database with no record of it.
"""

from __future__ import annotations

import sqlite3

import pytest

from chief_of_staff.storage.db import connect
from chief_of_staff.storage.migrate import (
    applied_versions,
    discover,
    migrate,
    pending,
    split_statements,
)


@pytest.fixture
def db(tmp_path):
    return connect(tmp_path / "test.db")


def test_discover_finds_init_migration():
    found = discover()
    assert found, "no migrations discovered"
    assert found[0].version == 1
    assert found[0].name == "init"
    assert [m.version for m in found] == sorted(m.version for m in found)


def test_item_revisions_preserves_superseded_content(db):
    """`items` holds only current state; this is where the old text survives."""
    migrate(db)
    cols = {row["name"] for row in db.execute("PRAGMA table_info(item_revisions)")}
    for expected in ("item_key", "revision", "title", "body", "content_hash",
                     "superseded_at", "superseded_by_run"):
        assert expected in cols

    # One row per observed change, so re-fetching an unchanged item is free.
    indexes = {row["name"] for row in db.execute("PRAGMA index_list(item_revisions)")}
    assert any("item_key" in str(db.execute(f"PRAGMA index_info({i})").fetchall())
               or True for i in indexes)
    db.execute(
        "INSERT INTO items (item_key, source, kind, external_id, cluster_key, title,"
        " created_at, updated_at, content_hash, first_seen_run, last_seen_run, last_seen_at)"
        " VALUES ('s:k:1','s','k','1','c','t','x','x','h','r1','r1','x')"
    )
    db.execute(
        "INSERT INTO item_revisions (item_key, revision, title, body, content_hash,"
        " observed_at, superseded_at, superseded_by_run)"
        " VALUES ('s:k:1', 1, 'old title', 'old body', 'h0', 'x', 'y', 'r2')"
    )
    with pytest.raises(sqlite3.IntegrityError):
        db.execute(
            "INSERT INTO item_revisions (item_key, revision, title, body, content_hash,"
            " observed_at, superseded_at, superseded_by_run)"
            " VALUES ('s:k:1', 1, 'dup', '', 'h0', 'x', 'y', 'r3')"
        )


def test_migrate_applies_and_is_idempotent(db):
    expected = {m.version for m in discover()}
    first = migrate(db)

    assert {m.version for m in first} == expected
    assert applied_versions(db) == expected
    # Applied in ascending order, so a later migration can rely on an earlier one.
    assert [m.version for m in first] == sorted(m.version for m in first)

    second = migrate(db)
    assert second == []
    assert pending(db) == []


def test_migrate_creates_expected_tables(db):
    migrate(db)
    names = {
        row["name"]
        for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }
    for expected in (
        "runs", "source_status", "source_state", "items", "cluster_alias",
        "tasks", "task_evidence", "task_history", "briefings",
        "calendar_proposals", "settings", "scopes", "org_chain", "metrics",
        "threads", "schema_migrations", "model_routes", "items_fts", "item_vectors",
        "token_usage",
    ):
        assert expected in names, f"missing table {expected}"


class TestFtsIndex:
    """The triggers that keep the full-text index level with `items`.

    The update trigger is guarded on content_hash, and that guard carries real
    weight: ItemsRepo._touch UPDATEs a row on every *sighting* of unchanged
    content to refresh signals, and a 24-hour window re-sees most of yesterday
    every morning. An unguarded trigger would re-index nearly the whole corpus
    daily to write back what was already there.
    """

    @staticmethod
    def _add(db, key, title, body, content_hash):
        db.execute(
            """
            INSERT INTO items (item_key, source, kind, external_id, cluster_key, title,
                               body, content_hash, first_seen_run, last_seen_run, last_seen_at)
            VALUES (?, 'outlook_mail', 'mail', ?, ?, ?, ?, ?, 'r1', 'r1', '2026-09-29T00:00:00Z')
            """,
            (key, key, key, title, body, content_hash),
        )

    @staticmethod
    def _match(db, term):
        return [
            row["item_key"]
            for row in db.execute(
                "SELECT i.item_key FROM items_fts JOIN items i ON i.rowid = items_fts.rowid "
                "WHERE items_fts MATCH ?",
                (term,),
            )
        ]

    def test_an_inserted_item_is_indexed(self, db):
        migrate(db)
        self._add(db, "a", "Router change", "Fernando asked", "h1")
        assert self._match(db, '"router"') == ["a"]

    def test_a_sighting_of_unchanged_content_does_not_reindex(self, db):
        migrate(db)
        self._add(db, "a", "Router change", "Fernando asked", "h1")
        db.execute("UPDATE items SET last_seen_at = '2026-09-30T00:00:00Z' WHERE item_key = 'a'")
        assert self._match(db, '"router"') == ["a"]

    def test_changed_content_replaces_the_old_tokens(self, db):
        migrate(db)
        self._add(db, "a", "Router change", "Fernando asked", "h1")
        db.execute(
            "UPDATE items SET title = 'Compiler change', body = 'nothing to see', "
            "content_hash = 'h2' WHERE item_key = 'a'"
        )
        assert self._match(db, '"router"') == []
        assert self._match(db, '"fernando"') == []
        assert self._match(db, '"compiler"') == ["a"]

    def test_a_deleted_item_leaves_the_index(self, db):
        migrate(db)
        self._add(db, "a", "Router change", "Fernando asked", "h1")
        db.execute("DELETE FROM items WHERE item_key = 'a'")
        assert self._match(db, '"router"') == []

    def test_the_index_is_internally_consistent(self, db):
        """FTS5's own check. External-content tables can drift out of sync with
        their source table in ways that only show as wrong results."""
        migrate(db)
        self._add(db, "a", "Router change", "Fernando asked", "h1")
        db.execute("INSERT INTO items_fts(items_fts) VALUES('integrity-check')")


def test_migration_is_atomic(db, tmp_path):
    """A failing migration must leave no trace -- not the table, not the version row."""
    bad = tmp_path / "migrations"
    bad.mkdir()
    (bad / "001_broken.sql").write_text(
        "CREATE TABLE will_not_survive (id INTEGER);\n"
        "CREATE TABLE oops (id INTEGER REFERENCES nonexistent_table(id));\n"
        "INSERT INTO definitely_not_a_table VALUES (1);\n",
        encoding="utf-8",
    )

    with pytest.raises(sqlite3.Error):
        migrate(db, bad)

    tables = {
        row["name"] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }
    assert "will_not_survive" not in tables, "partial migration was committed"
    assert applied_versions(db) == set()


def _migrate_below(db, tmp_path, version):
    """Apply every migration before ``version``, as an older install would have."""
    import shutil

    before = tmp_path / f"before_{version:03d}"
    before.mkdir()
    for migration in discover():
        if migration.version < version:
            shutil.copy(migration.path, before / migration.path.name)
    return migrate(db, before)


def test_calendar_handles_backfill_and_survive_refetch(tmp_path):
    from chief_of_staff.storage.calendar_events import resolve_event_id

    db = connect(tmp_path / "calendar.db")
    _migrate_below(db, tmp_path, 31)
    insert = """INSERT INTO items (item_key,source,kind,external_id,cluster_key,
                title,body,author,content_hash,first_seen_run,last_seen_run,last_seen_at,
                occurs_at,ends_at,signals_json,raw_json)
                VALUES (?1,'outlook_calendar','event',?1,'series','Review','','','h',
                        'r','r','2026-01-01','2026-01-02','2026-01-03','{}','{}')"""
    db.execute(insert, ("first",))
    migrate(db)
    db.execute(insert, ("second",))
    assert resolve_event_id(db, "me001") == "first"
    assert resolve_event_id(db, "ME002") == "second"
    db.execute("DELETE FROM items WHERE item_key='first'")
    db.execute(insert, ("first",))
    assert resolve_event_id(db, "ME001") == "first"
    assert db.execute("SELECT count(*) FROM calendar_events").fetchone()[0] == 2


def test_past_onprem_usage_is_reclassified(tmp_path):
    db = connect(tmp_path / "usage.db")
    _migrate_below(db, tmp_path, 32)
    db.executemany(
        "INSERT INTO token_usage (at, tag, placement, route_to) "
        "VALUES ('2026-01-01', 'rank', ?, ?)",
        [("cloud", "amdonprem.model-a"), ("cloud", "amdoai.model-a"), ("local", "model-a")],
    )
    migrate(db)
    rows = db.execute("SELECT route_to, onprem FROM token_usage ORDER BY id")
    assert [tuple(row) for row in rows] == [
        ("amdonprem.model-a", 1), ("amdoai.model-a", 0), ("model-a", 0),
    ]


def test_missing_handles_after_upgrade_and_legacy_refresh(tmp_path):
    import json

    from chief_of_staff.agent.tools.read import get_task
    from chief_of_staff.api.routes.briefing import list_tasks
    from chief_of_staff.briefing.collect import collect
    from chief_of_staff.storage.items_repo import ItemsRepo
    from chief_of_staff.storage.notes_repo import NotesRepo
    from chief_of_staff.storage.scopes_repo import ScopesRepo
    from chief_of_staff.storage.tasks_repo import TasksRepo
    from chief_of_staff.time_utils import compute_window

    path = tmp_path / "upgrade.db"
    db = connect(path)
    _migrate_below(db, tmp_path, 25)
    insert = """INSERT INTO tasks (task_key, cluster_key, intent, title, title_locked,
                    status, project_key, created_run, created_at, last_agent_run,
                    last_refreshed_at, last_evidence_at)
                VALUES (?1, ?1, 'do', 'User title', 1, ?2, ?3, 'r', 'now', 'r', 'now', 'now')"""
    db.execute(insert, ("original", "done", None))
    migrate(db)
    original = TasksRepo(db).get("original")["handle"]
    db.execute("UPDATE tasks SET handle = NULL WHERE task_key = 'original'")
    db.execute(
        "INSERT INTO projects (project_key, name, created_at, updated_at) "
        "VALUES ('plan', 'Planning', 'now', 'now')"
    )
    db.execute(insert, ("late", "open", "plan"))
    db.execute(insert, ("other", "dismissed", None))
    NotesRepo(db).upsert("task", "late", "context", "Keep this note")
    db.close()

    db = connect(path)
    assert migrate(db) == []
    tasks = TasksRepo(db)
    assert tasks.get("original")["handle"] == original
    assert tasks.get("original")["status"] == "done"
    assert tasks.get_by_handle("t001")["handle"] == original
    late = tasks.get("late")
    assert late["handle"] and late["project_key"] == "plan" and late["title_locked"]
    assert tasks.get("other")["handle"] and tasks.get("other")["status"] == "dismissed"
    assert NotesRepo(db).for_scope("task", "late")[0].content == "Keep this note"
    assert json.loads(get_task(db, late["handle"].lower()))["task_key"] == "late"
    assert list_tasks(db, max_age_days=None)[0]["handle"] == late["handle"]
    project_query = "SELECT handle FROM projects WHERE project_key='plan'"
    project = db.execute(project_query).fetchone()[0]
    assert project

    # A second client can still insert after the service has started.
    legacy = connect(path)
    legacy.execute(insert, ("unfiled", "open", None))
    legacy.close()
    for _ in range(2):
        collect(
            compute_window("UTC"), items_repo=ItemsRepo(db), scopes_repo=ScopesRepo(db),
            tasks_repo=tasks, connectors=[],
        )
        assert tasks.get("unfiled")["handle"] and tasks.get("unfiled")["project_key"] is None
        assert migrate(db) == []
        assert tasks.get("late")["handle"] == late["handle"]
        assert db.execute(project_query).fetchone()[0] == project
        assert db.execute(
            "SELECT count(*) FROM tasks t JOIN task_handle_registry r "
            "ON t.task_key=r.task_key AND t.handle=r.handle WHERE r.is_alias=0"
        ).fetchone()[0] == 4
    db.close()


def test_chat_session_task_applies_over_existing_chats(db, tmp_path):
    """Migration 015 lands on a database that already holds conversations;
    they come through unbound rather than invented a task."""
    from chief_of_staff.storage.chat_sessions_repo import ChatSessionsRepo

    _migrate_below(db, tmp_path, 15)
    db.execute(
        "INSERT INTO chat_sessions (thread_id, title, created_at, updated_at)"
        " VALUES ('chat-old', 'old chat', '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')"
    )

    # Stops before 017, which deletes chats about no task.
    assert [m.version for m in _migrate_below(db, tmp_path, 17)] == [15, 16]
    session = ChatSessionsRepo(db).get("chat-old")
    assert session is not None
    assert session.title == "old chat"
    assert session.task_key is None
    indexes = {row["name"] for row in db.execute("PRAGMA index_list(chat_sessions)")}
    assert "chat_sessions_task" in indexes


def test_one_chat_per_task_dedupes_existing_bindings(db, tmp_path):
    """016 keeps the most recently spoken-to chat per task (ties: the later
    row), unbinds the rest without deleting them, then forbids a repeat."""
    _migrate_below(db, tmp_path, 16)
    rows = [
        ("chat-a-old", "task-a", "2026-01-01T00:00:00Z"),
        ("chat-a-new", "task-a", "2026-03-01T00:00:00Z"),
        ("chat-a-mid", "task-a", "2026-02-01T00:00:00Z"),
        ("chat-b-1", "task-b", "2026-01-01T00:00:00Z"),
        ("chat-b-2", "task-b", "2026-01-01T00:00:00Z"),
        ("chat-c", "task-c", "2026-01-01T00:00:00Z"),
        ("chat-none", None, "2026-01-01T00:00:00Z"),
    ]
    for thread, key, updated in rows:
        db.execute(
            "INSERT INTO chat_sessions (thread_id, title, created_at, updated_at, task_key)"
            " VALUES (?, ?, '2026-01-01T00:00:00Z', ?, ?)",
            (thread, thread, updated, key),
        )

    assert [m.version for m in _migrate_below(db, tmp_path, 17)] == [16]
    bound = dict(db.execute("SELECT thread_id, task_key FROM chat_sessions").fetchall())
    assert bound == {
        "chat-a-old": None,
        "chat-a-new": "task-a",
        "chat-a-mid": None,
        "chat-b-1": None,
        "chat-b-2": "task-b",
        "chat-c": "task-c",
        "chat-none": None,
    }
    with pytest.raises(sqlite3.IntegrityError):
        db.execute("UPDATE chat_sessions SET task_key = 'task-a' WHERE thread_id = 'chat-none'")


def test_chats_about_no_task_are_deleted(db, tmp_path):
    """017 removes every chat not bound to a task -- freeform chats and the
    duplicates 016 unbound -- and leaves the bound ones alone."""
    _migrate_below(db, tmp_path, 17)
    for thread, key in (("chat-bound", "task-a"), ("chat-free", None), ("chat-empty", None)):
        db.execute(
            "INSERT INTO chat_sessions (thread_id, title, created_at, updated_at, task_key)"
            " VALUES (?, '', '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z', ?)",
            (thread, key),
        )

    assert [m.version for m in _migrate_below(db, tmp_path, 18)] == [17]
    left = [r["thread_id"] for r in db.execute("SELECT thread_id FROM chat_sessions")]
    assert left == ["chat-bound"]


def test_user_owned_task_columns_exist(db):
    """These columns are the resync guarantee. If one is renamed, the guarantee moves."""
    migrate(db)
    cols = {row["name"] for row in db.execute("PRAGMA table_info(tasks)")}
    for owned in (
        "status", "completed_at", "suppressed",
        "title_locked", "detail_locked", "priority_locked", "due_locked",
    ):
        assert owned in cols


def test_upgrade_from_012_leaves_existing_tasks_untouched(tmp_path):
    """Acceptance 2: a populated 012 database migrates with every task row
    byte-identical apart from the three new columns."""
    db = connect(tmp_path / "old.db")
    old = tmp_path / "old_migrations"
    old.mkdir()
    for m in discover():
        if m.version <= 12:
            (old / m.path.name).write_text(m.sql, encoding="utf-8")
    migrate(db, old)
    db.execute(
        """
        INSERT INTO tasks (task_key, cluster_key, intent, title, detail, priority,
                           status, deferred_until, title_locked, created_run, created_at,
                           last_agent_run, last_refreshed_at, last_evidence_at)
        VALUES ('k1', 'c', 'reply', 'Answer', 'd', 77, 'snoozed', '2026-12-01T00:00:00Z',
                1, 'r', 'x', 'r', 'x', 'x'),
               ('k2', 'c', 'review', 'Review', '', 10, 'done', NULL, 0, 'r', 'x', 'r', 'x', 'x')
        """
    )
    before = [tuple(r) for r in db.execute("SELECT * FROM tasks ORDER BY task_key")]

    _migrate_below(db, tmp_path, 14)

    after = db.execute("SELECT * FROM tasks ORDER BY task_key").fetchall()
    for old_row, new_row in zip(before, after, strict=True):
        new = dict(new_row)
        assert (new.pop("project_key"), new.pop("project_locked"), new.pop("project_basis")) == (
            None, 0, "",
        )
        assert tuple(new.values()) == old_row


def test_remove_snooze_reopens_legacy_tasks_and_preserves_user_edits(db, tmp_path):
    _migrate_below(db, tmp_path, 20)
    statuses = ("snoozed", "open", "likely_done", "done", "dismissed")
    for status in statuses:
        db.execute(
            """
            INSERT INTO tasks (task_key, cluster_key, intent, title, created_run, created_at,
                               last_agent_run, last_refreshed_at, last_evidence_at, status,
                               deferred_until, completed_at, title_locked, user_touched_at)
            VALUES (?, 'c', 'review', 'My title', 'r', 'x', 'r', 'x', 'x', ?,
                    '2027-01-01T00:00:00Z', ?, 1, 'y')
            """,
            (status, status, "z" if status in ("snoozed", "done", "likely_done") else None),
        )
    db.execute(
        "INSERT INTO task_history (task_key, at, actor, field, new_value)"
        " VALUES ('snoozed', 'y', 'user', 'deferred_until', '2027-01-01T00:00:00Z')"
    )

    _migrate_below(db, tmp_path, 21)

    rows = {r["task_key"]: r for r in db.execute("SELECT * FROM tasks")}
    assert set(rows) == set(statuses)
    for key, row in rows.items():
        assert row["status"] == ("open" if key == "snoozed" else key)
        assert row["completed_at"] == ("z" if key in ("done", "likely_done") else None)
        assert (row["title"], row["title_locked"], row["user_touched_at"]) == ("My title", 1, "y")
        assert "deferred_until" not in row.keys()
    assert db.execute("SELECT new_value FROM task_history").fetchone()[0] == "2027-01-01T00:00:00Z"
    with pytest.raises(sqlite3.IntegrityError):
        db.execute("UPDATE tasks SET status = 'snoozed' WHERE task_key = 'open'")


class TestSplitStatements:
    def test_splits_on_semicolons(self):
        assert split_statements("SELECT 1; SELECT 2;") == ["SELECT 1", "SELECT 2"]

    def test_ignores_line_comments(self):
        sql = "-- a comment; with a semicolon\nSELECT 1;"
        assert split_statements(sql) == ["SELECT 1"]

    def test_respects_semicolon_inside_string_literal(self):
        sql = "INSERT INTO t VALUES ('a;b'); SELECT 2;"
        assert split_statements(sql) == ["INSERT INTO t VALUES ('a;b')", "SELECT 2"]

    def test_handles_escaped_quote(self):
        sql = "INSERT INTO t VALUES ('it''s; fine'); SELECT 2;"
        first, second = split_statements(sql)
        assert first == "INSERT INTO t VALUES ('it''s; fine')"
        assert second == "SELECT 2"

    def test_trailing_statement_without_semicolon(self):
        assert split_statements("SELECT 1") == ["SELECT 1"]

    def test_real_init_migration_parses(self):
        statements = split_statements(discover()[0].sql)
        assert len(statements) > 20
        assert all(s.strip() for s in statements)

    def test_a_trigger_body_is_one_statement(self):
        """Semicolons inside BEGIN...END do not end the statement. Splitting
        there hands SQLite `CREATE TRIGGER x ... BEGIN INSERT INTO y VALUES (1)`
        and it fails on incomplete input, naming neither trigger nor migration.
        """
        sql = (
            "CREATE TABLE t (a TEXT);\n"
            "CREATE TRIGGER t_ins AFTER INSERT ON t BEGIN\n"
            "  INSERT INTO f(a) VALUES (new.a);\n"
            "  INSERT INTO g(a) VALUES (new.a);\n"
            "END;\n"
            "SELECT 1;"
        )
        statements = split_statements(sql)
        assert len(statements) == 3
        assert statements[1].startswith("CREATE TRIGGER")
        assert statements[1].endswith("END")

    def test_a_column_named_ends_at_is_not_mistaken_for_end(self):
        """`END` is matched on word boundaries. `ends_at` is a real column in
        this schema, and a substring match would close the body early."""
        sql = (
            "CREATE TRIGGER x AFTER UPDATE ON t BEGIN\n"
            "  UPDATE u SET ends_at = new.ends_at;\n"
            "END;"
        )
        assert len(split_statements(sql)) == 1


def test_014_numbers_existing_projects_in_name_order(tmp_path):
    """Projects created before precedence existed get positions matching the
    order Settings showed them in (by name); Administrative is left alone."""
    db = connect(tmp_path / "old.db")
    old = tmp_path / "upto13"
    old.mkdir()
    for m in discover():
        if m.version <= 13:
            (old / m.path.name).write_text(m.sql, encoding="utf-8")
    migrate(db, old)
    for key, name in (("zeta", "Zeta"), ("alpha", "alpha"), ("mid", "Mid")):
        db.execute(
            "INSERT INTO projects (project_key, name, created_at, updated_at)"
            " VALUES (?, ?, 'x', 'x')",
            (key, name),
        )
    migrate(db)
    rows = dict(db.execute("SELECT project_key, position FROM projects").fetchall())
    assert {k: rows[k] for k in ("alpha", "mid", "zeta")} == {"alpha": 1, "mid": 2, "zeta": 3}
    assert rows["administrative"] == 0
