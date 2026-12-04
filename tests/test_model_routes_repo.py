# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""What served each tag, and the one case that matters.

The interesting property is not that a row round-trips -- it is that
``default_used`` survives, because a tag that fell through to the policy
default is the failure this record exists for. A silent fall-through returns a
fluent answer from the wrong model, so "which model ran" has to be storable
even when the answer is the embarrassing one.
"""

from __future__ import annotations

import pytest

from chief_of_staff.storage.db import connect
from chief_of_staff.storage.migrate import migrate
from chief_of_staff.storage.model_routes_repo import ModelRoutesRepo


@pytest.fixture
def repo(tmp_path):
    conn = connect(tmp_path / "cos.db")
    migrate(conn)
    return ModelRoutesRepo(conn)


class TestRecord:
    def test_nothing_recorded_yet_is_an_empty_map(self, repo):
        assert repo.latest() == {}

    def test_a_recorded_route_reads_back(self, repo):
        repo.record("rank", "amdoai.gpt-6-sol", matched_rule="tag-rank")
        use = repo.latest()["rank"]
        assert use.route_to == "amdoai.gpt-6-sol"
        assert use.matched_rule == "tag-rank"
        assert use.default_used is False
        assert use.routed_correctly is True

    def test_a_fall_through_is_stored_as_one(self, repo):
        """The whole point. `default_used` must not be lost on the way in."""
        repo.record("rank", "Qwen3-8B-GGUF", matched_rule="default", default_used=True)
        use = repo.latest()["rank"]
        assert use.default_used is True
        assert use.routed_correctly is False

    def test_a_missing_rule_is_not_treated_as_routed(self, repo):
        """No rule means we do not know where it ran, which is not success."""
        repo.record("chat", "some-model")
        assert repo.latest()["chat"].routed_correctly is False

    def test_recording_the_same_tag_replaces_rather_than_appends(self, repo):
        """This is 'last used', not a log -- the table stays bounded by Tag."""
        repo.record("rank", "Qwen3-8B-GGUF", matched_rule="default", default_used=True)
        repo.record("rank", "amdoai.gpt-6-sol", matched_rule="tag-rank")
        latest = repo.latest()
        assert len(latest) == 1
        assert latest["rank"].route_to == "amdoai.gpt-6-sol"
        assert latest["rank"].default_used is False

    def test_tags_do_not_overwrite_each_other(self, repo):
        repo.record("rank", "amdoai.gpt-6-sol", matched_rule="tag-rank")
        repo.record("extract", "Qwen3-8B-GGUF", matched_rule="tag-extract")
        assert set(repo.latest()) == {"rank", "extract"}

    def test_a_timestamp_is_stamped_without_being_asked(self, repo):
        repo.record("rank", "amdoai.gpt-6-sol", matched_rule="tag-rank")
        assert repo.latest()["rank"].at.endswith("Z")
