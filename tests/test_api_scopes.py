# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Scopes over HTTP.

The storage layer already carries every guarantee this route needs -- upsert
on re-add, disable-preserves-weight-and-label -- so these tests are mostly
about the route being a thin, correct pass-through, plus the one thing this
layer adds on top: refusing a source/kind combination no connector reads.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from chief_of_staff.api.app import create_app
from chief_of_staff.api.deps import db_dep, settings_dep
from chief_of_staff.config import Settings
from chief_of_staff.storage.db import connect
from chief_of_staff.storage.migrate import migrate

TOKEN = "t" * 43
AUTH = {"Authorization": f"Bearer {TOKEN}"}


@pytest.fixture(autouse=True)
def stored_token(monkeypatch):
    monkeypatch.setattr("chief_of_staff.api.security.current_token", lambda: TOKEN)


@pytest.fixture
def settings(tmp_path):
    return Settings(data_dir=tmp_path, api_port=8765)


@pytest.fixture
def db(tmp_path):
    conn = connect(tmp_path / "cos.db")
    migrate(conn)
    return conn


@pytest.fixture
def client(settings, db):
    app = create_app(settings, with_scheduler=False)
    app.dependency_overrides[db_dep] = lambda: db
    app.dependency_overrides[settings_dep] = lambda: settings
    with TestClient(app, base_url="http://127.0.0.1:8765") as test_client:
        yield test_client


def add(client, source, kind, value, **kw):
    payload = {"source": source, "kind": kind, "value": value, **kw}
    return client.post("/scopes", headers=AUTH, json=payload)


class TestList:
    def test_empty_by_default(self, client):
        assert client.get("/scopes", headers=AUTH).json() == []

    def test_lists_what_was_added(self, client):
        add(client, "github", "repo", "ggml-org/llama.cpp", label="llama.cpp")
        rows = client.get("/scopes", headers=AUTH).json()
        assert rows == [
            {
                "source": "github", "kind": "repo", "value": "ggml-org/llama.cpp",
                "label": "llama.cpp", "enabled": True, "weight": 1.0,
            }
        ]

    def test_filters_by_source(self, client):
        add(client, "github", "repo", "ggml-org/llama.cpp")
        add(client, "hackernews", "topic", "AMD")
        rows = client.get("/scopes?source=hackernews", headers=AUTH).json()
        assert [r["value"] for r in rows] == ["AMD"]

    def test_requires_a_token(self, client):
        assert client.get("/scopes").status_code == 401


class TestUpsert:
    def test_add_a_github_repo(self, client):
        response = add(client, "github", "repo", "ggml-org/llama.cpp", label="llama.cpp")
        assert response.status_code == 200
        assert response.json()["value"] == "ggml-org/llama.cpp"

    def test_slashes_in_the_value_survive_the_round_trip(self, client):
        """The whole reason identification lives in the body, not the path."""
        add(client, "github", "repo", "acme-labs/widgets")
        rows = client.get("/scopes", headers=AUTH).json()
        assert rows[0]["value"] == "acme-labs/widgets"

    def test_re_adding_updates_in_place_rather_than_duplicating(self, client):
        add(client, "hackernews", "topic", "AMD", weight=1.0)
        add(client, "hackernews", "topic", "AMD", weight=2.0, label="renamed")
        rows = client.get("/scopes", headers=AUTH).json()
        assert len(rows) == 1
        assert rows[0]["weight"] == 2.0
        assert rows[0]["label"] == "renamed"

    def test_weight_defaults_to_one(self, client):
        add(client, "jira", "project", "ORCH")
        assert client.get("/scopes", headers=AUTH).json()[0]["weight"] == 1.0

    def test_an_empty_value_is_refused(self, client):
        assert add(client, "github", "repo", "  ").status_code == 422

    @pytest.mark.parametrize(
        "source,kind",
        [
            ("github", "topic"),  # github never reads topic
            ("hackernews", "repo"),  # hackernews never reads repo
            ("jira", "login"),  # jira never reads login
            ("teams", "repo"),  # teams reads no scopes at all
            ("files", "repo"),  # files reads folder, nothing else
            ("not-a-real-source", "repo"),
        ],
    )
    def test_a_kind_the_connector_never_reads_is_refused(self, client, source, kind):
        """Otherwise the UI could produce a setting that silently does nothing."""
        response = add(client, source, kind, "something")
        assert response.status_code == 422

    def test_a_watched_folder_is_a_scope(self, client):
        """What Settings writes when someone adds a folder to index.

        A scope rather than a setting because it is a list the user edits, and
        because turning one off has to keep its place -- the alternative is
        retyping a path to re-enable it. `FilesConnector.is_configured` reads
        exactly this, so a folder that does not land here is a folder that
        never gets crawled.
        """
        path = "C:\\Users\\someone\\OneDrive\\Projects"
        assert add(client, "files", "folder", path).status_code in (200, 201)
        rows = client.get("/scopes?source=files", headers=AUTH).json()
        assert [r["value"] for r in rows] == [path]

    def test_requires_a_token(self, client):
        response = client.post("/scopes", json={"source": "github", "kind": "repo", "value": "x/y"})
        assert response.status_code == 401


class TestRemove:
    def test_removes_an_existing_scope(self, client):
        add(client, "github", "repo", "ggml-org/llama.cpp")
        response = client.post(
            "/scopes/remove", headers=AUTH,
            json={"source": "github", "kind": "repo", "value": "ggml-org/llama.cpp"},
        )
        assert response.status_code == 200
        assert client.get("/scopes", headers=AUTH).json() == []

    def test_removing_something_never_added_is_404(self, client):
        response = client.post(
            "/scopes/remove", headers=AUTH,
            json={"source": "github", "kind": "repo", "value": "nope/nope"},
        )
        assert response.status_code == 404

    def test_requires_a_token(self, client):
        response = client.post(
            "/scopes/remove", json={"source": "github", "kind": "repo", "value": "x/y"}
        )
        assert response.status_code == 401


class TestToggle:
    def test_shared_file_opt_in_controls_sync_selection(self, client, db, monkeypatch):
        from unittest.mock import Mock

        from chief_of_staff.connectors import registry
        from chief_of_staff.connectors.shared import SharedConnector

        graph = Mock()
        graph.auth.is_authenticated.return_value = True
        connector = SharedConnector(client=graph)
        monkeypatch.setattr("chief_of_staff.storage.db.get_connection", lambda _: db)
        monkeypatch.setattr(registry, "_REGISTRY", {"shared": lambda: connector})
        add(client, "files", "folder", "C:/Documents")
        assert registry.build_configured() == []
        graph.auth.is_authenticated.assert_not_called()

        scope = {"source": "shared", "kind": "collection", "value": "sharedWithMe"}
        assert client.post("/scopes", headers=AUTH, json=scope).is_success
        assert registry.build_configured() == [connector]
        assert client.post(
            "/scopes/toggle", headers=AUTH, json={**scope, "enabled": False}
        ).is_success
        assert registry.build_configured() == []

    def test_disabling_preserves_weight_and_label(self, client):
        add(client, "hackernews", "topic", "AMD", weight=2.0, label="the important one")
        client.post(
            "/scopes/toggle", headers=AUTH,
            json={"source": "hackernews", "kind": "topic", "value": "AMD", "enabled": False},
        )
        rows = client.get("/scopes", headers=AUTH).json()
        assert rows[0]["enabled"] is False
        assert rows[0]["weight"] == 2.0
        assert rows[0]["label"] == "the important one"

    def test_re_enabling_restores_visibility_in_the_enabled_only_view(self, client):
        add(client, "github", "repo", "ggml-org/llama.cpp")
        base = {"source": "github", "kind": "repo", "value": "ggml-org/llama.cpp"}
        client.post("/scopes/toggle", headers=AUTH, json={**base, "enabled": False})
        client.post("/scopes/toggle", headers=AUTH, json={**base, "enabled": True})
        assert client.get("/scopes", headers=AUTH).json()[0]["enabled"] is True

    def test_toggling_something_never_added_is_404(self, client):
        response = client.post(
            "/scopes/toggle", headers=AUTH,
            json={"source": "github", "kind": "repo", "value": "nope/nope", "enabled": False},
        )
        assert response.status_code == 404

    def test_requires_a_token(self, client):
        response = client.post(
            "/scopes/toggle",
            json={"source": "github", "kind": "repo", "value": "x/y", "enabled": False},
        )
        assert response.status_code == 401
