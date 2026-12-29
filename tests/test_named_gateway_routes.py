# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Named model routes retain their verified account and explicit location."""

import hashlib
import json
from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace

import httpx
import pytest
from langchain_core.messages import AIMessage, HumanMessage

from chief_of_staff.agent.conversation import Conversation
from chief_of_staff.auth.secrets import SecretStore
from chief_of_staff.config import ModelSpec, Provider, Settings, Tag
from chief_of_staff.deployment import ConnectionSpec, DeploymentProfile
from chief_of_staff.models import configured_gateways as gateways
from chief_of_staff.models.provenance import completion_recorder
from chief_of_staff.models.provider import Registration, _install
from chief_of_staff.models.router import Completion
from chief_of_staff.storage.connection_accounts import AccountRepo, binding_for
from chief_of_staff.storage.db import get_connection, transaction
from chief_of_staff.storage.migrate import migrate
from chief_of_staff.storage.token_usage_repo import TokenUsageRepo
from chief_of_staff.time_utils import utc_now


def connection(**updates):
    return ConnectionSpec.model_validate({
        "id": "models", "type": "gateway", "label": "Models", "authMethod": "bearer-key",
        "endpoint": "https://models.example.test/OpenAI", **updates,
    })


def named_connection():
    return connection(routes={
        "internal": {"endpoint": "https://models.example.test/OnPrem", "location": "onprem"},
    })


@pytest.fixture
def account_setup(tmp_path, monkeypatch):
    entries = {}
    monkeypatch.setattr(SecretStore, "get", lambda self, key: entries.get(key))
    monkeypatch.setattr(
        SecretStore, "set", lambda self, key, value: entries.__setitem__(key, value),
    )
    monkeypatch.setattr(SecretStore, "delete", lambda self, key: entries.pop(key, None))
    settings = Settings(data_dir=tmp_path)
    db = get_connection(settings.db_path)
    migrate(db)
    return settings, db, AccountRepo(db)


def activate(repo, spec, key="synthetic-key"):
    account = repo.create(spec)
    account.store().set("gateway.key", key)
    repo.activate(account, account, "Verified test account")
    return repo.account(spec.id, account.id)


def test_route_binding_preserves_existing_primary_identity(account_setup):
    _settings, _db, repo = account_setup
    original = connection()
    binding = json.dumps(["gateway", "bearer-key", original.endpoint, ""])
    assert binding_for(original) == binding
    account = activate(repo, original)
    expected = f"cos-{account.id}-{hashlib.sha256(binding.encode()).hexdigest()[:20]}"
    assert gateways.provider_name(account) == expected

    configured = named_connection()
    assert not account.usable(configured)
    stage = replace(account, binding=binding_for(configured))
    assert stage.usable(configured)
    assert gateways.provider_name(stage) == expected
    assert gateways.provider_name(stage, "internal") != expected
    changed_location = connection(routes={
        "internal": {"endpoint": "https://models.example.test/OnPrem", "location": "cloud"},
    })
    assert stage.usable(changed_location)
    changed_endpoint = connection(routes={
        "internal": {"endpoint": "https://models.example.test/Other"},
    })
    changed = replace(stage, binding=binding_for(changed_endpoint))
    assert gateways.provider_name(changed) == expected
    assert gateways.provider_name(changed, "internal") != gateways.provider_name(stage, "internal")
    extra_endpoint = connection(routes={
        "internal": {"endpoint": "https://models.example.test/OnPrem"},
        "second": {"endpoint": "https://models.example.test/Second"},
    })
    extra = replace(stage, binding=binding_for(extra_endpoint))
    assert gateways.provider_name(extra, "internal") == gateways.provider_name(stage, "internal")


def test_sibling_route_uses_same_account_key_and_explicit_location(account_setup, monkeypatch):
    settings, db, repo = account_setup
    spec = named_connection()
    profile = DeploymentProfile(schemaVersion=1, connections=[spec])
    monkeypatch.setattr(gateways, "load_deployment", lambda: profile)
    first = activate(repo, spec, "synthetic-first")
    second = activate(repo, spec, "synthetic-second")
    posted = []

    def install(_base, **payload):
        posted.append(payload)
        return Registration(payload["provider"], payload["base_url"], 2)

    monkeypatch.setattr(gateways, "_install", install)
    gateways.reconcile("http://test-runtime.invalid", settings, None, 1.0)
    assert len(posted) == 4
    for account, key in ((first, "synthetic-first"), (second, "synthetic-second")):
        provider = gateways.provider_name(account, "internal")
        route = next(row for row in posted if row["provider"] == provider)
        assert route["api_key"] == key
        assert route["base_url"] == "https://models.example.test/OnPrem"
        assert route["verified_account"] == (spec, account)
        assert gateways.provider_locations(db)[provider] == "onprem"
        assert gateways.provider_locations(db)[gateways.provider_name(account)] == "cloud"


def test_verified_named_registration_refuses_undeclared_endpoint(account_setup, monkeypatch):
    _settings, _db, repo = account_setup
    spec = named_connection()
    account = activate(repo, spec)
    provider = gateways.provider_name(account, "internal")
    calls = []

    def post(url, **kwargs):
        calls.append(kwargs["json"])
        return httpx.Response(200, json={"provider": provider, "models_discovered": 1})

    monkeypatch.setattr(httpx, "post", post)
    args = dict(
        provider=provider, verified_account=(spec, account), auth_header="Authorization",
        auth_prefix="Bearer ", wire_format="openai", api_key="synthetic-key",
        lemonade_key=None, timeout=1.0,
    )
    _install("http://test-runtime.invalid", base_url=spec.routes["internal"].endpoint, **args)
    assert calls[0]["base_url"] == "https://models.example.test/OnPrem"
    with pytest.raises(ValueError, match="verified connection"):
        _install("http://test-runtime.invalid", base_url="https://other.example.test/v1", **args)
    with pytest.raises(ValueError, match="verified connection"):
        _install("http://test-runtime.invalid", base_url=spec.endpoint, **args)
    assert len(calls) == 1


def test_named_recovery_never_installs_a_sibling_account(account_setup, monkeypatch):
    settings, db, repo = account_setup
    spec = named_connection()
    monkeypatch.setattr(
        gateways, "load_deployment", lambda: DeploymentProfile(schemaVersion=1, connections=[spec]),
    )
    first = activate(repo, spec)
    activate(repo, spec, "synthetic-sibling")
    provider = gateways.provider_name(first, "internal")
    first.store().delete("gateway.key")
    assert gateways.recovery_target(db, frozenset({provider})) == (frozenset(), spec.id)
    repo.remove(first)
    calls = []
    monkeypatch.setattr(gateways, "_install", lambda *args, **kwargs: calls.append(kwargs))
    results = gateways.reconcile("http://test-runtime.invalid", settings, None, 1, only=[provider])
    assert results == []
    assert calls == []


def test_legacy_key_cannot_be_adopted_for_new_named_endpoints(account_setup, monkeypatch):
    _settings, _db, repo = account_setup
    spec = ConnectionSpec.model_validate({
        "id": "gateway", "type": "gateway", "label": "Models", "authMethod": "api-key",
        "endpoint": "https://llm-api.example.test/OpenAI",
        "routes": {"new": {"endpoint": "https://llm-api.example.test/new"}},
    })
    monkeypatch.setattr(AccountRepo, "_legacy_principal", staticmethod(lambda _spec, _store: "old"))
    SecretStore().set("old", "synthetic-legacy")
    repo.migrate_legacy(DeploymentProfile(schemaVersion=1, connections=[spec]))
    assert repo.accounts_for("gateway") == []


def test_usage_on_an_onprem_route_is_recorded_as_onprem(account_setup, monkeypatch):
    """Recording happens inside a run's transaction, and chat reports no provider."""
    settings, db, repo = account_setup
    spec = named_connection()
    monkeypatch.setattr(
        gateways, "load_deployment",
        lambda: DeploymentProfile(schemaVersion=1, connections=[spec]),
    )
    account = activate(repo, spec)

    def assign(tag, provider):
        settings.models.assignments[tag] = ModelSpec(
            provider=Provider.CLOUD, model="model-a", provider_name=provider,
        )

    assign(Tag.SUMMARIZE, gateways.provider_name(account, "internal"))
    assign(Tag.RANK, gateways.provider_name(account))
    assign(Tag.EXTRACT, "amdonprem")
    assign(Tag.CODE_REVIEW, "unknown")
    assign(Tag.CHAT, gateways.provider_name(account, "internal"))
    record = completion_recorder(db, settings.models)
    tags = (Tag.SUMMARIZE, Tag.RANK, Tag.EXTRACT, Tag.CODE_REVIEW, Tag.CLASSIFY)
    with transaction(db):
        for tag in tags:
            record(Completion(text="ok", tag=tag, route_to="model-a", input_tokens=1))
    reply = AIMessage("ok", usage_metadata={
        "input_tokens": 1, "output_tokens": 1, "total_tokens": 2,
    })
    Conversation._record_usage(
        SimpleNamespace(_conn=db, _settings=settings, thread_id="chat-1"),
        [HumanMessage("hello"), reply], "model-a", fell_through=False,
    )

    units = TokenUsageRepo(db).units_since(utc_now() - timedelta(hours=1))
    assert {unit.tag: unit.location for unit in units} == {
        "summarize": "onprem", "rank": "cloud", "extract": "onprem",
        "code_review": "cloud", "classify": "local", "chat": "onprem",
    }
    assert {unit.placement for unit in units if unit.onprem} == {"cloud"}
