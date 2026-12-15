# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Bind a verified connector to a local account throughout a collection pass."""

from __future__ import annotations

import hashlib
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from functools import partial

from ..diagnostics import record
from ..integrations.graph.client import GraphClient
from .base import AuthState, AuthStatus, Connector, FetchContext, FetchResult, Item, Outcome
from .registry import safe_auth

ACCOUNT_SOURCES = {
    "gmail": ("gmail",),
    "jira": ("jira",),
    "microsoft": ("outlook_mail", "outlook_calendar", "teams", "onenote", "shared"),
    "github": ("github",),
}


@dataclass
class AccountConnector:
    inner: Connector
    connection_id: str
    account_id: str
    identity: str
    legacy: bool = False

    binding: str = ""
    on_expired: Callable[[], None] | None = None
    graph: GraphClient | None = None
    chain: dict[str, int] = field(default_factory=dict)
    chain_ids: dict[str, int] = field(default_factory=dict)
    name: str = field(init=False)
    credential: str = field(init=False)

    @property
    def namespace(self) -> str:
        digest = hashlib.sha256(self.binding.encode()).hexdigest()
        return f"account/{self.connection_id}/{self.account_id}/{digest}/"

    def __post_init__(self) -> None:
        self.name = self.inner.name if self.legacy else self.namespace + self.inner.name
        self.credential = self.inner.credential

    def is_configured(self) -> bool:
        return self.inner.is_configured()

    def check_auth(self) -> AuthStatus:
        return replace(self.inner.check_auth(), source=self.name)

    def bind_item(self, item: Item) -> Item:
        if self.legacy:
            return item
        return replace(
            item,
            external_id=self.namespace + item.external_id,
            thread_key=self.namespace + item.thread_key if item.thread_key else None,
            raw={
                **item.raw,
                "cos_connection_id": self.connection_id,
                "cos_account_id": self.account_id,
                "cos_namespace": self.namespace,
                "cos_external_id": item.external_id,
            },
        )

    def scoped_context(self, ctx: FetchContext) -> FetchContext:
        if self.legacy:
            return ctx
        read_cursor = ctx.read_imap_cursor
        return replace(
            ctx,
            me=self.identity.lower(),
            chain=self.chain,
            chain_ids=self.chain_ids,
            read_imap_cursor=(lambda key: read_cursor(self.namespace + key))
            if read_cursor
            else None,
        )

    def fetch(self, ctx: FetchContext) -> FetchResult:
        result = self.fetch_inner(self.scoped_context(ctx))
        if self.legacy:
            return result
        return replace(
            result,
            source=self.name,
            items=[self.bind_item(item) for item in result.items],
            source_snapshot_ids=(
                frozenset(self.namespace + key for key in result.source_snapshot_ids)
                if result.source_snapshot_ids is not None
                else None
            ),
            imap_cursor=(self.namespace + result.imap_cursor[0], result.imap_cursor[1])
            if result.imap_cursor
            else None,
            gmail_unread={
                self.namespace + key: value for key, value in result.gmail_unread.items()
            },
        )

    def fetch_inner(self, ctx: FetchContext) -> FetchResult:
        from .registry import safe_fetch

        result = safe_fetch(self.inner, ctx)
        if result.outcome is Outcome.FAILED and self.on_expired:
            status = safe_auth(self.inner)
            if status.state in {AuthState.EXPIRED, AuthState.NEEDS_SIGN_IN}:
                self.on_expired()
        return result


def for_collection(
    conn: sqlite3.Connection, target: tuple[str, str] | None = None
) -> list[Connector]:
    from ..deployment import load_deployment
    from ..storage.connection_accounts import AccountRepo
    from .account_factory import account_graph, build_scoped_connector
    from .registry import build_configured

    profile = load_deployment()
    repo = AccountRepo(conn)
    repo.migrate_legacy(profile)
    managed = {source for sources in ACCOUNT_SOURCES.values() for source in sources}
    if not any(spec.type == "hackernews" for spec in profile.connections):
        managed.add("hackernews")
    # Local file sources and other independent connectors retain their legacy behavior.
    configured = build_configured(exclude=managed) if target is None else []
    # Count the decisions already made here. Do not probe credentials again
    # or log connection names, account IDs, identities or endpoints.
    connections = accounts = pending = reauth = unconfigured = 0
    for spec in profile.connections:
        if target and spec.id != target[0]:
            continue
        if spec.type not in ACCOUNT_SOURCES:
            continue
        connections += 1
        for account in repo.accounts_for(spec.id):
            if target and account.id != target[1]:
                continue
            accounts += 1
            if not account.usable(spec) or not account.identity:
                if account.status_for(spec) == "reauth_required":
                    reauth += 1
                else:
                    pending += 1
                continue
            graph = account_graph(account, spec) if spec.type == "microsoft" else None
            for source in ACCOUNT_SOURCES.get(spec.type, ()):
                inner = build_scoped_connector(account, spec, source, graph=graph)
                if inner.is_configured():
                    configured.append(
                        AccountConnector(
                            inner,
                            spec.id,
                            account.id,
                            account.identity,
                            account.legacy,
                            account.binding,
                            partial(repo.mark_expired, account),
                            graph=graph,
                        )
                    )
                else:
                    unconfigured += 1
    record(
        "fetch.selection", mode="targeted" if target else "full",
        connections=connections, accounts=accounts, pending=pending,
        reauth_required=reauth, unconfigured=unconfigured, sources=len(configured),
    )
    return configured
