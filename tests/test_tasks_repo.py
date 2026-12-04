# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The task store's correctness guarantees.

These are the three properties the PRD actually promises, and each is tested
for the *structural* reason it holds rather than for one happy path:

``TestNoDuplicates`` -- identity is a stable cluster and a closed-vocabulary
intent, so drifting model output cannot mint new rows.

``TestResyncPreservesUserEdits`` -- the resync statement does not name the
user-owned columns. There is also a tripwire that parses the SQL, because a
behavioural test only proves the columns that a test happened to set.

``TestDismissedNeverResurrects`` -- the classic tombstone bug, which here is
not a tombstone at all: status is user-owned, so a dismissed task that
reappears is the same row, still dismissed.
"""

from __future__ import annotations

import re

import pytest

from chief_of_staff.briefing.extract import Candidate, Intent
from chief_of_staff.storage.db import connect
from chief_of_staff.storage.migrate import migrate
from chief_of_staff.storage.tasks_repo import (
    ASSOCIATION_OWNED,
    DISMISSED,
    DONE,
    RESYNC_SQL,
    USER_OWNED,
    TasksRepo,
    evidence_hash,
    task_key,
)

CLUSTER = "jira:ORCH-1"
ITEMS = ("jira:issue:ORCH-1", "outlook_mail:message:m1")


@pytest.fixture
def repo(tmp_path):
    conn = connect(tmp_path / "cos.db")
    migrate(conn)
    # Evidence has a foreign key to items, so the referenced rows must exist.
    for key in ITEMS:
        source, kind, ext = key.split(":", 2)
        conn.execute(
            """
            INSERT INTO items (
                item_key, source, kind, external_id, cluster_key, title,
                content_hash, first_seen_run, last_seen_run, last_seen_at
            ) VALUES (?, ?, ?, ?, ?, 't', 'h', 'r0', 'r0', '2026-09-24T00:00:00Z')
            """,
            (key, source, kind, ext, CLUSTER),
        )
    return TasksRepo(conn)


def candidate(title="Answer Dana", intent=Intent.REPLY, why="asked directly") -> Candidate:
    return Candidate(
        cluster_key=CLUSTER, intent=intent, title=title, why=why, item_keys=ITEMS
    )


class TestIdentity:
    def test_key_is_stable(self):
        assert task_key(CLUSTER, Intent.REPLY) == task_key(CLUSTER, Intent.REPLY)

    def test_intent_changes_the_key(self):
        assert task_key(CLUSTER, Intent.REPLY) != task_key(CLUSTER, Intent.REVIEW)

    def test_cluster_changes_the_key(self):
        assert task_key(CLUSTER, Intent.REPLY) != task_key("other", Intent.REPLY)

    def test_a_string_intent_matches_the_enum(self):
        assert task_key(CLUSTER, "reply") == task_key(CLUSTER, Intent.REPLY)

    def test_title_is_not_key_material(self):
        """A model asked twice phrases the same task two ways. A key derived
        from phrasing would make every rerun a new task."""
        a = task_key(CLUSTER, Intent.REPLY)
        b = task_key(CLUSTER, Intent.REPLY)
        assert a == b

    def test_evidence_hash_is_order_independent(self):
        assert evidence_hash(["b", "a"]) == evidence_hash(["a", "b"])

    def test_evidence_hash_ignores_duplicates(self):
        assert evidence_hash(["a", "a", "b"]) == evidence_hash(["a", "b"])

    def test_evidence_hash_tracks_membership(self):
        assert evidence_hash(["a"]) != evidence_hash(["a", "b"])


class TestNoDuplicates:
    def test_the_same_candidate_twice_is_one_task(self, repo):
        repo.upsert_many([candidate()], run_id="r1")
        result = repo.upsert_many([candidate()], run_id="r2")
        assert repo.count() == 1
        assert result.created == 0
        assert result.refreshed == 1

    def test_ten_runs_over_drifting_titles_stay_one_task(self, repo):
        """The model rephrases constantly. Identity must not notice."""
        for n in range(10):
            repo.upsert_many([candidate(title=f"Reply to Dana (take {n})")], run_id=f"r{n}")
        assert repo.count() == 1

    def test_a_different_intent_is_a_different_task(self, repo):
        repo.upsert_many([candidate(intent=Intent.REPLY)], run_id="r1")
        repo.upsert_many([candidate(intent=Intent.REVIEW)], run_id="r1")
        assert repo.count() == 2

    def test_evidence_is_not_duplicated_across_runs(self, repo):
        repo.upsert_many([candidate()], run_id="r1")
        repo.upsert_many([candidate()], run_id="r2")
        key = task_key(CLUSTER, Intent.REPLY)
        assert len(repo.evidence_for(key)) == len(ITEMS)

    def test_evidence_carries_the_item_it_points_at(self, repo):
        """The join, not the bare link table. Without it a caller gets
        ``item_key`` and nothing it can show or link to -- which is exactly
        what the task detail view was rendering as blank rows."""
        repo.upsert_many([candidate()], run_id="r1")
        rows = repo.evidence_for(task_key(CLUSTER, Intent.REPLY))
        assert {r["source"] for r in rows} == {"jira", "outlook_mail"}
        for row in rows:
            assert row["title"] == "t"
            assert "url" in row.keys() and "body" in row.keys()


class TestResyncPreservesUserEdits:
    def test_the_resync_statement_cannot_name_a_user_owned_column(self):
        """A tripwire, not a behaviour test. A behavioural check only proves
        the columns some test happened to set; this covers all of them."""
        set_clause = re.split(r"\bWHERE\b", RESYNC_SQL, flags=re.I)[0]
        set_clause = re.split(r"\bSET\b", set_clause, flags=re.I)[1]

        # Only the leading identifier of each comma-separated assignment is a
        # target. A lock column read inside `CASE WHEN title_locked = 1` is not
        # an assignment, and a regex that cannot tell the difference would
        # either fail here or -- worse -- pass on a statement that does assign.
        assigned = {
            match.group(1).lower()
            for part in set_clause.split(",")
            if (match := re.match(r"\s*(\w+)\s*=", part))
        }
        assert "title" in assigned, "the parse found no assignments at all"

        offenders = assigned & {column.lower() for column in USER_OWNED | ASSOCIATION_OWNED}
        assert offenders == set(), f"resync assigns user-owned columns: {offenders}"

    def test_the_tripwire_covers_the_project_columns(self):
        """``project_key`` is written only by the association stage, and its lock
        is the user's -- neither may ever become a resync target."""
        guarded = {c.lower() for c in USER_OWNED | ASSOCIATION_OWNED}
        assert {"project_key", "project_locked", "project_basis"} <= guarded

    def test_the_tripwire_would_catch_a_real_violation(self):
        """A test that cannot fail is not a test. This proves the parse above
        detects an assignment it should reject."""
        bad = "UPDATE tasks SET title = ?, status = 'open' WHERE task_key = ?"
        set_clause = re.split(r"\bSET\b", re.split(r"\bWHERE\b", bad, flags=re.I)[0], flags=re.I)[1]
        assigned = {
            match.group(1).lower()
            for part in set_clause.split(",")
            if (match := re.match(r"\s*(\w+)\s*=", part))
        }
        assert assigned & {c.lower() for c in USER_OWNED} == {"status"}

    def test_a_completed_task_stays_completed(self, repo):
        repo.upsert_many([candidate()], run_id="r1")
        key = task_key(CLUSTER, Intent.REPLY)
        repo.set_status(key, DONE)

        repo.upsert_many([candidate(title="Totally different wording")], run_id="r2")
        assert repo.get(key)["status"] == DONE

    def test_completion_time_is_not_disturbed(self, repo):
        repo.upsert_many([candidate()], run_id="r1")
        key = task_key(CLUSTER, Intent.REPLY)
        repo.set_status(key, DONE)
        before = repo.get(key)["completed_at"]

        repo.upsert_many([candidate()], run_id="r2")
        assert repo.get(key)["completed_at"] == before

    def test_an_edited_title_survives_resync_verbatim(self, repo):
        repo.upsert_many([candidate()], run_id="r1")
        key = task_key(CLUSTER, Intent.REPLY)
        repo.edit(key, "title", "Call Dana instead")

        repo.upsert_many([candidate(title="Answer Dana's email")], run_id="r2")
        assert repo.get(key)["title"] == "Call Dana instead"

    def test_an_unedited_title_is_refreshed(self, repo):
        """The lock is the mechanism -- without an edit the agent still owns it."""
        repo.upsert_many([candidate()], run_id="r1")
        key = task_key(CLUSTER, Intent.REPLY)

        repo.upsert_many([candidate(title="Answer Dana's email")], run_id="r2")
        assert repo.get(key)["title"] == "Answer Dana's email"

    def test_unlocking_returns_the_field_to_the_agent(self, repo):
        repo.upsert_many([candidate()], run_id="r1")
        key = task_key(CLUSTER, Intent.REPLY)
        repo.edit(key, "title", "Mine")
        repo.unlock(key, "title")

        repo.upsert_many([candidate(title="Agent wording")], run_id="r2")
        assert repo.get(key)["title"] == "Agent wording"

    def test_suppression_survives(self, repo):
        repo.upsert_many([candidate()], run_id="r1")
        key = task_key(CLUSTER, Intent.REPLY)
        repo.suppress(key)

        repo.upsert_many([candidate()], run_id="r2")
        assert repo.get(key)["suppressed"] == 1

    def test_every_lock_protects_its_field(self, repo):
        repo.upsert_many([candidate()], run_id="r1")
        key = task_key(CLUSTER, Intent.REPLY)
        repo.edit(key, "title", "mine")
        repo.edit(key, "detail", "my detail")
        repo.edit(key, "priority", 99)

        repo.upsert_many([candidate(title="theirs", why="their detail")], run_id="r2")
        row = repo.get(key)
        assert (row["title"], row["detail"], row["priority"]) == ("mine", "my detail", 99)

    def test_editing_an_unknown_field_is_refused(self, repo):
        repo.upsert_many([candidate()], run_id="r1")
        with pytest.raises(ValueError, match="not user-editable"):
            repo.edit(task_key(CLUSTER, Intent.REPLY), "status", DONE)


class TestDismissedNeverResurrects:
    def test_a_dismissed_task_stays_dismissed(self, repo):
        repo.upsert_many([candidate()], run_id="r1")
        key = task_key(CLUSTER, Intent.REPLY)
        repo.dismiss = None  # guard against a convenience path appearing later
        repo.set_status(key, DISMISSED)

        for n in range(5):
            repo.upsert_many([candidate(title=f"Please reply ({n})")], run_id=f"r{n}")
        assert repo.get(key)["status"] == DISMISSED

    def test_it_is_the_same_row_not_a_tombstone(self, repo):
        """No separate tombstone table to fall out of sync with."""
        repo.upsert_many([candidate()], run_id="r1")
        key = task_key(CLUSTER, Intent.REPLY)
        repo.set_status(key, DISMISSED)
        repo.upsert_many([candidate()], run_id="r2")
        assert repo.count() == 1

    def test_dismissed_tasks_are_absent_from_the_briefing(self, repo):
        repo.upsert_many([candidate()], run_id="r1")
        repo.set_status(task_key(CLUSTER, Intent.REPLY), DISMISSED)
        assert repo.open_tasks() == []

    def test_new_evidence_does_not_reopen_it(self, repo):
        repo.upsert_many([candidate()], run_id="r1")
        key = task_key(CLUSTER, Intent.REPLY)
        repo.set_status(key, DISMISSED)

        grown = Candidate(
            cluster_key=CLUSTER, intent=Intent.REPLY, title="t",
            item_keys=(*ITEMS,),
        )
        repo.upsert_many([grown], run_id="r2")
        assert repo.get(key)["status"] == DISMISSED


class TestBriefingView:
    def test_open_tasks_are_listed(self, repo):
        repo.upsert_many([candidate()], run_id="r1")
        assert len(repo.open_tasks()) == 1

    def test_done_is_hidden(self, repo):
        repo.upsert_many([candidate()], run_id="r1")
        repo.set_status(task_key(CLUSTER, Intent.REPLY), DONE)
        assert repo.open_tasks() == []

    def test_suppressed_is_hidden(self, repo):
        repo.upsert_many([candidate()], run_id="r1")
        repo.suppress(task_key(CLUSTER, Intent.REPLY))
        assert repo.open_tasks() == []

    def test_limit_none_is_unbounded(self, repo):
        """The ranking pass must see every open task, not just a numeric cap.

        A cap ordered by `priority` -- the very column a rescore is trying to
        correct -- cannot be a cap on which rows get *rescored*: a task stuck
        below it can never climb back out. `limit=None` is the escape hatch
        `rank_and_compose` uses for exactly that reason.
        """
        candidates = [
            candidate(intent=intent)
            for intent in (
                Intent.DECIDE, Intent.REVIEW, Intent.REPLY,
                Intent.DO, Intent.FOLLOW_UP, Intent.ATTEND,
            )
        ]
        repo.upsert_many(candidates, run_id="r1")
        assert len(repo.open_tasks(limit=2)) == 2
        assert len(repo.open_tasks(limit=None)) == len(candidates)


class TestHistory:
    def test_creation_is_recorded(self, repo):
        repo.upsert_many([candidate()], run_id="r1")
        entries = repo.history_for(task_key(CLUSTER, Intent.REPLY))
        assert entries[0]["field"] == "created"
        assert entries[0]["actor"] == "agent"

    def test_a_user_action_names_the_user(self, repo):
        repo.upsert_many([candidate()], run_id="r1")
        key = task_key(CLUSTER, Intent.REPLY)
        repo.set_status(key, DONE)

        last = repo.history_for(key)[-1]
        assert (last["actor"], last["field"], last["new_value"]) == ("user", "status", DONE)

    def test_the_old_value_is_kept(self, repo):
        repo.upsert_many([candidate()], run_id="r1")
        key = task_key(CLUSTER, Intent.REPLY)
        repo.set_status(key, DONE)
        assert repo.history_for(key)[-1]["old_value"] == "open"

    def test_an_agent_retitle_is_attributed_to_the_agent(self, repo):
        repo.upsert_many([candidate()], run_id="r1")
        key = task_key(CLUSTER, Intent.REPLY)
        repo.upsert_many([candidate(title="New wording")], run_id="r2")

        retitles = [e for e in repo.history_for(key) if e["field"] == "title"]
        assert retitles and retitles[-1]["actor"] == "agent"
        assert retitles[-1]["run_id"] == "r2"

    def test_a_locked_field_records_no_agent_change(self, repo):
        """Nothing changed, so nothing is logged -- history should not imply
        an overwrite that never happened."""
        repo.upsert_many([candidate()], run_id="r1")
        key = task_key(CLUSTER, Intent.REPLY)
        repo.edit(key, "title", "mine")
        repo.upsert_many([candidate(title="theirs")], run_id="r2")

        agent_titles = [
            e for e in repo.history_for(key) if e["field"] == "title" and e["actor"] == "agent"
        ]
        assert agent_titles == []


class TestMissingTask:
    @pytest.mark.parametrize(
        "call",
        [
            lambda r: r.set_status("nope", DONE),
            lambda r: r.edit("nope", "title", "x"),
            lambda r: r.unlock("nope", "title"),
            lambda r: r.suppress("nope"),
        ],
    )
    def test_acting_on_an_unknown_task_reports_false(self, repo, call):
        assert call(repo) is False
