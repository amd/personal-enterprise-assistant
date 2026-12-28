# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Bringing the packaged Lemonade up with the service.

``LemonadeSupervisor.start()`` has always done the right thing -- attach to a
healthy instance, spawn the staged bundle otherwise, tie the child tree to a
Job Object so backends can never orphan -- and **nothing ever called it**.
Every call site used ``find_existing()``, which only attaches. So on a machine
that had never run Lemonade, ``_lemonade_url`` returned ``""``, the router was
never built, and classify, extract, rank, review and narrate all *skipped
silently*: a sync that fetched mail and produced no tasks, no reviews, no
index, and no error anywhere.

It worked in development only because a developer's machine already has a
lemond running. It was never going to work on a colleague's.

**Off the startup path, deliberately.** ``start()`` polls for readiness for up
to ``startup_timeout_s`` -- 120 seconds by default. Calling it inline from the
lifespan would hold the API's bind open for that whole window, which is
precisely the cold-start race the desktop app was just taught to survive: the
client waits 45 seconds before giving up, so a two-minute synchronous spawn
would turn a fixed bug back into a worse one. The thread is what keeps "the
API answers immediately" and "Lemonade comes up on its own" from being a
trade.

**It must not be able to fail the service.** An unstaged bundle raises
``ConfigError``; a spawn can time out; a machine can be out of memory. None of
those is a reason for the API, the SSE stream and the schedule not to run --
the degraded state they produce is exactly the one this application already
handles everywhere, where the model stages skip and the briefing says so.

**Shutdown stops only what we started.** ``stop()`` returns early for an
``ATTACHED`` instance, so a user's own Lemonade is never killed by our exit.
That is also why the supervisor is held for the process lifetime rather than
constructed per call: on Windows the Job Object handle *is* the thing that
kills the child tree, and dropping the supervisor early would close it.

**Also where the gateway key gets re-asserted, every start.**
``models/provider.py``'s docstring already states the underlying fact: the
provider *registration* persists to lemond's ``config.json``, but the
``api_key`` lives in ``lemond`` process memory and is cleared on restart. For
a long time nothing on this path ever sent it again, so a desktop-only
install -- one that never runs ``cos lemonade provider`` by hand -- served
cloud models exactly once, until the first reboot, and then silently never
again. ``run()`` below re-sends the stored key after every healthy start,
attached or spawned alike, which is the only way this stays true across a
restart we did not cause.
"""

from __future__ import annotations

import threading

from . import first_launch
from .config import Settings
from .diagnostics import failure
from .events import emit
from .models.lemonade import (
    LemonadeEndpoint,
    LemonadeSupervisor,
    Mode,
    StatusBudget,
    endpoint_resolver,
)
from .platforms import MACOS


def build_supervisor(settings: Settings) -> LemonadeSupervisor:
    """A supervisor pointed at the staged bundle. Cheap; starts nothing."""
    from .api.paths import bundle_root
    from .auth.secrets import SecretStore
    from .models.lemonade import Bundle, BundleSource

    return LemonadeSupervisor(
        Bundle(bundle_root(), BundleSource.from_settings(settings.lemonade)),
        api_key=SecretStore().ensure_random("lemonade.api_key"),
        preferred_port=settings.lemonade.preferred_port,
        attach_ports=tuple(settings.lemonade.attach_ports),
        startup_timeout_s=settings.lemonade.startup_timeout_s,
    )


def resolve_endpoint(
    settings: Settings,
    *,
    budget: StatusBudget | None = None,
    raise_for_auth: bool = False,
) -> LemonadeEndpoint | None:
    """The process-local default endpoint for this discovery configuration."""
    return endpoint_resolver.resolve(
        build_supervisor(settings), budget=budget, raise_for_auth=raise_for_auth,
    )


def recover_endpoint(
    settings: Settings, failed: LemonadeEndpoint, *, budget: StatusBudget | None = None
) -> LemonadeEndpoint | None:
    """Forget a disconnected default endpoint and discover its replacement."""
    endpoint_resolver.invalidate(failed)
    return resolve_endpoint(settings, budget=budget)


def _reassert_cloud_provider(base_url: str, settings: Settings) -> None:
    """Re-send every onboarded provider's key Lemonade forgot on its own restart.

    See the module docstring. ``assert_providers`` owns the loop -- which
    providers, which key each one uses, and which of the three registration
    calls it needs -- so this function is reporting only. That split is not
    tidiness: this loop, ``cos lemonade provider`` and the paste path used to
    each resolve keys their own way, and the one that disagreed left
    ``amdonprem`` keyless on every install whose key predated the fix.

    ``source`` is emitted alongside the registration because "on-prem came up
    on the gateway key" and "on-prem came up on its own environment variable"
    are different facts about the same success, and only the log records
    which. ``skipped`` now means genuinely nothing configured -- no variable
    and no stored key -- rather than "this provider has no entry of its own".
    """
    from .auth.secrets import SecretStore
    from .models.provider import assert_providers, migrate_key_names

    store = SecretStore()
    # Before anything is resolved: a key stored under the old per-provider
    # name is invisible to `resolve_key`, so an un-migrated install would
    # report every provider as unconfigured and quietly stop serving cloud
    # calls it served yesterday.
    for moved in migrate_key_names(store, settings):
        emit("lemonade.key.migrated", name=moved)

    for outcome in assert_providers(
        base_url, settings, store, lemonade_key=store.get("lemonade.api_key")
    ):
        if not outcome.attempted:
            emit("lemonade.provider.skipped", provider=outcome.provider, reason="no_key")
            continue
        if outcome.error:
            emit("lemonade.provider.failed", provider=outcome.provider, error=outcome.error)
            continue

        registration = outcome.registration
        if registration is None:  # pragma: no cover - attempted and no error
            continue
        emit(
            "lemonade.provider.registered",
            provider=outcome.provider,
            source=outcome.resolved.source,
            models_discovered=registration.models_discovered,
            env_var_set=registration.env_var_set,
        )


def _attach_fallback(supervisor: LemonadeSupervisor, base_url: str, settings: Settings) -> None:
    """Let model preparation fetch what this Lemonade cannot (macOS)."""
    from .models.activities import activities_for
    from .models.direct_download import DirectDownload

    # A restart clears the provider keys, as any restart does.
    activities_for(base_url, api_key=supervisor.api_key).fallback = DirectDownload(
        supervisor, restarted=lambda: _reassert_cloud_provider(base_url, settings)
    )


def start_in_background(supervisor: LemonadeSupervisor, settings: Settings) -> threading.Thread:
    """Attach-or-spawn, without making anything wait for it.

    A daemon thread: if the service is going down there is nothing to be
    gained by blocking exit on a sidecar that is still negotiating startup,
    and the Job Object kills the child tree with the process regardless.
    """

    def run() -> None:
        if first_launch.packaged():
            try:
                first_launch.stage_lemonade(supervisor.bundle, settings)
            except Exception as exc:
                # An earlier copy, or a Lemonade already running, may still work.
                failure("lemonade.staging_failed", exc)
        try:
            status = supervisor.start()
        except Exception as exc:
            failure("lemonade.autostart_failed", exc)
            # Never fatal -- see the module docstring. Reported rather than
            # swallowed, because "no model stages ran" is otherwise one of the
            # quietest failures this application has.
            emit("lemonade.autostart.failed", error=str(exc)[:200])
            return
        if status.mode is Mode.DOWN:
            emit("lemonade.autostart.down", detail=status.detail)
            return
        # `status.healthy` rather than trusting a non-DOWN mode: an attached
        # instance that answered "unauthorized" is `Mode.ATTACHED` with
        # `base_url=None` (`find_existing`), and there is no address to
        # register anything against.
        if status.healthy and status.base_url:
            endpoint_resolver.remember(supervisor, status)
            if first_launch.packaged() and status.mode is Mode.SPAWNED:
                first_launch.configure_lemonade(
                    supervisor.bundle, status.port, supervisor.api_key, settings
                )
            _reassert_cloud_provider(status.base_url, settings)
            if MACOS and status.mode is Mode.SPAWNED:
                _attach_fallback(supervisor, status.base_url, settings)

    thread = threading.Thread(target=run, name="lemonade-autostart", daemon=True)
    thread.start()
    return thread
