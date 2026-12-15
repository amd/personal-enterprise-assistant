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
from ..config import Settings, get_settings
from ..errors import ConfigError
from ..storage.db import get_connection

if TYPE_CHECKING:
    from ..models.lemonade import StatusBudget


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


def _lemonade_base_url(*, budget: StatusBudget | None = None) -> str:
    """Where a reachable Lemonade is, or a 503 that says what to do about it."""
    from ..models.lemonade import Bundle, BundleSource, LemonadeSupervisor
    from .paths import bundle_root

    settings = get_settings()
    from ..auth.secrets import SecretStore

    supervisor = LemonadeSupervisor(
        Bundle(bundle_root(), BundleSource.from_settings(settings.lemonade)),
        api_key=SecretStore().ensure_random("lemonade.api_key"),
        preferred_port=settings.lemonade.preferred_port,
        attach_ports=tuple(settings.lemonade.attach_ports),
    )
    existing = supervisor.find_existing(budget=budget)
    if existing is None or not existing.base_url:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "No reachable Lemonade. The briefing still works; chat does not.",
        )
    return str(existing.base_url)


def lemonade_base_url() -> str:
    return _lemonade_base_url()


def conversation_dep(
    conn: Annotated[sqlite3.Connection, Depends(db_dep)],
    gate: Annotated[CalendarGate, Depends(gate_dep)],
    settings: Annotated[Settings, Depends(settings_dep)],
) -> Any:
    from ..agent.conversation import Conversation
    from ..auth.secrets import SecretStore
    from ..models.chat_model import build_chat_model
    from ..storage.checkpointer import build_checkpointer

    try:
        base_url = lemonade_base_url()
    except ConfigError as exc:  # pragma: no cover -- surfaced as 503 above
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(exc)) from exc

    from .routes.model_activities import coordinator, ensure_purpose_ready, grouped_requirements

    specs = ensure_purpose_ready(settings, "chat", base_url)
    pending = [
        row for host, required in grouped_requirements(
            settings, "chat", base_url, specs=specs,
        ).items()
        for row in coordinator(host).prepare(required)
    ]
    if any(row["status"] != "ready" for row in pending):
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            {"reason": "model_not_ready", "activities": pending},
        )
    model = build_chat_model(
        base_url, settings.models, api_key=SecretStore().get("lemonade.api_key")
    )
    checkpointer, _ = build_checkpointer(settings.data_dir / "chat.db")
    return Conversation(
        conn,
        model,
        gate=gate,
        checkpointer=checkpointer,
        settings=settings,
        base_url=base_url,
    )


Db = Annotated[sqlite3.Connection, Depends(db_dep)]
Config = Annotated[Settings, Depends(settings_dep)]
Gate = Annotated[CalendarGate, Depends(gate_dep)]
Graph = Annotated[GraphAuth, Depends(graph_auth_dep)]
