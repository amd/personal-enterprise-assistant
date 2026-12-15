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

from typing import Any

import httpx
from fastapi import APIRouter, HTTPException, status

from ...config import Provider, Settings, Tag
from ...errors import AssignmentRejected, CosError
from ...models.catalogue import target_for
from ...storage.model_routes_repo import RouteUse
from ..deps import Config, Db
from ..schemas import AvailableModel, ModelAssignmentRequest, ModelStatus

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


def _available(settings: Settings) -> list[dict[str, Any]]:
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
    from ...auth.secrets import SecretStore
    from ...models.catalogue import available_models
    from ..deps import lemonade_base_url

    try:
        entries = available_models(
            lemonade_base_url(), api_key=SecretStore().get("lemonade.api_key")
        )
    except (HTTPException, httpx.HTTPError, CosError):
        entries = []

    rows = [
        {
            "model": entry.name,
            "placement": entry.placement,
            "recipe": entry.recipe,
            "downloaded": entry.downloaded,
        }
        for entry in entries
    ]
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


@router.get("/models", response_model=ModelStatus)
def list_models(conn: Db, settings: Config) -> dict[str, Any]:
    from ...storage.model_routes_repo import ModelRoutesRepo
    from ...storage.settings_repo import SettingsRepo

    models = settings.models
    recorded = ModelRoutesRepo(conn).latest()
    stored = SettingsRepo(conn).assignment_overrides()

    assignments: list[dict[str, Any]] = []
    for tag in Tag:
        spec = models.assignments[tag]
        assignments.append(
            {
                "tag": tag.value,
                "model": spec.model,
                "target": target_for(models, tag),
                "placement": "local" if spec.provider is Provider.LEMONADE else "cloud",
                "last_used": _last_used(recorded.get(tag.value)),
                "overridden": tag.value in stored,
            }
        )

    return {
        "cloud_provider": models.cloud_provider_name,
        "assignments": assignments,
        "available": _available(settings),
    }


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
    """Hand one task type back to the build's default model.

    The in-app recovery for a stored assignment that no longer dispatches
    (issue #71). Unlike ``PUT`` it does not need Lemonade: the default is the
    model the build ships with, and an unreachable sidecar must not be what
    keeps someone on a broken choice. Idempotent -- resetting a tag that was
    never overridden re-applies its default and answers 200.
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
