# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Reference extraction and clustering.

Two failure modes drive these tests, and they are not symmetric.

**Over-matching fuses unrelated items.** ``TestFalsePositives`` is the larger
half of the ref tests on purpose: ``[A-Z]+-\\d+`` matches every standard,
cipher and CVE ever written, and a single bad match produces one task citing
evidence from two unrelated conversations.

**An unstable cluster key re-keys its tasks.** ``TestKeyStability`` covers the
consequence: a task whose key moved is a new task, so the checkbox the user
ticked yesterday comes back unticked. Growth, reordering and merging must all
leave an established key alone.
"""

from __future__ import annotations

import pytest

from chief_of_staff.connectors.base import Item
from chief_of_staff.dedupe.identity import (
    UnionFind,
    cluster_items,
    item_refs,
    resolve,
)
from chief_of_staff.dedupe.refs import github_refs, jira_refs


def item(source: str, ext: str, *, title="", body="", thread=None, url="") -> Item:
    return Item(
        source=source,
        kind="thing",
        external_id=ext,
        title=title or ext,
        body=body,
        thread_key=thread,
        url=url,
    )


class TestJiraRefs:
    def test_finds_a_key(self):
        assert jira_refs("please look at ORCH-12054 today") == {"jira:ORCH-12054"}

    def test_is_case_normalised(self):
        assert jira_refs("orch-12054 and ORCH-12054") == {"jira:ORCH-12054"}

    def test_finds_several(self):
        assert jira_refs("ORCH-1 blocks DT-779") == {"jira:ORCH-1", "jira:DT-779"}

    def test_browse_url_is_proof_regardless_of_shape(self):
        """A /browse/ link needs no heuristic -- it is a Jira issue by
        construction, even if the key would fail the shape test."""
        assert "jira:FP-1" in jira_refs("https://jira.example.com/browse/FP-1")

    def test_known_projects_are_exact(self):
        text = "ORCH-1 and NOTREAL-2"
        assert jira_refs(text, frozenset({"ORCH"})) == {"jira:ORCH-1"}

    def test_known_projects_override_the_denylist(self):
        """If the tenant really has a project called ISO, it is a project."""
        assert jira_refs("ISO-8601", frozenset({"ISO"})) == {"jira:ISO-8601"}


class TestFalsePositives:
    """The expensive mistake. Each of these would fuse unrelated items."""

    @pytest.mark.parametrize(
        "text",
        [
            "encoded as UTF-8",
            "the ISO-8601 format",
            "see RFC-2119 for MUST",
            "CVE-2024-1234 was patched",
            "during COVID-19",
            "SHA-256 digest",
            "AES-256 encryption",
            "PCIE-5 lanes",
            "AVX-512 instructions",
            "DDR-5 memory",
            "an MI-300 part",
            "GPT-4 output",
            "Q-4 quantisation",
        ],
    )
    def test_common_non_issues_are_rejected(self, text):
        assert jira_refs(text) == set()

    # The real string, from the first live sync. Every Outlook meeting invite
    # carries this line, so left unhandled it would eventually have fused every
    # invite in the mailbox into a single cluster. It fused three on day one.
    INVITE = (
        "When: Wednesday, September 23, 2026 10:15 AM-11:15 AM "
        "(UTC-08:00) Pacific Time (US & Canada)"
    )

    def test_meeting_invite_time_range_is_not_a_jira_key(self):
        assert jira_refs(self.INVITE) == set()

    def test_the_timezone_offset_is_not_a_jira_key(self):
        assert "jira:UTC-08" not in jira_refs(self.INVITE)

    @pytest.mark.parametrize(
        "text",
        [
            "10:15 AM-11:15 AM",
            "9:00 AM-10:30 AM",
            "call at 14:00 PM-15:00",
        ],
    )
    def test_clock_times_are_rejected(self, text):
        assert jira_refs(text) == set()

    def test_a_clock_time_guard_beats_even_a_known_project(self):
        """A tenant that really has a project called AM still does not have an
        issue in every meeting invite."""
        assert jira_refs("10:15 AM-11:15 AM", frozenset({"AM"})) == set()

    def test_a_real_key_after_a_time_still_matches(self):
        """The guard must not swallow the next reference on the line."""
        assert jira_refs("at 10:15 discuss ORCH-1") == {"jira:ORCH-1"}

    def test_single_letter_prefix_is_rejected(self):
        assert jira_refs("K-9 unit") == set()

    def test_leading_zero_is_a_part_number_not_an_issue(self):
        assert jira_refs("model AB-007") == set()

    def test_absurd_issue_number_is_rejected(self):
        assert jira_refs("PHONE-12345678") == set()

    def test_lowercase_prose_is_not_a_key(self):
        assert jira_refs("follow-up 3 on that") == set()


class TestGitHubRefs:
    def test_qualified_reference(self):
        assert github_refs("see ggml-org/llama.cpp#1234") == {
            "github:ggml-org/llama.cpp#1234"
        }

    def test_issue_url(self):
        assert github_refs("https://github.com/o/r/issues/7") == {"github:o/r#7"}

    def test_pull_url(self):
        assert github_refs("https://github.com/o/r/pull/7") == {"github:o/r#7"}

    def test_url_and_shorthand_agree(self):
        """Both forms must canonicalise identically or they never cluster."""
        assert github_refs("o/r#7 https://github.com/o/r/issues/7") == {"github:o/r#7"}

    def test_bare_number_is_ignored(self):
        """`#123` without a repo is meaningless, and guessing the repo from
        context is exactly the over-match this module avoids."""
        assert github_refs("fixed in #123") == set()


class TestItemRefs:
    def test_a_jira_item_is_its_own_reference(self):
        """What lets an email quoting ORCH-1 join the issue itself."""
        assert "jira:ORCH-1" in item_refs(item("jira", "ORCH-1"))

    def test_a_github_item_is_its_own_reference(self):
        assert "github:o/r#7" in item_refs(item("github", "o/r#7"))

    def test_refs_are_read_from_title_and_body(self):
        refs = item_refs(item("outlook_mail", "m1", title="Re: ORCH-1", body="and DT-2"))
        assert refs == {"jira:ORCH-1", "jira:DT-2"}

    def test_refs_are_read_from_the_url(self):
        found = item_refs(item("outlook_mail", "m1", url="https://github.com/o/r/pull/9"))
        assert "github:o/r#9" in found


class TestUnionFind:
    def test_transitive(self):
        uf = UnionFind()
        uf.union("a", "b")
        uf.union("b", "c")
        assert uf.find("a") == uf.find("c")

    def test_disjoint_stays_disjoint(self):
        uf = UnionFind()
        uf.union("a", "b")
        uf.add("z")
        assert uf.find("a") != uf.find("z")

    def test_deep_chain_does_not_recurse(self):
        """A long mail thread must not risk a recursion limit at 7am."""
        uf = UnionFind()
        for i in range(5000):
            uf.union(str(i), str(i + 1))
        assert uf.find("0") == uf.find("5000")


class TestClustering:
    def test_a_lone_item_is_its_own_cluster(self):
        result = cluster_items([item("outlook_mail", "m1")])
        assert result.key_for("outlook_mail:thing:m1") == "outlook_mail:thing:m1"

    def test_a_shared_jira_key_clusters_across_sources(self):
        """The whole point: an email about an issue joins the issue."""
        items = [
            item("jira", "ORCH-1"),
            item("outlook_mail", "m1", title="Re: ORCH-1"),
            item("teams", "t1", body="any update on ORCH-1?"),
        ]
        result = cluster_items(items, known_projects=frozenset({"ORCH"}))
        keys = {result.key_for(i.item_key) for i in items}
        assert keys == {"jira:ORCH-1"}

    def test_a_thread_clusters_within_a_source(self):
        items = [
            item("outlook_mail", "m1", thread="conv-1"),
            item("outlook_mail", "m2", thread="conv-1"),
        ]
        result = cluster_items(items)
        assert len({result.key_for(i.item_key) for i in items}) == 1

    def test_the_same_thread_id_in_two_sources_does_not_merge(self):
        """Opaque ids are namespaced: two sources can reuse a string and mean
        entirely different things."""
        items = [
            item("outlook_mail", "m1", thread="X"),
            item("teams", "t1", thread="X"),
        ]
        result = cluster_items(items)
        assert len({result.key_for(i.item_key) for i in items}) == 2

    def test_unrelated_items_do_not_cluster(self):
        items = [item("outlook_mail", "m1", title="lunch"), item("teams", "t1", title="hi")]
        result = cluster_items(items)
        assert len(result.clusters) == 2

    def test_a_reference_beats_a_thread_for_naming(self):
        """A ref names the subject; a thread id names a conversation about it."""
        items = [item("outlook_mail", "m1", title="ORCH-1", thread="conv-1")]
        result = cluster_items(items, known_projects=frozenset({"ORCH"}))
        assert result.key_for("outlook_mail:thing:m1") == "jira:ORCH-1"

    def test_result_is_deterministic(self):
        items = [
            item("jira", "ORCH-1"),
            item("outlook_mail", "m1", title="ORCH-1"),
            item("teams", "t1", title="ORCH-1"),
        ]
        projects = frozenset({"ORCH"})
        first = cluster_items(items, known_projects=projects)
        second = cluster_items(list(reversed(items)), known_projects=projects)
        assert first.by_item == second.by_item


class TestKeyStability:
    """A key that moves re-keys its tasks, and a re-keyed task is a new task."""

    def test_growth_does_not_move_the_key(self):
        """Tomorrow's older email must not rename yesterday's cluster."""
        day_one = [item("outlook_mail", "m5", thread="conv")]
        first = cluster_items(day_one)
        key = first.key_for("outlook_mail:thing:m5")

        day_two = [*day_one, item("outlook_mail", "m1", thread="conv")]
        second = cluster_items(day_two, existing=first.by_item)
        assert second.key_for("outlook_mail:thing:m5") == key
        assert second.key_for("outlook_mail:thing:m1") == key

    def test_an_established_key_survives_a_better_candidate(self):
        """A mail cluster that later gains a Jira reference keeps its key --
        the ref would have been preferred on a fresh install, so it is
        recorded as an alias instead of applied."""
        first = cluster_items([item("outlook_mail", "m1", thread="conv")])
        key = first.key_for("outlook_mail:thing:m1")
        assert key.startswith("thread:")

        grown = [item("outlook_mail", "m1", thread="conv", title="now about ORCH-1")]
        second = cluster_items(
            grown, known_projects=frozenset({"ORCH"}), existing=first.by_item
        )
        assert second.key_for("outlook_mail:thing:m1") == key
        assert second.aliases.get("jira:ORCH-1") == key

    def test_merging_two_clusters_records_an_alias(self):
        a = cluster_items([item("jira", "ORCH-1")])
        b = cluster_items([item("github", "o/r#7")])
        existing = {**a.by_item, **b.by_item}

        bridge = item("outlook_mail", "m1", title="ORCH-1 fixed by o/r#7")
        merged = cluster_items(
            [item("jira", "ORCH-1"), item("github", "o/r#7"), bridge],
            known_projects=frozenset({"ORCH"}),
            existing=existing,
        )
        keys = {merged.key_for(k) for k in merged.by_item}
        assert len(keys) == 1, "the bridge should have merged both"
        survivor = keys.pop()
        loser = "github:o/r#7" if survivor == "jira:ORCH-1" else "jira:ORCH-1"
        assert merged.aliases[loser] == survivor

    def test_merge_picks_the_same_survivor_every_time(self):
        """Non-deterministic survivor choice would move keys on alternate runs."""
        existing = {
            "jira:thing:ORCH-1": "jira:ORCH-1",
            "github:thing:o/r#7": "github:o/r#7",
        }
        items = [
            item("jira", "ORCH-1"),
            item("github", "o/r#7"),
            item("outlook_mail", "m1", title="ORCH-1 and o/r#7"),
        ]
        runs = [
            cluster_items(items, known_projects=frozenset({"ORCH"}), existing=existing)
            for _ in range(5)
        ]
        assert len({tuple(sorted(r.by_item.items())) for r in runs}) == 1


class TestResolve:
    def test_follows_a_chain(self):
        assert resolve("a", {"a": "b", "b": "c"}) == "c"

    def test_terminal_key_is_returned(self):
        assert resolve("c", {"a": "b"}) == "c"

    def test_a_cycle_terminates(self):
        """A bad merge must not hang the 7am run."""
        assert resolve("a", {"a": "b", "b": "a"}) in {"a", "b"}
