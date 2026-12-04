-- Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
-- SPDX-License-Identifier: MIT

-- Replace the status column in place to tighten its CHECK without rebuilding
-- the tasks table, whose deletion would cascade to evidence and reviews.
DROP INDEX tasks_open;
ALTER TABLE tasks RENAME COLUMN status TO previous_status;
ALTER TABLE tasks ADD COLUMN status TEXT NOT NULL DEFAULT 'open'
    CHECK (status IN ('open', 'done', 'dismissed', 'likely_done'));
UPDATE tasks SET status = previous_status WHERE previous_status <> 'snoozed';
-- Snoozing a likely-done task used to leave its completion stamp behind.
UPDATE tasks SET completed_at = NULL WHERE previous_status = 'snoozed';
ALTER TABLE tasks DROP COLUMN previous_status;
ALTER TABLE tasks DROP COLUMN deferred_until;
CREATE INDEX tasks_open ON tasks(status, priority DESC) WHERE suppressed = 0;
