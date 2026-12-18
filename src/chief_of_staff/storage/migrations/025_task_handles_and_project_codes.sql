-- Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
-- SPDX-License-Identifier: MIT

-- A task has two identities. `task_key` stays the stable pipeline key and
-- `handle` is the short opaque name people use in chat. The registry retains
-- allocations even if an old task is ever removed, so a handle is never
-- reused for different work.
ALTER TABLE tasks ADD COLUMN handle TEXT;

CREATE TABLE task_handle_registry (
  handle   TEXT COLLATE NOCASE PRIMARY KEY,
  task_key TEXT NOT NULL UNIQUE
);

-- Existing rows need a permanent, deterministic allocation during upgrade.
-- New rows use the random allocator in TasksRepo. The numeric part naturally
-- grows past the original four-character display space.
UPDATE tasks
   SET handle = 'T' || printf('%03d', rowid)
 WHERE handle IS NULL;

INSERT INTO task_handle_registry (handle, task_key)
SELECT handle, task_key FROM tasks;

CREATE UNIQUE INDEX tasks_handle ON tasks(lower(handle));

-- Project keys are internal identities. A deleted key stays reserved so a
-- replacement project with the same name cannot inherit its notes or links.
CREATE TABLE project_key_registry (
  project_key TEXT PRIMARY KEY
);

INSERT INTO project_key_registry (project_key)
SELECT project_key FROM projects;

-- The visible code is separate from the immutable project key. Codes are
-- configurable and intentionally become available again when their project is
-- deleted. Existing projects receive readable unique defaults on upgrade.
ALTER TABLE projects ADD COLUMN code TEXT;

UPDATE projects
   SET code = CASE
       WHEN project_key = 'administrative' THEN 'A'
       ELSE 'P' || printf('%03d', rowid)
   END
 WHERE code IS NULL;

CREATE UNIQUE INDEX projects_code ON projects(lower(code));
