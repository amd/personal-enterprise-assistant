# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The ``associate`` stage (#22 section 4): tasks filed into projects by a model.

A fake router stands in for the model, so what is under test is everything
around it: what is sent, what is accepted back, and what is written.
"""

from __future__ import annotations

import json
import re

import pytest

from chief_of_staff.briefing import associate as associate_mod
from chief_of_staff.briefing.associate import (
    BATCH_SIZE,
    SYSTEM,
    associate_tasks,
    coerce_project,
)
from chief_of_staff.briefing.extract import Candidate, Intent
from chief_of_staff.config import ModelSettings, Tag
from chief_of_staff.errors import UpstreamError
from chief_of_staff.models.assignments import TOOL_BEARING_TAGS
from chief_of_staff.models.catalogue import target_for
from chief_of_staff.models.router import Completion
from chief_of_staff.storage.db import connect
from chief_of_staff.storage.migrate import migrate
from chief_of_staff.storage.projects_repo import ADMINISTRATIVE, ProjectsRepo
from chief_of_staff.storage.stage_log import (
    ASSOCIATE,
    EXTRACT,
    REVIEW,
    SYNC_STAGES,
    StageLog,
)
from chief_of_staff.storage.tasks_repo import TasksRepo, task_key

INDEX = re.compile(r"^\[(\d+)\] ", re.MULTILINE)
TITLED = re.compile(r"^\[(\d+)\] Task (\d+)$", re.MULTILINE)


def by_task(answers: dict[int, str]):
    """Answer by task number rather than batch index -- the batch order is the
    store's priority order, which a test should not depend on."""

    def answer(indices, prompt):
        return {
            index: answers[int(n)] for index, n in TITLED.findall(prompt) if int(n) in answers
        }

    return answer


class FakeRouter:
    """Answers each batch with whatever ``answer(indices, prompt)`` returns."""

    def __init__(self, answer=None):
        self.answer = answer or (lambda indices, prompt: {i: "none" for i in indices})
        self.calls: list[dict] = []

    def complete(self, tag, prompt, *, system="", **kw):
        indices = INDEX.findall(prompt)
        self.calls.append({"tag": tag, "prompt": prompt, "system": system, "indices": indices})
        reply = self.answer(indices, prompt)
        text = reply if isinstance(reply, str) else json.dumps(reply)
        return Completion(text=text, tag=tag)


@pytest.fixture
def conn(tmp_path):
    db = connect(tmp_path / "cos.db")
    migrate(db)
    return db


@pytest.fixture
def tasks(conn):
    return TasksRepo(conn)


@pytest.fixture
def projects(conn):
    return ProjectsRepo(conn)


def _make_tasks(conn, tasks: TasksRepo, n: int, *, start: int = 0) -> list[str]:
    keys = []
    for i in range(start, start + n):
        cluster = f"jira:ORCH-{i}"
        item = f"jira:issue:ORCH-{i}"
        conn.execute(
            """
            INSERT INTO items (item_key, source, kind, external_id, cluster_key, title, body,
                               content_hash, first_seen_run, last_seen_run, last_seen_at)
            VALUES (?, 'jira', 'issue', ?, ?, ?, ?, 'h', 'r0', 'r0', '2026-09-24T00:00:00Z')
            """,
            (item, f"ORCH-{i}", cluster, f"Issue {i}", f"Body of issue {i}"),
        )
        tasks.upsert_many(
            [Candidate(cluster, Intent.DO, f"Task {i}", "why", (item,))], run_id="r1"
        )
        keys.append(task_key(cluster, Intent.DO))
    return keys


def _run(tasks, router, *, run_id="run-a"):
    stages = StageLog(run_id=run_id)
    outcome = associate_tasks(tasks, router, run_id=run_id, stages=stages)
    span = next(s for s in stages.spans if s.name == ASSOCIATE)
    return outcome, span


class TestRouting:
    def test_the_tag_and_stage_exist_in_order(self):
        assert Tag.ASSOCIATE.value == "associate"
        assert SYNC_STAGES.index(ASSOCIATE) == SYNC_STAGES.index(EXTRACT) + 1
        assert SYNC_STAGES.index(REVIEW) == SYNC_STAGES.index(ASSOCIATE) + 1

    def test_the_default_is_gpt_6_sol_on_the_cloud(self):
        settings = ModelSettings()
        spec = settings.assignments[Tag.ASSOCIATE]
        assert spec.budget_param == "max_completion_tokens"
        assert target_for(settings, Tag.ASSOCIATE) == "amdoai.gpt-6-sol"

    def test_it_is_not_tool_bearing(self):
        assert Tag.ASSOCIATE not in TOOL_BEARING_TAGS
        assert ModelSettings().assignments[Tag.ASSOCIATE].tool_params == {}


class TestClosedVocabulary:
    def test_coerce_returns_only_known_keys(self):
        keys = {"lemonade", ADMINISTRATIVE}
        assert coerce_project("lemonade", keys) == "lemonade"
        assert coerce_project(" Lemonade ", keys) == "lemonade"
        assert coerce_project("none", keys) is None
        assert coerce_project("brand-new-project", keys) is None
        assert coerce_project(7, keys) is None
        assert coerce_project(None, keys) is None

    def test_the_highest_ranked_match_wins_whatever_order_the_model_lists(self):
        ranked = ["specific", "broad", ADMINISTRATIVE]
        assert coerce_project(["broad", "specific"], ranked) == "specific"
        assert coerce_project(["administrative", "broad"], ranked) == "broad"
        assert coerce_project(["invented", "broad"], ranked) == "broad"
        assert coerce_project(["none"], ranked) is None
        assert coerce_project([], ranked) is None

    def test_overlapping_projects_resolve_by_the_users_order(self, conn, tasks, projects):
        """Both projects fit; the stage keeps the one ranked first, and a
        reorder flips it on the next sync."""
        projects.create("Aurora", "Anything about the Aurora chip")
        projects.create("Silicon", "Anything about any chip")
        keys = _make_tasks(conn, tasks, 1)
        both = FakeRouter(lambda idx, p: {i: ["silicon", "aurora"] for i in idx})

        _run(tasks, both)
        assert tasks.get(keys[0])["project_key"] == "aurora"

        projects.reorder(["silicon", "aurora"])
        _run(tasks, both, run_id="run-b")
        assert tasks.get(keys[0])["project_key"] == "silicon"

    def test_the_prompt_lists_projects_in_priority_order(self, conn, tasks, projects):
        projects.create("Zeta")
        projects.create("Alpha")
        _make_tasks(conn, tasks, 1)
        router = FakeRouter()
        _run(tasks, router)
        prompt = router.calls[0]["prompt"]
        assert "priority order" in prompt
        assert prompt.index("zeta:") < prompt.index("alpha:") < prompt.index("administrative:")
        assert "list every project key" in SYSTEM

    def test_none_and_unknown_become_other(self, conn, tasks, projects):
        lemonade = projects.create("Lemonade", "Anything about the Lemonade server").project_key
        keys = _make_tasks(conn, tasks, 4)
        answers = {0: lemonade, 1: "none", 2: "invented", 3: ADMINISTRATIVE}
        _run(tasks, FakeRouter(by_task(answers)))
        got = [tasks.get(k)["project_key"] for k in keys]
        assert got == [lemonade, None, None, ADMINISTRATIVE]
        assert {r["project_key"] for r in conn.execute("SELECT project_key FROM tasks")} <= {
            lemonade, ADMINISTRATIVE, None
        }
        assert ProjectsRepo(conn).keys() == {lemonade, ADMINISTRATIVE}

    def test_the_prompt_lists_projects_and_none(self, conn, tasks, projects):
        projects.create("Lemonade", "")
        _make_tasks(conn, tasks, 1)
        router = FakeRouter()
        _run(tasks, router)
        prompt = router.calls[0]["prompt"]
        assert "administrative: Administrative" in prompt
        assert "lemonade: Lemonade -- (no instructions" in prompt
        assert "- none:" in prompt
        assert "Task 0" in prompt and "Body of issue 0" in prompt
        assert "title alone" in SYSTEM


class TestBatching:
    def test_batches_of_twenty(self, conn, tasks):
        _make_tasks(conn, tasks, BATCH_SIZE + 5)
        router = FakeRouter()
        outcome, span = _run(tasks, router)
        assert BATCH_SIZE == 20
        assert [len(c["indices"]) for c in router.calls] == [20, 5]
        assert outcome.unassigned == 25
        assert span.items_in == 25 and span.items_out == 25

    def test_every_call_is_associate_with_a_system_message(self, conn, tasks):
        _make_tasks(conn, tasks, 45)
        router = FakeRouter()
        _run(tasks, router)
        assert len(router.calls) == 3
        assert all(c["tag"] is Tag.ASSOCIATE for c in router.calls)
        assert all(c["system"] == SYSTEM and c["system"].strip() for c in router.calls)

    def test_the_stage_runs_with_no_user_projects(self, conn, tasks, projects):
        assert projects.keys() == {ADMINISTRATIVE}
        keys = _make_tasks(conn, tasks, 1)
        router = FakeRouter(lambda idx, p: {"1": ADMINISTRATIVE})
        _run(tasks, router)
        assert len(router.calls) == 1
        assert tasks.get(keys[0])["project_key"] == ADMINISTRATIVE


class TestLocks:
    def test_a_lock_landing_mid_run_wins(self, conn, tasks, projects):
        lemonade = projects.create("Lemonade").project_key
        keys = _make_tasks(conn, tasks, 2)

        def answer(indices, prompt):
            # The user moves task 0 while the model is thinking.
            tasks.edit(keys[0], "project_key", ADMINISTRATIVE)
            return {i: lemonade for i in indices}

        outcome, span = _run(tasks, FakeRouter(answer))
        first = tasks.get(keys[0])
        assert first["project_key"] == ADMINISTRATIVE and first["project_locked"] == 1
        assert tasks.get(keys[1])["project_key"] == lemonade
        assert outcome.locked == 1
        written = {c["task_key"]: c["written"] for c in span.detail["choices"]}
        assert written == {keys[0]: False, keys[1]: True}

    def test_a_locked_task_is_never_sent(self, conn, tasks):
        keys = _make_tasks(conn, tasks, 2)
        tasks.edit(keys[0], "project_key", ADMINISTRATIVE)
        router = FakeRouter()
        _run(tasks, router)
        assert len(router.calls) == 1 and router.calls[0]["indices"] == ["1"]
        assert "Task 0" not in router.calls[0]["prompt"]

    def test_a_project_deleted_mid_run_does_not_fail_the_sync(self, conn, tasks, projects):
        """The model may answer with a project the user deleted while it was
        thinking. Writing it would break the foreign key; the task is left
        unstamped instead, and is due again because the projects changed."""
        lemonade = projects.create("Lemonade").project_key
        keys = _make_tasks(conn, tasks, 1)

        def answer(indices, prompt):
            projects.delete(lemonade)
            return {i: lemonade for i in indices}

        outcome, _ = _run(tasks, FakeRouter(answer))
        row = tasks.get(keys[0])
        assert (row["project_key"], row["project_basis"]) == (None, "")
        assert outcome.unanswered == 1
        assert [r["task_key"] for r in tasks.due_for_association(projects.digest())] == keys

    def test_assign_project_refuses_a_missing_project(self, conn, tasks):
        keys = _make_tasks(conn, tasks, 1)
        assert not tasks.assign_project(keys[0], "ghost", "b")
        assert tasks.get(keys[0])["project_key"] is None


class TestFailure:
    @pytest.mark.parametrize(
        "behaviour", ["unparseable", "not-an-object", "upstream"]
    )
    def test_a_failed_batch_is_not_stamped_and_is_retried(
        self, conn, tasks, monkeypatch, behaviour
    ):
        keys = _make_tasks(conn, tasks, 1)
        tasks.assign_project(keys[0], ADMINISTRATIVE, "old-basis")
        events = []
        monkeypatch.setattr(
            associate_mod, "emit", lambda name, **kw: events.append((name, kw))
        )

        def broken(indices, prompt):
            if behaviour == "upstream":
                raise UpstreamError("lemonade", 500, "boom")
            return "no json here" if behaviour == "unparseable" else '["lemonade"]'

        outcome, span = _run(tasks, FakeRouter(broken))
        row = tasks.get(keys[0])
        assert row["project_key"] == ADMINISTRATIVE and row["project_basis"] == "old-basis"
        assert outcome.failed_batches == 1
        assert span.outcome == "degraded" and span.detail["failures"] == 1
        assert [name for name, _ in events] == ["associate.failed"]

        router = FakeRouter()
        _run(tasks, router, run_id="run-b")
        assert len(router.calls) == 1
        assert tasks.get(keys[0])["project_key"] is None

    def test_one_failed_batch_does_not_stop_the_next(self, conn, tasks):
        _make_tasks(conn, tasks, 25)
        seen = []

        def answer(indices, prompt):
            seen.append(len(indices))
            if len(seen) == 1:
                raise UpstreamError("lemonade", 500, "boom")
            return {i: ADMINISTRATIVE for i in indices}

        outcome, _ = _run(tasks, FakeRouter(answer))
        assert seen == [20, 5]
        assert outcome.failed_batches == 1 and outcome.assigned == 5

    def test_an_unanswered_index_is_left_for_next_time(self, conn, tasks):
        keys = _make_tasks(conn, tasks, 2)
        outcome, _ = _run(tasks, FakeRouter(by_task({0: ADMINISTRATIVE})))
        assert outcome.unanswered == 1
        assert tasks.get(keys[1])["project_basis"] == ""
        router = FakeRouter()
        _run(tasks, router, run_id="run-b")
        assert router.calls[0]["indices"] == ["1"] and "Task 1" in router.calls[0]["prompt"]


class TestOnlyChangesAreResent:
    def test_a_second_run_with_no_changes_sends_nothing(self, conn, tasks):
        _make_tasks(conn, tasks, 3)
        _run(tasks, FakeRouter())
        router = FakeRouter()
        outcome, span = _run(tasks, router, run_id="run-b")
        assert router.calls == []
        assert outcome.due == 0
        assert span.items_in == 0 and span.outcome == "ok"
        assert span.detail["reason"] == "nothing due"

    def test_a_project_change_resends_everything(self, conn, tasks, projects):
        _make_tasks(conn, tasks, 3)
        _run(tasks, FakeRouter())
        projects.create("Lemonade", "Lemonade server work")
        router = FakeRouter()
        _, span = _run(tasks, router, run_id="run-b")
        assert len(router.calls) == 1 and len(router.calls[0]["indices"]) == 3
        assert span.items_in == 3

    def test_new_evidence_resends_only_that_task(self, conn, tasks):
        keys = _make_tasks(conn, tasks, 2)
        _run(tasks, FakeRouter())
        conn.execute(
            """
            INSERT INTO items (item_key, source, kind, external_id, cluster_key, title,
                               content_hash, first_seen_run, last_seen_run, last_seen_at)
            VALUES ('jira:comment:x', 'jira', 'comment', 'x', 'jira:ORCH-1', 'c', 'h',
                    'r2', 'r2', '2026-09-25T00:00:00Z')
            """
        )
        tasks.upsert_many(
            [Candidate("jira:ORCH-1", Intent.DO, "Task 1", "why",
                       ("jira:issue:ORCH-1", "jira:comment:x"))],
            run_id="r2",
        )
        router = FakeRouter()
        _run(tasks, router, run_id="run-b")
        assert len(router.calls) == 1 and router.calls[0]["indices"] == ["1"]
        assert "Task 1" in router.calls[0]["prompt"]
        assert tasks.get(keys[0])["project_basis"] != ""


class TestStageDetail:
    def test_the_choice_per_task_is_recorded(self, conn, tasks, projects):
        lemonade = projects.create("Lemonade").project_key
        keys = _make_tasks(conn, tasks, 2)
        _, span = _run(tasks, FakeRouter(by_task({0: lemonade, 1: "none"})))
        choices = {c["task_key"]: c["project_key"] for c in span.detail["choices"]}
        assert choices == {keys[0]: lemonade, keys[1]: None}
        assert span.detail["assigned"] == 1 and span.detail["unassigned"] == 1
        assert span.tag in ("", Tag.ASSOCIATE.value)

    def test_the_detail_survives_storage(self, conn, tasks):
        from chief_of_staff.storage.stages_repo import StagesRepo

        keys = _make_tasks(conn, tasks, 1)
        stages = StageLog(run_id="run-x")
        associate_tasks(
            tasks, FakeRouter(lambda idx, p: {"1": ADMINISTRATIVE}),
            run_id="run-x", stages=stages,
        )
        repo = StagesRepo(conn)
        stages.flush(repo, run_id="run-x")
        stored = [s for s in repo.for_run("run-x") if s.stage == ASSOCIATE]
        assert stored[0].detail["choices"][0]["task_key"] == keys[0]
        assert stored[0].detail["choices"][0]["project_key"] == ADMINISTRATIVE

class TestCollectRunsTheStage:
    def _collect(self, conn, monkeypatch, router, run_id):
        from chief_of_staff.briefing import collect as mod
        from chief_of_staff.connectors.base import FetchResult, Outcome
        from chief_of_staff.storage.items_repo import ItemsRepo
        from chief_of_staff.storage.runs_repo import RunsRepo
        from chief_of_staff.storage.scopes_repo import ScopesRepo
        from chief_of_staff.storage.stages_repo import StagesRepo
        from chief_of_staff.time_utils import compute_window

        class Quiet:
            name = "quiet"

            def fetch(self, ctx):
                return FetchResult(source=self.name, items=[], outcome=Outcome.OK)

        monkeypatch.setattr(mod, "for_collection", lambda *_: [Quiet()])
        monkeypatch.setattr(mod, "resolve_identity", lambda *a, **k: mod.Identity())
        monkeypatch.setattr(mod, "GraphClient", lambda: None)
        mod.collect(
            compute_window("UTC"),
            items_repo=ItemsRepo(conn),
            scopes_repo=ScopesRepo(conn),
            runs_repo=RunsRepo(conn),
            tasks_repo=TasksRepo(conn),
            stages_repo=StagesRepo(conn),
            router=router,
            run_id=run_id,
            with_chain=False,
            narrate=False,
            review=False,
        )
        return {s.stage: s for s in StagesRepo(conn).for_run(run_id)}

    def test_due_tasks_are_assigned_even_on_a_quiet_pass(self, conn, tasks, monkeypatch):
        keys = _make_tasks(conn, tasks, 2)
        router = FakeRouter(lambda idx, p: {i: ADMINISTRATIVE for i in idx})
        stages = self._collect(conn, monkeypatch, router, "run-q")
        assert stages[ASSOCIATE].items_in == 2 and stages[ASSOCIATE].outcome == "ok"
        assert stages[ASSOCIATE].seq == stages[EXTRACT].seq + 1
        assert [c["tag"] for c in router.calls].count(Tag.ASSOCIATE) == 1
        assert all(tasks.get(k)["project_key"] == ADMINISTRATIVE for k in keys)

        again = self._collect(conn, monkeypatch, FakeRouter(), "run-r")
        assert again[ASSOCIATE].items_in == 0

    def test_no_router_skips_it(self, conn, tasks, monkeypatch):
        _make_tasks(conn, tasks, 1)
        stages = self._collect(conn, monkeypatch, None, "run-n")
        assert stages[ASSOCIATE].outcome == "skipped"
        assert stages[ASSOCIATE].detail["reason"] == "no router"
