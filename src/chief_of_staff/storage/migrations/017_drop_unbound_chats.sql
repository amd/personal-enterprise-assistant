-- Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
-- SPDX-License-Identifier: MIT

-- Forget every chat that is not about a task.
--
-- The left navigation is the task list, and a chat is reached by opening its
-- task (one chat per task, 016). A chat with no task -- a freeform one from
-- before chats were bound, or a duplicate that 016 unbound -- is no longer
-- listed anywhere, so the user cannot open, rename or delete it; asked, they
-- said they do not want them kept.
--
-- Only the session rows go. Their transcripts stay in `chat.db` (the
-- checkpointer is another database file, out of reach of a migration), where
-- nothing lists them: invisible and harmless, the same state the delete
-- route already accepts when its checkpoint step fails.
--
-- Chats bound to a task that is no longer open are kept: a snoozed task comes
-- back, and its conversation should come back with it.

DELETE FROM chat_sessions WHERE task_key IS NULL;
