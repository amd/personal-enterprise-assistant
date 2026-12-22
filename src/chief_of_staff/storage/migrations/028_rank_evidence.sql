-- Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
-- SPDX-License-Identifier: MIT

ALTER TABLE tasks ADD COLUMN rank_baseline INTEGER;
ALTER TABLE tasks ADD COLUMN rank_penalty INTEGER NOT NULL DEFAULT 0;
ALTER TABLE tasks ADD COLUMN agent_excluded INTEGER NOT NULL DEFAULT 0;

-- Filtering changes what the agent suggests, never a task's status or history.
CREATE VIEW board_tasks AS SELECT * FROM tasks
 WHERE agent_excluded = 0 OR user_touched_at IS NOT NULL
    OR status NOT IN ('open','likely_done');
