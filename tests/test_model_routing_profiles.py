# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The deployment file supplies profile defaults while SQLite holds user choices."""

from __future__ import annotations

import json

from chief_of_staff.api.routes import models as model_routes
from chief_of_staff.config import ModelSpec, Provider, Settings, Tag
from chief_of_staff.models.assignments import hydrate_from_disk
from chief_of_staff.models.catalogue import CatalogueEntry
from chief_of_staff.models.profile_routing import (
    activate_profile,
    ensure_ready,
    import_browser_preferences,
    record_pending_error,
    routing_state,
    store_profile_override,
)
from chief_of_staff.storage.db import connect
from chief_of_staff.storage.migrate import migrate
from chief_of_staff.storage.settings_repo import SettingsRepo


def deployment_file(tmp_path):
    path = tmp_path / "deployment.json"
    path.write_text(
        json.dumps(
            {
                "schemaVersion": 1,
                "connections": [],
                "defaultProfile": "balanced",
                "routingProfiles": {
                    "private": {"classify": {"kind": "local", "model": "private-model"}},
                    "balanced": {"classify": {"kind": "local", "model": "balanced-model"}},
                    "turbo": {"classify": {"kind": "local", "model": "turbo-model"}},
                },
            }
        ),
        encoding="utf-8",
    )
    return path


def deployment_with_rank_defaults(tmp_path):
    path = deployment_file(tmp_path)
    document = json.loads(path.read_text(encoding="utf-8"))
    for profile in ("private", "balanced", "turbo"):
        document["routingProfiles"][profile]["rank"] = {
            "kind": "local",
            "model": f"{profile}-rank",
        }
    path.write_text(json.dumps(document), encoding="utf-8")
    return path


def store_legacy_classify_override(db):
    SettingsRepo(db).set_assignment_override(
        Tag.CLASSIFY.value,
        ModelSpec(
            provider=Provider.LEMONADE,
            model="legacy-classify",
            max_tokens=1024,
        ).model_dump(mode="json"),
    )


def test_fresh_startup_uses_the_deployment_default_and_switches_in_place(tmp_path, monkeypatch):
    monkeypatch.setenv("COS_DEPLOYMENT_JSON", str(deployment_file(tmp_path)))
    settings = Settings(data_dir=tmp_path)
    db = connect(settings.db_path)
    migrate(db)

    hydrate_from_disk(settings)

    assert settings.models.assignments[Tag.CLASSIFY].model == "balanced-model"
    assert routing_state(db, "balanced").selected == "balanced"

    activate_profile(settings, db, "private")

    assert settings.models.assignments[Tag.CLASSIFY].model == "private-model"
    assert routing_state(db, "balanced").selected == "private"


def test_profile_defaults_start_before_a_database_exists(tmp_path, monkeypatch):
    monkeypatch.setenv("COS_DEPLOYMENT_JSON", str(deployment_file(tmp_path)))
    fresh = tmp_path / "fresh"
    settings = Settings(data_dir=fresh)

    hydrate_from_disk(settings)

    assert settings.models.assignments[Tag.CLASSIFY].model == "balanced-model"
    assert settings.db_path.is_file()


def test_headless_upgrade_keeps_flat_classify_on_provisional_balanced_profile(
    tmp_path, monkeypatch,
):
    monkeypatch.setenv("COS_DEPLOYMENT_JSON", str(deployment_with_rank_defaults(tmp_path)))
    settings = Settings(data_dir=tmp_path)
    db = connect(settings.db_path)
    migrate(db)
    store_legacy_classify_override(db)

    hydrate_from_disk(settings)

    assert settings.models.assignments[Tag.CLASSIFY].model == "legacy-classify"
    assert settings.models.assignments[Tag.RANK].model == "balanced-rank"

    activate_profile(settings, db, "private")
    assert settings.models.assignments[Tag.CLASSIFY].model == "private-model"
    assert settings.models.assignments[Tag.RANK].model == "private-rank"
    activate_profile(settings, db, "balanced")

    assert settings.models.assignments[Tag.CLASSIFY].model == "legacy-classify"
    assert settings.models.assignments[Tag.RANK].model == "balanced-rank"


def test_late_import_moves_an_automatic_seed_from_balanced_to_selected_profile(
    tmp_path, monkeypatch,
):
    monkeypatch.setenv("COS_DEPLOYMENT_JSON", str(deployment_with_rank_defaults(tmp_path)))
    settings = Settings(data_dir=tmp_path)
    db = connect(settings.db_path)
    migrate(db)
    store_legacy_classify_override(db)
    hydrate_from_disk(settings)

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


def test_late_import_after_manual_switch_keeps_automatic_seed_on_balanced(
    tmp_path, monkeypatch,
):
    monkeypatch.setenv("COS_DEPLOYMENT_JSON", str(deployment_with_rank_defaults(tmp_path)))
    settings = Settings(data_dir=tmp_path)
    db = connect(settings.db_path)
    migrate(db)
    store_legacy_classify_override(db)
    hydrate_from_disk(settings)
    activate_profile(settings, db, "private")

    import_browser_preferences(settings, db, "turbo", {})

    state = routing_state(db)
    assert state.selected == "private"
    assert state.overrides["balanced"][Tag.CLASSIFY.value]["model"] == "legacy-classify"
    assert Tag.CLASSIFY.value not in state.overrides.get("private", {})
    assert settings.models.assignments[Tag.CLASSIFY].model == "private-model"
    assert settings.models.assignments[Tag.RANK].model == "private-rank"


def test_a_late_browser_import_keeps_a_newer_server_selection(tmp_path, monkeypatch):
    monkeypatch.setenv("COS_DEPLOYMENT_JSON", str(deployment_file(tmp_path)))
    settings = Settings(data_dir=tmp_path)
    db = connect(settings.db_path)
    migrate(db)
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


def test_first_dispatch_retries_an_offline_browser_choice_after_recovery(tmp_path, monkeypatch):
    """A pending imported choice never silently dispatches the fallback model."""
    monkeypatch.setenv("COS_DEPLOYMENT_JSON", str(deployment_file(tmp_path)))
    settings = Settings(data_dir=tmp_path)
    db = connect(settings.db_path)
    migrate(db)
    hydrate_from_disk(settings)
    import_browser_preferences(settings, db, "balanced", {"balanced": {"classify": "saved-model"}})
    record_pending_error(db, "balanced", "classify", "offline while importing")

    calls = []

    def recover(conn, models, base_url, tag, name, *, api_key=None, profile=None):
        del base_url, api_key
        assert profile == "balanced"
        calls.append((tag, name))
        spec = models.assignments[tag].model_copy(update={"model": name})
        models.assignments[tag] = spec
        store_profile_override(conn, profile, tag.value, spec.model_dump(mode="json"))
        models._routing_runtime["errors"].pop(tag.value, None)
        return spec

    from chief_of_staff.models import assignments
    from chief_of_staff.models.catalogue import CatalogueEntry

    monkeypatch.setattr(assignments, "reassign", recover)
    monkeypatch.setattr(
        assignments,
        "choices",
        lambda _url, *, api_key=None: {
            "saved-model": CatalogueEntry(
                name="saved-model",
                model="saved-model",
                provider_name="",
                recipe="llamacpp",
                downloaded=True,
                wire_format=None,
            )
        },
    )

    ensure_ready(settings.models, Tag.CLASSIFY, "http://recovered.invalid")

    assert calls == [(Tag.CLASSIFY, "saved-model")]
    assert settings.models.assignments[Tag.CLASSIFY].model == "saved-model"
    assert "classify" not in routing_state(db, "balanced").pending.get("balanced", {})


def test_browser_import_retains_a_legacy_host_only_override(tmp_path, monkeypatch):
    monkeypatch.setenv("COS_DEPLOYMENT_JSON", str(deployment_file(tmp_path)))
    settings = Settings(data_dir=tmp_path)
    db = connect(settings.db_path)
    migrate(db)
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


def test_models_status_marks_a_missing_deployment_target_from_one_catalogue_read(
    tmp_path, monkeypatch,
):
    monkeypatch.setenv("COS_DEPLOYMENT_JSON", str(deployment_file(tmp_path)))
    settings = Settings(data_dir=tmp_path)
    db = connect(settings.db_path)
    migrate(db)
    hydrate_from_disk(settings)
    calls = []

    def catalogue(_settings):
        calls.append(True)
        return [
            CatalogueEntry(
                name="other-local-model",
                model="other-local-model",
                provider_name="",
                recipe="llamacpp",
                downloaded=True,
                wire_format=None,
            )
        ]

    monkeypatch.setattr(model_routes, "_live_catalogue", catalogue)

    result = model_routes.list_models(db, settings)
    classify = next(row for row in result["assignments"] if row["tag"] == "classify")

    assert calls == [True]
    assert "balanced-model" in classify["error"]
    assert {row["model"] for row in result["available"]} >= {
        "balanced-model", "other-local-model",
    }
