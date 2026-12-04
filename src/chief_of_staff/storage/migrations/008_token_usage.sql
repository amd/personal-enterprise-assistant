-- Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
-- SPDX-License-Identifier: MIT

-- What each unit of model work cost, and which task type spent it.
--
-- The PRD's last unmet line is "record briefing latency and cloud token usage
-- per briefing". Latency has been in `runs.latency_ms` since 001; the three
-- token columns next to it have been zero on every one of 21 real runs,
-- because nothing ever wrote them.
--
-- There are two places that number could come from, and they are not
-- equivalent:
--
--   (a) Lemonade's own usage log, one JSON line per request in
--       ~/.config/lemonade/usage/. It records `model` and `backend` -- and NOT
--       the calling tag. On this machine `amdoai.gpt-6-sol` serves `rank`,
--       `code_review` AND `chat`, and `Qwen3-8B-GGUF` serves `classify` and
--       `extract`, so every one of today's 92 chat.completions rows is
--       ambiguous between at least two tags. It also carries no run id, and
--       `session_id` was null on all 98 rows, so it cannot say which briefing
--       spent what either -- which is precisely what the PRD asked for.
--
--   (b) the router's own `on_complete` callback, which already carries `tag`,
--       `route_to`, `input_tokens`, `output_tokens` and `default_used`.
--
-- (b) is what this table stores. (a) stays a cross-check -- see
-- `models/usage_log.py` for the three things it sees that this table
-- structurally cannot.
--
-- One row per *unit of work*, not per HTTP request. A briefing stage is one
-- call and one row. A chat turn is one row with `calls` set to however many
-- tool-calling rounds it took, because seven rounds are one thing the user
-- asked for and their cost compounds across them -- 1,587 input tokens on the
-- first round and 53,211 on the seventh, for one question. Splitting that into
-- seven rows would make the expensive event look like seven ordinary ones.
--
-- `cached_input_tokens` is separate from `input_tokens` rather than subtracted
-- from it because it is best-effort: it is only present if the upstream
-- response reports `usage.prompt_tokens_details.cached_tokens`. Zero therefore
-- means "not reported", not "nothing was cached", and a schema that stored
-- only the difference would silently turn one into the other. It is worth
-- carrying at all because it is large: on the measured seven-round turn,
-- 153,996 of 260,046 input tokens were cache reads.
--
-- No foreign key to `runs`. A run that rolls back still spent the tokens at
-- the gateway, and a ledger that deletes itself when the thing it was
-- measuring failed is a ledger that hides the expensive case.

CREATE TABLE token_usage (
  id                  INTEGER PRIMARY KEY AUTOINCREMENT,
  at                  TEXT NOT NULL,

  -- The whole reason this table exists rather than the Lemonade log.
  tag                 TEXT NOT NULL,

  -- Whichever of the two this unit belongs to; both empty is legal (a `cos
  -- models ping`), both set is not.
  run_id              TEXT NOT NULL DEFAULT '',
  thread_id           TEXT NOT NULL DEFAULT '',

  -- From the tag's configured provider, not parsed out of `route_to`: a
  -- namespaced cloud target looks like `amdoai.gpt-6-sol` but the chat path
  -- reports `gpt-6-sol-2026-09-22`, with no namespace to key off. A call that
  -- fell through is therefore attributed to its configured placement, which
  -- `default_used` on the same row is what makes visible.
  placement           TEXT NOT NULL CHECK (placement IN ('local', 'cloud')),

  -- What Lemonade said actually served it.
  route_to            TEXT NOT NULL DEFAULT '',

  -- Model calls behind this unit. 1 everywhere except a chat turn.
  calls               INTEGER NOT NULL DEFAULT 1,

  input_tokens        INTEGER NOT NULL DEFAULT 0,
  cached_input_tokens INTEGER NOT NULL DEFAULT 0,
  output_tokens       INTEGER NOT NULL DEFAULT 0,

  -- Spend that landed on a model nobody assigned. Worth a column rather than
  -- a join to `model_routes`, which holds only the last use per tag and so
  -- cannot say whether *this* spend was misrouted.
  default_used        INTEGER NOT NULL DEFAULT 0
);

-- Every query this table exists for is "since a moment" or "for this run".
CREATE INDEX token_usage_at ON token_usage(at);
CREATE INDEX token_usage_run ON token_usage(run_id) WHERE run_id <> '';
