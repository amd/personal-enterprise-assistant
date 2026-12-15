# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""A slow verification must not block or overwrite a newer profile choice."""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from unittest.mock import Mock

import pytest

from chief_of_staff.config import Settings, Tag
from chief_of_staff.errors import AssignmentRejected
from chief_of_staff.models import assignments
from chief_of_staff.models.catalogue import CatalogueEntry
from chief_of_staff.models.profile_routing import (
    activate_profile,
    active_routing_snapshot,
    ensure_ready,
    routing_state,
)
from chief_of_staff.storage.db import connect
from chief_of_staff.storage.migrate import migrate


@pytest.fixture
def profile_settings(tmp_path, monkeypatch):
    path = tmp_path / "deployment.json"
    path.write_text(json.dumps({
        "schemaVersion": 1,
        "connections": [],
        "routingProfiles": {
            profile: {"classify": {"kind": "local", "model": f"{profile}-model"}}
            for profile in ("private", "balanced", "turbo")
        },
    }), encoding="utf-8")
    monkeypatch.setenv("COS_DEPLOYMENT_JSON", str(path))
    settings = Settings(data_dir=tmp_path / "data")
    db = connect(settings.db_path)
    migrate(db)
    assignments.hydrate_from_disk(settings)
    return settings, db


def local_catalogue(*names):
    return {
        name: CatalogueEntry(
            name=name, model=name, provider_name="", recipe="llamacpp",
            downloaded=True, wire_format=None,
        )
        for name in names
    }


def slow_catalogue(monkeypatch, first_failure=None, *, extra=()):
    entered, release = Event(), Event()
    entries = local_catalogue("private-model", "balanced-model", "personal-model", *extra)

    def choices(_url, *, api_key=None):
        if not entered.is_set():
            entered.set()
            assert release.wait(5), "test did not release catalogue verification"
            if first_failure is not None:
                raise first_failure
        return entries

    monkeypatch.setattr(assignments, "choices", Mock(side_effect=choices))
    return entered, release


@pytest.mark.parametrize(
    "first_failure",
    [
        pytest.param(None, id="success"),
        pytest.param(AssignmentRejected("synthetic refusal"), id="refusal"),
    ],
)
def test_slow_first_dispatch_leaves_profile_switch_responsive(
    profile_settings, monkeypatch, first_failure,
):
    settings, db = profile_settings
    entered, release = slow_catalogue(monkeypatch, first_failure)
    with ThreadPoolExecutor(max_workers=2) as pool:
        dispatch = pool.submit(
            ensure_ready, settings.models, Tag.CLASSIFY, "http://routing.invalid"
        )
        try:
            assert entered.wait(2)
            changed = pool.submit(activate_profile, settings, db, "private")
            changed.result(timeout=2)
            assert settings.models.assignments[Tag.CLASSIFY].model == "private-model"
        finally:
            release.set()
        chosen = dispatch.result(timeout=5)
    assert chosen.model == "private-model"
    assert settings.models.assignments[Tag.CLASSIFY].model == "private-model"
    assert routing_state(db).selected == "private"


def test_unrelated_validation_does_not_restart_an_in_flight_job(profile_settings, monkeypatch):
    settings, _db = profile_settings
    chat = settings.models.assignments[Tag.CHAT].model
    entered, release = slow_catalogue(monkeypatch, extra=[chat])
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(ensure_ready, settings.models, Tag.CLASSIFY, "http://routing.invalid")
        assert entered.wait(2)
        second = pool.submit(ensure_ready, settings.models, Tag.CHAT, "http://routing.invalid")
        assert second.result(timeout=2).model == settings.models.assignments[Tag.CHAT].model
        release.set()
        assert first.result(timeout=5).model == "balanced-model"

    assert assignments.choices.call_count == 2


def test_transient_failure_retries_on_next_request(profile_settings, monkeypatch):
    settings, _db = profile_settings
    choices = Mock(side_effect=[
        assignments.UpstreamError("lemonade", 503, "synthetic outage"),
        local_catalogue("balanced-model"),
    ])
    monkeypatch.setattr(assignments, "choices", choices)
    with pytest.raises(assignments.UpstreamError, match="synthetic outage"):
        ensure_ready(settings.models, Tag.CLASSIFY, "http://routing.invalid")

    active = active_routing_snapshot(settings.models)
    assert active is not None
    assert active.assignments[Tag.CLASSIFY].error is None
    recovered = ensure_ready(settings.models, Tag.CLASSIFY, "http://routing.invalid")
    assert recovered.model == "balanced-model"


def test_late_reassignment_cannot_overwrite_a_switched_profile(profile_settings, monkeypatch):
    settings, db = profile_settings
    entered, release = slow_catalogue(monkeypatch)
    with ThreadPoolExecutor(max_workers=2) as pool:
        reassigned = pool.submit(
            assignments.reassign, db, settings.models, "http://routing.invalid",
            Tag.CLASSIFY, "personal-model",
        )
        try:
            assert entered.wait(2)
            pool.submit(activate_profile, settings, db, "private").result(timeout=2)
        finally:
            release.set()
        with pytest.raises(AssignmentRejected, match="routing selection changed"):
            reassigned.result(timeout=5)
    assert settings.models.assignments[Tag.CLASSIFY].model == "private-model"
    state = routing_state(db)
    assert state.selected == "private"
    assert state.overrides == {}


def test_preparation_uses_the_verified_assignment_snapshot(profile_settings, monkeypatch):
    from chief_of_staff.api.routes import model_activities
    from chief_of_staff.api.schemas import ModelPrepareRequest
    from chief_of_staff.models import profile_routing

    settings, _db = profile_settings
    verified = settings.models.assignments[Tag.CHAT]

    def verify(models, tag, base_url, **kwargs):
        models.assignments[tag] = verified.model_copy(update={"model": "not-verified"})
        return verified

    prepared = []

    class Manager:
        def prepare(self, required):
            prepared.extend(row.model for row in required)
            return []

    monkeypatch.setattr(profile_routing, "ensure_ready", verify)
    monkeypatch.setattr(model_activities, "coordinator", lambda _url: Manager())
    model_activities.prepare(
        ModelPrepareRequest(purpose="chat"), settings, "http://routing.invalid",
    )
    assert prepared == [verified.model]
    assert settings.models.assignments[Tag.CHAT].model == "not-verified"
