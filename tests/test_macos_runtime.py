# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""What differs on macOS: the Lemonade bundle, its lifetime, the login agent, files."""

from __future__ import annotations

import io
import json
import os
import plistlib
import subprocess
import sys
import tarfile
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from chief_of_staff import launch_agent, readiness, service
from chief_of_staff.config import VoiceSettings
from chief_of_staff.connectors import files_rules
from chief_of_staff.deployment import load_deployment
from chief_of_staff.errors import ConfigError
from chief_of_staff.models import lemonade
from chief_of_staff.models.lemonade import Bundle, embeddable_asset

macos_only = pytest.mark.skipif(sys.platform != "darwin", reason="macOS behaviour")


def archive(tmp_path: Path, members: dict[str, bytes]) -> Path:
    path = tmp_path / "bundle.tar.gz"
    with tarfile.open(path, "w:gz") as tf:
        for name, content in members.items():
            info = tarfile.TarInfo(name)
            info.size, info.mode = len(content), 0o755
            tf.addfile(info, io.BytesIO(content))
    return path


class TestBundle:
    def test_each_platform_gets_its_own_asset(self):
        assert embeddable_asset("1.2.3", "darwin") == (
            "lemonade-embeddable-1.2.3-macos-arm64.tar.gz"
        )
        assert embeddable_asset("1.2.3", "win32") == "lemonade-embeddable-1.2.3-windows-x64.zip"

    def test_a_tarball_is_flattened_and_stays_executable(self, tmp_path):
        root = tmp_path / "bundle"
        Bundle(root).extract(archive(tmp_path, {
            "lemonade-x/lemond": b"binary", "lemonade-x/resources/defaults.json": b"{}",
        }))
        assert (root / "resources" / "defaults.json").read_bytes() == b"{}"
        if sys.platform != "win32":
            assert os.access(root / "lemond", os.X_OK)

    def test_extracting_again_replaces_a_program_instead_of_rewriting_it(self, tmp_path):
        bundle = Bundle(tmp_path / "bundle")
        bundle.extract(archive(tmp_path, {"lemonade-x/lemond": b"old"}))
        with bundle.lemond.open("rb") as running:
            bundle.extract(archive(tmp_path, {"lemonade-x/lemond": b"new"}))
            assert running.read() == b"old"
        assert bundle.lemond.read_bytes() == b"new"

    def test_a_tarball_cannot_write_outside_the_bundle(self, tmp_path):
        bad = archive(tmp_path, {"lemonade-x/ok": b"", "lemonade-x/../../escaped": b"x"})
        with pytest.raises(tarfile.OutsideDestinationError):
            Bundle(tmp_path / "a" / "bundle").extract(bad)
        assert not (tmp_path / "escaped").exists()

    def test_two_top_level_entries_are_refused(self, tmp_path):
        with pytest.raises(ConfigError, match="2 top-level"):
            Bundle(tmp_path / "b").extract(archive(tmp_path, {"a/x": b"", "b/y": b""}))


@macos_only
class TestOrphans:
    """A crash of the service must not strand a model server holding gigabytes."""

    @staticmethod
    def _bundle(tmp_path) -> Bundle:
        # The stand-in below runs this path as its script, so that `ps` shows
        # exactly the command line of a real `lemond`.
        root = tmp_path / "bundle"
        root.write_text("sleep 60;\n")
        return Bundle(root)

    @staticmethod
    def _start(bundle, *, orphan: bool) -> subprocess.Popen[bytes]:
        launcher = (
            "import subprocess, sys; "
            "subprocess.Popen(sys.argv[1:], executable='/usr/bin/perl', "
            "start_new_session=True)"
        )
        command = [str(bundle.lemond), str(bundle.root), "--port", "1"]
        if orphan:  # its parent exits at once, so launchd adopts it
            return subprocess.Popen([sys.executable, "-c", launcher, *command])
        return subprocess.Popen(
            command, executable="/usr/bin/perl", start_new_session=True
        )

    @staticmethod
    def _wait_for(bundle, count: int) -> int:
        for _ in range(50):
            listing = subprocess.run(
                ["/bin/ps", "-axo", "command="], capture_output=True, text=True
            ).stdout.splitlines()
            found = sum(line.startswith(str(bundle.lemond)) for line in listing)
            if found == count:
                break
            time.sleep(0.1)
        return found

    def test_one_left_behind_is_stopped(self, tmp_path):
        bundle = self._bundle(tmp_path)
        assert self._start(bundle, orphan=True).wait() == 0
        assert self._wait_for(bundle, 1) == 1
        lemonade.stop_orphans(bundle)
        assert self._wait_for(bundle, 0) == 0

    def test_a_backend_that_outlived_lemond_is_stopped(self, tmp_path):
        root = tmp_path / "bundle"
        script = tmp_path / "script"
        script.write_text("sleep 60;\n")
        stand_in = SimpleNamespace(lemond=root / "bin/llamacpp/metal/llama-server", root=script)
        assert self._start(stand_in, orphan=True).wait() == 0
        assert self._wait_for(stand_in, 1) == 1
        lemonade.stop_orphans(Bundle(root))
        assert self._wait_for(stand_in, 0) == 0

    def test_stopping_reaches_backends_after_lemond_has_crashed(self, tmp_path):
        child = tmp_path / "backend"
        child.write_text("sleep 60;\n")
        supervisor = lemonade.LemonadeSupervisor(Bundle(tmp_path), api_key="synthetic")
        supervisor._proc = subprocess.Popen(
            ["/bin/sh", "-c", f"/usr/bin/perl {child} & exit 1"], start_new_session=True
        )
        assert supervisor._proc.wait() == 1
        stand_in = SimpleNamespace(lemond=f"/usr/bin/perl {child}")
        assert self._wait_for(stand_in, 1) == 1
        supervisor.stop()
        assert self._wait_for(stand_in, 0) == 0

    def test_one_another_service_still_owns_is_left_alone(self, tmp_path):
        bundle = self._bundle(tmp_path)
        owned = self._start(bundle, orphan=False)
        try:
            assert self._wait_for(bundle, 1) == 1
            lemonade.stop_orphans(bundle)
            assert owned.poll() is None
        finally:
            owned.kill()
            owned.wait()


class TestLoginAgent:
    @pytest.fixture
    def launchctl(self, monkeypatch, tmp_path):
        calls: list[tuple[str, ...]] = []
        reply = SimpleNamespace(returncode=0, stdout="", stderr="")
        stopping: list[int] = []  # `print` replies while the old service shuts down

        def run(*args):
            calls.append(args)
            if args[0] == "bootstrap" and stopping:
                return SimpleNamespace(returncode=5, stdout="", stderr="Input/output error")
            if args[0] == "print" and "state" not in reply.stdout:
                return SimpleNamespace(returncode=stopping.pop() if stopping else 113)
            return reply

        monkeypatch.setattr(launch_agent, "_launchctl", run)
        monkeypatch.setattr(launch_agent, "_domain", lambda: "gui/501")
        monkeypatch.setattr(launch_agent.Path, "home", lambda: tmp_path)
        monkeypatch.setattr(launch_agent.time, "sleep", lambda _: None)
        return SimpleNamespace(calls=calls, reply=reply, stopping=stopping)

    def test_install_replaces_and_runs_serve(self, launchctl):
        command = Path("/Applications/A B.app/Contents/Resources/backend/cos")
        assert launch_agent.install(command) == command
        assert [call[0] for call in launchctl.calls] == ["bootout", "print", "bootstrap"]
        written = plistlib.loads(launch_agent.plist_path().read_bytes())
        assert written["ProgramArguments"] == [str(command), "serve"]
        assert written["RunAtLoad"] is True

    def test_a_refused_install_leaves_nothing_registered(self, launchctl):
        launchctl.reply.returncode, launchctl.reply.stderr = 5, "Input/output error"
        with pytest.raises(ConfigError, match="Input/output error"):
            launch_agent.install(Path("/x/cos"))
        assert not launch_agent.plist_path().exists()

    def test_a_reinstall_waits_for_the_running_service_to_stop(self, launchctl):
        launchctl.stopping.extend([0, 0, 0])
        assert launch_agent.install(Path("/x/cos")) == Path("/x/cos")

    def test_a_failed_reinstall_keeps_the_previous_registration(self, launchctl):
        launch_agent.install(Path("/old/cos"))
        launchctl.reply.returncode = 5
        with pytest.raises(ConfigError):
            launch_agent.install(Path("/new/cos"))
        written = plistlib.loads(launch_agent.plist_path().read_bytes())
        assert written["ProgramArguments"][0] == "/old/cos"

    def test_state(self, launchctl):
        assert launch_agent.state() == (False, "", "", None)
        launch_agent.install(Path("/x/cos"))
        launchctl.reply.stdout = "gui/501/x = {\n\tstate = running\n\tlast exit code = 3\n}\n"
        assert launch_agent.state() == (True, "running", "/x/cos serve", 3)
        assert launch_agent.remove() is True
        assert launch_agent.remove() is False

    @macos_only
    def test_doctor_reads_launchd_not_task_scheduler_codes(self, monkeypatch):
        current = service.ServiceState(registered=True, status="not running", last_result=0)
        monkeypatch.setattr(service, "state", lambda: current)
        step = readiness._service()
        assert step.state is readiness.State.WARN
        assert "schtasks" not in step.remedy

    @macos_only
    def test_the_virtualenv_s_own_cos_is_registered(self):
        # `sys.executable` is a symlink; resolving it would leave the venv.
        assert service.windowless_executable() == Path(sys.executable).parent / "cos"


@pytest.mark.parametrize(("flags", "expected"), [(0x40000000, True), (0x20, False)])
def test_cloud_only_files_are_not_opened(monkeypatch, tmp_path, flags, expected):
    """Opening one downloads it, so indexing OneDrive would fetch all of it."""
    monkeypatch.setattr(files_rules.sys, "platform", "darwin")
    monkeypatch.setattr(
        files_rules.Path, "stat", lambda self, **kw: SimpleNamespace(st_flags=flags)
    )
    assert files_rules.is_dataless(tmp_path / "deck.pptx") is expected


@macos_only
def test_dictation_defaults_to_the_only_speech_backend_macos_has():
    assert VoiceSettings().whispercpp_backend == "metal"
    with pytest.raises(ValueError, match="metal"):
        VoiceSettings(whispercpp_backend="rocm")


@macos_only
def test_a_deployment_profile_is_read_from_the_data_directory(monkeypatch, tmp_path):
    for name in ("COS_DEPLOYMENT_JSON", "LOCALAPPDATA", "ProgramData"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    folder = tmp_path / ".local" / "share" / "ChiefOfStaff"
    folder.mkdir(parents=True)
    (folder / "deployment.json").write_text('{"schemaVersion":1,"connections":[]}')
    assert load_deployment().connections == []


def test_the_macos_window_differs_only_in_its_frame():
    # Tauri replaces the whole window list on macOS, so a size changed in one
    # file has to be changed in both.
    root = Path(__file__).parents[1] / "desktop" / "src-tauri"
    shared, macos = (
        json.loads((root / name).read_text(encoding="utf-8"))["app"]["windows"][0]
        for name in ("tauri.conf.json", "tauri.macos.conf.json")
    )
    frame = {"decorations": True, "titleBarStyle": "Overlay", "hiddenTitle": True}
    assert macos == {**shared, **frame}
