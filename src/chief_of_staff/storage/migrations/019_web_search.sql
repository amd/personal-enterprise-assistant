-- Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
-- SPDX-License-Identifier: MIT

-- Conversation evidence only: never items, tasks, or calendar proposals.
CREATE TABLE web_search_results (
    id TEXT PRIMARY KEY,
    thread_id TEXT NOT NULL REFERENCES chat_sessions(thread_id) ON DELETE CASCADE,
    query TEXT NOT NULL,
    created_at TEXT NOT NULL,
    result_json TEXT NOT NULL
);
CREATE INDEX web_search_results_thread ON web_search_results(thread_id, created_at);
