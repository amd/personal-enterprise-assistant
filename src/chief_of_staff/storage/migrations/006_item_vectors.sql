-- Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
-- SPDX-License-Identifier: MIT

-- Embeddings for semantic retrieval.
--
-- BM25 (migration 005) finds items that share *words* with the query. It
-- cannot find "the thing Fernando wanted changed" in a mail that says "the
-- modification you requested", because they have no words in common. That gap
-- is what this table is for -- and whether it is worth its cost is a question
-- `cos eval retrieval` answers with a number rather than an assumption.
--
-- One row per item, not per chunk. Items here are mails, messages, issues and
-- calendar entries -- short enough to embed whole. Chunking is the right answer
-- for documents and the wrong one for a two-line Teams message, where it would
-- turn one item into several hits that all mean the same thing.
--
-- Three columns carry the correctness of the whole scheme:
--
-- `model` -- vectors from different models are not comparable, and comparing
--   them anyway yields confident nonsense rather than an error. Every query
--   filters on it, so a model change simply finds no vectors and rebuilds,
--   instead of ranking today's query against last month's embedding space.
--
-- `dim` -- stored rather than assumed, so a model that quietly changes its
--   output size is caught on read instead of producing a garbled BLOB reshape.
--
-- `content_hash` -- the item's hash AT THE TIME IT WAS EMBEDDED. This is what
--   makes re-indexing incremental: an item whose hash still matches is already
--   correctly embedded and is skipped. Without it, the only options are
--   re-embedding the entire corpus on every pass or trusting that nothing
--   changed. It is the same mechanism the FTS update trigger uses, for the
--   same reason.
--
-- No ANN index, deliberately. At the current corpus size a brute-force scan is
-- sub-millisecond, and the structures that avoid a scan (and the loadable C
-- extensions that provide them) exist for corpora three orders of magnitude
-- larger. Revisit when a scan actually shows up in a profile.

CREATE TABLE item_vectors (
  item_key     TEXT PRIMARY KEY REFERENCES items(item_key) ON DELETE CASCADE,

  model        TEXT NOT NULL,
  dim          INTEGER NOT NULL,
  -- float32, little-endian, `dim` of them. Not JSON: a 768-float array costs
  -- ~3KB as BLOB and ~15KB as text, and has to be parsed on every query.
  vec          BLOB NOT NULL,

  content_hash TEXT NOT NULL,
  built_at     TEXT NOT NULL
);

-- Every read filters by model; every write checks staleness by hash.
CREATE INDEX item_vectors_model ON item_vectors(model, content_hash);
