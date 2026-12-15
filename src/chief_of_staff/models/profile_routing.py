# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Apply read-only deployment routing defaults and persist only user choices.

The deployment file is deliberately never a settings store. It tells a build
which profile and model targets a distributor supplied. SQLite records the
selected profile, explicit per-profile choices and a one-time import from the
old browser-only profile picker.
"""

from __future__ import annotations

import sqlite3
import threading
from dataclasses import dataclass, field
from typing import Any, Literal, cast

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

ProfileId = Literal["private", "balanced", "turbo"]
Location = Literal["local", "cloud", "onprem"]
_PROFILE_IDS = frozenset(ROUTING_PROFILE_NAMES)
_PROFILE_TAGS = frozenset(ROUTING_TAG_NAMES)
_runtime_lock = threading.RLock()


@dataclass
class RoutingState:
    selected: ProfileId
    browser_imported: bool = False
    legacy_pending: bool = False
    selection_explicit: bool = False
    overrides: dict[str, dict[str, dict[str, Any]]] = field(default_factory=dict)
    pending: dict[str, dict[str, str]] = field(default_factory=dict)
    pending_errors: dict[str, dict[str, str]] = field(default_factory=dict)
    owners: dict[str, str] = field(default_factory=dict)

    def dump(self) -> dict[str, Any]:
        return {
            "selected": self.selected,
            "browser_imported": self.browser_imported,
            "legacy_pending": self.legacy_pending,
            "selection_explicit": self.selection_explicit,
            "overrides": self.overrides,
            "pending": self.pending,
            "pending_errors": self.pending_errors,
            "owners": self.owners,
        }


@dataclass(frozen=True)
class ProfileAssignment:
    tag: Tag
    spec: ModelSpec
    source: Literal["build", "deployment", "override"]
    overridden: bool
    location: Location
    error: str | None = None
    pending_model: str | None = None


def _attach_runtime(
    settings: Settings,
    state: RoutingState,
    assignments: list[ProfileAssignment],
    *,
    configuration_error: str = "",
) -> None:
    settings.models._routing_runtime = {
        "settings": settings,
        "selected": state.selected,
        "errors": {item.tag.value: item.error for item in assignments if item.error},
        "configuration_error": configuration_error,
        "validated": set(),
    }


def routing_errors(models: object) -> dict[str, str]:
    """Failures the status endpoint may report without touching Lemonade."""
    runtime = getattr(models, "_routing_runtime", {})
    errors = runtime.get("errors") if isinstance(runtime, dict) else None
    return dict(errors) if isinstance(errors, dict) else {}


def _profile(value: str, fallback: ProfileName) -> ProfileId:
    return value if value in _PROFILE_IDS else fallback  # type: ignore[return-value]


def _profile_map(value: object, *, strings: bool) -> dict[str, dict[str, Any]]:
    if not isinstance(value, dict):
        return {}
    result: dict[str, dict[str, Any]] = {}
    for profile, rows in value.items():
        if profile not in _PROFILE_IDS or not isinstance(rows, dict):
            continue
        clean: dict[str, Any] = {}
        for tag, candidate in rows.items():
            if tag not in _PROFILE_TAGS:
                continue
            if strings and isinstance(candidate, str) and candidate:
                clean[tag] = candidate
            elif not strings and isinstance(candidate, dict):
                clean[tag] = dict(candidate)
        if clean:
            result[str(profile)] = clean
    return result


def _owners(value: object) -> dict[str, str]:
    if not isinstance(value, dict):
        return {}
    return {
        str(key): account
        for key, account in value.items()
        if isinstance(account, str) and account
    }


def _state_from(repo: SettingsRepo, default: ProfileName) -> tuple[RoutingState, bool]:
    raw = repo.routing_profiles()
    if not raw:
        return RoutingState(selected=default), False
    selected = raw.get("selected")
    state = RoutingState(
        selected=_profile(selected, default) if isinstance(selected, str) else default,
        browser_imported=raw.get("browser_imported") is True,
        legacy_pending=raw.get("legacy_pending") is True,
        selection_explicit=raw.get("selection_explicit") is True,
        overrides=_profile_map(raw.get("overrides"), strings=False),
        pending=_profile_map(raw.get("pending"), strings=True),
        pending_errors=_profile_map(raw.get("pending_errors"), strings=True),
        owners=_owners(raw.get("owners")),
    )
    return state, True


def routing_state(conn: sqlite3.Connection, default: ProfileName = "balanced") -> RoutingState:
    """Read profile-local state without changing the deployment or live settings."""
    with guard(conn):
        return _state_from(SettingsRepo(conn), default)[0]


def deployment_with_routing() -> DeploymentProfile | None:
    """The optional deployment routing table, if this install supplied one."""
    profile = load_deployment()
    return profile if profile.routing_enabled else None


def _target_key(target: GatewayRouteTarget) -> str:
    # Every named route on a connection shares one verified credential. Pin
    # that account before resolving any route so an unused route cannot later
    # drift to a sibling account after the original disappears.
    return target.connection_id


def _local_spec(base: ModelSpec, target: LocalRouteTarget) -> ModelSpec:
    return ModelSpec(
        provider=Provider.LEMONADE,
        model=target.model,
        max_tokens=base.max_tokens,
    )


def _unavailable_spec(base: ModelSpec, target: GatewayRouteTarget) -> ModelSpec:
    route = f"-{target.route}" if target.route else ""
    return ModelSpec(
        provider=Provider.CLOUD,
        model=target.model,
        max_tokens=base.max_tokens,
        budget_param="max_completion_tokens",
        provider_name=f"cos-missing-{target.connection_id}{route}",
        wire_format=WireFormat.OPENAI,
    )


def _gateway_spec(
    accounts: list[tuple[ConnectionSpec, ConnectionAccount]],
    state: RoutingState,
    base: ModelSpec,
    target: GatewayRouteTarget,
    *,
    location: Location,
    pin_owner: bool,
) -> tuple[ModelSpec, Location, str | None]:
    """Resolve a declaration only through its original verified account.

    A connection can contain several personal accounts. Choosing a sibling
    after its original account is removed can bill or expose work through the
    wrong tenant, so a first unambiguous account is persisted and never
    silently replaced.
    """
    from .configured_gateways import provider_name

    candidates = [
        (spec, account)
        for spec, account in accounts
        if spec.id == target.connection_id and account.usable(spec)
    ]
    key = _target_key(target)
    owner = state.owners.get(key)
    if owner:
        candidates = [row for row in candidates if row[1].id == owner]
        if not candidates:
            return (
                _unavailable_spec(base, target),
                location,
                "The originally selected gateway account is unavailable.",
            )
    elif len(candidates) != 1:
        reason = "No verified gateway account is available." if not candidates else (
            "More than one gateway account matches this deployment default."
        )
        return _unavailable_spec(base, target), location, reason

    spec, account = candidates[0]
    if target.route is not None and target.route not in spec.routes:
        return (
            _unavailable_spec(base, target),
            location,
            "The declared gateway route is unavailable.",
        )
    if pin_owner:
        state.owners[key] = account.id
    return (
        ModelSpec(
            provider=Provider.CLOUD,
            model=target.model,
            max_tokens=base.max_tokens,
            budget_param="max_completion_tokens",
            provider_name=provider_name(account, target.route),
            wire_format=WireFormat.OPENAI,
        ),
        location,
        None,
    )


def _declared_location(
    deployment: DeploymentProfile, target: GatewayRouteTarget,
) -> Location:
    """Physical route location remains knowable when its account is not."""
    connection: ConnectionSpec | None = next(
        (item for item in deployment.connections if item.id == target.connection_id),
        None,
    )
    if connection is None:
        # DeploymentProfile validates this cross-reference at load time. This
        # guard is still useful if a caller constructed one outside validation.
        return "cloud"
    return connection.route_location(target.route)


def _stored_spec(value: dict[str, Any]) -> ModelSpec | None:
    try:
        spec = ModelSpec.model_validate(value)
    except ValueError:
        return None
    if spec.provider is Provider.CLOUD and not spec.provider_name:
        return None
    return spec


def _normalise_legacy_override(
    settings: Settings, tag: str, value: dict[str, Any],
) -> dict[str, Any]:
    """Retain an old host-only cloud choice while moving it into a profile.

    Pre-profile builds stored a cloud host override with no provider identity.
    ``assignments.hydrate`` intentionally applies that host to the current
    default rather than letting it point at an arbitrary global provider. A
    profile override must be self-contained, so pin that same current spec
    before saving it under the selected profile.
    """
    try:
        legacy = ModelSpec.model_validate(value)
        model_tag = Tag(tag)
    except ValueError:
        return value
    if (
        legacy.provider is Provider.CLOUD
        and not legacy.provider_name
        and legacy.host
    ):
        from .assignments import pinned

        current = settings.models.assignments[model_tag].model_copy(
            update={"host": legacy.host}
        )
        return pinned(settings.models, current).model_dump(mode="json")
    return value


def _plan(
    settings: Settings,
    conn: sqlite3.Connection,
    deployment: DeploymentProfile,
    state: RoutingState,
    profile: ProfileId,
    *,
    pin_owners: bool,
) -> list[ProfileAssignment]:
    from ..config import load_settings
    from .assignments import pinned
    from .configured_gateways import verified_accounts

    defaults = getattr(deployment.effective_routing_profiles, profile)
    build_models = load_settings().models
    build_defaults = build_models.assignments
    accounts = verified_accounts(conn)
    assignments: list[ProfileAssignment] = []
    for name in ROUTING_TAG_NAMES:
        tag = Tag(name)
        saved = state.overrides.get(profile, {}).get(name)
        pending = state.pending.get(profile, {}).get(name)
        pending_error = state.pending_errors.get(profile, {}).get(name)
        spec = _stored_spec(saved) if saved is not None else None
        if spec is not None:
            assignments.append(
                ProfileAssignment(
                    tag, spec, "override", True,
                    "local" if spec.provider is Provider.LEMONADE else "cloud",
                )
            )
            continue
        target = defaults.assignments().get(name)
        if target is None:
            inherited = pinned(build_models, build_defaults[tag])
            assignments.append(
                ProfileAssignment(
                    tag,
                    inherited,
                    "override" if pending else "build",
                    saved is not None or pending is not None,
                    "local" if inherited.provider is Provider.LEMONADE else "cloud",
                    pending_error
                    or ("Saved browser choice awaits validation." if pending else None),
                    pending,
                )
            )
        elif isinstance(target, LocalRouteTarget):
            assignments.append(
                ProfileAssignment(
                    tag,
                    _local_spec(build_defaults[tag], target),
                    "override" if pending else "deployment",
                    pending is not None,
                    "local",
                    pending_error
                    or ("Saved browser choice awaits validation." if pending else None),
                    pending,
                )
            )
        else:
            spec, location, error = _gateway_spec(
                accounts,
                state,
                build_defaults[tag],
                target,
                location=_declared_location(deployment, target),
                pin_owner=pin_owners,
            )
            assignments.append(
                ProfileAssignment(
                    tag,
                    spec,
                    "override" if pending else "deployment",
                    pending is not None,
                    location,
                    pending_error
                    or error
                    or ("Saved browser choice awaits validation." if pending else None),
                    pending,
                )
            )
    return assignments


def plan_profile(
    settings: Settings,
    conn: sqlite3.Connection,
    profile: ProfileId,
    *,
    pin_owners: bool,
) -> list[ProfileAssignment]:
    """Describe a profile before mutating any live assignments."""
    deployment = deployment_with_routing()
    if deployment is None:
        raise ValueError("This installation has no deployment routing profiles.")
    with guard(conn):
        repo = SettingsRepo(conn)
        state, _ = _state_from(repo, deployment.default_profile)
        assignments = _plan(settings, conn, deployment, state, profile, pin_owners=pin_owners)
        if pin_owners:
            repo.set_routing_profiles(state.dump())
    return assignments


def activate_profile(
    settings: Settings, conn: sqlite3.Connection, profile: ProfileId, *, explicit: bool = True
) -> list[ProfileAssignment]:
    """Switch the running scheduler and router to one persisted profile."""
    deployment = deployment_with_routing()
    if deployment is None:
        raise ValueError("This installation has no deployment routing profiles.")
    from .assignments import apply_spec

    with _runtime_lock:
        with guard(conn), transaction(conn):
            repo = SettingsRepo(conn)
            state, _ = _state_from(repo, deployment.default_profile)
            state.selected = profile
            state.selection_explicit = state.selection_explicit or explicit
            if explicit and state.legacy_pending:
                # Headless upgrades already seeded their flat choices into
                # the initial profile. A manual switch confirms that owner.
                state.legacy_pending = False
                repo.clear_assignment_overrides()
            plan = _plan(settings, conn, deployment, state, profile, pin_owners=True)
            repo.set_routing_profiles(state.dump())
        for assignment in plan:
            apply_spec(settings.models, assignment.tag, assignment.spec)
        _attach_runtime(settings, state, plan)
    return plan


def hydrate_if_configured(settings: Settings, conn: sqlite3.Connection) -> tuple[bool, list[Tag]]:
    """Load a selected profile before the scheduler or CLI gets a router."""
    with _runtime_lock, guard(conn):
        try:
            deployment = deployment_with_routing()
        except ProfileError:
            # An install that already selected a deployment profile must never
            # quietly fall back to build defaults because that file became unreadable.
            state, exists = _state_from(SettingsRepo(conn), "balanced")
            if exists:
                _attach_runtime(
                    settings,
                    state,
                    [],
                    configuration_error=(
                        "The deployment routing file is unreadable. Repair it and retry."
                    ),
                )
                return True, []
            return False, []
        if deployment is None:
            return False, []
        repo = SettingsRepo(conn)
        state, exists = _state_from(repo, deployment.default_profile)
        legacy = repo.assignment_overrides()
        if not exists:
            state.legacy_pending = bool(legacy)
            for name, value in legacy.items():
                if name in _PROFILE_TAGS:
                    state.overrides.setdefault(state.selected, {})[name] = (
                        _normalise_legacy_override(settings, name, value)
                    )
            repo.set_routing_profiles(state.dump())
        # Supplied defaults apply to untouched jobs even when this user has
        # never opened the desktop and has no browser preferences to import.
        plan = activate_profile(settings, conn, state.selected, explicit=False)
        from .assignments import hydrate_embedding_host

        hydrate_embedding_host(settings, conn)
        return True, [assignment.tag for assignment in plan]


def refresh_from_disk(settings: Settings) -> bool:
    """Re-resolve active defaults after a verified gateway account changes."""
    if not settings.db_path.exists():
        return False
    from ..storage.db import get_connection

    configured, _ = hydrate_if_configured(settings, get_connection(settings.db_path))
    return configured


def unavailable_assignment(spec: ModelSpec) -> bool:
    """Whether this spec intentionally prevents a fallback to another model."""
    return spec.provider is Provider.CLOUD and spec.provider_name.startswith("cos-missing-")


def routing_lock() -> threading.RLock:
    """Serialize short in-process changes to profile state and assignments."""
    return _runtime_lock


def _validate_ready_spec(
    spec: ModelSpec, tag: Tag, endpoint: str, target: str,
    owner: Settings | None, api_key: str | None,
) -> ModelSpec:
    """Validate a captured assignment without holding the routing lock."""
    from .assignments import (
        ProviderUnavailable,
        _reject_unassignable,
        choices,
        probe_tool_support,
    )

    catalogue = choices(endpoint, api_key=api_key)
    if not catalogue:
        raise UpstreamError("lemonade", 0, "could not read the model catalogue")
    try:
        entry = _reject_unassignable(
            target, catalogue.get(target), catalogue, base_url=endpoint, api_key=api_key
        )
    except ProviderUnavailable as unavailable:
        if owner is None:
            raise
        from .configured_gateways import reconcile

        outcomes = reconcile(endpoint, owner, api_key, 5.0, only=(unavailable.provider,))
        if not any(row.provider == unavailable.provider and row.usable for row in outcomes):
            raise
        catalogue = choices(endpoint, api_key=api_key)
        entry = _reject_unassignable(
            target, catalogue.get(target), catalogue, base_url=endpoint, api_key=api_key
        )
    if spec.provider is Provider.LEMONADE and entry.placement != "local":
        raise AssignmentRejected(
            f"{target!r} is served by a gateway and cannot satisfy a local deployment default."
        )
    if spec.provider is Provider.CLOUD and entry.provider_name != spec.provider_name:
        raise AssignmentRejected(
            f"{target!r} is not served by the verified gateway route selected for this job."
        )
    if tag is Tag.CHAT and entry.placement == "cloud":
        return spec.model_copy(update=probe_tool_support(endpoint, spec, target, api_key=api_key))
    return spec


def ensure_ready(
    models: ModelSettings,
    tag: Tag,
    base_url: str,
    *,
    api_key: str | None = None,
) -> ModelSpec:
    """Return a validated assignment snapshot for one request.

    Catalogue reads and Chat probes run outside the state lock. If a user
    changes the profile while they run, their result cannot overwrite the
    newer choice. Callers use the returned spec throughout their request.
    """
    from ..storage.db import get_connection
    from .catalogue import target_of

    for _attempt in range(3):
        with _runtime_lock:
            runtime = models._routing_runtime
            if not runtime:
                return models.assignments[tag]
            configuration_error = runtime.get("configuration_error")
            if isinstance(configuration_error, str) and configuration_error:
                raise AssignmentRejected(configuration_error)
            owner_value = runtime.get("settings")
            owner = owner_value if isinstance(owner_value, Settings) else None
            selected = runtime.get("selected")

        # Imported choices also use live validation and must leave other
        # profile operations responsive while the model service answers.
        if owner is not None and isinstance(selected, str) and selected in _PROFILE_IDS:
            pending_error = resolve_pending_assignment(
                owner, get_connection(owner.db_path), cast(ProfileId, selected),
                tag, base_url, api_key=api_key,
            )
            with _runtime_lock:
                if models._routing_runtime is not runtime:
                    continue
                if pending_error is not None:
                    raise AssignmentRejected(pending_error)

        with _runtime_lock:
            if models._routing_runtime is not runtime:
                continue
            errors = runtime.setdefault("errors", {})
            spec = models.assignments[tag]
            if (isinstance(errors, dict) and tag.value in errors) or unavailable_assignment(spec):
                if owner is not None:
                    refresh_from_disk(owner)
                    runtime = models._routing_runtime
                    errors = runtime.get("errors", {})
                    spec = models.assignments[tag]
                message = errors.get(tag.value) if isinstance(errors, dict) else None
                if isinstance(message, str) and message:
                    raise AssignmentRejected(message)
                if unavailable_assignment(spec):
                    raise AssignmentRejected(
                        "The selected gateway route is unavailable. Verify its account and retry."
                    )
            endpoint = spec.host or base_url
            target = target_of(models, spec)
            signature = f"{tag.value}\x00{endpoint}\x00{target}"
            validated = runtime.setdefault("validated", set())
            if isinstance(validated, set) and signature in validated:
                return spec
        try:
            adjusted = _validate_ready_spec(spec, tag, endpoint, target, owner, api_key)
        except (AssignmentRejected, UpstreamError, ValueError) as exc:
            with _runtime_lock:
                if models._routing_runtime is not runtime or models.assignments[tag] != spec:
                    continue
                if isinstance(errors, dict):
                    errors[tag.value] = str(exc)
            raise
        with _runtime_lock:
            if models._routing_runtime is not runtime or models.assignments[tag] != spec:
                continue
            models.assignments[tag] = adjusted
            if isinstance(validated, set):
                validated.add(signature)
            if isinstance(errors, dict):
                errors.pop(tag.value, None)
            return adjusted
    raise AssignmentRejected(
        "The routing selection changed during verification. Retry the request."
    )


def import_browser_preferences(
    settings: Settings,
    conn: sqlite3.Connection,
    selected: ProfileId,
    overrides: dict[str, dict[str, str]],
) -> list[ProfileAssignment]:
    """One-way import of the former browser-only profile state.

    Imported target strings stay pending until that profile is activated and
    the normal assignment path can verify each one. Existing flat ModelSpecs
    are already verified user choices, so they move directly to the imported
    selected profile.
    """
    deployment = deployment_with_routing()
    if deployment is None:
        raise ValueError("This installation has no deployment routing profiles.")
    imported = _profile_map(overrides, strings=True)
    with _runtime_lock:
        with guard(conn), transaction(conn):
            repo = SettingsRepo(conn)
            state, _ = _state_from(repo, deployment.default_profile)
            if state.browser_imported:
                return plan_profile(settings, conn, state.selected, pin_owners=False)
            legacy = repo.assignment_overrides()
            stale = state.selection_explicit or (
                not state.legacy_pending and any(state.overrides.values())
            )
            if state.legacy_pending and not stale:
                # The browser can identify which old profile owned the flat
                # active choices. Move only automatic upgrade seeds; explicit
                # edits/switches have already confirmed their profile owner.
                for tag in legacy:
                    state.overrides.get(state.selected, {}).pop(tag, None)
            for profile, rows in imported.items():
                pending = state.pending.setdefault(profile, {})
                saved = state.overrides.get(profile, {})
                for tag, name in rows.items():
                    if tag not in saved and tag not in pending:
                        pending[tag] = str(name)
            owner = state.selected if stale else selected
            for tag, spec in legacy.items():
                if tag in _PROFILE_TAGS and tag not in state.overrides.get(owner, {}):
                    state.overrides.setdefault(owner, {})[tag] = _normalise_legacy_override(
                        settings, tag, spec
                    )
                    state.pending.get(owner, {}).pop(tag, None)
            if not stale:
                state.selected = selected
                state.selection_explicit = True
            state.browser_imported = True
            state.legacy_pending = False
            repo.set_routing_profiles(state.dump())
            repo.clear_assignment_overrides()
        state = routing_state(conn, deployment.default_profile)
        return activate_profile(settings, conn, state.selected)


def pending_models(conn: sqlite3.Connection, profile: ProfileId) -> dict[str, str]:
    deployment = deployment_with_routing()
    if deployment is None:
        return {}
    state = routing_state(conn, deployment.default_profile)
    return dict(state.pending.get(profile, {}))


def resolve_pending_assignment(
    settings: Settings,
    conn: sqlite3.Connection,
    profile: ProfileId,
    tag: Tag,
    base_url: str,
    *,
    api_key: str | None = None,
) -> str | None:
    """Validate one imported browser choice when its profile becomes active.

    Until this succeeds the inherited/deployment assignment remains only a
    display fallback; callers must fail closed rather than dispatch it. The
    normal reassignment path owns catalogue validation, tool probing, cache
    mutation and persistence, so this bridge deliberately does not duplicate
    any of those rules.
    """
    wanted = pending_models(conn, profile).get(tag.value)
    if wanted is None:
        return None
    from .assignments import ProviderUnavailable, reassign

    try:
        try:
            reassign(
                conn, settings.models, base_url, tag, wanted, api_key=api_key, profile=profile
            )
        except ProviderUnavailable as unavailable:
            from ..auth.secrets import SecretStore
            from .configured_gateways import reconcile

            repaired = reconcile(
                base_url,
                settings,
                SecretStore().get("lemonade.api_key"),
                5.0,
                only=(unavailable.provider,),
            )
            if not any(
                outcome.provider == unavailable.provider and outcome.usable
                for outcome in repaired
            ):
                raise
            reassign(
                conn, settings.models, base_url, tag, wanted, api_key=api_key, profile=profile
            )
    except (CosError, ValueError) as exc:
        message = f"Saved browser choice could not be verified: {exc}"
        with _runtime_lock:
            record_pending_error(conn, profile, tag.value, message)
            runtime = settings.models._routing_runtime
            errors = runtime.get("errors")
            if (
                runtime.get("selected") == profile
                and pending_models(conn, profile).get(tag.value) == wanted
                and isinstance(errors, dict)
            ):
                errors[tag.value] = message
        return message
    return None


def profile_default(
    settings: Settings, conn: sqlite3.Connection, profile: ProfileId, tag: Tag
) -> ModelSpec:
    """The supplied/build default after removing only this profile's choice."""
    deployment = deployment_with_routing()
    if deployment is None:
        raise ValueError("This installation has no deployment routing profiles.")
    state, _ = _state_from(SettingsRepo(conn), deployment.default_profile)
    state.overrides.get(profile, {}).pop(tag.value, None)
    state.pending.get(profile, {}).pop(tag.value, None)
    state.pending_errors.get(profile, {}).pop(tag.value, None)
    return next(
        assignment.spec
        for assignment in _plan(settings, conn, deployment, state, profile, pin_owners=False)
        if assignment.tag is tag
    )


def store_profile_override(
    conn: sqlite3.Connection, profile: str, tag: str, spec: dict[str, Any],
) -> None:
    deployment = deployment_with_routing()
    if deployment is None:
        raise ValueError("This installation has no deployment routing profiles.")
    if profile not in _PROFILE_IDS:
        raise ValueError("Unknown routing profile.")
    repo = SettingsRepo(conn)
    state, _ = _state_from(repo, deployment.default_profile)
    state.selection_explicit = True
    if state.legacy_pending:
        state.legacy_pending = False
        repo.clear_assignment_overrides()
    state.overrides.setdefault(profile, {})[tag] = spec
    state.pending.get(profile, {}).pop(tag, None)
    state.pending_errors.get(profile, {}).pop(tag, None)
    repo.set_routing_profiles(state.dump())


def clear_profile_override(conn: sqlite3.Connection, profile: str, tag: str) -> None:
    deployment = deployment_with_routing()
    if deployment is None:
        raise ValueError("This installation has no deployment routing profiles.")
    if profile not in _PROFILE_IDS:
        raise ValueError("Unknown routing profile.")
    repo = SettingsRepo(conn)
    state, _ = _state_from(repo, deployment.default_profile)
    state.selection_explicit = True
    if state.legacy_pending:
        state.legacy_pending = False
        repo.clear_assignment_overrides()
    state.overrides.get(profile, {}).pop(tag, None)
    state.pending.get(profile, {}).pop(tag, None)
    state.pending_errors.get(profile, {}).pop(tag, None)
    repo.set_routing_profiles(state.dump())


def record_pending_error(conn: sqlite3.Connection, profile: str, tag: str, message: str) -> None:
    """Keep a rejected browser-era target visible until the user retries it."""
    deployment = deployment_with_routing()
    if deployment is None:
        raise ValueError("This installation has no deployment routing profiles.")
    if profile not in _PROFILE_IDS or tag not in _PROFILE_TAGS:
        raise ValueError("Unknown routing profile assignment.")
    with _runtime_lock, guard(conn), transaction(conn):
        repo = SettingsRepo(conn)
        state, _ = _state_from(repo, deployment.default_profile)
        if tag in state.pending.get(profile, {}):
            state.pending_errors.setdefault(profile, {})[tag] = message[:400]
            repo.set_routing_profiles(state.dump())
