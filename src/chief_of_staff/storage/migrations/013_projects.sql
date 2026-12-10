-- Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
-- SPDX-License-Identifier: MIT

-- Projects: what a task is *part of*, beside what it asks of the user.
--
-- A project is an attribute of a task, never part of its identity. `task_key`
-- stays sha256(cluster_key | intent); the assignment is a model judgement that
-- can change, so it lives in a column on the same row.
--
-- Additive only. Every existing task comes out with `project_key = NULL` (no
-- project, shown as "Unfiled"), `project_locked = 0` and `project_basis = ''`.
-- The empty basis is what makes the next sync's association stage pick up
-- every open task: nothing is backfilled here, and a sync that fails part-way
-- leaves the rest for the one after.
--
-- `project_key` is a slug derived from the title at creation and immutable
-- afterwards; a rename changes `name` only, so a task's assignment survives it.
--
-- `project_basis` is a hash of the task's `evidence_hash` and every project's
-- name and instructions at the moment the model last assigned the task. A task
-- is re-assigned only when that hash moves: new evidence on its cluster, or the
-- user creating, editing or deleting a project.

CREATE TABLE projects (
  project_key  TEXT PRIMARY KEY,
  name         TEXT NOT NULL,
  instructions TEXT NOT NULL DEFAULT '',
  is_default   INTEGER NOT NULL DEFAULT 0 CHECK (is_default IN (0, 1)),
  created_at   TEXT NOT NULL,
  updated_at   TEXT NOT NULL
);

CREATE UNIQUE INDEX projects_name ON projects(lower(name));

INSERT INTO projects (project_key, name, instructions, is_default, created_at, updated_at)
VALUES (
  'administrative',
  'Administrative',
  'Work that is administrative to AMD rather than part of any project: timesheets, expense reports, mandatory training, and approvals with no project behind them.',
  1,
  strftime('%Y-%m-%dT%H:%M:%SZ', 'now'),
  strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
);

ALTER TABLE tasks ADD COLUMN project_key TEXT REFERENCES projects(project_key);

ALTER TABLE tasks ADD COLUMN project_locked INTEGER NOT NULL DEFAULT 0;

ALTER TABLE tasks ADD COLUMN project_basis TEXT NOT NULL DEFAULT '';

CREATE INDEX tasks_project ON tasks(project_key);
