# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The deployment file supplies profile defaults while SQLite holds user choices."""

from __future__ import annotations

import json
from unittest.mock import Mock

import pytest

from chief_of_staff.api.routes import models as model_routes
from chief_of_staff.config import ModelSpec, Provider, Settings, Tag
from chief_of_staff.models import assignments
from chief_of_staff.models.assignments import hydrate_from_disk, reset
from chief_of_staff.models.catalogue import CatalogueEntry
from chief_of_staff.models.profile_routing import (
    activate_profile,
    ensure_ready,
    import_browser_preferences,
    record_pending_error,
    routing_state,
)
from chief_of_staff.storage.db import connect
from chief_of_staff.storage.migrate import migrate
from chief_of_staff.storage.settings_repo import SettingsRepo


@pytest.fixture
def deployment(tmp_path, monkeypatch):
    path = tmp_path / "deployment.json"
    profiles = {
        name: {
            "classify": {"kind": "local", "model": f"{name}-model"},
            "rank": {"kind": "local", "model": f"{name}-rank"},
        }
        for name in ("private", "balanced", "turbo")
    }
    path.write_text(json.dumps({
        "schemaVersion": 1, "connections": [], "defaultProfile": "balanced",
        "routingProfiles": profiles,
    }), encoding="utf-8")
    monkeypatch.setenv("COS_DEPLOYMENT_JSON", str(path))


@pytest.fixture
def installation(tmp_path, deployment):
    settings = Settings(data_dir=tmp_path)
    db = connect(settings.db_path)
    migrate(db)
    return settings, db


@pytest.fixture
def upgraded(installation):
    settings, db = installation
    spec = ModelSpec(provider=Provider.LEMONADE, model="legacy-classify", max_tokens=1024)
    SettingsRepo(db).set_assignment_override("classify", spec.model_dump(mode="json"))
    hydrate_from_disk(settings)
    return settings, db


def local_entry(name):
    return CatalogueEntry(
        name=name, model=name, provider_name="", recipe="llamacpp",
        downloaded=True, wire_format=None,
    )


def test_fresh_startup_uses_the_deployment_default_and_switches_in_place(installation):
    settings, db = installation

    hydrate_from_disk(settings)

    assert settings.models.assignments[Tag.CLASSIFY].model == "balanced-model"
    assert routing_state(db, "balanced").selected == "balanced"

    activate_profile(settings, db, "private")

    assert settings.models.assignments[Tag.CLASSIFY].model == "private-model"
    assert routing_state(db, "balanced").selected == "private"


def test_profile_defaults_start_before_a_database_exists(tmp_path, deployment):
    fresh = tmp_path / "fresh"
    settings = Settings(data_dir=fresh)

    hydrate_from_disk(settings)

    assert settings.models.assignments[Tag.CLASSIFY].model == "balanced-model"
    assert settings.db_path.is_file()


def test_headless_upgrade_keeps_flat_classify_on_provisional_balanced_profile(upgraded):
    settings, db = upgraded

    assert settings.models.assignments[Tag.CLASSIFY].model == "legacy-classify"
    assert settings.models.assignments[Tag.RANK].model == "balanced-rank"

    activate_profile(settings, db, "private")
    assert settings.models.assignments[Tag.CLASSIFY].model == "private-model"
    assert settings.models.assignments[Tag.RANK].model == "private-rank"
    activate_profile(settings, db, "balanced")

    assert settings.models.assignments[Tag.CLASSIFY].model == "legacy-classify"
    assert settings.models.assignments[Tag.RANK].model == "balanced-rank"


def test_late_import_moves_an_automatic_seed_from_balanced_to_selected_profile(upgraded):
    settings, db = upgraded

    import_browser_preferences(settings, db, "turbo", {})

    state = routing_state(db)
    assert state.selected == "turbo"
    assert state.overrides["turbo"][Tag.CLASSIFY.value]["model"] == "legacy-classify"
    assert Tag.CLASSIFY.value not in state.overrides.get("balanced", {})
    assert settings.models.assignments[Tag.CLASSIFY].model == "legacy-classify"
    assert settings.models.assignments[Tag.RANK].model == "turbo-rank"

    activate_profile(settings, db, "balanced")

    assert settings.models.assignments[Tag.CLASSIFY].model == "balanced-model"
    assert settings.models.assignments[Tag.RANK].model == "balanced-rank"


def test_late_import_after_manual_switch_keeps_automatic_seed_on_balanced(upgraded):
    settings, db = upgraded
    activate_profile(settings, db, "private")

    import_browser_preferences(settings, db, "turbo", {})

    state = routing_state(db)
    assert state.selected == "private"
    assert state.overrides["balanced"][Tag.CLASSIFY.value]["model"] == "legacy-classify"
    assert Tag.CLASSIFY.value not in state.overrides.get("private", {})
    assert settings.models.assignments[Tag.CLASSIFY].model == "private-model"
    assert settings.models.assignments[Tag.RANK].model == "private-rank"


def test_reset_before_delayed_import_suppresses_only_the_reset_legacy_job(upgraded):
    """A reset cannot be undone by the browser's stale flat preference."""
    settings, db = upgraded

    reset(settings.models, db, Tag.CLASSIFY)
    import_browser_preferences(
        settings,
        db,
        "turbo",
        {
            "balanced": {"classify": "legacy-classify", "rank": "browser-rank"},
            "turbo": {"rank": "turbo-rank"},
        },
    )

    state = routing_state(db)
    assert state.selected == "balanced"
    assert Tag.CLASSIFY.value not in state.overrides.get("balanced", {})
    assert Tag.CLASSIFY.value not in state.pending.get("balanced", {})
    assert settings.models.assignments[Tag.CLASSIFY].model == "balanced-model"
    assert state.pending["balanced"][Tag.RANK.value] == "browser-rank"
    assert state.pending["turbo"][Tag.RANK.value] == "turbo-rank"


def test_a_late_browser_import_keeps_a_newer_server_selection(installation):
    settings, db = installation
    hydrate_from_disk(settings)
    activate_profile(settings, db, "private")

    import_browser_preferences(
        settings,
        db,
        "turbo",
        {"private": {"rank": "old-private"}, "turbo": {"rank": "old-turbo"}},
    )

    state = routing_state(db, "balanced")
    assert state.selected == "private"
    assert state.browser_imported is True
    assert state.pending["turbo"]["rank"] == "old-turbo"


def test_first_dispatch_retries_an_offline_browser_choice_after_recovery(installation, monkeypatch):
    """A pending imported choice never silently dispatches the fallback model."""
    settings, db = installation
    hydrate_from_disk(settings)
    import_browser_preferences(settings, db, "balanced", {"balanced": {"classify": "saved-model"}})
    record_pending_error(db, "balanced", "classify", "offline while importing")

    entry = local_entry("saved-model")
    monkeypatch.setattr(assignments, "choices", Mock(return_value={entry.name: entry}))
    reassign = Mock(wraps=assignments.reassign)
    monkeypatch.setattr(assignments, "reassign", reassign)
    ensure_ready(settings.models, Tag.CLASSIFY, "http://recovered.invalid")

    reassign.assert_called_once()
    assert reassign.call_args.args[3:5] == (Tag.CLASSIFY, "saved-model")
    assert reassign.call_args.kwargs["profile"] == "balanced"
    assert settings.models.assignments[Tag.CLASSIFY].model == "saved-model"
    assert "classify" not in routing_state(db, "balanced").pending.get("balanced", {})


def test_browser_import_retains_a_legacy_host_only_override(installation):
    settings, db = installation
    SettingsRepo(db).set_assignment_override(
        "classify",
        ModelSpec(
            provider=Provider.CLOUD,
            model="retired-model",
            max_tokens=1024,
            host="https://legacy-gateway.invalid",
        ).model_dump(mode="json"),
    )

    hydrate_from_disk(settings)
    import_browser_preferences(settings, db, "balanced", {})

    stored = routing_state(db, "balanced").overrides["balanced"]["classify"]
    assert stored["host"] == "https://legacy-gateway.invalid"
    assert stored["provider"] == Provider.LEMONADE.value


def test_missing_model_reported_with_one_catalogue_read(installation, monkeypatch):
    settings, db = installation
    hydrate_from_disk(settings)
    catalogue = Mock(return_value=[local_entry("other-local-model")])
    monkeypatch.setattr(model_routes, "_live_catalogue", catalogue)
    result = model_routes.list_models(db, settings)
    classify = next(row for row in result["assignments"] if row["tag"] == "classify")

    catalogue.assert_called_once()
    assert "balanced-model" in classify["error"]
    assert {row["model"] for row in result["available"]} >= {
        "balanced-model", "other-local-model",
    }
