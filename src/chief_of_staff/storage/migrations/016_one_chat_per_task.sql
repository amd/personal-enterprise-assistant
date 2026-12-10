-- Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
-- SPDX-License-Identifier: MIT

-- One chat per task (#96, #20).
--
-- 015 bound a chat to its task at the END of the chat's first turn. A turn
-- takes seconds to tens of seconds, and for all of that time the task looked
-- chat-less to every client: the desktop, asked "is there a chat for this
-- task?", said no and started a second draft for it, which its own first
-- turn then bound as well. Two sessions about one task, observed in real use.
--
-- The fix moves the binding to the moment a chat for the task is created
-- (`POST /chat/sessions {task_key}`, or `POST /chat` with no thread but a
-- focus) via `ChatSessionsRepo.get_or_create_for_task`, and makes "one chat
-- per task" a constraint rather than a hope: the unique index below makes a
-- second bound row an IntegrityError, which get-or-create answers by
-- re-reading the winner. Partial, because NULL -- a chat about no task -- is
-- not a task and there may be any number of those.
--
-- Existing duplicates have to go first or the index cannot be built. The
-- most recently spoken-to session keeps the binding (ties: the later row);
-- the others lose only `task_key`. They stay listed as ordinary chats with
-- their own titles and transcripts -- nothing the user said is discarded,
-- and only the pointer that had become ambiguous is.

UPDATE chat_sessions
   SET task_key = NULL
 WHERE task_key IS NOT NULL
   AND rowid <> (
       SELECT keep.rowid
         FROM chat_sessions AS keep
        WHERE keep.task_key = chat_sessions.task_key
        ORDER BY keep.updated_at DESC, keep.rowid DESC
        LIMIT 1
   );

DROP INDEX chat_sessions_task;

CREATE UNIQUE INDEX chat_sessions_task
    ON chat_sessions(task_key) WHERE task_key IS NOT NULL;
