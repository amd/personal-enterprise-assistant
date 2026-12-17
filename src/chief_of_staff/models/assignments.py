# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Changing which model serves a task type, so that the next call goes there.

The PRD fixes each task type's model. It does not fix it at build time --
which model is right depends on what this machine has installed and which
gateways it can reach -- so there has to be a way to change one. This module
is that way, and it is the only one: everything else either reads the
assignment table or dispatches against it.

"Changed the assignment" used to be four separate facts, three of which could
fail silently while a policy sat between config and Lemonade. Direct dispatch
(``models/router.py``) removed one of those facts outright -- there is no
installed policy to tell, so there is nothing that can disagree with config --
which is most of why this module is now much shorter than it used to be. Two
real facts remain:

1. **The running process has to be told, without restarting.** ``get_settings``
   is ``lru_cache``d, and the obvious remedy -- ``cache_clear()`` -- is the
   wrong one. ``Scheduler`` captured a ``Settings`` at startup and holds it for
   the life of the service; ``ModelRouter`` captures ``settings.models`` into
   ``self._settings``. Clearing the cache hands *new* callers a fresh object
   and leaves those two holding the old one forever, which turns one stale
   reader into several. So the change is applied **in place** to the object
   already in the cache, and every holder of it sees it because they all hold
   the same object.

2. **It has to survive a restart.** Assignments were Python defaults, so a
   choice made in the UI would evaporate the next time the service started.
   It is stored in the ``settings`` table and applied at startup by
   ``hydrate``.

A third fact is a precondition rather than a step: **the model has to be able
to serve the tag.** Two filters, both of which would otherwise produce a
wrong-model-no-error outcome: a model with no ``chat`` label has no chat
surface at all (#25), and an Anthropic-wire cloud model cannot be reached from
``chat/completions`` at all (#4) -- a direct call to one dispatches straight
into an error, not a silent substitution, but refusing it here means the user
finds out when choosing a model rather than on the next real call.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

import httpx

from ..config import ModelSettings, ModelSpec, Provider, Settings, Tag, WireFormat, load_settings
from ..errors import AssignmentRejected, UpstreamError
from ..events import emit
from ..storage.db import guard, transaction
from ..storage.settings_repo import SettingsRepo
from .catalogue import (
    CatalogueEntry,
    CatalogueReader,
    available_models,
    cloud_provider_statuses,
    target_for,
    target_of,
)

# Newer gateway deployments reject `max_tokens` with HTTP 426 and require
# `max_completion_tokens` (#8). Which one a deployment wants is not in the
# catalogue, so a cloud assignment takes the newer name: the models that
# require it 426 on the old one, and the older ones accept either.
#
# Note what this constant relies on and `reasoning_effort` cannot: the models
# that need the newer name **426 loudly** on the old one, and every other
# model accepts either, so guessing the newer name is free. A wrong guess
# about `reasoning_effort` is not free -- it degrades silently, disabling
# reasoning on a deployment that supports it with nothing raised. Same shape
# of problem, opposite failure asymmetry, which is why one is a module
# constant and the other is measured per deployment below.
CLOUD_BUDGET_PARAM = "max_completion_tokens"

# What a *tool-bearing* request might need, cheapest first; the first one that
# produces a 2xx wins. Ordered rather than branched so the next deployment
# quirk is an appended row, not a new branch with its own persistence and
# fixture questions -- and so #8 itself could eventually fold in here (a 426
# is just another non-2xx whose remediation is `budget_param`), which is why
# each row is a *spec adjustment* rather than a bare `tool_params` dict.
TOOL_REMEDIATIONS: tuple[dict[str, Any], ...] = (
    {"tool_params": {}},
    {"tool_params": {"reasoning_effort": "none"}},
)

# Tags whose real calls carry tools. Only `chat` binds any -- the token
# `tools` does not occur in `router.py` at all -- and that is load-bearing,
# not incidental: `router.complete` splats `tool_params` unconditionally, so a
# probe generalised across tags would write `reasoning_effort: "none"` onto
# `rank` and `summarize` and silently disable the reasoning they want (#17).
TOOL_BEARING_TAGS = frozenset({Tag.CHAT})

# Not the catalogue's 30 s by accident and not the router's 300 s: this is a
# real cloud completion on the critical path of one `PUT`, up to
# `len(TOOL_REMEDIATIONS)` times, and nothing upstream bounds it -- the route
# handler has no timeout and the frontend's `assignModel` passes none either.
PROBE_TIMEOUT_S = 30.0

# Enough for a refusal or an acceptance; nothing reads the content.
PROBE_MAX_TOKENS = 32

# One function, no arguments, no description worth reading. Deliberately NOT
# the chat turn's real tool list: that is `build_read_tools(...) +
# build_calendar_tools(gate, ...)`, and the second half is the `propose_*`
# surface -- a security boundary. Shipping those schemas to a gateway to ask a
# capability question would widen it for no benefit, and driving the agent
# loop to ask would run a gate-bound tool loop from inside a request handler
# with no human in it.
PROBE_TOOL: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "probe",
        "description": "Never called. Present only so the request carries tools.",
        "parameters": {"type": "object", "properties": {}},
    },
}


class ProviderUnavailable(AssignmentRejected):
    """A named cloud provider is absent or has no discovered models.

    This is raised only after the provider metadata is complete enough for the
    API route to retry its original verified route once.
    """

    def __init__(
        self,
        name: str,
        provider: str,
        *,
        registered: bool,
        has_key: bool = False,
    ) -> None:
        self.provider = provider
        if not registered:
            detail = f"Lemonade has no registration for provider {provider!r}."
        elif has_key:
            detail = (
                f"Lemonade has a registered key for provider {provider!r}, "
                "but discovered no models."
            )
        else:
            detail = (
                f"Lemonade has no runtime or environment key for provider {provider!r}, "
                "and discovered no models."
            )
        super().__init__(
            f"{name!r} cannot be assigned: {detail} Run `cos lemonade provider`, "
            "or connect the original gateway account and retry."
        )


def choices(base_url: str, *, api_key: str | None = None) -> dict[str, CatalogueEntry]:
    """Every assignable model, by the registry name a call would dispatch to."""
    return {entry.name: entry for entry in available_models(base_url, api_key=api_key)}


def spec_for(
    settings: ModelSettings, tag: Tag, entry: CatalogueEntry
) -> ModelSpec:
    """The ``ModelSpec`` that points ``tag`` at ``entry``.

    Three fields are carried over from the tag's current spec rather than
    derived, and each is a decision:

    * ``max_tokens`` is a property of the *task*, not of the model. The local
      budgets are sized so that a reasoning model spending the budget on
      thinking still returns something (#7); resetting them on a model change
      would reintroduce empty content with ``finish_reason: "stop"``.
    * ``budget_param`` cannot be carried, because it is a property of the
      deployment and the deployment is what changed. Cloud takes the newer
      name; local takes ``max_tokens``.
    * ``tool_params`` is kept only when the model itself is unchanged -- a
      provider swap for the same model. Nothing in the catalogue reports what
      a deployment needs, so carrying one model's workaround to another would
      apply a fact about one deployment to a different one, and inventing it
      would be a guess.

    The ``tool_params`` value this produces is a **seed, not an answer**, and
    for a tool-bearing cloud tag ``reassign`` replaces it outright with what
    the deployment itself said (``probe_tool_support``). That is the whole of
    issue #69: this function dropping the dict was the symptom, but a value
    that only source can set and no surface can reach was the defect, and
    carrying it further would have moved the guess rather than removed it.
    The seed still matters for every case the probe does not cover -- a local
    model, a tag that sends no tools, and a fresh install that has never
    reassigned anything at all.
    """
    previous = settings.assignments[tag]
    carried = previous.tool_params if previous.model == entry.model else {}

    if not entry.provider_name:
        return ModelSpec(
            provider=Provider.LEMONADE,
            model=entry.model,
            max_tokens=previous.max_tokens,
            tool_params=dict(carried),
        )
    return ModelSpec(
        provider=Provider.CLOUD,
        model=entry.model,
        max_tokens=previous.max_tokens,
        budget_param=CLOUD_BUDGET_PARAM,
        tool_params=dict(carried),
        # Both recorded explicitly rather than left to the global defaults.
        # The provider is what turns "glm-5.2" into "instinct-coder.glm-5.2",
        # and the wire format is what `is_dispatchable` keys off -- leaving
        # either implicit would make this assignment's meaning depend on a
        # global setting that a later change could move out from under it.
        provider_name=entry.provider_name,
        wire_format=entry.wire_format or WireFormat.OPENAI,
    )


def _messages(node: Any, depth: int = 0) -> list[str]:
    """Every ``message`` under an error envelope, outermost first."""
    if depth > 6 or not isinstance(node, dict):
        return []
    found: list[str] = []
    message = node.get("message")
    if isinstance(message, str) and message:
        found.append(message)
    for key in ("error", "details", "response"):
        found.extend(_messages(node.get(key), depth + 1))
    return found


def _deployment_answered(payload: Any) -> bool:
    """Whether a non-2xx is the *deployment's* answer rather than a mishap.

    Lemonade wraps an upstream error and keeps the gateway's own response
    under ``error.details``; a failure of the sidecar itself carries no such
    envelope. That is the only structural difference between "this deployment
    refuses this request" and "nobody managed to ask it", and the distinction
    decides between a 422 and a 502 (see ``probe_tool_support``).

    Deliberately a *shape* test, never a text one. If Lemonade ever changes
    the envelope, every refusal degrades to "could not ask" -- the assignment
    is still refused and nothing is stored, which is the safe direction to
    fail in.
    """
    error = payload.get("error") if isinstance(payload, dict) else None
    if not isinstance(error, dict):
        return False
    details = error.get("details")
    return isinstance(details, dict) and (
        isinstance(details.get("response"), dict) or "status_code" in details
    )


def _quote(response: httpx.Response) -> str:
    """The gateway's own sentence about a refusal, for a human to read.

    Quoted, never parsed. The decision is made on the status code (see
    ``probe_tool_support``); this exists so the refusal a user sees says what
    the deployment said instead of a paraphrase that drops the detail -- an
    expiring deployment and an unsupported call shape are both non-2xx and
    have opposite remedies.

    The **deepest** message is the useful one, and the outermost is useless.
    Same shape as #22: Lemonade wraps the upstream error, so the top level
    reads only ``"cloud (amdoai) request failed"`` while the sentence that
    says what to do sits at ``error.details.response.response.error.message``.
    Reporting the top level would turn every distinct refusal into the same
    four words.
    """
    try:
        payload = response.json()
    except ValueError:
        payload = {}
    found = _messages(payload if isinstance(payload, dict) else {})
    message = found[-1] if found else response.text[:200]
    return f"HTTP {response.status_code}: {message}".strip()


def probe_tool_support(
    base_url: str,
    spec: ModelSpec,
    target: str,
    *,
    api_key: str | None = None,
    timeout: float = PROBE_TIMEOUT_S,
) -> dict[str, Any]:
    """Ask ``target`` what a tool-bearing call to it needs. Spec adjustments.

    Whether a deployment accepts function tools is not in the catalogue and is
    not derivable from the model's name -- same shape as #26, where a
    provider's wire format is knowable only from the running server. Three
    answers occur live, all three measured on 2026-10-06:

    * nothing needed (``gpt-5.4``, ``gpt-5-nano``);
    * ``reasoning_effort: "none"`` needed (``gpt-6-sol``, ``gpt-6-luna``);
    * **no value works at all**, which happens for two unrelated reasons and
      must be refused for both. ``gpt-6-astra`` and ``gpt-6.1-sol`` **400**,
      stating the catch-22 in two contradictory messages -- omitting the param
      asks you to set it to ``'none'``, and setting it to ``'none'`` answers
      that ``'none'`` is unsupported. Every ``amdoai.Claude-*`` row **500**s
      instead: *"Generator of Request Content is not supported for specific
      deployment. Version: 2023-06-01."* Both are accepted-and-broken today --
      they carry a ``chat`` label, their provider is OpenAI-wire, and so they
      pass every catalogue filter there is.

    That third class is why this is a probe and not a constant: a mechanism
    with two outcomes has nowhere to put it, so it accepts it and leaves chat
    broken with no surface able to repair it.

    **Keyed on status, never on message text.** The wording above is not a
    contract; ``error.param`` is not either. A remediation is accepted because
    the call succeeded with it.

    **"Could not ask" is not "the model refused," and the status code alone
    does not separate them.** A 4xx is a definite answer about the request, so
    it is a refusal (bar ``429``, which is a throttle and says nothing about
    the model). A 5xx is ambiguous: the Claude rows above answer 500 *about
    themselves*, while a sick sidecar also answers 5xx and means nothing of
    the kind. ``_deployment_answered`` separates them on the envelope's shape
    -- Lemonade keeps the gateway's own response under ``error.details`` only
    when a gateway actually replied. Anything that did not answer raises
    ``UpstreamError``, the same line ``reassign`` already draws for an
    unreadable catalogue and for the same reason: sending the user off to pick
    a different model cannot help when the problem is that nobody answered.
    """
    url = f"{base_url.rstrip('/')}/api/v1/chat/completions"
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    refusals: list[str] = []

    for adjustment in TOOL_REMEDIATIONS:
        candidate = spec.model_copy(update=adjustment)
        body: dict[str, Any] = {
            "model": target,
            # Synthetic by construction: no system prompt, no retrieved
            # context, nothing of the user's. A real chat body is the mail and
            # Jira text the agent assembled.
            "messages": [{"role": "user", "content": "ping"}],
            "tools": [PROBE_TOOL],
            **candidate.tool_params,
        }
        # The candidate's own budget parameter, not a hardcoded name: send the
        # wrong one and a #8-class 426 is indistinguishable from a tool-shape
        # refusal, so the table would remediate the wrong quirk.
        body[candidate.budget_param] = PROBE_MAX_TOKENS

        try:
            response = httpx.post(url, json=body, headers=headers, timeout=timeout)
        except httpx.HTTPError as exc:
            raise UpstreamError(
                "lemonade",
                0,
                f"could not ask {target!r} whether it accepts tools, so nothing "
                f"was changed ({exc})",
            ) from exc
        if response.status_code < 400:
            # Whatever was returned is dispatched by nobody: the reply's
            # content and any tool_call in it are discarded unread.
            return dict(adjustment)

        try:
            payload = response.json()
        except ValueError:
            payload = {}
        throttled = response.status_code == 429
        # A 4xx is a definite answer about the request. A 5xx is only a
        # refusal when the gateway answered about this deployment -- which is
        # exactly the Claude case, and is why this cannot key on 400 alone.
        answered = response.status_code < 500 or _deployment_answered(payload)
        if throttled or not answered:
            raise UpstreamError(
                "lemonade",
                response.status_code,
                f"could not ask {target!r} whether it accepts tools, so nothing "
                f"was changed ({_quote(response)})",
            )
        refusals.append(_quote(response))

    raise AssignmentRejected(
        f"{target!r} cannot serve a tag that sends tools. The deployment "
        f"refused every request shape this application can produce, and said: "
        + " / ".join(refusals)
    )


def _reject_unassignable(
    name: str,
    entry: CatalogueEntry | None,
    catalogue: dict[str, CatalogueEntry],
    *,
    base_url: str,
    api_key: str | None,
) -> CatalogueEntry:
    """Refuse a model this Lemonade cannot serve, saying which kind of wrong.

    A provider with no rows needs its reported state before the UI can say
    whether the registration, discovery, or model itself is unavailable.
    """
    if entry is not None:
        return entry

    provider, _, _ = name.partition(".")
    known = {row.provider_name for row in catalogue.values() if row.provider_name}
    if provider and provider not in known and "." in name:
        states = cloud_provider_statuses(base_url, api_key=api_key)
        if states is None:
            raise UpstreamError(
                "lemonade", 0,
                "could not read cloud-provider status, so nothing was changed",
            )
        state = states.get(provider)
        if state is None:
            raise ProviderUnavailable(name, provider, registered=False)
        if state.models_discovered is None:
            raise UpstreamError(
                "lemonade",
                0,
                "cloud-provider status did not include its discovery result, "
                "so nothing was changed",
            )
        if state.models_discovered == 0:
            if state.runtime_key_set is None or state.env_var_set is None:
                raise UpstreamError(
                    "lemonade", 0,
                    "cloud-provider status did not include its key state, so nothing was changed",
                )
            raise ProviderUnavailable(
                name,
                provider,
                registered=True,
                has_key=bool(state.runtime_key_set or state.env_var_set),
            )

    raise AssignmentRejected(
        f"{name!r} is not a model this Lemonade can serve a chat tag with. "
        f"It is either not installed, carries no 'chat' label -- an "
        f"embedding model has no chat surface -- or belongs to a provider "
        f"whose wire format cannot be reached from chat/completions."
    )


def recover_provider(
    base_url: str,
    settings_context: Settings | None,
    api_key: str | None,
    provider: str,
) -> bool:
    """Re-register one verified gateway provider before rejecting its model.

    Both profile defaults and an ordinary user reassignment take this path.
    The Settings owner is necessary to find the exact account-bound route; a
    bare ModelSettings deliberately has no database or deployment authority.
    """
    if settings_context is None:
        return False
    from .configured_gateways import reconcile

    outcomes = reconcile(base_url, settings_context, api_key, 5.0, only=(provider,))
    return any(row.provider == provider and row.usable for row in outcomes)


def _catalogue_entry(
    name: str,
    base_url: str,
    *,
    api_key: str | None,
    settings_context: Settings | None,
    read_catalogue: CatalogueReader | None = None,
) -> tuple[CatalogueEntry, str]:
    def read_default(url: str) -> tuple[str, dict[str, CatalogueEntry]]:
        return url, choices(url, api_key=api_key)

    reader = read_catalogue or read_default
    base_url, catalogue = reader(base_url)
    if not catalogue:
        raise UpstreamError(
            "lemonade", 0, "could not read the model catalogue, so nothing was changed"
        )
    try:
        entry = _reject_unassignable(
            name,
            catalogue.get(name),
            catalogue,
            base_url=base_url,
            api_key=api_key,
        )
    except ProviderUnavailable as unavailable:
        if not recover_provider(base_url, settings_context, api_key, unavailable.provider):
            raise
        base_url, catalogue = reader(base_url)
        if not catalogue:
            raise UpstreamError(
                "lemonade", 0, "could not read the model catalogue, so nothing was changed"
            ) from unavailable
        entry = _reject_unassignable(
            name,
            catalogue.get(name),
            catalogue,
            base_url=base_url,
            api_key=api_key,
        )
    return entry, base_url


def _validate_entry(
    tag: Tag,
    spec: ModelSpec,
    target: str,
    entry: CatalogueEntry,
    base_url: str,
    *,
    api_key: str | None,
) -> ModelSpec:
    """Apply the placement and tool rules shared by defaults and user choices."""
    if spec.provider is Provider.LEMONADE and entry.placement != "local":
        raise AssignmentRejected(
            f"{target!r} is served by a gateway and cannot satisfy a local deployment default."
        )
    if spec.provider is Provider.CLOUD and entry.provider_name != spec.provider_name:
        raise AssignmentRejected(
            f"{target!r} is not served by the verified gateway route selected for this job."
        )
    if tag is Tag.DICTATE:
        from .dictation import cleanup_parameters

        cleanup_parameters(
            spec.model, local=spec.provider is Provider.LEMONADE, recipe=entry.recipe
        )
    if tag in TOOL_BEARING_TAGS and entry.placement == "cloud":
        # Never probe local chat: one loaded local model per type slot means a
        # probe can evict a running model (#23), and a 4096-token default can
        # refuse a tool-shaped request for context rather than capability (#29).
        return spec.model_copy(update=probe_tool_support(base_url, spec, target, api_key=api_key))
    return spec


def validate_spec(
    settings: ModelSettings,
    tag: Tag,
    spec: ModelSpec,
    base_url: str,
    *,
    api_key: str | None = None,
    settings_context: Settings | None = None,
    read_catalogue: CatalogueReader | None = None,
) -> ModelSpec:
    """Confirm an already selected spec remains live and dispatches its route."""
    target = target_of(settings, spec)
    endpoint = spec.host or base_url
    entry, endpoint = _catalogue_entry(
        target,
        endpoint,
        api_key=api_key,
        settings_context=settings_context,
        read_catalogue=read_catalogue if not spec.host else None,
    )
    return _validate_entry(tag, spec, target, entry, endpoint, api_key=api_key)


def set_host(settings: ModelSettings, conn: sqlite3.Connection, tag: Tag, host: str) -> ModelSpec:
    """Point ``tag``'s calls at a different Lemonade, without changing its model.

    Unlike ``reassign``, no catalogue probe: the whole point of a host
    override is routing to a Lemonade whose catalogue this machine cannot
    see, so there is nothing local to validate against. ``host=""`` clears
    it -- same function, since both are just a spec update through the same
    apply-in-place-and-persist pair ``reassign`` already uses.
    """
    from .profile_routing import (
        active_routing_snapshot,
        routing_lock,
        store_profile_override,
        sync_active_assignment,
    )

    with routing_lock(), guard(conn):
        spec = pinned(settings, settings.assignments[tag].model_copy(update={"host": host}))
        runtime = active_routing_snapshot(settings)
        profile = runtime.selected if runtime is not None and tag in runtime.assignments else None
        with transaction(conn):
            if profile is None:
                SettingsRepo(conn).set_assignment_override(tag.value, spec.model_dump(mode="json"))
            else:
                store_profile_override(
                    conn,
                    profile,
                    tag.value,
                    spec.model_dump(mode="json"),
                    default_profile=runtime.default_profile if runtime else "balanced",
                )
        apply_spec(settings, tag, spec)
        if profile is not None:
            sync_active_assignment(settings, tag, spec)
    emit("models.host_set", tag=tag.value, host=host or "(local)")
    return spec


def set_embedding_host(settings: ModelSettings, conn: sqlite3.Connection, host: str) -> None:
    """The same override as ``set_host``, for ``embed()`` -- see `ModelSettings.embedding_host`."""
    settings.embedding_host = host
    SettingsRepo(conn).set_embedding_host_override(host)
    emit("models.embedding_host_set", host=host or "(local)")


def pinned(settings: ModelSettings, spec: ModelSpec) -> ModelSpec:
    """``spec`` with its cloud provider and wire format written down.

    A build default may leave both empty and lean on the global
    ``cloud_provider_name``/``cloud_wire_format``; that is fine while it *is*
    the build default. Once persisted as an override it is not: ``hydrate``
    refuses a stored cloud spec with no provider (issue #71), because such a
    spec would dispatch to whatever the global says on the day it is read. So
    anything that stores a spec it did not build from the catalogue resolves
    the global now, while it still means what the user was looking at.
    """
    if spec.provider is not Provider.CLOUD:
        return spec
    return spec.model_copy(
        update={
            "provider_name": spec.provider_name or settings.cloud_provider_name,
            "wire_format": spec.wire_format or settings.cloud_wire_format,
        }
    )


def build_default(tag: Tag) -> ModelSpec:
    """The spec this build -- config file and environment included -- gives ``tag``.

    A fresh ``Settings`` rather than ``get_settings()``: the cached one has
    been hydrated, so its assignment *is* the override being cleared.
    """
    return load_settings().models.assignments[tag]


def reset(
    settings: ModelSettings,
    conn: sqlite3.Connection,
    tag: Tag,
) -> ModelSpec:
    """Hand ``tag`` back to its profile's supplied default, in place and on disk.

    The recovery path for a stored assignment that no longer works -- the one
    thing issue #71 found no surface could do. No catalogue check, unlike
    ``reassign``: the default is the model the build ships with, and a
    Lemonade that is down must not be what stops someone undoing a bad choice.
    The stored row is deleted rather than overwritten with the default, so a
    later release that moves this tag's default reaches this install.
    """
    from .profile_routing import (
        active_routing_snapshot,
        clear_profile_override,
        restore_active_default,
        routing_lock,
    )

    with routing_lock(), guard(conn):
        runtime = active_routing_snapshot(settings)
        if runtime is not None and tag in runtime.defaults:
            profile = runtime.selected
            spec = runtime.defaults[tag].spec
        else:
            profile = None
            spec = build_default(tag)
        previous = settings.assignments[tag]
        with transaction(conn):
            if profile is None:
                SettingsRepo(conn).clear_assignment_override(tag.value)
            else:
                clear_profile_override(
                    conn,
                    profile,
                    tag.value,
                    default_profile=runtime.default_profile if runtime else "balanced",
                    reset_intent=bool(runtime and not runtime.browser_imported),
                )
        apply_spec(settings, tag, spec)
        if profile is not None:
            restore_active_default(settings, tag)
    emit("models.reset", tag=tag.value, previous=previous.model, model=spec.model)
    return spec


def apply_spec(settings: ModelSettings, tag: Tag, spec: ModelSpec) -> ModelSpec:
    """Point ``tag`` at ``spec`` on the settings object already in use.

    Mutation in place is the point, not an implementation detail. See this
    module's docstring: the scheduler and every live ``ModelRouter`` hold this
    exact object, and replacing it -- or clearing ``get_settings``' cache --
    would update nobody who is already running.
    """
    previous = settings.assignments[tag]
    settings.assignments[tag] = spec
    return previous


def reassign(
    conn: sqlite3.Connection,
    settings: ModelSettings,
    base_url: str,
    tag: Tag,
    name: str,
    *,
    api_key: str | None = None,
    profile: str | None = None,
    settings_context: Settings | None = None,
    read_catalogue: CatalogueReader | None = None,
) -> ModelSpec:
    """Move ``tag`` onto the model registered as ``name``, for real.

    Returns the new spec. Raises rather than half-succeeding: on any failure
    after the config change, the previous spec is restored, so the process is
    left where it started instead of pointed at a model that was never
    confirmed assignable.

    No install step and nothing to read back -- direct dispatch means config
    *is* the dispatch target, so once the catalogue check below passes there
    is nothing left that could disagree with it.

    This used to add that it therefore no longer needed a long timeout. That
    is no longer true for ``chat``, and the sentence is corrected rather than
    deleted because the reasoning still holds everywhere else. A tool-bearing
    tag is additionally *asked* whether its new deployment accepts tools
    (``probe_tool_support``), which is a real cloud completion -- up to
    ``len(TOOL_REMEDIATIONS)`` of them -- on the critical path of one request.
    That probe carries its own explicit, short timeout rather than inheriting
    the catalogue's; a reassignment of any other tag is as cheap as before.
    """
    from .profile_routing import (
        active_routing_snapshot,
        routing_lock,
        store_profile_override,
        sync_active_assignment,
    )

    with routing_lock():
        runtime = active_routing_snapshot(settings)
        original = settings.assignments[tag]
        active = runtime.selected if runtime is not None and tag in runtime.assignments else None
        owner = runtime.owner if runtime is not None else None
        if profile is None:
            profile = active
        elif runtime and profile != active:
            raise AssignmentRejected("The routing profile changed. Retry the selection.")
    context = settings_context or owner
    entry, base_url = _catalogue_entry(
        name,
        base_url,
        api_key=api_key,
        settings_context=context,
        read_catalogue=read_catalogue,
    )
    spec = spec_for(settings, tag, entry)
    spec = _validate_entry(tag, spec, entry.name, entry, base_url, api_key=api_key)
    with routing_lock(), guard(conn):
        current = active_routing_snapshot(settings)
        if (
            settings.assignments[tag] is not original
            or (runtime is None and current is not None)
            or (
                runtime is not None
                and (current is None or current.selection_token is not runtime.selection_token)
            )
        ):
            raise AssignmentRejected("The routing selection changed. Retry the selection.")
        with transaction(conn):
            if profile is None:
                SettingsRepo(conn).set_assignment_override(tag.value, spec.model_dump(mode="json"))
            else:
                store_profile_override(
                    conn,
                    profile,
                    tag.value,
                    spec.model_dump(mode="json"),
                    default_profile=runtime.default_profile if runtime else "balanced",
                )
        previous = apply_spec(settings, tag, spec)
        if profile is not None:
            signature = f"{spec.host or base_url}\x00{target_of(settings, spec)}"
            sync_active_assignment(settings, tag, spec, validated_signature=signature)

    emit(
        "models.reassigned",
        tag=tag.value,
        route_to=target_for(settings, tag),
        previous=previous.model,
    )
    return spec


# -- startup ---------------------------------------------------------------


def hydrate(settings: Settings, conn: sqlite3.Connection) -> list[Tag]:
    """Apply the stored overrides to ``settings``, in place.

    Returns the tags that moved, which is worth emitting: a briefing that runs
    on a model the build did not choose should say so once at startup rather
    than be discovered from a route trace.

    A stored spec is applied as written and not re-validated against Lemonade.
    It was validated when it was set, the sidecar may not be up yet at this
    point, and refusing to start over a model that is temporarily unreachable
    would be worse than starting with it -- ``cos doctor``'s ``model
    assignments`` row is what re-checks live.

    The one thing that *is* refused is a cloud spec with no ``provider_name``
    (issue #71): it does not name a model, only a model *within whatever the
    global default provider is*, so applying it would let an environment
    variable re-point a stored choice. An explicit host from an old host-only
    override is retained on the current default. Otherwise the row is ignored,
    and ``reset`` (``cos models reset``, ``DELETE /models/{tag}``) removes it.
    """
    repo = SettingsRepo(conn)
    moved: list[Tag] = []
    for name, dump in repo.assignment_overrides().items():
        try:
            tag = Tag(name)
            spec = ModelSpec.model_validate(dump)
        except ValueError:
            # A tag or a spec shape this build no longer understands. Dropping
            # it returns that tag to the build's default, which is a model
            # that certainly exists.
            emit("models.override_unreadable", tag=name)
            continue
        if spec.provider is Provider.CLOUD and not spec.provider_name:
            default = settings.models.assignments.get(tag)
            if spec.host and default is not None:
                # Old set_host rows copied the then-current build default.
                # Only the explicit host survives a change of factory model.
                spec = default.model_copy(update={"host": spec.host})
            else:
                # Issue #71. An empty provider is filled from
                # `cloud_provider_name` on every read, so this row names no
                # fixed model: an older build's write, or
                # `COS_MODELS__CLOUD_PROVIDER_NAME`, would decide where every
                # call goes. Same fallback as above.
                emit("models.override_unreadable", tag=name, reason="no provider_name")
                continue
        if settings.models.assignments.get(tag) != spec:
            apply_spec(settings.models, tag, spec)
            moved.append(tag)
    if moved:
        emit("models.overrides_applied", tags=",".join(t.value for t in moved))

    hydrate_embedding_host(settings, conn)
    return moved


def hydrate_embedding_host(settings: Settings, conn: sqlite3.Connection) -> None:
    """Restore the independent embedding-host choice without model overrides."""
    stored_embedding_host = SettingsRepo(conn).embedding_host_override()
    if settings.models.embedding_host != stored_embedding_host:
        settings.models.embedding_host = stored_embedding_host
        emit("models.embedding_host_applied", host=stored_embedding_host or "(local)")


def hydrate_from_disk(settings: Settings) -> list[Tag]:
    """``hydrate`` against this install's database, if there is one.

    Every entry point needs this -- the service, so the UI's choice survives a
    restart, and the CLI. That makes "the database may not exist yet" the
    normal case rather than an error: a first run, a test process, or anything
    pointed at a fresh data directory has no overrides, which is not a failure.
    """
    path = Path(settings.db_path)
    from ..storage.db import get_connection

    try:
        if not path.exists():
            # A supplied profile must take effect before a freshly installed
            # service starts its scheduler. Create the normal local store only
            # for that case; generic installs retain the old zero-I/O path.
            from .profile_routing import deployment_with_routing

            if deployment_with_routing() is None:
                return []
            from ..storage.migrate import migrate

            settings.ensure_dirs()
            conn = get_connection(path)
            migrate(conn)
        else:
            conn = get_connection(path)
        from .profile_routing import hydrate_if_configured

        configured, moved = hydrate_if_configured(settings, conn)
        return moved if configured else hydrate(settings, conn)
    except sqlite3.Error as exc:
        # An unmigrated or locked database costs the overrides, not the
        # process. The build's defaults are a working configuration.
        emit("models.overrides_unavailable", error=str(exc)[:200])
        return []
