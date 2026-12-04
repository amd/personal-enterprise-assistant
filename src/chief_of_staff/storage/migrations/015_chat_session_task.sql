-- Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
-- SPDX-License-Identifier: MIT

-- The task a conversation is about (#96, #20).
--
-- Before this, the "current task" was a per-turn hint (`focus_task_key` on
-- `POST /chat`) and nothing recorded which task a chat had been about. A user
-- who starred a different task mid-conversation silently changed what the
-- same thread was discussing, and a reopened chat gave no hint of its subject.
--
-- This is a SESSION column, not a task column. Nothing here is written to the
-- `tasks` table, so the invariant that resync never names a user-owned task
-- column (`status`, `deferred_until`, `completed_at`, `suppressed`,
-- `*_locked`) is untouched: the binding points from a chat to a task, never
-- the other way.
--
-- Set once, never rewritten: a chat stays about the task it started on (#96
-- rule 1). The lock is structural -- the bound row is only ever written by
-- an INSERT that carries the key or an UPDATE `WHERE task_key IS NULL` --
-- rather than a check some caller could forget. Choosing another task means
-- another chat. When the binding is made (at creation, not after a turn) and
-- that a task has at most one chat are 016's business.
--
-- NULL means "not about any task": a chat started without one, or any row
-- that predates this migration. No foreign key: a task can be dropped by a
-- resync while its conversation is still worth reopening, and a stale key is
-- ignored at turn time (`Conversation._focus_task`) rather than refused.

ALTER TABLE chat_sessions ADD COLUMN task_key TEXT;

-- "Is there already a chat for this task?" (#20 (d)) -- the lookup behind
-- navigating to an existing conversation instead of starting a new one.
CREATE INDEX chat_sessions_task ON chat_sessions(task_key);
