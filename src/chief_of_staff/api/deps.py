# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Shared dependencies for the API.

The connection deserves a note. ``storage.db.get_connection`` is per *thread*,
and FastAPI runs a sync route handler in a worker thread from a pool -- so
every handler gets a connection for whichever worker served it, which is
exactly right and needs no pooling of our own. Async handlers run on the event
loop thread and would share one, so this module also hands out the connection's
lock; the agent's tools already learned that lesson the hard way.

Nothing here caches a ``CalendarGate`` or a model. Both hold a Graph client and
a token that can expire, and a long-lived process that built one at startup
would keep presenting a stale one for as long as it ran.
"""

from __future__ import annotations

import sqlite3
from typing import TYPE_CHECKING, Annotated, Any

from fastapi import Depends, HTTPException, status

from ..auth.graph_auth import GraphAuth
from ..calendar.gate import CalendarGate
from ..config import Settings, Tag, get_settings
from ..storage.db import get_connection

if TYPE_CHECKING:
    from httpx import TransportError

    from ..models.lemonade import LemonadeEndpoint, StatusBudget


def settings_dep() -> Settings:
    return get_settings()


def db_dep() -> sqlite3.Connection:
    settings = get_settings()
    settings.ensure_dirs()
    return get_connection(settings.db_path)


def graph_auth_dep() -> GraphAuth:
    """The Microsoft credential, as something a test can replace.

    A handler that writes ``GraphAuth()`` inline cannot be tested without
    reaching the real credential store -- and in this app that is not the
    theoretical risk it usually is. ``SecretStore.get`` falls through to a
    DPAPI vault at a fixed ``%LOCALAPPDATA%`` path when keyring has no value,
    and a real Graph token is over the keyring size cap, so it *always* lives
    in that vault. Patching ``keyring``, which is what the auth tests do, does
    not cover it: the fallback reads the developer's own live token straight
    off disk, and a "not signed in" assertion then measures who happens to be
    signed in on the machine running the suite.

    So the dependency exists for the same reason ``db_dep`` does -- an
    override point -- and here that override is a credential-hygiene boundary
    rather than a convenience.
    """
    return GraphAuth()


def gate_dep(
    conn: Annotated[sqlite3.Connection, Depends(db_dep)],
    settings: Annotated[Settings, Depends(settings_dep)],
) -> CalendarGate:
    return CalendarGate(conn, settings=settings)


def _lemonade_endpoint(
    settings: Settings | None = None, *, budget: StatusBudget | None = None,
) -> LemonadeEndpoint:
    """Where a reachable Lemonade is, or a 503 that says what to do about it."""
    from ..models.lemonade import LemonadeAuthenticationRequired
    from ..sidecar import resolve_endpoint

    try:
        endpoint = resolve_endpoint(
            settings or get_settings(), budget=budget, raise_for_auth=True,
        )
    except LemonadeAuthenticationRequired as exc:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(exc)) from exc
    if endpoint is None:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "No reachable Lemonade. The briefing still works; chat does not.",
        )
    return endpoint


def _lemonade_base_url(*, budget: StatusBudget | None = None) -> str:
    return _lemonade_endpoint(budget=budget).base_url


def lemonade_base_url() -> str:
    return _lemonade_base_url()


def conversation_dep(
    conn: Annotated[sqlite3.Connection, Depends(db_dep)],
    gate: Annotated[CalendarGate, Depends(gate_dep)],
    settings: Annotated[Settings, Depends(settings_dep)],
) -> Any:
    from ..agent.conversation import Conversation
    from ..auth.secrets import SecretStore
    from ..models.catalogue import CatalogueEntry, read_managed_catalogue
    from ..models.chat_model import build_chat_model
    from ..models.lemonade import endpoint_resolver
    from ..storage.checkpointer import build_checkpointer
    from .routes.model_activities import coordinator, ensure_purpose_ready, grouped_requirements

    configured = settings.models.assignments[Tag.CHAT]
    endpoint = _lemonade_endpoint(settings) if not configured.host else None
    base_url = configured.host or (endpoint.base_url if endpoint is not None else "")
    api_key = SecretStore().get("lemonade.api_key")

    def read_catalogue(_: str) -> tuple[str, dict[str, CatalogueEntry]]:
        nonlocal endpoint

        assert endpoint is not None
        endpoint, entries = read_managed_catalogue(settings, endpoint, api_key)
        return endpoint.base_url, {entry.name: entry for entry in entries}

    specs = ensure_purpose_ready(
        settings, "chat", base_url, read_catalogue=read_catalogue if endpoint is not None else None,
    )
    chat_spec = specs[Tag.CHAT]
    if chat_spec.host:
        endpoint = None
        base_url = chat_spec.host
    elif endpoint is not None:
        base_url = endpoint.base_url

    def invalidate_on_disconnect(_: TransportError) -> None:
        if endpoint is not None:
            endpoint_resolver.invalidate(endpoint)

    pending = []
    for host, required in grouped_requirements(
        settings, "chat", base_url, specs=specs,
    ).items():
        callback = invalidate_on_disconnect if endpoint is not None and host == base_url else None
        pending.extend(coordinator(host).prepare(
            required,
            on_transport_failure=callback,
        ))
    if any(row["status"] != "ready" for row in pending):
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            {"reason": "model_not_ready", "activities": pending},
        )
    model = build_chat_model(
        base_url, settings.models, api_key=api_key
    )
    checkpointer, _ = build_checkpointer(settings.data_dir / "chat.db")
    return Conversation(
        conn,
        model,
        gate=gate,
        checkpointer=checkpointer,
        settings=settings,
        base_url=base_url,
        endpoint=endpoint,
        managed_embeddings=True,
    )


Db = Annotated[sqlite3.Connection, Depends(db_dep)]
Config = Annotated[Settings, Depends(settings_dep)]
Gate = Annotated[CalendarGate, Depends(gate_dep)]
Graph = Annotated[GraphAuth, Depends(graph_auth_dep)]
