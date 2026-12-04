# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Loading a seed set, and standing up the corpus it refers to.

Two modes, one file format. A seed file may carry its own ``corpus``, in which
case the eval builds a throwaway database from it and is fully self-contained --
no Lemonade, no sync, no live data, and the same numbers on every machine. Or it
may carry only ``queries``, whose ``expected`` keys name real items in
``cos.db``.

That is the whole swap-in path for real seed queries: write a file with no
``corpus`` block and run against the live database. The harness, the backends
and the metrics are identical, which is the point -- a synthetic set that
exercised a different code path would be measuring something else.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from ..errors import ConfigError
from ..storage.db import connect
from ..storage.migrate import migrate
from .harness import SeedQuery

DATA_DIR = Path(__file__).parent / "data"
SYNTHETIC = DATA_DIR / "synthetic.json"

# A fixed run id and timestamp: the corpus is a fixture, and a real clock would
# make last_seen_at ordering -- which the LIKE baseline ranks by -- differ
# between runs and quietly change its score.
RUN = "eval-run"
SEEN = "2026-09-26T00:00:00Z"


@dataclass(frozen=True, slots=True)
class CorpusItem:
    item_key: str
    source: str
    title: str
    body: str
    author: str = ""
    occurs_at: str | None = None


@dataclass(frozen=True, slots=True)
class SeedSet:
    name: str
    queries: tuple[SeedQuery, ...]
    corpus: tuple[CorpusItem, ...] = ()
    note: str = ""

    @property
    def self_contained(self) -> bool:
        """Whether this set brings its own corpus, or names live items."""
        return bool(self.corpus)


def load(path: Path | None = None) -> SeedSet:
    source = path or SYNTHETIC
    if not source.exists():
        raise ConfigError(f"No seed file at {source}")
    try:
        raw = json.loads(source.read_text(encoding="utf-8"))
    except ValueError as exc:
        raise ConfigError(f"{source} is not valid JSON: {exc}") from exc

    queries = tuple(
        SeedQuery(
            id=str(q["id"]),
            query=str(q["query"]),
            expected=tuple(str(k) for k in q.get("expected", ())),
            note=str(q.get("note", "")),
        )
        for q in raw.get("queries", ())
    )
    if not queries:
        raise ConfigError(f"{source} defines no queries")

    corpus = tuple(
        CorpusItem(
            item_key=str(c["item_key"]),
            source=str(c.get("source", "synthetic")),
            title=str(c.get("title", "")),
            body=str(c.get("body", "")),
            author=str(c.get("author", "")),
            occurs_at=c.get("occurs_at"),
        )
        for c in raw.get("corpus", ())
    )
    return SeedSet(
        name=str(raw.get("name", source.stem)),
        queries=queries,
        corpus=corpus,
        note=str(raw.get("note", "")),
    )


def build(conn: sqlite3.Connection, items: tuple[CorpusItem, ...]) -> int:
    """Insert a fixture corpus. The FTS triggers index it on the way in."""
    conn.executemany(
        """
        INSERT INTO items (
            item_key, source, kind, external_id, cluster_key, title, body,
            author, occurs_at, content_hash, first_seen_run, last_seen_run, last_seen_at
        ) VALUES (?, ?, 'synthetic', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        [
            (
                item.item_key,
                item.source,
                item.item_key,
                item.item_key,
                item.title,
                item.body,
                item.author,
                item.occurs_at,
                # The hash only has to be stable and distinct per item: nothing
                # in an eval re-fetches, so it is never compared to a real one.
                f"hash-{item.item_key}",
                RUN,
                RUN,
                SEEN,
            )
            for item in items
        ],
    )
    return len(items)


def materialise(seeds: SeedSet, directory: Path) -> sqlite3.Connection:
    """A migrated database holding the seed set's corpus."""
    conn = connect(directory / "eval.db")
    migrate(conn)
    build(conn, seeds.corpus)
    return conn


def check_against(conn: sqlite3.Connection, seeds: SeedSet) -> list[str]:
    """Expected keys that do not exist in this database.

    Run before scoring a live corpus. Every backend scores zero on a query
    whose expected items were never indexed, which reads in the results table
    as "retrieval is broken" rather than "the seed file is stale".
    """
    wanted = {key for seed in seeds.queries for key in seed.expected}
    if not wanted:
        return []
    placeholders = ",".join("?" * len(wanted))
    present = {
        str(row["item_key"])
        for row in conn.execute(
            f"SELECT item_key FROM items WHERE item_key IN ({placeholders})",  # noqa: S608
            tuple(wanted),
        )
    }
    return sorted(wanted - present)
