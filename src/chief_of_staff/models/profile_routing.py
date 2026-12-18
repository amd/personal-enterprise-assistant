# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Apply read-only deployment profile defaults without making them user state."""

from __future__ import annotations

import sqlite3
import threading
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from typing import Any, Literal, cast

import httpx
from pydantic import BaseModel, Field

from ..config import ModelSettings, ModelSpec, Provider, Settings, Tag, WireFormat
from ..deployment import (
    ROUTING_PROFILE_NAMES,
    ROUTING_TAG_NAMES,
    ConnectionSpec,
    DeploymentProfile,
    GatewayRouteTarget,
    LocalRouteTarget,
    ProfileError,
    ProfileName,
    load_deployment,
)
from ..errors import AssignmentRejected, CosError, UpstreamError
from ..storage.connection_accounts import ConnectionAccount
from ..storage.db import guard, transaction
from ..storage.settings_repo import SettingsRepo
from .catalogue import CatalogueEntry, CatalogueReader

ProfileId = Literal["private", "balanced", "turbo"]
Location = Literal["local", "cloud", "onprem"]
_PROFILE_IDS = frozenset(ROUTING_PROFILE_NAMES)
_PROFILE_TAGS = frozenset(ROUTING_TAG_NAMES)
_runtime_lock = threading.RLock()


class RoutingState(BaseModel):
    """The small durable part of routing: user choices, never deployment data."""

    selected: ProfileId
    browser_imported: bool = False
    legacy_pending: bool = False
    selection_explicit: bool = False
    overrides: dict[str, dict[str, dict[str, Any]]] = Field(default_factory=dict)
    pending: dict[str, dict[str, str]] = Field(default_factory=dict)
    pending_errors: dict[str, dict[str, str]] = Field(default_factory=dict)
    owners: dict[str, str] = Field(default_factory=dict)
    reset_intent: dict[str, set[str]] = Field(default_factory=dict)


@dataclass(frozen=True)
class ProfileAssignment:
    tag: Tag
    spec: ModelSpec
    source: Literal["build", "deployment", "override"]
    overridden: bool
    location: Location
    error: str | None = None
    pending_model: str | None = None


@dataclass(frozen=True)
class RoutingRuntime:
    """The only in-memory routing snapshot, shared by dispatch and GET /models."""

    owner: Settings = field(repr=False, compare=False)
    selected: ProfileId
    default_profile: ProfileId
    browser_imported: bool
    assignments: Mapping[Tag, ProfileAssignment]
    locations: Mapping[str, Location]
    deployment_error: str = ""
    defaults: Mapping[Tag, ProfileAssignment] = field(default_factory=dict, repr=False)
    validated: frozenset[tuple[Tag, str]] = field(default_factory=frozenset, repr=False)
    selection_token: object = field(default_factory=object, repr=False, compare=False)


def _profile(value: object, fallback: ProfileName) -> ProfileId:
    return cast(ProfileId, value) if isinstance(value, str) and value in _PROFILE_IDS else fallback


def _profile_rows(raw: object, kind: Literal["spec", "text"]) -> dict[str, dict[str, Any]]:
    if not isinstance(raw, dict):
        return {}
    rows: dict[str, dict[str, Any]] = {}
    for profile, values in raw.items():
        if profile not in _PROFILE_IDS or not isinstance(values, dict):
            continue
        clean: dict[str, Any] = {}
        for tag, value in values.items():
            if tag not in _PROFILE_TAGS:
                continue
            if kind == "spec" and isinstance(value, dict):
                clean[tag] = dict(value)
            elif kind == "text" and isinstance(value, str) and value:
                clean[tag] = value
        if clean:
            rows[str(profile)] = clean
    return rows


def _reset_rows(raw: object) -> dict[str, set[str]]:
    if not isinstance(raw, dict):
        return {}
    return {
        profile: {tag for tag in tags if tag in _PROFILE_TAGS}
        for profile, tags in raw.items()
        if profile in _PROFILE_IDS and isinstance(tags, list)
        and any(tag in _PROFILE_TAGS for tag in tags)
    }


def _state_from(repo: SettingsRepo, default: ProfileName) -> tuple[RoutingState, bool]:
    raw = repo.routing_profiles()
    if not raw:
        return RoutingState(selected=default), False
    owners = raw.get("owners")
    return RoutingState(
        selected=_profile(raw.get("selected"), default),
        browser_imported=raw.get("browser_imported") is True,
        legacy_pending=raw.get("legacy_pending") is True,
        selection_explicit=raw.get("selection_explicit") is True,
        overrides=_profile_rows(raw.get("overrides"), "spec"),
        pending=_profile_rows(raw.get("pending"), "text"),
        pending_errors=_profile_rows(raw.get("pending_errors"), "text"),
        owners={
            str(key): value for key, value in owners.items() if isinstance(value, str) and value
        }
        if isinstance(owners, dict) else {},
        reset_intent=_reset_rows(raw.get("reset_intent")),
    ), True


def routing_state(conn: sqlite3.Connection, default: ProfileName = "balanced") -> RoutingState:
    """Read durable choices without loading the deployment file."""
    with guard(conn):
        return _state_from(SettingsRepo(conn), default)[0]


def deployment_with_routing() -> DeploymentProfile | None:
    profile = load_deployment()
    return profile if profile.routing_enabled else None


def active_routing_snapshot(models: ModelSettings) -> RoutingRuntime | None:
    """Read the applied snapshot without touching the file system or SQLite."""
    with _runtime_lock:
        return models._routing_runtime


def routing_lock() -> threading.RLock:
    return _runtime_lock


def _replace_runtime(models: ModelSettings, runtime: RoutingRuntime, **changes: Any) -> None:
    models._routing_runtime = replace(runtime, **changes)


def _spec_location(spec: ModelSpec, locations: Mapping[str, Location]) -> Location:
    if spec.provider is Provider.LEMONADE:
        return "local"
    return locations.get(spec.provider_name, "cloud")


def sync_active_assignment(
    models: ModelSettings, tag: Tag, spec: ModelSpec, *,
    validated_signature: str | None = None,
) -> None:
    """Publish an already-persisted mutation to the active snapshot."""
    with _runtime_lock:
        runtime = models._routing_runtime
        if runtime is None or tag not in runtime.assignments:
            return
        rows = dict(runtime.assignments)
        rows[tag] = ProfileAssignment(
            tag, spec, "override", True, _spec_location(spec, runtime.locations),
        )
        validated = {pair for pair in runtime.validated if pair[0] is not tag}
        if validated_signature is not None:
            validated.add((tag, validated_signature))
        _replace_runtime(models, runtime, assignments=rows, validated=frozenset(validated))


def restore_active_default(models: ModelSettings, tag: Tag) -> None:
    with _runtime_lock:
        runtime = models._routing_runtime
        if runtime is None or (default := runtime.defaults.get(tag)) is None:
            return
        rows = dict(runtime.assignments)
        rows[tag] = default
        _replace_runtime(
            models, runtime, assignments=rows,
            validated=frozenset(pair for pair in runtime.validated if pair[0] is not tag),
        )


def _unavailable_spec(base: ModelSpec, target: GatewayRouteTarget) -> ModelSpec:
    route = f"-{target.route}" if target.route else ""
    return ModelSpec(
        provider=Provider.CLOUD, model=target.model, max_tokens=base.max_tokens,
        budget_param="max_completion_tokens",
        provider_name=f"cos-missing-{target.connection_id}{route}",
        wire_format=WireFormat.OPENAI,
    )


def _gateway_default(
    accounts: list[tuple[ConnectionSpec, ConnectionAccount]], state: RoutingState,
    base: ModelSpec, target: GatewayRouteTarget,
) -> tuple[ModelSpec, str | None]:
    from .configured_gateways import provider_name

    candidates = [
        (spec, account) for spec, account in accounts
        if spec.id == target.connection_id and account.usable(spec)
    ]
    owner = state.owners.get(target.connection_id)
    if owner:
        candidates = [row for row in candidates if row[1].id == owner]
        if not candidates:
            return _unavailable_spec(base, target), (
                "The originally selected gateway account is unavailable."
            )
    elif len(candidates) != 1:
        return _unavailable_spec(base, target), (
            "No verified gateway account is available." if not candidates
            else "More than one gateway account matches this deployment default."
        )
    spec, account = candidates[0]
    if target.route is not None and target.route not in spec.routes:
        return _unavailable_spec(base, target), "The declared gateway route is unavailable."
    state.owners[target.connection_id] = account.id
    return ModelSpec(
        provider=Provider.CLOUD, model=target.model, max_tokens=base.max_tokens,
        budget_param="max_completion_tokens", provider_name=provider_name(account, target.route),
        wire_format=WireFormat.OPENAI,
    ), None


def _target_location(deployment: DeploymentProfile, target: GatewayRouteTarget) -> Location:
    connection = next(
        (item for item in deployment.connections if item.id == target.connection_id), None
    )
    return connection.route_location(target.route) if connection is not None else "cloud"


def _stored_spec(value: dict[str, Any] | None) -> ModelSpec | None:
    if value is None:
        return None
    try:
        spec = ModelSpec.model_validate(value)
    except ValueError:
        return None
    return None if spec.provider is Provider.CLOUD and not spec.provider_name else spec


def _normalise_legacy_override(
    settings: Settings, tag: str, value: dict[str, Any],
) -> dict[str, Any]:
    try:
        legacy, model_tag = ModelSpec.model_validate(value), Tag(tag)
    except ValueError:
        return value
    if legacy.provider is Provider.CLOUD and not legacy.provider_name and legacy.host:
        from .assignments import pinned

        current = settings.models.assignments[model_tag].model_copy(update={"host": legacy.host})
        return pinned(settings.models, current).model_dump(mode="json")
    return value


def _plan(
    conn: sqlite3.Connection, deployment: DeploymentProfile, state: RoutingState,
) -> tuple[dict[Tag, ProfileAssignment], dict[Tag, ProfileAssignment], dict[str, Location]]:
    from ..config import load_settings
    from .assignments import pinned
    from .configured_gateways import (
        legacy_owner,
        provider_name,
        route_locations,
        routes,
        verified_accounts,
    )

    build_models = load_settings().models
    accounts = verified_accounts(conn, deployment)
    configured = list(routes(accounts, legacy_owner(conn, accounts)))
    locations: dict[str, Location] = dict(route_locations(configured))
    # Only the exact former primary name of the verified alias owner can move.
    former = next(
        (provider_name(account) for name, _, _, account in configured if name == "amdoai"), None,
    )
    if former:
        for choices in state.overrides.values():
            for choice in choices.values():
                if choice.get("provider_name") == former:
                    choice["provider_name"] = "amdoai"
        for imported in state.pending.values():
            for job, model in imported.items():
                if model.startswith(former + "."):
                    imported[job] = "amdoai" + model[len(former):]
    supplied = getattr(deployment.effective_routing_profiles, state.selected).assignments()
    saved = state.overrides.get(state.selected, {})
    pending = state.pending.get(state.selected, {})
    errors = state.pending_errors.get(state.selected, {})
    defaults: dict[Tag, ProfileAssignment] = {}
    rows: dict[Tag, ProfileAssignment] = {}
    for name in ROUTING_TAG_NAMES:
        tag, target, base = Tag(name), supplied.get(name), build_models.assignments[Tag(name)]
        if target is None:
            spec = pinned(build_models, base)
            default = ProfileAssignment(tag, spec, "build", False, _spec_location(spec, locations))
        elif isinstance(target, LocalRouteTarget):
            spec = ModelSpec(
                provider=Provider.LEMONADE, model=target.model, max_tokens=base.max_tokens,
            )
            default = ProfileAssignment(tag, spec, "deployment", False, "local")
        else:
            spec, error = _gateway_default(accounts, state, base, target)
            if former and spec.provider_name == former:
                spec = spec.model_copy(update={"provider_name": "amdoai"})
            default = ProfileAssignment(
                tag, spec, "deployment", False, _target_location(deployment, target), error,
            )
        defaults[tag] = default
        if spec.provider is Provider.CLOUD and spec.provider_name:
            locations.setdefault(spec.provider_name, default.location)
        if (override := _stored_spec(saved.get(name))) is not None:
            rows[tag] = ProfileAssignment(
                tag, override, "override", True, _spec_location(override, locations),
            )
        elif (wanted := pending.get(name)) is not None:
            rows[tag] = replace(
                default, source="override", overridden=True, pending_model=wanted,
                error=errors.get(name) or "Saved browser choice awaits validation.",
            )
        else:
            rows[tag] = default
    return defaults, rows, locations


def _install_runtime(
    settings: Settings, state: RoutingState, deployment: DeploymentProfile,
    defaults: Mapping[Tag, ProfileAssignment], rows: Mapping[Tag, ProfileAssignment],
    locations: Mapping[str, Location],
) -> None:
    from .assignments import apply_spec

    for row in rows.values():
        apply_spec(settings.models, row.tag, row.spec)
    settings.models._routing_runtime = RoutingRuntime(
        owner=settings, selected=state.selected, default_profile=deployment.default_profile,
        browser_imported=state.browser_imported, assignments=dict(rows), locations=dict(locations),
        defaults=dict(defaults),
    )


def _install_deployment_error(settings: Settings, state: RoutingState, message: str) -> None:
    runtime = settings.models._routing_runtime
    if runtime is not None:
        _replace_runtime(
            settings.models, runtime, deployment_error=message, selection_token=object(),
        )
        return
    rows = {
        Tag(name): ProfileAssignment(
            Tag(name), settings.models.assignments[Tag(name)], "build", False,
            _spec_location(settings.models.assignments[Tag(name)], {}),
        ) for name in ROUTING_TAG_NAMES
    }
    settings.models._routing_runtime = RoutingRuntime(
        owner=settings, selected=state.selected, default_profile="balanced",
        browser_imported=state.browser_imported, assignments=rows, locations={},
        deployment_error=message, defaults=rows,
    )


def _apply_profile(
    settings: Settings, conn: sqlite3.Connection, deployment: DeploymentProfile,
    profile: ProfileId | None, *, explicit: bool, seed_legacy: bool,
) -> list[ProfileAssignment]:
    if profile is not None and profile not in _PROFILE_IDS:
        raise ValueError("Unknown routing profile.")
    with _runtime_lock:
        with guard(conn), transaction(conn):
            repo = SettingsRepo(conn)
            state, exists = _state_from(repo, deployment.default_profile)
            legacy = repo.assignment_overrides()
            if seed_legacy and not exists:
                state.legacy_pending = bool(legacy)
                for tag, spec in legacy.items():
                    if tag in _PROFILE_TAGS:
                        saved = state.overrides.setdefault(state.selected, {})
                        saved[tag] = _normalise_legacy_override(settings, tag, spec)
            if profile is None:
                profile = state.selected
            state.selected = profile
            state.selection_explicit = state.selection_explicit or explicit
            if explicit and state.legacy_pending:
                state.legacy_pending = False
                repo.clear_assignment_overrides()
            defaults, rows, locations = _plan(conn, deployment, state)
            repo.set_routing_profiles(state.model_dump(mode="json"))
        _install_runtime(settings, state, deployment, defaults, rows, locations)
    return list(rows.values())


def activate_profile(
    settings: Settings, conn: sqlite3.Connection, profile: ProfileId, *, explicit: bool = True,
) -> list[ProfileAssignment]:
    deployment = deployment_with_routing()
    if deployment is None:
        raise ValueError("This installation has no deployment routing profiles.")
    return _apply_profile(settings, conn, deployment, profile, explicit=explicit, seed_legacy=False)


def hydrate_if_configured(settings: Settings, conn: sqlite3.Connection) -> tuple[bool, list[Tag]]:
    """Load a selected profile before the scheduler or CLI gets a router."""
    try:
        deployment = deployment_with_routing()
    except ProfileError:
        with _runtime_lock, guard(conn):
            state, exists = _state_from(SettingsRepo(conn), "balanced")
            if exists:
                _install_deployment_error(
                    settings, state,
                    "The deployment routing file is unreadable. Repair it and retry.",
                )
                return True, []
        return False, []
    if deployment is None:
        return False, []
    rows = _apply_profile(
        settings, conn, deployment, None, explicit=False, seed_legacy=True,
    )
    from .assignments import hydrate_embedding_host

    hydrate_embedding_host(settings, conn)
    return True, [row.tag for row in rows]


def refresh_from_disk(settings: Settings) -> bool:
    if not settings.db_path.exists():
        return False
    from ..storage.db import get_connection

    configured, _ = hydrate_if_configured(settings, get_connection(settings.db_path))
    return configured


def unavailable_assignment(spec: ModelSpec) -> bool:
    return spec.provider is Provider.CLOUD and spec.provider_name.startswith("cos-missing-")


def _signature(models: ModelSettings, spec: ModelSpec, base_url: str) -> str:
    from .catalogue import target_of

    return f"{spec.host or base_url}\x00{target_of(models, spec)}"


def ensure_ready(
    models: ModelSettings, tag: Tag, base_url: str, *, api_key: str | None = None,
    read_catalogue: CatalogueReader | None = None,
) -> ModelSpec:
    """Use a cached validation result before any deployment/database access."""
    if read_catalogue is not None:
        original_reader = read_catalogue

        def read_from_current_endpoint(url: str) -> tuple[str, dict[str, CatalogueEntry]]:
            nonlocal base_url
            base_url, catalogue = original_reader(url)
            return base_url, catalogue

        read_catalogue = read_from_current_endpoint

    for _attempt in range(3):
        with _runtime_lock:
            runtime = models._routing_runtime
            if runtime is None:
                return models.assignments[tag]
            if runtime.deployment_error:
                raise AssignmentRejected(runtime.deployment_error)
            row = runtime.assignments.get(tag)
            if row is None:
                return models.assignments[tag]
            if row.pending_model is not None:
                pending = row.pending_model
            else:
                pending = None
                if unavailable_assignment(row.spec):
                    raise AssignmentRejected(
                        row.error or (
                            "The selected gateway route is unavailable. "
                            "Verify its account and retry."
                        )
                    )
                signature = _signature(models, row.spec, base_url)
                if (tag, signature) in runtime.validated:
                    return row.spec
        if pending is not None:
            from ..storage.db import get_connection

            failure = resolve_pending_assignment(
                runtime.owner, get_connection(runtime.owner.db_path), runtime.selected,
                tag, base_url, api_key=api_key, read_catalogue=read_catalogue,
            )
            if failure is not None:
                with _runtime_lock:
                    current = models._routing_runtime
                    current_row = current.assignments.get(tag) if current is not None else None
                    if (
                        current is not None
                        and current.selection_token is runtime.selection_token
                        and current_row is not None
                        and current_row.pending_model == pending
                    ):
                        raise AssignmentRejected(failure)
            continue
        try:
            from .assignments import validate_spec

            adjusted = validate_spec(
                models, tag, row.spec, base_url, api_key=api_key, settings_context=runtime.owner,
                read_catalogue=read_catalogue,
            )
        except httpx.TransportError as exc:
            raise UpstreamError("lemonade", 0, "could not read the model catalogue") from exc
        except (AssignmentRejected, UpstreamError, ValueError) as exc:
            with _runtime_lock:
                current = models._routing_runtime
                if (
                    current is None
                    or current.selection_token is not runtime.selection_token
                    or current.assignments.get(tag) is not row
                ):
                    continue
                if isinstance(exc, AssignmentRejected):
                    rows = dict(current.assignments)
                    rows[tag] = replace(row, error=str(exc))
                    _replace_runtime(models, current, assignments=rows)
            raise
        with _runtime_lock:
            current = models._routing_runtime
            if (
                current is None
                or current.selection_token is not runtime.selection_token
                or current.assignments.get(tag) is not row
            ):
                continue
            signature = _signature(models, adjusted, base_url)
            rows = dict(current.assignments)
            rows[tag] = replace(row, spec=adjusted, error=None)
            models.assignments[tag] = adjusted
            _replace_runtime(
                models, current, assignments=rows,
                validated=current.validated | frozenset({(tag, signature)}),
            )
            return adjusted
    raise AssignmentRejected(
        "The routing selection changed during verification. Retry the request."
    )


def import_browser_preferences(
    settings: Settings, conn: sqlite3.Connection, selected: ProfileId,
    overrides: dict[str, dict[str, str]],
) -> list[ProfileAssignment]:
    """Atomically import browser-era preferences exactly once."""
    deployment = deployment_with_routing()
    if deployment is None:
        raise ValueError("This installation has no deployment routing profiles.")
    if selected not in _PROFILE_IDS:
        raise ValueError("Unknown routing profile.")
    imported = _profile_rows(overrides, "text")
    with _runtime_lock:
        with guard(conn), transaction(conn):
            repo = SettingsRepo(conn)
            state, _ = _state_from(repo, deployment.default_profile)
            if state.browser_imported:
                runtime = settings.models._routing_runtime
                if runtime is not None:
                    return list(runtime.assignments.values())
                defaults, rows, locations = _plan(conn, deployment, state)
            else:
                legacy = repo.assignment_overrides()
                stale = state.selection_explicit or (
                    not state.legacy_pending and any(state.overrides.values())
                )
                if state.legacy_pending and not stale:
                    for tag in legacy:
                        state.overrides.get(state.selected, {}).pop(tag, None)
                for profile, imported_rows in imported.items():
                    saved, pending = (
                        state.overrides.get(profile, {}),
                        state.pending.setdefault(profile, {}),
                    )
                    reset_tags = state.reset_intent.get(profile, set())
                    for tag, model in imported_rows.items():
                        if tag not in reset_tags and tag not in saved and tag not in pending:
                            pending[tag] = model
                owner = state.selected if stale else selected
                for tag, spec in legacy.items():
                    if (
                        tag in _PROFILE_TAGS
                        and tag not in state.reset_intent.get(owner, set())
                        and tag not in state.overrides.get(owner, {})
                    ):
                        state.overrides.setdefault(owner, {})[tag] = _normalise_legacy_override(
                            settings, tag, spec
                        )
                        state.pending.get(owner, {}).pop(tag, None)
                if not stale:
                    state.selected, state.selection_explicit = selected, True
                state.browser_imported = True
                state.legacy_pending = False
                state.reset_intent.clear()
                defaults, rows, locations = _plan(conn, deployment, state)
                repo.set_routing_profiles(state.model_dump(mode="json"))
                repo.clear_assignment_overrides()
        _install_runtime(settings, state, deployment, defaults, rows, locations)
    return list(rows.values())


def resolve_pending_assignment(
    settings: Settings, conn: sqlite3.Connection, profile: ProfileId, tag: Tag,
    base_url: str, *, api_key: str | None = None,
    read_catalogue: CatalogueReader | None = None,
) -> str | None:
    """Validate one browser choice via the same reassignment code as the UI."""
    runtime = active_routing_snapshot(settings.models)
    row = runtime.assignments.get(tag) if runtime and runtime.selected == profile else None
    wanted = row.pending_model if row else None
    if wanted is None:
        return None
    from .assignments import reassign

    try:
        reassign(
            conn, settings.models, base_url, tag, wanted,
            api_key=api_key, profile=profile, settings_context=settings,
            read_catalogue=read_catalogue,
        )
    except (CosError, httpx.HTTPError, ValueError) as exc:
        message = f"Saved browser choice could not be verified: {exc}"
        record_pending_error(
            conn, profile, tag.value, message, settings_context=settings, expected=wanted,
        )
        return message
    return None


def _settle_legacy(repo: SettingsRepo, state: RoutingState) -> None:
    state.selection_explicit = True
    if state.legacy_pending:
        state.legacy_pending = False
        repo.clear_assignment_overrides()


def store_profile_override(
    conn: sqlite3.Connection, profile: str, tag: str, spec: dict[str, Any], *,
    default_profile: ProfileName = "balanced",
) -> None:
    if profile not in _PROFILE_IDS or tag not in _PROFILE_TAGS:
        raise ValueError("Unknown routing profile assignment.")
    repo = SettingsRepo(conn)
    state, _ = _state_from(repo, default_profile)
    _settle_legacy(repo, state)
    state.overrides.setdefault(profile, {})[tag] = spec
    state.pending.get(profile, {}).pop(tag, None)
    state.pending_errors.get(profile, {}).pop(tag, None)
    repo.set_routing_profiles(state.model_dump(mode="json"))


def clear_profile_override(
    conn: sqlite3.Connection, profile: str, tag: str, *, default_profile: ProfileName = "balanced",
    reset_intent: bool = False,
) -> None:
    if profile not in _PROFILE_IDS or tag not in _PROFILE_TAGS:
        raise ValueError("Unknown routing profile assignment.")
    repo = SettingsRepo(conn)
    state, _ = _state_from(repo, default_profile)
    if reset_intent and not state.browser_imported:
        # A reset is an explicit profile choice, but only this job is dropped.
        # Unrelated flat seeds still need their one-time browser attribution.
        state.selection_explicit = True
        state.reset_intent.setdefault(profile, set()).add(tag)
        repo.clear_assignment_override(tag)
    else:
        _settle_legacy(repo, state)
    state.overrides.get(profile, {}).pop(tag, None)
    state.pending.get(profile, {}).pop(tag, None)
    state.pending_errors.get(profile, {}).pop(tag, None)
    repo.set_routing_profiles(state.model_dump(mode="json"))


def record_pending_error(
    conn: sqlite3.Connection, profile: str, tag: str, message: str, *,
    settings_context: Settings | None = None, expected: str | None = None,
) -> None:
    """Persist a pending failure and make the active snapshot show it."""
    if profile not in _PROFILE_IDS or tag not in _PROFILE_TAGS:
        raise ValueError("Unknown routing profile assignment.")
    with _runtime_lock, guard(conn), transaction(conn):
        runtime = settings_context.models._routing_runtime if settings_context else None
        default = runtime.default_profile if runtime else "balanced"
        repo = SettingsRepo(conn)
        state, _ = _state_from(repo, default)
        wanted = state.pending.get(profile, {}).get(tag)
        if wanted is None or (expected is not None and wanted != expected):
            return
        state.pending_errors.setdefault(profile, {})[tag] = message[:400]
        repo.set_routing_profiles(state.model_dump(mode="json"))
        if runtime is not None and settings_context is not None and runtime.selected == profile:
            model_tag = Tag(tag)
            row = runtime.assignments.get(model_tag)
            if row is not None and row.pending_model == wanted:
                rows = dict(runtime.assignments)
                rows[model_tag] = replace(row, error=message[:400])
                _replace_runtime(settings_context.models, runtime, assignments=rows)
