-- Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
-- SPDX-License-Identifier: MIT

-- Named conversations, so a chat is a thing you can come back to.
--
-- The transcript is NOT here. LangGraph's checkpointer already owns every
-- message, keyed by thread id, in `chat.db` (see storage/checkpointer.py for
-- why that is a separate file and a separate connection). This table carries
-- only what the checkpointer has no concept of: a title, an ordering, and the
-- fact that the conversation is one the user wants listed.
--
-- `thread_id` is therefore the join, and it is deliberately the SAME string
-- the checkpointer keys on rather than a surrogate id with a mapping column.
-- Two identifiers for one conversation is two chances for them to disagree,
-- and the disagreement is invisible: a session row pointing at a thread that
-- does not exist renders as an empty chat rather than as an error.
--
-- No foreign key for the same reason there is no transcript column: the
-- checkpointer is in another database file and SQLite cannot reference across
-- one. A session whose thread has no checkpoint is simply a conversation with
-- nothing said in it yet, which is exactly what `+ New chat` produces.
--
-- `title_locked` is the same pattern the tasks table uses for `title_locked`:
-- the first user message names the chat, but a user who renames it has said
-- something the agent must not overwrite on the next turn.

CREATE TABLE chat_sessions (
  thread_id    TEXT PRIMARY KEY,

  -- Empty until the first turn names it. The UI renders "New chat" for an
  -- empty title rather than the server inventing one, because a placeholder
  -- stored as data is indistinguishable from a title the user chose.
  title        TEXT NOT NULL DEFAULT '',
  title_locked INTEGER NOT NULL DEFAULT 0,

  created_at   TEXT NOT NULL,
  -- Bumped on every turn. This is the list order: most recently spoken-to
  -- first, which is the order a chat list is useful in.
  updated_at   TEXT NOT NULL
);

CREATE INDEX chat_sessions_recent ON chat_sessions(updated_at DESC);
