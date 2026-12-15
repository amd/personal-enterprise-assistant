# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Connector registration and the failure-isolation boundary.

``safe_fetch`` is the whole point of this module: it is the single place where
a source's failure is converted into data. Everything downstream -- the briefing
graph, the per-source status table, the UI badge -- reads a ``FetchResult`` and
never has to handle an exception from a connector.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterable

from ..diagnostics import failure, record
from ..events import emit
from .base import AuthState, AuthStatus, Connector, FetchContext, FetchResult, Outcome

_REGISTRY: dict[str, Callable[[], Connector]] = {}


def register(name: str) -> Callable[[Callable[[], Connector]], Callable[[], Connector]]:
    """Register a factory under a source name."""

    def decorate(factory: Callable[[], Connector]) -> Callable[[], Connector]:
        if name in _REGISTRY:
            raise ValueError(f"Connector {name!r} is already registered")
        _REGISTRY[name] = factory
        return factory

    return decorate


def registered_names() -> tuple[str, ...]:
    return tuple(sorted(_REGISTRY))


def build(name: str) -> Connector:
    try:
        factory = _REGISTRY[name]
    except KeyError:
        raise KeyError(f"No connector named {name!r}. Known: {registered_names()}") from None
    return factory()


def build_all() -> list[Connector]:
    return [build(name) for name in registered_names()]


def build_configured(*, exclude: set[str] | None = None) -> list[Connector]:
    """Only the connectors the user has actually set up."""
    configured = []
    for name in registered_names():
        if exclude and name in exclude:
            continue
        connector = build(name)
        try:
            if connector.is_configured():
                configured.append(connector)
            else:
                record("source.unconfigured", source=name)
        except Exception as exc:
            failure("connector.configuration_failed", exc, source=connector.name)
            emit("connector.is_configured.failed", source=connector.name, error=str(exc))
    return configured


def safe_auth(connector: Connector) -> AuthStatus:
    """``check_auth`` that cannot throw."""
    try:
        return connector.check_auth()
    except BaseException as exc:
        failure("connector.auth_failed", exc, source=connector.name)
        return AuthStatus(
            source=connector.name,
            state=AuthState.UNKNOWN,
            detail=f"{type(exc).__name__}: {exc}"[:300],
        )


def safe_fetch(connector: Connector, ctx: FetchContext) -> FetchResult:
    """Run one connector's fetch, converting any failure into a FetchResult.

    ``BaseException`` rather than ``Exception`` is deliberate: the skill clients
    this project ports from call ``sys.exit(1)`` on HTTP errors, which raises
    ``SystemExit`` -- not an ``Exception`` subclass. Catching only ``Exception``
    would let one source terminate the whole briefing.

    ``KeyboardInterrupt`` is deliberately re-raised: a user pressing Ctrl+C
    wants the run to stop, not to be recorded as a source failure.
    """
    started = time.monotonic()
    emit("source.fetch.start", source=connector.name)
    try:
        result = connector.fetch(ctx)
    except KeyboardInterrupt:
        raise
    except BaseException as exc:
        failure("connector.fetch_failed", exc, source=connector.name)
        elapsed = int((time.monotonic() - started) * 1000)
        emit(
            "source.fetch.failed",
            source=connector.name,
            error=f"{type(exc).__name__}: {exc}"[:300],
            duration_ms=elapsed,
        )
        return FetchResult(
            source=connector.name,
            outcome=Outcome.FAILED,
            error=f"{type(exc).__name__}: {exc}"[:500],
            duration_ms=elapsed,
        )

    elapsed = int((time.monotonic() - started) * 1000)
    if result.duration_ms == 0:
        result = FetchResult(
            source=result.source,
            items=result.items,
            outcome=result.outcome,
            error=result.error,
            duration_ms=elapsed,
            stats=result.stats,
            source_snapshot_ids=result.source_snapshot_ids,
            imap_cursor=result.imap_cursor,
            gmail_unread=result.gmail_unread,
        )
    emit(
        "source.fetch.done",
        source=connector.name,
        outcome=result.outcome.value,
        items=len(result.items),
        duration_ms=result.duration_ms,
    )
    return result


def fetch_all(connectors: Iterable[Connector], ctx: FetchContext) -> list[FetchResult]:
    """Fetch every connector. One failing never stops the others."""
    return [safe_fetch(connector, ctx) for connector in connectors]
