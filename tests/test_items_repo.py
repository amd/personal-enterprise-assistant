# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Item persistence and content history.

The two properties worth protecting:

``TestUnchangedIsCheap`` — re-seeing an item must not write history. A 7am run
over a 24-hour window re-fetches most of yesterday, and if every sighting
recorded a revision the table would grow without anything having changed.

``TestRevisions`` — when content *does* change, the old text must survive.
Otherwise yesterday's briefing cites wording that no longer exists anywhere,
and "what did they add to that thread?" is unanswerable.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from chief_of_staff.connectors.base import Item, Signals
from chief_of_staff.storage.db import connect
from chief_of_staff.storage.items_repo import ItemsRepo
from chief_of_staff.storage.migrate import migrate

RUN = "run-1"


@pytest.fixture
def repo(tmp_path):
    conn = connect(tmp_path / "cos.db")
    migrate(conn)
    return ItemsRepo(conn)


def item(ext="m1", *, source="outlook_mail", title="Subject", body="", **kw) -> Item:
    return Item(
        source=source, kind="message", external_id=ext, title=title, body=body, **kw
    )


def write(repo, *items, run=RUN, keys=None):
    cluster_keys = keys or {i.item_key: i.item_key for i in items}
    return repo.upsert_many(items, cluster_keys=cluster_keys, run_id=run)


class TestInsert:
    def test_writes_a_row(self, repo):
        result = write(repo, item())
        assert result.inserted == 1
        assert repo.count() == 1

    def test_round_trips_the_fields(self, repo):
        source = item(
            body="hello",
            author="a@example.com",
            url="https://x",
            scope="inbox",
            thread_key="conv-1",
            signals=Signals(awaiting_me=True, chain_distance=1),
        )
        write(repo, source)
        row = repo.get(source.item_key)
        assert row["title"] == "Subject"
        assert row["body"] == "hello"
        assert row["author"] == "a@example.com"
        assert row["thread_key"] == "conv-1"
        assert '"awaiting_me": true' in row["signals_json"]

    def test_stores_the_schedule_separately_from_the_record(self, repo):
        """A meeting's slot is not when its invitation changed."""
        source = item(
            source="outlook_calendar",
            created_at=datetime(2026, 8, 1, tzinfo=UTC),
            updated_at=datetime(2026, 8, 2, tzinfo=UTC),
            occurs_at=datetime(2026, 9, 24, 16, tzinfo=UTC),
            ends_at=datetime(2026, 9, 24, 17, tzinfo=UTC),
        )
        write(repo, source)
        row = repo.get(source.item_key)
        assert row["created_at"].startswith("2026-08-01")
        assert row["occurs_at"].startswith("2026-09-24T16")
        assert row["ends_at"].startswith("2026-09-24T17")

    def test_absent_dates_are_null_not_invented(self, repo):
        """Five of six connectors can legitimately produce no dates."""
        write(repo, item())
        row = repo.get("outlook_mail:message:m1")
        assert row["created_at"] is None
        assert row["occurs_at"] is None

    def test_timestamps_are_utc_with_a_z(self, repo):
        write(repo, item(updated_at=datetime(2026, 9, 24, 16, tzinfo=UTC)))
        assert repo.get("outlook_mail:message:m1")["updated_at"].endswith("Z")

    def test_cluster_key_is_taken_from_the_mapping(self, repo):
        source = item()
        write(repo, source, keys={source.item_key: "jira:ORCH-1"})
        assert repo.get(source.item_key)["cluster_key"] == "jira:ORCH-1"

    def test_raw_survives_non_serialisable_values(self, repo):
        """raw carries whatever a connector put there; a datetime in it must
        not take down the run."""
        write(repo, item(raw={"when": datetime(2026, 9, 24, tzinfo=UTC)}))
        assert "2026-09-24" in repo.get("outlook_mail:message:m1")["raw_json"]


class TestUnchangedIsCheap:
    def test_re_seeing_an_item_records_no_revision(self, repo):
        write(repo, item())
        result = write(repo, item(), run="run-2")
        assert result.unchanged == 1
        assert result.revisions == 0
        assert repo.revisions_for("outlook_mail:message:m1") == []

    def test_re_seeing_does_not_duplicate_the_row(self, repo):
        for run in range(5):
            write(repo, item(), run=f"run-{run}")
        assert repo.count() == 1

    def test_the_sighting_is_still_updated(self, repo):
        """Unchanged is not ignored -- last_seen is how staleness is measured."""
        write(repo, item())
        write(repo, item(), run="run-2")
        row = repo.get("outlook_mail:message:m1")
        assert row["last_seen_run"] == "run-2"
        assert row["first_seen_run"] == RUN

    def test_revision_does_not_advance(self, repo):
        write(repo, item())
        write(repo, item(), run="run-2")
        assert repo.get("outlook_mail:message:m1")["revision"] == 1

    def test_signals_are_refreshed_even_when_content_is_unchanged(self, repo):
        """Signals are derived, so they change when *our* logic changes, not
        when the source does. Leaving them stale was a real bug: a fix to
        awaiting_me landed, every test passed, and stored items kept their old
        signals forever because the content had not changed."""
        write(repo, item(signals=Signals(awaiting_me=True)))
        write(repo, item(signals=Signals(awaiting_me=False)), run="run-2")

        row = repo.get("outlook_mail:message:m1")
        assert '"awaiting_me": false' in row["signals_json"]

    def test_refreshing_signals_records_no_revision(self, repo):
        """A derived-field refresh is not a content change; filling the history
        with changes nobody made would make it useless."""
        write(repo, item(signals=Signals(awaiting_me=True)))
        result = write(repo, item(signals=Signals(awaiting_me=False)), run="run-2")
        assert result.revisions == 0
        assert repo.revisions_for("outlook_mail:message:m1") == []


class TestRevisions:
    def test_changed_content_archives_the_old(self, repo):
        write(repo, item(body="first"))
        result = write(repo, item(body="first and second"), run="run-2")

        assert result.updated == 1
        assert result.revisions == 1
        history = repo.revisions_for("outlook_mail:message:m1")
        assert len(history) == 1
        assert history[0]["body"] == "first"
        assert history[0]["superseded_by_run"] == "run-2"

    def test_the_live_row_holds_the_new_content(self, repo):
        write(repo, item(body="first"))
        write(repo, item(body="second"), run="run-2")
        assert repo.get("outlook_mail:message:m1")["body"] == "second"

    def test_revision_advances(self, repo):
        write(repo, item(body="a"))
        write(repo, item(body="b"), run="run-2")
        write(repo, item(body="c"), run="run-3")
        assert repo.get("outlook_mail:message:m1")["revision"] == 3
        assert len(repo.revisions_for("outlook_mail:message:m1")) == 2

    def test_history_is_ordered_and_complete(self, repo):
        for n, body in enumerate(["a", "b", "c"], start=1):
            write(repo, item(body=body), run=f"run-{n}")
        assert [r["body"] for r in repo.revisions_for("outlook_mail:message:m1")] == ["a", "b"]

    def test_delta_is_signed(self, repo):
        """Text removed reads very differently from a paragraph added."""
        write(repo, item(body="x" * 100))
        write(repo, item(body="x" * 10), run="run-2")
        assert repo.revisions_for("outlook_mail:message:m1")[0]["body_delta_chars"] == -90

    def test_a_title_change_counts_as_a_change(self, repo):
        write(repo, item(title="one"))
        result = write(repo, item(title="two"), run="run-2")
        assert result.revisions == 1

    def test_signals_at_the_time_are_kept(self, repo):
        write(repo, item(body="a", signals=Signals(awaiting_me=True)))
        write(repo, item(body="b", signals=Signals(awaiting_me=False)), run="run-2")
        archived = repo.revisions_for("outlook_mail:message:m1")[0]
        assert '"awaiting_me": true' in archived["signals_json"]


class TestClusterSupport:
    def test_existing_cluster_keys_are_readable(self, repo):
        source = item()
        write(repo, source, keys={source.item_key: "jira:ORCH-1"})
        assert repo.cluster_keys_for([source.item_key]) == {source.item_key: "jira:ORCH-1"}

    def test_missing_keys_are_absent_not_guessed(self, repo):
        assert repo.cluster_keys_for(["nope"]) == {}

    def test_empty_input_does_no_query(self, repo):
        assert repo.cluster_keys_for([]) == {}

    def test_more_than_the_sqlite_variable_limit(self, repo):
        """A wide catch-up run can exceed SQLite's 999-variable default."""
        items = [item(f"m{i}") for i in range(1200)]
        write(repo, *items)
        found = repo.cluster_keys_for([i.item_key for i in items])
        assert len(found) == 1200

    def test_known_projects_come_from_jira_items(self, repo):
        write(repo, item("ORCH-1", source="jira", scope="ORCH"))
        assert repo.known_jira_projects() == frozenset({"ORCH"})

    def test_other_sources_do_not_contribute_projects(self, repo):
        write(repo, item("m1", scope="inbox"))
        assert repo.known_jira_projects() == frozenset()


class TestAliases:
    def test_recorded_and_read_back(self, repo):
        repo.record_aliases({"github:o/r#7": "jira:ORCH-1"})
        assert repo.aliases() == {"github:o/r#7": "jira:ORCH-1"}

    def test_self_alias_is_not_written(self, repo):
        repo.record_aliases({"a": "a"})
        assert repo.aliases() == {}

    def test_re_recording_updates_rather_than_failing(self, repo):
        repo.record_aliases({"a": "b"})
        repo.record_aliases({"a": "c"})
        assert repo.aliases() == {"a": "c"}

    def test_empty_is_a_no_op(self, repo):
        assert repo.record_aliases({}) == 0

    def test_items_keep_their_cluster_key_through_a_merge(self, repo):
        """Merges are recorded, never applied. Rewriting items.cluster_key
        re-keys every task on it, which is how a completed task comes back."""
        source = item()
        write(repo, source, keys={source.item_key: "jira:ORCH-1"})
        repo.record_aliases({"jira:ORCH-1": "jira:DT-1"})
        assert repo.get(source.item_key)["cluster_key"] == "jira:ORCH-1"
