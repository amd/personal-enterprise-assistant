# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The running model gateway must agree with the currently verified account."""

import json

import pytest

from chief_of_staff.auth.secrets import SecretStore
from chief_of_staff.config import Settings
from chief_of_staff.deployment import load_deployment
from chief_of_staff.models import configured_gateways as gateways
from chief_of_staff.models.provider import Cleared, Registration
from chief_of_staff.storage.connection_accounts import AccountRepo
from chief_of_staff.storage.db import get_connection
from chief_of_staff.storage.migrate import migrate
from chief_of_staff.web_search import gateway as web_search


@pytest.fixture(autouse=True)
def memory_vault(monkeypatch):
    entries = {}
    monkeypatch.setattr(SecretStore, "get", lambda self, key: entries.get(key))
    monkeypatch.setattr(
        SecretStore, "set", lambda self, key, value: entries.__setitem__(key, value)
    )
    monkeypatch.setattr(SecretStore, "delete", lambda self, key: entries.pop(key, None))


def test_repeatable_gateways_disconnect_and_endpoint_rebinding(tmp_path, monkeypatch):
    settings = Settings(data_dir=tmp_path)
    db = get_connection(settings.db_path)
    migrate(db)
    profile = tmp_path / "deployment.json"
    monkeypatch.setenv("COS_DEPLOYMENT_JSON", str(profile))

    def write(url):
        profile.write_text(
            json.dumps(
                {
                    "schemaVersion": 1,
                    "connections": [
                        {
                            "id": "ai",
                            "type": "gateway",
                            "label": "Example",
                            "authMethod": "bearer-key",
                            "endpoint": url,
                        }
                    ],
                }
            )
        )
        return load_deployment().connections[0]

    spec = write("https://cloud.example.test/v1")
    repo = AccountRepo(db)

    def activate(account, spec, key):
        stage = account.staging(spec)
        stage.store().set("gateway.key", key)
        repo.activate(account, stage, "verified")

    first, second = repo.create(spec), repo.create(spec)
    activate(first, spec, "synthetic-first")
    activate(second, spec, "synthetic-second")
    posts = {}
    cleared = []

    def install(_url, **payload):
        posts[payload["provider"]] = payload
        return Registration(payload["provider"], payload["base_url"], 1)

    def clear(_url, name, **_kwargs):
        cleared.append(name)
        return Cleared(name, cleared=True)

    monkeypatch.setattr(gateways, "_install", install)
    monkeypatch.setattr(gateways, "clear_cloud_key", clear)

    def run():
        posts.clear()
        gateways.reconcile("http://127.0.0.1:13305", settings, None, 1.0)

    run()
    assert {p["api_key"] for p in posts.values()} == {"synthetic-first", "synthetic-second"}
    assert all(
        p["auth_header"] == "Authorization" and p["auth_prefix"] == "Bearer "
        for p in posts.values()
    )
    first_name, second_name = gateways.provider_name(first), gateways.provider_name(second)
    assert set(posts) == {first_name, second_name}
    repo.remove(second)
    run()
    assert cleared == [second_name]
    assert set(posts) == {first_name}
    spec = write("https://changed.example.test/v1")
    run()
    assert not posts and cleared == [second_name, first_name]
    activate(repo.account("ai", first.id), spec, "synthetic-reverified")
    run()
    assert len(posts) == 1 and first_name not in posts
    assert next(iter(posts.values()))["base_url"] == spec.endpoint
    assert next(iter(posts.values()))["api_key"] == "synthetic-reverified"


def test_web_search_and_legacy_assignments_keep_one_account(tmp_path, monkeypatch):
    profile = tmp_path / "deployment.json"
    profile.write_text(
        json.dumps(
            {
                "schemaVersion": 1,
                "connections": [
                    {
                        "id": "gateway",
                        "type": "gateway",
                        "label": "Old service",
                        "authMethod": "api-key",
                        "endpoint": "https://llm-api.example.test/OpenAI",
                    }
                ],
            }
        )
    )
    monkeypatch.setenv("COS_DEPLOYMENT_JSON", str(profile))
    monkeypatch.delenv("LEMONADE_AMDOAI_API_KEY", raising=False)
    settings = Settings(data_dir=tmp_path)
    monkeypatch.setattr(web_search, "get_settings", lambda: settings)
    db = get_connection(settings.db_path)
    migrate(db)
    repo = AccountRepo(db)
    spec = load_deployment().connections[0]
    for name in ["first", "second"]:
        account = repo.create(spec)
        account.store().set("gateway.key", name)
        repo.activate(account, account, name)
    accounts = gateways.verified_accounts(db)
    owner = gateways.legacy_owner(db, accounts)
    assert owner == accounts[0][1].id
    aliases = frozenset({"amdoai"})
    assert gateways.recovery_target(db, aliases) == (aliases, None)
    accounts[0][1].store().delete("gateway.key")
    assert gateways.recovery_target(db, aliases) == (frozenset(), spec.id)
    accounts[0][1].store().set("gateway.key", "first")
    assert set(name for name, *_ in gateways.routes(accounts, owner)) == {
        "amdoai",
        "amdonprem",
        *(gateways.provider_name(a) for _, a in accounts),
    }
    assert web_search._target(None) == ("https://llm-api.example.test/openai/responses", "first")
    repo.remove(accounts[0][1])
    surviving = gateways.verified_accounts(db)
    assert gateways.legacy_owner(db, surviving) == owner
    assert gateways.recovery_target(db, aliases) == (frozenset(), None)
    assert [name for name, *_ in gateways.routes(surviving, owner)] == [
        gateways.provider_name(surviving[0][1])
    ]
    assert not web_search._target(None)[1]


def test_targeted_recovery_keeps_the_original_legacy_owner(tmp_path, monkeypatch):
    profile = tmp_path / "deployment.json"
    profile.write_text(
        json.dumps(
            {
                "schemaVersion": 1,
                "connections": [
                    {
                        "id": "gateway",
                        "type": "gateway",
                        "label": "Example",
                        "authMethod": "api-key",
                        "endpoint": "https://llm-api.example.test/OpenAI",
                    }
                ],
            }
        )
    )
    monkeypatch.setenv("COS_DEPLOYMENT_JSON", str(profile))
    settings = Settings(data_dir=tmp_path)
    db = get_connection(settings.db_path)
    migrate(db)
    repo = AccountRepo(db)
    spec = load_deployment().connections[0]
    first, second = repo.create(spec), repo.create(spec)
    for account, key in ((first, "synthetic-first"), (second, "synthetic-second")):
        account.store().set("gateway.key", key)
        repo.activate(account, account, key)

    installed = []
    cleared = []

    def install(_url, **payload):
        installed.append(payload)
        return Registration(payload["provider"], payload["base_url"], 2)

    monkeypatch.setattr(gateways, "_install", install)
    monkeypatch.setattr(
        gateways,
        "clear_cloud_key",
        lambda _url, provider, **_kwargs: cleared.append(provider) or Cleared(provider, True),
    )

    gateways.reconcile("http://127.0.0.1:13305", settings, None, 1.0, only=("amdoai",))

    assert [payload["provider"] for payload in installed] == ["amdoai"]
    assert [payload["api_key"] for payload in installed] == ["synthetic-first"]
    assert cleared == []

    installed.clear()
    scoped = gateways.provider_name(second)
    gateways.reconcile("http://127.0.0.1:13305", settings, None, 1.0, only=(scoped,))

    assert [payload["provider"] for payload in installed] == [scoped]
    assert [payload["api_key"] for payload in installed] == ["synthetic-second"]

    repo.remove(first)
    installed.clear()
    gateways.reconcile("http://127.0.0.1:13305", settings, None, 1.0, only=("amdoai",))

    assert installed == []
    assert cleared == []
