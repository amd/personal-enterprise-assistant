# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Jira connector: issues that moved, for issues the user is attached to.

Read-only, enforced in ``integrations.jira.mcp_client`` rather than here, so
there is one place to audit rather than one per call site.

Unlike GitHub, this source *can* use the reporting chain: the MCP server
returns an ``email`` for every user, and the org chain is keyed by address. So
"my manager just reopened this" is a signal here and cannot be one there.

The JQL is deliberately person-centred rather than project-centred. A briefing
is about the user's day, and "every issue in project X that changed" is a
firehose in any real project. Project scopes, when configured, narrow that
further rather than replacing it.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any

from ..errors import AuthError, ConfigError, CosError, JiraToolError
from ..integrations.jira.cloud import JiraCloudClient
from ..integrations.jira.mcp_client import JiraMCPClient
from .base import (
    AuthState,
    AuthStatus,
    FetchContext,
    FetchResult,
    Item,
    Outcome,
    Signals,
)
from .registry import register
from .text import clean_text, mentions_deadline

SOURCE = "jira"

BODY_CHARS = 8_000
PREVIEW_CHARS = 240

FIELDS = (
    "summary,description,status,issuetype,priority,assignee,reporter,"
    "created,updated,duedate,project,labels,parent,resolution"
)

# "2026-09-15 05:00:25 UTC" -- not ISO 8601, and not what fromisoformat parses.
# The server normalises Jira's own "+0000" offsets into this shape, so every
# timestamp from this source arrives here.
_SERVER_STAMP = re.compile(
    r"^(\d{4}-\d{2}-\d{2})[ T](\d{2}:\d{2}:\d{2})(?:\.\d+)?\s*(UTC|Z|[+-]\d{2}:?\d{2})?$"
)

# Statuses whose category means the issue is finished. Category rather than
# name: every Jira project renames its workflow steps ("FPVC", "Verified",
# "Closed"), but the category is fixed by Jira itself.
DONE_CATEGORY = "done"

# A credential check, not a query. Valid JQL that matches nothing, so the
# server does real work only on parsing and authorisation. An earlier probe
# used `issuekey = NONE`, which reads as a sentinel but is rejected as an
# invalid key -- making a working Jira report as "unknown".
PROBE_JQL = 'created < "1971-01-01"'


def parse_stamp(value: str | None) -> datetime | None:
    """Parse the server's timestamp format into an aware datetime.

    Returns None rather than raising: one unparseable date should cost that
    field, not the whole briefing.
    """
    if not value:
        return None
    match = _SERVER_STAMP.match(value.strip())
    if not match:
        return None
    date_part, time_part, zone = match.groups()
    stamp = f"{date_part}T{time_part}"
    if zone in (None, "UTC", "Z"):
        return datetime.fromisoformat(stamp).replace(tzinfo=UTC)
    normalised = zone if ":" in zone else f"{zone[:3]}:{zone[3:]}"
    return datetime.fromisoformat(f"{stamp}{normalised}")


def build_jql(since: datetime, projects: tuple[str, ...]) -> str:
    """Issues the user is attached to that moved inside the window.

    ``watcher`` is included because watching is how people follow an issue they
    neither own nor filed, and losing it would drop exactly the "keeping an eye
    on this" items a chief of staff should surface.
    """
    stamp = since.astimezone(UTC).strftime("%Y-%m-%d %H:%M")
    involved = (
        "(assignee = currentUser() OR reporter = currentUser() "
        "OR watcher = currentUser())"
    )
    clauses = [involved, f'updated >= "{stamp}"']
    if projects:
        quoted = ", ".join(f'"{p}"' for p in projects)
        clauses.append(f"project in ({quoted})")
    return " AND ".join(clauses) + " ORDER BY updated DESC"


def _person(entry: dict[str, Any] | None) -> tuple[str, str]:
    """(email, display name), lowercased email."""
    entry = entry or {}
    return str(entry.get("email") or "").lower(), str(entry.get("display_name") or "")


class JiraConnector:
    name = SOURCE
    credential = "jira"

    def __init__(self, client: JiraMCPClient | JiraCloudClient | None = None) -> None:
        self._client = client or JiraMCPClient()

    # -- contract ---------------------------------------------------------

    def is_configured(self) -> bool:
        return self._client.is_configured()

    def check_auth(self) -> AuthStatus:
        if not self._client.is_configured():
            return AuthStatus(
                source=SOURCE,
                state=AuthState.NOT_CONFIGURED,
                detail="No Jira MCP credential.",
                remedy="cos auth jira",
            )
        try:
            payload = self._client.call_tool("jira_search", {"jql": PROBE_JQL, "limit": 1})
        except AuthError as exc:
            return AuthStatus(
                source=SOURCE,
                state=AuthState.EXPIRED,
                detail=str(exc),
                remedy=exc.remedy or "cos auth jira",
            )
        except JiraToolError:
            # The call reached Jira; Jira declined to do the work. That is an
            # entitlement answer, which `AuthState` already has a word for:
            # FORBIDDEN is "tenant policy or scope denied", verbatim. Not
            # UNAVAILABLE -- that means "worked, then stopped, and nothing the
            # user can do", and this never worked and an Atlassian admin can
            # fix it. Spending UNAVAILABLE here would also cost it the single
            # meaning the Teams path relies on.
            #
            # `exc` is deliberately not read. Its body is Jira's own prose
            # about an identity it could not resolve, and under HTTP Basic the
            # user's email is half the credential.
            return AuthStatus(
                source=SOURCE,
                state=AuthState.FORBIDDEN,
                detail=(
                    "The credential reached Jira, but Jira resolved it to no account "
                    "with access, so no Jira data can be read with it."
                ),
                remedy=(
                    "Ask an Atlassian administrator whether this account has Jira "
                    "access on the configured site."
                ),
            )
        except CosError as exc:
            return AuthStatus(source=SOURCE, state=AuthState.UNKNOWN, detail=str(exc))
        detail = ""
        if not isinstance(payload, dict):
            detail = f"Unexpected payload: {type(payload).__name__}"
        return AuthStatus(source=SOURCE, state=AuthState.OK, account="mcp", detail=detail)

    def fetch(self, ctx: FetchContext) -> FetchResult:
        jql = build_jql(ctx.window.start, ctx.of_kind("project"))
        try:
            payload = self._client.call_tool(
                "jira_search",
                {"jql": jql, "fields": FIELDS, "limit": min(ctx.max_items, 50)},
            )
        except ConfigError:
            raise
        except CosError as exc:
            return FetchResult(source=SOURCE, outcome=Outcome.FAILED, error=str(exc))

        # A non-dict payload means the server answered in a shape we do not
        # recognise. Degrade to "no items" rather than crashing: `payload or {}`
        # is not enough, because a non-empty string is truthy and has no .get.
        body = payload if isinstance(payload, dict) else {}
        issues = body.get("issues")
        items = [self._to_item(issue, ctx) for issue in issues or [] if isinstance(issue, dict)]

        return FetchResult(
            source=SOURCE,
            items=items,
            outcome=Outcome.OK,
            stats={
                "total": body.get("total", len(items)),
                "projects": len(ctx.of_kind("project")),
                "jql": jql,
            },
        )

    # -- mapping ----------------------------------------------------------

    def _to_item(self, issue: dict[str, Any], ctx: FetchContext) -> Item:
        key = str(issue.get("key") or "")
        summary = str(issue.get("summary") or "(no summary)")

        assignee_email, assignee_name = _person(issue.get("assignee"))
        reporter_email, _ = _person(issue.get("reporter"))
        me = ctx.me.lower()

        status = issue.get("status") or {}
        category = str(status.get("category") or "").lower()

        body = clean_text(issue.get("description"))
        preview = body[:PREVIEW_CHARS]
        due = parse_stamp(issue.get("duedate"))

        i_authored = bool(me) and reporter_email == me
        assigned_to_me = bool(me) and assignee_email == me
        is_done = category == DONE_CATEGORY

        # The org chain is keyed by email, and Jira gives us one -- so whoever
        # is driving the issue can be placed in the chain. The reporter is the
        # one asking for something, so distance is measured from them first.
        #
        # Written out rather than `a or b`: distance 0 means "me", which is
        # falsy, so the short form would silently discard self-reported issues
        # and report the assignee's distance instead.
        chain_distance = ctx.distance(reporter_email)
        if chain_distance is None:
            chain_distance = ctx.distance(assignee_email)

        signals = Signals(
            is_recent=True,  # the JQL already bounded this to the window
            i_authored=i_authored,
            i_participated=i_authored or assigned_to_me,
            # Assigned and not finished. A closed issue assigned to you is not
            # waiting on you, and treating it as such would keep completed work
            # at the top of the list every morning.
            awaiting_me=assigned_to_me and not is_done,
            mentions_me=assigned_to_me or i_authored,
            from_chain=chain_distance is not None,
            chain_distance=chain_distance,
            is_unread=False,  # Jira has no per-user read state here
            # A real due date outranks any phrase in the text; fall back to the
            # text only when the field is empty.
            has_deadline=due is not None or mentions_deadline(summary, preview),
        )

        return Item(
            source=SOURCE,
            kind="issue",
            external_id=key,
            title=f"{key}: {summary}" if key else summary,
            url=str(issue.get("browse_url") or ""),
            body=body[:BODY_CHARS],
            author=reporter_email,
            scope=str((issue.get("project") or {}).get("key") or ""),
            created_at=parse_stamp(issue.get("created")),
            updated_at=parse_stamp(issue.get("updated")),
            # A due date is when the work is expected, which is the same
            # question a meeting's slot answers.
            occurs_at=due,
            # Sub-tasks cluster under their parent; everything else stands alone.
            thread_key=str((issue.get("parent") or {}).get("key") or "") or None,
            signals=signals,
            raw={
                "status": status.get("name", ""),
                "status_category": status.get("category", ""),
                "issue_type": (issue.get("issue_type") or {}).get("name", ""),
                "priority": (issue.get("priority") or {}).get("name", ""),
                "assignee": assignee_email,
                "assignee_name": assignee_name,
                "labels": issue.get("labels") or [],
                "resolution": (issue.get("resolution") or {}).get("name", ""),
                "project_name": (issue.get("project") or {}).get("name", ""),
            },
        )


@register(SOURCE)
def _build() -> JiraConnector:
    return JiraConnector()
