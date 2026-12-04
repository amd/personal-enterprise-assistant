# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Reading a pull request's diff and reviewing it.

The expensive half of this stage is a cloud completion and the cheap half is a
GitHub read, so most of what is worth asserting here is about *not* making the
expensive call. ``TestTheSkip`` is the load-bearing class: the whole reason
this can run every thirty minutes is that a pull request nobody has touched
costs one cheap request and no model call at all, and a regression there would
not fail anything -- it would simply quietly multiply the gateway bill by the
number of passes in a day.

``TestBudget`` covers the other failure that is silent by construction: a
review of part of a change that does not say it is partial reads exactly like
a review of the whole change.
"""

from __future__ import annotations

import pytest

from chief_of_staff.briefing.extract import Candidate, Intent
from chief_of_staff.briefing.review import (
    budget,
    build_review_prompt,
    diff_hash,
    parse_files,
    review_pull_requests,
)
from chief_of_staff.config import Tag
from chief_of_staff.errors import RateLimited, UpstreamError
from chief_of_staff.storage.db import connect
from chief_of_staff.storage.migrate import migrate
from chief_of_staff.storage.reviews_repo import ReviewsRepo, ReviewTarget
from chief_of_staff.storage.stage_log import REVIEW, StageLog
from chief_of_staff.storage.tasks_repo import TasksRepo

PATCH = "@@ -1,3 +1,4 @@\n def go():\n-    return 1\n+    return 2\n"


def pr_payload(filename: str = "app.py", patch: str = PATCH, **kw) -> dict:
    return {
        "filename": filename,
        "patch": patch,
        "additions": kw.get("additions", 1),
        "deletions": kw.get("deletions", 1),
        **{k: v for k, v in kw.items() if k not in ("additions", "deletions")},
    }


class FakeRouter:
    """Enough of ``ModelRouter`` for the review stage: a ``.complete`` that
    answers with fixed text and remembers every tag it was asked for."""

    def __init__(self, text: str = "## Looks fine\nSeems reasonable.") -> None:
        self.text = text
        self.calls: list[Tag] = []
        self.prompts: list[str] = []

    def complete(self, tag, prompt, *, system="", **kw):
        from chief_of_staff.models.router import Completion

        self.calls.append(tag)
        self.prompts.append(prompt)
        return Completion(text=self.text, tag=tag, route_to="amdoai.gpt-6-sol")


class FakeGitHub:
    """A GitHub client that answers ``/pulls/N/files`` from a dict, and can be
    told to fail for one repository."""

    def __init__(self, files: dict[str, list[dict]] | None = None, fail: dict | None = None):
        self.files = files or {}
        self.fail = fail or {}
        self.paths: list[str] = []

    def get(self, path, params=None):
        self.paths.append(path)
        for needle, error in self.fail.items():
            if needle in path:
                raise error
        return self.files.get(path, [pr_payload()])


@pytest.fixture
def store(tmp_path):
    """A database with one GitHub review task and one mail review task.

    Both are `intent=review` and open, so the only thing separating them is
    the evidence -- which is exactly the discrimination the targets query has
    to make."""
    conn = connect(tmp_path / "cos.db")
    migrate(conn)

    conn.execute(
        """
        INSERT INTO items (item_key, source, kind, external_id, cluster_key, title,
                           url, content_hash, first_seen_run, last_seen_run,
                           last_seen_at, raw_json)
        VALUES ('github:pull_request:amd/tools#412', 'github', 'pull_request',
                'amd/tools#412', 'c-pr', 'Add retry backoff',
                'https://github.com/amd/tools/pull/412', 'h', 'r0', 'r0',
                '2026-09-24T00:00:00Z',
                '{"repo": "amd/tools", "number": 412, "is_pull_request": true}')
        """
    )
    conn.execute(
        """
        INSERT INTO items (item_key, source, kind, external_id, cluster_key, title,
                           content_hash, first_seen_run, last_seen_run, last_seen_at)
        VALUES ('outlook_mail:message:m1', 'outlook_mail', 'message', 'm1',
                'c-mail', 'Please review the spec', 'h', 'r0', 'r0',
                '2026-09-24T00:00:00Z')
        """
    )
    TasksRepo(conn).upsert_many(
        [
            Candidate(
                cluster_key="c-pr",
                intent=Intent.REVIEW,
                title="Review Dana's PR #412",
                item_keys=("github:pull_request:amd/tools#412",),
            ),
            Candidate(
                cluster_key="c-mail",
                intent=Intent.REVIEW,
                title="Review the launch spec",
                item_keys=("outlook_mail:message:m1",),
            ),
        ],
        run_id="r0",
    )
    return conn


class TestTargets:
    def test_a_pull_request_review_task_is_a_target(self, store):
        targets = ReviewsRepo(store).targets()
        assert [t.pr for t in targets] == ["amd/tools#412"]
        assert targets[0].url == "https://github.com/amd/tools/pull/412"

    def test_a_review_task_on_a_mail_is_not(self, store):
        """"Review the launch spec" is a real review task with no code behind
        it. Silently absent, not an error -- there is nothing to fetch."""
        assert all(t.title != "Review the launch spec" for t in ReviewsRepo(store).targets())

    def test_a_non_review_intent_on_the_same_pull_request_is_not(self, store):
        """A `do` task extracted from the same PR is somebody's own work on
        it, not a review owed to its author."""
        TasksRepo(store).upsert_many(
            [
                Candidate(
                    cluster_key="c-pr",
                    intent=Intent.DO,
                    title="Rebase the PR",
                    item_keys=("github:pull_request:amd/tools#412",),
                )
            ],
            run_id="r1",
        )
        assert [t.title for t in ReviewsRepo(store).targets()] == ["Review Dana's PR #412"]

    def test_a_completed_task_is_not(self, store):
        repo = TasksRepo(store)
        key = ReviewsRepo(store).targets()[0].task_key
        repo.set_status(key, "done")
        assert ReviewsRepo(store).targets() == []

    def test_an_item_with_no_usable_repo_and_number_is_skipped(self, store):
        """Rather than coerced. Guessing a number would fetch a real but
        unrelated pull request and file a confident review of the wrong code."""
        store.execute(
            "UPDATE items SET raw_json = '{\"repo\": \"amd/tools\"}' "
            "WHERE source = 'github'"
        )
        assert ReviewsRepo(store).targets() == []

    def test_the_limit_is_honoured(self, store):
        assert ReviewsRepo(store).targets(limit=0) == []


class TestFind:
    """`cos review` prints a twelve-character key and `--show` has to accept
    it. A lookup that only takes the full 32 characters rejects the exact
    string the table just invited the reader to copy."""

    @pytest.fixture
    def stored(self, store):
        reviews = ReviewsRepo(store)
        review_pull_requests(reviews, FakeRouter("## Looks fine\nok"), github=FakeGitHub())
        return reviews

    def test_the_full_key_works(self, stored):
        key = stored.targets()[0].task_key
        assert stored.find(key) is not None

    def test_the_truncated_key_the_table_prints_works(self, stored):
        key = stored.targets()[0].task_key
        assert stored.find(key[:12]) == stored.get(key)

    def test_repo_and_number_works(self, stored):
        assert stored.find("amd/tools#412") == stored.get(stored.targets()[0].task_key)

    def test_an_unknown_needle_is_none_rather_than_a_wrong_review(self, stored):
        assert stored.find("zzzzzzzz") is None
        assert stored.find("amd/tools#999") is None


class TestParseFiles:
    def test_a_binary_file_is_dropped(self):
        """GitHub omits `patch` for a binary file. A filename with no content
        invites a model to invent an opinion about it."""
        files = parse_files([pr_payload(), {"filename": "logo.png", "additions": 0}])
        assert [f.filename for f in files] == ["app.py"]

    def test_a_non_list_payload_is_empty_rather_than_an_error(self):
        assert parse_files({"message": "Not Found"}) == []


class TestDiffHash:
    def test_the_same_diff_hashes_the_same(self):
        files = parse_files([pr_payload()])
        assert diff_hash(files) == diff_hash(parse_files([pr_payload()]))

    def test_order_does_not_matter(self):
        """GitHub's ordering is stable today, and a hash that depends on it
        would re-review the whole backlog the day it is not."""
        a = parse_files([pr_payload("a.py"), pr_payload("b.py")])
        b = parse_files([pr_payload("b.py"), pr_payload("a.py")])
        assert diff_hash(a) == diff_hash(b)

    def test_changing_a_line_changes_the_hash(self):
        before = parse_files([pr_payload()])
        after = parse_files([pr_payload(patch=PATCH + "+    # and log it\n")])
        assert diff_hash(before) != diff_hash(after)

    def test_it_is_of_the_full_patch_not_the_budgeted_one(self):
        """So raising the budget later does not invalidate every stored
        review, and lowering it does not hide a real change."""
        big = parse_files([pr_payload(patch="x" * 50_000)])
        assert diff_hash(budget(big, total_chars=100).files) != diff_hash(big)


class TestBudget:
    def test_a_small_diff_passes_through_whole(self):
        result = budget(parse_files([pr_payload()]))
        assert result.omitted == 0
        assert result.files[0].patch == PATCH
        assert not result.files[0].truncated

    def test_files_past_the_budget_are_counted_not_silently_dropped(self):
        files = parse_files([pr_payload("a.py", "x" * 100), pr_payload("b.py"), pr_payload("c.py")])
        result = budget(files, total_chars=100)
        assert [f.filename for f in result.files] == ["a.py"]
        assert result.omitted == 2

    def test_one_huge_file_cannot_eat_the_whole_budget(self):
        """Truncated with a marker rather than dropped: a big file is usually
        the important one, and half of it beats none as long as the model is
        told which it got."""
        files = parse_files([pr_payload("vendor.js", "x" * 50_000), pr_payload("app.py")])
        result = budget(files, per_file_chars=1_000)
        assert [f.filename for f in result.files] == ["vendor.js", "app.py"]
        assert result.files[0].truncated
        assert len(result.files[0].patch) == 1_000

    def test_the_prompt_says_when_files_were_left_out(self):
        """A model that does not know it saw a partial change will write
        'nothing here handles the migration' about a file it was never shown."""
        target = ReviewTarget("k", "Review it", "amd/tools", 412, "")
        files = parse_files([pr_payload("a.py", "x" * 100), pr_payload("b.py")])
        prompt = build_review_prompt(target, budget(files, total_chars=100))
        assert "1 further changed file(s) were too large" in prompt

    def test_the_prompt_says_when_a_file_was_truncated(self):
        target = ReviewTarget("k", "Review it", "amd/tools", 412, "")
        files = parse_files([pr_payload("vendor.js", "x" * 5_000)])
        prompt = build_review_prompt(target, budget(files, per_file_chars=100))
        assert "truncated" in prompt

    def test_a_whole_prompt_names_the_pull_request_and_the_files(self):
        target = ReviewTarget("k", "Add retry backoff", "amd/tools", 412, "")
        prompt = build_review_prompt(target, budget(parse_files([pr_payload()])))
        assert "amd/tools#412" in prompt
        assert "Add retry backoff" in prompt
        assert "### app.py" in prompt
        assert PATCH.strip() in prompt


class TestTheStage:
    def test_it_writes_a_review_and_stores_what_produced_it(self, store):
        reviews, router = ReviewsRepo(store), FakeRouter("## Blocking\nNo jitter.")
        outcome = review_pull_requests(reviews, router, run_id="r1", github=FakeGitHub())

        assert outcome.reviewed == 1
        assert router.calls == [Tag.CODE_REVIEW]
        stored = reviews.get(reviews.targets()[0].task_key)
        assert stored is not None
        assert stored.review_md == "## Blocking\nNo jitter."
        assert stored.model == "amdoai.gpt-6-sol"
        assert stored.pr == "amd/tools#412"
        assert stored.run_id == "r1"

    def test_nothing_to_review_is_a_skipped_stage_not_an_absence(self, store):
        """A gap in the stage list reads as 'never happened' or, worse,
        'instant'."""
        store.execute("UPDATE tasks SET status = 'done'")
        stages = StageLog()
        review_pull_requests(ReviewsRepo(store), FakeRouter(), stages=stages, github=FakeGitHub())
        span = next(s for s in stages.spans if s.name == REVIEW)
        assert span.outcome == "skipped"
        assert span.detail["reason"]

    def test_a_pull_request_of_only_binary_files_asks_no_model(self, store):
        github = FakeGitHub({"/repos/amd/tools/pulls/412/files": [{"filename": "logo.png"}]})
        router = FakeRouter()
        outcome = review_pull_requests(ReviewsRepo(store), router, github=github)
        assert router.calls == []
        assert outcome.reviewed == 0

    def test_the_stage_explains_its_own_numbers(self, store):
        """`items_out` is reviews *written*, so a pass over a backlog nobody
        touched is honestly `10 in, 0 out` -- which on its own is
        indistinguishable from a stage that broke. The note is what separates
        them in the activity view."""
        reviews, github = ReviewsRepo(store), FakeGitHub()
        stages = StageLog()
        review_pull_requests(reviews, FakeRouter(), github=github, stages=stages)
        first = next(s for s in stages.spans if s.name == REVIEW).detail
        assert first["reviewed"] == 1 and first["unchanged"] == 0
        assert "1 reviewed" in first["note"]

        stages = StageLog()
        review_pull_requests(reviews, FakeRouter(), github=github, stages=stages)
        second = next(s for s in stages.spans if s.name == REVIEW).detail
        assert second["reviewed"] == 0 and second["unchanged"] == 1
        assert "0 reviewed, 1 unchanged" in second["note"]

    def test_a_stage_that_never_ran_gets_no_invented_detail(self, store):
        """`span_detail` returns None rather than creating a row, so a pass
        with nothing to do cannot be made to look like one that worked."""
        assert StageLog().span_detail(REVIEW) is None

    def test_a_whitespace_only_reply_is_not_stored(self, store):
        """An empty review block in the UI looks like a rendering bug."""
        reviews = ReviewsRepo(store)
        outcome = review_pull_requests(reviews, FakeRouter("   \n "), github=FakeGitHub())
        assert outcome.reviewed == 0
        assert reviews.get(reviews.targets()[0].task_key) is None


class TestTheSkip:
    """The reason this stage can run every thirty minutes."""

    def test_an_unchanged_diff_calls_no_model_on_the_second_pass(self, store):
        reviews, github = ReviewsRepo(store), FakeGitHub()
        first = FakeRouter()
        review_pull_requests(reviews, first, run_id="r1", github=github)
        second = FakeRouter()
        outcome = review_pull_requests(reviews, second, run_id="r2", github=github)

        assert first.calls == [Tag.CODE_REVIEW]
        assert second.calls == [], "an unchanged pull request must not be re-reviewed"
        assert outcome.unchanged == 1 and outcome.reviewed == 0

    def test_the_second_pass_still_costs_the_github_read(self, store):
        """It is what produces the hash the skip is decided on. Cheap, and the
        only alternative -- trusting `updated_at` -- re-reviews on a comment."""
        github = FakeGitHub()
        review_pull_requests(ReviewsRepo(store), FakeRouter(), github=github)
        review_pull_requests(ReviewsRepo(store), FakeRouter(), github=github)
        assert github.paths == ["/repos/amd/tools/pulls/412/files"] * 2

    def test_the_stored_review_is_left_alone(self, store):
        reviews = ReviewsRepo(store)
        review_pull_requests(reviews, FakeRouter("first"), run_id="r1", github=FakeGitHub())
        before = reviews.get(reviews.targets()[0].task_key)
        review_pull_requests(reviews, FakeRouter("second"), run_id="r2", github=FakeGitHub())
        after = reviews.get(reviews.targets()[0].task_key)
        assert after == before

    def test_new_commits_earn_a_new_review(self, store):
        reviews = ReviewsRepo(store)
        review_pull_requests(reviews, FakeRouter("first"), run_id="r1", github=FakeGitHub())
        moved = FakeGitHub({"/repos/amd/tools/pulls/412/files": [pr_payload(patch=PATCH + "+x\n")]})
        router = FakeRouter("second")
        outcome = review_pull_requests(reviews, router, run_id="r2", github=moved)

        assert outcome.reviewed == 1 and router.calls == [Tag.CODE_REVIEW]
        stored = reviews.get(reviews.targets()[0].task_key)
        assert stored is not None and stored.review_md == "second"

    def test_rewriting_keeps_the_original_created_at(self, store):
        """"First reviewed three days ago, re-reviewed an hour ago" is two
        facts and both are worth having."""
        reviews = ReviewsRepo(store)
        key = reviews.targets()[0].task_key
        review_pull_requests(reviews, FakeRouter("first"), github=FakeGitHub())
        first = reviews.get(key)
        moved = FakeGitHub({"/repos/amd/tools/pulls/412/files": [pr_payload(patch=PATCH + "+x\n")]})
        review_pull_requests(reviews, FakeRouter("second"), github=moved)
        second = reviews.get(key)

        assert first is not None and second is not None
        assert second.created_at == first.created_at
        assert second.review_md != first.review_md


class TestFailure:
    def test_one_bad_repository_does_not_cost_the_others_their_review(self, store):
        """The same tolerance `extract_tasks` has for one bad cluster."""
        store.execute(
            """
            INSERT INTO items (item_key, source, kind, external_id, cluster_key, title,
                               content_hash, first_seen_run, last_seen_run, last_seen_at,
                               raw_json)
            VALUES ('github:pull_request:amd/secret#1', 'github', 'pull_request',
                    'amd/secret#1', 'c-pr2', 'Secret work', 'h', 'r0', 'r0',
                    '2026-09-24T00:00:00Z',
                    '{"repo": "amd/secret", "number": 1, "is_pull_request": true}')
            """
        )
        TasksRepo(store).upsert_many(
            [
                Candidate(
                    cluster_key="c-pr2",
                    intent=Intent.REVIEW,
                    title="Review the secret PR",
                    item_keys=("github:pull_request:amd/secret#1",),
                )
            ],
            run_id="r0",
        )
        github = FakeGitHub(fail={"amd/secret": UpstreamError("github", 404, "Not Found")})
        stages = StageLog()
        outcome = review_pull_requests(
            ReviewsRepo(store), FakeRouter(), github=github, stages=stages
        )

        assert outcome.failed == 1
        assert outcome.reviewed == 1, "the readable repository must still be reviewed"
        span = next(s for s in stages.spans if s.name == REVIEW)
        assert span.outcome == "degraded"
        assert span.detail["failures"] == 1

    def test_a_spent_rate_limit_degrades_rather_than_raising(self, store):
        github = FakeGitHub(fail={"amd/tools": RateLimited("github", retry_after=900)})
        outcome = review_pull_requests(ReviewsRepo(store), FakeRouter(), github=github)
        assert outcome.failed == 1 and outcome.reviewed == 0
