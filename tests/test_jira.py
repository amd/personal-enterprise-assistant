# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The Jira connector and its read-only boundary.

``TestAllowlist`` is the security test. The MCP server advertises create,
update, transition and delete tools; the PRD permits writes to exactly one
place, the Outlook calendar. The allowlist is enforced in the client so there
is one place to audit, and the tripwire here fails if a write-shaped name is
ever added to it.

``TestParseStamp`` exists because this server does not speak ISO 8601. It
returns "2026-09-15 05:00:25 UTC", which ``fromisoformat`` rejects outright --
so every Jira timestamp would silently become None without a parser.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from chief_of_staff.connectors.base import AuthState, FetchContext, Outcome, ScopeRef
from chief_of_staff.connectors.jira import JiraConnector, build_jql, parse_stamp
from chief_of_staff.connectors.registry import safe_fetch
from chief_of_staff.errors import AuthError, ConfigError, UpstreamError
from chief_of_staff.integrations.jira.mcp_client import READ_TOOLS, JiraMCPClient, _decode
from chief_of_staff.time_utils import Window

NOW = datetime(2026, 9, 24, 15, 0, tzinfo=UTC)
WINDOW = Window(NOW - timedelta(hours=24), NOW, 24, "default")
ME = "you@example.com"
BOSS = "manager@example.com"


def ctx(*scopes: ScopeRef, chain=None, me: str = ME) -> FetchContext:
    return FetchContext(window=WINDOW, me=me, chain=chain or {}, scopes=scopes, max_items=50)


def issue(**over) -> dict:
    payload = {
        "key": "ORCH-1",
        "summary": "Do the thing",
        "browse_url": "https://jira.example.com/browse/ORCH-1",
        "status": {"name": "Backlog", "category": "To Do"},
        "issue_type": {"name": "Task"},
        "priority": {"name": "2"},
        "project": {"key": "ORCH", "name": "Orchid release"},
        "assignee": {"email": "You@example.com", "display_name": "User, Self"},
        "reporter": {"email": "Manager@example.com", "display_name": "User, Manager"},
        "labels": ["x"],
        "created": "2025-09-10 17:00:50 UTC",
        "updated": "2026-09-24 05:00:25 UTC",
    }
    payload.update(over)
    return payload


class FakeClient:
    def __init__(self, payload=None, *, raises=None, configured=True):
        self._payload = payload if payload is not None else {"issues": [], "total": 0}
        self._raises = raises
        self._configured = configured
        self.calls: list[tuple[str, dict]] = []

    def is_configured(self) -> bool:
        return self._configured

    def call_tool(self, name, arguments=None):
        self.calls.append((name, arguments or {}))
        if self._raises:
            raise self._raises
        return self._payload


def connector(client) -> JiraConnector:
    made = JiraConnector.__new__(JiraConnector)
    made._client = client  # type: ignore[assignment]
    return made


class TestAllowlist:
    """The read-only boundary, enforced rather than documented."""

    WRITE_SHAPED = (
        "create",
        "update",
        "delete",
        "transition",
        "add_",
        "remove",
        "assign",
        "move",
        "edit",
        "link_to",
        "batch_create",
        "download",
        "upload",
    )

    def test_no_write_shaped_tool_is_allowlisted(self):
        offenders = [
            name for name in READ_TOOLS if any(verb in name for verb in self.WRITE_SHAPED)
        ]
        assert offenders == [], f"write-shaped tools in the allowlist: {offenders}"

    def test_every_allowlisted_tool_is_a_jira_tool(self):
        assert all(name.startswith("jira_") for name in READ_TOOLS)

    @pytest.mark.parametrize(
        "name",
        [
            "jira_create_issue",
            "jira_update_issue",
            "jira_delete_issue",
            "jira_transition_issue",
            "jira_add_comment",
            "jira_assign_issue",
        ],
    )
    def test_write_tools_are_refused(self, name):
        with pytest.raises(ConfigError, match="allowlist"):
            JiraMCPClient().call_tool(name, {})

    def test_refusal_happens_before_any_credential_is_needed(self):
        """A write must be refused even on a machine with no credential, so the
        boundary cannot be mistaken for an auth failure."""
        client = JiraMCPClient()
        client._store = None  # type: ignore[assignment]
        with pytest.raises(ConfigError):
            client.call_tool("jira_delete_issue", {})

    def test_the_connector_only_ever_searches(self):
        client = FakeClient()
        connector(client).fetch(ctx())
        assert {name for name, _ in client.calls} == {"jira_search"}


class TestParseStamp:
    def test_server_format(self):
        assert parse_stamp("2026-09-15 05:00:25 UTC") == datetime(
            2026, 9, 15, 5, 0, 25, tzinfo=UTC
        )

    def test_iso_with_z(self):
        assert parse_stamp("2026-09-15T05:00:25Z") == datetime(2026, 9, 15, 5, 0, 25, tzinfo=UTC)

    def test_bare_date_time_assumed_utc(self):
        assert parse_stamp("2026-09-15 05:00:25").tzinfo is UTC

    def test_explicit_offset_without_colon(self):
        parsed = parse_stamp("2026-09-15 05:00:25 +0530")
        assert parsed.utcoffset() == timedelta(hours=5, minutes=30)

    def test_fractional_seconds(self):
        assert parse_stamp("2026-09-15 05:00:25.123 UTC")

    @pytest.mark.parametrize("value", [None, "", "not a date", "yesterday", "2026-13-45"])
    def test_unparseable_is_none_not_an_exception(self, value):
        """One bad date should cost that field, not the whole briefing."""
        assert parse_stamp(value) is None

    def test_every_result_is_aware(self):
        """Naive datetimes caused the prototype's offset bug; DTZ bans them."""
        for value in ["2026-09-15 05:00:25 UTC", "2026-09-15T05:00:25Z", "2026-09-15 05:00:25"]:
            assert parse_stamp(value).tzinfo is not None


class TestJQL:
    def test_is_person_centred(self):
        """A briefing is about the user's day. "Everything in project X that
        changed" is a firehose in any real project."""
        jql = build_jql(WINDOW.start, ())
        assert "assignee = currentUser()" in jql
        assert "reporter = currentUser()" in jql
        assert "watcher = currentUser()" in jql

    def test_bounds_the_window(self):
        assert 'updated >= "2026-09-23 15:00"' in build_jql(WINDOW.start, ())

    def test_projects_narrow_rather_than_replace(self):
        jql = build_jql(WINDOW.start, ("ORCH", "DT"))
        assert 'project in ("ORCH", "DT")' in jql
        assert "currentUser()" in jql

    def test_orders_by_recency(self):
        assert build_jql(WINDOW.start, ()).endswith("ORDER BY updated DESC")


class TestSignals:
    def _item(self, payload, **kw):
        return connector(FakeClient({"issues": [payload], "total": 1})).fetch(ctx(**kw)).items[0]

    def test_assigned_and_open_is_awaiting_me(self):
        assert self._item(issue()).signals.awaiting_me

    def test_assigned_but_done_is_not_awaiting_me(self):
        """A closed issue assigned to you is not waiting on you -- treating it
        as such keeps finished work at the top every morning."""
        payload = issue(status={"name": "Verified", "category": "Done"})
        assert not self._item(payload).signals.awaiting_me

    def test_done_is_detected_by_category_not_name(self):
        """Every project renames its workflow steps; the category is fixed."""
        payload = issue(status={"name": "FPVC", "category": "Done"})
        assert not self._item(payload).signals.awaiting_me

    def test_reporter_places_the_issue_in_the_chain(self):
        item = self._item(issue(), chain={BOSS: 1})
        assert item.signals.from_chain
        assert item.signals.chain_distance == 1

    def test_self_reported_keeps_distance_zero(self):
        """Distance 0 is falsy. An `a or b` fallback silently discarded it and
        reported the assignee's distance instead."""
        payload = issue(reporter={"email": ME, "display_name": "Me"})
        item = self._item(payload, chain={ME: 0, "other@example.com": 2})
        assert item.signals.chain_distance == 0
        assert item.signals.from_chain

    def test_assignee_is_the_fallback_for_chain(self):
        payload = issue(reporter={"email": "stranger@x.com", "display_name": "S"})
        item = self._item(payload, chain={ME: 0})
        assert item.signals.chain_distance == 0

    def test_a_real_due_date_sets_has_deadline(self):
        item = self._item(issue(duedate="2026-09-30 00:00:00 UTC"))
        assert item.signals.has_deadline
        assert item.occurs_at == datetime(2026, 9, 30, tzinfo=UTC)

    def test_no_identity_means_nothing_is_personal(self):
        item = self._item(issue(), me="")
        assert not item.signals.awaiting_me
        assert not item.signals.i_authored


class TestMapping:
    def _item(self, payload):
        return connector(FakeClient({"issues": [payload]})).fetch(ctx()).items[0]

    def test_title_carries_the_key(self):
        assert self._item(issue()).title == "ORCH-1: Do the thing"

    def test_item_key_shape(self):
        assert self._item(issue()).item_key == "jira:issue:ORCH-1"

    def test_subtasks_cluster_under_their_parent(self):
        assert self._item(issue(parent={"key": "ORCH-99"})).thread_key == "ORCH-99"

    def test_standalone_issue_has_no_thread(self):
        assert self._item(issue()).thread_key is None

    def test_project_key_is_the_scope(self):
        assert self._item(issue()).scope == "ORCH"

    def test_emails_are_lowercased_for_chain_lookup(self):
        """The server returns mixed case; the chain is keyed lowercase."""
        assert self._item(issue()).author == BOSS


class TestDecode:
    def test_unwraps_the_double_encoded_payload(self):
        """The server answers with JSON whose `result` is itself a JSON string,
        so a single parse yields a string rather than an object."""
        assert _decode('{"result": "{\\"total\\": 3}"}') == {"total": 3}

    def test_accepts_a_plain_object(self):
        """A server that stops double-encoding must not break the connector."""
        assert _decode('{"total": 3}') == {"total": 3}

    def test_non_json_is_carried_rather_than_lost(self):
        assert _decode("boom") == {"text": "boom"}

    def test_empty(self):
        assert _decode("") == {}


class TestFailure:
    def test_unconfigured_reports_a_remedy(self):
        status = connector(FakeClient(configured=False)).check_auth()
        assert status.state is AuthState.NOT_CONFIGURED
        assert status.remedy == "cos auth jira"

    def test_upstream_failure_becomes_a_result(self):
        result = connector(FakeClient(raises=UpstreamError("jira", 500, "x"))).fetch(ctx())
        assert result.outcome is Outcome.FAILED
        assert not result.items

    def test_auth_failure_becomes_a_result(self):
        result = connector(FakeClient(raises=AuthError("jira", "expired"))).fetch(ctx())
        assert result.outcome is Outcome.FAILED

    @pytest.mark.parametrize("exc", [SystemExit(1), RuntimeError("boom"), TimeoutError("slow")])
    def test_nothing_escapes_safe_fetch(self, exc):
        result = safe_fetch(connector(FakeClient(raises=exc)), ctx())
        assert not result.ok

    @pytest.mark.parametrize("payload", [{}, {"issues": None}, {"issues": []}, [], "text"])
    def test_unexpected_payload_shapes_yield_no_items(self, payload):
        result = connector(FakeClient(payload)).fetch(ctx())
        assert result.items == []

    def test_malformed_issues_are_skipped_individually(self):
        payload = {"issues": [issue(), "not a dict", None]}
        assert len(connector(FakeClient(payload)).fetch(ctx()).items) == 1
