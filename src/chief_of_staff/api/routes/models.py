# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Active model assignments, selectable catalogue entries and profile changes.

Reads tolerate an unavailable model service. Assignment writes validate the
catalogue and cloud Chat tools before applying and persisting a choice.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

import httpx
from fastapi import APIRouter, HTTPException, status

from ...config import ModelSpec, Provider, Settings, Tag
from ...errors import AssignmentRejected, CosError, UpstreamError
from ...models.catalogue import CatalogueEntry, read_managed_catalogue, target_of
from ...models.lemonade import LemonadeEndpoint
from ...models.profile_routing import ProfileAssignment
from ...storage.model_routes_repo import RouteUse
from ..deps import Config, Db
from ..schemas import (
    AvailableModel,
    ModelAssignmentRequest,
    ModelProfileImportRequest,
    ModelProfileRequest,
    ModelStatus,
)

router = APIRouter(tags=["models"])


def _live_catalogue(settings: Settings) -> list[CatalogueEntry] | None:
    from ...auth.secrets import SecretStore
    from ..deps import _lemonade_endpoint

    try:
        _, entries = read_managed_catalogue(
            settings, _lemonade_endpoint(settings), SecretStore().get("lemonade.api_key"),
        )
    except (HTTPException, httpx.HTTPError, CosError, ValueError):
        return None
    # Empty also means unreadable; only a nonempty catalogue proves a model missing.
    return entries or None


@dataclass
class _AssignmentCatalogue:
    settings: Settings
    endpoint: LemonadeEndpoint | None
    api_key: str | None
    entries: list[CatalogueEntry] | None = None

    def read(self, _: str) -> tuple[str, dict[str, CatalogueEntry]]:
        if self.endpoint is None:
            raise UpstreamError("lemonade", 0, "could not read the model catalogue")
        try:
            self.endpoint, self.entries = read_managed_catalogue(
                self.settings, self.endpoint, self.api_key,
            )
        except httpx.TransportError:
            self.endpoint = None
            self.entries = []
            raise
        return self.endpoint.base_url, {entry.name: entry for entry in self.entries}


def _locations(conn: sqlite3.Connection) -> dict[str, str]:
    from ...models.configured_gateways import provider_locations

    try:
        return dict(provider_locations(conn))
    except (OSError, RuntimeError, ValueError, sqlite3.Error):
        return {}


def _available_from_entries(
    settings: Settings, entries: list[CatalogueEntry] | None, locations: Mapping[str, str],
    assignments: Iterable[ModelSpec],
) -> list[dict[str, Any]]:
    """Merge the live catalogue with current assignments as a display floor."""
    rows: dict[str, dict[str, Any]] = {
        entry.name: {
            "model": entry.name,
            "placement": entry.placement,
            "location": "local" if entry.placement == "local" else locations.get(
                entry.provider_name, "cloud",
            ),
            "recipe": entry.recipe,
            "downloaded": entry.downloaded,
        }
        for entry in entries or []
    }
    # Keep selected models visible when the catalogue is partial or unavailable.
    # Use the same captured specs as the assignment rows, including during a switch.
    for spec in assignments:
        target = target_of(settings.models, spec)
        local = spec.provider is Provider.LEMONADE
        rows.setdefault(target, {
            "model": target,
            "placement": "local" if local else "cloud",
            "location": "local" if local else locations.get(
                spec.provider_name or settings.models.cloud_provider_name, "cloud",
            ),
            "recipe": "",
            "downloaded": True,
        })
    return sorted(
        rows.values(), key=lambda row: (row["placement"] != "local", row["model"].lower()),
    )


def _last_used(use: RouteUse | None) -> dict[str, Any] | None:
    if use is None:
        return None
    return {
        "route_to": use.route_to,
        "matched_rule": use.matched_rule,
        "default_used": use.default_used,
        "routed_correctly": use.routed_correctly,
        "at": use.at,
    }


def _assignment_row(
    settings: Settings, assignment: ProfileAssignment, last_used: RouteUse | None,
    locations: Mapping[str, str], live_targets: set[str] | None,
    deployment_error: str = "",
) -> dict[str, Any]:
    spec = assignment.spec
    target = target_of(settings.models, spec)
    error = deployment_error or assignment.error
    if not error and live_targets is not None and target not in live_targets:
        error = f"{target!r} is not currently available from Lemonade."
    local = spec.provider is Provider.LEMONADE
    provider = spec.provider_name or settings.models.cloud_provider_name
    return {
        "tag": assignment.tag.value,
        "model": spec.model,
        "target": target,
        "placement": "local" if local else "cloud",
        "location": "local" if local else locations.get(provider, assignment.location),
        "last_used": _last_used(last_used),
        "overridden": assignment.overridden,
        "source": assignment.source,
        "error": error,
        "pending_model": assignment.pending_model,
    }


def _model_status(
    conn: sqlite3.Connection,
    settings: Settings,
    *,
    catalogue: list[CatalogueEntry] | None = None,
) -> dict[str, Any]:
    from ...models.profile_routing import active_routing_snapshot
    from ...storage.model_routes_repo import ModelRoutesRepo
    from ...storage.settings_repo import SettingsRepo

    active = active_routing_snapshot(settings.models)
    recorded = ModelRoutesRepo(conn).latest()
    locations: Mapping[str, str]
    if active is not None:
        assignments = list(active.assignments.values())
        locations = active.locations
        routing = {
            "selected": active.selected,
            "default_profile": active.default_profile,
            "browser_imported": active.browser_imported,
        }
    else:
        stored = SettingsRepo(conn).assignment_overrides()
        locations = _locations(conn)
        assignments = [
            ProfileAssignment(
                tag, spec, "override" if tag.value in stored else "build",
                tag.value in stored, "local" if spec.provider is Provider.LEMONADE else "cloud",
            )
            for tag, spec in settings.models.assignments.items()
        ]
        routing = None
    entries = catalogue if catalogue is not None else _live_catalogue(settings)
    live_targets = {entry.name for entry in entries} if entries else None
    return {
        "cloud_provider": settings.models.cloud_provider_name,
        "assignments": [
            _assignment_row(
                settings, assignment, recorded.get(assignment.tag.value), locations, live_targets,
                active.deployment_error if active is not None else "",
            )
            for assignment in assignments
        ],
        "available": _available_from_entries(
            settings, entries, locations, (row.spec for row in assignments),
        ),
        "routing": routing,
    }


@router.get("/models", response_model=ModelStatus)
def list_models(conn: Db, settings: Config) -> dict[str, Any]:
    return _model_status(conn, settings)


def _resolve_pending_profile(
    conn: sqlite3.Connection, settings: Settings,
) -> list[CatalogueEntry] | None:
    """Try the selected profile's imported choices through normal validation."""
    from ...auth.secrets import SecretStore
    from ...models.profile_routing import (
        active_routing_snapshot,
        record_pending_error,
        resolve_pending_assignment,
    )
    from ..deps import _lemonade_endpoint

    active = active_routing_snapshot(settings.models)
    if active is None:
        return None
    pending = [tag for tag, row in active.assignments.items() if row.pending_model]
    if not pending:
        return None
    try:
        endpoint = _lemonade_endpoint(settings)
    except HTTPException as exc:
        for tag in pending:
            record_pending_error(
                conn, active.selected, tag.value,
                f"Saved browser choice could not be verified: {exc.detail}",
                settings_context=settings,
            )
        return []
    key = SecretStore().get("lemonade.api_key")
    catalogue = _AssignmentCatalogue(settings, endpoint, key)
    for tag in pending:
        resolve_pending_assignment(
            settings, conn, active.selected, tag, endpoint.base_url,
            api_key=key, read_catalogue=catalogue.read,
        )
    return catalogue.entries


@router.put("/models/profile", response_model=ModelStatus)
def select_profile(body: ModelProfileRequest, conn: Db, settings: Config) -> dict[str, Any]:
    from ...models.profile_routing import activate_profile

    try:
        activate_profile(settings, conn, body.profile)
        catalogue = _resolve_pending_profile(conn, settings)
    except ValueError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
    return _model_status(conn, settings, catalogue=catalogue)


@router.post("/models/profile/import", response_model=ModelStatus)
def import_profile_preferences(
    body: ModelProfileImportRequest, conn: Db, settings: Config,
) -> dict[str, Any]:
    from ...models.profile_routing import import_browser_preferences

    try:
        import_browser_preferences(settings, conn, body.selected, body.overrides)
        catalogue = _resolve_pending_profile(conn, settings)
    except ValueError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
    return _model_status(conn, settings, catalogue=catalogue)


@router.put("/models/{tag}", response_model=ModelStatus)
def assign_model(
    tag: str, body: ModelAssignmentRequest, conn: Db, settings: Config,
) -> dict[str, Any]:
    """Validate and persist one choice before applying it to running assignments."""
    from ...auth.secrets import SecretStore
    from ...models.assignments import reassign
    from ..deps import _lemonade_endpoint

    chosen = _tag(tag)
    endpoint = _lemonade_endpoint(settings)  # A 503 before any mutation if undiscoverable.
    api_key = SecretStore().get("lemonade.api_key")
    catalogue = _AssignmentCatalogue(settings, endpoint, api_key)

    try:
        reassign(
            conn, settings.models, endpoint.base_url, chosen, body.model,
            api_key=api_key,
            settings_context=settings,
            read_catalogue=catalogue.read,
        )
    except AssignmentRejected as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
    except (CosError, httpx.HTTPError, ValueError) as exc:
        raise HTTPException(
            status.HTTP_502_BAD_GATEWAY,
            f"Could not confirm that model, so nothing changed: {exc}",
        ) from exc
    return _model_status(conn, settings, catalogue=catalogue.entries)


def _tag(tag: str) -> Tag:
    try:
        return Tag(tag)
    except ValueError:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            f"Unknown task type {tag!r}. Expected one of {[t.value for t in Tag]}.",
        ) from None


@router.delete("/models/{tag}", response_model=ModelStatus)
def reset_model(tag: str, conn: Db, settings: Config) -> dict[str, Any]:
    """Remove this profile's personal choice without requiring the model service."""
    from ...models.assignments import reset

    reset(settings.models, conn, _tag(tag))
    return list_models(conn, settings)


@router.get("/models/available", response_model=list[AvailableModel])
def list_available_models(settings: Config) -> list[dict[str, Any]]:
    from ...models.profile_routing import active_routing_snapshot
    from ...storage.db import get_connection

    active = active_routing_snapshot(settings.models)
    locations = (
        active.locations if active is not None else _locations(get_connection(settings.db_path))
    )
    specs = (
        [row.spec for row in active.assignments.values()]
        if active is not None else list(settings.models.assignments.values())
    )
    return _available_from_entries(settings, _live_catalogue(settings), locations, specs)
