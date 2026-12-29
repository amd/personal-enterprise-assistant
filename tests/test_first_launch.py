# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The setup a packaged Mac app does for itself, without a real app or launchd."""

from __future__ import annotations

import io
import plistlib
import sqlite3
import subprocess
import sys
import tarfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from chief_of_staff import first_launch, launch_agent, platforms, sidecar
from chief_of_staff.config import LemonadeSettings
from chief_of_staff.models import activities
from chief_of_staff.models.lemonade import EXE_SUFFIX, Bundle, LemonadeStatus, Mode


def ship(folder: Path, **files: bytes) -> None:
    """Put a Lemonade archive where the packaged app carries it."""
    contents = {f"lemond{EXE_SUFFIX}": b"v1", "resources/defaults.json": b"{}", **files}
    archive = folder / "lemonade" / "lemonade-embeddable.tar.gz"
    archive.parent.mkdir(parents=True, exist_ok=True)
    with tarfile.open(archive, "w:gz") as tf:
        for name, content in contents.items():
            info = tarfile.TarInfo(f"lemonade-x/{name}")
            info.size = len(content)
            tf.addfile(info, io.BytesIO(content))


@pytest.fixture
def app(tmp_path, monkeypatch):
    """A packaged app in ~/Applications, with its own home and data folder."""
    home = tmp_path / "home"
    backend = home / "Applications/PEA.app/Contents/Resources/backend"
    backend.mkdir(parents=True)
    monkeypatch.setattr(platforms, "MACOS", True)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(backend / "cos"))
    monkeypatch.setattr(Path, "home", lambda: home)
    monkeypatch.delenv("COS_DATA_DIR", raising=False)
    data = tmp_path / "data"
    data.mkdir()
    settings = SimpleNamespace(
        data_dir=data, db_path=data / "cos-v2.db",
        lemonade=SimpleNamespace(bundle_dir=None, max_loaded_models=3),
    )
    return SimpleNamespace(backend=backend, settings=settings, home=home)


class TestLemonade:
    def test_it_is_staged_once(self, app, tmp_path):
        ship(app.backend)
        bundle = Bundle(tmp_path / "bundle")
        first_launch.stage_lemonade(bundle, app.settings)
        assert bundle.is_staged()
        bundle.lemond.write_bytes(b"untouched")
        first_launch.stage_lemonade(bundle, app.settings)
        assert bundle.lemond.read_bytes() == b"untouched"

    def test_an_update_replaces_the_program_and_keeps_downloads(self, app, tmp_path):
        ship(app.backend, **{"resources/old.json": b"{}"})
        bundle = Bundle(tmp_path / "bundle")
        first_launch.stage_lemonade(bundle, app.settings)
        backend = bundle.root / "bin" / "llama-server"
        backend.parent.mkdir()
        backend.write_bytes(b"downloaded")
        before = bundle.lemond.stat().st_ino
        ship(app.backend, **{f"lemond{EXE_SUFFIX}": b"v2"})
        first_launch.stage_lemonade(bundle, app.settings)
        assert bundle.lemond.read_bytes() == b"v2"
        # A new file, because macOS kills a signed program rewritten in place.
        assert bundle.lemond.stat().st_ino != before
        assert not (bundle.resources / "old.json").exists()
        assert backend.read_bytes() == b"downloaded"
        assert not list(bundle.root.glob("_staging-*"))

    def test_a_folder_chosen_in_the_settings_is_never_replaced(self, app, tmp_path):
        ship(app.backend)
        bundle = Bundle(tmp_path / "patched")
        app.settings.lemonade.bundle_dir = bundle.root
        first_launch.stage_lemonade(bundle, app.settings)
        assert not bundle.root.exists()

    def test_a_failed_step_still_leaves_models_available(self, app, tmp_path, monkeypatch):
        """No disk space to unpack, and a configuration command that hangs."""
        def fail(*_, **__):
            raise OSError("No space left on device")

        def hang(*_, **__):
            raise subprocess.TimeoutExpired("lemonade", 60)

        registered = []
        monkeypatch.setattr(first_launch, "stage_lemonade", fail)
        monkeypatch.setattr(first_launch.subprocess, "run", hang)
        monkeypatch.setattr(sidecar.endpoint_resolver, "remember", lambda *a: None)
        monkeypatch.setattr(sidecar, "_reassert_cloud_provider", lambda *a: registered.append(a))
        status = LemonadeStatus(Mode.SPAWNED, "http://127.0.0.1:1", port=1)
        supervisor = SimpleNamespace(
            bundle=Bundle(tmp_path), api_key="synthetic", start=lambda: status
        )
        sidecar.start_in_background(supervisor, app.settings).join(5)
        assert len(registered) == 1

    def test_other_installs_are_left_to_their_own_setup(self, app, monkeypatch):
        assert first_launch.packaged()
        monkeypatch.delattr(sys, "frozen")
        assert not first_launch.packaged()

    def test_it_runs_beside_a_standalone_lemonade(self, app, monkeypatch):
        assert LemonadeSettings().attach_ports == []
        assert LemonadeSettings(attach_ports=[13305]).attach_ports == [13305]
        monkeypatch.delattr(sys, "frozen")
        assert LemonadeSettings().attach_ports == [13305]

    def test_the_key_stays_out_of_the_process_list(self, app, tmp_path, monkeypatch):
        calls = []
        monkeypatch.setattr(first_launch.subprocess, "run", lambda argv, **kw: (
            calls.append((argv, kw["env"])) or SimpleNamespace(returncode=0)
        ))
        first_launch.configure_lemonade(Bundle(tmp_path), 13306, "synthetic-key", app.settings)
        ((argv, env),) = calls
        assert argv[1:] == ["--port", "13306", "config", "set", "max_loaded_models=3"]
        assert env["LEMONADE_API_KEY"] == "synthetic-key"

    @pytest.mark.parametrize("macos", [True, False])
    def test_embeddings_get_the_larger_batch_without_a_setup_command(self, macos, monkeypatch):
        monkeypatch.setattr(activities, "MACOS", macos)
        options = activities.embedding_requirement("embedder").load_options
        assert options == (
            {"llamacpp_args": "-b 8192 -ub 8192", "save_options": True} if macos else {}
        )

    def test_lemonade_adding_its_own_arguments_still_counts_as_loaded(self, monkeypatch):
        monkeypatch.setattr(activities, "MACOS", True)
        required = activities.embedding_requirement("embedder")

        def loaded(arguments: str) -> bool:
            # As Lemonade 2026.43.3 reports a model loaded with these options.
            return activities.ModelActivities._loaded(required, {"all_models_loaded": [{
                "model_name": "embedder", "loaded": True, "backend_alive": True,
                "backend_health": "ready",
                "recipe_options": {"ctx_size": 8192, "llamacpp_args": arguments},
            }]})

        assert loaded("-b 8192 -ub 8192 --parallel 1")
        assert not loaded("--parallel 1")


class TestDatabase:
    def test_existing_data_is_saved_before_a_migration(self, app):
        with sqlite3.connect(app.settings.db_path) as conn:
            conn.execute("CREATE TABLE kept (value TEXT)")
            conn.execute("INSERT INTO kept VALUES ('yes')")
        first_launch.back_up_database(app.settings)
        (saved,) = (app.settings.data_dir / "backup").glob("*.db")
        with sqlite3.connect(saved) as conn:
            assert conn.execute("SELECT value FROM kept").fetchone() == ("yes",)

    def test_a_first_launch_has_nothing_to_save(self, app):
        first_launch.back_up_database(app.settings)
        assert not app.settings.db_path.exists()


class TestLoginAgent:
    def registered(self) -> str:
        return plistlib.loads(launch_agent.plist_path().read_bytes())["ProgramArguments"][0]

    def test_it_is_registered_from_applications(self, app):
        first_launch.register_login_agent(app.settings)
        assert self.registered() == str(app.backend / "cos")

    def test_removing_it_is_respected(self, app):
        first_launch.register_login_agent(app.settings)
        launch_agent.plist_path().unlink()
        first_launch.register_login_agent(app.settings)
        assert not launch_agent.plist_path().exists()

    def test_it_follows_an_app_that_moved(self, app):
        launch_agent.register_for_next_login(Path("/Applications/Old.app/cos"))
        first_launch.register_login_agent(app.settings)
        assert self.registered() == str(app.backend / "cos")

    def test_a_temporary_location_is_not_registered(self, app, monkeypatch):
        monkeypatch.setattr(sys, "executable", "/Volumes/PEA/PEA.app/cos")
        first_launch.register_login_agent(app.settings)
        assert not launch_agent.plist_path().exists()

    def test_a_separate_data_folder_is_not_registered(self, app, monkeypatch):
        monkeypatch.setenv("COS_DATA_DIR", str(app.settings.data_dir))
        first_launch.register_login_agent(app.settings)
        assert not launch_agent.plist_path().exists()
