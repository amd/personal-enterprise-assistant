-- Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
-- SPDX-License-Identifier: MIT

-- Where a chunk came from, and what kind of thing it is.
--
-- Two columns, added for two different reasons that happen to need the same
-- migration.
--
-- `loc` is the answer to "where in the document". Today a citation can name a
-- file and nothing more, which for a 200-slide deck is barely a citation at
-- all. Worse, the chunk that actually matched is computed and then discarded:
-- `VectorBackend._best_per_item` max-pools to one score per item and keeps the
-- score, not the index -- so `search_items` falls back to `items.body`, and
-- hands the model the document's *opening* text no matter which slide
-- matched. That is an answer-quality bug before it is a citation bug: the
-- model reasons over the wrong passage.
--
-- Stored as TEXT rather than INTEGER because the unit differs by kind and the
-- renderer should not have to guess: "slide 12", "page 7", "chunk 3". A
-- number alone would be ambiguous exactly where a user is most likely to
-- check it.
--
-- `modality` is what makes images rankable alongside text. Measured on this
-- corpus with EmbeddingGemma 2: image-image similarity averages 0.729 and
-- text-text 0.758, but text-image only 0.660 -- a modality gap of +0.083. Rank
-- by raw cosine across both and the ordering drifts toward "same kind of
-- thing" rather than "same meaning". Subtracting each modality's own mean
-- before comparing is what DigUp's `Searcher.swift` does, and the column is
-- what lets the query compute those means without re-deriving the kind from
-- the item.
--
-- ALTER rather than the drop-and-recreate migration 010 chose. 010 dropped
-- because chunk boundaries had changed, so no stored row was still correct.
-- Nothing about an existing vector is wrong here -- a text chunk embedded
-- yesterday is still a text chunk at the same position -- it merely lacks a
-- label. Dropping would force a full re-embed of every corpus for a column
-- that defaults correctly for all of them.
--
-- Existing rows therefore get `modality = 'text'`, which is true of every
-- vector written before images existed, and an empty `loc`, which is honest:
-- their position was never recorded and cannot be invented now. They fill in
-- as items are re-embedded.

ALTER TABLE item_vectors ADD COLUMN loc TEXT NOT NULL DEFAULT '';

ALTER TABLE item_vectors ADD COLUMN modality TEXT NOT NULL DEFAULT 'text';

-- Reads that z-score per modality scan every row of one model and group by
-- modality; the existing `item_vectors_model` index covers the model filter
-- but leaves the grouping to a sort over the whole set.
CREATE INDEX item_vectors_modality ON item_vectors(model, modality);
