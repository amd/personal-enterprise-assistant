# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Exercise deployment defaults through the API, CLI and real request builder."""

from __future__ import annotations

import hashlib
import json
import stat
from contextlib import contextmanager
from unittest.mock import Mock

import httpx
import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from chief_of_staff.api.app import create_app
from chief_of_staff.api.deps import db_dep, settings_dep
from chief_of_staff.auth.secrets import SecretStore
from chief_of_staff.config import Settings, Tag
from chief_of_staff.errors import AssignmentRejected
from chief_of_staff.models.chat_model import build_chat_model
from chief_of_staff.models.router import ModelRouter
from chief_of_staff.storage.db import connect
from chief_of_staff.storage.migrate import migrate

BASE = "http://profile-runtime.invalid"
TOKEN = "test-profile-token-" + "x" * 32
AUTH = {"Authorization": f"Bearer {TOKEN}"}


def write_profile(path, version=1):
    path.write_text(json.dumps({
        "schemaVersion": 1,
        "connections": [],
        "defaultProfile": "private",
        "routingProfiles": {
            "private": {
                "classify": {"kind": "local", "model": f"private-{version}"},
                "rank": {"kind": "local", "model": f"rank-{version}"},
            },
            "balanced": {"classify": {"kind": "local", "model": "balanced-model"}},
            "turbo": {"classify": {"kind": "local", "model": "turbo-model"}},
        },
    }), encoding="utf-8")
    path.chmod(stat.S_IREAD)
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.fixture
def runtime(respx_mock, monkeypatch):
    monkeypatch.setattr(SecretStore, "get", lambda self, key: None)
    monkeypatch.setattr("chief_of_staff.api.security.current_token", lambda: TOKEN)
    monkeypatch.setattr("chief_of_staff.api.deps.lemonade_base_url", lambda: BASE)
    monkeypatch.setattr("chief_of_staff.api.deps._lemonade_base_url", lambda **kwargs: BASE)
    monkeypatch.setattr(
        "chief_of_staff.api.deps._lemonade_endpoint", lambda *_, **__: Mock(base_url=BASE),
    )
    names = {
        "Qwen3-8B-GGUF", "private-1", "private-2", "rank-1", "rank-2",
        "balanced-model", "turbo-model", "personal-model",
    }
    respx_mock.get(f"{BASE}/api/v1/models").mock(return_value=httpx.Response(200, json={
        "data": [
            {"id": name, "labels": ["chat"], "recipe": "llamacpp", "downloaded": True}
            for name in sorted(names)
        ],
    }))
    respx_mock.get(f"{BASE}/api/v1/system-info").mock(
        return_value=httpx.Response(200, json={"cloud": {"providers": []}}),
    )
    calls = []

    def reply(request):
        body = json.loads(request.content)
        calls.append(body["model"])
        assert body["model"] in names
        return httpx.Response(200, json={
            "model": body["model"],
            "choices": [{"message": {"content": "pong"}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1},
        })

    respx_mock.post(f"{BASE}/api/v1/chat/completions").mock(side_effect=reply)
    return calls


@contextmanager
def client_for(settings, db):
    app = create_app(settings, with_scheduler=False)
    app.dependency_overrides[db_dep] = lambda: db
    app.dependency_overrides[settings_dep] = lambda: settings
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        yield client


def row(response, tag="classify"):
    assert response.status_code == 200, response.text
    return next(item for item in response.json()["assignments"] if item["tag"] == tag)


def test_read_only_defaults_survive_user_changes_restart_upgrade_and_reset(
    tmp_path, monkeypatch, runtime,
):
    first, upgraded = tmp_path / "first.json", tmp_path / "upgraded.json"
    first_hash = write_profile(first)
    upgraded_hash = write_profile(upgraded, 2)
    monkeypatch.setenv("COS_DEPLOYMENT_JSON", str(first))
    settings = Settings(data_dir=tmp_path / "data")
    db = connect(settings.db_path)
    migrate(db)
    held_models = settings.models
    try:
        with client_for(settings, db) as client:
            # The first call happens before a GET /models or opening Settings.
            completion = ModelRouter(BASE, held_models).complete(Tag.CLASSIFY, "synthetic ping")
            assert completion.route_to == "private-1"
            assert runtime[-1] == "private-1"
            assert row(client.get("/models", headers=AUTH))["overridden"] is False

            changed = client.put("/models/classify", json={"model": "personal-model"}, headers=AUTH)
            assert row(changed)["target"] == "personal-model"
            assert row(changed)["overridden"] is True
            assert settings.models is held_models
            switched = client.put("/models/profile", json={"profile": "balanced"}, headers=AUTH)
            assert row(switched)["target"] == "balanced-model"
            restored = client.put("/models/profile", json={"profile": "private"}, headers=AUTH)
            assert row(restored)["target"] == "personal-model"
            completion = ModelRouter(BASE, held_models).complete(Tag.CLASSIFY, "ping")
            assert completion.route_to == "personal-model"

        monkeypatch.setenv("COS_DEPLOYMENT_JSON", str(upgraded))
        restarted = Settings(data_dir=settings.data_dir)
        with client_for(restarted, db) as client:
            assert restarted.models.assignments[Tag.CLASSIFY].model == "personal-model"
            assert restarted.models.assignments[Tag.RANK].model == "rank-2"
            status = client.get("/models", headers=AUTH)
            assert status.json()["routing"]["selected"] == "private"
            reset = client.delete("/models/classify", headers=AUTH)
            assert row(reset)["target"] == "private-2"
            assert row(reset)["overridden"] is False
            completion = ModelRouter(BASE, restarted.models).complete(Tag.CLASSIFY, "ping")
            assert completion.route_to == "private-2"

        assert hashlib.sha256(first.read_bytes()).hexdigest() == first_hash
        assert hashlib.sha256(upgraded.read_bytes()).hexdigest() == upgraded_hash
    finally:
        first.chmod(stat.S_IWRITE | stat.S_IREAD)
        upgraded.chmod(stat.S_IWRITE | stat.S_IREAD)


@pytest.fixture
def installation(tmp_path, monkeypatch, runtime):
    path = tmp_path / "deployment.json"
    before = write_profile(path)
    monkeypatch.setenv("COS_DEPLOYMENT_JSON", str(path))
    settings = Settings(data_dir=tmp_path / "data")
    db = connect(settings.db_path)
    migrate(db)
    try:
        yield path, settings, db, before
    finally:
        path.chmod(stat.S_IWRITE | stat.S_IREAD)


def test_cli_uses_profile_on_first_completion(installation, monkeypatch, runtime):
    from chief_of_staff import cli

    path, settings, _, before = installation
    monkeypatch.setattr(cli, "get_settings", lambda: settings)
    monkeypatch.setattr(cli, "_router", lambda: ModelRouter(BASE, settings.models))
    result = CliRunner().invoke(cli.app, ["models", "ping", "--tag", "classify"])
    assert result.exit_code == 0, result.output
    assert runtime[-1] == "private-1"
    assert "private-1" in result.output
    assert hashlib.sha256(path.read_bytes()).hexdigest() == before


@pytest.fixture
def profile_client(installation):
    path, settings, db, _ = installation
    with client_for(settings, db) as client:
        yield path, settings, db, client


def test_browser_import_preserves_selected_and_inactive_choices_once(profile_client, installation):
    path, _, _, client = profile_client
    _, _, _, before = installation
    legacy = {
        "selected": "turbo",
        "overrides": {
            "turbo": {"classify": "personal-model"},
            "balanced": {"rank": "rank-2"},
        },
    }
    imported = client.post("/models/profile/import", json=legacy, headers=AUTH)
    assert imported.status_code == 200, imported.text
    assert imported.json()["routing"]["selected"] == "turbo"
    assert row(imported)["target"] == "personal-model"
    balanced = client.put("/models/profile", json={"profile": "balanced"}, headers=AUTH)
    assert row(balanced, "rank")["target"] == "rank-2"
    assert row(balanced, "rank")["overridden"] is True

    changed = client.put("/models/rank", json={"model": "personal-model"}, headers=AUTH)
    assert row(changed, "rank")["target"] == "personal-model"
    repeated = client.post("/models/profile/import", json=legacy, headers=AUTH)
    assert repeated.status_code == 200, repeated.text
    assert repeated.json()["routing"]["selected"] == "balanced"
    assert row(repeated, "rank")["target"] == "personal-model"
    assert hashlib.sha256(path.read_bytes()).hexdigest() == before


def test_unverified_gateway_blocks_dispatch_and_preparation(tmp_path, monkeypatch, runtime):
    path = tmp_path / "deployment.json"
    path.write_text(json.dumps({
        "schemaVersion": 1,
        "connections": [{
            "id": "models", "type": "gateway", "label": "Models", "authMethod": "bearer-key",
            "endpoint": "https://models.example.test/v1", "location": "onprem",
        }],
        "routingProfiles": {"balanced": {
            "chat": {"kind": "gateway", "connectionId": "models", "model": "assistant"},
        }},
    }), encoding="utf-8")
    monkeypatch.setenv("COS_DEPLOYMENT_JSON", str(path))
    settings = Settings(data_dir=tmp_path / "data")
    db = connect(settings.db_path)
    migrate(db)
    with client_for(settings, db) as client:
        with pytest.raises(AssignmentRejected, match="gateway account"):
            ModelRouter(BASE, settings.models).complete(Tag.CHAT, "private synthetic prompt")
        with pytest.raises(AssignmentRejected, match="gateway account"):
            build_chat_model(BASE, settings.models)
        rejected = client.post("/model-activities/prepare", json={"purpose": "chat"}, headers=AUTH)
        assert rejected.status_code == 422
        assert runtime == []
        shown = row(client.get("/models", headers=AUTH), "chat")
        assert shown["error"]
        assert shown["location"] == "onprem"


def test_status_keeps_the_applied_defaults_until_they_are_activated(profile_client):
    path, settings, _db, client = profile_client
    router = ModelRouter(BASE, settings.models)
    assert router.complete(Tag.CLASSIFY, "before update").route_to == "private-1"
    # Replacing the distributor's file is not an application operation.
    path.chmod(stat.S_IWRITE | stat.S_IREAD)
    write_profile(path, 2)
    visible = row(client.get("/models", headers=AUTH))["target"]
    dispatched = router.complete(Tag.CLASSIFY, "after update").route_to
    assert visible == dispatched == "private-1"


def test_status_and_warm_dispatch_reuse_the_applied_configuration(
    profile_client, monkeypatch,
):
    from chief_of_staff import config, deployment
    from chief_of_staff.storage.settings_repo import SettingsRepo

    _path, settings, _db, client = profile_client
    read = Mock(wraps=deployment.read_deployment)
    router = ModelRouter(BASE, settings.models)
    router.complete(Tag.CLASSIFY, "validate once")
    monkeypatch.setattr(deployment, "read_deployment", read)
    status = client.get("/models", headers=AUTH)
    assert status.status_code == 200, status.text
    read.assert_not_called()
    assert set(status.json()["routing"]) == {
        "selected", "default_profile", "browser_imported",
    }
    with monkeypatch.context() as warm:
        warm.setattr(config, "load_settings", lambda: pytest.fail("warm config reload"))
        warm.setattr(SettingsRepo, "routing_profiles", lambda self: pytest.fail("warm state read"))
        router.complete(Tag.CLASSIFY, "reuse validation")
    read.assert_not_called()


def test_catalogue_fallback_uses_the_same_active_snapshot_as_assignment_rows(
    profile_client, monkeypatch,
):
    from chief_of_staff.api.routes import models as model_routes
    from chief_of_staff.models.profile_routing import activate_profile

    _path, settings, db, client = profile_client
    settings.models.assignments[Tag.DICTATE] = settings.models.assignments[Tag.DICTATE].model_copy(
        update={"model": "retired-voice-cleanup"},
    )

    def switch_during_catalogue(_settings):
        activate_profile(settings, db, "balanced")
        return None

    monkeypatch.setattr(model_routes, "_live_catalogue", switch_during_catalogue)
    response = client.get("/models", headers=AUTH)
    assert row(response)["target"] == "private-1"
    assert response.json()["routing"]["selected"] == "private"
    available = {item["model"] for item in response.json()["available"]}
    assert "private-1" in available
    assert "balanced-model" not in available
    assert "retired-voice-cleanup" not in available
    assert settings.models.assignments[Tag.CLASSIFY].model == "balanced-model"
