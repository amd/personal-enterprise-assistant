# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Registering the cloud provider with Lemonade.

Normal model completions go to local Lemonade, which holds the Gateway
credential and forwards. Public web search is a separate Responses API path
(``web_search.gateway``) that reuses ``resolve_key`` below directly. Lemonade is what
makes one ``/chat/completions`` endpoint able to serve local and cloud models
alike, by name, with no separate path for either. It also means the gateway
key has to get *into* Lemonade, and for a long time nothing
here did that: ``ModelSettings.cloud_base_url``, ``cloud_auth_header`` and
``cloud_auth_prefix`` existed and were read by nobody, the key sat in our vault
unused, and the real registration was a curl command pasted out of the README.

Two facts from the live API make this worth a command rather than a note:

**The provider registration persists; the key does not.** ``POST /v1/install``
writes ``base_url`` and the header settings to Lemonade's ``config.json``, but
an ``api_key`` given to either endpoint lives in ``lemond`` process memory and
is **cleared on restart**. So this is not a one-time setup step -- it has to be
re-asserted against any Lemonade we did not start ourselves. When we *do* spawn
the sidecar we can instead pass ``LEMONADE_<PROVIDER>_API_KEY`` in its
environment, which survives for that process's lifetime.

**An environment variable wins, silently by design.** If
``LEMONADE_<PROVIDER>_API_KEY`` is set in ``lemond``'s environment, supplying a
key here returns 409 (or a ``warning`` on the install path) and the supplied
key is ignored. That is Lemonade's guarantee to an operator who provisioned a
house key; it is reported rather than treated as failure.

``models_discovered`` is the only honest success signal. Registration returns
200 with ``models_discovered: 0`` when no key was resolvable -- the provider is
registered and unusable, which looks like success everywhere except that field.
"""

from __future__ import annotations

import os
from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal, Protocol
from urllib.parse import urljoin

import httpx

from ..config import ModelSettings, Settings, validate_cloud_base_url
from ..net.tls import ssl_context

if TYPE_CHECKING:
    from ..deployment import ConnectionSpec
    from ..storage.connection_accounts import ConnectionAccount

TIMEOUT_S = 60.0


@dataclass(frozen=True, slots=True)
class Registration:
    """What Lemonade reports after being told about a provider."""

    provider: str
    base_url: str
    models_discovered: int
    env_var_set: bool = False
    runtime_key_set: bool = False
    warning: str = ""
    # Whether *we* sent a key on this call. Without it the other two flags
    # cannot distinguish "our vault supplied this" from "Lemonade already had
    # one in memory", and those differ in the way that matters: only the first
    # one survives a `lemond` restart.
    key_supplied: bool = False

    @property
    def usable(self) -> bool:
        """Whether a routed cloud call can actually land.

        Keyed off discovered models rather than the HTTP status: a provider
        with no resolvable key registers perfectly well and serves nothing.
        """
        return self.models_discovered > 0

    @property
    def survives_restart(self) -> bool:
        """Whether this will still work after Lemonade is restarted.

        An env var does. A key we hold does, because we can re-send it. A key
        only Lemonade remembers does not, and there is nothing to re-send.
        """
        return self.env_var_set or self.key_supplied

    def describe(self) -> str:
        if not self.usable:
            if self.env_var_set:
                return f"{self.provider}: registered, but the env var's key found no models"
            return f"{self.provider}: registered with no usable key -- 0 models discovered"

        if self.env_var_set:
            source = "env var"
        elif self.key_supplied:
            source = "stored key"
        else:
            source = "a key Lemonade is holding in memory"
        return f"{self.provider}: {self.models_discovered} models ({source})"


def env_var_name(provider: str) -> str:
    """The variable Lemonade reads for this provider, and prefers over any
    key handed to the API."""
    return f"LEMONADE_{provider.upper()}_API_KEY"


def onboarding_providers(settings: Settings) -> tuple[str, ...]:
    """Every cloud provider this install might need a key for, default first.

    One function rather than three copies of this logic, because the CLI's
    gateway command, the onboarding route and the sidecar's re-assert loop all
    need the same list and must never disagree about it.

    Three sources, in order:

    1. The **default** (``settings.models.cloud_provider_name``) always leads,
       even though no ``ModelSpec`` need name it explicitly -- every tag not
       carrying its own ``provider_name`` dispatches there, so it is never
       optional.
    2. Every ``ModelSpec.provider_name`` in assignment order, deduplicated: a
       tag newly pointed at a third provider is picked up with no further code
       change, because every caller reads this function rather than keeping a
       list of its own.
    3. **Every provider in ``KNOWN_SECONDARY_BASE_URLS``, whether or not a tag
       currently points at one.**

    Source 3 closes a chicken-and-egg that stranded the on-prem tier outright.
    With only sources 1 and 2, a provider is registered *because* a tag is
    assigned to it -- but a tag can only be assigned to a model the catalogue
    holds, and an unregistered provider discovers nothing, so the catalogue
    holds none of its models. Measured live on 2026-10-15: one click on the
    Turbo routing profile moved ``summarize`` off ``amdonprem``, the provider
    dropped out of this list, the sidecar stopped registering it ("Skipping
    cloud discovery for 'amdonprem': no API key resolvable" in lemond's own
    log), and every attempt to move a job back to on-prem was refused -- with
    no sequence of UI actions able to recover it.

    We know these providers' base URL, auth header, wire format and key
    already (that is what makes them "known"), so there is nothing to wait for
    a tag to tell us. An assignment is how a provider gets *used*; it was
    never evidence of whether it should be *reachable*.
    """
    if not settings.models.cloud_base_url:
        return ()
    providers = [settings.models.cloud_provider_name]
    for spec in settings.models.assignments.values():
        if (spec.provider_name and not spec.provider_name.startswith("cos-")
                and spec.provider_name not in providers):
            providers.append(spec.provider_name)
    for provider in KNOWN_SECONDARY_BASE_URLS:
        if provider not in providers:
            providers.append(provider)
    return tuple(providers)


# Known secondary cloud providers, and the one thing about them that is not
# in `ModelSettings`: their base URL. Auth header, prefix and wire format are
# assumed identical to the default provider's -- the same AMD gateway, a
# different deployment surface -- which is also why the key has turned out
# identical to the default's on every install seen so far. Not a general
# N-provider mechanism: exactly one entry, because that is exactly how many
# of these exist today.
KNOWN_SECONDARY_BASE_URLS: dict[str, str] = {
    "amdonprem": "/OnPrem",
}


# -- which key a provider uses --------------------------------------------


#: Which key each provider uses, **by name**. The one place that says two
#: providers share a credential.
#:
#: This used to be implicit and wrong: the key was stored under
#: ``cloud.<provider>.key``, one entry per provider, which asserts that every
#: provider has its own key. Both entries below are the same AMD subscription
#: key served on two surfaces (``/OpenAI`` and ``/OnPrem``), so an install that
#: pasted it once had ``cloud.amdoai.key`` and nothing for ``amdonprem`` --
#: on-prem then registered with no key, discovered zero models, and every
#: on-prem assignment was refused with a 422 blaming the *model*. Measured on
#: this machine: ``amdoai`` 50 models and ``amdonprem`` 0 on one Lemonade,
#: ``amdonprem`` 15 on another where the same key had been asserted by hand.
#:
#: The name is deliberately not either provider's. ``amdoai`` would read as
#: "the amdoai key" while on-prem quietly used it too, which is the confusion
#: this map removes rather than renames.
#:
#: A provider absent from this map keeps its own name, so a deployment that
#: renames ``cloud_provider_name`` still resolves to ``cloud.<provider>.key``
#: exactly as before. A future provider with a genuinely separate credential
#: is **one entry** here (``"vendorx": "vendorx"``) and nothing else: the
#: resolver, the registration loop, the health rows and the onboarding screen
#: all derive from this map.
KEY_NAME: dict[str, str] = {
    "amdoai": "amd-gateway",
    "amdonprem": "amd-gateway",
}

#: What to call each key where a person reads it. The registry name is right
#: for a *provider* -- it is the string Lemonade answers to, so it is what
#: someone needs when the screen is not the surface they end up using -- but a
#: key is not addressed anywhere outside this app, so there is nothing to
#: match and a plain English name is simply clearer above a paste box.
KEY_LABEL: dict[str, str] = {
    "amd-gateway": "Gateway key",
}

#: Providers this build no longer registers, whose stored keys are therefore
#: dead weight. ``instinct-coder`` left ``onboarding_providers`` when
#: ``Tag.SUMMARIZE`` moved to ``amdonprem`` (its appliance is published under a
#: CA ``lemond`` does not trust -- see ``desktop/.../tiers.ts``), but nothing
#: removed the key it had already stored. Purged by ``migrate_key_names``.
RETIRED_PROVIDERS: tuple[str, ...] = ("instinct-coder",)

KeySource = Literal["env", "stored", "none"]


class KeyStore(Protocol):
    """The slice of ``auth.secrets.SecretStore`` this module uses.

    A protocol rather than the class, so ``models`` keeps its current import
    surface and a test can pass a dict-backed stub without touching the
    machine's real credential store.
    """

    def get(self, key: str) -> str | None: ...

    def set(self, key: str, value: str) -> None: ...

    def delete(self, key: str) -> None: ...


def key_name(provider: str) -> str:
    """The name of the key ``provider`` uses -- see ``KEY_NAME``."""
    return KEY_NAME.get(provider, provider)


def key_label(name: str) -> str:
    """What to call the key named ``name`` in the interface."""
    return KEY_LABEL.get(name, f"{name} key")


def key_store_name(provider: str) -> str:
    """Where that key lives in the vault.

    ``cloud.<key name>.key``, **not** ``cloud.<provider>.key``. Two providers
    sharing a key share this string, which is the whole point: there is one
    entry to paste, one to remove, and no second copy to go stale.
    """
    return f"cloud.{key_name(provider)}.key"


@dataclass(frozen=True, slots=True)
class ResolvedKey:
    """Which key a provider will actually use, and where it came from."""

    provider: str
    #: Always ``env_var_name(provider)``, present whatever the source, because
    #: the onboarding screen offers it as the alternative in every state.
    env_var: str
    key: str = ""
    source: KeySource = "none"

    @property
    def usable(self) -> bool:
        return bool(self.key)


def resolve_key(provider: str, store: KeyStore) -> ResolvedKey:
    """The **only** function that answers "which key does this provider use".

    Two sources, strict precedence, and no third:

    1. ``LEMONADE_<PROVIDER>_API_KEY`` in *our own* process environment.
       ``lemond`` inherits what we spawn it with, so a variable set here is a
       real key and wins silently over anything stored -- by Lemonade's own
       design, which answers 409 to a key supplied alongside one. This
       application never writes or clears that variable; only the user does.
    2. The key stored under this provider's *name* (``key_store_name``), put
       there by onboarding and removed by onboarding.

    Neither is ``"none"``, which is the only honest reading of "nothing is
    configured".

    **Resolved at use time, never copied.** An earlier design filled in a
    secondary provider's own vault entry from the default's key at the moment
    a key was pasted (``auth.connect._auto_provision_secondaries``). That ran
    only on the paste path, so an install onboarded before it shipped never
    got one -- and where it did run, it left a duplicate that would keep
    serving the old subscription after a re-paste. Three call sites each
    re-implemented the lookup and disagreed about it; that divergence was the
    defect, not the missing value, which is why every caller now comes here.
    """
    var = env_var_name(provider)
    from_env = os.environ.get(var)
    if from_env:
        return ResolvedKey(provider=provider, env_var=var, key=from_env, source="env")

    stored = store.get(key_store_name(provider))
    if stored:
        return ResolvedKey(provider=provider, env_var=var, key=stored, source="stored")

    return ResolvedKey(provider=provider, env_var=var)


def key_names(settings: Settings) -> tuple[str, ...]:
    """Every distinct key this install needs, in first-seen provider order.

    What the onboarding screen draws a paste box for: one box per *key*, not
    per provider, so two providers sharing a credential ask for it once. The
    order follows ``onboarding_providers`` so the default gateway's key leads.
    """
    names: list[str] = []
    for provider in onboarding_providers(settings):
        name = key_name(provider)
        if name not in names:
            names.append(name)
    return tuple(names)


def providers_using(name: str, settings: Settings) -> tuple[str, ...]:
    """Which providers the key called ``name`` serves. The inverse of
    ``key_name``, for reporting a key's blast radius before it is removed."""
    return tuple(p for p in onboarding_providers(settings) if key_name(p) == name)


def migrate_key_names(store: KeyStore, settings: Settings) -> list[str]:
    """Move any per-provider key onto its key *name*, once. Returns what moved.

    One-way and idempotent: a key already present under the new name is left
    alone and the old entry is simply removed, so running this twice is a
    no-op and a fresh install with nothing stored does nothing at all.

    The value is written before the old entry is deleted, never the reverse --
    a crash between the two leaves a duplicate, which ``resolve_key`` ignores,
    rather than no key at all.

    ``RETIRED_PROVIDERS`` are deleted outright rather than migrated: nothing
    registers them, so carrying their keys forward would preserve exactly the
    orphan this is clearing.
    """
    moved: list[str] = []
    for provider in onboarding_providers(settings):
        old, new = f"cloud.{provider}.key", key_store_name(provider)
        if old == new:
            continue
        value = store.get(old)
        if value is None:
            continue
        if not store.get(new):
            store.set(new, value)
            moved.append(new)
        store.delete(old)

    for provider in RETIRED_PROVIDERS:
        store.delete(f"cloud.{provider}.key")
    return moved


def _install(
    lemonade_base_url: str,
    *,
    provider: str,
    base_url: str,
    verified_account: tuple[ConnectionSpec, ConnectionAccount] | None = None,
    auth_header: str,
    auth_prefix: str,
    wire_format: str,
    api_key: str | None,
    lemonade_key: str | None,
    timeout: float,
) -> Registration:
    """``POST /api/v1/install``, shared by the default provider and any named
    secondary one -- the request shape is identical, only which provider and
    which base URL differ. ``lemonade_base_url`` is Lemonade's own address;
    ``base_url`` is the gateway's. Conflating the two produces an APIM 404
    that reads like an auth failure, which is why they are named apart.
    """
    # Model copies and in-place updates can bypass Pydantic field validation.
    # Validate before handing either a gateway URL or key to Lemonade, including
    # registrations sourced from KNOWN_SECONDARY_BASE_URLS.
    if verified_account is None:
        base_url = validate_cloud_base_url(base_url)
    else:
        spec, account = verified_account
        from .configured_gateways import account_route_endpoints
        if (account_route_endpoints(spec, account).get(provider) != base_url
                or spec.type != "gateway" or not account.usable(spec)):
            raise ValueError("Provider endpoint differs from the verified connection")
    headers = {"Content-Type": "application/json"}
    if lemonade_key:
        headers["Authorization"] = f"Bearer {lemonade_key}"

    body: dict[str, Any] = {
        "backend": "cloud",
        "provider": provider,
        "base_url": base_url,
        "auth_header_name": auth_header,
        "auth_header_prefix": auth_prefix,
        "wire_format": wire_format,
    }
    # Omitted rather than sent empty: Lemonade applies optional fields only
    # when present, so leaving it out preserves a key already in memory
    # instead of clearing it.
    if api_key:
        body["api_key"] = api_key

    response = httpx.post(
        f"{lemonade_base_url.rstrip('/')}/api/v1/install",
        json=body,
        headers=headers,
        verify=ssl_context(),
        timeout=timeout,
    )
    if response.status_code >= 400:
        raise ValueError(f"Lemonade refused provider registration (HTTP {response.status_code})")

    payload = response.json() if response.text.strip() else {}
    auth = payload.get("auth_state") or {}
    return Registration(
        provider=str(payload.get("provider") or provider),
        base_url=str(payload.get("base_url") or base_url),
        models_discovered=int(payload.get("models_discovered") or 0),
        env_var_set=bool(auth.get("env_var_set")),
        runtime_key_set=bool(auth.get("runtime_key_set")),
        warning=str(payload.get("warning") or ""),
        key_supplied=bool(api_key),
    )


def register_cloud_provider(
    base_url: str,
    settings: ModelSettings,
    *,
    api_key: str | None = None,
    lemonade_key: str | None = None,
    timeout: float = TIMEOUT_S,
) -> Registration:
    """Tell Lemonade about the gateway, and hand it the key if we have one.

    ``base_url`` is Lemonade's own address; ``settings.cloud_base_url`` is the
    gateway's. Conflating the two produces an APIM 404 that reads like an auth
    failure, which is why they are named apart everywhere in this module.
    """
    return _install(
        base_url,
        provider=settings.cloud_provider_name,
        base_url=settings.cloud_base_url,
        auth_header=settings.cloud_auth_header,
        auth_prefix=settings.cloud_auth_prefix,
        wire_format=settings.cloud_wire_format.value,
        api_key=api_key,
        lemonade_key=lemonade_key,
        timeout=timeout,
    )


def install_known_provider(
    lemonade_base_url: str,
    settings: ModelSettings,
    provider: str,
    *,
    api_key: str,
    lemonade_key: str | None = None,
    timeout: float = TIMEOUT_S,
) -> Registration:
    """Fully install a known secondary provider -- base URL, headers, wire
    format and key -- the same shape ``register_cloud_provider`` gives the
    default.

    ``set_cloud_key`` cannot do this: it only re-sends a key to a provider
    Lemonade already knows, and this is for the one that has never been
    installed at all -- the gap that left ``summarize`` permanently 404ing on
    every machine that was not the one this was first set up on by hand.
    Reuses the default provider's auth header, prefix and wire format: same
    AMD gateway, a different deployment surface.

    A ``KeyError`` for a provider this function does not know the base URL
    for is a caller bug -- every call site reaches here only for names in
    ``KNOWN_SECONDARY_BASE_URLS`` -- not a user-facing failure to report
    gently.
    """
    return _install(
        lemonade_base_url,
        provider=provider,
        base_url=urljoin(settings.cloud_base_url, KNOWN_SECONDARY_BASE_URLS[provider]),
        auth_header=settings.cloud_auth_header,
        auth_prefix=settings.cloud_auth_prefix,
        wire_format=settings.cloud_wire_format.value,
        api_key=api_key,
        lemonade_key=lemonade_key,
        timeout=timeout,
    )


@dataclass(frozen=True, slots=True)
class Cleared:
    """What Lemonade reports after being told to drop a provider's key."""

    provider: str
    #: Whether this call actually removed a key Lemonade was holding. False
    #: when it had none -- which is success, not failure.
    cleared: bool = False
    #: An env var still supplies this provider. Clearing the runtime key does
    #: nothing then, and the remedy is the user's shell, not this app.
    env_var_set: bool = False
    #: Why the key could not be cleared, when it could not be. Empty on
    #: success. Never upstream prose -- see `forget_gateway_key`.
    detail: str = ""

    @property
    def purged(self) -> bool:
        """Whether no runtime key for this provider remains."""
        return not self.env_var_set and not self.detail


def clear_cloud_key(
    base_url: str,
    provider: str,
    *,
    lemonade_key: str | None = None,
    timeout: float = TIMEOUT_S,
) -> Cleared:
    """Drop the key Lemonade holds in memory for one provider.

    **This endpoint exists, and an earlier comment here said it did not.**
    That claim cost a real defect: removing a key from our vault left Lemonade
    serving cloud calls from the copy in its own process, so the onboarding
    screen said "no key" while a sync routed to the gateway perfectly well.
    Measured in `lemond`'s own route table -- ``/api/v1/cloud/auth/(.+)``,
    handled by ``handle_cloud_auth_clear``, documented in the shipped CLI as
    "Clear the runtime API key (env var unaffected)" and answering with
    ``cleared_runtime_key``.

    Note what it does **not** touch, which is the parenthesis in Lemonade's
    own help text: a key supplied by ``LEMONADE_<PROVIDER>_API_KEY`` is not a
    runtime key and survives this call, by design. ``env_var_set`` carries
    that back rather than letting it read as a failed purge.

    Never raises. A key that cannot be cleared is reported in ``detail`` and
    left to the caller to describe, because the caller is mid-way through a
    delete that has already partly succeeded -- the vault entry is gone -- and
    an exception there would strand the user with no statement of what is
    still true.
    """
    headers = {"Content-Type": "application/json"}
    if lemonade_key:
        headers["Authorization"] = f"Bearer {lemonade_key}"

    url = f"{base_url.rstrip('/')}/api/v1/cloud/auth/{provider}"
    try:
        response = httpx.request(
            "DELETE", url, headers=headers, verify=ssl_context(), timeout=timeout
        )
    except Exception as exc:
        # The type, never the message: an httpx error can quote the request it
        # was building, and this one carries an Authorization header.
        return Cleared(
            provider=provider,
            detail=f"Lemonade could not be reached ({type(exc).__name__}).",
        )

    if response.status_code == 404:
        # Either the provider is not registered or this build predates the
        # route. Both mean the same thing to a caller: we did not clear it.
        return Cleared(
            provider=provider,
            detail=f"Lemonade does not know the provider {provider!r}.",
        )
    if response.status_code >= 400:
        return Cleared(
            provider=provider,
            detail=f"Lemonade refused to clear the key (HTTP {response.status_code}).",
        )

    body = response.json() if response.text.strip() else {}
    auth = body.get("auth_state") or {}
    return Cleared(
        provider=str(body.get("provider") or provider),
        cleared=bool(body.get("cleared_runtime_key")),
        env_var_set=bool(auth.get("env_var_set")),
    )


def set_cloud_key(
    base_url: str,
    provider: str,
    api_key: str,
    *,
    lemonade_key: str | None = None,
    timeout: float = TIMEOUT_S,
) -> Registration:
    """Re-assert the key for an already-registered provider.

    Separate from registration because this is the one that has to run again:
    the key is process memory, so attaching to a Lemonade that restarted leaves
    a registered provider serving nothing until this is called.
    """
    headers = {"Content-Type": "application/json"}
    if lemonade_key:
        headers["Authorization"] = f"Bearer {lemonade_key}"

    response = httpx.post(
        f"{base_url.rstrip('/')}/api/v1/cloud/auth",
        json={"provider": provider, "api_key": api_key},
        headers=headers,
        verify=ssl_context(),
        timeout=timeout,
    )
    if response.status_code == 404:
        raise ValueError(
            f"{provider!r} is not registered with Lemonade. Register it first."
        )
    if response.status_code == 409:
        # Not a failure: an operator's env var is meant to win. Report it so
        # "my key did nothing" is visible rather than mysterious.
        body = response.json().get("error", {}) if response.text.strip() else {}
        return Registration(
            provider=provider,
            base_url="",
            models_discovered=0,
            env_var_set=True,
            warning=str(body.get("message") or "the env var took precedence"),
        )
    if response.status_code >= 400:
        raise ValueError(f"Lemonade refused the key: {response.text[:300]}")

    body = response.json() if response.text.strip() else {}
    auth = body.get("auth_state") or {}
    return Registration(
        provider=str(body.get("provider") or provider),
        base_url="",
        models_discovered=int(body.get("models_discovered") or 0),
        env_var_set=bool(auth.get("env_var_set")),
        runtime_key_set=bool(auth.get("runtime_key_set")),
        key_supplied=True,
    )


def reassert_provider(
    lemonade_base_url: str,
    settings: ModelSettings,
    provider: str,
    key: str,
    *,
    is_default: bool,
    lemonade_key: str | None = None,
    timeout: float = TIMEOUT_S,
) -> Registration:
    """Send ``key`` wherever ``provider`` needs it, whatever that call is.

    The one place that decides which of the three functions above a provider
    needs, so the sidecar's startup loop and ``cos lemonade provider`` are the
    same logic rather than two copies that can quietly disagree.

    The default always gets the full install, because its base URL, auth
    header and wire format live in ``settings`` and nothing else has ever
    told Lemonade about it. A non-default provider is assumed already
    registered -- ``set_cloud_key`` is cheaper and is all a provider that is
    only losing its key on restart ever needs -- but when it is not (a fresh
    Lemonade, or one that has simply never seen this provider), ``
    set_cloud_key`` says so in exactly one way: a 404 turned into
    ``ValueError("... is not registered with Lemonade. Register it first.")``.
    That message, and only that one, is what triggers the fallback to
    ``install_known_provider`` -- any other ``ValueError`` (a bad key, an
    unreachable gateway) still propagates, because retrying as an install
    would not fix either. A provider this function does not know a base URL
    for cannot fall back at all and the original error propagates, which is
    today's behaviour unchanged.
    """
    if is_default:
        return register_cloud_provider(
            lemonade_base_url, settings, api_key=key, lemonade_key=lemonade_key, timeout=timeout
        )
    try:
        return set_cloud_key(
            lemonade_base_url, provider, key, lemonade_key=lemonade_key, timeout=timeout
        )
    except ValueError as exc:
        if provider not in KNOWN_SECONDARY_BASE_URLS or "not registered" not in str(exc):
            raise
        return install_known_provider(
            lemonade_base_url,
            settings,
            provider,
            api_key=key,
            lemonade_key=lemonade_key,
            timeout=timeout,
        )


@dataclass(frozen=True, slots=True)
class ProviderOutcome:
    """What happened when one provider was handed its key."""

    provider: str
    resolved: ResolvedKey
    registration: Registration | None = None
    #: Why the attempt failed, when it did. Never empty alongside a
    #: registration; never set when the key could not be resolved at all --
    #: that is ``resolved.source == "none"``, which is not a failure to report
    #: as one.
    #:
    #: **Built from Lemonade's own response body, so it is not safe to show a
    #: user verbatim** -- it is not credential material, but it is not vetted
    #: for it either. Callers that report to a user quote ``error_type``; this
    #: field is for matching a known case (the 404 "not registered") and for
    #: the event log.
    error: str = ""
    #: The exception's class name, which *is* safe to show -- see ``error``.
    error_type: str = ""

    @property
    def attempted(self) -> bool:
        return self.resolved.usable

    @property
    def usable(self) -> bool:
        return self.registration is not None and self.registration.usable


def assert_providers(
    lemonade_base_url: str,
    settings: Settings,
    store: KeyStore,
    *,
    lemonade_key: str | None = None,
    only: Sequence[str] | None = None,
    timeout: float = TIMEOUT_S,
) -> list[ProviderOutcome]:
    """Hand every onboarded provider its key, and report what each one said.

    The one loop behind the sidecar's startup registration, ``cos lemonade
    provider`` and the paste path in ``auth.connect``. All three used to walk
    ``onboarding_providers`` themselves and resolve keys slightly differently;
    that divergence is what left ``amdonprem`` permanently keyless on an
    install whose key had been pasted before the copy-on-paste shim shipped.

    **Never raises**, and each provider gets its own ``try``. The sidecar
    calls this from a daemon thread where an escaping exception is invisible,
    and one provider's bad key or unreachable gateway must not cost the next
    one its turn -- or stop the API, the stream and the schedule from coming
    up.

    **Writes nothing to the store.** Keys are resolved per call, so there is
    no path here that can create a second copy of a shared credential.

    ``only`` narrows the loop to named providers -- the paste path uses it to
    register exactly the providers the pasted key serves
    (``providers_using``), rather than re-asserting a second key that has
    nothing to do with what was just pasted.
    """
    default = settings.models.cloud_provider_name
    wanted = None if only is None else set(only)
    outcomes: list[ProviderOutcome] = []

    for provider in onboarding_providers(settings):
        if wanted is not None and provider not in wanted:
            continue

        resolved = resolve_key(provider, store)
        if not resolved.usable:
            outcomes.append(ProviderOutcome(provider=provider, resolved=resolved))
            continue

        try:
            registration = reassert_provider(
                lemonade_base_url,
                settings.models,
                provider,
                resolved.key,
                is_default=(provider == default),
                lemonade_key=lemonade_key,
                timeout=timeout,
            )
        except Exception as exc:
            outcomes.append(
                ProviderOutcome(
                    provider=provider,
                    resolved=resolved,
                    error=str(exc)[:200],
                    error_type=type(exc).__name__,
                )
            )
            continue

        outcomes.append(
            ProviderOutcome(provider=provider, resolved=resolved, registration=registration)
        )

    if only is None:
        from .configured_gateways import reconcile

        outcomes.extend(reconcile(lemonade_base_url, settings, lemonade_key, timeout))
    return outcomes
