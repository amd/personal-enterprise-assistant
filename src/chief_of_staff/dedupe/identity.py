# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Clustering: which items are about the same thing.

Three levels of identity, and the distinction between them is what makes
resync correct:

* ``item_key`` -- one fetched thing. Source-assigned, permanent.
* ``cluster_key`` -- the things that are about one subject.
* ``task_key`` -- cluster plus intent. Built in the task store, not here.

**A cluster key must never change for a given subject.** Every task points at
one, so re-keying a cluster re-keys its tasks, and a re-keyed task is a new
task: the checkbox the user ticked yesterday comes back unticked. That single
requirement drives the whole design.

The obvious implementation -- union-find over all items, then name the cluster
after its smallest member -- fails exactly there. Tomorrow an older email
arrives in the same thread, becomes the new smallest member, and every key
moves. So the key is chosen from the most *durable* identifier present rather
than from set membership:

1. A cross-source reference (``jira:ORCH-12054``). Names the subject itself
   and is stable forever, in any source that mentions it.
2. A thread key (a mail conversation id, a recurring series id). Stable within
   its source for the life of the thread.
3. The item's own key. A singleton is its own subject.

Union-find still runs, because it is what discovers that two items *share* a
reference. It just does not get to name the result.

When two already-named clusters turn out to be one -- an email that quotes both
a Jira key and a GitHub PR -- neither key is rewritten. The loser is recorded
in ``cluster_alias`` pointing at the winner, so old task keys keep resolving.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field

from ..connectors.base import Item
from .refs import extract


class UnionFind:
    """Standard disjoint-set, with path compression and union by size."""

    def __init__(self) -> None:
        self._parent: dict[str, str] = {}
        self._size: dict[str, int] = {}

    def add(self, key: str) -> None:
        if key not in self._parent:
            self._parent[key] = key
            self._size[key] = 1

    def find(self, key: str) -> str:
        self.add(key)
        root = key
        while self._parent[root] != root:
            root = self._parent[root]
        # Path compression, iterative: a deep chain from a long thread should
        # not risk a recursion limit during the 7am run.
        while self._parent[key] != root:
            self._parent[key], key = root, self._parent[key]
        return root

    def union(self, a: str, b: str) -> None:
        root_a, root_b = self.find(a), self.find(b)
        if root_a == root_b:
            return
        if self._size[root_a] < self._size[root_b]:
            root_a, root_b = root_b, root_a
        self._parent[root_b] = root_a
        self._size[root_a] += self._size[root_b]

    def groups(self) -> dict[str, list[str]]:
        out: dict[str, list[str]] = {}
        for key in self._parent:
            out.setdefault(self.find(key), []).append(key)
        return out


@dataclass(frozen=True, slots=True)
class Cluster:
    cluster_key: str
    item_keys: tuple[str, ...]
    refs: frozenset[str] = frozenset()
    # Keys this cluster absorbed. Recorded as aliases rather than rewritten.
    absorbed: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ClusterResult:
    clusters: tuple[Cluster, ...] = ()
    by_item: dict[str, str] = field(default_factory=dict)
    aliases: dict[str, str] = field(default_factory=dict)

    def key_for(self, item_key: str) -> str:
        return self.by_item[item_key]


def item_refs(item: Item, known_projects: frozenset[str] | None = None) -> set[str]:
    """Cross-source references an item carries.

    A Jira item *is* its own key, which is what lets an email quoting
    ``ORCH-12054`` land in the same cluster as the issue itself.
    """
    refs = extract(f"{item.title}\n{item.body}", known_projects)
    external_id = item.raw.get("cos_external_id", item.external_id)
    if item.source == "jira" and external_id:
        refs.add(f"jira:{external_id.upper()}")
    if item.source == "github" and item.external_id:
        refs.add(f"github:{external_id.lower()}")
    # A local document's URL is its path, and a path is full of things that
    # look like keys without being them -- a folder named "ISO-9001", a
    # customer directory that happens to match a project prefix. The *text* of
    # a document is still mined above, which is where a genuine reference to a
    # ticket actually lives.
    if item.url and item.source != "files":
        refs |= extract(item.url, known_projects)
    if namespace := item.raw.get("cos_namespace"):
        return {f"{namespace}{ref}" for ref in refs}
    return refs


def _thread_token(item: Item) -> str | None:
    if not item.thread_key:
        return None
    # Namespaced by source: two sources can use the same opaque id and mean
    # entirely different things.
    return f"thread:{item.source}:{item.thread_key}"


def _preferred_key(
    members: Sequence[Item], refs_by_item: dict[str, set[str]]
) -> tuple[str, frozenset[str]]:
    """The most durable identifier available, and the cluster's whole ref set.

    Deterministic given the same inputs: ``min`` over a sorted set, never
    iteration order.
    """
    all_refs: set[str] = set()
    for item in members:
        all_refs |= refs_by_item.get(item.item_key, set())

    if all_refs:
        # Jira keys sort before github ones, and both are stable strings.
        # Choosing the minimum makes the result independent of which item
        # happened to be fetched first.
        return min(sorted(all_refs)), frozenset(all_refs)

    threads = sorted({t for item in members if (t := _thread_token(item))})
    if threads:
        return threads[0], frozenset()

    return min(item.item_key for item in members), frozenset()


def cluster_items(
    items: Iterable[Item],
    *,
    known_projects: frozenset[str] | None = None,
    existing: dict[str, str] | None = None,
) -> ClusterResult:
    """Group items by subject and assign each a stable cluster key.

    ``existing`` maps item_key -> the cluster key that item already has, from
    previous runs. It is what keeps a key stable when a cluster grows: if any
    member is already clustered, that key wins over a freshly computed one, and
    the computed key becomes an alias.
    """
    materialised = list(items)
    existing = existing or {}

    refs_by_item = {
        item.item_key: item_refs(item, known_projects) for item in materialised
    }

    union = UnionFind()
    for item in materialised:
        union.add(item.item_key)
        # A shared ref or thread joins two items. The token itself is a node,
        # which is what makes "both mention ORCH-1" a single union rather
        # than a pairwise comparison over every item.
        for token in refs_by_item[item.item_key]:
            union.union(item.item_key, f"ref:{token}")
        if thread := _thread_token(item):
            union.union(item.item_key, thread)

    by_key = {item.item_key: item for item in materialised}
    clusters: list[Cluster] = []
    by_item: dict[str, str] = {}
    aliases: dict[str, str] = {}

    for group in union.groups().values():
        members = [by_key[k] for k in sorted(group) if k in by_key]
        if not members:
            continue  # a token with no items, e.g. a ref nothing else matched

        computed, refs = _preferred_key(members, refs_by_item)

        # An established key always wins. Sorted so that a cluster which merges
        # two previously separate ones picks the same survivor every run.
        prior = sorted({existing[m.item_key] for m in members if m.item_key in existing})
        winner = prior[0] if prior else computed

        absorbed = [key for key in prior[1:] if key != winner]
        if prior and computed != winner and computed not in prior:
            # The computed key is what a fresh install would have produced;
            # record it so both resolve to the same cluster.
            absorbed.append(computed)

        for key in absorbed:
            aliases[key] = winner
        for member in members:
            by_item[member.item_key] = winner

        clusters.append(
            Cluster(
                cluster_key=winner,
                item_keys=tuple(m.item_key for m in members),
                refs=refs,
                absorbed=tuple(absorbed),
            )
        )

    clusters.sort(key=lambda c: c.cluster_key)
    return ClusterResult(clusters=tuple(clusters), by_item=by_item, aliases=aliases)


def resolve(key: str, aliases: dict[str, str], *, limit: int = 10) -> str:
    """Follow an alias chain to the surviving cluster key.

    Bounded: a cycle introduced by a bad merge must not hang the 7am run.
    """
    seen = {key}
    for _ in range(limit):
        nxt = aliases.get(key)
        if nxt is None or nxt in seen:
            return key
        key = nxt
        seen.add(key)
    return key
