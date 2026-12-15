# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Exercise deployment defaults through the API, CLI and real request builder."""

from __future__ import annotations

import hashlib
import json
import stat
from contextlib import contextmanager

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


def test_cli_restores_deployment_profile_before_the_first_completion(
    tmp_path, monkeypatch, runtime,
):
    from chief_of_staff import cli

    path = tmp_path / "deployment.json"
    before = write_profile(path)
    monkeypatch.setenv("COS_DEPLOYMENT_JSON", str(path))
    settings = Settings(data_dir=tmp_path / "data")
    migrate(connect(settings.db_path))
    monkeypatch.setattr(cli, "get_settings", lambda: settings)
    monkeypatch.setattr(cli, "_router", lambda: ModelRouter(BASE, settings.models))
    try:
        result = CliRunner().invoke(cli.app, ["models", "ping", "--tag", "classify"])
        assert result.exit_code == 0, result.output
        assert runtime[-1] == "private-1"
        assert "private-1" in result.output
        assert hashlib.sha256(path.read_bytes()).hexdigest() == before
    finally:
        path.chmod(stat.S_IWRITE | stat.S_IREAD)


def test_browser_import_preserves_selected_and_inactive_choices_once(
    tmp_path, monkeypatch, runtime,
):
    path = tmp_path / "deployment.json"
    before = write_profile(path)
    monkeypatch.setenv("COS_DEPLOYMENT_JSON", str(path))
    settings = Settings(data_dir=tmp_path / "data")
    db = connect(settings.db_path)
    migrate(db)
    try:
        with client_for(settings, db) as client:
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
    finally:
        path.chmod(stat.S_IWRITE | stat.S_IREAD)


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
