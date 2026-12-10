# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The user's reporting chain, for the PRD's "items from the user's reporting
chain ranked higher".

Buildable on the pre-authorized scopes, which was not obvious: the token lacks
``User.Read.All``, and Microsoft's docs say ``/me/manager`` requires it. It
does not, in this tenant -- ``User.ReadBasic.All`` suffices. Verified live:

    /me/manager                      -> resolves
    /users/{managerId}/manager       -> resolves (skip-level)
    /users/{managerId}/directReports -> peers
    /me/directReports                -> reports

So the real chain is available and no "inferred from reply patterns" fallback
is needed. Distances: 0 self, 1 manager and direct reports, 2 skip-manager and
peers.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ..errors import CosError
from ..events import emit
from ..integrations.graph.client import GraphClient

SELECT = "id,displayName,mail,userPrincipalName,jobTitle"


@dataclass(frozen=True, slots=True)
class Person:
    address: str
    display_name: str
    distance: int
    relation: str  # self | manager | direct | skip_manager | peer
    # The AAD object id. Carried because Teams identifies people by it and
    # never by address -- without this, "my manager messaged me" is
    # unresolvable there, which is the signal Teams is most useful for.
    aad_id: str = ""


def _address(entry: dict[str, Any]) -> str:
    return str(entry.get("mail") or entry.get("userPrincipalName") or "").lower()


def build_chain(client: GraphClient, *, include_peers: bool = True) -> list[Person]:
    """Resolve the chain around the signed-in user.

    Degrades rather than fails: each hop is independent, so a tenant that blocks
    one still yields the others. An empty result means ranking loses a signal,
    not that the briefing fails.
    """
    people: dict[str, Person] = {}

    def add(entry: dict[str, Any], distance: int, relation: str) -> None:
        address = _address(entry)
        if not address or address in people:
            return
        people[address] = Person(
            address=address,
            display_name=str(entry.get("displayName") or ""),
            distance=distance,
            relation=relation,
            aad_id=str(entry.get("id") or ""),
        )

    try:
        add(client.me(), 0, "self")
    except CosError as exc:
        emit("org_chain.me.failed", error=str(exc))
        return []

    manager: dict[str, Any] | None = None
    try:
        manager = client.get("/me/manager", params={"$select": SELECT})
        add(manager, 1, "manager")
    except CosError as exc:
        emit("org_chain.manager.failed", error=str(exc))

    try:
        for report in client.paged(
            "/me/directReports", params={"$select": SELECT}, max_items=50
        ):
            add(report, 1, "direct")
    except CosError as exc:
        emit("org_chain.direct_reports.failed", error=str(exc))

    if manager and manager.get("id"):
        manager_id = manager["id"]
        try:
            add(
                client.get(f"/users/{manager_id}/manager", params={"$select": SELECT}),
                2,
                "skip_manager",
            )
        except CosError as exc:
            emit("org_chain.skip_manager.failed", error=str(exc))

        if include_peers:
            try:
                for peer in client.paged(
                    f"/users/{manager_id}/directReports",
                    params={"$select": SELECT},
                    max_items=50,
                ):
                    add(peer, 2, "peer")
            except CosError as exc:
                emit("org_chain.peers.failed", error=str(exc))

    emit("org_chain.built", people=len(people))
    return sorted(people.values(), key=lambda p: (p.distance, p.address))


def as_distance_map(people: list[Person]) -> dict[str, int]:
    """The shape ``FetchContext.chain`` wants."""
    return {person.address: person.distance for person in people}


def as_id_map(people: list[Person]) -> dict[str, int]:
    """AAD object id -> distance, for sources that have no email address.

    Exact rather than matching on display name: "Reed, Dana" and "Dana Reed"
    are the same person and different strings, and a ranking signal that works
    for some names is worse than one that is honestly absent.
    """
    return {person.aad_id: person.distance for person in people if person.aad_id}
