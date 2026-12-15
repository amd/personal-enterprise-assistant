# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Which model is assigned to each task, and which one actually ran.

Those are two different facts, and the whole value of this route is showing
them side by side. The assignment comes from config and is never in doubt.
What *ran* is read back from the last completion's own response -- see
``models/router.py``'s docstring for why that is now the same thing as "what
was assigned": a direct call either reaches the model named or fails loudly,
so by the time anything is recorded, assignment and dispatch already agree.

There used to be a third fact here -- "installed", read back from a Lemonade
policy -- which was the drift check for hard constraint #16: changing a tag's
model in config could appear to work while every real call kept landing on
the old one, because nothing had installed the new policy. Direct dispatch
removed the thing that could drift, so this route no longer asks Lemonade
what it has "installed"; there is nothing it could disagree with.

Two layers remain, each allowed to be absent without taking the other down:

* **configured** -- ``ModelSettings.assignments``. Always available.
* **last used** -- the ``model_routes`` row the last call for this tag wrote.
* **available** -- what a tag could be moved *to*. Separate from the above
  because the set of assigned models is not the set of choosable ones: six
  tags on two models made the UI's picker two items long while Lemonade held
  eight. Lemonade's catalogue is local-only for models it executes itself, so
  cloud entries are merged in from config -- see ``_available`` for why that
  half is still narrower than we would like.

``PUT /models/{tag}`` is the one write. It still refuses when Lemonade is
unreachable, even though reads degrade: a read that cannot ask the sidecar
loses a column, but a write that cannot confirm the model is actually
assignable would store a choice nothing has checked.

The Lemonade read is over HTTP, and this route is rendered on the main view, so
an unreachable sidecar must degrade the panel to configured-only rather than
fail it. Note that ``deps.lemonade_base_url`` signals that case by *raising a
503*, which would otherwise become this route's status code -- so it is caught
here rather than allowed to propagate. Same reasoning as
``scheduler/jobs._router`` returning ``None``: a model outage costs detail, not
the page.
"""

from __future__ import annotations

import sqlite3
from typing import Any, cast

import httpx
from fastapi import APIRouter, HTTPException, status

from ...config import ModelSpec, Provider, Settings, Tag
from ...errors import AssignmentRejected, CosError
from ...models.catalogue import target_for, target_of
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


def _repair_provider_once(
    settings: Config,
    base_url: str,
    provider: str,
    lemonade_key: str | None,
) -> bool:
    """Restore one unavailable provider from its original verified account.

    ``configured_gateways.routes`` binds aliases to their first verified
    owner.  Its targeted reconcile path keeps that binding, so a provider
    whose owner was disconnected cannot be silently replaced by a sibling.
    """
    from ...models.configured_gateways import reconcile

    outcomes = reconcile(
        base_url, settings, lemonade_key, 5.0, only=(provider,)
    )
    return any(outcome.provider == provider and outcome.usable for outcome in outcomes)


def _live_catalogue(settings: Settings) -> list[Any] | None:
    """Read selectable entries once for a status response, without probes."""
    from ...auth.secrets import SecretStore
    from ...models.catalogue import available_models
    from ..deps import lemonade_base_url

    try:
        entries = available_models(
            lemonade_base_url(), api_key=SecretStore().get("lemonade.api_key")
        )
    except (HTTPException, httpx.HTTPError, CosError, ValueError):
        return None
    # ``available_models`` returns an empty list for an unreadable sidecar as
    # well as an empty catalogue. Do not label every selected model missing in
    # that ambiguous case; a nonempty catalogue is affirmative evidence.
    return entries or None


def _available_from_entries(
    settings: Settings, entries: list[Any] | None,
) -> list[dict[str, Any]]:
    """Every model a tag could be moved to, local and cloud together.

    ``model`` is the *registry* name -- already namespaced for a cloud model,
    so it is the same string as a row's ``target`` and the same string a call
    dispatches to. That identity is what makes the picker's value and the
    write endpoint's argument the same thing; before it, the picker compared a
    bare ``gpt-6-sol`` against a catalogue entry called ``amdoai.gpt-6-sol``
    and never marked a cloud tag's current model as selected.

    Two sources still, but the split has moved. Lemonade's catalogue used to
    hold only local models; on this build it holds cloud ones too, with the
    provider that discovered them. What it cannot hold is a model belonging to
    a provider whose key this install has but that Lemonade has not
    discovered -- so config's own assignments are merged in as a floor,
    guaranteeing the picker always contains the model a tag is on. Without
    that a row could display a blank selection.

    Ordered here rather than in the UI: local first, then cloud, alphabetical
    within each. Every consumer wants the same order -- the picker, the docs
    page, anything reading `/models/available` from a terminal -- so sorting
    once at the source means none of them re-implements it, and a second
    consumer cannot quietly disagree with the first about what the order is.
    """
    from ...models.configured_gateways import provider_locations
    from ...storage.db import get_connection

    try:
        locations = provider_locations(get_connection(settings.db_path))
    except (OSError, RuntimeError, ValueError, sqlite3.Error):
        locations = {}

    rows = [
        {
            "model": entry.name,
            "placement": entry.placement,
            "location": (
                "local"
                if entry.placement == "local"
                else locations.get(entry.provider_name, "cloud")
            ),
            "recipe": entry.recipe,
            "downloaded": entry.downloaded,
        }
        for entry in entries
    ] if entries is not None else []
    seen = {row["model"] for row in rows}
    for tag in Tag:
        target = target_for(settings.models, tag)
        if target in seen:
            continue
        seen.add(target)
        rows.append(
            {
                "model": target,
                "placement": (
                    "local"
                    if settings.models.assignments[tag].provider is Provider.LEMONADE
                    else "cloud"
                ),
                "location": (
                    "local"
                    if settings.models.assignments[tag].provider is Provider.LEMONADE
                    else locations.get(
                        settings.models.assignments[tag].provider_name, "cloud"
                    )
                ),
                # Lemonade's word for how a local model is executed; a model
                # reached through the gateway is not executed by us at all.
                "recipe": "",
                "downloaded": True,
            }
        )
    # Local sorts before cloud because that is the order of preference the
    # product actually has: a local model costs nothing and leaks nothing.
    return sorted(
        rows, key=lambda row: (row["placement"] != "local", row["model"].lower())
    )


def _available(settings: Settings) -> list[dict[str, Any]]:
    return _available_from_entries(settings, _live_catalogue(settings))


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


def _locations(conn: sqlite3.Connection) -> dict[str, str]:
    """Known physical gateway locations, without probing a model service."""
    from ...models.configured_gateways import provider_locations

    try:
        return dict(provider_locations(conn))
    except (OSError, RuntimeError, ValueError, sqlite3.Error):
        return {}


def _assignment_row(
    settings: Settings,
    tag: Tag,
    spec: ModelSpec,
    *,
    last_used: RouteUse | None,
    overridden: bool,
    source: str,
    locations: dict[str, str],
    error: str | None = None,
    pending_model: str | None = None,
    location: str | None = None,
) -> dict[str, Any]:
    """One assignment view, including profile-only state when present."""
    if spec.provider is Provider.LEMONADE:
        resolved_location = "local"
    else:
        # A stored profile override may target a declared named route. Its
        # model spec is intentionally independent of deployment defaults, so
        # recover the physical location from its verified provider identity.
        provider = spec.provider_name or settings.models.cloud_provider_name
        resolved_location = locations.get(provider, location or "cloud")
    return {
        "tag": tag.value,
        "model": spec.model,
        "target": target_of(settings.models, spec),
        "placement": "local" if spec.provider is Provider.LEMONADE else "cloud",
        "location": resolved_location,
        "last_used": _last_used(last_used),
        "overridden": overridden,
        "source": source,
        "error": error,
        "pending_model": pending_model,
    }


def _routing_status(
    conn: sqlite3.Connection,
    settings: Settings,
    recorded: dict[str, RouteUse],
    live_targets: set[str] | None,
) -> tuple[dict[str, Any] | None, list[dict[str, Any]] | None]:
    """Profile rows are a local-state snapshot and never run probes."""
    from ...deployment import ProfileError
    from ...models.profile_routing import (
        deployment_with_routing,
        plan_profile,
        routing_errors,
        routing_state,
    )

    try:
        deployment = deployment_with_routing()
    except ProfileError:
        # Startup has already attached the actionable configuration error to a
        # previously configured runtime. Do not reinterpret it as no routing.
        runtime = settings.models._routing_runtime
        selected = runtime.get("selected") if isinstance(runtime, dict) else None
        if isinstance(selected, str):
            return (
                {
                    "enabled": True,
                    "selected": selected,
                    "default_profile": "balanced",
                    "browser_imported": False,
                    "profiles": {},
                },
                None,
            )
        return None, None
    if deployment is None:
        return None, None

    state = routing_state(conn, deployment.default_profile)
    locations = _locations(conn)
    current_errors = routing_errors(settings.models)
    profiles: dict[str, dict[str, list[dict[str, Any]]]] = {}
    active_rows: list[dict[str, Any]] | None = None
    for profile in ("private", "balanced", "turbo"):
        plan = plan_profile(settings, conn, profile, pin_owners=False)
        rows = [
            _assignment_row(
                settings,
                assignment.tag,
                assignment.spec,
                last_used=(
                    recorded.get(assignment.tag.value)
                    if profile == state.selected and not state.legacy_pending
                    else None
                ),
                overridden=assignment.overridden,
                source=assignment.source,
                locations=locations,
                error=_row_error(
                    assignment.error,
                    (
                        current_errors.get(assignment.tag.value)
                        if profile == state.selected
                        else None
                    ),
                    target_of(settings.models, assignment.spec),
                    live_targets,
                ),
                pending_model=assignment.pending_model,
                location=assignment.location,
            )
            for assignment in plan
        ]
        profiles[profile] = {"assignments": rows}
        if profile == state.selected and not state.legacy_pending:
            active_rows = rows
    return (
        {
            "enabled": True,
            "selected": state.selected,
            "default_profile": deployment.default_profile,
            "browser_imported": state.browser_imported,
            "profiles": profiles,
        },
        active_rows,
    )


def _row_error(
    declared: str | None,
    runtime: str | None,
    target: str,
    live_targets: set[str] | None,
) -> str | None:
    """Keep a deployment/account error ahead of a catalogue availability hint."""
    if runtime:
        return runtime
    if declared:
        return declared
    if live_targets is not None and target not in live_targets:
        return f"{target!r} is not currently available from Lemonade."
    return None


@router.get("/models", response_model=ModelStatus)
def list_models(conn: Db, settings: Config) -> dict[str, Any]:
    from ...storage.model_routes_repo import ModelRoutesRepo
    from ...storage.settings_repo import SettingsRepo

    models = settings.models
    recorded = ModelRoutesRepo(conn).latest()
    stored = SettingsRepo(conn).assignment_overrides()
    catalogue = _live_catalogue(settings)
    live_targets = {entry.name for entry in catalogue} if catalogue is not None else None
    routing, assignments = _routing_status(conn, settings, recorded, live_targets)
    if assignments is None:
        locations = _locations(conn)
        from ...models.profile_routing import routing_errors

        errors = routing_errors(models)
        assignments = [
            _assignment_row(
                settings,
                tag,
                models.assignments[tag],
                last_used=recorded.get(tag.value),
                overridden=tag.value in stored,
                source="override" if tag.value in stored else "build",
                locations=locations,
                error=_row_error(
                    None,
                    errors.get(tag.value),
                    target_for(models, tag),
                    live_targets,
                ),
            )
            for tag in Tag
        ]

    return {
        "cloud_provider": models.cloud_provider_name,
        "assignments": assignments,
        "available": _available_from_entries(settings, catalogue),
        "routing": routing,
    }


def _resolve_pending_profile(
    conn: sqlite3.Connection, settings: Settings, profile: str,
) -> None:
    """Attempt imported choices only after that profile is active."""
    from ...auth.secrets import SecretStore
    from ...models.profile_routing import (
        ProfileId,
        pending_models,
        record_pending_error,
        resolve_pending_assignment,
    )
    from ..deps import lemonade_base_url

    active = cast(ProfileId, profile)
    pending = pending_models(conn, active)
    if not pending:
        return
    try:
        base_url = lemonade_base_url()
    except HTTPException as exc:
        message = f"Saved browser choice could not be verified: {exc.detail}"
        for tag in pending:
            record_pending_error(conn, active, tag, message)
        return
    lemonade_key = SecretStore().get("lemonade.api_key")
    for name in pending:
        resolve_pending_assignment(
            settings,
            conn,
            active,
            Tag(name),
            base_url,
            api_key=lemonade_key,
        )


@router.put("/models/profile", response_model=ModelStatus)
def select_profile(
    body: ModelProfileRequest, conn: Db, settings: Config,
) -> dict[str, Any]:
    """Persist and apply the profile that the user confirmed."""
    from ...models.profile_routing import activate_profile

    try:
        activate_profile(settings, conn, body.profile)
        _resolve_pending_profile(conn, settings, body.profile)
    except ValueError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
    return list_models(conn, settings)


@router.post("/models/profile/import", response_model=ModelStatus)
def import_profile_preferences(
    body: ModelProfileImportRequest, conn: Db, settings: Config,
) -> dict[str, Any]:
    """Atomically bridge the retired browser picker exactly once."""
    from ...models.profile_routing import (
        deployment_with_routing,
        import_browser_preferences,
        routing_state,
    )

    try:
        import_browser_preferences(settings, conn, body.selected, body.overrides)
        deployment = deployment_with_routing()
        if deployment is not None:
            _resolve_pending_profile(
                conn, settings, routing_state(conn, deployment.default_profile).selected
            )
    except ValueError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
    return list_models(conn, settings)


@router.put("/models/{tag}", response_model=ModelStatus)
def assign_model(
    tag: str, body: ModelAssignmentRequest, conn: Db, settings: Config
) -> dict[str, Any]:
    """Point one task type at a different model, effective on the next call.

    ``models/assignments.reassign`` owns the sequence: it confirms the model
    is one this Lemonade can actually serve a chat tag with, applies the
    change in place to the running ``Settings``, and persists it -- rolling
    back if persistence fails, so a half-applied change never survives this
    request.

    **An unreachable Lemonade is a 503, not a partial success.** Every other
    route here degrades when the sidecar is missing, because they are reads
    and a read can be incomplete. This one cannot: a model nobody confirmed is
    assignable is not a choice, it is a guess the UI would otherwise present
    as a success.

    The response is the same ``ModelStatus`` the panel already renders, so
    the UI's picture of assigned/available is replaced with one computed after
    the change rather than inferred from the request.
    """
    from ...models.assignments import ProviderUnavailable, reassign

    chosen = _tag(tag)

    from ...auth.secrets import SecretStore
    from ..deps import lemonade_base_url

    base_url = lemonade_base_url()
    lemonade_key = SecretStore().get("lemonade.api_key")
    try:
        try:
            reassign(
                conn, settings.models, base_url, chosen, body.model, api_key=lemonade_key
            )
        except ProviderUnavailable as unavailable:
            if not _repair_provider_once(settings, base_url, unavailable.provider, lemonade_key):
                raise
            reassign(
                conn, settings.models, base_url, chosen, body.model, api_key=lemonade_key
            )
    except AssignmentRejected as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
    except (CosError, httpx.HTTPError, ValueError) as exc:
        # The change was rolled back, so this is "nothing happened", not
        # "something half happened" -- which is what the message has to say.
        raise HTTPException(
            status.HTTP_502_BAD_GATEWAY,
            f"Could not confirm that model, so nothing changed: {exc}",
        ) from exc

    return list_models(conn, settings)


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
    """Hand one task type back to its selected profile's supplied default.

    The in-app recovery for a stored assignment that no longer dispatches
    (issue #71). Unlike ``PUT`` it does not need Lemonade: the default is the
    model the deployment/build supplies, and an unreachable sidecar must not
    be what keeps someone on a broken choice. Idempotent -- resetting a tag
    that was never overridden re-applies its default and answers 200.
    """
    from ...models.assignments import reset

    reset(settings.models, conn, _tag(tag))
    return list_models(conn, settings)


@router.get("/models/available", response_model=list[AvailableModel])
def list_available_models(settings: Config) -> list[dict[str, Any]]:
    """Just the models a tag could be moved to.

    The same list ``GET /models`` embeds, on its own. The UI reads the
    embedded copy -- it wants assignments and choices together and should not
    pay for two round trips -- so this exists for looking at the catalogue
    without the assignment table around it, which is awkward to read in a
    docs page or a terminal when that is the only question being asked.

    Deliberately a second view of one computation rather than a second
    computation: both call ``_available``, so they cannot disagree.
    """
    return _available(settings)
