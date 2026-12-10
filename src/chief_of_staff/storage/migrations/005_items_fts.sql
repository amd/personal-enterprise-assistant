-- Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
-- SPDX-License-Identifier: MIT

-- Full-text search over items, ranked.
--
-- What this replaces: `WHERE title LIKE '%...%' OR body LIKE '%...%'`, ordered
-- by last_seen_at. That is a phrase match with no ranking -- "router change
-- Fernando" only matches an item containing that exact run of characters, and
-- when something does match, a relevant item from last week loses to an
-- irrelevant one fetched this morning. It was the only retrieval the agent had.
--
-- FTS5 is compiled into the SQLite that ships with our Python (verified:
-- 3.51.2, FTS5 and bm25 both present), so this costs no extension, no new
-- dependency and nothing extra in the installer.
--
-- `content='items'` makes this an EXTERNAL CONTENT index: the tokens are
-- stored, the text is not. Bodies are roughly 40% of the database already, and
-- a contentful FTS table would copy every one of them. The index reads through
-- to `items` by rowid when it needs the original.
--
-- HAZARD, since external content is a rowid join: `items` has a TEXT primary
-- key, so its rowid is implicit, and VACUUM is permitted to renumber implicit
-- rowids. Nothing in this codebase runs VACUUM today. If anything ever does,
-- it must be followed by:
--     INSERT INTO items_fts(items_fts) VALUES('rebuild');
-- Without that the index silently returns rows that no longer correspond to
-- the text that matched -- wrong results rather than no results.

CREATE VIRTUAL TABLE items_fts USING fts5(
  title,
  body,
  content='items',
  content_rowid='rowid'
);

-- Backfill what is already stored. New databases no-op; existing ones get
-- their whole corpus indexed as part of the migration rather than waiting for
-- each item to be touched again.
INSERT INTO items_fts(rowid, title, body)
  SELECT rowid, title, body FROM items;

CREATE TRIGGER items_fts_insert AFTER INSERT ON items BEGIN
  INSERT INTO items_fts(rowid, title, body)
    VALUES (new.rowid, new.title, new.body);
END;

CREATE TRIGGER items_fts_delete AFTER DELETE ON items BEGIN
  INSERT INTO items_fts(items_fts, rowid, title, body)
    VALUES ('delete', old.rowid, old.title, old.body);
END;

-- Guarded on content_hash, and that guard is the whole point. ItemsRepo._touch
-- UPDATEs a row on every *sighting* of unchanged content to refresh signals and
-- last_seen_at -- and a 24-hour window re-sees most of yesterday every morning.
-- An unguarded trigger would therefore re-index nearly the entire corpus on
-- every run, to write back exactly what was already there. content_hash exists
-- to answer "did the substance change?", which is the same question.
CREATE TRIGGER items_fts_update AFTER UPDATE ON items
WHEN old.content_hash IS NOT new.content_hash
BEGIN
  INSERT INTO items_fts(items_fts, rowid, title, body)
    VALUES ('delete', old.rowid, old.title, old.body);
  INSERT INTO items_fts(rowid, title, body)
    VALUES (new.rowid, new.title, new.body);
END;
