# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The user's reporting chain, kept so it can be named rather than just counted.

``signals.org_chain.build_chain`` already resolves the real chain from Graph on
every run, but the pipeline immediately reduced it to ``address -> distance``
and threw the people away. That is enough to *rank* -- a request from your
manager outranks the same request from two steps out -- and not enough to
*explain*, which left the UI saying "from your manager" where it could have
said "from Dana Reed".

Worse, distance alone is ambiguous in a way that reads as a bug. Distance 1 is
"manager **or** direct report" and distance 2 is "skip-manager **or** peer", so
anything phrased off the number alone mislabels half the people it describes.
``relation`` is the field that actually answers "who is this to me", and it was
being discarded.

The table is a cache of a live Graph answer, not a record of anything the user
owns: ``replace`` overwrites wholesale, because a chain that keeps a person
after a reorg is worse than one that is briefly empty.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from ..time_utils import isoformat, utc_now
from .db import guard, transaction

# How to describe each relation to the user, in the second person. `self` is
# absent on purpose: "from you" is not a reason a task matters, and the ranker
# already weights distance 0 at zero.
RELATION_PHRASES = {
    "manager": "your manager",
    "direct": "reports to you",
    "skip_manager": "your skip-level",
    "peer": "on your team",
}


@dataclass(frozen=True, slots=True)
class ChainMember:
    person: str
    display_name: str
    distance: int
    relation: str

    @property
    def phrase(self) -> str:
        """"Dana Reed, your manager" -- or just the name if the relation
        is one we have no wording for."""
        described = RELATION_PHRASES.get(self.relation, "")
        name = self.display_name or self.person
        return f"{name}, {described}" if described else name


class OrgChainRepo:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn

    def replace(self, people: Iterable[tuple[str, str, int, str]], *, namespace: str = "") -> int:
        """Swap the chain for one account binding, or the legacy chain.

        Wholesale rather than upserted: somebody who left the team must
        disappear, and an upsert would keep them forever. An empty ``people``
        is treated as "the resolve failed" and left alone -- clearing the chain
        because Graph was briefly unreachable would silently downgrade every
        subsequent ranking.
        """
        rows = list(people)
        if not rows:
            return 0
        stamp = isoformat(utc_now())
        # `transaction` as well as `guard`: the two are different protections
        # and this needs both. `guard` serialises *this process's* threads on
        # one connection; it does nothing about durability, so a crash between
        # the DELETE and the INSERT would leave no chain at all. That used to
        # be covered by the pass-wide transaction the sync held, which is
        # gone -- see `briefing.persist` for why.
        with guard(self._conn), transaction(self._conn):
            self._conn.execute("DELETE FROM org_chain WHERE namespace=?", (namespace,))
            self._conn.executemany(
                """
                INSERT INTO org_chain (namespace, person, display_name, distance, relation,
                                       refreshed_at) VALUES (?, ?, ?, ?, ?, ?)
                """,
                [(namespace, *row, stamp) for row in rows],
            )
        return len(rows)

    def all(self, namespace: str = "") -> dict[str, ChainMember]:
        """Everyone in the chain, keyed by lowercased address."""
        with guard(self._conn):
            rows = self._conn.execute(
                "SELECT person, display_name, distance, relation FROM org_chain WHERE namespace=?",
                (namespace,),
            ).fetchall()
        return {
            str(row["person"]).lower(): ChainMember(
                person=str(row["person"]),
                display_name=str(row["display_name"] or ""),
                distance=int(row["distance"]),
                relation=str(row["relation"]),
            )
            for row in rows
        }

    def closest_of(self, people: Sequence[str]) -> ChainMember | None:
        return self.closest_scoped(("", person) for person in people)

    def closest_scoped(self, authors: Iterable[tuple[str, str]]) -> ChainMember | None:
        """The nearest author in the reporting chain for their evidence's namespace.

        Matches on either because the sources disagree about what a person is:
        mail carries an address, Teams carries a display name and an AAD id and
        never an address at all. Ties go to whoever the caller listed first,
        which is the order evidence already arrives in -- most recent first.

        ``self`` is skipped: the user appearing in their own evidence is not a
        fact worth reporting back to them.
        """
        directories: dict[str, dict[str, ChainMember]] = {}
        best: ChainMember | None = None
        for namespace, candidate in authors:
            key = (candidate or "").strip().lower()
            if not key:
                continue
            if namespace not in directories:
                by_address = self.all(namespace)
                by_name = {m.display_name.lower(): m for m in by_address.values() if m.display_name}
                directories[namespace] = by_name | by_address
            member = directories[namespace].get(key)
            if member is None or member.relation == "self":
                continue
            if best is None or member.distance < best.distance:
                best = member
        return best
