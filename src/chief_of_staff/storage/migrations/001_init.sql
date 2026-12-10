-- Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
-- SPDX-License-Identifier: MIT

-- Initial schema.
--
-- Design notes that matter for correctness:
--
--  * Task identity is (cluster of source items) x (intent from a closed
--    vocabulary). Never text, never a hash of LLM output. See dedupe/identity.py.
--  * The user-owned columns on `tasks` (status, deferred_until, completed_at,
--    suppressed, *_locked) are NEVER named in any resync statement. That is a
--    structural guarantee, not a runtime check: no SQL in the briefing pipeline
--    can clear a checkbox because no SQL in the briefing pipeline mentions the
--    column.
--  * source_state is deliberately NOT derived from runs: a source can fail
--    inside an otherwise-successful run, and its high-water mark must not
--    advance when it does.

-- ---------- run log ----------

CREATE TABLE runs (
  run_id              TEXT PRIMARY KEY,
  trigger             TEXT NOT NULL CHECK (trigger IN ('schedule','manual','chat')),
  started_at          TEXT NOT NULL,
  finished_at         TEXT,
  outcome             TEXT CHECK (outcome IN ('ok','degraded','failed')),
  window_start        TEXT NOT NULL,
  window_end          TEXT NOT NULL,
  window_reason       TEXT NOT NULL DEFAULT 'default',
  lookback_hours      INTEGER NOT NULL,
  latency_ms          INTEGER,
  cloud_input_tokens  INTEGER NOT NULL DEFAULT 0,
  cloud_output_tokens INTEGER NOT NULL DEFAULT 0,
  local_tokens        INTEGER NOT NULL DEFAULT 0,
  stage_errors_json   TEXT NOT NULL DEFAULT '[]'
);

CREATE TABLE source_status (
  run_id      TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
  source      TEXT NOT NULL,
  outcome     TEXT NOT NULL CHECK (outcome IN ('ok','failed','skipped','partial')),
  item_count  INTEGER NOT NULL DEFAULT 0,
  duration_ms INTEGER,
  error       TEXT,
  stats_json  TEXT NOT NULL DEFAULT '{}',
  PRIMARY KEY (run_id, source)
);

CREATE TABLE source_state (
  source                 TEXT PRIMARY KEY,
  enabled                INTEGER NOT NULL DEFAULT 1,
  last_attempt_at        TEXT,
  last_successful_run_at TEXT,
  last_successful_run_id TEXT,
  consecutive_failures   INTEGER NOT NULL DEFAULT 0,
  last_error             TEXT,
  cursor_json            TEXT
);

-- ---------- evidence ----------

CREATE TABLE items (
  item_key       TEXT PRIMARY KEY,
  source         TEXT NOT NULL,
  kind           TEXT NOT NULL,
  external_id    TEXT NOT NULL,
  cluster_key    TEXT NOT NULL,
  thread_key     TEXT,
  url            TEXT,
  title          TEXT NOT NULL,
  body           TEXT NOT NULL DEFAULT '',
  author         TEXT,
  scope          TEXT,
  created_at     TEXT NOT NULL,
  updated_at     TEXT NOT NULL,
  content_hash   TEXT NOT NULL,
  signals_json   TEXT NOT NULL DEFAULT '{}',
  raw_json       TEXT NOT NULL DEFAULT '{}',
  first_seen_run TEXT NOT NULL,
  last_seen_run  TEXT NOT NULL,
  last_seen_at   TEXT NOT NULL,
  revision       INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX items_cluster ON items(cluster_key);
CREATE INDEX items_updated ON items(source, updated_at DESC);

-- Explicit merges only. cluster_key is never rewritten in place: doing so
-- re-keys every task on that cluster, which is the duplicate-generating
-- catastrophe this table exists to avoid.
CREATE TABLE cluster_alias (
  from_key TEXT PRIMARY KEY,
  to_key   TEXT NOT NULL,
  reason   TEXT NOT NULL,
  at       TEXT NOT NULL
);

-- ---------- tasks ----------

CREATE TABLE tasks (
  task_key          TEXT PRIMARY KEY,
  cluster_key       TEXT NOT NULL,
  intent            TEXT NOT NULL,

  -- agent-owned unless the matching lock is set
  title             TEXT NOT NULL,
  detail            TEXT NOT NULL DEFAULT '',
  priority          INTEGER NOT NULL DEFAULT 50,
  due_at            TEXT,

  -- always agent-owned
  rank_rationale    TEXT NOT NULL DEFAULT '',
  agent_priority    INTEGER NOT NULL DEFAULT 50,
  evidence_hash     TEXT NOT NULL DEFAULT '',

  -- always user-owned; never appears in any resync UPDATE
  status            TEXT NOT NULL DEFAULT 'open'
                    CHECK (status IN ('open','done','dismissed','snoozed','likely_done')),
  deferred_until    TEXT,
  completed_at      TEXT,
  suppressed        INTEGER NOT NULL DEFAULT 0,
  title_locked      INTEGER NOT NULL DEFAULT 0,
  detail_locked     INTEGER NOT NULL DEFAULT 0,
  priority_locked   INTEGER NOT NULL DEFAULT 0,
  due_locked        INTEGER NOT NULL DEFAULT 0,
  user_touched_at   TEXT,

  -- bookkeeping
  created_run       TEXT NOT NULL,
  created_at        TEXT NOT NULL,
  last_agent_run    TEXT NOT NULL,
  last_refreshed_at TEXT NOT NULL,
  last_evidence_at  TEXT NOT NULL,
  staleness_days    INTEGER NOT NULL DEFAULT 0,
  source_deleted    INTEGER NOT NULL DEFAULT 0,
  revision          INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX tasks_open    ON tasks(status, priority DESC) WHERE suppressed = 0;
CREATE INDEX tasks_cluster ON tasks(cluster_key);

CREATE TABLE task_evidence (
  task_key  TEXT NOT NULL REFERENCES tasks(task_key) ON DELETE CASCADE,
  item_key  TEXT NOT NULL REFERENCES items(item_key) ON DELETE CASCADE,
  role      TEXT NOT NULL DEFAULT 'supporting' CHECK (role IN ('primary','supporting')),
  excerpt   TEXT NOT NULL DEFAULT '',
  first_run TEXT NOT NULL,
  last_run  TEXT NOT NULL,
  PRIMARY KEY (task_key, item_key)
);
CREATE INDEX evidence_item ON task_evidence(item_key);

CREATE TABLE task_history (
  id        INTEGER PRIMARY KEY AUTOINCREMENT,
  task_key  TEXT NOT NULL,
  at        TEXT NOT NULL,
  actor     TEXT NOT NULL CHECK (actor IN ('user','agent','system')),
  field     TEXT NOT NULL,
  old_value TEXT,
  new_value TEXT,
  run_id    TEXT
);
CREATE INDEX history_task ON task_history(task_key, at DESC);

-- ---------- output ----------

CREATE TABLE briefings (
  briefing_id    TEXT PRIMARY KEY,
  run_id         TEXT NOT NULL REFERENCES runs(run_id),
  created_at     TEXT NOT NULL,
  local_date     TEXT NOT NULL,
  headline       TEXT NOT NULL,
  narrative_md   TEXT NOT NULL,
  task_keys_json TEXT NOT NULL DEFAULT '[]',
  status_json    TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX briefings_date ON briefings(local_date DESC);

-- ---------- calendar confirmation gate ----------

CREATE TABLE calendar_proposals (
  proposal_id    TEXT PRIMARY KEY,
  thread_id      TEXT NOT NULL,
  batch_id       TEXT NOT NULL,
  action_index   INTEGER NOT NULL,
  tool_name      TEXT NOT NULL,
  args_json      TEXT NOT NULL,
  args_hash      TEXT NOT NULL,
  preview_json   TEXT NOT NULL,
  status         TEXT NOT NULL DEFAULT 'pending'
                 CHECK (status IN ('pending','approved','rejected','edited',
                                   'applied','failed','expired')),
  created_at     TEXT NOT NULL,
  decided_at     TEXT,
  applied_at     TEXT,
  graph_event_id TEXT,
  result_json    TEXT
);
CREATE INDEX proposals_pending ON calendar_proposals(status, created_at);

-- ---------- config & telemetry ----------

CREATE TABLE settings (
  key        TEXT PRIMARY KEY,
  value_json TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

CREATE TABLE scopes (
  id      TEXT PRIMARY KEY,
  source  TEXT NOT NULL,
  kind    TEXT NOT NULL,
  value   TEXT NOT NULL,
  label   TEXT,
  enabled INTEGER NOT NULL DEFAULT 1,
  prompt  TEXT NOT NULL DEFAULT '',
  weight  REAL NOT NULL DEFAULT 1.0,
  UNIQUE (source, kind, value)
);

CREATE TABLE org_chain (
  person       TEXT PRIMARY KEY,
  display_name TEXT,
  distance     INTEGER NOT NULL,
  relation     TEXT NOT NULL,
  refreshed_at TEXT NOT NULL
);

CREATE TABLE metrics (
  id        INTEGER PRIMARY KEY AUTOINCREMENT,
  at        TEXT NOT NULL,
  run_id    TEXT,
  name      TEXT NOT NULL,
  value     REAL NOT NULL,
  tags_json TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX metrics_run ON metrics(run_id, name);

-- Queryable index over LangGraph checkpoints, which live in this same file.
CREATE TABLE threads (
  thread_id         TEXT PRIMARY KEY,
  kind              TEXT NOT NULL CHECK (kind IN ('chat','briefing')),
  title             TEXT,
  created_at        TEXT NOT NULL,
  last_activity_at  TEXT NOT NULL,
  awaiting_approval INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX threads_awaiting ON threads(awaiting_approval) WHERE awaiting_approval = 1;
