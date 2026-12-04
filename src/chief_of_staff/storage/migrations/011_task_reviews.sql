-- Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
-- SPDX-License-Identifier: MIT

-- The code review the pipeline wrote for a pull request waiting on the user.
--
-- `Tag.CODE_REVIEW` has existed in the tag vocabulary since the model routing
-- was first set up, assigned to a cloud model, with a rule of its own -- and
-- nothing ever called it. A GitHub review request became a task that said
-- "Review Dana's PR #412" and stopped there, so the user still had to leave
-- the app and read the diff before knowing whether it was a two-minute
-- approve. This table is where the answer to that goes.
--
-- **One row per task, replaced in place -- not a history.** An older review of
-- code that has since changed has no reader: the question is always "what is
-- wrong with the code as it stands now". Keeping every revision would grow
-- without bound against a PR under active development, which is exactly the
-- PR that churns most.
--
-- `diff_hash` is the whole idempotency mechanism, and it is a hash of the
-- *patches themselves* rather than anything GitHub reports about them.
--
--   * Not `updated_at`: a comment on a PR bumps it without changing a line,
--     so every thumbs-up emoji would buy a full cloud re-review.
--   * Not `head.sha`: correct, but it costs a second API call to learn, and
--     a force-push that rewrites a commit without changing the resulting tree
--     would re-review identical code.
--
-- Hashing what we already fetched means an unchanged PR costs one cheap GitHub
-- call and *zero* model calls, which is what makes running this on the
-- 30-minute task-refresh cadence affordable rather than reckless.
--
-- `files_omitted` is not bookkeeping. A diff is budgeted to a char cap, and a
-- review of a third of a change that does not say so is the same silent
-- half-failure as an embedding model quietly shortening every long mail
-- (`search/indexer.py`). It is carried into the prompt *and* stored, so both
-- the model and the reader know the review is partial.

CREATE TABLE task_reviews (
  -- Cascades like `task_evidence` does: a review is about a task and has no
  -- meaning without it.
  task_key      TEXT PRIMARY KEY REFERENCES tasks(task_key) ON DELETE CASCADE,

  -- Denormalised from `items.raw_json` so a reader can name the PR without
  -- re-walking the evidence join that found it.
  repo          TEXT NOT NULL,
  number        INTEGER NOT NULL,
  url           TEXT NOT NULL DEFAULT '',

  diff_hash     TEXT NOT NULL,
  review_md     TEXT NOT NULL,

  -- Which model wrote it. The tag is fixed (`code_review`), but the model
  -- behind that tag is user-reassignable, and a review reads very differently
  -- depending on which one produced it.
  model         TEXT NOT NULL DEFAULT '',

  files         INTEGER NOT NULL DEFAULT 0,
  files_omitted INTEGER NOT NULL DEFAULT 0,
  additions     INTEGER NOT NULL DEFAULT 0,
  deletions     INTEGER NOT NULL DEFAULT 0,

  -- Which pass wrote it, for the same reason `tasks.last_agent_run` exists.
  run_id        TEXT NOT NULL DEFAULT '',

  -- `created_at` is the first review of this PR ever; `updated_at` moves only
  -- when the code changed enough to earn a new one. The gap between them is
  -- how long this review has stood, which is what the UI reports.
  created_at    TEXT NOT NULL,
  updated_at    TEXT NOT NULL
);

-- "Have we already reviewed this PR?" asked without the task key -- the same
-- pull request can back more than one task key if its cluster is ever split.
CREATE INDEX task_reviews_pr ON task_reviews(repo, number);
