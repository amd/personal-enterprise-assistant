-- Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
-- SPDX-License-Identifier: MIT

-- Where a run's time actually went, stage by stage.
--
-- `runs.latency_ms` has always said how long a pass took, and
-- `source_status.duration_ms` has always said how long each source took to
-- fetch. Between those two is everything the models do -- classify, extract,
-- rank, narrate -- and none of it was timed. So "this morning's sync took four
-- minutes" was answerable and "which stage spent them, over how many items, on
-- which model" was not, which is the question anyone actually asks.
--
-- One row per *stage* per activity, not per item. The per-call detail already
-- exists in `token_usage` (migration 008), one row per unit of model work; this
-- table is the layer above it, and 312 classify calls collapse to one row here
-- with `calls = 312`.
--
-- Two things this table is NOT:
--
--   (a) A second token ledger. `token_usage` is the cost record and stays it.
--       The token columns here are a denormalised rollup *for display*,
--       attributed to whichever stage was open when the completion landed. They
--       must agree with `token_usage` grouped by (run_id, tag), and
--       `test_stage_rows_reconcile` asserts exactly that -- because a
--       denormalisation nobody checks is a denormalisation that drifts.
--
--   (b) A log of model calls. A stage with no model at all -- fetch, cluster --
--       gets a row with an empty `tag` and zero `calls`. That is the point: the
--       stages that spend wall-clock without spending tokens were the invisible
--       ones, and on a real sync `fetch` is often the longest.
--
-- No foreign key to `runs`, for two reasons rather than 008's one. A chat turn
-- has no run at all -- it carries `thread_id` instead, and exactly one of the
-- two columns is set. And a run that rolls back still spent the wall-clock,
-- so a record that deletes itself when the thing it measured failed is a
-- record that hides the slow case.
--
-- `model` holds the *dominant* model, not the only one: the one that served the
-- most calls, with the full breakdown in `detail_json.models`. A stage normally
-- uses one, but a tag that falls through mid-stage (constraint #16) genuinely
-- uses two, and storing whichever arrived first would be a confident wrong
-- answer -- the precise failure constraint #28 records about attributing spend
-- by model.

CREATE TABLE run_stages (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,

  -- Exactly one of these is set. Sync stages carry run_id; a chat turn carries
  -- thread_id, because it belongs to a conversation and not to a pass.
  run_id      TEXT NOT NULL DEFAULT '',
  thread_id   TEXT NOT NULL DEFAULT '',

  -- Order within the activity, by *first entry*. Stable even though classify
  -- and extract interleave inside one loop over clusters.
  seq         INTEGER NOT NULL,
  stage       TEXT NOT NULL,

  started_at  TEXT NOT NULL,
  -- Summed across every span of this stage, so for an interleaved stage it is
  -- time spent, not wall-clock elapsed. Those differ, and spent is the useful
  -- one: it is what the stage would cost if it ran alone.
  duration_ms INTEGER NOT NULL DEFAULT 0,

  items_in    INTEGER NOT NULL DEFAULT 0,
  items_out   INTEGER NOT NULL DEFAULT 0,

  -- Empty for a stage that calls no model.
  tag         TEXT NOT NULL DEFAULT '',
  model       TEXT NOT NULL DEFAULT '',
  placement   TEXT NOT NULL DEFAULT '' CHECK (placement IN ('local', 'cloud', '')),
  calls       INTEGER NOT NULL DEFAULT 0,

  input_tokens        INTEGER NOT NULL DEFAULT 0,
  cached_input_tokens INTEGER NOT NULL DEFAULT 0,
  output_tokens       INTEGER NOT NULL DEFAULT 0,

  -- True if *any* call in this stage fell through to default_model.
  default_used INTEGER NOT NULL DEFAULT 0,

  -- 'skipped' is a real state worth a row: extraction does not run without a
  -- router, and a zero-duration row saying so reads correctly, where a missing
  -- row reads as "never happened".
  outcome     TEXT NOT NULL DEFAULT 'ok'
              CHECK (outcome IN ('ok', 'degraded', 'failed', 'skipped')),
  error       TEXT NOT NULL DEFAULT '',

  detail_json TEXT NOT NULL DEFAULT '{}'
);

-- The three queries this table exists for: one run, one thread, recent.
CREATE INDEX run_stages_run ON run_stages(run_id) WHERE run_id <> '';
CREATE INDEX run_stages_thread ON run_stages(thread_id) WHERE thread_id <> '';
CREATE INDEX run_stages_at ON run_stages(started_at);
