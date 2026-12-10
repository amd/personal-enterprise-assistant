-- Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
-- SPDX-License-Identifier: MIT

-- Remember the automatic project across any number of manual moves.
ALTER TABLE tasks ADD COLUMN project_before_override TEXT REFERENCES projects(project_key) ON DELETE SET NULL;

-- Existing overrides have no snapshot. Recover the latest recorded automatic
-- assignment, or the project preceding the first manual move if none was logged.
UPDATE tasks
SET project_before_override = (
    SELECT project_key FROM projects WHERE project_key = (
        SELECT CASE WHEN actor = 'agent' THEN new_value ELSE old_value END
        FROM task_history
        WHERE task_key = tasks.task_key AND field = 'project_key'
        ORDER BY (actor = 'agent') DESC,
                 CASE WHEN actor = 'agent' THEN -id ELSE id END
        LIMIT 1
    )
)
WHERE project_locked = 1;
