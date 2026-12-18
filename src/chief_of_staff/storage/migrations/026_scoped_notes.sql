-- Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
-- SPDX-License-Identifier: MIT

-- Concise facts remain separate from task detail, project instructions and
-- chat transcripts. Scope keys deliberately have no foreign key: a deleted
-- project keeps its historical facts under its retired internal key, so a new
-- project that reuses a visible code can never inherit them.
CREATE TABLE saved_notes (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  scope       TEXT NOT NULL CHECK (scope IN ('personal', 'project', 'task')),
  scope_key   TEXT NOT NULL DEFAULT '',
  topic       TEXT NOT NULL,
  content     TEXT NOT NULL,
  source_ref  TEXT NOT NULL DEFAULT '',
  source_at   TEXT NOT NULL,
  created_at  TEXT NOT NULL,
  updated_at  TEXT NOT NULL,
  UNIQUE (scope, scope_key, topic)
);

CREATE INDEX saved_notes_scope ON saved_notes(scope, scope_key, source_at DESC);

-- The last task explicitly selected or named in a unified conversation. The
-- session foreign key clears it as part of a retention purge.
CREATE TABLE chat_task_focus (
  thread_id  TEXT PRIMARY KEY REFERENCES chat_sessions(thread_id) ON DELETE CASCADE,
  task_key   TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
-- Expand the built-in examples while preserving customized instructions.
UPDATE projects
SET instructions = replace(instructions,
    'timesheets, expense reports, mandatory training, and approvals with no project behind them.',
    'timesheets, expense reports, mandatory training, employee reviews, interview paperwork, and approvals with no project behind them.')
WHERE project_key = 'administrative' AND is_default = 1
  AND instructions LIKE '%timesheets, expense reports, mandatory training, and approvals with no project behind them.';
