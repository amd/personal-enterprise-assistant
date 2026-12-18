# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Independent weekly timesheet occurrences stay evidence-bound."""

from __future__ import annotations

import pytest

from chief_of_staff.briefing.extract import Candidate, Intent
from chief_of_staff.briefing.occurrences import (
    cluster_for_timesheet_week,
    timesheet_week,
    timesheet_week_from_text,
    timesheet_week_groups,
)
from chief_of_staff.connectors.base import Item
from chief_of_staff.storage.db import connect
from chief_of_staff.storage.migrate import migrate
from chief_of_staff.storage.tasks_repo import DONE, TasksRepo, task_key

CLUSTER = "outlook_mail:thread:timesheet-reminders"


def item(period: str) -> Item:
    return Item(
        source="outlook_mail",
        kind="message",
        external_id=period,
        title=f"Timesheet reminder for the week of {period}",
    )


def candidate(cluster_key: str) -> Candidate:
    return Candidate(cluster_key, Intent.DO, "Submit the timesheet")


@pytest.fixture
def repo(tmp_path) -> TasksRepo:
    conn = connect(tmp_path / "cos.db")
    migrate(conn)
    return TasksRepo(conn)


def test_explicit_timesheet_periods_normalize_to_one_iso_week():
    assert timesheet_week_from_text("Timesheet", "For 2026-W02") == "2026-W02"
    assert timesheet_week_from_text("Timesheet", "Week of 2026-01-05") == "2026-W02"
    assert timesheet_week_from_text("Timesheet", "Period 2026-01-05 to 2026-01-11") == "2026-W02"


def test_plain_due_date_or_an_unrelated_period_never_creates_an_occurrence():
    assert timesheet_week_from_text("Timesheet", "Due 2026-01-09") is None
    assert timesheet_week_from_text("Project update", "Week of 2026-01-05") is None


def test_multiple_explicit_weeks_do_not_have_one_shared_occurrence():
    assert timesheet_week([item("2026-01-05"), item("2026-01-12")]) is None


def test_two_explicit_weeks_in_one_thread_are_grouped_before_extraction():
    first = item("2026-01-05")
    second = item("2026-01-12")
    groups = timesheet_week_groups([first, second])

    assert groups == {"2026-W02": (first,), "2026-W03": (second,)}


def test_an_unscoped_reminder_blocks_a_multiweek_split():
    reminder = Item(
        source="outlook_mail",
        kind="message",
        external_id="late",
        title="Timesheet reminder",
    )
    assert timesheet_week_groups([item("2026-01-05"), reminder]) is None


def test_same_week_reminder_keeps_the_completed_legacy_task(repo: TasksRepo):
    first_week = timesheet_week([item("2026-01-05")])
    assert first_week == "2026-W02"
    first_cluster = cluster_for_timesheet_week(CLUSTER, first_week, legacy_week=None)
    repo.upsert_many([candidate(first_cluster)], run_id="first")
    original_key = task_key(first_cluster, Intent.DO)
    repo.set_status(original_key, DONE)

    late_cluster = cluster_for_timesheet_week(CLUSTER, first_week, legacy_week=first_week)
    repo.upsert_many([candidate(late_cluster)], run_id="late-reminder")

    assert late_cluster == CLUSTER
    assert repo.count() == 1
    assert repo.get(original_key)["status"] == DONE


def test_a_later_explicit_week_in_the_same_thread_has_one_new_stable_task(repo: TasksRepo):
    first_week = timesheet_week([item("2026-01-05")])
    later_week = timesheet_week([item("2026-01-12")])
    assert (first_week, later_week) == ("2026-W02", "2026-W03")
    repo.upsert_many([candidate(CLUSTER)], run_id="first")

    later_cluster = cluster_for_timesheet_week(CLUSTER, later_week, legacy_week=first_week)
    repo.upsert_many([candidate(later_cluster)], run_id="later")
    repo.upsert_many([candidate(later_cluster)], run_id="later-replay")

    assert later_cluster == f"{CLUSTER}:week:2026-W03"
    assert repo.count() == 2
    assert task_key(CLUSTER, Intent.DO) != task_key(later_cluster, Intent.DO)


def test_collection_splits_two_periods_same_batch_and_preserves_completed_replay(repo):
    from chief_of_staff.briefing.collect import _occurrence_clusters
    from chief_of_staff.storage.items_repo import ItemsRepo

    first, second = item("2026-01-05"), item("2026-01-12")
    ItemsRepo(repo.conn).upsert_many(
        [first, second],
        cluster_keys={first.item_key: CLUSTER, second.item_key: CLUSTER},
        run_id="r",
    )
    grouped = _occurrence_clusters({CLUSTER: [second, first]}, repo)
    assert set(grouped) == {CLUSTER, CLUSTER + ":week:2026-W03"}
    candidates = [
        Candidate(key, Intent.DO, "Submit timesheet", item_keys=tuple(i.item_key for i in items))
        for key, items in grouped.items()
    ]
    repo.upsert_many(candidates, run_id="r")
    original = task_key(CLUSTER, Intent.DO)
    repo.set_status(original, DONE)
    replay = _occurrence_clusters({CLUSTER: [first, second]}, repo)
    repo.upsert_many(
        [
            Candidate(
                key, Intent.DO, "Submit timesheet", item_keys=tuple(i.item_key for i in items)
            )
            for key, items in replay.items()
        ],
        run_id="r2",
    )
    assert repo.count() == 2
    assert repo.get(original)["status"] == DONE
