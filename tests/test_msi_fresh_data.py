# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Exercise data reset against a disposable profile and the packaged MSI condition."""

import ctypes
import os
import subprocess
import sys
from pathlib import Path

import pytest

from chief_of_staff.config import load_settings

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.skipif(os.name != "nt", reason="Windows installer lifecycle")
def test_manual_setup_folder_cleanup(tmp_path, monkeypatch):
    profile = tmp_path / "ChiefOfStaff"
    vault = profile / "vault"
    vault.mkdir(parents=True)
    (vault / "key.dpapi").write_bytes(b"test key")
    data = profile / "cos-v2.db"
    data.write_bytes(b"fixture database")
    for name in ("Chief of Staff", "Chief of Staff - PREVIEW"):
        folder = tmp_path / name
        folder.mkdir()
        (folder / "uninstall.exe").write_bytes(b"fixture")

    def stage(name):
        subprocess.run(
            [
                "powershell.exe",
                "-NoProfile",
                "-NonInteractive",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                str(ROOT / "packaging/msi-lifecycle.ps1"),
                "-Stage",
                name,
                "-InstallDir",
                str(tmp_path / "Chief of Staff"),
                "-Transaction",
                "22222222-2222-2222-2222-222222222222",
            ],
            env={**os.environ, "LOCALAPPDATA": str(tmp_path), "COS_DATA_DIR": str(profile)},
            check=True,
            timeout=30,
        )

    stage("clean-programs")
    stage("clean-programs")  # already absent
    assert list(tmp_path.iterdir()) == [profile]
    root = tmp_path / "Chief of Staff"
    root.mkdir()
    (root / "obsolete.dll").write_bytes(b"old")
    with subprocess.Popen(
        [sys.executable, "-c", "input()"], cwd=root, stdin=subprocess.PIPE
    ) as holder:
        try:
            stage("clean-programs")
            assert list(root.iterdir()) == []
        finally:
            holder.communicate(input=b"\n", timeout=15)
    assert data.read_bytes() == b"fixture database"
    # Mirror InstallFiles -> CosClearData -> CosConfigure on a wrapped MSI.
    deployment = profile / "deployment.env"
    deployment.write_text("COS_TIMEZONE=Pacific/Guam\n", encoding="utf-8")
    stage("clear-data")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.delenv("COS_DEPLOYMENT_FILE", raising=False)
    monkeypatch.delenv("COS_TIMEZONE", raising=False)
    assert load_settings().timezone == "Pacific/Guam"
    assert set(profile.iterdir()) == {vault, deployment}
    assert (vault / "key.dpapi").read_bytes() == b"test key"
    # Shell may create its own Microsoft profile directory during recycling.
    assert not list(tmp_path.glob("Previous ChiefOfStaff data *"))
    result = subprocess.run(
        [
            "powershell.exe",
            "-NoProfile",
            "-Command",
            "$bin = (New-Object -ComObject Shell.Application).Namespace(10); "
            "$bin.Items() | Where-Object { $_.Name -like 'Previous ChiefOfStaff data *' "
            "-and $_.ExtendedProperty('System.Recycle.DeletedFrom') -eq $env:COS_TEST_PROFILE } "
            "| ForEach-Object { $_.GetFolder.Items() | Select-Object -ExpandProperty Name }",
        ],
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
        env={**os.environ, "COS_TEST_PROFILE": str(tmp_path)},
    )
    assert result.stdout.splitlines() == ["cos-v2.db"]


def test_release_reset_condition():
    package = os.environ.get("COS_MSI_TEST_PACKAGE")
    if not package:
        pytest.skip("Requires built MSI")
    client = pytest.importorskip("win32com.client")
    installer = client.Dispatch("WindowsInstaller.Installer")
    db = installer.OpenDatabase(package, 0)
    view = db.OpenView(
        "SELECT `Condition` FROM `InstallExecuteSequence` WHERE `Action`='CosClearData'"
    )
    view.Execute(None)
    pythoncom = pytest.importorskip("pythoncom")
    record = view.Fetch()._oleobj_
    condition = record.Invoke(
        record.GetIDsOfNames("StringData"), 0, pythoncom.DISPATCH_PROPERTYGET, True, 1
    )
    api = ctypes.WinDLL("msi")
    handle = ctypes.c_uint()
    assert api.MsiOpenPackageExW(package, 1, ctypes.byref(handle)) == 0
    try:

        def set_prop(key, value):
            assert api.MsiSetPropertyW(handle, key, value) == 0

        set_prop("Installed", "")
        set_prop("UILevel", "5")
        assert api.MsiEvaluateConditionW(handle, condition) == 0
        set_prop("COS_CLEAR_DATA", "1")
        assert api.MsiEvaluateConditionW(handle, condition) == 1
        set_prop("WIX_UPGRADE_DETECTED", "{previous}")
        assert api.MsiEvaluateConditionW(handle, condition) == 1
        for name in (
            "UPGRADINGPRODUCTCODE",
            "Installed",
            "REMOVE",
            "REINSTALL",
            "AUTOLAUNCHAPP",
        ):
            set_prop(name, "1")
            assert api.MsiEvaluateConditionW(handle, condition) == 0
            set_prop(name, "")
        for level in ("2", "3", "4"):
            set_prop("UILevel", level)
            assert api.MsiEvaluateConditionW(handle, condition) == 0
        set_prop("UILevel", "5")
        set_prop("Installed", "1")
        set_prop("REINSTALL", "ALL")
        set_prop("COS_CLEAR_MAINTENANCE", "1")
        set_prop("COS_MANUAL_REINSTALL", "1")
        assert api.MsiEvaluateConditionW(handle, condition) == 1
        for key, value in (
            ("REMOVE", "ALL"),
            ("AUTOLAUNCHAPP", "1"),
            ("UILevel", "3"),
            ("COS_CLEAR_MAINTENANCE", ""),
        ):
            set_prop(key, value)
            assert api.MsiEvaluateConditionW(handle, condition) == 0
            set_prop(key, {"UILevel": "5", "COS_CLEAR_MAINTENANCE": "1"}.get(key, ""))
        set_prop("REINSTALL", "")
        set_prop("COS_MANUAL_REINSTALL", "")
        set_prop("REMOVE", "ALL")
        assert api.MsiEvaluateConditionW(handle, condition) == 1
        set_prop("UPGRADINGPRODUCTCODE", "{new-product}")
        assert api.MsiEvaluateConditionW(handle, condition) == 0
        set_prop("UPGRADINGPRODUCTCODE", "")
        set_prop("COS_CLEAR_MAINTENANCE", "")
        assert api.MsiEvaluateConditionW(handle, condition) == 0
    finally:
        api.MsiCloseHandle(handle)
