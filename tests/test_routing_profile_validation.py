# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Fail-closed validation for deployment-selected routing assignments."""

from __future__ import annotations

import json

import pytest

from chief_of_staff.config import ModelSpec, Provider, Settings, Tag, WireFormat
from chief_of_staff.deployment import ConnectionSpec
from chief_of_staff.errors import AssignmentRejected
from chief_of_staff.models import assignments
from chief_of_staff.models.catalogue import CatalogueEntry
from chief_of_staff.models.configured_gateways import provider_name
from chief_of_staff.models.profile_routing import (
    activate_profile,
    ensure_ready,
    routing_errors,
    routing_state,
    unavailable_assignment,
)
from chief_of_staff.models.router import ModelRouter
from chief_of_staff.storage.connection_accounts import AccountRepo
from chief_of_staff.storage.db import connect
from chief_of_staff.storage.migrate import migrate


def _connection() -> ConnectionSpec:
    return ConnectionSpec.model_validate(
        {
            "id": "models",
            "type": "gateway",
            "label": "Synthetic model service",
            "authMethod": "bearer-key",
            "endpoint": "https://models.example.test/OpenAI",
        }
    )


def _deployment(tmp_path, monkeypatch, balanced: dict[str, object]) -> ConnectionSpec:
    spec = _connection()
    path = tmp_path / "deployment.json"
    path.write_text(
        json.dumps(
            {
                "schemaVersion": 1,
                "connections": [spec.model_dump(by_alias=True, mode="json")],
                "defaultProfile": "balanced",
                "routingProfiles": {
                    "private": {"chat": {"kind": "local", "model": "private-chat"}},
                    "balanced": balanced,
                    "turbo": {"chat": {"kind": "local", "model": "turbo-chat"}},
                },
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("COS_DEPLOYMENT_JSON", str(path))
    return spec


def _runtime(tmp_path) -> tuple[Settings, object]:
    settings = Settings(data_dir=tmp_path / "data")
    db = connect(settings.db_path)
    migrate(db)
    return settings, db


def _verified_account(repo: AccountRepo, spec: ConnectionSpec):
    candidate = repo.create(spec)
    repo.activate(candidate, candidate, "Synthetic verified account")
    account = repo.account(spec.id, candidate.id)
    assert account is not None
    return account


def _cloud_entry(provider: str, model: str) -> CatalogueEntry:
    return CatalogueEntry(
        name=f"{provider}.{model}",
        model=model,
        provider_name=provider,
        recipe="cloud",
        downloaded=True,
        wire_format=WireFormat.OPENAI,
    )


def test_validated_chat_tool_parameters_are_restored_after_switching_back(
    tmp_path, monkeypatch,
):
    spec = _deployment(
        tmp_path,
        monkeypatch,
        {"chat": {"kind": "gateway", "connectionId": "models", "model": "synthetic-chat"}},
    )
    settings, db = _runtime(tmp_path)
    account = _verified_account(AccountRepo(db), spec)
    assignments.hydrate_from_disk(settings)
    provider = provider_name(account)
    assert settings.models.assignments[Tag.CHAT].provider_name == provider
    entry = _cloud_entry(provider, "synthetic-chat")
    probes: list[str] = []
    monkeypatch.setattr(assignments, "choices", lambda *_args, **_kwargs: {entry.name: entry})
    monkeypatch.setattr(
        assignments,
        "probe_tool_support",
        lambda _base, _spec, target, **_kwargs: (
            probes.append(target) or {"tool_params": {"reasoning_effort": "none"}}
        ),
    )

    first = ensure_ready(settings.models, Tag.CHAT, "http://synthetic.invalid")
    assert probes == [entry.name]
    assert first.tool_params == {"reasoning_effort": "none"}
    activate_profile(settings, db, "private")
    activate_profile(settings, db, "balanced")
    restored = ensure_ready(settings.models, Tag.CHAT, "http://synthetic.invalid")

    assert restored.tool_params == {"reasoning_effort": "none"}
    assert settings.models.assignments[Tag.CHAT].tool_params == {"reasoning_effort": "none"}
    assert probes == [entry.name, entry.name]


def test_local_deployment_target_cannot_dispatch_a_cloud_catalogue_entry(
    tmp_path, monkeypatch,
):
    _deployment(
        tmp_path,
        monkeypatch,
        {"classify": {"kind": "local", "model": "synthetic.cloud-model"}},
    )
    settings, _db = _runtime(tmp_path)
    assignments.hydrate_from_disk(settings)
    entry = _cloud_entry("synthetic", "cloud-model")
    monkeypatch.setattr(assignments, "choices", lambda *_args, **_kwargs: {entry.name: entry})
    router = ModelRouter("http://synthetic.invalid", settings.models)
    posts: list[object] = []
    monkeypatch.setattr(router, "_post", lambda *_args, **_kwargs: posts.append(object()))

    with pytest.raises(AssignmentRejected, match="local deployment default"):
        router.complete(Tag.CLASSIFY, "synthetic request")

    assert posts == []


def test_ambiguous_gateway_accounts_leave_the_deployment_target_unavailable(
    tmp_path, monkeypatch,
):
    spec = _deployment(
        tmp_path,
        monkeypatch,
        {"chat": {"kind": "gateway", "connectionId": "models", "model": "synthetic-chat"}},
    )
    settings, db = _runtime(tmp_path)
    repo = AccountRepo(db)
    _verified_account(repo, spec)
    _verified_account(repo, spec)

    assignments.hydrate_from_disk(settings)

    assert unavailable_assignment(settings.models.assignments[Tag.CHAT])
    assert "More than one gateway account" in routing_errors(settings.models)["chat"]
    assert routing_state(db).owners == {}


def test_pinned_gateway_owner_is_not_replaced_by_a_remaining_sibling(
    tmp_path, monkeypatch,
):
    spec = _deployment(
        tmp_path,
        monkeypatch,
        {"chat": {"kind": "gateway", "connectionId": "models", "model": "synthetic-chat"}},
    )
    settings, db = _runtime(tmp_path)
    repo = AccountRepo(db)
    original = _verified_account(repo, spec)
    assignments.hydrate_from_disk(settings)
    assert routing_state(db).owners == {"models": original.id}

    _verified_account(repo, spec)
    repo.remove(original)
    activate_profile(settings, db, "balanced")

    assert unavailable_assignment(settings.models.assignments[Tag.CHAT])
    assert routing_state(db).owners == {"models": original.id}
    assert "originally selected gateway account" in routing_errors(settings.models)["chat"]


def test_tool_refusal_blocks_completion_before_any_dispatch(tmp_path, monkeypatch):
    spec = _deployment(
        tmp_path,
        monkeypatch,
        {"chat": {"kind": "gateway", "connectionId": "models", "model": "synthetic-chat"}},
    )
    settings, db = _runtime(tmp_path)
    account = _verified_account(AccountRepo(db), spec)
    assignments.hydrate_from_disk(settings)
    entry = _cloud_entry(provider_name(account), "synthetic-chat")
    monkeypatch.setattr(assignments, "choices", lambda *_args, **_kwargs: {entry.name: entry})
    monkeypatch.setattr(
        assignments,
        "probe_tool_support",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssignmentRejected("synthetic tool refusal")
        ),
    )
    router = ModelRouter("http://synthetic.invalid", settings.models)
    posts: list[object] = []
    monkeypatch.setattr(router, "_post", lambda *_args, **_kwargs: posts.append(object()))

    with pytest.raises(AssignmentRejected, match="synthetic tool refusal"):
        router.complete(Tag.CHAT, "synthetic request")

    assert posts == []


def test_omitted_job_inherits_the_existing_global_cloud_provider(tmp_path, monkeypatch):
    from chief_of_staff import config

    _deployment(tmp_path, monkeypatch, {})
    settings, _db = _runtime(tmp_path)
    configured = Settings(data_dir=tmp_path / "configured")
    configured.models.cloud_provider_name = "synthetic"
    configured.models.assignments[Tag.CLASSIFY] = ModelSpec(
        provider=Provider.CLOUD, model="inherited-model", budget_param="max_completion_tokens",
    )
    monkeypatch.setattr(config, "load_settings", lambda: configured)
    assignments.hydrate_from_disk(settings)
    entry = _cloud_entry("synthetic", "inherited-model")
    monkeypatch.setattr(assignments, "choices", lambda *_args, **_kwargs: {entry.name: entry})

    inherited = ensure_ready(settings.models, Tag.CLASSIFY, "http://synthetic.invalid")

    assert inherited.provider_name == "synthetic"
    assert inherited.model == "inherited-model"
