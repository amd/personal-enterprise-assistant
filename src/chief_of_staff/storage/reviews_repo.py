# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The stored code review for a task, and the check that avoids rewriting it.

Thin on purpose. There is exactly one row per task and it is replaced whole, so
there is no partial-update problem here of the kind ``TasksRepo`` exists to
solve -- a review has no user-owned half to protect, because the user does not
edit it. If they disagree with it they act on the PR, not on this row.

The one piece of real logic is ``needs_review``, and it is the reason the
review stage can run on a thirty-minute cadence at all: it answers "has the
code changed since we last looked" from a hash of the patches themselves, so
an unchanged pull request costs nothing beyond the GitHub call that produced
the hash. See ``migrations/011_task_reviews.sql`` for why the hash is of the
diff rather than of ``updated_at`` or ``head.sha``.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass

from ..briefing.extract import Intent
from ..time_utils import isoformat, utc_now
from .db import guard

SOURCE = "github"
PR_KIND = "pull_request"

# Pull requests examined in one pass. Bounded for the same reason
# `index_batch_limit` is: forty outstanding review requests would otherwise
# turn one sync into forty cloud calls. The rest are picked up by the next
# pass thirty minutes later, so a backlog converges instead of blocking.
REVIEW_LIMIT = 10


@dataclass(frozen=True, slots=True)
class ReviewTarget:
    """An open review task that points at a real pull request."""

    task_key: str
    title: str
    repo: str
    number: int
    url: str

    @property
    def pr(self) -> str:
        return f"{self.repo}#{self.number}"


@dataclass(frozen=True, slots=True)
class StoredReview:
    task_key: str
    repo: str
    number: int
    url: str
    diff_hash: str
    review_md: str
    model: str
    files: int
    files_omitted: int
    additions: int
    deletions: int
    run_id: str
    created_at: str
    updated_at: str

    @property
    def pr(self) -> str:
        """``owner/repo#412`` -- how a human refers to it."""
        return f"{self.repo}#{self.number}"


def _as_review(row: sqlite3.Row) -> StoredReview:
    return StoredReview(
        task_key=str(row["task_key"]),
        repo=str(row["repo"]),
        number=int(row["number"]),
        url=str(row["url"] or ""),
        diff_hash=str(row["diff_hash"]),
        review_md=str(row["review_md"]),
        model=str(row["model"] or ""),
        files=int(row["files"]),
        files_omitted=int(row["files_omitted"]),
        additions=int(row["additions"]),
        deletions=int(row["deletions"]),
        run_id=str(row["run_id"] or ""),
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
    )


# Match the status set in TasksRepo.open_tasks.
#
# One row per task rather than per evidence item: the window function picks the
# primary item the same way `briefing.LIST_SQL` and `TasksRepo.evidence_for`
# do, so the pull request reviewed here is the one the UI shows on the row.
TARGETS_SQL = """
WITH ranked AS (
    SELECT t.task_key, t.title, t.priority, i.url, i.raw_json,
           ROW_NUMBER() OVER (
               PARTITION BY t.task_key
               ORDER BY e.role DESC, i.last_seen_at DESC
           ) AS rn
      FROM tasks t
      JOIN task_evidence e ON e.task_key = t.task_key
      JOIN items i ON i.item_key = e.item_key
     WHERE t.status IN ('open', 'likely_done')
       AND t.suppressed = 0
       AND t.intent = ?
       AND i.source = ?
       AND i.kind = ?
)
SELECT * FROM ranked WHERE rn = 1 ORDER BY priority DESC
"""


class ReviewsRepo:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn

    def targets(self, *, limit: int = REVIEW_LIMIT) -> list[ReviewTarget]:
        """Open review tasks backed by a pull request, highest priority first.

        A review-intent task on a mail, a Jira issue or a Teams thread produces
        nothing here, and that is not a failure -- there is no code to fetch,
        and reporting it would make an ordinary morning look broken.

        ``repo`` and ``number`` come back out of the connector's own
        ``raw_json`` (``connectors/github.py``), which is the only place the
        pair is kept as a pair; ``items.external_id`` carries the same
        information as ``owner/repo#412``, but as a string that would have to
        be re-parsed -- and a repository name may itself contain a ``#``.
        """
        targets: list[ReviewTarget] = []
        # Checked up front, not just at the bottom of the loop: the loop
        # appends before it tests, so a limit of zero would otherwise return
        # one -- and zero is what a caller passes to mean "none".
        if limit <= 0:
            return targets
        with guard(self._conn):
            rows = self._conn.execute(
                TARGETS_SQL, (Intent.REVIEW.value, SOURCE, PR_KIND)
            ).fetchall()
        for row in rows:
            try:
                raw = json.loads(row["raw_json"] or "{}")
            except (TypeError, ValueError):
                continue
            repo, number = str(raw.get("repo") or ""), raw.get("number")
            # Skipped rather than coerced. A row with no usable pair is an
            # item written by an older connector or hand-edited; guessing a
            # number would fetch a real but unrelated pull request's diff and
            # file a confident review of the wrong code.
            if not repo or not isinstance(number, int) or isinstance(number, bool):
                continue
            targets.append(
                ReviewTarget(
                    task_key=str(row["task_key"]),
                    title=str(row["title"] or ""),
                    repo=repo,
                    number=number,
                    url=str(row["url"] or ""),
                )
            )
            if len(targets) >= limit:
                break
        return targets

    def get(self, task_key: str) -> StoredReview | None:
        with guard(self._conn):
            row = self._conn.execute(
                "SELECT * FROM task_reviews WHERE task_key = ?", (task_key,)
            ).fetchone()
        return None if row is None else _as_review(row)

    def find(self, needle: str) -> StoredReview | None:
        """``get`` for humans: a full task key, a key prefix, or ``repo#412``.

        A task key is 32 hex characters and nothing displays all of them -- the
        CLI's own table prints twelve. A lookup that only accepts the full
        string therefore rejects the exact value it just invited the reader to
        copy, which is how a usable command becomes an unusable one.
        """
        exact = self.get(needle)
        if exact is not None:
            return exact

        repo, _, number = needle.partition("#")
        if number.isdigit():
            with guard(self._conn):
                row = self._conn.execute(
                    "SELECT * FROM task_reviews WHERE repo = ? AND number = ?",
                    (repo, int(number)),
                ).fetchone()
            return None if row is None else _as_review(row)

        with guard(self._conn):
            row = self._conn.execute(
                "SELECT * FROM task_reviews WHERE task_key LIKE ? || '%'", (needle,)
            ).fetchone()
        return None if row is None else _as_review(row)

    def needs_review(self, task_key: str, diff_hash: str) -> bool:
        """Whether this diff differs from the one we last reviewed.

        True when there is no review yet, and true when the code moved. A
        caller that skips on False saves the expensive half -- the cloud
        completion -- having already paid the cheap half that produced
        ``diff_hash``.
        """
        existing = self.get(task_key)
        return existing is None or existing.diff_hash != diff_hash

    def upsert(
        self,
        task_key: str,
        *,
        repo: str,
        number: int,
        url: str,
        diff_hash: str,
        review_md: str,
        model: str = "",
        files: int = 0,
        files_omitted: int = 0,
        additions: int = 0,
        deletions: int = 0,
        run_id: str = "",
    ) -> None:
        """Store a review, replacing any previous one for this task.

        ``created_at`` survives the replacement -- ``excluded`` names the new
        row's value for every column *except* that one, which keeps pointing
        at the original. "First reviewed three days ago, re-reviewed an hour
        ago" is two different facts and both are worth having.
        """
        now = isoformat(utc_now())
        with guard(self._conn):
            self._conn.execute(
                """
                INSERT INTO task_reviews (
                    task_key, repo, number, url, diff_hash, review_md, model,
                    files, files_omitted, additions, deletions, run_id,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (task_key) DO UPDATE SET
                    repo          = excluded.repo,
                    number        = excluded.number,
                    url           = excluded.url,
                    diff_hash     = excluded.diff_hash,
                    review_md     = excluded.review_md,
                    model         = excluded.model,
                    files         = excluded.files,
                    files_omitted = excluded.files_omitted,
                    additions     = excluded.additions,
                    deletions     = excluded.deletions,
                    run_id        = excluded.run_id,
                    updated_at    = excluded.updated_at
                """,
                (
                    task_key, repo, number, url, diff_hash, review_md, model,
                    files, files_omitted, additions, deletions, run_id, now, now,
                ),
            )
