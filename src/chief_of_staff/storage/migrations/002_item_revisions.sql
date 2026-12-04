-- Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
-- SPDX-License-Identifier: MIT

-- Item content history.
--
-- `items` holds the CURRENT state of each fetched thing; its upsert overwrites
-- title/body and bumps `revision`. That records *that* something changed but
-- not *what* it said before, so a question like "what did she add to that
-- thread yesterday?" was unanswerable from the store.
--
-- This table keeps the superseded content. One row is written per observed
-- content change -- not per run -- so an item nobody touches costs nothing no
-- matter how often it is re-fetched. The `items` row stays the fast path for
-- every ordinary read; this is only consulted when someone asks about change.

CREATE TABLE item_revisions (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,
  item_key      TEXT NOT NULL REFERENCES items(item_key) ON DELETE CASCADE,

  -- The state being superseded, i.e. what `items` held before this change.
  revision      INTEGER NOT NULL,
  title         TEXT NOT NULL,
  body          TEXT NOT NULL DEFAULT '',
  content_hash  TEXT NOT NULL,
  signals_json  TEXT NOT NULL DEFAULT '{}',

  -- Provenance: when we last saw this version, and which run replaced it.
  source_updated_at TEXT,
  observed_at       TEXT NOT NULL,
  superseded_at     TEXT NOT NULL,
  superseded_by_run TEXT NOT NULL,

  -- Cheap summary so the common question ("how much changed?") needs no diff.
  body_delta_chars  INTEGER NOT NULL DEFAULT 0,

  UNIQUE (item_key, revision)
);

CREATE INDEX item_revisions_item ON item_revisions(item_key, revision DESC);
CREATE INDEX item_revisions_when ON item_revisions(superseded_at DESC);

-- Retention is a separate job, never part of a resync: dropping history while
-- writing it is how you lose the thing you were trying to keep.
