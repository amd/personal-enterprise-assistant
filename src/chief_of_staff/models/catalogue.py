# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Which models exist, and which of them a tag can actually be pointed at.

This used to be ``models/policy.py``: it built a ``collection.router`` policy,
installed it into Lemonade, and read it back to catch drift (hard constraint
#16). That whole mechanism is gone. Every call now names its model directly --
``target_for`` is the registry name, and the call site hands it straight to
``/api/v1/chat/completions`` -- so there is no policy to install and nothing
that can drift between what config says and what Lemonade dispatches, because
both read the same ``ModelSettings.assignments``.

What survives from the old module is the half that was never about the
router: knowing what the catalogue holds, and which of those entries this
application can actually call.

**What can be called still depends on the cloud provider's wire format**, and
that has not changed -- it was never a fact about the router, it is a fact
about which HTTP surface a model answers on:

1. This application only ever calls ``/chat/completions`` (and
   ``/api/v1/embeddings`` directly, for the embedding model, which is not a
   ``Tag``).
2. A Lemonade cloud provider registered as ``wire_format: "anthropic"`` is
   served from ``POST /v1/messages`` only -- ``chat/completions`` rejects it
   with ``unsupported_operation``. Naming such a model directly reaches the
   same wall the router used to hit after selecting it; the router being gone
   does not open that door.

AMD's gateway exposes both surfaces, and which one a tag's provider is
registered as decides the answer. Verified on 2026-09-23 against a live
v2026.39.1 and the real gateway:

* ``/Anthropic`` (Claude) -- anthropic wire, **not callable from here**. Claude
  also returns 500 on the OpenAI surface ("Generator of Request Content is not
  supported for specific deployment"), so it cannot simply be moved.
* ``/OpenAI`` (GPT, DeepSeek, Grok, Kimi, Phi) -- openai wire, **callable**. A
  direct call reaching ``gpt-6-sol`` this way was confirmed end to end, with
  and without tools.

The default configuration therefore uses the OpenAI surface, so every tag can
be dispatched. ``is_dispatchable()`` keeps the Anthropic case handled rather
than forgotten: point ``cloud_wire_format`` at Anthropic and that tag is
refused at assignment time instead of accepted and then failing on the first
real call.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

import httpx

from ..config import ModelSettings, ModelSpec, Provider, Settings, Tag, WireFormat
from .lemonade import LemonadeEndpoint, endpoint_resolver


def provider_of(settings: ModelSettings, spec: ModelSpec) -> str:
    """The cloud provider registration that serves ``spec``.

    Never derived from ``spec.model``: a bare model name can carry dots of its
    own (``GLM-5.3-Flash``), so the text before its first dot is not a
    provider. The provider is stored beside the name, or is the default.
    """
    return spec.provider_name or settings.cloud_provider_name


def cloud_model_name(settings: ModelSettings, model: str, provider_name: str = "") -> str:
    """Cloud models are dot-namespaced by the provider that discovered them.

    ``provider_name`` overrides the default for one assignment, which is how a
    single tag can be served by a second registration -- several can be live at
    once, each with its own base URL and key.
    """
    return f"{provider_name or settings.cloud_provider_name}.{model}"


def target_of(settings: ModelSettings, spec: ModelSpec) -> str:
    """The registry name ``spec`` dispatches to.

    Separate from ``target_for`` so a caller that has already read a spec can
    derive the target from *that* spec rather than re-reading the assignment
    table. ``ModelRouter.complete`` is the case: reading the spec and then
    re-deriving the target are two reads, and a reassignment landing between
    them would send the new model with the old ``budget_param`` -- a 426, or
    the tool-shape 400 issue #69 is about.
    """
    if spec.provider is Provider.CLOUD:
        return f"{provider_of(settings, spec)}.{spec.model}"
    return spec.model


def target_for(settings: ModelSettings, tag: Tag) -> str:
    """The registry name a tag dispatches to -- what the ``model`` field of
    every ``/chat/completions`` call for this tag carries."""
    return target_of(settings, settings.assignments[tag])


def is_dispatchable(settings: ModelSettings, tag: Tag) -> bool:
    """Whether this application can call this tag's model at all.

    Local models always can -- they are served by the same Lemonade this
    process is already talking to. A cloud model can only if its provider
    speaks the OpenAI wire format; an ``anthropic`` provider answers
    ``/v1/messages`` only, and nothing here calls that endpoint.
    """
    spec = settings.assignments[tag]
    if spec.provider is Provider.LEMONADE:
        return True
    # Per-spec first: a tag pointing at a second registration is only
    # dispatchable if *that* provider speaks OpenAI wire, not if the default
    # one does.
    return (spec.wire_format or settings.cloud_wire_format) is WireFormat.OPENAI


@dataclass(frozen=True, slots=True)
class CatalogueEntry:
    """One model Lemonade would answer to, by the name a call must use.

    ``name`` is the registry name -- already namespaced for a cloud model --
    and is exactly what ``target_for`` produces, so it is what a ``model``
    field in a request body has to say. ``model`` is the bare name the
    provider itself knows, which is what a ``ModelSpec`` carries.
    """

    name: str
    model: str
    provider_name: str  # "" for a locally executed model
    recipe: str
    downloaded: bool
    wire_format: WireFormat | None  # None for local; local is always callable
    # The context window this model is *currently loaded* with -- not a fixed
    # catalogue fact, which is why it is read fresh each time rather than
    # cached alongside the others. llama.cpp's shipped default is 4096; a real
    # multi-round tool-calling conversation blows past it (`cos lemonade
    # context-setup` raises it). 0 for a cloud model, which has no local
    # context to report.
    context_length: int = 0

    @property
    def placement(self) -> str:
        return "cloud" if self.provider_name else "local"

    @property
    def dispatchable(self) -> bool:
        """Whether a tag pointed here would actually be callable (see #4)."""
        return self.provider_name == "" or self.wire_format is WireFormat.OPENAI


CatalogueReader = Callable[[str], tuple[str, dict[str, CatalogueEntry]]]


# Lemonade's own name for a policy collection. No longer something this
# application creates, but a prior version's install can still be sitting in
# an upgraded user's catalogue -- it carries the ``chat`` label like any other
# row, so without this filter it would be offered as something a tag could be
# assigned to, which would make the catalogue a component of a policy nobody
# reads anymore.
COLLECTION_RECIPE = "collection.router"


@dataclass(frozen=True, slots=True)
class CloudProviderStatus:
    """The state Lemonade reports for one registered cloud provider."""

    models_discovered: int | None
    runtime_key_set: bool | None
    env_var_set: bool | None


def _cloud_provider_rows(
    base_url: str, *, api_key: str | None = None, timeout: float = 30.0,
    propagate_disconnect: bool = False,
) -> list[object] | None:
    """Read Lemonade's provider metadata, or return ``None`` when unreadable."""
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    try:
        response = httpx.get(
            f"{base_url}/api/v1/system-info", headers=headers, timeout=timeout
        )
    except httpx.HTTPError as exc:
        if propagate_disconnect and isinstance(exc, httpx.TransportError):
            raise
        return None
    if response.status_code >= 400:
        return None
    try:
        payload = response.json() or {}
    except ValueError:
        return None
    if not isinstance(payload, dict):
        return None
    cloud = payload.get("cloud")
    if not isinstance(cloud, dict) or "providers" not in cloud:
        return None
    providers = cloud["providers"]
    if not isinstance(providers, list):
        return None
    return providers


def cloud_provider_statuses(
    base_url: str, *, api_key: str | None = None, timeout: float = 30.0
) -> dict[str, CloudProviderStatus] | None:
    """Every provider state reported by Lemonade, or ``None`` when unknown.

    A missing discovery or key field stays unknown instead of becoming false.
    """
    rows = _cloud_provider_rows(base_url, api_key=api_key, timeout=timeout)
    if rows is None:
        return None
    found: dict[str, CloudProviderStatus] = {}
    for provider in rows:
        if not isinstance(provider, dict):
            return None
        name = str(provider.get("name") or "")
        if not name:
            return None
        discovered = provider.get("models_discovered")
        models_discovered = (
            discovered if type(discovered) is int and discovered >= 0 else None
        )
        auth = provider.get("auth_state")
        auth_state = auth if isinstance(auth, dict) else {}
        runtime = auth_state.get("runtime_key_set", provider.get("runtime_key_set"))
        env_var = auth_state.get("env_var_set", provider.get("env_var_set"))
        found[name] = CloudProviderStatus(
            models_discovered=models_discovered,
            runtime_key_set=runtime if type(runtime) is bool else None,
            env_var_set=env_var if type(env_var) is bool else None,
        )
    return found


def cloud_providers(
    base_url: str, *, api_key: str | None = None, timeout: float = 30.0,
    propagate_disconnect: bool = False,
) -> dict[str, WireFormat]:
    """Each registered cloud provider's wire format, from the running server.

    This is the only first-hand answer to "can this application call this
    model", and hard constraint #4 is why the question has to be asked rather
    than assumed. Several registrations are live on one Lemonade at once and
    they do not agree: on this machine ``amdoai`` and ``instinct-coder`` are
    OpenAI-wire and callable, while ``amdgw`` -- the same gateway, the
    ``/Anthropic/v1`` surface -- is not.

    Read from ``GET /api/v1/system-info`` under ``cloud.providers``; there is
    no dedicated providers endpoint (``/api/v1/providers`` is a 404).
    Unrecognised wire formats are dropped rather than guessed at, which makes
    an unknown provider unassignable instead of assignable-and-broken.
    """
    rows = _cloud_provider_rows(
        base_url, api_key=api_key, timeout=timeout, propagate_disconnect=propagate_disconnect,
    )
    if rows is None:
        return {}
    found: dict[str, WireFormat] = {}
    for provider in rows:
        if not isinstance(provider, dict):
            continue
        name = str(provider.get("name") or "")
        try:
            wire = WireFormat(str(provider.get("wire_format") or ""))
        except ValueError:
            continue
        if name:
            found[name] = wire
    return found


def available_models(
    base_url: str, *, api_key: str | None = None, timeout: float = 30.0,
    propagate_disconnect: bool = False,
) -> list[CatalogueEntry]:
    """Every model a tag could be pointed at, or nothing on failure.

    ``GET /models`` answers one row per *tag*, so the only model names it can
    ever carry are the ones config already assigned. A picker built from those
    can offer nothing you are not already using. This is the other half.

    Three filters, each of which is the difference between a picker that
    offers a working choice and one that offers a silent failure. All three
    come from probing a live server rather than from the API reference, which
    documents none of them -- see ``scripts/probe_available_models.py``:

    * **Most rows can serve a tag, but not all of them.** The ``chat`` label
      is the filter: the two embedding models here do not carry it, and
      assigning ``nomic-embed-text-v1-GGUF`` to ``summarize`` would dispatch
      a chat call at something with no chat surface.
    * **The catalogue is not local-only, and the row says which.** An earlier
      probe found only local models and concluded the catalogue could not hold
      cloud ones; on v2026.39.1 with provider keys set it holds 56 of them,
      carrying ``recipe: "cloud"`` and a ``cloud_provider`` naming the
      registration that discovered them. Reporting those as local -- which is
      what assuming the older shape did -- puts a Desktop icon beside
      ``amdoai.Claude-Opus-5``.
    * **An uncallable model is not a choice.** ``cloud_provider`` is looked up
      in the live registrations so an Anthropic-wire model is dropped here
      rather than offered and then refused, or worse, accepted and failing on
      the first real call.

    One thing this list deliberately does *not* promise: that every entry will
    answer. ``amdoai.Claude-*`` rows are advertised on the OpenAI surface and
    the gateway returns 500 for them there (#4) -- the provider is
    OpenAI-wire, so a direct call reaches it, and the deployment refuses.
    Nothing in the catalogue distinguishes that from a model that works, and
    guessing from the name would be a rule about one gateway's naming. It is
    left in because the failure is a loud ``UpstreamError`` on the next call
    rather than a silent wrong model, which is the line every filter above is
    drawn on.

    **That reasoning does not extend to ``chat``, and this paragraph used to
    read as though it did.** A loud failure later is an acceptable trade when
    the next call is one stage of a briefing. It is not when the next call is
    the chat window, where the failure is total and -- before issue #69 --
    unfixable from inside the application, since the only surface that could
    have repaired it is the picker that caused it. So ``chat`` is additionally
    *asked* at assignment time (``assignments.probe_tool_support``) rather
    than left to fail later. The filters here stay catalogue-only on purpose:
    they feed a panel, they must not cost a round trip per row, and a model
    that cannot serve tools is still a perfectly good ``rank`` model.

    Failure is empty rather than raised: this feeds a panel on the main view,
    and an unreachable sidecar costs the list, not the page.
    """
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    try:
        response = httpx.get(
            f"{base_url}/api/v1/models", headers=headers, timeout=timeout
        )
    except httpx.HTTPError as exc:
        if propagate_disconnect and isinstance(exc, httpx.TransportError):
            raise
        return []
    if response.status_code >= 400:
        return []

    wires = cloud_providers(
        base_url, api_key=api_key, timeout=timeout, propagate_disconnect=propagate_disconnect,
    )
    rows = (response.json() or {}).get("data") or []
    entries: list[CatalogueEntry] = []
    for row in rows:
        name = str(row.get("id") or "")
        recipe = str(row.get("recipe") or "")
        if not name or recipe == COLLECTION_RECIPE:
            continue
        if "chat" not in (row.get("labels") or []):
            continue
        provider_name = str(row.get("cloud_provider") or "")
        # The row's id is namespaced by the provider that discovered it, and
        # the bare name is what the provider itself answers to.
        model = name[len(provider_name) + 1 :] if provider_name else name
        entry = CatalogueEntry(
            name=name,
            model=model,
            provider_name=provider_name,
            recipe=recipe,
            downloaded=bool(row.get("downloaded")),
            wire_format=wires.get(provider_name) if provider_name else None,
            context_length=int(row.get("context_length") or 0),
        )
        if entry.dispatchable:
            entries.append(entry)
    return entries


def read_managed_catalogue(
    settings: Settings, endpoint: LemonadeEndpoint, api_key: str | None,
) -> tuple[LemonadeEndpoint, list[CatalogueEntry]]:
    """Read both catalogue resources from one endpoint, recovering at most once."""
    from ..sidecar import recover_endpoint

    def read(current: LemonadeEndpoint) -> list[CatalogueEntry]:
        return available_models(current.base_url, api_key=api_key, propagate_disconnect=True)

    try:
        return endpoint, read(endpoint)
    except httpx.TransportError:
        replacement = recover_endpoint(settings, endpoint)
        if replacement is None:
            raise
    try:
        return replacement, read(replacement)
    except httpx.TransportError:
        endpoint_resolver.invalidate(replacement)
        raise
