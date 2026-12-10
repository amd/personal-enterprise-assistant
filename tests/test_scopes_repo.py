# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""User-chosen scopes.

Four sources do nothing without these, so the properties that matter are
idempotent re-add (the UI edits by re-adding) and disable-without-losing-config
(a paused repo must keep its weight and prompt, or pausing costs the user their
tuning).
"""

from __future__ import annotations

import pytest

from chief_of_staff.storage.db import connect
from chief_of_staff.storage.migrate import migrate
from chief_of_staff.storage.scopes_repo import Scope, ScopesRepo


@pytest.fixture
def repo(tmp_path):
    conn = connect(tmp_path / "cos.db")
    migrate(conn)
    return ScopesRepo(conn)


def test_add_and_list(repo):
    repo.add(Scope(source="github", kind="repo", value="a/b", label="B"))
    scopes = repo.list("github")
    assert len(scopes) == 1
    assert scopes[0].value == "a/b"
    assert scopes[0].label == "B"
    assert scopes[0].enabled


def test_scope_id_is_deterministic():
    scope = Scope(source="github", kind="repo", value="a/b")
    assert scope.id == "github:repo:a/b"


def test_re_adding_updates_rather_than_duplicating(repo):
    """The UI edits a scope by adding it again."""
    repo.add(Scope(source="github", kind="repo", value="a/b", weight=1.0))
    repo.add(Scope(source="github", kind="repo", value="a/b", weight=3.0, label="renamed"))
    scopes = repo.list("github")
    assert len(scopes) == 1
    assert scopes[0].weight == 3.0
    assert scopes[0].label == "renamed"


def test_same_value_under_different_kinds_coexists(repo):
    repo.add(Scope(source="github", kind="repo", value="octo"))
    repo.add(Scope(source="github", kind="login", value="octo"))
    assert len(repo.list("github")) == 2


def test_remove(repo):
    repo.add(Scope(source="github", kind="repo", value="a/b"))
    assert repo.remove("github", "repo", "a/b")
    assert repo.list("github") == []


def test_remove_reports_when_nothing_matched(repo):
    assert not repo.remove("github", "repo", "never/added")


def test_disable_keeps_the_configuration(repo):
    """Pausing a scope must not cost the user their weight and prompt."""
    repo.add(Scope(source="github", kind="repo", value="a/b", weight=4.0, prompt="care about perf"))
    assert repo.set_enabled("github", "repo", "a/b", False)

    stored = repo.list("github")[0]
    assert not stored.enabled
    assert stored.weight == 4.0
    assert stored.prompt == "care about perf"


def test_disabled_scopes_are_excluded_from_refs(repo):
    repo.add(Scope(source="github", kind="repo", value="on"))
    repo.add(Scope(source="github", kind="repo", value="off"))
    repo.set_enabled("github", "repo", "off", False)
    assert [r.value for r in repo.refs_for("github")] == ["on"]


def test_refs_carry_kind_and_weight(repo):
    """Kinded because GitHub needs both repositories and a login, and a flat
    list of strings would force the connector to guess which is which."""
    repo.add(Scope(source="github", kind="repo", value="a/b", weight=2.0))
    repo.add(Scope(source="github", kind="login", value="octo"))

    refs = repo.refs_for("github")
    kinds = {ref.kind: ref for ref in refs}
    assert kinds["repo"].weight == 2.0
    assert kinds["login"].value == "octo"


def test_refs_are_scoped_to_one_source(repo):
    repo.add(Scope(source="github", kind="repo", value="a/b"))
    repo.add(Scope(source="hackernews", kind="topic", value="AMD"))
    assert [r.value for r in repo.refs_for("hackernews")] == ["AMD"]


def test_listing_everything_spans_sources(repo):
    repo.add(Scope(source="github", kind="repo", value="a/b"))
    repo.add(Scope(source="hackernews", kind="topic", value="AMD"))
    assert len(repo.list()) == 2


def test_enabled_only_filter(repo):
    repo.add(Scope(source="github", kind="repo", value="a/b"))
    repo.set_enabled("github", "repo", "a/b", False)
    assert repo.list("github", enabled_only=True) == []
    assert len(repo.list("github")) == 1
