# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""User-chosen scopes, over HTTP.

The concept has existed since M1 (``storage.scopes_repo.ScopesRepo``, and the
``cos scopes`` CLI) but was never reachable from anything but a terminal.
This is that surface for the desktop UI, and nothing more -- the storage
layer already has every guarantee this route needs (upsert on re-add,
disable-preserves-weight-and-label), so this module is thin on purpose.

Every identifying value travels in the request body, never the URL path.
A GitHub repo scope's value is ``owner/repo`` -- a real ``/`` in the middle
of what would otherwise be a path segment -- so path-based identification
would need percent-encoding worked around on both ends for no benefit over
just putting it in the body, which every other mutating route here already
does for its own reasons.

``SOURCE_KINDS`` is the boundary check: a scope naming a kind its connector
never reads is not a misconfiguration the user can see or fix, it is a
setting that silently does nothing. Verified against the connectors
themselves, not the docstrings -- ``github.py`` reads ``repo`` and ``login``,
``hackernews.py`` reads ``topic``, ``jira.py`` reads ``project``; nothing
else consumes a scope at all.
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Body, HTTPException, status

from ..deps import Db
from ..schemas import ScopeRemoved, ScopeRow, ScopeToggled

router = APIRouter(prefix="/scopes", tags=["scopes"])

SOURCE_KINDS: dict[str, frozenset[str]] = {
    "github": frozenset({"repo", "login"}),
    "hackernews": frozenset({"topic"}),
    "jira": frozenset({"project"}),
    # A watched folder is a scope rather than a setting for the same reason a
    # repo is: it is a list the user edits, each entry can be turned off
    # without being forgotten, and `FilesConnector.is_configured` reads exactly
    # this. `folder` was already a documented scope kind before any connector
    # used one (`connectors/base.py`, `scopes_repo.py`) -- the schema
    # anticipated this.
    "shared": frozenset({"collection"}),
    "files": frozenset({"folder"}),
}


def _validate_kind(source: str, kind: str) -> None:
    allowed = SOURCE_KINDS.get(source)
    if allowed is None:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            f"Unknown source {source!r}. Expected one of {sorted(SOURCE_KINDS)}.",
        )
    if kind not in allowed:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            f"{source!r} does not read a {kind!r} scope. It reads {sorted(allowed)}.",
        )


def _row(scope: Any) -> dict[str, Any]:
    return {
        "source": scope.source,
        "kind": scope.kind,
        "value": scope.value,
        "label": scope.label,
        "enabled": scope.enabled,
        "weight": scope.weight,
    }


@router.get("", response_model=list[ScopeRow])
def list_scopes(conn: Db, source: str = "") -> list[dict[str, Any]]:
    from ...storage.scopes_repo import ScopesRepo

    return [_row(scope) for scope in ScopesRepo(conn).list(source or None)]


@router.post("", response_model=ScopeRow)
def upsert_scope(
    conn: Db,
    source: Annotated[str, Body()],
    kind: Annotated[str, Body()],
    value: Annotated[str, Body()],
    label: Annotated[str, Body()] = "",
    weight: Annotated[float, Body()] = 1.0,
) -> dict[str, Any]:
    from ...storage.scopes_repo import Scope, ScopesRepo

    _validate_kind(source, kind)
    if not value.strip():
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "value is required.")

    scope = ScopesRepo(conn).add(
        Scope(source=source, kind=kind, value=value, label=label, weight=weight)
    )
    return _row(scope)


@router.post("/remove", response_model=ScopeRemoved)
def remove_scope(
    conn: Db,
    source: Annotated[str, Body()],
    kind: Annotated[str, Body()],
    value: Annotated[str, Body()],
) -> dict[str, bool]:
    from ...storage.scopes_repo import ScopesRepo

    removed = ScopesRepo(conn).remove(source, kind, value)
    if not removed:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such scope.")
    return {"removed": True}


@router.post("/toggle", response_model=ScopeToggled)
def toggle_scope(
    conn: Db,
    source: Annotated[str, Body()],
    kind: Annotated[str, Body()],
    value: Annotated[str, Body()],
    enabled: Annotated[bool, Body()],
) -> dict[str, bool]:
    from ...storage.scopes_repo import ScopesRepo

    changed = ScopesRepo(conn).set_enabled(source, kind, value, enabled)
    if not changed:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such scope.")
    return {"enabled": enabled}
