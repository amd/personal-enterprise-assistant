# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The model panel's data, and the one real failure it still has to show.

``GET /models`` answers two questions per tag: what is assigned, and what
served it last. There used to be a third -- what the running Lemonade
actually had "installed" -- because a tag's model lived in config and a
separate Lemonade policy that had to be installed before it took effect, and
the two could silently disagree (hard constraint #16). Direct dispatch
(``models/router.py``) removed the thing that could drift: a call names its
model directly, so "configured" and "what the next call will name" are now
the same fact, and this route no longer asks Lemonade what it has installed.

The Lemonade read that remains -- the catalogue, for ``available`` -- is
stubbed out rather than skipped. ``lemonade_base_url`` raises a 503 when the
sidecar is missing, and letting that become the route's status code would
take the whole panel down over a detail it is allowed not to know -- so
"unreachable" is a first-class case here, not an untested one.

``PUT /models/{tag}`` inverts that: a read that cannot ask the sidecar loses a
column, while a write that cannot confirm the model is assignable would store
a choice nothing has checked. The mechanics of the change live in
``test_model_reassignment.py``; here it is the status codes and what the
reply is computed from.
"""

from __future__ import annotations

from unittest.mock import Mock

import httpx
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from chief_of_staff.api.app import create_app
from chief_of_staff.api.deps import _lemonade_endpoint, db_dep, settings_dep
from chief_of_staff.config import ModelSpec, Provider, Settings, Tag
from chief_of_staff.errors import AssignmentRejected
from chief_of_staff.storage.db import connect
from chief_of_staff.storage.migrate import migrate
from chief_of_staff.storage.model_routes_repo import ModelRoutesRepo

TOKEN = "t" * 43
AUTH = {"Authorization": f"Bearer {TOKEN}"}


@pytest.fixture(autouse=True)
def stored_token(monkeypatch):
    monkeypatch.setattr("chief_of_staff.api.security.current_token", lambda: TOKEN)


@pytest.fixture(autouse=True)
def no_lemonade(monkeypatch):
    """Default to an unreachable sidecar, the way `lemonade_base_url` reports it.

    Every test that does not care about the catalogue gets this, so no test
    in this file ever reaches the network by default.
    """
    def unreachable(_settings):
        raise HTTPException(503, "No reachable Lemonade.")

    monkeypatch.setattr("chief_of_staff.api.deps._lemonade_endpoint", unreachable)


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


def by_tag(body) -> dict:
    return {row["tag"]: row for row in body["assignments"]}


class TestShape:
    def test_requires_a_token(self, client):
        assert client.get("/models").status_code == 401

    def test_every_tag_is_listed(self, client):
        """The panel claims to show the whole assignment table, so it must."""
        body = client.get("/models", headers=AUTH).json()
        assert set(by_tag(body)) == {tag.value for tag in Tag}
        assert {(row["placement"], row["target"]) for row in body["assignments"]} == {
            ("local", "Qwen3-8B-GGUF")
        }

    def test_placement_distinguishes_local_from_cloud(self, client, settings):
        settings.models.assignments[Tag.RANK] = ModelSpec(
            provider=Provider.CLOUD, model="gpt-6-sol"
        )
        rows = by_tag(client.get("/models", headers=AUTH).json())
        assert rows["extract"]["placement"] == "local"
        assert rows["rank"]["placement"] == "cloud"

    def test_the_target_is_namespaced_for_a_cloud_model(self, client, settings):
        settings.models.assignments[Tag.RANK] = ModelSpec(
            provider=Provider.CLOUD, model="gpt-6-sol"
        )
        rows = by_tag(client.get("/models", headers=AUTH).json())
        assert rows["rank"]["target"] == "amdoai.gpt-6-sol"
        assert rows["extract"]["target"] == "Qwen3-8B-GGUF"


class TestUnreachableLemonade:
    def test_the_panel_still_answers(self, client):
        """A model outage costs detail, not the page -- `lemonade_base_url`
        raising a 503 must not become this route's status code."""
        assert client.get("/models", headers=AUTH).status_code == 200

    def test_available_is_empty_rather_than_wrong(self, client):
        """Empty means "could not ask", and the UI falls back on it -- never
        on a stale or guessed list."""
        body = client.get("/models", headers=AUTH).json()
        # Config's own assignments are still merged in as a floor (see
        # `_available`), so this is not literally empty -- it is narrowed to
        # exactly what is already assigned, with nothing more offered.
        assert {row["model"] for row in body["available"]} == {
            row["target"] for row in body["assignments"]
        }


class TestAssigning:
    """``PUT /models/{tag}`` is the one write here, and it is the opposite
    shape to the reads: they degrade when Lemonade cannot be asked, and it
    refuses. Accepting a change nothing has confirmed assignable would store
    a choice that looks like a success and might not be one.

    ``models/assignments`` owns the mechanism and is tested in
    ``test_model_reassignment.py``; these are about the HTTP surface.
    """

    def test_an_unreachable_lemonade_refuses_rather_than_half_succeeds(self, client):
        response = client.put("/models/rank", json={"model": "x"}, headers=AUTH)
        assert response.status_code == 503

    def test_nothing_is_changed_when_it_refuses(self, client, settings):
        before = settings.models.assignments[Tag.RANK]
        client.put("/models/rank", json={"model": "x"}, headers=AUTH)
        assert settings.models.assignments[Tag.RANK] == before

    def test_an_unknown_task_type_is_named_as_such(self, client, monkeypatch):
        monkeypatch.setattr(
            "chief_of_staff.api.deps._lemonade_endpoint", lambda _: Mock(base_url="http://x"),
        )
        response = client.put("/models/not-a-tag", json={"model": "x"}, headers=AUTH)
        assert response.status_code == 422
        assert "not-a-tag" in response.json()["detail"]

    def test_a_rejected_model_is_a_422_with_the_reason(self, client, monkeypatch):
        """The picker can offer a model the server then refuses -- a stale
        list, or a provider that went away -- so the reason has to travel."""
        monkeypatch.setattr(
            "chief_of_staff.api.deps._lemonade_endpoint", lambda _: Mock(base_url="http://x"),
        )
        monkeypatch.setattr(
            "chief_of_staff.models.assignments.reassign",
            lambda *a, **k: (_ for _ in ()).throw(
                AssignmentRejected("no 'chat' label")
            ),
        )
        response = client.put("/models/rank", json={"model": "x"}, headers=AUTH)
        assert response.status_code == 422
        assert "chat" in response.json()["detail"]

    def test_a_server_that_could_not_confirm_the_model_is_a_502(self, client, monkeypatch):
        from chief_of_staff.errors import UpstreamError

        monkeypatch.setattr(
            "chief_of_staff.api.deps._lemonade_endpoint", lambda _: Mock(base_url="http://x"),
        )
        monkeypatch.setattr(
            "chief_of_staff.models.assignments.reassign",
            lambda *a, **k: (_ for _ in ()).throw(UpstreamError("lemonade", 0, "down")),
        )
        response = client.put("/models/rank", json={"model": "x"}, headers=AUTH)
        assert response.status_code == 502
        assert "nothing changed" in response.json()["detail"]

    def test_success_answers_with_the_table_computed_after_the_change(
        self, client, settings, monkeypatch
    ):
        """Not the request echoed back: the reply is read from `settings`
        after `reassign` applied the change, so it reports what is actually
        there rather than vouching for the request."""
        monkeypatch.setattr(
            "chief_of_staff.api.deps._lemonade_endpoint", lambda _: Mock(base_url="http://x"),
        )

        def applied(conn, models, base_url, tag, name, **kwargs):
            models.assignments[tag] = ModelSpec(
                provider=Provider.CLOUD, model="gpt-5-nano",
                provider_name="amdoai", budget_param="max_completion_tokens",
            )
            return models.assignments[tag]

        monkeypatch.setattr("chief_of_staff.models.assignments.reassign", applied)
        monkeypatch.setattr(
            "chief_of_staff.api.routes.models._live_catalogue", lambda _: None
        )

        body = client.put(
            "/models/rank", json={"model": "amdoai.gpt-5-nano"}, headers=AUTH
        ).json()
        row = by_tag(body)["rank"]
        assert row["target"] == "amdoai.gpt-5-nano"


def test_assignment_reads_again_after_a_verified_port_disconnects(
    client, settings, monkeypatch, respx_mock,
):
    settings.lemonade.preferred_port = 38451
    settings.lemonade.attach_ports = [38452]
    monkeypatch.setattr("chief_of_staff.api.deps._lemonade_endpoint", _lemonade_endpoint)
    old = "http://127.0.0.1:38451"
    new = "http://127.0.0.1:38452"
    probe = respx_mock.get(f"{old}/api/v1/health").mock(side_effect=[
        httpx.Response(404), httpx.ConnectError("offline"),
    ])
    liveness = respx_mock.get(f"{old}/live").respond(json={"version": "test"})
    failed = respx_mock.get(f"{old}/api/v1/models").mock(
        side_effect=httpx.ReadError("connection dropped"),
    )
    replacement = respx_mock.get(f"{new}/api/v1/health").respond(json={"version": "test"})
    model = {"id": "test-model", "labels": ["chat"], "downloaded": True}
    models = respx_mock.get(f"{new}/api/v1/models").respond(json={"data": [model]})
    system = respx_mock.get(f"{new}/api/v1/system-info").respond(json={"cloud": {"providers": []}})

    saved = client.put("/models/rank", json={"model": "test-model"}, headers=AUTH)

    assert saved.status_code == 200
    assert by_tag(saved.json())["rank"]["target"] == "test-model"
    assert failed.call_count == replacement.call_count == 1
    assert models.call_count == system.call_count == 1

    models.respond(status_code=401)
    refused = client.put("/models/rank", json={"model": "other-model"}, headers=AUTH)
    assert refused.status_code == 502
    assert settings.models.assignments[Tag.RANK].model == "test-model"
    assert probe.call_count == 2
    assert liveness.call_count == 1
    assert replacement.call_count == 1


def test_cold_catalogue_distinguishes_a_rejected_key_from_an_outage(
    client, settings, monkeypatch, respx_mock,
):
    settings.lemonade.preferred_port = 38471
    settings.lemonade.attach_ports = []
    monkeypatch.setattr("chief_of_staff.api.deps._lemonade_endpoint", _lemonade_endpoint)
    base = "http://127.0.0.1:38471"
    health = respx_mock.get(f"{base}/api/v1/health").respond(status_code=401)

    rejected = client.put("/models/rank", json={"model": "test-model"}, headers=AUTH)
    assert rejected.status_code == 502
    assert "requires a key" in rejected.json()["detail"]
    health.mock(side_effect=httpx.ConnectError("offline"))
    unavailable = client.put("/models/rank", json={"model": "test-model"}, headers=AUTH)
    assert unavailable.status_code == 503


class TestLastUsed:
    def test_a_tag_that_never_ran_has_no_last_used(self, client):
        rows = by_tag(client.get("/models", headers=AUTH).json())
        assert all(row["last_used"] is None for row in rows.values())

    def test_a_recorded_route_is_reported(self, client, db):
        ModelRoutesRepo(db).record("rank", "amdoai.gpt-6-sol", matched_rule="direct")
        used = by_tag(client.get("/models", headers=AUTH).json())["rank"]["last_used"]
        assert used["route_to"] == "amdoai.gpt-6-sol"
        assert used["routed_correctly"] is True

    def test_the_repo_still_reports_a_fall_through_if_one_is_ever_written(
        self, client, db
    ):
        """No live path writes this anymore -- direct dispatch cannot fall
        through -- but the repo and schema still carry the fields, and a
        plumbing test is cheaper than a migration to drop them. See
        `models/router.py` for why the live app can no longer produce this
        row."""
        ModelRoutesRepo(db).record(
            "rank", "Qwen3-8B-GGUF", matched_rule="default", default_used=True
        )
        used = by_tag(client.get("/models", headers=AUTH).json())["rank"]["last_used"]
        assert used["default_used"] is True
        assert used["routed_correctly"] is False

    def test_last_used_is_independent_of_the_configured_target(self, client, db):
        """They are separate facts; the panel shows both so they can disagree
        -- e.g. a tag reassigned after its last real call ran."""
        ModelRoutesRepo(db).record("rank", "something-else", matched_rule="direct")
        row = by_tag(client.get("/models", headers=AUTH).json())["rank"]
        assert row["target"] == "Qwen3-8B-GGUF"
        assert row["last_used"]["route_to"] == "something-else"
