# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Semantic retrieval, and the fusion of it with BM25.

BM25 matches words. This matches meaning, which is the only way "the thing
Fernando wanted changed" finds a mail that says "the modification you
requested". Whether that is worth an embedding pass over the corpus is what
``cos eval retrieval`` exists to answer.

The scan is brute force and stays that way until a profile says otherwise. An
ANN index trades recall for speed on corpora three orders of magnitude larger
than this one; here it would trade away exactness to save a millisecond.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Sequence
from dataclasses import replace

import numpy as np

from ..storage.vectors_repo import ItemVectorsRepo, VectorSet
from .base import Hit, clamp, normalise, reciprocal_rank_fusion
from .dates import DateRange
from .keyword import columns, row_to_hit

Embedder = Callable[[Sequence[str]], list[list[float]]]

# Each half of a hybrid search looks this much deeper than the caller asked, so
# fusion has material to disagree over. Fusing two top-10s mostly re-ranks the
# items both already agreed on.
FUSION_DEPTH = 4

# Chunks past this ordinal are *scored* but do not set the scale. A 200-slide
# deck or a book-length PDF otherwise contributes hundreds of rows to the mean,
# dragging the whole distribution toward whatever that one document is about --
# so every query's z-scores shift because one long file exists. DigUp measured
# the same effect and the same fix (`Model.swift:56`, `docStep = 40`): its real
# eval went 24 -> 22 of 26 answers-first when long files were allowed to set the
# scale, and back to 24 when they were excluded. 40 chunks is ~120,000
# characters here, so only genuinely long documents are affected at all.
DOC_STEP = 40

# Below this many rows a modality has no reliable mean of its own, so it borrows
# the overall one. Centering a three-row group on its own average would make
# those three rows z~0 by construction -- the group would be scored against
# itself and could never stand out, nor ever look bad.
MIN_MODALITY_ROWS = 20

# A floor under the standard deviation. When every vector scores nearly the same
# -- a query in no language the corpus uses, or a tiny index -- the real
# deviation approaches zero and dividing by it turns rounding noise into
# z-scores of 50, which a gate at 2.0 then waves through.
MIN_DEVIATION = 0.02


def cosine(matrix: np.ndarray, query: np.ndarray) -> np.ndarray:
    """Cosine similarity of one vector against every row.

    Zero-norm rows score 0 rather than NaN. An all-zero embedding means the
    model returned nothing useful for that item, and NaN would sort
    unpredictably into the middle of the results instead of the bottom.
    """
    norms = np.linalg.norm(matrix, axis=1)
    query_norm = float(np.linalg.norm(query))
    if query_norm == 0.0:
        return np.zeros(len(matrix), dtype=np.float32)
    safe = np.where(norms == 0.0, 1.0, norms)
    scores: np.ndarray = (matrix @ query) / (safe * query_norm)
    return scores


def _sets_scale(chunk_indexes: list[int], modalities: np.ndarray) -> np.ndarray:
    """Which rows are allowed to set the scale, counted per modality.

    The rule is "the first ``DOC_STEP`` pieces of a document", and a picture's
    ordinal has to be read in its own numbering space to get that right.
    Images are stored at ``IMAGE_CHUNK_BASE + n`` so that they cannot collide
    with text chunks on ``(item_key, chunk_index)``; compared raw, every image
    would exceed ``DOC_STEP`` and be excluded, leaving the image modality with
    no rows to average. It would then fall back to the overall mean -- the
    exact behaviour per-modality centering exists to avoid, and silently,
    since nothing about the result looks wrong.
    """
    from .indexer import IMAGE_CHUNK_BASE

    raw = np.asarray(chunk_indexes)
    ordinal = np.where(modalities == "image", raw - IMAGE_CHUNK_BASE, raw)
    return ordinal <= DOC_STEP


def _modality_means(
    scores: np.ndarray, modalities: np.ndarray, scale: np.ndarray
) -> np.ndarray:
    """The average score to subtract from each row, by what kind of thing it is.

    Text and image vectors sit at different levels for the same query -- the
    modality gap, measured on this corpus at **+0.083**: image-image similarity
    averages 0.729 and text-text 0.758, while text-image tops out at 0.660. Rank
    the two together on raw cosine and "same modality as the query" beats "same
    meaning as the query" every time, so a text question can never reach a
    diagram no matter how exactly the diagram answers it.

    Returned per row rather than per modality so the caller can subtract with
    one array operation.
    """
    overall = float(scores[scale].mean())
    means = np.full(len(scores), overall, dtype=np.float64)
    for name in np.unique(modalities):
        rows = modalities == name
        counted = rows & scale
        if int(counted.sum()) >= MIN_MODALITY_ROWS:
            means[rows] = float(scores[counted].mean())
    return means


def meaning(
    scores: np.ndarray, modalities: np.ndarray, scale: np.ndarray
) -> np.ndarray:
    """Cosines turned into a scale a threshold can be written against.

    Each row's score minus its modality's average, divided by the standard
    deviation of **all** the centred scores together. Two separate decisions,
    and the second one is the counter-intuitive half:

    * Centre *per modality*, because the gap above is an offset.
    * Scale by *one shared* deviation, not each modality's own. Giving a
      modality its own divisor stretches whichever group happens to be narrow
      until its best row dominates -- DigUp measured exactly this and reports it
      at ``Searcher.swift:317``: per-modality deviation buried PDF pages under
      pictures, and the shared one took three evals from 91 to 94 of 105 queries
      with the right answer first.

    **For a text-only index this is rank-preserving**, and deliberately so. It
    is an affine transform of the cosines, so nothing about today's results
    moves; what changes is that the number now means "standard deviations above
    typical for this query" instead of "cosine", which is the only basis on
    which a gate or a relative cutoff can be set at all. Absolute cosine was
    measured as unusable for that: a nonsense query ("lemon drizzle cake") still
    scored 0.6 against this corpus.
    """
    if not scale.any():
        scale = np.ones(len(scores), dtype=bool)
    centred = scores.astype(np.float64) - _modality_means(scores, modalities, scale)
    pool = centred[scale]
    mean = float(pool.mean())
    deviation = max(float(pool.std()), MIN_DEVIATION)
    z: np.ndarray = (centred - mean) / deviation
    return z


def _best_per_item(
    keys: list[str],
    scores: np.ndarray,
    want: int,
    allowed: set[str] | None = None,
) -> dict[str, tuple[float, int]]:
    """Top ``want`` *items* as ``key -> (score, winning row)``.

    ``allowed`` restricts which items may be returned, and is applied here
    rather than to the result because this is where the top N is taken: a
    caller filtering afterwards would be left with however few of its ten
    survived, with no way to ask for ten more. The z-scores themselves are
    computed before any of this and over the whole corpus, which is correct --
    "unusually high for this query" is a statement about every vector stored,
    not about whichever subset the user's date range left standing.

    Each item is scored by its best-matching chunk, and that chunk's row index
    is returned alongside so the caller can say where the match was.

    Max-pooling, not averaging. A query usually matches one passage of a long
    mail, and averaging that passage against thirteen unrelated ones buries
    exactly the item the user wanted -- the longer and more useful the thread,
    the harder it is penalised. The best chunk is the evidence; the rest is
    not evidence against it.

    This is also what stops one item consuming the whole result budget. Rows
    here are chunks, so the fourteen highest-scoring rows can all belong to one
    mail; taking the top ``want`` *rows* would return a single item where ten
    were asked for. The previous row-then-dedupe spelling had that bug
    latently -- it was invisible only because every item had exactly one row.

    A full ``argsort`` rather than ``argpartition``: the number of distinct
    items in any prefix is not known in advance, so there is no k to partition
    at. At this corpus size the sort is microseconds, and migration 006 already
    records the rule -- revisit when a scan shows up in a profile.
    """
    best: dict[str, tuple[float, int]] = {}
    for position in np.argsort(-scores):
        key = keys[int(position)]
        if key in best or (allowed is not None and key not in allowed):
            continue
        # The *row* is kept, not only its score. That row is the chunk that
        # actually matched, and therefore the slide or page worth citing and
        # the passage worth showing the model. Discarding it here is what used
        # to leave `search_items` quoting a document's opening text no matter
        # which part of it matched.
        best[key] = (float(scores[int(position)]), int(position))
        if len(best) >= want:
            break
    return best


def _excerpt(hit: Hit, chunk_index: int) -> str:
    """The text of the chunk that matched, re-derived rather than stored.

    Chunking is deterministic -- same title, same body, same budget, same cuts
    -- so running it again and taking ``chunk_index`` returns exactly the text
    that was embedded. Storing it instead would put a second copy of every
    document in the database to save a few microseconds of string slicing.

    Returns "" rather than raising if the chunk is gone: the body can have
    changed since the vector was written (that is what ``content_hash``
    detects), and a stale excerpt is worth less than none.
    """
    from .indexer import embeddable_chunks

    for index, text in embeddable_chunks(hit.title, hit.body):
        if index == chunk_index:
            return text
    return ""


class VectorBackend:
    """Cosine over the embeddings stored for one model."""

    name = "vector"

    def __init__(self, embed: Embedder, model: str) -> None:
        self._embed = embed
        self._model = model

    def search(
        self,
        conn: sqlite3.Connection,
        query: str,
        limit: int,
        *,
        dates: DateRange | None = None,
    ) -> list[Hit]:
        by_key, stored = self.ranked(conn, query, clamp(limit), dates=dates)
        return self._rows(conn, by_key, stored)

    def ranked(
        self,
        conn: sqlite3.Connection,
        query: str,
        want: int = 0,
        *,
        dates: DateRange | None = None,
    ) -> tuple[dict[str, tuple[float, int]], VectorSet]:
        """``key -> (z, winning row)`` for the best ``want`` items, plus the set.

        Split out of ``search`` so a caller that fuses this with something else
        can have the *scores* without the row fetch, and -- with ``want = 0``
        -- can have them for **every** item rather than a top slice.

        That distinction matters more than it looks. An item whose words match
        the query exactly can still sit outside the top forty by meaning, and a
        fusion that only saw a slice would score it as though its z were zero.
        The ranking would then be right about which items qualify and wrong
        about their order, which is harder to notice than being wrong about
        both.
        """
        text = normalise(query)
        if not text:
            return {}, VectorSet([], b"", 0, [], [], [])

        stored = ItemVectorsRepo(conn).load(self._model)
        keys, dim = stored.keys, stored.dim
        if not keys:
            # Nothing embedded yet. An empty result is the honest answer; the
            # remedy is an index pass, and inventing keyword hits here would
            # quietly report a different backend's opinion as this one's.
            return {}, stored

        vectors = self._embed([text])
        if not vectors or len(vectors[0]) != dim:
            got = len(vectors[0]) if vectors else 0
            raise ValueError(
                f"query embedded to {got} dimensions but {self._model!r} "
                f"vectors are {dim}. The stored index was built by a different model."
            )

        # '<f4' matches what vectors_repo.pack writes: float32, little-endian
        # on every platform, byteswapped at write time on a big-endian host.
        matrix = np.frombuffer(stored.buffer, dtype="<f4").reshape(len(keys), dim)
        scores = cosine(matrix, np.asarray(vectors[0], dtype=np.float32))

        # Rank on z, not cosine. Identical ordering while every vector is text
        # (see `meaning`), and the two diverge the moment images are indexed --
        # which is the point of doing it before they are.
        modalities = np.asarray(stored.modalities)
        z = meaning(scores, modalities, _sets_scale(stored.chunk_indexes, modalities))
        allowed = dates.keys(conn) if dates and not dates.empty else None
        return _best_per_item(keys, z, want or len(keys), allowed), stored

    def _rows(
        self,
        conn: sqlite3.Connection,
        by_key: dict[str, tuple[float, int]],
        stored: VectorSet,
    ) -> list[Hit]:
        """Fetch the winning rows in one statement, then restore score order."""
        if not by_key:
            return []
        placeholders = ",".join("?" * len(by_key))
        rows = conn.execute(
            f"SELECT {columns()} FROM items WHERE item_key IN ({placeholders})",  # noqa: S608
            tuple(by_key),
        ).fetchall()
        hits = []
        for row in rows:
            score, position = by_key[str(row["item_key"])]
            hit = row_to_hit(row, score, self.name)
            # Where the match was, and what it said. Both are empty for
            # anything embedded before migration 012, which is why they are
            # additive rather than assumed present downstream.
            #
            # A picture has no excerpt, and must not be given one: `_excerpt`
            # re-derives text by chunk index, so an image row -- whose index
            # is in a different numbering space entirely -- would either find
            # nothing or quote an unrelated passage as though it were what
            # matched. The location still stands ("slide 7"), which is the
            # part a reader needs.
            picture = stored.modalities[position] == "image"
            hits.append(
                replace(
                    hit,
                    loc=stored.locs[position],
                    excerpt="" if picture else _excerpt(hit, stored.chunk_indexes[position]),
                )
            )
        return sorted(hits, key=lambda h: h.score, reverse=True)


class HybridBackend:
    """BM25 and cosine, merged by rank.

    By rank and never by score: BM25 is an unbounded magnitude and cosine is
    bounded 0..1, so any weighted sum of the two is arithmetic across a
    category error. See ``base.reciprocal_rank_fusion``.
    """

    name = "hybrid"

    def __init__(self, *backends: object) -> None:
        self._backends = backends

    def search(
        self,
        conn: sqlite3.Connection,
        query: str,
        limit: int,
        *,
        dates: DateRange | None = None,
    ) -> list[Hit]:
        want = clamp(limit)
        depth = clamp(want * FUSION_DEPTH)
        rankings = []
        for backend in self._backends:
            search = getattr(backend, "search", None)
            if search is None:
                continue
            rankings.append(search(conn, query, depth, dates=dates))
        return reciprocal_rank_fusion(rankings)[:want]
