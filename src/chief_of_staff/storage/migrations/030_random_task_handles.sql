-- Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
-- SPDX-License-Identifier: MIT

-- Keep every published ID reserved, with one current ID per task. Only the
-- sequential backfill from 025 needs a replacement from the normal allocator.
ALTER TABLE task_handle_registry RENAME TO previous_handles;
CREATE TABLE task_handle_registry (
  handle TEXT COLLATE NOCASE PRIMARY KEY,
  task_key TEXT NOT NULL,
  is_alias INTEGER NOT NULL DEFAULT 0
);
CREATE UNIQUE INDEX current_task_handle ON task_handle_registry(task_key) WHERE is_alias = 0;

INSERT INTO task_handle_registry (handle, task_key, is_alias)
SELECT h.handle, h.task_key, t.rowid IS NOT NULL
  FROM previous_handles h
  LEFT JOIN tasks t ON t.task_key = h.task_key
                   AND t.handle = h.handle
                   AND t.handle = 'T' || printf('%03d', t.rowid);
DROP TABLE previous_handles;
