# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Inspect a real built MSI database without installing or executing its actions.

Set COS_MSI_TEST_PACKAGE to the completed MSI path for artifact verification.
"""

import ctypes
import ctypes.wintypes as win
import hashlib
import os
from pathlib import Path

import pytest


@pytest.fixture(scope="module")
def msi_tables():
    path = os.environ.get("COS_MSI_TEST_PACKAGE")
    if not path:
        pytest.skip("Set COS_MSI_TEST_PACKAGE after building the complete MSI")
    win32 = pytest.importorskip("win32com.client")
    pythoncom = pytest.importorskip("pythoncom")
    installer = win32.Dispatch("WindowsInstaller.Installer")
    database = installer.OpenDatabase(str(Path(path).resolve()), 0)

    def rows(table, columns):
        view = database.OpenView(
            "SELECT " + ", ".join(f"`{c}`" for c in columns) + f" FROM `{table}`"
        )
        view.Execute(None)
        result = []
        while record := view.Fetch():
            getter = record._oleobj_.GetIDsOfNames("StringData")
            result.append(
                dict(
                    zip(
                        columns,
                        (
                            record._oleobj_.Invoke(
                                getter, 0, pythoncom.DISPATCH_PROPERTYGET, True, i + 1
                            )
                            for i in range(len(columns))
                        ),
                        strict=True,
                    )
                )
            )
        view.Close()
        return result

    return rows


def test_preparation_dialog_shows_status_for_real_checks(msi_tables):
    mappings = msi_tables("EventMapping", ["Dialog_", "Event", "Attribute"])
    assert {"Dialog_": "PrepareDlg", "Event": "ActionText", "Attribute": "Text"} in mappings
    labels = {
        r["Action"]: r["Description"] for r in msi_tables("ActionText", ["Action", "Description"])
    }
    seq = {
        r["Action"]: int(r["Sequence"])
        for r in msi_tables("InstallUISequence", ["Action", "Sequence"])
    }
    for action in ("AppSearch", "FileCost", "CostFinalize", "CosPreflight"):
        assert seq["PrepareDlg"] < seq[action] < seq["WelcomeDlg"]
        assert labels[action]
    assert "folder" in labels["CosPreflight"]


def test_real_msi_owns_complete_payload_and_keeps_per_user_key_paths(msi_tables):
    properties = {r["Property"]: r["Value"] for r in msi_tables("Property", ["Property", "Value"])}
    assert properties["ProductName"] == "Personal Enterprise Assistant"
    assert properties.get("ALLUSERS") != "1"
    assert properties.get("ARPNOREMOVE") != "1"  # Windows Installed Apps must offer Uninstall
    assert properties["UpgradeCode"].lower() == "{993475e1-2f10-5b5a-b5ee-01a616c66bc3}"
    directories = {
        r["Directory"]: r["Directory_Parent"]
        for r in msi_tables("Directory", ["Directory", "Directory_Parent"])
    }
    assert directories["INSTALLDIR"] == "LocalAppDataFolder"
    files = msi_tables("File", ["File", "FileName", "Component_"])
    filenames = {r["FileName"].split("|")[-1] for r in files}
    assert {"cos.exe", "cosw.exe", "install.ps1", "lifecycle.ps1", "desktop.exe"} <= filenames
    assert {"native.txt", "installer.wxs", "cos-installer-ui.wxs"} <= filenames
    assert "lemonade-embeddable-2026.43.3-windows-x64.zip" in filenames
    assert "CosMsiActions.exe" not in filenames  # embedded custom action, not a runtime dependency
    payload = Path(__file__).resolve().parents[1] / "desktop/src-tauri/payload"
    expected = (
        sum(1 for root in ("backend", "setup") for f in (payload / root).rglob("*") if f.is_file())
        + 1
    )
    assert len(files) == 2 * expected  # mutually exclusive legacy/canonical ownership
    registry = {r["Registry"]: r for r in msi_tables("Registry", ["Registry", "Root", "Name"])}
    for component in msi_tables("Component", ["Component", "Attributes", "KeyPath"]):
        assert int(component["Attributes"]) & 4  # registry, rather than user-profile file key path
        assert registry[component["KeyPath"]]["Root"] == "1"  # HKCU


@pytest.mark.parametrize(
    "embedded,filename",
    [("CosActions", "CosMsiActions.exe"), ("CosPreflightDll", "CosMsiPreflight.dll")],
)
def test_real_msi_sequences_user_context_actions_around_file_changes(
    msi_tables, embedded, filename
):
    actions = {r["Action"]: r for r in msi_tables("CustomAction", ["Action", "Type", "Source"])}
    sequences = {
        r["Action"]: int(r["Sequence"])
        for r in msi_tables("InstallExecuteSequence", ["Action", "Sequence"])
    }
    assert (
        sequences["InstallInitialize"]
        < sequences["RemoveExistingProducts"]
        < sequences["CosRollback"]
        < sequences["CosPrepare"]
        < sequences["CosRemoveLegacy"]
        < sequences["CosCleanPrograms"]
        < sequences["ProcessComponents"]
        < sequences["InstallFiles"]
        < sequences["CosClearData"]
        < sequences["CosConfigure"]
    )
    for name in (
        "CosPrepare",
        "CosRemoveLegacy",
        "CosConfigure",
        "CosUninstall",
        "CosRollback",
        "CosCommit",
    ):
        assert actions[name]["Source"] == "CosActions"
        kind = int(actions[name]["Type"])
        assert kind & 0x400  # deferred execution
        assert not kind & 0x800  # not NoImpersonate: run as the installing user
    assert int(actions["CosRollback"]["Type"]) & 0x100
    assert sequences["CosRollback"] < sequences["CosPrepare"] < sequences["InstallFiles"]
    assert (
        sequences["RemoveExistingProducts"]
        < sequences["CosConfigure"]
        < sequences["InstallFinalize"]
    )
    assert not int(actions["CosPreflight"]["Type"]) & 0x400
    assert not int(actions["CosCloseApplication"]["Type"]) & 0x400
    assert actions["CosCloseApplication"]["Source"] == "CosPreflightDll"
    assert (
        sequences["CosPreflight"]
        < sequences["CosSnapshot"]
        < sequences["CosCloseApplication"]
        < sequences["InstallValidate"]
        < sequences["InstallInitialize"]
    )
    ui = {
        r["Action"]: int(r["Sequence"])
        for r in msi_tables("InstallUISequence", ["Action", "Sequence"])
    }
    assert ui["CostFinalize"] < ui["CosPreflight"] < ui["ExecuteAction"]
    assert "CosCloseApplication" not in ui  # Cancelling the wizard must leave COS running.
    assert "CosSnapshot" not in ui
    assert sequences["CosUninstall"] < sequences["RemoveFiles"]
    assert sequences["CosConfigure"] < sequences["CosCommit"] < sequences["InstallFinalize"]
    # Verify the embedded helper is the current compiled program (including the
    # current rollback scripts), not an earlier helper from a packaging attempt.
    api = ctypes.WinDLL("msi.dll")
    handle = win.UINT
    api.MsiOpenDatabaseW.argtypes = [win.LPCWSTR, win.LPCWSTR, ctypes.POINTER(handle)]
    api.MsiDatabaseOpenViewW.argtypes = [handle, win.LPCWSTR, ctypes.POINTER(handle)]
    api.MsiViewExecute.argtypes = [handle, handle]
    api.MsiViewFetch.argtypes = [handle, ctypes.POINTER(handle)]
    api.MsiRecordReadStream.argtypes = [
        handle,
        win.UINT,
        ctypes.c_void_p,
        ctypes.POINTER(win.DWORD),
    ]
    api.MsiCloseHandle.argtypes = [handle]
    database, view, record = handle(), handle(), handle()
    data = bytearray()
    try:
        assert (
            api.MsiOpenDatabaseW(os.environ["COS_MSI_TEST_PACKAGE"], None, ctypes.byref(database))
            == 0
        )
        query = f"SELECT `Data` FROM `Binary` WHERE `Name`='{embedded}'"
        assert api.MsiDatabaseOpenViewW(database, query, ctypes.byref(view)) == 0
        assert api.MsiViewExecute(view, 0) == 0
        assert api.MsiViewFetch(view, ctypes.byref(record)) == 0
        while True:
            buffer = ctypes.create_string_buffer(65536)
            count = win.DWORD(len(buffer))
            assert api.MsiRecordReadStream(record, 1, buffer, ctypes.byref(count)) == 0
            if not count.value:
                break
            data.extend(buffer.raw[: count.value])
    finally:
        for value in (record, view, database):
            if value.value:
                api.MsiCloseHandle(value)
    helper = Path(__file__).resolve().parents[1] / "desktop/src-tauri/payload" / filename
    assert hashlib.sha256(data).digest() == hashlib.sha256(helper.read_bytes()).digest()
    if filename.endswith(".dll"):
        pefile = pytest.importorskip("pefile")
        pe = pefile.PE(data=bytes(data))
        imports = {entry.dll.decode().lower() for entry in pe.DIRECTORY_ENTRY_IMPORT}
        assert not any(name.startswith(("vcruntime", "msvcp")) for name in imports)


def test_manual_install_offers_unchecked_clear_after_welcome(msi_tables):
    events = msi_tables(
        "ControlEvent", ["Dialog_", "Control_", "Event", "Argument", "Condition", "Ordering"]
    )
    next_pages = [
        row
        for row in events
        if row["Dialog_"] == "WelcomeDlg"
        and row["Control_"] == "Next"
        and row["Event"] == "NewDialog"
    ]
    reset = next(row for row in next_pages if row["Argument"] == "CosDataDlg")
    direct = next(
        row for row in next_pages if row["Argument"] == "InstallDirDlg" and row["Condition"] == "1"
    )
    assert int(reset["Ordering"]) > int(direct["Ordering"])
    assert "NOT AUTOLAUNCHAPP" in reset["Condition"] and "UILevel = 5" in reset["Condition"]
    assert "WIX_UPGRADE_DETECTED" not in reset["Condition"]
    controls = msi_tables("Control", ["Dialog_", "Control", "Type", "Property", "Text"])
    checkbox = next(
        row for row in controls if row["Dialog_"] == "CosDataDlg" and row["Control"] == "Clear"
    )
    assert checkbox["Type"] == "CheckBox" and checkbox["Property"] == "COS_CLEAR_DATA"
    assert checkbox["Text"] == "Clear existing app data and settings"
    assert "COS_CLEAR_DATA" not in {r["Property"] for r in msi_tables("Property", ["Property"])}


def test_same_package_wizard_offers_reinstall_and_remove(msi_tables):
    events = msi_tables(
        "ControlEvent", ["Dialog_", "Control_", "Event", "Argument", "Condition", "Ordering"]
    )
    routes = {
        row["Argument"]: int(row["Ordering"])
        for row in events
        if row["Dialog_"] == "MaintenanceWelcomeDlg" and row["Event"] == "NewDialog"
    }
    assert routes["CosMaintenanceDlg"] > routes["MaintenanceTypeDlg"]
    properties = {r["Property"]: r["Value"] for r in msi_tables("Property", ["Property", "Value"])}
    assert "COS_CLEAR_MAINTENANCE" not in properties
    assert "COS_CLEAR_MAINTENANCE" in properties["SecureCustomProperties"].split(";")
    choices = [row for row in events if row["Dialog_"] == "CosMaintenanceDlg"]
    reinstall = sorted(
        (row for row in choices if row["Control_"] == "Reinstall"),
        key=lambda row: int(row["Ordering"]),
    )
    assert [(row["Event"], row["Argument"]) for row in reinstall[-3:]] == [
        ("ReinstallMode", "amus"),
        ("Reinstall", "All"),
        ("EndDialog", "Return"),
    ]
    assert any(row["Event"] == "[COS_MANUAL_REINSTALL]" for row in reinstall)
    controls = msi_tables("Control", ["Dialog_", "Control", "Property"])
    assert any(
        row["Dialog_"] == "CosMaintenanceDlg"
        and row["Control"] == "Clear"
        and row["Property"] == "COS_CLEAR_MAINTENANCE"
        for row in controls
    )
    assert any(
        row["Control_"] == "Remove" and row["Argument"] == "VerifyReadyDlg" for row in choices
    )


def test_legacy_exe_upgrade_is_automatic_and_data_reset_is_independent(msi_tables):
    conditions = {
        row["Action"]: row["Condition"]
        for row in msi_tables("InstallExecuteSequence", ["Action", "Condition"])
    }
    assert 'COS_LEGACY_VERSION = "0.1.30"' in conditions["CosRemoveLegacy"]
    assert "COS_NSIS_UNINSTALL" in conditions["CosRemoveLegacy"]
    assert "NOT COS_NSIS_MACHINE" in conditions["CosRemoveLegacy"]
    assert "COS_CLEAR_DATA" not in conditions["CosRemoveLegacy"]
    assert "COS_LEGACY_VERSION" not in conditions["CosClearData"]
    assert "CosLegacyDlg" not in {row["Dialog"] for row in msi_tables("Dialog", ["Dialog"])}
