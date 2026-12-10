# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Storage for item embeddings.

Deliberately numpy-free. The maths lives in ``search.vector``; this layer only
packs and unpacks float32, which the standard library's ``array`` does fine.
Storage importing a numerics stack to hand back rows would be the wrong
direction of dependency, the same reasoning that keeps ``ModelRoutesRepo`` from
importing the model layer.

The interesting method is ``pending``. Re-embedding a whole corpus on every
index pass would make background indexing cost real NPU time for nothing, so
this asks the narrower question: which items have no vector *for this model*,
or one built from content that has since changed? An item whose stored
``content_hash`` still matches is already correctly embedded.
"""

from __future__ import annotations

import sqlite3
import sys
from array import array
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from ..time_utils import isoformat, utc_now
from .db import guard

# float32 little-endian. 'f' is 4 bytes on every platform CPython supports; the
# byteswap below makes the on-disk form identical on a big-endian host, so a
# database is portable even though we only ship for one architecture today.
TYPECODE = "f"
BIG_ENDIAN = sys.byteorder == "big"


def pack(values: Sequence[float]) -> bytes:
    buffer = array(TYPECODE, values)
    if BIG_ENDIAN:
        buffer.byteswap()
    return buffer.tobytes()


def unpack(blob: bytes) -> list[float]:
    buffer = array(TYPECODE)
    buffer.frombytes(blob)
    if BIG_ENDIAN:
        buffer.byteswap()
    return list(buffer)


@dataclass(frozen=True, slots=True)
class Pending:
    """An item that needs embedding, with the text to embed it from."""

    item_key: str
    content_hash: str
    title: str
    body: str


@dataclass(frozen=True, slots=True)
class VectorWrite:
    item_key: str
    content_hash: str
    values: Sequence[float]
    #: 0-based position within the item. A short item writes one row at 0.
    chunk_index: int = 0
    #: Where in the document this came from, ready to show: "slide 12",
    #: "page 7", "chunk 3". Text rather than a number because the unit differs
    #: by kind and a bare integer is ambiguous exactly where a reader checks it.
    loc: str = ""
    #: "text" or "image". Read back to z-score each modality against its own
    #: mean -- the two do not share a scale (measured gap +0.083).
    modality: str = "text"


@dataclass(frozen=True, slots=True)
class VectorSet:
    """Every stored vector for one model, plus what each row is.

    A dataclass rather than the tuple this used to return. Ranking now needs
    four parallel things per row, and a 5-tuple is where positional unpacking
    stops being readable and starts being a bug waiting for someone to add a
    fifth column in the wrong place.
    """

    #: One per row, repeating -- a 14-chunk item appears fourteen times.
    keys: list[str]
    #: All vectors end to end, float32: reshape to (len(keys), dim) with no copy.
    buffer: bytes
    dim: int
    #: Display-ready position of each chunk: "slide 12", "page 7", or "".
    locs: list[str]
    #: "text" or "image", per row.
    modalities: list[str]
    #: The chunk's ordinal within its item. Needed to recover the chunk's
    #: *text*, which is not stored: chunking is deterministic, so re-running it
    #: over the body and taking this index yields the passage that matched,
    #: without a second copy of every document in the database.
    chunk_indexes: list[int]


class ItemVectorsRepo:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn

    def pending(self, model: str, *, limit: int = 0) -> list[Pending]:
        """Items with no vector for ``model``, or one built from stale content.

        ``NOT EXISTS`` rather than the ``LEFT JOIN`` this used before migration
        010. One item now holds one row *per chunk*, so the join multiplied:
        a six-chunk mail came back six times, which embedded it six times and
        then put the same item in one batch twice -- a UNIQUE violation on
        ``(item_key, chunk_index)``, because the second copy restarted its
        chunk numbering at zero.

        "Current" means *any* chunk carries the item's present hash. That is
        sound because ``put_many`` writes every chunk of an item in one
        delete-then-insert, so the chunks of one item always share a hash --
        there is no state where some are fresh and others stale.
        """
        sql = """
            SELECT i.item_key, i.content_hash, i.title, i.body
              FROM items i
             WHERE NOT EXISTS (
                   SELECT 1 FROM item_vectors v
                    WHERE v.item_key = i.item_key
                      AND v.model = ?
                      AND v.content_hash IS i.content_hash
             )
             ORDER BY i.last_seen_at DESC
        """
        params: tuple[object, ...] = (model,)
        if limit > 0:
            sql += " LIMIT ?"
            params = (model, limit)
        with guard(self._conn):
            rows = self._conn.execute(sql, params).fetchall()
        return [
            Pending(
                item_key=str(row["item_key"]),
                content_hash=str(row["content_hash"]),
                title=str(row["title"] or ""),
                body=str(row["body"] or ""),
            )
            for row in rows
        ]

    def put_many(self, writes: Iterable[VectorWrite], *, model: str) -> int:
        """Store vectors, replacing every previous chunk of each item.

        Delete-then-insert rather than upsert-per-row, because the chunk count
        is a function of the text and the text changes. An item edited from
        14,000 characters down to 2,000 goes from 14 chunks to 2; upserting
        rows 0 and 1 would leave chunks 2..13 in place, still carrying the new
        ``content_hash`` -- so ``pending`` would consider the item current, and
        twelve orphan vectors of deleted text would keep matching queries
        forever. That is a silent wrong answer, which is worse than a rebuild.
        """
        stamp = isoformat(utc_now())
        rows = [
            (
                w.item_key,
                w.chunk_index,
                model,
                len(w.values),
                pack(w.values),
                w.content_hash,
                stamp,
                w.loc,
                w.modality,
            )
            for w in writes
        ]
        if not rows:
            return 0
        keys = sorted({(r[0],) for r in rows})
        with guard(self._conn):
            self._conn.executemany(
                "DELETE FROM item_vectors WHERE item_key = ?", keys
            )
            self._conn.executemany(
                """
                INSERT INTO item_vectors (
                    item_key, chunk_index, model, dim, vec, content_hash, built_at,
                    loc, modality
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                rows,
            )
        return len(rows)

    def load(self, model: str) -> VectorSet:
        """Current vectors for ``model``, with the per-row labels ranking needs.

        One buffer rather than a list of blobs so the caller can reshape it
        into a matrix without a per-row copy. Returns an empty result rather
        than raising when nothing is embedded yet -- "no vectors" is a state
        the backend reports, not a failure.

        An item can change before its vectors are replaced. Only a matching
        hash can rank the current content or locate a chunk within it.

        **``keys`` repeats.** One row is one chunk, so a 14-chunk mail appears
        fourteen times and ``keys[i]`` names the item that row ``i`` belongs
        to. Every list here is parallel to the rows of the reshaped matrix, so
        ``locs[i]`` and ``modalities[i]`` describe the same chunk as
        ``keys[i]`` -- which is what lets the backend report *where* a hit came
        from instead of only *that* it did. A caller that assumes ``keys`` is
        unique will return the same item several times;
        ``VectorBackend.search`` max-pools by key for exactly this reason.
        """
        with guard(self._conn):
            rows = self._conn.execute(
                """
                SELECT v.item_key, v.chunk_index, v.dim, v.vec, v.loc, v.modality
                  FROM item_vectors v
                  JOIN items i ON i.item_key = v.item_key
                 WHERE v.model = ? AND v.content_hash IS i.content_hash
                 ORDER BY v.item_key, v.chunk_index
                """,
                (model,),
            ).fetchall()
        if not rows:
            return VectorSet([], b"", 0, [], [], [])

        dims = {int(row["dim"]) for row in rows}
        if len(dims) != 1:
            # One model must mean one geometry. If it does not, something wrote
            # under a name it did not own, and silently reshaping would compare
            # vectors that share no space.
            raise ValueError(f"model {model!r} has vectors of mixed dimensions: {sorted(dims)}")
        dim = dims.pop()

        keys = [str(row["item_key"]) for row in rows]
        buffer = b"".join(bytes(row["vec"]) for row in rows)
        expected = len(keys) * dim * 4
        if len(buffer) != expected:
            raise ValueError(
                f"model {model!r}: expected {expected} bytes of vector data, got {len(buffer)}"
            )
        return VectorSet(
            keys=keys,
            buffer=buffer,
            dim=dim,
            locs=[str(row["loc"] or "") for row in rows],
            modalities=[str(row["modality"] or "text") for row in rows],
            chunk_indexes=[int(row["chunk_index"]) for row in rows],
        )

    def coverage(self, model: str) -> tuple[int, int]:
        """(embedded and current, total items) -- what `cos index status` shows.

        ``COUNT(DISTINCT v.item_key)``, not ``COUNT(*)``: one item can hold
        fourteen chunks, and a plain row count would report "2,250 of 1,161
        embedded" -- a coverage figure above 100% that reads as a bug in the
        counter rather than as the chunking it actually describes.
        """
        with guard(self._conn):
            total = int(self._conn.execute("SELECT COUNT(*) AS n FROM items").fetchone()["n"])
            current = int(
                self._conn.execute(
                    """
                    SELECT COUNT(DISTINCT v.item_key) AS n
                      FROM items i
                      JOIN item_vectors v ON v.item_key = i.item_key
                     WHERE v.model = ? AND v.content_hash IS i.content_hash
                    """,
                    (model,),
                ).fetchone()["n"]
            )
        return current, total

    def chunk_count(self, model: str) -> int:
        """Rows, not items -- what the corpus actually cost to embed."""
        with guard(self._conn):
            row = self._conn.execute(
                "SELECT COUNT(*) AS n FROM item_vectors WHERE model = ?", (model,)
            ).fetchone()
        return int(row["n"])
