# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Naming the reporting chain instead of counting it.

The distance maps the pipeline already kept answer "how far", which is what
ranking needs. They cannot answer "who", and they are actively ambiguous about
relation: distance 1 is manager *or* direct report, distance 2 is skip-manager
*or* peer. Anything phrased off the number alone mislabels half the people it
describes, which is the bug these tests exist to keep fixed.
"""

from __future__ import annotations

import pytest

from chief_of_staff.storage.db import connect
from chief_of_staff.storage.migrate import migrate
from chief_of_staff.storage.org_chain_repo import OrgChainRepo

# Invented people, shaped like a real chain: one manager at 1, peers and a
# skip-manager sharing distance 2. The shape is what the tests are about --
# real colleagues would put someone's reporting line in version control for
# no test-value at all.
CHAIN = [
    ("you@example.com", "User, Self", 0, "self"),
    ("manager@example.com", "User, Manager", 1, "manager"),
    ("peer@example.com", "User, Peer", 2, "peer"),
    ("skip.manager@example.com", "User, Skip", 2, "skip_manager"),
]


@pytest.fixture
def repo(tmp_path):
    conn = connect(tmp_path / "cos.db")
    migrate(conn)
    return OrgChainRepo(conn)


class TestReplace:
    def test_an_empty_chain_is_a_failed_resolve_not_an_empty_one(self, repo):
        """Graph being briefly unreachable must not wipe the cache -- that
        would silently downgrade every ranking until the next good run."""
        repo.replace(CHAIN)
        assert repo.replace([]) == 0
        assert len(repo.all()) == len(CHAIN)

    def test_replacing_drops_people_who_left(self, repo):
        repo.replace(CHAIN)
        repo.replace([("manager@example.com", "User, Manager", 1, "manager")])
        assert set(repo.all()) == {"manager@example.com"}

    def test_addresses_are_matched_case_insensitively(self, repo):
        repo.replace([("Manager@EXAMPLE.com", "User, Manager", 1, "manager")])
        assert repo.closest_of(["manager@example.com"]) is not None


class TestClosestOf:
    def test_nobody_in_the_chain_is_none(self, repo):
        repo.replace(CHAIN)
        assert repo.closest_of(["stranger@example.com"]) is None

    def test_an_empty_list_is_none(self, repo):
        repo.replace(CHAIN)
        assert repo.closest_of([]) is None

    def test_a_display_name_resolves(self, repo):
        """Teams carries a display name and an AAD id, never an address -- so
        matching on address alone would lose the source the chain signal is
        most useful for."""
        repo.replace(CHAIN)
        assert repo.closest_of(["User, Peer"]).relation == "peer"

    def test_the_nearest_person_wins(self, repo):
        repo.replace(CHAIN)
        found = repo.closest_of(["User, Peer", "User, Manager"])
        assert found.display_name == "User, Manager"

    def test_the_user_themself_is_skipped(self, repo):
        """Distance 0 is the user. "From you" is not a reason a task matters,
        and it would otherwise outrank every real colleague."""
        repo.replace(CHAIN)
        found = repo.closest_of(["User, Self", "User, Manager"])
        assert found.relation == "manager"


class TestPhrase:
    def test_a_peer_is_not_described_as_a_skip_level(self, repo):
        """Both are distance 2. Describing either by the number alone is wrong
        half the time; `relation` is the field that actually knows."""
        repo.replace(CHAIN)
        chain = repo.all()
        assert chain["peer@example.com"].phrase == "User, Peer, on your team"
        assert chain["skip.manager@example.com"].phrase == "User, Skip, your skip-level"

    def test_a_manager_is_named(self, repo):
        repo.replace(CHAIN)
        assert repo.all()["manager@example.com"].phrase == "User, Manager, your manager"

    def test_an_unknown_relation_degrades_to_the_bare_name(self, repo):
        repo.replace([("x@example.com", "Someone, New", 3, "dotted_line")])
        assert repo.all()["x@example.com"].phrase == "Someone, New"
