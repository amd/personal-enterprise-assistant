-- Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
-- SPDX-License-Identifier: MIT

DROP INDEX chat_sessions_task;
CREATE TABLE chat_retention (
  singleton INTEGER PRIMARY KEY CHECK(singleton = 1),
  enabled INTEGER NOT NULL DEFAULT 0 CHECK(enabled IN (0, 1))
);
INSERT INTO chat_retention(singleton) VALUES (1);
CREATE TABLE chat_purge_queue (
  thread_id TEXT PRIMARY KEY
);
