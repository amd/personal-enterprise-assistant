-- Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
-- SPDX-License-Identifier: MIT

-- Preserve older project codes as aliases. The migration runner fills handles
-- with the same collision checks used when creating a project.
ALTER TABLE projects ADD COLUMN handle TEXT COLLATE NOCASE;
CREATE UNIQUE INDEX projects_handle ON projects(handle);
