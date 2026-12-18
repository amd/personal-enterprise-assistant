# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Task ownership and priority follow source time, including ignored replies."""

from datetime import UTC, datetime, timedelta

import pytest

from chief_of_staff.briefing.collect import extract_tasks, rank_and_compose
from chief_of_staff.briefing.extract import Candidate, Intent
from chief_of_staff.config import Tag
from chief_of_staff.connectors.base import Item, Signals
from chief_of_staff.models.router import Completion
from chief_of_staff.storage.db import connect
from chief_of_staff.storage.items_repo import ItemsRepo
from chief_of_staff.storage.migrate import migrate
from chief_of_staff.storage.notes_repo import NotesRepo
from chief_of_staff.storage.tasks_repo import TasksRepo, task_key
from chief_of_staff.time_utils import Window, isoformat

NOW = datetime(2026, 11, 3, tzinfo=UTC)
WINDOW = Window(NOW, NOW + timedelta(days=1), 24, "manual")


def message(n, text, *, mine=False, source="teams", deadline=False):
    return Item(
        source=source,
        kind="message",
        external_id=str(n),
        thread_key="thread",
        title="Release",
        body=text,
        created_at=NOW + timedelta(minutes=n),
        signals=Signals(
            is_recent=True, i_authored=mine, awaiting_me=not mine, has_deadline=deadline
        ),
    )


class Router:
    def __init__(self, result):
        self.result = result

    def complete(self, tag, prompt, **kwargs):
        return Completion(text="ACTION" if tag == Tag.CLASSIFY else self.result, tag=tag)


@pytest.mark.parametrize("source", ["teams", "outlook_mail"])
def test_outgoing_question_and_incoming_answers_do_not_create_decisions(source):
    ask = message(1, "Which build should we use?", mine=True, source=source)
    reply = message(2, "The second one.", source=source)
    router = Router('[{"intent":"decide","title":"Choose a build"}]')
    for items in ([ask], [ask, reply], [reply, ask]):
        assert not extract_tasks({"t": items}, router).candidates
    new = message(3, "Can you decide which branch to ship?", source=source)
    assert extract_tasks({"t": [ask, new, reply]}, router).candidates


def test_attendance_is_not_preparation_and_a_promise_survives_an_empty_answer():
    invite = message(1, "Please join office hours.", source="outlook_calendar")
    assert not extract_tasks(
        {"t": [invite]}, Router('[{"intent":"do","title":"Join office hours"}]')
    ).candidates
    prep = message(2, "Please prepare the demo.", source="outlook_calendar")
    assert extract_tasks(
        {"t": [prep]}, Router('[{"intent":"attend","title":"Prepare the demo"}]')
    ).candidates
    promise = message(3, "I will publish the report tomorrow.", mine=True)
    [task] = extract_tasks({"t": [promise]}, Router("[]")).candidates
    assert task.title == "Publish the report tomorrow"
    assert task.item_keys == (promise.item_key,)


@pytest.fixture
def repo(tmp_path):
    db = connect(tmp_path / "tasks.db")
    migrate(db)
    try:
        yield TasksRepo(db)
    finally:
        db.close()


def update(repo, cluster, item, *, create=False):
    ItemsRepo(repo.conn).upsert_many([item], cluster_keys={item.item_key: cluster}, run_id="sync")
    if create:
        repo.upsert_many(
            [Candidate(cluster, Intent.DO, "Publish report", item_keys=(item.item_key,))],
            run_id="sync",
        )
    else:
        repo.link_thread_updates({cluster: [item]}, "sync")
    rank_and_compose(repo, None, run_id="sync", window=WINDOW, narrate=False)
    return repo.get(task_key(cluster, Intent.DO))


def test_latest_evidence_controls_deductions_and_never_overwrites_manual_work(repo):
    request = message(1, "Please publish by Friday.", deadline=True)
    first = update(repo, "a", request, create=True)
    key = first["task_key"]
    waiting = update(repo, "a", message(2, "I will publish, waiting for access.", mine=True))
    assert waiting["rank_penalty"] == 20
    assert waiting["priority"] == waiting["rank_baseline"] - 20
    assert waiting["rank_baseline"] < first["rank_baseline"]
    blocked = update(repo, "a", message(4, "Publish is blocked by a dependency."))
    assert blocked["rank_penalty"] == 25
    assert blocked["priority"] == blocked["rank_baseline"] - 25
    assert update(repo, "a", message(5, "Thanks."))["rank_penalty"] == 25
    replay = update(repo, "a", message(3, "Can you publish by Monday?", deadline=True))
    assert replay["priority"] == blocked["priority"]
    assert not repo.rank_facts(replay)[0]["has_deadline"]
    NotesRepo(repo.conn).upsert(
        "task", key, "blocker", "Blocked on access", source_at=isoformat(NOW)
    )
    cleared = update(repo, "a", message(6, "Access granted. Please publish now."))
    assert cleared["rank_penalty"] == 0
    assert cleared["priority"] == cleared["rank_baseline"]
    assert repo.edit(key, "priority", 95)
    assert repo.edit(key, "title", "Custom title")
    moved = update(repo, "a", message(7, "Reassigned to Jo."))
    assert moved["priority"] == 95 and moved["title"] == "Custom title"
    assert not repo.rank_facts(moved)[0]["awaiting_me"]
    assert len(repo.open_tasks()) == 1
    repo.set_status(key, "done")
    done = update(repo, "a", message(8, "Please publish."))
    assert done["status"] == "done" and done["completed_at"]


def test_filtered_suggestion_keeps_handle_history_and_can_become_relevant_again(repo):
    first = update(repo, "a", message(1, "Please publish."), create=True)
    key = first["task_key"]
    old = update(repo, "a", message(2, "No further action needed."))
    assert not repo.open_tasks()
    assert old["status"] == "open" and not old["suppressed"]
    assert repo.get_by_handle(first["handle"])["task_key"] == key
    assert len(repo.evidence_for(key)) == 2 and repo.history_for(key)
    update(repo, "a", message(3, "Thanks!"))
    assert not repo.open_tasks()
    latest = update(repo, "a", message(4, "Can you publish the revised version?"))
    assert repo.open_tasks()[0]["handle"] == latest["handle"] == first["handle"]
    note = NotesRepo(repo.conn)
    note.upsert(
        "task",
        key,
        "blocker",
        "Blocked by permissions",
        source_at=isoformat(NOW + timedelta(days=1)),
    )
    repo.edit(key, "priority", 99)
    other = update(repo, "b", message(5, "Please prepare this."), create=True)
    assert [r["task_key"] for r in repo.open_tasks()] == [other["task_key"], key]
    assert repo.get(key)["rank_penalty"] == 25


def test_answer_in_later_sync_uses_same_thread_and_preserves_prior_ownership(repo):
    items = ItemsRepo(repo.conn)
    ask = message(1, "What do you recommend?", mine=True)
    reply = message(2, "The revised build.")
    for item in [ask, reply]:
        items.upsert_many([item], cluster_keys={item.item_key: "a"}, run_id="sync")
    router = Router('[{"intent":"decide","title":"Choose a build"}]')
    assert not extract_tasks({"a": [reply]}, router, items_repo=items).candidates
    assert extract_tasks({"other": [reply]}, router, items_repo=items).candidates
    first = update(repo, "b", message(3, "I will prepare the slides.", mine=True), create=True)
    update(repo, "b", message(4, "Could you send the template?", mine=True))
    assert repo.open_tasks()[0]["handle"] == first["handle"]
    update(repo, "b", message(5, "Here is the template."))
    assert repo.open_tasks()[0]["handle"] == first["handle"]
    update(repo, "b", message(6, "Reassigned to Jo."))
    assert not repo.open_tasks()
