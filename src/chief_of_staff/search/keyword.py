# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Keyword retrieval: the baseline we have, and the one worth having.

``LikeBackend`` is what the agent has been using, moved here unchanged so the
eval has an honest floor to measure against. It is worse than it looks: the
needle is the *whole query* as one substring, so "router change Fernando" only
matches an item containing that exact run of characters. It is a phrase match
wearing a keyword search's clothes, and it has no ranking -- results come back
in last-seen order, which is why a relevant item from last week loses to an
irrelevant one from this morning.

``Fts5Backend`` is the same corpus through SQLite's own inverted index, ranked
by BM25. No extension and no new dependency: FTS5 is compiled into the SQLite
that ships with our Python.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence

from ..errors import ConfigError
from .base import Hit, clamp, normalise
from .dates import DateRange

# Every column the agent tool renders, so a hit needs no follow-up query.
# All three timestamps, because each is the right date for a different source
# and only `Hit.when` knows which -- see its docstring.
_FIELDS = (
    "item_key",
    "source",
    "title",
    "author",
    "url",
    "occurs_at",
    "created_at",
    "updated_at",
    "body",
)


def columns(alias: str = "") -> str:
    """The item fields a ``Hit`` carries, qualified for a joined query.

    A function rather than the constant it replaces, because the last of these
    is *derived* and the string surgery that qualified that constant --
    ``', i.'.join(COLUMNS.split(', '))`` -- cannot survive a column whose own
    text contains a comma.

    ``unreadable`` comes out of ``raw_json`` rather than a column of its own:
    only two of six sources ever set it, and every one of them already writes
    the reason there. A migration to hoist it would buy nothing a json_extract
    over an already-filtered result set does not.
    """
    at = f"{alias}." if alias else ""
    plain = ", ".join(f"{at}{field}" for field in _FIELDS)
    return f"{plain}, json_extract({at}raw_json, '$.unextractable') AS unreadable"


def row_to_hit(row: sqlite3.Row, score: float, via: str) -> Hit:
    return Hit(
        item_key=str(row["item_key"]),
        score=score,
        source=str(row["source"]),
        title=str(row["title"] or ""),
        body=str(row["body"] or ""),
        author=row["author"],
        url=row["url"],
        occurs_at=row["occurs_at"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        unreadable=str(row["unreadable"] or ""),
        via=via,
    )


class LikeBackend:
    """Substring scan, last-seen order. The behaviour being replaced."""

    name = "like"

    def search(
        self,
        conn: sqlite3.Connection,
        query: str,
        limit: int,
        *,
        dates: DateRange | None = None,
    ) -> list[Hit]:
        text = normalise(query)
        if not text:
            return []
        needle = f"%{text}%"
        window, bounds = dates.clause("items") if dates else ("", [])
        rows = conn.execute(
            f"""
            SELECT {columns()}
              FROM items
             WHERE (title LIKE ? OR body LIKE ?){window}
             ORDER BY last_seen_at DESC
             LIMIT ?
            """,  # noqa: S608 -- `columns()` builds from a module constant; values are bound
            (needle, needle, *bounds, clamp(limit)),
        ).fetchall()
        # Score stays 0.0 on purpose. There is no ranking here, and inventing
        # one would let the eval credit this backend with judgement it lacks.
        return [row_to_hit(row, 0.0, self.name) for row in rows]


def match_expression(query: str) -> str:
    """Turn user text into something FTS5's parser will accept.

    Every token is quoted. Unquoted input is a query *language* -- bare ``-``
    negates, ``*`` truncates, ``:`` is a column filter, and a stray ``"``
    raises ``fts5: syntax error``. A mail subject like "Re: Q3 -- status?"
    would be a parse error rather than a search, and the user would see a
    crash where they expected no results.

    Tokens are joined with **OR**, not FTS5's default implicit AND. Measured,
    not assumed: on the synthetic seed set, AND scored 0.38 coverage and missed
    "when is the team lunch" outright, because AND demands the item also
    contain "when" and "is". Real questions are full of function words, and
    requiring every one of them turns a keyword search into a phrase search
    with extra steps.

    OR needs no stopword list to stay useful, because BM25 already discounts
    terms by how common they are: "lunch" carries the ranking and "the"
    contributes almost nothing. A stopword list would be a second, worse
    version of a thing the ranker does properly.
    """
    tokens = [t.replace('"', "") for t in normalise(query).split()]
    return " OR ".join(f'"{token}"' for token in tokens if token)


# Words that say what *kind* of thing to look for, or nothing at all. Dropped
# from coverage only -- never from the FTS5 match, where BM25 already discounts
# them properly and removing them would change what the keyword search finds.
#
# Coverage needs them gone because it weighs every term the same. "what did we
# decide about the memory bandwidth bottleneck" has nine words, of which five
# carry no subject; an item containing only "the" would score 1/9 coverage and
# clear a `coverage > 0` anchor on the strength of a definite article. That is
# the exact check the anchor exists to make, so the noise cannot be tolerated
# there the way it can in ranking.
#
# The kind words ("document", "slides", "email") are DigUp's addition and earn
# their place here for the same reason they do there: "find the slide about
# roadmap" is asking for a slide, not for documents containing the word
# "slide". Keeping them would give every PowerPoint in the corpus free
# coverage on a query that names the format.
STOPWORDS = frozenset(
    """
    a an the of in on at to for with and or that this these those from about as by
    where what which who whom when why how is was are were be been being am do does did
    it its some any all find show get give tell list need want please can could would
    i me my mine we us our ours you your yours he him his she her hers they them their
    file files document documents doc docs slide slides deck decks presentation
    sheet sheets spreadsheet pdf email emails mail message messages chat note notes
    page pages folder attachment summary summarise summarize
    """.split()
)

# Two letters is the shortest thing that can carry subject matter here. One
# letter is a list marker or an initial, and it matches most of the corpus.
MIN_TERM_CHARS = 2

# Below this, a prefix match is not a near-miss on word form, it is a wildcard.
MIN_PREFIX_CHARS = 3



def terms(query: str) -> list[str]:
    """The content words of a query: lowercased, de-duplicated, stopwords gone.

    Order is preserved and duplicates are dropped, so "budget for the budget
    review" is two terms rather than three -- otherwise repeating a word would
    let one match count twice toward coverage.
    """
    seen: set[str] = set()
    out = []
    for raw in normalise(query).lower().split():
        token = "".join(c for c in raw if c.isalnum() or c == "_")
        if len(token) < MIN_TERM_CHARS or token in STOPWORDS or token in seen:
            continue
        seen.add(token)
        out.append(token)
    return out


def coverage(
    conn: sqlite3.Connection, query: str, item_keys: Sequence[str]
) -> dict[str, float]:
    """Share of the query's content words each item contains, anywhere in it.

    A different question from BM25, and the reason both exist. BM25 asks "how
    well does this item match?" and answers on an unbounded scale that mixes
    term rarity with length normalisation. This asks "how much of what you
    typed is actually *in* here?" and answers with a fraction -- which is the
    only one of the two that can be compared against a fixed threshold, or
    added to anything.

    It is what anchors a semantic hit to the words the user chose. Meaning
    alone cannot do that job on this corpus: "lemon drizzle cake" scores z=3.33
    against 581 work documents, standing out from the distribution exactly as a
    real query would, because standing out is a statement about the other
    vectors and not about the question.

    One ``MATCH`` per term, restricted to items already in hand, following
    DigUp's second pass (``Searcher.swift:165-170``). N small indexed queries
    rather than one clever one: FTS5 cannot report *which* of an OR'd set of
    terms matched a row, and reconstructing that from the body in Python would
    re-tokenise text the index has already tokenised -- and would disagree with
    it on exactly the words that decide the gate.

    **``items_fts`` has no stemmer** (migration 005 takes FTS5's default
    tokenizer), so "ceiling" does not find "ceilings" and a query phrased in a
    different word form would score zero coverage and be gated out of a genuine
    match. ``_pattern`` is the answer, and it is DigUp's: a word that appears
    nowhere in the index *as typed* is retried as a prefix. Only then -- a word
    that is present as written stays whole, so "cat" cannot drag in "category".
    """
    words = terms(query)
    if not words or not item_keys:
        return {}

    placeholders = ",".join("?" * len(item_keys))
    share = 1.0 / len(words)
    found: dict[str, float] = {}
    for word in words:
        pattern = _pattern(conn, word)
        rows = conn.execute(
            f"""
            SELECT DISTINCT i.item_key
              FROM items_fts
              JOIN items i ON i.rowid = items_fts.rowid
             WHERE items_fts MATCH ? AND i.item_key IN ({placeholders})
            """,  # noqa: S608 -- placeholders is a generated '?,?,?'; values are bound
            (pattern, *item_keys),
        ).fetchall()
        for row in rows:
            key = str(row["item_key"])
            found[key] = found.get(key, 0.0) + share
    return found


def _pattern(conn: sqlite3.Connection, word: str) -> str:
    """``"word"``, or ``"word"*`` when the word is in no item as written.

    The check is corpus-wide rather than per candidate on purpose. Deciding
    per item would let one term match exactly in one document and as a prefix
    in another, so the same word would mean two different things inside a
    single coverage figure.
    """
    exact = f'"{word}"'
    if len(word) < MIN_PREFIX_CHARS:
        # Two letters is the start of too many words to stand for any one of
        # them: "ai"* would match "aid", "aim", "air" across most of a corpus.
        return exact
    row = conn.execute(
        "SELECT 1 FROM items_fts WHERE items_fts MATCH ? LIMIT 1", (exact,)
    ).fetchone()
    return exact if row is not None else f"{exact}*"


class Fts5Backend:
    """BM25 over the ``items_fts`` index built by migration 005."""

    name = "fts5"

    def search(
        self,
        conn: sqlite3.Connection,
        query: str,
        limit: int,
        *,
        dates: DateRange | None = None,
    ) -> list[Hit]:
        expression = match_expression(query)
        if not expression:
            return []
        window, bounds = dates.clause("i") if dates else ("", [])
        try:
            rows = conn.execute(
                f"""
                SELECT {columns("i")},
                       bm25(items_fts) AS score
                  FROM items_fts
                  JOIN items i ON i.rowid = items_fts.rowid
                 WHERE items_fts MATCH ?{window}
                 ORDER BY score
                 LIMIT ?
                """,  # noqa: S608 -- `columns()` builds from a module constant; values are bound
                (expression, *bounds, clamp(limit)),
            ).fetchall()
        except sqlite3.OperationalError as exc:
            if "no such table" in str(exc):
                raise ConfigError(
                    "The full-text index is missing. Run `cos db migrate`."
                ) from exc
            raise
        # BM25 is a negative magnitude where more negative is a better match,
        # hence ORDER BY score ascending. Negated here so that larger is better
        # across every backend, which is what the eval and the fusion assume.
        return [row_to_hit(row, -float(row["score"]), self.name) for row in rows]
