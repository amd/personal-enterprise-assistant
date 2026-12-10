# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The GitHub connector and its client.

``TestQuotaClassification`` is the one that earns its keep. GitHub returns 403
for both "forbidden" and "quota spent", and the only discriminator is a header.
Getting it wrong sends the user to fix a permission that was never the problem
-- and on a corporate NAT the anonymous quota really is exhausted, so this path
is hit on day one rather than in theory.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import httpx
import pytest

from chief_of_staff.connectors.base import AuthState, FetchContext, Outcome, ScopeRef
from chief_of_staff.connectors.github import GitHubConnector
from chief_of_staff.connectors.registry import safe_fetch
from chief_of_staff.errors import AuthError, RateLimited, UpstreamError
from chief_of_staff.integrations.github.client import quota_spent, reset_seconds
from chief_of_staff.time_utils import Window

NOW = datetime(2026, 9, 24, 15, 0, tzinfo=UTC)
WINDOW = Window(NOW - timedelta(hours=24), NOW, 24, "default")
REPO = "ggml-org/llama.cpp"


def ctx(*scopes: ScopeRef, max_items: int = 50) -> FetchContext:
    return FetchContext(window=WINDOW, me="", scopes=scopes, max_items=max_items)


def repo_scope(value: str = REPO) -> ScopeRef:
    return ScopeRef(kind="repo", value=value)


def issue(**over) -> dict:
    payload = {
        "number": 1,
        "title": "Crash on load",
        "body": "It crashes.",
        "html_url": f"https://github.com/{REPO}/issues/1",
        "user": {"login": "someone"},
        "assignees": [],
        "labels": [{"name": "bug"}],
        "state": "open",
        "comments": 3,
        "created_at": "2026-09-24T10:00:00Z",
        "updated_at": "2026-09-24T12:00:00Z",
    }
    payload.update(over)
    return payload


def search_issue(**over) -> dict:
    """A ``/search/issues`` row -- same shape as ``issue()``, verified live
    against the real endpoint, plus ``repository_url`` in place of being told
    which repo by a loop variable."""
    payload = issue(**over)
    payload.setdefault("repository_url", f"https://api.github.com/repos/{REPO}")
    return payload


class FakeClient:
    """Routes by path: everything that is not ``/search/issues`` gets
    ``payloads`` back untouched, matching every test written before review
    requests existed. ``search_payloads`` defaults to empty, which is what
    makes every one of those tests still pass unmodified -- an empty review-
    request set changes nothing about the per-repo items.
    """

    def __init__(
        self, payloads=None, *, search_payloads=None, authenticated=False, raises=None,
        search_raises=None,
    ):
        self._payloads = payloads if payloads is not None else []
        self._search_payloads = search_payloads if search_payloads is not None else []
        self._authenticated = authenticated
        self._raises = raises
        self._search_raises = search_raises
        self.calls: list[tuple[str, dict]] = []

    def is_authenticated(self) -> bool:
        return self._authenticated

    def get(self, path, params=None):
        self.calls.append((path, params or {}))
        if path == "/search/issues":
            if self._search_raises:
                raise self._search_raises
            return {"items": self._search_payloads}
        if self._raises:
            raise self._raises
        return self._payloads


def connector(client) -> GitHubConnector:
    made = GitHubConnector.__new__(GitHubConnector)
    made._client = client  # type: ignore[assignment]
    return made


def response(status: int, *, remaining: str | None = None, reset: str | None = None):
    headers = {}
    if remaining is not None:
        headers["X-RateLimit-Remaining"] = remaining
    if reset is not None:
        headers["X-RateLimit-Reset"] = reset
    return httpx.Response(status, headers=headers, text="{}")


class TestQuotaClassification:
    def test_403_with_zero_remaining_is_quota(self):
        assert quota_spent(response(403, remaining="0"))

    def test_429_with_zero_remaining_is_quota(self):
        assert quota_spent(response(429, remaining="0"))

    def test_403_with_quota_left_is_a_real_forbidden(self):
        """Same status code, entirely different remedy."""
        assert not quota_spent(response(403, remaining="57"))

    def test_403_without_the_header_is_not_assumed_to_be_quota(self):
        assert not quota_spent(response(403))

    def test_404_is_never_quota(self):
        assert not quota_spent(response(404, remaining="0"))

    def test_reset_seconds_is_never_negative(self):
        assert reset_seconds(response(403, remaining="0", reset="1")) == 0.0

    def test_reset_seconds_handles_missing_header(self):
        assert reset_seconds(response(403, remaining="0")) is None

    def test_reset_seconds_handles_garbage(self):
        assert reset_seconds(response(403, remaining="0", reset="soon")) is None


class TestFetch:
    def test_no_repos_is_skipped_not_failed(self):
        """Nothing configured is a user state, not an error."""
        result = connector(FakeClient()).fetch(ctx())
        assert result.outcome is Outcome.SKIPPED
        assert result.items == []

    def test_window_start_is_passed_as_since(self):
        client = FakeClient([])
        connector(client).fetch(ctx(repo_scope()))
        assert client.calls[0][1]["since"] == "2026-09-23T15:00:00Z"

    def test_maps_an_issue(self):
        result = connector(FakeClient([issue()])).fetch(ctx(repo_scope()))
        item = result.items[0]
        assert item.kind == "issue"
        assert item.external_id == f"{REPO}#1"
        assert item.item_key == f"github:issue:{REPO}#1"
        assert item.scope == REPO
        assert item.raw["labels"] == ["bug"]

    def test_pull_requests_are_a_distinct_kind(self):
        """/issues returns both; the pull_request key is the discriminator."""
        payload = issue(pull_request={"url": "..."}, draft=True)
        item = connector(FakeClient([payload])).fetch(ctx(repo_scope())).items[0]
        assert item.kind == "pull_request"
        assert item.raw["is_pull_request"]
        assert item.raw["draft"]

    def test_one_bad_repo_does_not_lose_the_others(self):
        """Partial beats all-or-nothing: a typo in one repo should not silence
        every other repository the user watches."""

        class Selective(FakeClient):
            def get(self, path, params=None):
                if "broken" in path:
                    raise UpstreamError("github", 404, "Not Found")
                return [issue()]

        result = connector(Selective()).fetch(ctx(repo_scope("x/broken"), repo_scope()))
        assert result.outcome is Outcome.PARTIAL
        assert len(result.items) == 1
        assert "broken" in result.error

    def test_a_busy_repo_does_not_starve_a_quiet_one(self):
        """Found live: llama.cpp returned 50 issues in 24 hours and spent the
        whole shared budget, so the user's own repo was never queried -- while
        the stats reported two repositories and zero failures."""

        class PerRepo(FakeClient):
            def get(self, path, params=None):
                self.calls.append((path, params or {}))
                count = 50 if "llama.cpp" in path else 1
                return [issue(number=i) for i in range(count)]

        client = PerRepo()
        result = connector(client).fetch(
            ctx(repo_scope("ggml-org/llama.cpp"), repo_scope("me/quiet"), max_items=50)
        )
        assert len(client.calls) == 2, "the second repo must still be queried"
        assert {i.raw["repo"] for i in result.items} == {"ggml-org/llama.cpp", "me/quiet"}

    def test_budget_is_shared_equally(self):
        client = FakeClient([])
        connector(client).fetch(ctx(repo_scope("a/b"), repo_scope("c/d"), max_items=50))
        assert client.calls[0][1]["per_page"] == "25"

    def test_a_single_repo_gets_the_whole_budget(self):
        client = FakeClient([])
        connector(client).fetch(ctx(repo_scope(), max_items=40))
        assert client.calls[0][1]["per_page"] == "40"

    def test_every_repo_gets_at_least_one(self):
        """Never round down to zero, however many repositories are configured."""
        client = FakeClient([])
        scopes = [repo_scope(f"o/r{i}") for i in range(100)]
        connector(client).fetch(ctx(*scopes, max_items=10))
        assert client.calls[0][1]["per_page"] == "1"

    def test_truncation_is_reported_rather_than_hidden(self):
        """A bounded read that looks complete is how a briefing quietly stops
        being one."""
        client = FakeClient([issue(number=i) for i in range(50)])
        result = connector(client).fetch(ctx(repo_scope(), max_items=50))
        assert result.stats["repos_truncated"] == [REPO]

    def test_no_truncation_flag_when_everything_fit(self):
        result = connector(FakeClient([issue()])).fetch(ctx(repo_scope(), max_items=50))
        assert result.stats["repos_truncated"] == []

    def test_all_repos_failing_is_a_failure(self):
        result = connector(FakeClient(raises=UpstreamError("github", 500, "x"))).fetch(
            ctx(repo_scope())
        )
        assert result.outcome is Outcome.FAILED

    def test_quota_exhaustion_is_reported_not_raised(self):
        result = safe_fetch(
            connector(FakeClient(raises=RateLimited("github", retry_after=900))), ctx(repo_scope())
        )
        assert not result.contributed
        assert result.outcome is Outcome.FAILED


class TestReviewRequests:
    """``awaiting_me``'s docstring always said "assigned, review-requested, or
    directly asked", and only the assigned half was ever implemented -- asked
    directly, the agent had to infer a review request from Teams and mail
    because the store held nothing. These pin the second half.
    """

    def test_a_pr_outside_the_window_still_appears_via_the_search(self):
        """The whole reason this is a separate, unwindowed call: a review
        request is current state, not recent activity, and can predate the
        sync window entirely."""
        client = FakeClient([], search_payloads=[search_issue(number=99)])
        result = connector(client).fetch(ctx(repo_scope(), ScopeRef("login", "octo")))
        assert len(result.items) == 1
        assert result.items[0].external_id == f"{REPO}#99"
        assert result.items[0].signals.awaiting_me

    def test_a_pr_seen_by_both_calls_is_still_awaiting_me(self):
        """Same PR, recently updated (so the per-repo loop also returns it)
        and review-requested. Correctness must not depend on which of the two
        calls happens to produce it, or which order they combine in."""
        payload = issue(number=7)
        client = FakeClient([payload], search_payloads=[search_issue(number=7)])
        result = connector(client).fetch(ctx(repo_scope(), ScopeRef("login", "octo")))

        assert len(result.items) == 1, "the same PR from both calls must not duplicate"
        assert result.items[0].signals.awaiting_me

    def test_authoring_your_own_pr_still_wins_over_a_review_request(self):
        """Should not arise in practice -- GitHub does not let you request a
        review of your own PR -- but `i_authored` is the one fact this
        connector treats as never overridable, so it is asserted directly
        rather than trusted to upstream's rules."""
        client = FakeClient(
            [], search_payloads=[search_issue(user={"login": "octo"})]
        )
        result = connector(client).fetch(ctx(repo_scope(), ScopeRef("login", "octo")))
        assert result.items[0].signals.i_authored
        assert not result.items[0].signals.awaiting_me

    def test_configured_with_only_a_login_and_no_watched_repos(self):
        """A login alone is a real setup: review requests exist across all of
        GitHub, not just a configured repo list."""
        made = GitHubConnector.__new__(GitHubConnector)
        made._client = FakeClient([], search_payloads=[search_issue()])  # type: ignore[assignment]
        result = made.fetch(ctx(ScopeRef("login", "octo")))
        assert result.outcome is Outcome.OK
        assert len(result.items) == 1
        assert result.items[0].signals.awaiting_me

    def test_no_repos_and_no_login_is_still_skipped(self):
        result = connector(FakeClient()).fetch(ctx())
        assert result.outcome is Outcome.SKIPPED

    def test_a_failed_search_costs_only_the_review_signal(self):
        """The per-repo items must still arrive, same tolerance the per-repo
        loop already has for one bad repo among several."""
        client = FakeClient(
            [issue()], search_raises=UpstreamError("github", 500, "search down")
        )
        result = connector(client).fetch(ctx(repo_scope(), ScopeRef("login", "octo")))
        assert len(result.items) == 1
        assert result.outcome is Outcome.PARTIAL
        assert "search down" in result.error

    def test_without_a_login_the_search_is_never_called(self):
        """No "me" on GitHub means nothing to search for -- matching the
        existing rule that every personal signal stays false without one."""
        client = FakeClient([issue()])
        connector(client).fetch(ctx(repo_scope()))
        assert not any(path == "/search/issues" for path, _ in client.calls)

    def test_stats_report_the_review_request_count(self):
        client = FakeClient(
            [], search_payloads=[search_issue(number=1), search_issue(number=2)]
        )
        result = connector(client).fetch(ctx(repo_scope(), ScopeRef("login", "octo")))
        assert result.stats["review_requests"] == 2

    def test_the_search_query_names_the_login(self):
        client = FakeClient([])
        connector(client).fetch(ctx(repo_scope(), ScopeRef("login", "Octo")))
        search_call = next(p for path, p in client.calls if path == "/search/issues")
        assert search_call["q"] == "review-requested:octo is:pr is:open"


class TestSignals:
    def _item(self, payload, *scopes):
        return connector(FakeClient([payload])).fetch(ctx(repo_scope(), *scopes)).items[0]

    def test_assigned_to_me_is_awaiting_me(self):
        item = self._item(issue(assignees=[{"login": "Octo"}]), ScopeRef("login", "octo"))
        assert item.signals.awaiting_me

    def test_my_own_issue_is_not_awaiting_me(self):
        item = self._item(
            issue(user={"login": "octo"}, assignees=[{"login": "octo"}]),
            ScopeRef("login", "octo"),
        )
        assert item.signals.i_authored
        assert not item.signals.awaiting_me

    def test_without_a_login_nothing_is_personal(self):
        """There is no "me" on GitHub until the user says who they are.
        Guessing would put someone else's work at the top of the briefing."""
        item = self._item(issue(assignees=[{"login": "octo"}]))
        assert not item.signals.awaiting_me
        assert not item.signals.i_authored

    def test_mention_in_body_is_detected(self):
        item = self._item(issue(body="cc @octo please look"), ScopeRef("login", "octo"))
        assert item.signals.mentions_me

    def test_chain_is_never_claimed(self):
        """GitHub logins are not email addresses, and the org chain is keyed by
        address -- so this stays false rather than being invented."""
        item = self._item(issue(), ScopeRef("login", "octo"))
        assert not item.signals.from_chain
        assert item.signals.chain_distance is None


class TestNeverRaises:
    @pytest.mark.parametrize(
        "exc", [SystemExit(1), RuntimeError("boom"), TimeoutError("slow"), MemoryError()]
    )
    def test_any_failure_becomes_a_result(self, exc):
        result = safe_fetch(connector(FakeClient(raises=exc)), ctx(repo_scope()))
        assert not result.ok
        assert type(exc).__name__ in result.error

    def test_auth_error_does_not_escape(self):
        result = safe_fetch(
            connector(FakeClient(raises=AuthError("github", "bad token"))), ctx(repo_scope())
        )
        assert result.outcome is Outcome.FAILED


class TestCheckAuth:
    """What ``/auth/status`` reports, and the one row where OK is not a
    confirmed connection.

    ``remedy`` is asserted for truthiness rather than against ``None``: the
    dataclass defaults it to ``""`` and ``api/routes/auth.py: _row`` is what
    turns empty into ``null`` on the wire. Falsiness is the property the whole
    collapse decision turns on, so falsiness is what is pinned here.
    """

    @staticmethod
    def configured(client) -> GitHubConnector:
        """``is_configured`` reads settings and the scopes table; nothing here
        is about that, and a connector built by ``connector()`` has neither."""
        made = connector(client)
        made.is_configured = lambda: True  # type: ignore[method-assign]
        return made

    def test_a_checked_token_is_ok_with_no_remedy(self):
        found = self.configured(
            FakeClient({"login": "itomek"}, authenticated=True)
        ).check_auth()
        assert found.state is AuthState.OK
        assert found.account == "itomek"
        assert not found.remedy

    def test_rate_limited_is_ok_but_never_reads_as_connected(self):
        # A 429 means the request never received an auth verdict at all, so
        # this row says nothing about the credential -- it is the only row in
        # the system that is OK with no account and no check behind it. The
        # remedy is what stops it being read as a confirmed connection: the
        # connect wizard collapses a screen's form only when every row is OK
        # *and* carries no remedy, so without this it would hide the form over
        # a token nobody managed to verify. See docs/connect_wizard_spec.md.
        found = self.configured(
            FakeClient(authenticated=True, raises=RateLimited("github", retry_after=900))
        ).check_auth()
        assert found.state is AuthState.OK
        assert found.account is None
        assert found.remedy

    def test_anonymous_is_ok_and_keeps_its_quota_remedy(self):
        # Not an error -- anonymous reads work -- but the 60/hour quota is
        # per IP and shared across this NAT, so the advice outranks the state.
        found = self.configured(FakeClient(authenticated=False)).check_auth()
        assert found.state is AuthState.OK
        assert found.account == "anonymous"
        assert found.remedy
