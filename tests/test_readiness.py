# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Whether "is this set up?" can answer no.

The bug this module exists to fix was that ``cos doctor`` passed on a machine
with no credentials, no Lemonade and no scopes -- so the tests that matter are
the ones proving each step *fails* when it should, and that a single root cause
does not arrive as four unrelated red rows pointing at four different fixes.
"""

from __future__ import annotations

from typing import ClassVar

import pytest

from chief_of_staff import readiness
from chief_of_staff.config import ModelSpec, Provider, Settings, Tag
from chief_of_staff.readiness import Readiness, State, Step


@pytest.fixture
def settings(tmp_path):
    return Settings(data_dir=tmp_path)


class TestStep:
    @pytest.mark.parametrize("state", [State.MISSING, State.FAILED])
    def test_missing_and_failed_block(self, state):
        assert Step("x", state, "").blocking

    @pytest.mark.parametrize("state", [State.OK, State.WARN])
    def test_ok_and_warn_do_not_block(self, state):
        """A warning reduces what the app sees; it does not stop it. Scopes are
        the case: no repositories configured is useless, not broken."""
        assert not Step("x", state, "").blocking


class TestReadiness:
    def test_warnings_do_not_make_it_unready(self):
        report = Readiness((Step("a", State.OK, ""), Step("b", State.WARN, "")))
        assert report.ready

    def test_one_missing_step_makes_it_unready(self):
        report = Readiness((Step("a", State.OK, ""), Step("b", State.MISSING, "")))
        assert not report.ready

    def test_outstanding_lists_everything_not_ok(self):
        report = Readiness(
            (Step("a", State.OK, ""), Step("b", State.WARN, ""), Step("c", State.MISSING, ""))
        )
        assert [s.name for s in report.outstanding] == ["b", "c"]


class TestDatabaseStep:
    def test_an_unmigrated_database_is_reported_missing(self, settings):
        """The check that used to pass on a fresh machine."""
        step = readiness._database(settings)
        assert step.state is State.MISSING
        assert step.remedy == "cos db migrate"

    def test_a_migrated_database_is_ok(self, settings):
        from chief_of_staff.storage.db import connect
        from chief_of_staff.storage.migrate import migrate

        migrate(connect(settings.db_path))
        assert readiness._database(settings).state is State.OK


class TestOffline:
    def test_offline_stops_before_anything_touches_the_network(self, settings):
        """So the check is usable from a test, and from a configured machine
        that simply has no connectivity right now."""
        report = readiness.check(settings, with_network=False)
        assert [s.name for s in report.steps] == [
            "data dir",
            "credential store",
            "document extraction",
            "database",
        ]

    def test_offline_still_fails_on_a_fresh_machine(self, settings):
        assert not readiness.check(settings, with_network=False).ready


class TestCascade:
    def test_an_unmigrated_database_does_not_produce_unrelated_failures(
        self, settings, monkeypatch
    ):
        """One cause, one fix. Both scopes and source credentials read the
        database, so on an un-migrated one they fail with "no such table" --
        three red rows for one problem, two of them naming the wrong remedy."""
        monkeypatch.setattr(
            readiness, "_lemonade", lambda _s: (Step("lemonade sidecar", State.OK, ""), "")
        )
        monkeypatch.setattr(
            readiness, "_cloud_provider", lambda _s, _u: Step("cloud provider", State.OK, "")
        )
        monkeypatch.setattr(
            readiness, "_model_assignments", lambda _s, _u: Step("model assignments", State.OK, "")
        )
        # If the short-circuit fails, these run and blow up on a missing table.
        monkeypatch.setattr(
            readiness, "_sources", lambda: pytest.fail("sources ran on an unmigrated database")
        )
        monkeypatch.setattr(
            readiness, "_scopes", lambda _s: pytest.fail("scopes ran on an unmigrated database")
        )

        report = readiness.check(settings)
        by_name = {step.name: step for step in report.steps}
        assert by_name["scopes"].remedy == "cos db migrate"
        assert by_name["source credentials"].remedy == "cos db migrate"


class TestHardwareStep:
    """The Ryzen AI floor.

    Read from Lemonade's `devices`, not from the `Processor` string and not
    from WMI: `amd_gpu[].family` and `amd_npu.available` are what actually
    decide whether a model loads, and the marketing name does not imply them.
    """

    STRIX: ClassVar[dict] = {
        "Processor": "AMD RYZEN AI MAX+ PRO 395 w/ Radeon 8060S",
        "devices": {
            "amd_gpu": [{"available": True, "family": "gfx1151"}],
            "amd_npu": {"available": True, "family": "XDNA2"},
        },
    }
    PLAIN_LAPTOP: ClassVar[dict] = {
        "Processor": "Intel(R) Core(TM) i7-1365U",
        "devices": {"amd_gpu": [], "amd_npu": {"available": False}},
    }

    @staticmethod
    def _serving(monkeypatch, payload, status=200):
        import httpx

        from chief_of_staff.auth import secrets

        class FakeStore:
            def ensure_random(self, _name):
                return "k"

        monkeypatch.setattr(secrets, "SecretStore", FakeStore)
        def fake_get(url, **kwargs):
            return httpx.Response(status, json=payload, request=httpx.Request("GET", url))

        monkeypatch.setattr(httpx, "get", fake_get)

    def test_supported_silicon_is_ok(self, settings, monkeypatch):
        self._serving(monkeypatch, self.STRIX)
        step = readiness._hardware(settings, "http://localhost:13305")
        assert step.state is State.OK
        assert "XDNA2" in step.detail

    def test_unsupported_silicon_warns_rather_than_blocks(self, settings, monkeypatch):
        """A colleague on other hardware can still run everything cloud-routed.
        Blocking would stop an install that works."""
        self._serving(monkeypatch, self.PLAIN_LAPTOP)
        step = readiness._hardware(settings, "http://localhost:13305")
        assert step.state is State.WARN
        assert not step.blocking

    def test_it_names_what_degrades_not_just_that_something_did(
        self, settings, monkeypatch
    ):
        self._serving(monkeypatch, self.PLAIN_LAPTOP)
        detail = readiness._hardware(settings, "http://localhost:13305").detail
        assert "whispercpp_backend" in detail
        assert "FLM" in detail

    def test_a_gpu_that_is_present_but_unavailable_does_not_count(
        self, settings, monkeypatch
    ):
        """`available: false` is reported for a GPU the runtime cannot use."""
        self._serving(
            monkeypatch,
            {
                "Processor": "AMD",
                "devices": {
                    "amd_gpu": [{"available": False, "family": "gfx1151"}],
                    "amd_npu": {"available": True, "family": "XDNA2"},
                },
            },
        )
        assert readiness._hardware(settings, "http://x").state is State.WARN

    def test_an_unreachable_lemonade_is_not_a_hardware_failure(self, settings):
        """The sidecar step above already reports that, and saying it twice
        sends someone to fix the wrong thing."""
        step = readiness._hardware(settings, "")
        assert step.state is State.WARN
        assert "not running" in step.detail


class TestModelAssignmentsStep:
    """Replaces what was ``TestRouterPolicyStep``.

    The regression that step guarded -- `dictate` shipped with the voice work,
    was never installed into the router's policy, and the step reported "6
    rule(s), matching config" while every dictate call fell through to
    `default_model` -- cannot recur under direct dispatch: there is no
    install step for a new tag to be missing from, because every tag is read
    out of the same `ModelSettings.assignments` the step itself checks. What
    is still worth checking is narrower: does the catalogue still have what
    config promises.
    """

    @staticmethod
    def _catalogue(monkeypatch, entries):
        from chief_of_staff.auth import secrets
        from chief_of_staff.models import catalogue

        class FakeStore:
            def get(self, _name):
                return "k"

        monkeypatch.setattr(secrets, "SecretStore", FakeStore)
        monkeypatch.setattr(catalogue, "available_models", lambda *a, **k: entries)

    def _all_targets(self, settings):
        from chief_of_staff.config import Tag
        from chief_of_staff.models.catalogue import CatalogueEntry, target_for

        return [
            CatalogueEntry(
                name=target_for(settings.models, tag),
                model=settings.models.assignments[tag].model,
                provider_name=settings.models.assignments[tag].provider_name,
                recipe="llamacpp",
                downloaded=True,
                wire_format=None,
            )
            for tag in Tag
        ]

    def test_every_tag_present_is_ok(self, settings, monkeypatch):
        self._catalogue(monkeypatch, self._all_targets(settings))
        assert readiness._model_assignments(settings, "http://x").state is State.OK

    def test_a_tag_whose_model_is_missing_from_the_catalogue_is_reported(
        self, settings, monkeypatch
    ):
        from chief_of_staff.config import Tag
        from chief_of_staff.models.catalogue import target_for

        settings.models.assignments[Tag.DICTATE] = ModelSpec(
            provider=Provider.LEMONADE, model="Qwen3-4B-Instruct-2507-GGUF"
        )
        entries = [
            e for e in self._all_targets(settings)
            if e.name != target_for(settings.models, Tag.DICTATE)
        ]
        self._catalogue(monkeypatch, entries)

        step = readiness._model_assignments(settings, "http://x")
        assert step.state is State.MISSING
        assert "dictate" in step.detail


class TestChatContextStep:
    """llama.cpp's shipped default loads a model with 4096 tokens of context,
    and a real multi-round tool-calling conversation blows past that --
    `cos lemonade context-setup` raises it, this checks it stuck.
    """

    @staticmethod
    def _catalogue(monkeypatch, entries):
        from chief_of_staff.auth import secrets
        from chief_of_staff.models import catalogue

        class FakeStore:
            def get(self, _name):
                return "k"

        monkeypatch.setattr(secrets, "SecretStore", FakeStore)
        monkeypatch.setattr(catalogue, "available_models", lambda *a, **k: entries)

    @staticmethod
    def _chat_entry(settings, context_length):
        from chief_of_staff.config import Tag
        from chief_of_staff.models.catalogue import CatalogueEntry, target_for

        return CatalogueEntry(
            name=target_for(settings.models, Tag.CHAT),
            model=settings.models.assignments[Tag.CHAT].model,
            provider_name="",
            recipe="llamacpp",
            downloaded=True,
            wire_format=None,
            context_length=context_length,
        )

    def test_a_cloud_chat_tag_is_not_applicable(self, settings):
        settings.models.assignments[Tag.CHAT] = ModelSpec(provider=Provider.CLOUD, model="chat")
        step = readiness._chat_context(settings, "http://x")
        assert step.state is State.OK
        assert "not applicable" in step.detail

    def test_a_local_chat_model_below_the_configured_size_warns(
        self, settings, monkeypatch
    ):
        from chief_of_staff.config import ModelSpec, Provider, Tag

        settings.models.assignments[Tag.CHAT] = ModelSpec(
            provider=Provider.LEMONADE, model="Qwen3.6-35B-A3B-MTP-GGUF"
        )
        self._catalogue(monkeypatch, [self._chat_entry(settings, 4096)])

        step = readiness._chat_context(settings, "http://x")
        assert step.state is State.WARN
        assert "4096" in step.detail

    def test_a_local_chat_model_at_or_above_the_configured_size_is_ok(
        self, settings, monkeypatch
    ):
        from chief_of_staff.config import ModelSpec, Provider, Tag

        settings.models.assignments[Tag.CHAT] = ModelSpec(
            provider=Provider.LEMONADE, model="Qwen3.6-35B-A3B-MTP-GGUF"
        )
        self._catalogue(
            monkeypatch, [self._chat_entry(settings, settings.lemonade.chat_context_size)]
        )

        assert readiness._chat_context(settings, "http://x").state is State.OK

    def test_a_missing_catalogue_entry_is_reported_without_duplicating_the_other_check(
        self, settings, monkeypatch
    ):
        """`_model_assignments` already reports a model missing from the
        catalogue; this just must not crash on the same absence."""
        from chief_of_staff.config import ModelSpec, Provider, Tag

        settings.models.assignments[Tag.CHAT] = ModelSpec(
            provider=Provider.LEMONADE, model="Qwen3.6-35B-A3B-MTP-GGUF"
        )
        self._catalogue(monkeypatch, [])

        step = readiness._chat_context(settings, "http://x")
        assert step.state is State.WARN
        assert "not in the catalogue" in step.detail

    def test_no_base_url_warns_rather_than_crashes(self, settings):
        from chief_of_staff.config import ModelSpec, Provider, Tag

        settings.models.assignments[Tag.CHAT] = ModelSpec(
            provider=Provider.LEMONADE, model="Qwen3.6-35B-A3B-MTP-GGUF"
        )
        step = readiness._chat_context(settings, "")
        assert step.state is State.WARN


class TestServiceStep:
    @pytest.fixture(autouse=True)
    def on_windows(self, monkeypatch):
        """Task Scheduler. `test_macos_runtime.py` covers launchd."""
        monkeypatch.setattr("chief_of_staff.service.MACOS", False)
        monkeypatch.setattr(readiness, "MACOS", False)

    def test_an_unregistered_task_warns_without_blocking(self, monkeypatch):
        """Someone running `cos serve` in a terminal has a working install.
        What they lack is a briefing on a morning they forgot."""
        from chief_of_staff import service

        monkeypatch.setattr(service, "state", lambda: service.ServiceState(registered=False))
        monkeypatch.setattr(service, "windowless_executable", lambda: "cosw.exe")
        step = readiness._service()
        assert step.state is State.WARN
        assert not step.blocking
        assert step.remedy == "cos service install"

    def test_registered_but_disabled_is_reported(self, monkeypatch):
        """Worse than absent, because it looks configured."""
        from chief_of_staff import service

        monkeypatch.setattr(
            service, "state", lambda: service.ServiceState(registered=True, status="Disabled")
        )
        assert readiness._service().state is State.WARN

    def test_a_ready_task_is_ok(self, monkeypatch):
        from chief_of_staff import service

        monkeypatch.setattr(
            service, "state", lambda: service.ServiceState(registered=True, status="Ready")
        )
        assert readiness._service().state is State.OK


class TestCloudProviderKeyLookup:
    """The key this check reads must be the key everything else writes.

    Keys moved from ``cloud.<provider>.key`` to ``cloud.<key name>.key`` --
    `amdoai` and `amdonprem` are two surfaces of one subscription, so they
    share `amd-gateway` -- and `migrate_key_names` deletes the old entry once
    it has moved it. Every call site was updated except this one, which went on
    spelling the provider name, found nothing, and re-registered with no key.
    The result was the worst kind of wrong: `50 models, but the key is only in
    Lemonade's memory`, sending the user to re-paste a key already in the
    vault, on an install that was in fact perfectly durable.

    `register_cloud_provider` is stubbed rather than reached, because what is
    under test is *which key gets passed to it*.
    """

    @pytest.fixture
    def settings(self, tmp_path):
        settings = Settings(data_dir=tmp_path, models={
            "cloud_base_url": "https://llm-api.example.test/OpenAI",
        })
        settings.models.assignments[Tag.CHAT] = ModelSpec(provider=Provider.CLOUD, model="chat")
        return settings

    @staticmethod
    def _capture(monkeypatch):
        """Stub the registration and hand back what it was called with."""
        from chief_of_staff.models import provider as provider_mod

        seen: dict = {}

        def fake_register(base_url, model_settings, *, api_key=None, lemonade_key=None, **_):
            seen["api_key"] = api_key
            return provider_mod.Registration(
                "amdoai", "", 50, key_supplied=bool(api_key)
            )

        monkeypatch.setattr(provider_mod, "register_cloud_provider", fake_register)
        return seen

    def test_the_key_stored_under_its_key_name_is_found(self, settings, monkeypatch):
        from chief_of_staff.auth.secrets import SecretStore
        from chief_of_staff.models.provider import key_store_name

        seen = self._capture(monkeypatch)
        entry = key_store_name(settings.models.cloud_provider_name)
        monkeypatch.setattr(
            SecretStore, "get", lambda self, n: "sk-stored" if n == entry else None
        )

        step = readiness._cloud_provider(settings, "http://x")

        assert seen["api_key"] == "sk-stored"
        assert step.state is State.OK

    def test_the_old_per_provider_entry_is_not_what_is_read(self, settings, monkeypatch):
        """Pins the rename. A vault holding only the *old* name is an
        un-migrated install, and must not be mistaken for a configured one."""
        from chief_of_staff.auth.secrets import SecretStore

        seen = self._capture(monkeypatch)
        stale = f"cloud.{settings.models.cloud_provider_name}.key"
        monkeypatch.setattr(
            SecretStore, "get", lambda self, n: "sk-stale" if n == stale else None
        )

        step = readiness._cloud_provider(settings, "http://x")

        assert seen["api_key"] is None
        assert step.state is State.WARN

    def test_an_env_var_counts_as_configured(self, settings, monkeypatch):
        """`resolve_key` checks the environment first and this check never
        looked at it, so an operator who set the variable instead of pasting a
        key was told the key was only in Lemonade's memory."""
        from chief_of_staff.auth.secrets import SecretStore
        from chief_of_staff.models.provider import env_var_name

        seen = self._capture(monkeypatch)
        monkeypatch.setattr(SecretStore, "get", lambda self, n: None)
        monkeypatch.setenv(env_var_name(settings.models.cloud_provider_name), "sk-env")

        step = readiness._cloud_provider(settings, "http://x")

        assert seen["api_key"] == "sk-env"
        assert step.state is State.OK


class TestLemonadeVersionIsVisible:
    """`ok` must not hide *which* Lemonade answered.

    `find_existing` attaches to whatever is listening on `attach_ports` and
    never gates on version -- it must not, because a user-installed Lemonade
    holds a named mutex and attaching is the only thing that works. So
    whichever instance bound the port first wins, and a wrong build is adopted
    in silence. Measured on a dev machine: the app served the checkout's stock
    2026.39.1 while the install had staged the AMD-patched 2026.42.0, and this
    row read `ok` the whole time.
    """

    @staticmethod
    def _attached(monkeypatch, version):
        from chief_of_staff.models import lemonade as lemonade_mod

        status = lemonade_mod.LemonadeStatus(
            mode=lemonade_mod.Mode.ATTACHED,
            base_url="http://127.0.0.1:13306",
            version=version,
            port=13306,
            detail="",
        )
        monkeypatch.setattr(lemonade_mod.Bundle, "is_staged", lambda self: True)
        monkeypatch.setattr(
            lemonade_mod.LemonadeSupervisor, "find_existing", lambda self: status
        )

    def test_the_version_is_named_in_the_detail(self, settings, monkeypatch):
        self._attached(monkeypatch, "2026.39.1")
        step, base = readiness._lemonade(settings)
        assert step.state is State.OK
        assert "2026.39.1" in step.detail
        assert base == "http://127.0.0.1:13306"

    def test_an_unknown_version_is_left_out_rather_than_guessed(
        self, settings, monkeypatch
    ):
        """An instance that would not say is reported exactly as before --
        no empty `v`, and still OK, because not knowing is not a fault."""
        self._attached(monkeypatch, None)
        step, _ = readiness._lemonade(settings)
        assert step.state is State.OK
        assert "v" not in step.detail.replace("ATTACHED", "").replace("attached", "")
