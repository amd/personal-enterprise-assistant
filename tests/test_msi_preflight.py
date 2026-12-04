# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Call the native MSI actions with real controlled processes, without installing."""

import ctypes
import ctypes.wintypes as win
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def preflight_runtime(tmp_path_factory):
    if os.name != "nt" or not shutil.which("rustc"):
        pytest.skip("Windows and rustc required for native MSI actions")
    win32 = pytest.importorskip("win32com.client")
    pythoncom = pytest.importorskip("pythoncom")
    directory = tmp_path_factory.mktemp("preflight")
    # A minimal read-only MSI session: no installed product, real registry or
    # execute sequence is involved. Compile the current DLL, not a cached build.
    package = directory / "session.msi"
    installer = win32.Dispatch("WindowsInstaller.Installer")
    database = installer.OpenDatabase(str(package), 3)
    view = database.OpenView(
        "CREATE TABLE `Property` (`Property` CHAR(72) NOT NULL, "
        "`Value` CHAR(0) LOCALIZABLE PRIMARY KEY `Property`)"
    )
    view.Execute(None)
    view.Close()
    for name, value in [
        ("ProductCode", "{FF08AF0F-5871-42B9-8F02-A590430C04D2}"),
        ("ProductName", "COS action test"),
        ("ProductVersion", "1.0.0"),
        ("ProductLanguage", "1033"),
        ("Manufacturer", "Test"),
    ]:
        view = database.OpenView(
            f"INSERT INTO `Property` (`Property`, `Value`) VALUES ('{name}', '{value}')"
        )
        view.Execute(None)
        view.Close()
    summary = win32.Dispatch(
        database._oleobj_.Invoke(
            database._oleobj_.GetIDsOfNames("SummaryInformation"),
            0,
            pythoncom.DISPATCH_PROPERTYGET,
            True,
            4,
        )
    )
    setter = summary._oleobj_.GetIDsOfNames("Property")
    for key, value in [
        (7, "x64;1033"),
        (9, "{B0308673-7E5D-4E21-97E8-55071018F461}"),
        (14, 500),
        (15, 2),
    ]:
        summary._oleobj_.Invoke(setter, 0, pythoncom.DISPATCH_PROPERTYPUT, 0, key, value)
    summary.Persist()
    database.Commit()
    del summary, database
    source = str(ROOT / "packaging/msi-preflight.rs")
    holder = directory / "holder.exe"
    dll = directory / "CosMsiPreflight.dll"
    for options, output in [(["--test"], holder), (["--crate-type", "cdylib"], dll)]:
        subprocess.run(
            ["rustc", "--edition", "2021", *options, source, "-o", str(output)],
            check=True,
            timeout=60,
        )
    return str(package), holder, dll


def run_lifecycle(tmp_path, stage):
    harness = tmp_path / "prepare.ps1"
    harness.write_text(
        r"""
    function Get-ScheduledTask {
        param($TaskName, $ErrorAction)
        [pscustomobject]@{
            State=$env:TEST_STATE
            Actions=@([pscustomobject]@{Execute=(Join-Path $env:TEST_ROOT 'backend\cosw.exe')})
        }
    }
    function Export-ScheduledTask { param($TaskName,$ErrorAction); '<Task>original</Task>' }
    function Stop-ScheduledTask { param($InputObject) }
    function Get-ItemProperty {
        param($LiteralPath,$ErrorAction)
        [pscustomobject]@{InstallDir=$env:TEST_ROOT}
    }
    & $env:TEST_WRAPPER -InstallDir $env:TEST_ROOT -Stage $env:TEST_STAGE `
        -Transaction '11111111-1111-1111-1111-111111111111'
    """,
        encoding="utf-8",
    )
    result = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-File", str(harness)],
        env={
            **os.environ,
            "TEST_WRAPPER": str(ROOT / "packaging/msi-lifecycle.ps1"),
            "TEST_ROOT": str(tmp_path),
            "TEST_STAGE": stage,
            "TEST_STATE": "Running" if stage == "snapshot" else "Ready",
            "COS_DATA_DIR": str(tmp_path / "data"),
            "LOCALAPPDATA": str(tmp_path / "profile"),
        },
        capture_output=True,
        text=True,
        timeout=45,
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("level", ["2", "3", "5"])
@pytest.mark.parametrize(
    "mode", ["manual", "updater", "relocate", "blocked", "query_blocked", "fresh"]
)
def test_msi_closes_only_registered_installation_processes_at_execution(
    tmp_path, preflight_runtime, level, mode
):
    package, holder, library = preflight_runtime
    api = ctypes.WinDLL("msi.dll")
    api.MsiOpenPackageExW.argtypes = [win.LPCWSTR, win.DWORD, ctypes.POINTER(win.UINT)]
    api.MsiSetPropertyW.argtypes = [win.UINT, win.LPCWSTR, win.LPCWSTR]
    api.MsiCloseHandle.argtypes = [win.UINT]
    callback_type = ctypes.WINFUNCTYPE(ctypes.c_int, ctypes.c_void_p, win.UINT, win.LPCWSTR)
    api.MsiSetExternalUIW.argtypes = [ctypes.c_void_p, win.DWORD, ctypes.c_void_p]
    api.MsiSetExternalUIW.restype = ctypes.c_void_p
    api.MsiSetInternalUI.argtypes = [win.UINT, ctypes.c_void_p]
    dll = ctypes.WinDLL(str(library))
    dll.CosPreflight.argtypes = [win.UINT]
    dll.CosPreflight.restype = win.UINT
    children = []
    for relative in ["desktop.exe", "backend/cos.exe", "backend/cosw.exe", "other/desktop.exe"]:
        executable = tmp_path / relative
        executable.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(holder, executable)
        children.append(
            subprocess.Popen(
                [str(executable), "--exact", "tests::held_process", "--ignored"],
                stdout=subprocess.DEVNULL,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
        )
    prompts, errors = [], []

    @callback_type
    def ui(_context, kind, text):
        if kind & 0xFF000000 == 0x01000000:
            errors.append(text)
        if kind & 0xFF000000 == 0x03000000:
            prompts.append(text)
            return 2
        return 1

    permission_handle = original_dacl = None
    session = win.UINT()
    old_level = api.MsiSetInternalUI(5, None)
    old_handler = api.MsiSetExternalUIW(ui, 0xFFFFFFFF, None)
    try:
        assert api.MsiOpenPackageExW(package, 1, ctypes.byref(session)) == 0
        for name, value in [
            ("INSTALLDIR", str(tmp_path)),
            ("LocalAppDataFolder", str(tmp_path / "profile")),
            ("UILevel", level),
        ]:
            assert api.MsiSetPropertyW(session, name, value) == 0
        if mode == "relocate":
            assert api.MsiSetPropertyW(session, "COS_PREVIOUS_DIR", str(tmp_path / "old")) == 0
        elif mode != "fresh":
            assert api.MsiSetPropertyW(session, "COS_PREVIOUS_DIR", str(tmp_path)) == 0
        if mode == "updater":
            assert api.MsiSetPropertyW(session, "AUTOLAUNCHAPP", "True") == 0
            assert api.MsiSetPropertyW(session, "WIX_UPGRADE_DETECTED", "{prior-product}") == 0
        expected = 1603 if mode == "relocate" else 0
        assert dll.CosPreflight(session) == expected
        # Browsing or cancelling the wizard never closes COS.
        assert all(child.poll() is None for child in children)
        assert not prompts
        dll.CosCloseApplication.argtypes = [win.UINT]
        dll.CosCloseApplication.restype = win.UINT
        if mode in ("blocked", "query_blocked"):
            # Deny termination on our throwaway shell, retaining a WRITE_DAC
            # handle so finally can restore its permissions and clean it up.
            import win32api
            import win32security

            permission_handle = win32api.OpenProcess(
                0x00040000 | 0x00020000, False, children[0].pid
            )
            original_dacl = win32security.GetSecurityInfo(
                permission_handle, 6, 4
            ).GetSecurityDescriptorDacl()
            dacl = win32security.ACL()
            everyone = win32security.CreateWellKnownSid(win32security.WinWorldSid)
            denied = 0x0001 if mode == "blocked" else 0x1000
            dacl.AddAccessDeniedAce(win32security.ACL_REVISION, denied, everyone)
            dacl.AddAccessAllowedAce(win32security.ACL_REVISION, 0x001FFFFF, everyone)
            win32security.SetSecurityInfo(permission_handle, 6, 4, None, None, dacl, None)
        if mode in ("manual", "updater"):
            run_lifecycle(tmp_path, "snapshot")
            assert all(child.poll() is None for child in children)
        failed = mode in ("blocked", "query_blocked", "fresh", "relocate")
        assert dll.CosCloseApplication(session) == (1603 if failed else 0)
        if mode == "relocate":
            assert all(child.poll() is None for child in children)
            assert any("Upgrade using the existing folder" in error for error in errors)
        elif failed:
            assert children[0].poll() is None and children[3].poll() is None
            if mode != "blocked":
                assert all(child.poll() is None for child in children)
            assert errors
        else:
            assert children[0].wait(timeout=5) == 0
            assert all(child.wait(timeout=5) == 0 for child in children[1:3])
            assert children[3].poll() is None
            assert dll.CosCloseApplication(session) == 0  # repeat is harmless
            assert not errors
            # A late shell launch is caught by the deferred cleanup too.
            late_shell = subprocess.Popen(
                [str(tmp_path / "desktop.exe"), "--exact", "tests::held_process", "--ignored"],
                stdout=subprocess.DEVNULL,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            children.append(late_shell)
            run_lifecycle(tmp_path, "prepare")
            assert all(child.poll() is not None for child in children[:3])
            assert late_shell.poll() is not None
            assert children[3].poll() is None
            state = tmp_path / "data/installer-state/11111111-1111-1111-1111-111111111111"
            assert (state / "task.xml").read_text() == "<Task>original</Task>"
            assert (state / "was-running").is_file()
    finally:
        if permission_handle is not None:
            win32security.SetSecurityInfo(permission_handle, 6, 4, None, None, original_dacl, None)
            permission_handle.Close()
        for child in children:
            if child.poll() is None:
                child.terminate()
            child.wait(timeout=5)
        api.MsiCloseHandle(session)
        api.MsiSetExternalUIW(old_handler, 0, None)
        api.MsiSetInternalUI(old_level, None)
