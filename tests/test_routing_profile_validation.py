# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Fail-closed validation for deployment-selected routing assignments."""

from __future__ import annotations

import json
from unittest.mock import Mock

import pytest

from chief_of_staff import sidecar
from chief_of_staff.config import ModelSpec, Provider, Settings, Tag, WireFormat
from chief_of_staff.deployment import ConnectionSpec
from chief_of_staff.errors import AssignmentRejected
from chief_of_staff.models import assignments, configured_gateways
from chief_of_staff.models.catalogue import CatalogueEntry
from chief_of_staff.models.configured_gateways import provider_name
from chief_of_staff.models.profile_routing import (
    activate_profile,
    active_routing_snapshot,
    ensure_ready,
    routing_state,
    unavailable_assignment,
)
from chief_of_staff.models.router import ModelRouter
from chief_of_staff.storage.connection_accounts import AccountRepo
from chief_of_staff.storage.db import connect
from chief_of_staff.storage.migrate import migrate

BASE = "http://synthetic.invalid"
CHAT = {"kind": "gateway", "connectionId": "models", "model": "synthetic-chat"}


def _deployment(tmp_path, monkeypatch, balanced=None, **gateway):
    spec = ConnectionSpec.model_validate({
        "id": "models", "type": "gateway", "label": "Synthetic model service",
        "authMethod": "bearer-key", "endpoint": "https://models.example.test/OpenAI", **gateway,
    })
    path = tmp_path / "deployment.json"
    path.write_text(json.dumps({
        "schemaVersion": 1,
        "connections": [spec.model_dump(by_alias=True, mode="json")],
        "defaultProfile": "balanced",
        "routingProfiles": {
            "private": {"chat": {"kind": "local", "model": "private-chat"}},
            "balanced": {"chat": CHAT} if balanced is None else balanced,
            "turbo": {"chat": {"kind": "local", "model": "turbo-chat"}},
        },
    }), encoding="utf-8")
    monkeypatch.setenv("COS_DEPLOYMENT_JSON", str(path))
    settings = Settings(data_dir=tmp_path / "data")
    db = connect(settings.db_path)
    migrate(db)
    return settings, db, spec


def _verified_account(repo: AccountRepo, spec: ConnectionSpec):
    candidate = repo.create(spec)
    repo.activate(candidate, candidate, "Synthetic verified account")
    account = repo.account(spec.id, candidate.id)
    assert account is not None
    return account


def _cloud_entry(monkeypatch, provider, model="synthetic-chat"):
    entry = CatalogueEntry(
        name=f"{provider}.{model}", model=model, provider_name=provider,
        recipe="cloud", downloaded=True, wire_format=WireFormat.OPENAI,
    )
    monkeypatch.setattr(assignments, "choices", Mock(return_value={entry.name: entry}))
    return entry


@pytest.fixture
def verified_chat(tmp_path, monkeypatch):
    settings, db, spec = _deployment(tmp_path, monkeypatch)
    account = _verified_account(AccountRepo(db), spec)
    assignments.hydrate_from_disk(settings)
    provider = provider_name(account)
    assert settings.models.assignments[Tag.CHAT].provider_name == provider
    return settings, db, _cloud_entry(monkeypatch, provider)


def test_chat_tool_parameters_are_restored_after_switching_back(verified_chat, monkeypatch):
    settings, db, entry = verified_chat
    probes: list[str] = []
    monkeypatch.setattr(
        assignments,
        "probe_tool_support",
        lambda _base, _spec, target, **_kwargs: (
            probes.append(target) or {"tool_params": {"reasoning_effort": "none"}}
        ),
    )

    first = ensure_ready(settings.models, Tag.CHAT, BASE)
    assert probes == [entry.name]
    assert first.tool_params == {"reasoning_effort": "none"}
    activate_profile(settings, db, "private")
    activate_profile(settings, db, "balanced")
    restored = ensure_ready(settings.models, Tag.CHAT, BASE)

    assert restored.tool_params == {"reasoning_effort": "none"}
    assert settings.models.assignments[Tag.CHAT].tool_params == {"reasoning_effort": "none"}
    assert probes == [entry.name, entry.name]


def assert_no_dispatch(settings, tag, reason):
    router = ModelRouter(BASE, settings.models)
    router._post = Mock()
    with pytest.raises(AssignmentRejected, match=reason):
        router.complete(tag, "synthetic request")
    router._post.assert_not_called()


def test_local_deployment_target_cannot_dispatch_a_cloud_catalogue_entry(tmp_path, monkeypatch):
    local = {"kind": "local", "model": "synthetic.cloud-model"}
    settings, _, _ = _deployment(tmp_path, monkeypatch, {"classify": local})
    assignments.hydrate_from_disk(settings)
    _cloud_entry(monkeypatch, "synthetic", "cloud-model")
    assert_no_dispatch(settings, Tag.CLASSIFY, "local deployment default")


def test_validation_uses_a_saved_assignment_host_not_the_default_base_url(monkeypatch):
    models = Settings().models
    spec = ModelSpec(
        provider=Provider.LEMONADE, model="saved-local-model", max_tokens=1024,
        host="http://saved-sidecar.invalid",
    )
    entry = CatalogueEntry(
        name=spec.model, model=spec.model, provider_name="", recipe="llamacpp",
        downloaded=True, wire_format=None,
    )
    choices = Mock(return_value={entry.name: entry})
    monkeypatch.setattr(assignments, "choices", choices)
    assert assignments.validate_spec(models, Tag.CLASSIFY, spec, BASE) == spec
    assert choices.call_count == 1
    assert choices.call_args.args[0] == spec.host


def test_primary_gateway_reuses_alias_for_defaults_and_saved_choices(tmp_path, monkeypatch):
    from chief_of_staff.auth.secrets import SecretStore
    from chief_of_staff.storage.settings_repo import SettingsRepo

    monkeypatch.setattr(SecretStore, "get", lambda self, key: None)

    settings, db, spec = _deployment(
        tmp_path, monkeypatch, balanced={"chat": {**CHAT, "connectionId": "gateway"}},
        id="gateway", authMethod="api-key", endpoint="https://llm-api.example.test/OpenAI",
    )
    account = _verified_account(AccountRepo(db), spec)
    activate_profile(settings, db, "balanced")
    default = settings.models.assignments[Tag.CHAT]
    assert default.provider_name == "amdoai"
    assert routing_state(db).owners == {"gateway": account.id}

    state = routing_state(db)
    saved = default.model_dump(mode="json")
    saved.update(model="personal", provider_name=provider_name(account))
    state.overrides = {"balanced": {"chat": saved}}
    state.pending = {"turbo": {"chat": f"{provider_name(account)}.other", "rank": "cos-other.x"}}
    SettingsRepo(db).set_routing_profiles(state.model_dump(mode="json"))
    activate_profile(settings, db, "balanced")
    choice = settings.models.assignments[Tag.CHAT]
    assert (choice.model, choice.provider_name) == ("personal", "amdoai")
    assert routing_state(db).pending["turbo"] == {"chat": "amdoai.other", "rank": "cos-other.x"}


def test_ambiguous_gateway_accounts_leave_the_deployment_target_unavailable(tmp_path, monkeypatch):
    settings, db, spec = _deployment(tmp_path, monkeypatch)
    repo = AccountRepo(db)
    _verified_account(repo, spec)
    _verified_account(repo, spec)

    assignments.hydrate_from_disk(settings)

    assert unavailable_assignment(settings.models.assignments[Tag.CHAT])
    active = active_routing_snapshot(settings.models)
    assert active is not None
    assert "More than one gateway account" in (active.assignments[Tag.CHAT].error or "")
    assert routing_state(db).owners == {}


def test_pinned_gateway_owner_is_not_replaced_by_a_remaining_sibling(tmp_path, monkeypatch):
    settings, db, spec = _deployment(tmp_path, monkeypatch)
    repo = AccountRepo(db)
    original = _verified_account(repo, spec)
    assignments.hydrate_from_disk(settings)
    assert routing_state(db).owners == {"models": original.id}

    _verified_account(repo, spec)
    repo.remove(original)
    activate_profile(settings, db, "balanced")

    assert unavailable_assignment(settings.models.assignments[Tag.CHAT])
    assert routing_state(db).owners == {"models": original.id}
    active = active_routing_snapshot(settings.models)
    assert active is not None
    assert "originally selected gateway account" in (active.assignments[Tag.CHAT].error or "")


def test_refresh_rebuilds_a_named_route_without_replacing_its_pinned_account(tmp_path, monkeypatch):
    route = {"endpoint": "https://models.example.test/OnPrem", "location": "onprem"}
    settings, db, spec = _deployment(
        tmp_path, monkeypatch, {"chat": {**CHAT, "route": "internal"}}, routes={"internal": route},
    )
    supervisor = Mock()
    supervisor.find_existing.return_value = None
    monkeypatch.setattr(sidecar, "build_supervisor", Mock(return_value=supervisor))
    assignments.hydrate_from_disk(settings)
    assert unavailable_assignment(settings.models.assignments[Tag.CHAT])
    missing = settings.models.assignments[Tag.CHAT].provider_name
    active = active_routing_snapshot(settings.models)
    assert active is not None
    assert active.locations[missing] == "onprem"

    repo = AccountRepo(db)
    original = _verified_account(repo, spec)
    configured_gateways.refresh_running(settings)
    active = active_routing_snapshot(settings.models)
    assert active is not None
    provider = provider_name(original, "internal")
    assert active.assignments[Tag.CHAT].spec.provider_name == provider
    assert active.assignments[Tag.CHAT].location == "onprem"
    _cloud_entry(monkeypatch, provider)
    monkeypatch.setattr(assignments, "probe_tool_support", lambda *_args, **_kwargs: {})
    assert (
        ensure_ready(settings.models, Tag.CHAT, BASE).provider_name
        == provider
    )

    _verified_account(repo, spec)
    repo.remove(original)
    configured_gateways.refresh_running(settings)

    active = active_routing_snapshot(settings.models)
    assert active is not None
    assert active.assignments[Tag.CHAT].location == "onprem"
    assert unavailable_assignment(active.assignments[Tag.CHAT].spec)
    assert active.locations[active.assignments[Tag.CHAT].spec.provider_name] == "onprem"
    assert "originally selected gateway account" in (active.assignments[Tag.CHAT].error or "")
    monkeypatch.setattr(
        assignments, "choices", lambda *_args, **_kwargs: pytest.fail("must not dispatch")
    )
    with pytest.raises(AssignmentRejected, match="originally selected gateway account"):
        ensure_ready(settings.models, Tag.CHAT, BASE)


def test_tool_refusal_blocks_completion_before_any_dispatch(verified_chat, monkeypatch):
    settings, _, _ = verified_chat
    refusal = AssignmentRejected("synthetic tool refusal")
    monkeypatch.setattr(assignments, "probe_tool_support", Mock(side_effect=refusal))
    assert_no_dispatch(settings, Tag.CHAT, "synthetic tool refusal")


def test_omitted_job_inherits_the_existing_global_cloud_provider(tmp_path, monkeypatch):
    from chief_of_staff import config

    settings, _, _ = _deployment(tmp_path, monkeypatch, {})
    configured = Settings(data_dir=tmp_path / "configured")
    configured.models.cloud_provider_name = "synthetic"
    configured.models.assignments[Tag.CLASSIFY] = ModelSpec(
        provider=Provider.CLOUD, model="inherited-model", budget_param="max_completion_tokens",
    )
    monkeypatch.setattr(config, "load_settings", lambda: configured)
    assignments.hydrate_from_disk(settings)
    _cloud_entry(monkeypatch, "synthetic", "inherited-model")

    inherited = ensure_ready(settings.models, Tag.CLASSIFY, BASE)

    assert inherited.provider_name == "synthetic"
    assert inherited.model == "inherited-model"
