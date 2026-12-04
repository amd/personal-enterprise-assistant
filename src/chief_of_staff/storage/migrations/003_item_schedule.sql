-- Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
-- SPDX-License-Identifier: MIT

-- Align `items` with what connectors actually produce.
--
-- Two mismatches, both found by reading the schema against the Item dataclass
-- before writing the first row rather than after.
--
-- 1. `occurs_at` / `ends_at` did not exist. Item gained them when the calendar
--    connector landed: they carry when a thing is *scheduled* -- a meeting's
--    slot, a Jira due date -- as distinct from when the record last changed.
--    Without these columns, persisting a calendar item would silently discard
--    the one field that makes it a calendar item.
--
-- 2. `created_at` / `updated_at` were NOT NULL, but five of the six connectors
--    can legitimately produce neither. Graph omits createdDateTime on some
--    event types, GitHub omits dates on malformed payloads, and Jira's
--    timestamps are unparseable often enough that parse_stamp returns None by
--    design. NOT NULL would have turned a missing optional field into a failed
--    insert, i.e. a lost item.
--
-- The table is rebuilt rather than ALTERed because SQLite cannot drop a NOT
-- NULL constraint in place. Safe to do wholesale: nothing writes to `items`
-- yet, so there is no data to preserve -- and doing it now costs nothing,
-- whereas doing it after the first briefing would not.

CREATE TABLE items_new (
  item_key       TEXT PRIMARY KEY,
  source         TEXT NOT NULL,
  kind           TEXT NOT NULL,
  external_id    TEXT NOT NULL,
  cluster_key    TEXT NOT NULL,
  thread_key     TEXT,
  url            TEXT,
  title          TEXT NOT NULL,
  body           TEXT NOT NULL DEFAULT '',
  author         TEXT,
  scope          TEXT,

  -- When the record came into being and last changed. Nullable: absent is a
  -- real answer, and inventing one would corrupt "what changed since
  -- yesterday" for every item that lacks it.
  created_at     TEXT,
  updated_at     TEXT,

  -- When the thing is scheduled to happen, and when it finishes. Null for
  -- sources that have no such notion -- mail, Hacker News, most GitHub items.
  occurs_at      TEXT,
  ends_at        TEXT,

  content_hash   TEXT NOT NULL,
  signals_json   TEXT NOT NULL DEFAULT '{}',
  raw_json       TEXT NOT NULL DEFAULT '{}',
  first_seen_run TEXT NOT NULL,
  last_seen_run  TEXT NOT NULL,
  last_seen_at   TEXT NOT NULL,
  revision       INTEGER NOT NULL DEFAULT 1
);

INSERT INTO items_new (
  item_key, source, kind, external_id, cluster_key, thread_key, url, title,
  body, author, scope, created_at, updated_at, content_hash, signals_json,
  raw_json, first_seen_run, last_seen_run, last_seen_at, revision
)
SELECT
  item_key, source, kind, external_id, cluster_key, thread_key, url, title,
  body, author, scope, created_at, updated_at, content_hash, signals_json,
  raw_json, first_seen_run, last_seen_run, last_seen_at, revision
FROM items;

DROP TABLE items;

ALTER TABLE items_new RENAME TO items;

-- Recreated because DROP TABLE takes its indexes with it. Same names and same
-- definitions as 001 -- a rebuild should restore the table, not quietly
-- redesign its access paths.
CREATE INDEX items_cluster ON items(cluster_key);
CREATE INDEX items_updated ON items(source, updated_at DESC);

-- The one genuinely new access path: "what is on today" and "what is overdue"
-- are both range scans over occurs_at, and the partial index keeps it to the
-- minority of items that are scheduled at all.
CREATE INDEX items_occurs ON items(occurs_at) WHERE occurs_at IS NOT NULL;
