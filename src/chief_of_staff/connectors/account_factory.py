# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Construct a connector exclusively from its verified local account and current binding."""

from __future__ import annotations

from ..auth.gmail_auth import GmailAuth
from ..auth.graph_auth import GraphAuth
from ..deployment import ConnectionSpec
from ..integrations.github.client import GitHubClient
from ..integrations.graph.client import GraphClient
from ..integrations.jira.cloud import JiraCloudClient
from ..integrations.jira.mcp_client import JiraMCPClient
from ..integrations.teams.skype_client import SkypeClient
from ..storage.connection_accounts import ConnectionAccount
from .base import Connector
from .github import GitHubConnector
from .gmail import GmailConnector
from .jira import JiraConnector
from .onenote import OneNoteConnector
from .outlook_calendar import OutlookCalendarConnector
from .outlook_mail import OutlookMailConnector
from .shared import SharedConnector
from .teams import TeamsConnector


def account_graph(account: ConnectionAccount, spec: ConnectionSpec) -> GraphClient:
    return GraphClient(GraphAuth(account.store(), tenant=str(spec.tenant_id or "organizations")))


def build_scoped_connector(
    account: ConnectionAccount, spec: ConnectionSpec, source: str, *,
    graph: GraphClient | None = None,
) -> Connector:
    if not account.usable(spec):
        raise ValueError("Reconnect this account before syncing.")
    store = account.store()
    if source == "gmail" and spec.type == "gmail":
        return GmailConnector(GmailAuth(store))
    if source == "github" and spec.type == "github":
        return GitHubConnector(GitHubClient(store, allow_environment=False))
    if source == "jira" and spec.type == "jira":
        if spec.auth_method == "cloud-api-token":
            return JiraConnector(
                JiraCloudClient(
                    store.get("jira.mcp_url") or "",
                    store.get("jira.mcp_authorization") or "",
                    account.principal or "",
                )
            )
        client = JiraMCPClient(store)
        if client.url() != str(spec.endpoint):
            raise ValueError("The Jira endpoint changed. Reconnect this account.")
        return JiraConnector(client)
    if spec.type == "microsoft":
        graph = graph or account_graph(account, spec)
        if source == "outlook_calendar":
            return OutlookCalendarConnector(graph)
        if source == "outlook_mail":
            return OutlookMailConnector(graph)
        if source == "onenote":
            return OneNoteConnector(graph)
        if source == "shared":
            return SharedConnector(graph)
        if source == "teams":
            return TeamsConnector(SkypeClient(graph.auth, store), graph)
    raise ValueError(f"Unsupported source {source} for {spec.type}.")
