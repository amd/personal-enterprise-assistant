# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Exercise data reset against a disposable profile and the packaged MSI condition."""

import ctypes
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from chief_of_staff.auth.secrets import KEYRING_MAX_CHARS, SecretStore
from chief_of_staff.config import load_settings

ROOT = Path(__file__).resolve().parents[1]


def run_stage(tmp_path, actions, name):
    subprocess.run(
        [
            actions,
            name,
            str(tmp_path / "Chief of Staff"),
            "22222222-2222-2222-2222-222222222222",
        ],
        env={
            **os.environ,
            "LOCALAPPDATA": str(tmp_path),
            "APPDATA": str(tmp_path / "roaming"),
            "COS_DATA_DIR": str(tmp_path / "ChiefOfStaff"),
            "COS_VERBOSE": "0",
        },
        check=True,
        timeout=30,
    )


@pytest.mark.skipif(os.name != "nt", reason="Windows installer lifecycle")
def test_manual_setup_folder_cleanup(tmp_path, isolated_msi_lifecycle, monkeypatch):
    actions, _ = isolated_msi_lifecycle
    profile = tmp_path / "ChiefOfStaff"
    vault = profile / "vault"
    vault.mkdir(parents=True)
    (vault / "key.dpapi").write_bytes(b"test key")
    installer_state = profile / "installer-state" / "transaction"
    installer_state.parent.mkdir()
    installer_state.write_bytes(b"in progress")
    data = profile / "cos-v2.db"
    data.write_bytes(b"fixture database")
    for name in ("Chief of Staff", "Chief of Staff - PREVIEW"):
        folder = tmp_path / name
        folder.mkdir()
        (folder / "uninstall.exe").write_bytes(b"fixture")

    run_stage(tmp_path, actions, "clean-programs")
    run_stage(tmp_path, actions, "clean-programs")  # already absent
    assert list(tmp_path.iterdir()) == [profile]
    root = tmp_path / "Chief of Staff"
    root.mkdir()
    (root / "obsolete.dll").write_bytes(b"old")
    with subprocess.Popen(
        [sys.executable, "-c", "input()"], cwd=root, stdin=subprocess.PIPE
    ) as holder:
        try:
            run_stage(tmp_path, actions, "clean-programs")
            assert list(root.iterdir()) == []
        finally:
            holder.communicate(input=b"\n", timeout=15)
    assert data.read_bytes() == b"fixture database"
    webview_files = []
    for base in (tmp_path, tmp_path / "roaming"):
        path = base / "com.amd.chiefofstaff" / "cache"
        path.parent.mkdir(parents=True)
        path.write_bytes(b"old webview state")
        webview_files.append(path)
    # Mirror InstallFiles -> CosClearData -> CosConfigure on a wrapped MSI.
    deployment = profile / "deployment.env"
    deployment.write_text("COS_TIMEZONE=Pacific/Guam\n", encoding="utf-8")
    metadata = profile / "deployment.json"
    metadata.write_bytes(b'{"schemaVersion":1,"connections":[]}')
    temporary_actions = actions.with_suffix(".tmp")
    shutil.copyfile(actions, temporary_actions)
    run_stage(tmp_path, temporary_actions, "clear-data")
    assert metadata.read_bytes() == b'{"schemaVersion":1,"connections":[]}'
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.delenv("COS_DEPLOYMENT_FILE", raising=False)
    monkeypatch.delenv("COS_TIMEZONE", raising=False)
    assert load_settings().timezone == "Pacific/Guam"
    assert not (vault / "key.dpapi").exists()
    assert not data.exists()
    assert installer_state.read_bytes() == b"in progress"
    assert all(not path.exists() for path in webview_files)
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


@pytest.mark.skipif(os.name != "nt", reason="Windows installer lifecycle")
def test_reset_restores_synthetic_data_when_recycling_fails(tmp_path):
    profile = tmp_path / "ChiefOfStaff"
    profile.mkdir()
    database = profile / "cos-v2.db"
    database.write_bytes(b"fixture database")
    source = tmp_path / "recycle-failure.cs"
    helper = tmp_path / "recycle-failure.exe"
    marker = tmp_path / "recycle-helper-ran.txt"
    source.write_text(
        "using System; using System.IO; public static class Failure { "
        "public static int Main(string[] args) { "
        "File.WriteAllText(Environment.GetEnvironmentVariable("
        "\"COS_TEST_RECYCLE_MARKER\"), \"invoked\"); "
        "return 1; } }",
        encoding="utf-8",
    )
    compiler = Path(os.environ["WINDIR"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    subprocess.run([compiler, "/nologo", "/target:winexe", f"/out:{helper}", source], check=True)

    result = subprocess.run(
        [
            "powershell.exe",
            "-NoProfile",
            "-NonInteractive",
            "-File",
            str(ROOT / "packaging/msi-lifecycle.ps1"),
            "-InstallDir",
            str(tmp_path / "Chief of Staff"),
            "-Stage",
            "clear-data",
            "-Transaction",
            "22222222-2222-2222-2222-222222222222",
        ],
        env={
            **os.environ,
            "LOCALAPPDATA": str(tmp_path),
            "APPDATA": str(tmp_path / "roaming"),
            "COS_DATA_DIR": str(profile),
            "COS_MSI_ACTIONS": str(helper),
            "COS_TEST_RECYCLE_MARKER": str(marker),
        },
        capture_output=True,
        text=True,
        timeout=30,
    )

    assert result.returncode != 0
    assert "Windows could not recycle the previous data." in result.stderr
    assert marker.read_text(encoding="utf-8").strip() == "invoked"
    assert database.read_bytes() == b"fixture database"
    assert not list(tmp_path.glob("Previous ChiefOfStaff data *"))


@pytest.mark.skipif(os.name != "nt", reason="Windows installer lifecycle")
def test_recycle_helper_refuses_permanent_delete_when_recycling_fails(
    tmp_path, isolated_msi_lifecycle
):
    actions, _ = isolated_msi_lifecycle
    archive = tmp_path / "synthetic-data"
    archive.mkdir()
    locked = archive / "locked.db"
    locked.write_bytes(b"fixture database")
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateFileW.argtypes = [
        ctypes.c_wchar_p,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.c_void_p,
    ]
    kernel32.CreateFileW.restype = ctypes.c_void_p
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    kernel32.CloseHandle.restype = ctypes.c_int
    handle = kernel32.CreateFileW(
        str(locked),
        0x80000000,
        0x00000001 | 0x00000002,
        None,
        3,
        0x00000080,
        None,
    )
    assert handle not in (None, ctypes.c_void_p(-1).value)
    try:
        result = subprocess.run(
            [actions, "recycle", str(archive)], capture_output=True, text=True, timeout=30
        )
    finally:
        assert kernel32.CloseHandle(handle)

    assert result.returncode != 0
    assert "Reset recycle operation failed at RecycleItem with HRESULT 0x" in result.stderr
    assert archive.is_dir()
    assert locked.read_bytes() == b"fixture database"


@pytest.mark.skipif(os.name != "nt", reason="Windows installer lifecycle")
@pytest.mark.parametrize("publisher_first", [False, True])
def test_missing_data_folder_still_clears_runtime_credentials(
    tmp_path, isolated_msi_lifecycle, publisher_first
):
    import keyring

    actions, service = isolated_msi_lifecycle
    other = f"{service}-unrelated"
    keys = [
        (service, "github.token"), (service, "cloud.amd-gateway.key"),
        (other, "github.token"), (service, "updates.signing.private-key"),
    ]
    if publisher_first:
        keys.reverse()  # keyring puts the first key at a compound target upon collision.
    try:
        for target, key in keys:
            keyring.set_password(target, key, "fixture-only")
        assert not (tmp_path / "ChiefOfStaff").exists()
        run_stage(tmp_path, actions, "clear-data")
        run_stage(tmp_path, actions, "clear-data")
        assert keyring.get_password(service, "github.token") is None
        assert keyring.get_password(service, "cloud.amd-gateway.key") is None
        assert keyring.get_password(other, "github.token") == "fixture-only"
        assert keyring.get_password(service, "updates.signing.private-key") == "fixture-only"
    finally:
        for target, key in keys:
            if keyring.get_password(target, key) is not None:
                keyring.delete_password(target, key)


@pytest.mark.skipif(os.name != "nt", reason="Windows installer lifecycle")
def test_reset_preserves_publisher_vault_key(tmp_path, isolated_msi_lifecycle, monkeypatch):
    actions, service = isolated_msi_lifecycle
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    store = SecretStore(service=service)
    publisher = "updates.signing.private-key"
    value = "s" * (KEYRING_MAX_CHARS + 1)
    try:
        store.set(publisher, value)
        store.set("graph.token", "g" * (KEYRING_MAX_CHARS + 1))
        run_stage(tmp_path, actions, "clear-data")
        assert store.get("graph.token") is None
        assert store.get(publisher) == value
    finally:
        store.delete(publisher)
        store.delete("graph.token")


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
