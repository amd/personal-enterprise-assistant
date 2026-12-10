# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Registering the cloud gateway with Lemonade.

Two properties carry the weight here, and both are about a success that is not
one:

``models_discovered: 0`` comes back with HTTP 200. The provider is registered,
the call succeeded, and nothing can be served -- the exact shape of failure
this codebase keeps running into, so ``usable`` is keyed off the count rather
than the status.

The API key lives in ``lemond`` process memory and is cleared on restart. A
registration that works only because Lemonade already remembers a key is
indistinguishable from a durable one in every field except who supplied it,
so ``survives_restart`` tracks that separately.
"""

from __future__ import annotations

import httpx
import pytest

from chief_of_staff.config import ModelSettings, Settings
from chief_of_staff.models.provider import (
    KNOWN_SECONDARY_BASE_URLS,
    Registration,
    assert_providers,
    env_var_name,
    install_known_provider,
    key_name,
    key_names,
    key_store_name,
    migrate_key_names,
    onboarding_providers,
    providers_using,
    reassert_provider,
    register_cloud_provider,
    resolve_key,
    set_cloud_key,
)

LEMONADE = "http://127.0.0.1:13305"


@pytest.fixture(autouse=True)
def original_gateway_profile(monkeypatch, tmp_path):
    import json

    path = tmp_path / "deployment.json"
    path.write_text(json.dumps({"schemaVersion": 1, "connections": [{
        "id": "gateway", "type": "gateway", "authMethod": "api-key",
        "label": "Gateway", "endpoint": "https://llm-api.example.test/OpenAI",
    }]}))
    monkeypatch.setenv("COS_DEPLOYMENT_JSON", str(path))
    monkeypatch.setenv("COS_DATA_DIR", str(tmp_path / "data"))


def transport(handler):
    """Patch httpx.post with a fake, capturing what was sent."""
    sent: dict = {}

    def fake_post(url, *, json=None, headers=None, verify=None, timeout=None):
        sent["url"] = url
        sent["json"] = json
        return handler(json or {})

    return fake_post, sent


def ok(payload: dict, status: int = 200) -> httpx.Response:
    return httpx.Response(status, json=payload, request=httpx.Request("POST", LEMONADE))


class TestUsable:
    def test_registered_with_no_key_is_not_usable(self):
        """200, provider registered, zero models. Success everywhere except
        the only field that matters."""
        assert not Registration("amdoai", "", 0).usable

    def test_discovered_models_make_it_usable(self):
        assert Registration("amdoai", "", 47).usable


class TestSurvivesRestart:
    def test_a_key_only_lemonade_remembers_does_not_survive(self):
        """Works now, gone on the next `lemond` restart, and we have nothing
        to re-send. The case worth warning about while it still works."""
        reg = Registration("amdoai", "", 47, runtime_key_set=True, key_supplied=False)
        assert reg.usable and not reg.survives_restart
        assert "holding in memory" in reg.describe()

    def test_a_key_we_supplied_survives_because_we_can_resend_it(self):
        reg = Registration("amdoai", "", 47, key_supplied=True)
        assert reg.survives_restart
        assert "stored key" in reg.describe()

    def test_an_env_var_survives(self):
        reg = Registration("amdoai", "", 47, env_var_set=True)
        assert reg.survives_restart
        assert "env var" in reg.describe()


class TestRegister:
    def test_the_gateway_settings_are_what_get_sent(self, monkeypatch):
        """`cloud_base_url` and the header settings existed in config and were
        read by nothing. This is the call that makes them real."""
        post, sent = transport(lambda _b: ok({"models_discovered": 3}))
        monkeypatch.setattr(httpx, "post", post)

        register_cloud_provider(LEMONADE, ModelSettings(), api_key="k")
        assert sent["url"].endswith("/api/v1/install")
        assert sent["json"]["backend"] == "cloud"
        assert sent["json"]["base_url"] == "https://llm-api.example.test/OpenAI"
        assert sent["json"]["auth_header_name"] == "Ocp-Apim-Subscription-Key"
        assert sent["json"]["auth_header_prefix"] == ""
        assert sent["json"]["wire_format"] == "openai"

    def test_no_key_means_the_field_is_omitted_not_blanked(self, monkeypatch):
        """Lemonade applies optional fields only when present, so sending an
        empty one would clear a key it already holds."""
        post, sent = transport(lambda _b: ok({"models_discovered": 47}))
        monkeypatch.setattr(httpx, "post", post)

        register_cloud_provider(LEMONADE, ModelSettings(), api_key=None)
        assert "api_key" not in sent["json"]

    def test_a_refusal_reports_only_the_http_status(self, monkeypatch):
        post, _ = transport(lambda _b: ok({"error": "unknown wire_format"}, status=400))
        monkeypatch.setattr(httpx, "post", post)

        with pytest.raises(ValueError, match="HTTP 400"):
            register_cloud_provider(LEMONADE, ModelSettings())

    def test_the_auth_state_is_carried_through(self, monkeypatch):
        state = {"env_var_set": True, "runtime_key_set": False}
        post, _ = transport(lambda _b: ok({"models_discovered": 9, "auth_state": state}))
        monkeypatch.setattr(httpx, "post", post)

        result = register_cloud_provider(LEMONADE, ModelSettings(), api_key="k")
        assert result.env_var_set and result.survives_restart


class TestSetKey:
    def test_an_unregistered_provider_says_so(self, monkeypatch):
        post, _ = transport(lambda _b: ok({}, status=404))
        monkeypatch.setattr(httpx, "post", post)

        with pytest.raises(ValueError, match="not registered"):
            set_cloud_key(LEMONADE, "amdoai", "k")

    def test_an_env_var_conflict_is_reported_not_raised(self, monkeypatch):
        """409 means an operator's env var won, which is Lemonade's documented
        guarantee -- a fact to surface, not a failure to abort on."""
        post, _ = transport(
            lambda _b: ok({"error": {"message": "LEMONADE_AMDOAI_API_KEY is set"}}, status=409)
        )
        monkeypatch.setattr(httpx, "post", post)

        result = set_cloud_key(LEMONADE, "amdoai", "k")
        assert result.env_var_set
        assert "LEMONADE_AMDOAI_API_KEY" in result.warning


def test_env_var_name_matches_lemonade_s_convention():
    assert env_var_name("amdoai") == "LEMONADE_AMDOAI_API_KEY"


class TestInstallKnownProvider:
    """`set_cloud_key` cannot do this: it only re-sends a key to a provider
    Lemonade already knows about, and a fresh Lemonade (or this machine
    before this session's investigation) has never heard of `amdonprem` at
    all. This is the full install that gap needed -- the same shape
    `register_cloud_provider` gives the default, pointed at a known
    secondary's own base URL instead.
    """

    def test_a_known_secondary_gets_its_own_base_url_and_the_defaults_auth_shape(
        self, monkeypatch
    ):
        post, sent = transport(lambda _b: ok({"models_discovered": 13}))
        monkeypatch.setattr(httpx, "post", post)

        install_known_provider(LEMONADE, ModelSettings(), "amdonprem", api_key="k")

        assert sent["json"]["provider"] == "amdonprem"
        assert sent["json"]["base_url"] == "https://llm-api.example.test/OnPrem"
        # Same auth shape as the default -- the thing that makes one pasted
        # key work for both without a second one being invented.
        assert sent["json"]["auth_header_name"] == "Ocp-Apim-Subscription-Key"
        assert sent["json"]["auth_header_prefix"] == ""
        assert sent["json"]["wire_format"] == "openai"
        assert sent["json"]["api_key"] == "k"

    def test_an_unknown_provider_is_a_caller_bug_not_a_network_call(self, monkeypatch):
        def must_not_be_called(*a, **k):
            raise AssertionError("an unknown provider must never reach the network")

        monkeypatch.setattr(httpx, "post", must_not_be_called)

        with pytest.raises(KeyError):
            install_known_provider(LEMONADE, ModelSettings(), "made-up", api_key="k")


class TestReassertProvider:
    """The one place that decides which of `register_cloud_provider`,
    `set_cloud_key` and `install_known_provider` a provider needs, so the
    sidecar's startup loop and `cos lemonade provider` are one piece of logic
    rather than two that can quietly disagree.
    """

    def test_the_default_always_takes_the_full_install(self, monkeypatch):
        calls = []
        monkeypatch.setattr(
            "chief_of_staff.models.provider.register_cloud_provider",
            lambda *a, **k: calls.append("register") or Registration("amdoai", "", 50),
        )
        monkeypatch.setattr(
            "chief_of_staff.models.provider.set_cloud_key",
            lambda *a, **k: calls.append("set_key") or Registration("amdoai", "", 50),
        )

        result = reassert_provider(LEMONADE, ModelSettings(), "amdoai", "k", is_default=True)

        assert calls == ["register"]
        assert result.models_discovered == 50

    def test_an_already_registered_secondary_just_resends_the_key(self, monkeypatch):
        monkeypatch.setattr(
            "chief_of_staff.models.provider.set_cloud_key",
            lambda *a, **k: Registration("amdonprem", "", 13),
        )

        def must_not_be_called(*a, **k):
            raise AssertionError("an already-registered provider must not be reinstalled")

        monkeypatch.setattr(
            "chief_of_staff.models.provider.install_known_provider", must_not_be_called
        )

        result = reassert_provider(
            LEMONADE, ModelSettings(), "amdonprem", "k", is_default=False
        )
        assert result.models_discovered == 13

    def test_an_unregistered_known_secondary_falls_back_to_a_full_install(self, monkeypatch):
        def not_registered(*a, **k):
            raise ValueError("'amdonprem' is not registered with Lemonade. Register it first.")

        monkeypatch.setattr("chief_of_staff.models.provider.set_cloud_key", not_registered)
        monkeypatch.setattr(
            "chief_of_staff.models.provider.install_known_provider",
            lambda *a, **k: Registration("amdonprem", "", 13),
        )

        result = reassert_provider(
            LEMONADE, ModelSettings(), "amdonprem", "k", is_default=False
        )
        assert result.models_discovered == 13

    def test_an_unregistered_unknown_provider_still_raises(self, monkeypatch):
        """Today's behaviour, unchanged: a provider this module does not know
        a base URL for cannot fall back to anything."""

        def not_registered(*a, **k):
            raise ValueError("'made-up' is not registered with Lemonade. Register it first.")

        monkeypatch.setattr("chief_of_staff.models.provider.set_cloud_key", not_registered)

        with pytest.raises(ValueError, match="not registered"):
            reassert_provider(LEMONADE, ModelSettings(), "made-up", "k", is_default=False)

    def test_a_different_failure_is_never_retried_as_an_install(self, monkeypatch):
        """Only the specific 'not registered' message means 'try an install
        instead' -- a bad key or an unreachable gateway would not be fixed by
        retrying as one, so it must propagate exactly as `set_cloud_key`
        raised it."""

        def bad_key(*a, **k):
            raise ValueError("Lemonade refused the key: bad key")

        def must_not_be_called(*a, **k):
            raise AssertionError("a non-404 failure must not fall back to install")

        monkeypatch.setattr("chief_of_staff.models.provider.set_cloud_key", bad_key)
        monkeypatch.setattr(
            "chief_of_staff.models.provider.install_known_provider", must_not_be_called
        )

        with pytest.raises(ValueError, match="bad key"):
            reassert_provider(LEMONADE, ModelSettings(), "amdonprem", "k", is_default=False)


# == Which key a provider uses ==============================================


class FakeStore:
    """The three methods `KeyStore` declares, over a dict.

    A stub rather than the real `SecretStore`: these tests write and delete,
    and an unstubbed store would put fixtures into -- and remove real keys
    from -- the developer's own Windows Credential Manager.
    """

    def __init__(self, **entries):
        self.entries = dict(entries)

    def get(self, key):
        return self.entries.get(key)

    def set(self, key, value):
        self.entries[key] = value

    def delete(self, key):
        self.entries.pop(key, None)


def _gateway_settings() -> Settings:
    return Settings(models={"cloud_base_url": "https://llm-api.example.test/OpenAI"})


DEFAULT = ModelSettings().cloud_provider_name
SECOND = next(iter(KNOWN_SECONDARY_BASE_URLS))
ENTRY = key_store_name(DEFAULT)


@pytest.fixture(autouse=True)
def no_house_keys(monkeypatch):
    """`resolve_key` prefers `LEMONADE_<PROVIDER>_API_KEY`, and this machine
    may carry one for real. Without this, these tests would pass on the
    developer's own key and the stored-key path would never run."""
    for provider in onboarding_providers(_gateway_settings()):
        monkeypatch.delenv(env_var_name(provider), raising=False)


class TestResolveKey:
    """One function decides which key a provider uses. Three call sites used
    to decide it independently, and the one that disagreed left `amdonprem`
    permanently keyless on any install whose key predated the fix."""

    def test_two_providers_share_one_key_rather_than_each_having_their_own(self):
        """The whole correction. `amdoai` and `amdonprem` are two surfaces of
        one AMD gateway behind one subscription key; storing it per provider
        meant pasting it once configured exactly one of them."""
        assert key_name(DEFAULT) == key_name(SECOND)
        assert key_store_name(DEFAULT) == key_store_name(SECOND)

        store = FakeStore(**{ENTRY: "shared"})
        for provider in (DEFAULT, SECOND):
            resolved = resolve_key(provider, store)
            assert resolved.key == "shared"
            assert resolved.source == "stored"

    def test_an_environment_variable_beats_the_stored_key(self, monkeypatch):
        """lemond inherits our environment, so a variable set there is what is
        actually serving the call -- by Lemonade's own design, which answers
        409 to a key supplied alongside one. Reporting the stored key here
        would describe a credential that is not in use."""
        monkeypatch.setenv(env_var_name(SECOND), "house-key")
        store = FakeStore(**{ENTRY: "shared"})

        assert resolve_key(SECOND, store).source == "env"
        assert resolve_key(SECOND, store).key == "house-key"
        # One provider, not the key: its sibling still uses the stored one.
        assert resolve_key(DEFAULT, store).source == "stored"

    def test_nothing_anywhere_is_none_and_carries_no_key(self):
        resolved = resolve_key(DEFAULT, FakeStore())
        assert resolved.source == "none"
        assert resolved.key == ""
        assert resolved.usable is False
        # The variable is named whatever the state, because the onboarding
        # screen offers it as the alternative in every one of them.
        assert resolved.env_var == env_var_name(DEFAULT)

    def test_a_provider_with_no_entry_in_the_map_keeps_its_own_name(self):
        """A deployment that renames `cloud_provider_name` must keep resolving
        to `cloud.<provider>.key` exactly as before, rather than silently
        falling into some other provider's credential."""
        assert key_store_name("a-renamed-gateway") == "cloud.a-renamed-gateway.key"


class TestOnboardingProviders:
    """Which providers get a key handed to them at all."""

    def test_a_known_secondary_survives_having_no_tag_assigned_to_it(self):
        """The chicken-and-egg that stranded the on-prem tier outright.

        This list used to be the default plus whatever `ModelSpec`s named, so
        a provider was registered *because* a tag pointed at it -- while a tag
        can only be pointed at a model the catalogue holds, and an
        unregistered provider discovers nothing. Measured live on 2026-10-15:
        one click on the Turbo routing profile moved `summarize` to the cloud,
        `amdonprem` left this list, lemond logged "Skipping cloud discovery
        for 'amdonprem': no API key resolvable", and no sequence of UI actions
        could get the on-prem tier back.
        """
        from chief_of_staff.config import Provider as ConfigProvider

        settings = Settings()
        for tag, spec in settings.models.assignments.items():
            settings.models.assignments[tag] = spec.model_copy(
                update={"provider": ConfigProvider.CLOUD, "provider_name": DEFAULT}
            )
        assert not any(
            spec.provider_name == SECOND for spec in settings.models.assignments.values()
        )

        assert SECOND in onboarding_providers(settings)

    def test_the_default_still_leads_and_nothing_repeats(self):
        providers = onboarding_providers(Settings())
        assert providers[0] == DEFAULT
        assert len(providers) == len(set(providers))
        assert set(KNOWN_SECONDARY_BASE_URLS) <= set(providers)


class TestKeyGrouping:
    def test_one_key_name_per_distinct_key_in_first_seen_order(self):
        """What the onboarding screen draws a paste box for. Two providers on
        one key must produce ONE box -- a box each is how the second provider
        came to be asked for a key the user had already given."""
        assert key_names(_gateway_settings()) == (key_name(DEFAULT),)

    def test_providers_using_names_the_blast_radius_of_a_key(self):
        """Removing a key has to reach every provider it served, or one keeps
        running on a credential the screen reports as gone."""
        assert providers_using(key_name(DEFAULT), _gateway_settings()) == (DEFAULT, SECOND)

    def test_an_unknown_key_name_serves_nobody(self):
        assert providers_using("nobody-uses-this", _gateway_settings()) == ()


class TestMigrateKeyNames:
    def test_an_old_per_provider_key_moves_to_its_key_name(self):
        store = FakeStore(**{f"cloud.{DEFAULT}.key": "the-old-key"})
        moved = migrate_key_names(store, _gateway_settings())

        assert moved == [ENTRY]
        assert store.get(ENTRY) == "the-old-key"
        assert store.get(f"cloud.{DEFAULT}.key") is None

    def test_it_is_idempotent(self):
        store = FakeStore(**{f"cloud.{DEFAULT}.key": "the-old-key"})
        migrate_key_names(store, _gateway_settings())
        before = dict(store.entries)

        assert migrate_key_names(store, _gateway_settings()) == []
        assert store.entries == before

    def test_a_fresh_install_with_nothing_stored_is_untouched(self):
        store = FakeStore()
        assert migrate_key_names(store, _gateway_settings()) == []
        assert store.entries == {}

    def test_a_key_already_at_the_new_name_wins_and_the_old_one_is_dropped(self):
        """The new name is where every read goes, so it is the current key by
        definition. Overwriting it from the old entry would silently restore a
        credential the user had already replaced."""
        store = FakeStore(**{ENTRY: "the-current-key", f"cloud.{DEFAULT}.key": "stale"})
        assert migrate_key_names(store, _gateway_settings()) == []
        assert store.get(ENTRY) == "the-current-key"
        assert store.get(f"cloud.{DEFAULT}.key") is None

    def test_a_retired_providers_key_is_purged_rather_than_carried_forward(self):
        """`instinct-coder` left `onboarding_providers` when `Tag.SUMMARIZE`
        moved to `amdonprem`, and nothing removed the key it had stored. An
        entry no code path reads is a credential sitting on disk for no
        reason, and it looks configured to anyone inspecting the vault."""
        store = FakeStore(**{"cloud.instinct-coder.key": "a-dead-orphan"})
        migrate_key_names(store, _gateway_settings())
        assert store.get("cloud.instinct-coder.key") is None


class TestAssertProviders:
    """The one loop behind the sidecar's startup registration, `cos lemonade
    provider` and the paste path. It must never raise -- the sidecar calls it
    from a daemon thread where an escaping exception is invisible."""

    def _stub(self, monkeypatch, *, default, secondary):
        def answer(value):
            def call(*a, **k):
                if isinstance(value, BaseException):
                    raise value
                return value

            return call

        monkeypatch.setattr(
            "chief_of_staff.models.provider.register_cloud_provider", answer(default)
        )
        monkeypatch.setattr(
            "chief_of_staff.models.provider.set_cloud_key", answer(secondary)
        )

    def test_one_stored_key_reaches_every_provider(self, monkeypatch):
        """The defect, stated as a property: a provider with no entry of its
        own used to be skipped with `reason=no_key` and register with
        nothing."""
        self._stub(
            monkeypatch,
            default=Registration(provider=DEFAULT, base_url="x", models_discovered=5),
            secondary=Registration(provider=SECOND, base_url="", models_discovered=13),
        )
        outcomes = assert_providers(LEMONADE, _gateway_settings(), FakeStore(**{ENTRY: "shared"}))

        assert [o.provider for o in outcomes] == [DEFAULT, SECOND]
        assert all(o.usable for o in outcomes)
        assert all(o.resolved.source == "stored" for o in outcomes)

    def test_it_writes_nothing_to_the_store(self, monkeypatch):
        """Keys are resolved at use time. A copy written here is what the old
        auto-provisioning did, and it would keep serving the previous
        subscription after a re-paste."""
        self._stub(
            monkeypatch,
            default=Registration(provider=DEFAULT, base_url="x", models_discovered=5),
            secondary=Registration(provider=SECOND, base_url="", models_discovered=13),
        )
        store = FakeStore(**{ENTRY: "shared"})
        assert_providers(LEMONADE, _gateway_settings(), store)

        assert store.entries == {ENTRY: "shared"}

    def test_one_provider_raising_does_not_cost_the_next_its_turn(self, monkeypatch):
        self._stub(
            monkeypatch,
            default=ValueError("Lemonade refused the provider registration"),
            secondary=Registration(provider=SECOND, base_url="", models_discovered=13),
        )
        outcomes = assert_providers(LEMONADE, _gateway_settings(), FakeStore(**{ENTRY: "shared"}))

        failed, worked = outcomes
        assert failed.error_type == "ValueError"
        assert failed.registration is None
        assert worked.usable is True

    def test_no_key_anywhere_is_reported_rather_than_attempted(self, monkeypatch):
        def must_not_be_called(*a, **k):
            raise AssertionError("must not register with no resolvable key")

        monkeypatch.setattr(
            "chief_of_staff.models.provider.register_cloud_provider", must_not_be_called
        )
        monkeypatch.setattr(
            "chief_of_staff.models.provider.set_cloud_key", must_not_be_called
        )
        outcomes = assert_providers(LEMONADE, _gateway_settings(), FakeStore())

        assert all(not o.attempted for o in outcomes)
        assert all(o.resolved.source == "none" for o in outcomes)
        assert all(o.error == "" for o in outcomes)

    def test_only_narrows_the_loop_to_the_named_providers(self, monkeypatch):
        self._stub(
            monkeypatch,
            default=Registration(provider=DEFAULT, base_url="x", models_discovered=5),
            secondary=Registration(provider=SECOND, base_url="", models_discovered=13),
        )
        outcomes = assert_providers(
            LEMONADE, _gateway_settings(), FakeStore(**{ENTRY: "shared"}), only=[SECOND]
        )
        assert [o.provider for o in outcomes] == [SECOND]
