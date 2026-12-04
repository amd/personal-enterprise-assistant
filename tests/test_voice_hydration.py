# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""A voice setting has to survive the process that changed it.

``tests/test_api_voice.py`` proves the row reaches the ``settings`` table and
that a second read through the same client sees the change. Neither of those
distinguishes a setting that persists from one that is merely cached, because
both reads are served by the same ``Settings`` object the ``PUT`` mutated.

The gap is the whole reason the table is involved. Without a hydration step
the next start reverts the hotkey while the database goes on holding the new
one -- and reverts it *silently*: the settings view renders whatever the
process has, the user sees the value they chose, and the only symptom is that
pressing the key does nothing. That is the third of the four failure modes
``models/assignments.py`` documents, and it is the one with no error message
anywhere.

So these tests build a *second* application over the *same* database, which is
what a restart is from the settings table's point of view.
"""

from __future__ import annotations

import sqlite3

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
def db_path(tmp_path):
    """One database, shared by every application this module builds.

    Named through ``Settings`` rather than spelled out. This module is the one
    place where the file name matters: hydration reads the stored setting back
    through a *fresh* ``Settings``, so a literal here that disagreed with
    ``db_path`` would leave the application reading an empty database and the
    test asserting against the default it was trying to override. Which is
    exactly what happened when the store was renamed to ``cos-v2.db``.
    """
    path = tmp_path / Settings.DB_NAME
    conn = connect(path)
    migrate(conn)
    conn.close()
    return path


def open_db(path) -> sqlite3.Connection:
    return connect(path)


def restart(db_path, data_dir) -> tuple[Settings, TestClient]:
    """A fresh ``Settings`` and a fresh app over the existing database.

    The settings object is new on purpose: hydration's job is to put the
    stored value onto an object that has never seen it, which is exactly the
    state a real restart begins in.
    """
    settings = Settings(data_dir=data_dir, api_port=8765)
    conn = open_db(db_path)
    app = create_app(settings, with_scheduler=False)
    app.dependency_overrides[db_dep] = lambda: conn
    app.dependency_overrides[settings_dep] = lambda: settings
    return settings, TestClient(app, base_url="http://127.0.0.1:8765")


class TestASettingOutlivesTheProcess:
    def test_a_stored_hotkey_is_applied_at_startup(self, db_path, tmp_path):
        """The claim the ``settings`` table exists to support."""
        _, first = restart(db_path, tmp_path)
        with first as client:
            client.put("/voice/config", headers=AUTH, json={"hotkey": "F9"})

        settings, second = restart(db_path, tmp_path)
        assert settings.voice.hotkey == "F9"
        with second as client:
            assert client.get("/voice/config", headers=AUTH).json()["hotkey"] == "F9"

    def test_a_field_nobody_changed_still_reads_as_the_default(
        self, db_path, tmp_path
    ):
        """Hydration must not be a wholesale replacement that drops a field
        the stored document happens not to carry."""
        _, first = restart(db_path, tmp_path)
        with first as client:
            client.put("/voice/config", headers=AUTH, json={"hotkey": "F9"})

        settings, _second = restart(db_path, tmp_path)
        assert settings.voice.asr_model == "Whisper-Base"
        assert settings.voice.language == "en"
        assert settings.voice.enabled is True

    def test_nothing_stored_leaves_the_build_defaults_alone(self, db_path, tmp_path):
        settings, _ = restart(db_path, tmp_path)
        assert settings.voice.hotkey == "Ctrl+Shift+Space"

    def test_an_unreadable_document_costs_the_override_not_the_start(
        self, db_path, tmp_path
    ):
        """Startup reads this, so a settings row that cannot be understood
        must not be the reason the service will not start. The user gets the
        build's default, which is the configuration they had before they ever
        set one."""
        from chief_of_staff.storage.settings_repo import VOICE_KEY, SettingsRepo

        conn = open_db(db_path)
        SettingsRepo(conn).set(VOICE_KEY, {"hotkey": ["not", "a", "string"]})
        conn.close()

        settings, _ = restart(db_path, tmp_path)
        assert settings.voice.hotkey == "Ctrl+Shift+Space"


class TestTheChangeReachesTheLiveObject:
    def test_the_settings_object_itself_is_mutated(self, db_path, tmp_path):
        """In place, not replaced. ``Scheduler`` and every live
        ``ModelRouter`` captured this exact object at startup, so handing new
        callers a fresh one -- or clearing ``get_settings``' cache -- would
        leave those two on the old value for the life of the process."""
        settings, client = restart(db_path, tmp_path)
        voice = settings.voice
        with client as test_client:
            test_client.put("/voice/config", headers=AUTH, json={"hotkey": "F9"})
        assert voice.hotkey == "F9"
        assert settings.voice is voice
