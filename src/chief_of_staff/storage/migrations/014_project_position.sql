-- Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
-- SPDX-License-Identifier: MIT

-- Project precedence (#22): which project wins when more than one could match.
--
-- The association stage asks the model for *every* project an item fits and
-- keeps the one ranked highest here, so overlapping instructions resolve the
-- same way every sync instead of however the model happens to lean.
-- `position` orders the user's projects (1 = highest). Administrative is
-- ranked by `is_default` instead -- always after every user project, so a
-- specific project beats the general bucket -- and its position is ignored.
--
-- Additive. Existing user projects are numbered in name order, which is the
-- order Settings showed them in before this column existed.

ALTER TABLE projects ADD COLUMN position INTEGER NOT NULL DEFAULT 0;

UPDATE projects
   SET position = (
         SELECT COUNT(*) FROM projects AS earlier
          WHERE earlier.is_default = 0
            AND (lower(earlier.name) < lower(projects.name)
                 OR (lower(earlier.name) = lower(projects.name)
                     AND earlier.project_key < projects.project_key))
       ) + 1
 WHERE is_default = 0;
