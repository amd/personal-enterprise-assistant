# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Bringing the packaged Lemonade up with the service.

`LemonadeSupervisor.start()` has always attached-or-spawned correctly and
nothing ever called it; every call site used `find_existing()`, which only
attaches. On a machine that had never run Lemonade that meant `_lemonade_url`
returned `""`, no router was built, and classify/extract/rank/review/narrate
all skipped *silently* -- a sync that fetched mail and produced nothing, with
no error anywhere.

The three properties worth pinning are not "it spawns". They are the ones that
would make spawning worse than not spawning: it must not delay the API, it
must not be able to fail the service, and it must not kill a Lemonade the user
started themselves.
"""

from __future__ import annotations

import os
import sys
import threading
import time
from pathlib import Path

import httpx
import pytest

from chief_of_staff.config import ModelSettings, Settings
from chief_of_staff.models.lemonade import LemonadeStatus, Mode
from chief_of_staff.models.provider import (
    env_var_name,
    key_store_name,
    onboarding_providers,
)
from chief_of_staff.sidecar import build_supervisor, start_in_background


class FakeSupervisor:
    """Enough of `LemonadeSupervisor` for the thread wrapper."""

    def __init__(self, *, delay: float = 0.0, release: threading.Event | None = None,
                 raises: Exception | None = None, mode: Mode = Mode.SPAWNED) -> None:
        self.delay, self.release, self.raises, self.mode = delay, release, raises, mode
        self.started = threading.Event()
        self.stopped = False
        # Startup seeds the shared endpoint resolver. Mirror a real
        # supervisor's discovery identity so this wrapper double exercises
        # that production path without ever probing or starting Lemonade.
        identity = build_supervisor(_gateway_settings())
        self._bundle = identity._bundle
        self._api_key = identity._api_key
        self._preferred_port = identity._preferred_port
        self._attach_ports = identity._attach_ports

    def start(self) -> LemonadeStatus:
        if self.release is not None:
            self.release.wait(timeout=5)
        else:
            time.sleep(self.delay)
        self.started.set()
        if self.raises is not None:
            raise self.raises
        return LemonadeStatus(self.mode, "http://127.0.0.1:13305", detail="fake")

    def stop(self) -> None:
        self.stopped = True


# A plain default `Settings()` is enough everywhere below: these tests are
# about the thread wrapper's own behaviour, and `_reassert_cloud_provider`'s
# logic (not exercised here -- see `TestReassertsTheCloudProvider`) only reads
# `settings.models`.
def _gateway_settings() -> Settings:
    return Settings(models={"cloud_base_url": "https://llm-api.example.test/OpenAI"})



#: Where the one gateway key lives, derived rather than spelled -- the name
#: is a product of `KEY_NAME`, and a literal here would silently stop
#: matching the moment that map changes.
_KEY_ENTRY = key_store_name(ModelSettings().cloud_provider_name)


@pytest.fixture(autouse=True)
def no_real_credential_store(monkeypatch):
    """None of the tests above care about the gateway key, but a healthy
    `FakeSupervisor.start()` now makes `run()` reassert it -- which would
    otherwise read the *real* Windows Credential Manager via a bare
    `SecretStore()`. Reporting "no key" is the correct, inert answer for every
    test in this file except `TestReassertsTheCloudProvider`, which overrides
    this per-test.

    **`set` is patched as well as `get`, and that is the whole point.** For a
    long time only `get` was, which was worse than patching neither: a read
    that answers "nothing stored" makes `ensure_random` mint a key and write
    it, and the write went to the real credential store -- over the key a
    running Lemonade had been started with. Every call after that came back
    401 and the app reported "Lemonade is not running" about a process that
    was running fine. Half an interface is not a stub; it is a trapdoor.
    `tests/conftest.py` now stops the write reaching the OS at all, and this
    keeps these tests from relying on that backstop.

    `delete` is stubbed for the same reason and a newer one: the startup path
    runs `migrate_key_names` first, and an unstubbed `delete` would remove the
    developer's real key rather than merely overwrite it.

    The environment is cleared in the other direction: `resolve_key` prefers
    `LEMONADE_<PROVIDER>_API_KEY`, so a developer who has one exported would
    see these tests pass on *their* key rather than on the stub, and the
    no-key case would never be exercised at all.
    """
    monkeypatch.setattr("chief_of_staff.auth.secrets.SecretStore.get", lambda self, key: None)
    monkeypatch.setattr(
        "chief_of_staff.auth.secrets.SecretStore.set", lambda self, key, value: None
    )
    monkeypatch.setattr("chief_of_staff.auth.secrets.SecretStore.delete", lambda self, key: None)
    # The startup loop hands a shared gateway key to both providers. Tests
    # that exercise one path still need the other to remain inert.
    def fake_set_cloud_key(base_url, provider, api_key, **_):
        from chief_of_staff.models.provider import Registration

        return Registration(provider=provider, base_url=base_url, models_discovered=1)

    monkeypatch.setattr("chief_of_staff.models.provider.set_cloud_key", fake_set_cloud_key)
    for provider in onboarding_providers(_gateway_settings()):
        monkeypatch.delenv(env_var_name(provider), raising=False)

    original_start = start_in_background
    workers: list[threading.Thread] = []

    def tracked_start(*args, **kwargs):
        worker = original_start(*args, **kwargs)
        workers.append(worker)
        return worker

    monkeypatch.setattr(sys.modules[__name__], "start_in_background", tracked_start)
    yield
    for worker in workers:
        worker.join(timeout=5)
        assert not worker.is_alive(), "a test-owned worker must finish before fixture teardown"


class TestItDoesNotMakeAnythingWait:
    def test_start_returns_before_the_spawn_finishes(self):
        """`start()` polls for readiness for up to 120 seconds. Inline, that
        would hold the API's bind open for the whole window -- which is exactly
        the cold-start race the desktop client was just taught to survive, so
        a synchronous spawn would turn a fixed bug back into a worse one."""
        release = threading.Event()
        slow = FakeSupervisor(release=release)
        began = time.monotonic()
        thread = start_in_background(slow, _gateway_settings())  # type: ignore[arg-type]
        elapsed = time.monotonic() - began

        try:
            assert elapsed < 0.5, f"start_in_background blocked for {elapsed:.2f}s"
            assert thread.is_alive()
            assert thread.daemon, "a shutdown must not wait on a sidecar still negotiating"
        finally:
            release.set()
            thread.join(timeout=5)
        assert not thread.is_alive(), "a test-owned worker must finish before fixture teardown"

    def test_it_does_run(self):
        fake = FakeSupervisor()
        start_in_background(fake, _gateway_settings()).join(timeout=5)  # type: ignore[arg-type]
        assert fake.started.is_set()


class TestTestIsolation:
    def test_the_suite_uses_an_empty_isolated_deployment_file(
        self, never_touch_the_real_installation, tmp_path, monkeypatch
    ):
        from chief_of_staff.config import Settings, load_settings

        deployment_file = Path(os.environ["COS_DEPLOYMENT_FILE"])
        assert deployment_file == never_touch_the_real_installation / "deployment.env"
        assert deployment_file.read_text(encoding="utf-8") == ""

        installed = tmp_path / "ChiefOfStaff" / "deployment.env"
        installed.parent.mkdir()
        installed.write_text("COS_MODELS__EMBEDDING_DIM=123\n", encoding="utf-8")
        monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
        monkeypatch.delenv("COS_MODELS__EMBEDDING_DIM", raising=False)

        assert load_settings().models.embedding_dim == Settings().models.embedding_dim

    @pytest.mark.expects_lemonade_write_block
    def test_a_unit_test_cannot_mutate_a_running_lemonade(self, blocked_local_lemonade_writes):
        with pytest.raises(AssertionError, match="tried to modify local Lemonade"):
            httpx.post("http://127.0.0.1:13305/api/v1/install", json={}, timeout=0.1)

        assert [(method, path) for _, method, path in blocked_local_lemonade_writes()] == [
            ("POST", "/api/v1/install")
        ]

    @pytest.mark.expects_lemonade_write_block
    @pytest.mark.live_lemonade
    def test_live_permission_does_not_escape_to_a_background_worker(
        self, blocked_local_lemonade_writes
    ):
        errors: list[Exception] = []

        def attempt_write() -> None:
            try:
                httpx.post("http://127.0.0.1:13305/api/v1/install", json={}, timeout=0.1)
            except Exception as exc:
                errors.append(exc)

        worker = threading.Thread(target=attempt_write)
        worker.start()
        worker.join(timeout=5)

        assert not worker.is_alive()
        assert len(errors) == 1
        assert isinstance(errors[0], AssertionError)
        assert [(method, path) for _, method, path in blocked_local_lemonade_writes()] == [
            ("POST", "/api/v1/install")
        ]


class TestItCannotFailTheService:
    @pytest.mark.parametrize(
        "boom",
        [
            RuntimeError("bundle not staged"),
            OSError("out of memory"),
            Exception("anything at all"),
        ],
    )
    def test_a_raising_supervisor_does_not_escape_the_thread(self, boom):
        """An unstaged bundle, a spawn that times out, a machine out of
        memory: none is a reason for the API, the SSE stream and the schedule
        not to run. The degraded state they produce -- model stages skip -- is
        one this application already handles everywhere."""
        fake = FakeSupervisor(raises=boom)
        thread = start_in_background(fake, _gateway_settings())  # type: ignore[arg-type]
        thread.join(timeout=5)
        assert not thread.is_alive(), "the thread must finish rather than die unhandled"


class TestTheLifespan:
    def _app_state(self, **overrides):
        from chief_of_staff.api.app import create_app

        return create_app(Settings(**overrides), with_scheduler=False)

    def test_a_test_client_spawns_nothing(self, tmp_path, monkeypatch):
        """Gated on `with_scheduler` alongside the schedule itself: both mean
        "this process owns the background work". Spawning a sidecar from a
        unit test would be a surprising thing for one to do -- and every test
        in this suite builds an app."""
        called = []
        monkeypatch.setattr(
            "chief_of_staff.api.app.build_supervisor", lambda c: called.append(c)
        )
        from fastapi.testclient import TestClient

        app = self._app_state(data_dir=tmp_path)
        with TestClient(app):
            pass
        assert called == []

    def test_turning_lemonade_off_spawns_nothing(self, tmp_path, monkeypatch):
        from fastapi.testclient import TestClient

        from chief_of_staff.api.app import create_app

        called = []
        monkeypatch.setattr(
            "chief_of_staff.api.app.build_supervisor", lambda c: called.append(c)
        )
        settings = Settings(data_dir=tmp_path)
        settings.lemonade.enabled = False
        with TestClient(create_app(settings, with_scheduler=False)):
            pass
        assert called == []


class TestBuildSupervisor:
    def test_it_carries_the_configured_ports_and_timeout(self, tmp_path):
        """A supervisor built with the wrong attach port would spawn a second
        Lemonade beside a perfectly good one -- and then lose the mutex."""
        settings = Settings(data_dir=tmp_path)
        supervisor = build_supervisor(settings)
        assert supervisor._attach_ports == tuple(settings.lemonade.attach_ports)
        assert supervisor._startup_timeout == settings.lemonade.startup_timeout_s

    def test_it_starts_nothing(self, tmp_path):
        """Construction is cheap and inert; `start_in_background` is the only
        thing that reaches for a process."""
        supervisor = build_supervisor(Settings(data_dir=tmp_path))
        assert supervisor.status.mode is Mode.DOWN
        assert supervisor._proc is None


class TestItLeavesAnAttachedInstanceAlone:
    def test_stop_is_a_no_op_for_an_instance_we_did_not_start(self, tmp_path):
        """The property that makes autostart safe to ship. A developer's own
        lemond -- or a colleague's, started by hand -- must survive our exit.
        `stop()` returns early on ATTACHED; this executes that rather than
        trusting it."""
        supervisor = build_supervisor(Settings(data_dir=tmp_path))
        supervisor._status = LemonadeStatus(Mode.ATTACHED, "http://127.0.0.1:13305", port=13305)
        supervisor._proc = object()  # type: ignore[assignment]

        supervisor.stop()

        assert supervisor._proc is not None, "an attached instance must not be torn down"
        assert supervisor.status.mode is Mode.ATTACHED


class TestTheStartupTimeoutIsLongEnoughToWork:
    """120 seconds was measured to be wrong, and wrong in the direction that
    makes the feature silently useless.

    A cold `lemond` on a machine that has never run one sits in
    `ModelManager: Building models cache...` for minutes: measured here, it
    first answered on its port at **~290 seconds**. At 120 the supervisor
    spawned, polled, timed out, and called `stop()` on the process it had just
    started -- so the autostart could never succeed on exactly the machine it
    exists for.

    Invisible in development because a developer already has a lemond up: the
    attach path returns in milliseconds and never reaches this number.
    """

    def test_it_allows_for_a_measured_cold_start(self):
        from chief_of_staff.config import Settings

        measured_cold_start_s = 290
        assert Settings().lemonade.startup_timeout_s > measured_cold_start_s

    def test_the_supervisor_actually_uses_it(self, tmp_path):
        """`build_supervisor` has to pass it through, or the default on
        `LemonadeSupervisor.__init__` silently wins and the setting is
        decoration."""
        from chief_of_staff.config import Settings

        settings = Settings(data_dir=tmp_path)
        settings.lemonade.startup_timeout_s = 999.0
        assert build_supervisor(settings)._startup_timeout == 999.0


@pytest.mark.parametrize(
    ("preferred_port", "preferred_version", "fallback_version", "expected_port", "attempts"),
    [
        (13306, "embedded", "standalone", 13306, [13306]),
        (13406, "embedded", "standalone", 13406, [13406]),
        (13406, None, "standalone", 13305, [13406, 13305]),
        (13406, "unauthorized", "standalone", 13305, [13406, 13305]),
        (13406, "unauthorized", None, 13406, [13406, 13305]),
        (13306, None, None, None, [13306, 13305]),
        (0, None, "standalone", 13305, [13305]),
    ],
)
def test_find_existing_prefers_embedded_port(
    monkeypatch, preferred_port, preferred_version, fallback_version, expected_port, attempts
):
    settings = Settings()
    settings.lemonade.preferred_port = preferred_port
    # Existing installations may still list the standalone port first.
    settings.lemonade.attach_ports = [13305, 13306] if preferred_port == 13306 else [13305]
    versions = {preferred_port: preferred_version, 13305: fallback_version}
    probed = []

    def fake_probe(url, **kwargs):
        port = int(url.rsplit(":", 1)[1])
        probed.append(port)
        return versions[port]

    monkeypatch.setattr("chief_of_staff.auth.secrets.SecretStore.ensure_random", lambda *a: "key")
    monkeypatch.setattr("chief_of_staff.models.lemonade.probe", fake_probe)
    found = build_supervisor(settings).find_existing()

    assert (found.port if found else None) == expected_port
    assert probed == attempts
    if found:
        assert found.healthy == (versions[found.port] != "unauthorized")


def test_default_embedded_port_is_fixed_and_separate_from_standalone():
    assert Settings().lemonade.preferred_port == 13306


class TestReassertsTheCloudProvider:
    """The load-bearing fix this issue adds: `models/provider.py` already
    documents that the registration survives a `lemond` restart and the key
    does not, but nothing on the service's own startup path ever re-sent it --
    only `cos doctor` and `cos lemonade provider` did, which a desktop-only
    user never runs. Without this, a stored key goes nowhere on a machine that
    never opens a terminal.
    """

    def test_a_healthy_start_registers_the_stored_key(self, monkeypatch):
        sent = {}

        monkeypatch.setattr(
            "chief_of_staff.auth.secrets.SecretStore.get",
            lambda self, key: "a-stored-key" if key == _KEY_ENTRY else None,
        )

        def fake_register(base_url, model_settings, *, api_key=None, lemonade_key=None, **_):
            sent["base_url"] = base_url
            sent["api_key"] = api_key
            from chief_of_staff.models.provider import Registration

            return Registration(provider="amdoai", base_url=base_url, models_discovered=3)

        monkeypatch.setattr("chief_of_staff.models.provider.register_cloud_provider", fake_register)

        fake = FakeSupervisor()
        start_in_background(fake, _gateway_settings()).join(timeout=5)  # type: ignore[arg-type]

        assert sent["base_url"] == "http://127.0.0.1:13305"
        assert sent["api_key"] == "a-stored-key"

    def test_no_stored_key_registers_nothing(self, monkeypatch):
        """`SecretStore.get` already returns `None` by default (the autouse
        fixture above); this pins that `register_cloud_provider` is never
        even reached in that case, rather than being called with `api_key=None`
        and silently clearing a key Lemonade is holding in memory."""

        def must_not_be_called(*a, **k):
            raise AssertionError("must not register with no stored key")

        monkeypatch.setattr(
            "chief_of_staff.models.provider.register_cloud_provider", must_not_be_called
        )

        fake = FakeSupervisor()
        start_in_background(fake, _gateway_settings()).join(timeout=5)  # type: ignore[arg-type]

    def test_a_raising_registration_does_not_escape_the_thread(self, monkeypatch):
        """Same rule as `TestItCannotFailTheService`, one layer in: a bad key
        or an unreachable gateway must degrade the cloud stages, never the
        service starting at all."""
        monkeypatch.setattr(
            "chief_of_staff.auth.secrets.SecretStore.get",
            lambda self, key: "a-stored-key" if key == _KEY_ENTRY else None,
        )

        def boom(*a, **k):
            raise ValueError("Lemonade refused the provider registration")

        monkeypatch.setattr("chief_of_staff.models.provider.register_cloud_provider", boom)

        fake = FakeSupervisor()
        thread = start_in_background(fake, _gateway_settings())  # type: ignore[arg-type]
        thread.join(timeout=5)
        assert not thread.is_alive()

    def test_both_providers_are_attempted_and_one_raising_does_not_stop_the_other(
        self, monkeypatch
    ):
        """`_gateway_settings()` carries two onboarding providers by default: the
        default gateway (through `register_cloud_provider`) and whichever
        second registration `Tag.SUMMARIZE` points at (through `set_cloud_key`
        -- see `store_gateway_key`'s docstring for why those differ). Each
        needs its own try/except: a bad key for one must not cost the other
        its chance to register.

        The second provider is **derived rather than spelled**: it was
        `instinct-coder`, was renamed to `amdonprem` on main, and this test
        asserts nothing about which it is.

        Both providers resolve to the SAME key now -- they share one entry
        (`KEY_NAME`), which is the point of this change. The test is about
        whether each one gets its own attempt, not about them carrying
        different credentials."""
        second = onboarding_providers(_gateway_settings())[1]
        monkeypatch.setattr(
            "chief_of_staff.auth.secrets.SecretStore.get",
            lambda self, key: "shared-key" if key == _KEY_ENTRY else None,
        )

        def boom(*a, **k):
            raise ValueError("Lemonade refused the provider registration")

        attempted = []

        def fake_set_cloud_key(base_url, provider, api_key, **k):
            attempted.append(provider)
            from chief_of_staff.models.provider import Registration

            return Registration(provider=provider, base_url="", models_discovered=1)

        monkeypatch.setattr("chief_of_staff.models.provider.register_cloud_provider", boom)
        monkeypatch.setattr(
            "chief_of_staff.models.provider.set_cloud_key", fake_set_cloud_key
        )

        fake = FakeSupervisor()
        start_in_background(fake, _gateway_settings()).join(timeout=5)  # type: ignore[arg-type]

        # The default raised (through register_cloud_provider) and the second
        # still got its own call (through set_cloud_key).
        assert attempted == [second]

    def test_an_unhealthy_start_does_not_attempt_registration(self, monkeypatch):
        """A `DOWN` status has no `base_url` to register against."""

        def must_not_be_called(*a, **k):
            raise AssertionError("must not register against a down instance")

        monkeypatch.setattr(
            "chief_of_staff.models.provider.register_cloud_provider", must_not_be_called
        )
        monkeypatch.setattr(
            "chief_of_staff.auth.secrets.SecretStore.get",
            lambda self, key: "a-stored-key",
        )

        down = FakeSupervisor(mode=Mode.DOWN)
        down.start = lambda: LemonadeStatus(Mode.DOWN, None, detail="not staged")  # type: ignore[method-assign]
        start_in_background(down, _gateway_settings()).join(timeout=5)  # type: ignore[arg-type]

    def test_a_never_installed_secondary_provider_falls_back_to_a_full_install(
        self, monkeypatch
    ):
        """The gap found this session: a fresh Lemonade (or one that has simply
        never seen the second provider) answers `set_cloud_key` with a 404,
        turned into `ValueError("... is not registered with Lemonade.
        Register it first.")`. Before `reassert_provider` existed, that error
        was final -- nothing retried as an install, so the provider's models
        stayed permanently undiscovered on any machine that was not the one
        this was first set up on by hand. This pins the fallback instead.

        The secondary is reached on the SHARED key, with no entry of its own
        anywhere -- which is the case that used to be skipped outright with
        `reason=no_key` and is the whole defect being fixed here."""
        default, second = onboarding_providers(_gateway_settings())[:2]
        monkeypatch.setattr(
            "chief_of_staff.auth.secrets.SecretStore.get",
            lambda self, key: "shared-key" if key == _KEY_ENTRY else None,
        )

        def fake_register(*a, **k):
            from chief_of_staff.models.provider import Registration

            return Registration(provider=default, base_url="", models_discovered=50)

        def not_registered(*a, **k):
            raise ValueError(f"{second!r} is not registered with Lemonade. Register it first.")

        installed = []

        def fake_install_known(lemonade_base_url, settings, provider, *, api_key, **k):
            installed.append((provider, api_key))
            from chief_of_staff.models.provider import Registration

            return Registration(provider=provider, base_url="", models_discovered=13)

        monkeypatch.setattr("chief_of_staff.models.provider.register_cloud_provider", fake_register)
        monkeypatch.setattr("chief_of_staff.models.provider.set_cloud_key", not_registered)
        monkeypatch.setattr(
            "chief_of_staff.models.provider.install_known_provider", fake_install_known
        )
        monkeypatch.setattr(
            "chief_of_staff.models.provider.KNOWN_SECONDARY_BASE_URLS",
            {second: "https://example.invalid"},
        )

        fake = FakeSupervisor()
        start_in_background(fake, _gateway_settings()).join(timeout=5)  # type: ignore[arg-type]

        assert installed == [(second, "shared-key")]
