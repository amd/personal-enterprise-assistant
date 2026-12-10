-- Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
-- SPDX-License-Identifier: MIT

ALTER TABLE items
    ADD COLUMN calendar_deleted INTEGER NOT NULL DEFAULT 0;
