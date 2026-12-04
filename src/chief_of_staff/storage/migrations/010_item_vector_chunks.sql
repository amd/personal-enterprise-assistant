-- Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
-- SPDX-License-Identifier: MIT

-- One vector per *chunk*, not per item.
--
-- Migration 006 chose one row per item and gave a reason: items here are
-- "mails, messages, issues and calendar entries -- short enough to embed
-- whole". Measured against the real corpus, that is half true, and the half
-- that is false is most of the text:
--
--     source             items   over the 900-char cap   median length
--     github               621         449  (72%)              1,717
--     outlook_mail         110          75  (68%)              2,302
--     outlook_calendar     100          24  (24%)                684
--     teams                313           5  ( 2%)                 69
--
-- 690k of 2,020,964 characters were reaching the index -- 34%. A mail at the
-- 90th percentile is 11,694 characters, of which 900 were embedded. The text
-- was never missing: FTS5 (migration 005) indexes the untruncated body, so
-- keyword search could always find it and only semantic search could not.
--
-- 006's other objection stands and is answered elsewhere rather than here:
-- chunking "would turn one item into several hits that all mean the same
-- thing". Two things prevent that. A 69-character Teams message still produces
-- exactly one chunk -- the chunker splits what is long, not everything -- and
-- `VectorBackend.search` max-pools chunk scores back to one score per item
-- before taking top-k, so a 14-chunk mail occupies one result slot. Without
-- that pooling a single long thread could fill the agent's entire hit budget,
-- which would be a worse failure than the truncation this replaces.
--
-- The 900-char cap was never a model limit. `nomic-embed-text-v1` reports
-- `context_length: 8192`; the wall is llama-server's 512-token physical batch
-- (hard constraint #22), which answers an over-long input with "increase the
-- physical batch size". Raising it per model
-- (`cos lemonade embed-setup`) moves the wall to the 2048-token context
-- window, and 4,000 characters of the densest real mail in this corpus
-- measures comfortably inside that -- verified against the six longest bodies
-- stored here, the worst of which is 26,878 characters.
--
-- Dropped and recreated rather than migrated. Vectors are derived data: every
-- row is reproducible by `cos index build`, the chunk boundaries have changed
-- so no existing row is still correct, and a backfill would have to invent a
-- `chunk_index` for vectors built from a different text. Rebuilding is both
-- cheaper and the only honest option.

DROP TABLE IF EXISTS item_vectors;

CREATE TABLE item_vectors (
  item_key     TEXT NOT NULL REFERENCES items(item_key) ON DELETE CASCADE,

  -- 0-based, in document order. A single-chunk item has exactly one row, with
  -- chunk_index 0, which is byte-for-byte what migration 006 stored.
  chunk_index  INTEGER NOT NULL DEFAULT 0,

  model        TEXT NOT NULL,
  dim          INTEGER NOT NULL,
  -- float32, little-endian, `dim` of them. Not JSON: a 768-float array costs
  -- ~3KB as BLOB and ~15KB as text, and has to be parsed on every query.
  vec          BLOB NOT NULL,

  -- The item's hash AT THE TIME IT WAS EMBEDDED, repeated on every chunk of
  -- the item. Denormalised on purpose: staleness is still decided per item,
  -- and carrying it per row keeps `pending`'s LEFT JOIN a single join rather
  -- than a join plus a subquery.
  content_hash TEXT NOT NULL,
  built_at     TEXT NOT NULL,

  PRIMARY KEY (item_key, chunk_index)
);

-- Every read filters by model; every write checks staleness by hash.
CREATE INDEX item_vectors_model ON item_vectors(model, content_hash);
