# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Rehearse real MSI file ownership in an isolated per-user fixture product.

No production app identities, folders, scheduler actions, or credentials are used.
The native preflight and program cleanup run against a temporary profile.
Task snapshot/restore is separately exercised by test_msi_rollback.py.
"""

import importlib.util
import os
import shutil
import subprocess
import sys
import uuid
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from chief_of_staff.auth.secrets import KEYRING_MAX_CHARS, SecretStore
from chief_of_staff.integrations.github import client as github
from chief_of_staff.integrations.jira import mcp_client as jira
from chief_of_staff.storage.db import connect
from chief_of_staff.storage.migrate import migrate
from chief_of_staff.storage.settings_repo import FIRST_SYNC_KEY, VOICE_KEY, SettingsRepo

ROOT = Path(__file__).resolve().parents[1]
WIX = Path(os.environ.get("LOCALAPPDATA", "")) / "tauri/WixTools314"
NS = "http://schemas.microsoft.com/wix/2006/wi"


def run(args, **kwargs):
    result = subprocess.run(args, capture_output=True, text=True, timeout=120, **kwargs)
    assert result.returncode == 0, result.stdout + result.stderr
    return result


@pytest.fixture
def migration_fixture(tmp_path, request):
    if os.environ.get("COS_MSI_MIGRATION_TESTS") != "1":
        pytest.skip("Set COS_MSI_MIGRATION_TESTS=1 for isolated real-MSI rehearsals")
    if os.name != "nt" or not (WIX / "candle.exe").exists():
        pytest.skip("Windows and cached WiX 3 required")
    actions, _ = request.getfixturevalue("isolated_msi_lifecycle")
    family = uuid.uuid4()
    registry = "Software\\CosMigrationTests\\" + family.hex
    profile = tmp_path / "profile"
    profile.mkdir()
    payload = tmp_path / "payload"
    (payload / "backend").mkdir(parents=True)
    (payload / "setup").mkdir()
    (payload / "backend/cos.exe").write_text("backend fixture")
    (payload / "setup/install.ps1").write_text("fixture only")
    compiler = Path(os.environ["WINDIR"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    source = tmp_path / "noop.cs"
    source.write_text(
        "public class Noop { public static int Main(string[] a) "
        '{ if (a.Length > 0 && a[0] == "fail") return 1603; '
        'if (a.Length > 0 && a[0] == "hold") System.Threading.Thread.Sleep(30000); '
        'if (a.Length == 3 && (a[0] == "clean-programs" || a[0] == "clear-data")) { '
        f'var p = new System.Diagnostics.ProcessStartInfo(@"{actions}"); '
        "p.UseShellExecute = false; p.CreateNoWindow = true; "
        f'p.EnvironmentVariables["LOCALAPPDATA"] = @"{profile}"; '
        f'p.EnvironmentVariables["APPDATA"] = @"{profile / "roaming"}"; '
        f'p.EnvironmentVariables["COS_DATA_DIR"] = @"{profile / "ChiefOfStaff"}"; '
        'p.EnvironmentVariables["COS_VERBOSE"] = "0"; '
        'p.Arguments = a[0] + @" ""' + str(profile / "Chief of Staff") + '"" " + a[2]; '
        "using (var child = System.Diagnostics.Process.Start(p)) "
        "{ child.WaitForExit(); return child.ExitCode; } } "
        'if (a.Length > 1 && a[0] == "configure") '
        '{ using (var k = Microsoft.Win32.Registry.CurrentUser.CreateSubKey(@"'
        + registry
        + '")) k.SetValue("InstallDir", System.IO.Path.GetFullPath(a[1])); } '
        "return 0; } }"
    )
    noop = payload / "noop.exe"
    run([str(compiler), "/nologo", "/target:winexe", f"/out:{noop}", str(source)])
    preflight = payload / "CosMsiPreflight.dll"
    run(
        [
            "rustc",
            "--edition",
            "2021",
            "--crate-type",
            "cdylib",
            "-C",
            "target-feature=+crt-static",
            str(ROOT / "packaging/msi-preflight.rs"),
            "-o",
            str(preflight),
        ]
    )
    shutil.copyfile(noop, payload / "CosMsiActions.exe")
    spec = importlib.util.spec_from_file_location("fixture_author", ROOT / "scripts/msi_package.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    products = []
    rollback_permission_denied = False

    def build(version, *, old=False):
        if old:
            text = (ROOT / "tests/fixtures/installer_0_2_6.wxs").read_text(encoding="utf-8")
            resources, refs = module.harvest_resources(payload)
            resources = resources.replace('<Condition>COS_LAYOUT = "1"</Condition>', "")
            text = text.replace("<!-- COS_RESOURCES -->", resources)
            text = text.replace("<!-- COS_RESOURCE_REFS -->", refs)
        else:
            generated = tmp_path / "generated.wxs"
            module.write_template(payload, ROOT / "packaging/installer.wxs", generated)
            text = generated.read_text()
        for key, value in {
            "product_name": "Chief of Staff - PREVIEW" if old else "Personal Enterprise Assistant",
            "upgrade_code": str(family),
            "manufacturer": "Isolated MSI tests",
            "homepage": "https://github.example/team/app",
            "version": version,
            "icon_path": str(ROOT / "desktop/src-tauri/icons/icon.ico"),
            "main_binary_path": str(noop),
            "bundle_id": "test." + family.hex,
            "path_component_guid": str(uuid.uuid5(family, "application")),
        }.items():
            text = text.replace("{{" + key + "}}", value)
        text = text.replace("__COS_ACTION_HELPER__", str(payload / "CosMsiActions.exe"))
        text = text.replace("__COS_PREFLIGHT__", str(preflight))
        for key, value in (
            ("TauriLanguage", "1033"),
            ("TauriCodepage", "1252"),
            ("LaunchApp", "Launch"),
        ):
            text = text.replace("!(loc." + key + ")", value)
        text = text.replace(r"Software\AMD\ChiefOfStaff\Installer", registry)
        # Also isolate all legacy EXE/WebView search keys from the user's machine.
        text = text.replace(
            r"Software\Microsoft\Windows\CurrentVersion\Uninstall", registry + r"\Uninstall"
        )
        tree = ET.fromstring(text)
        product = tree.find(f"{{{NS}}}Product")
        for file in tree.iter(f"{{{NS}}}File"):
            if file.get("Id") in ("Path", "CanonicalPath"):
                file.set("Name", "desktop.exe")
        product_id = "{" + str(uuid.uuid4()) + "}"
        product.set("Id", product_id)
        products.append(product_id)
        # Remap every component identity, preserving relationships across fixture versions.
        for component in tree.iter(f"{{{NS}}}Component"):
            guid = component.get("Guid")
            if guid != "*":
                component.set("Guid", str(uuid.uuid5(family, guid)))
        # Registration's auto GUID is derived from our unique registry key.
        for name, value in (
            ("LocalAppDataFolder", str(profile) + "\\"),
            ("ProgramMenuFolder", str(profile / "menu") + "\\"),
            ("COS_WEBVIEW2", "fixture"),
        ):
            action = "Fixture" + name
            ET.SubElement(product, f"{{{NS}}}CustomAction", Id=action, Property=name, Value=value)
            for sequence in ("InstallExecuteSequence", "InstallUISequence"):
                ET.SubElement(
                    product.find(f"{{{NS}}}{sequence}"),
                    f"{{{NS}}}Custom",
                    Action=action,
                    Before="AppSearch",
                ).text = "1"
        # Fail after configure publishes the new registry path, proving both
        # file rollback and restoration of the original shared registration.
        ET.SubElement(
            product,
            f"{{{NS}}}CustomAction",
            Id="FixtureFail",
            BinaryKey="CosActions",
            ExeCommand="fail",
            Execute="deferred",
            Impersonate="yes",
            Return="check",
        )
        ET.SubElement(
            product.find(f"{{{NS}}}InstallExecuteSequence"),
            f"{{{NS}}}Custom",
            Action="FixtureFail",
            After="CosConfigure",
        ).text = "FIXTURE_FAIL AND NOT REMOVE"
        ET.SubElement(
            product,
            f"{{{NS}}}CustomAction",
            Id="FixtureRemoveFail",
            BinaryKey="CosActions",
            ExeCommand="fail",
            Execute="deferred",
            Impersonate="yes",
            Return="check",
        )
        ET.SubElement(
            product.find(f"{{{NS}}}InstallExecuteSequence"),
            f"{{{NS}}}Custom",
            Action="FixtureRemoveFail",
            After="RemoveFiles",
        ).text = "FIXTURE_REMOVE_FAIL"
        authored = tmp_path / f"{version}.wxs"
        ET.register_namespace("", NS)
        ET.ElementTree(tree).write(authored, encoding="utf-8", xml_declaration=True)
        obj = authored.with_suffix(".wixobj")
        msi = authored.with_suffix(".msi")
        run([str(WIX / "candle.exe"), "-arch", "x64", "-out", str(obj), str(authored)])
        objects = [str(obj)]
        if not old:
            fragment = ROOT / "packaging/cos-installer-ui.wxs"
            ui_obj = tmp_path / f"{version}-ui.wixobj"
            run([str(WIX / "candle.exe"), "-arch", "x64", "-out", str(ui_obj), str(fragment)])
            objects.append(str(ui_obj))
        # The repo's Tauri localization includes are replaced by WiX's built-in English.
        run(
            [
                str(WIX / "light.exe"),
                "-ext",
                "WixUIExtension",
                "-cultures:en-US",
                "-out",
                str(msi),
                *objects,
            ]
        )
        return msi

    def install(msi, *properties, fail=False, remove=False, ui="/qn"):
        nonlocal rollback_permission_denied
        log = tmp_path / (uuid.uuid4().hex + ".log")
        result = subprocess.run(
            [
                "msiexec.exe",
                "/x" if remove else "/i",
                str(msi),
                ui,
                "/norestart",
                "/l*v",
                str(log),
                *properties,
            ],
            timeout=120,
        )
        content = log.read_text(encoding="utf-16")
        rollback_permission_denied |= "Info 1321." in content and "System Error 5." in content
        assert result.returncode == (1603 if fail else 0), content[-18000:]
        return content

    try:
        yield profile, build, install
    finally:
        for product_id in reversed(products):
            result = subprocess.run(
                ["msiexec.exe", "/x", product_id, "/qn", "/norestart"], timeout=120
            )
            assert result.returncode in (0, 1605), f"Fixture uninstall: {product_id}"
        for folder in ("Chief of Staff", "Chief of Staff - PREVIEW", "custom"):
            assert not (profile / folder / "backend/cos.exe").exists()
            assert not (profile / folder / "desktop.exe").exists()
        import winreg

        def remove_fixture_key(path):
            assert path.startswith("Software\\CosMigrationTests\\" + family.hex)
            try:
                with winreg.OpenKey(
                    winreg.HKEY_CURRENT_USER, path, 0, winreg.KEY_ALL_ACCESS
                ) as key:
                    while winreg.QueryInfoKey(key)[0]:
                        remove_fixture_key(path + "\\" + winreg.EnumKey(key, 0))
                winreg.DeleteKey(winreg.HKEY_CURRENT_USER, path)
            except FileNotFoundError:
                pass

        remaining_values = 0
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, registry) as key:
                remaining_values = winreg.QueryInfoKey(key)[1]
        except FileNotFoundError:
            pass
        finally:
            remove_fixture_key(registry)
        assert not remaining_values or rollback_permission_denied


@pytest.mark.parametrize("updater", [False, True])
@pytest.mark.parametrize("rollback", [False, True])
def test_default_preview_migrates_and_subsequent_upgrade_keeps_new_files(
    migration_fixture, updater, rollback
):
    profile, build, install = migration_fixture
    preview = profile / "Chief of Staff - PREVIEW"
    canonical = profile / "Chief of Staff"
    old = build("1.0.0", old=True)
    new = build("1.0.1")
    later = build("1.0.2")
    install(old)
    assert (preview / "backend/cos.exe").is_file()
    properties = ["AUTOLAUNCHAPP=True"] if updater else []
    if rollback:
        log = install(new, *properties, "FIXTURE_FAIL=1", fail=True)
        if "Info 1321." in log and "System Error 5." in log:
            pytest.xfail(
                "Windows denies MSI rollback restoration (1321/5); see published-template control"
            )
        assert (preview / "backend/cos.exe").is_file()
        assert not (canonical / "backend/cos.exe").exists()
        return
    (preview / "uninstall.exe").write_bytes(b"legacy fixture")
    canonical.mkdir(exist_ok=True)
    (canonical / "obsolete.dll").write_bytes(b"old program fixture")
    data = profile / "ChiefOfStaff"
    data.mkdir()
    (data / "cos-v2.db").write_bytes(b"keep")
    install(new, *properties)
    if updater:
        assert (preview / "uninstall.exe").exists()
        assert (canonical / "obsolete.dll").exists()
    else:
        assert not preview.exists()
        assert not (canonical / "obsolete.dll").exists()
    assert (data / "cos-v2.db").read_bytes() == b"keep"
    assert (canonical / "backend/cos.exe").is_file()
    assert not (preview / "backend/cos.exe").exists()
    install(later, *properties)
    assert (canonical / "backend/cos.exe").is_file()


def test_custom_install_preserves_legacy_component_ownership(migration_fixture):
    profile, build, install = migration_fixture
    custom = profile / "custom"
    install(build("1.0.0", old=True), f"INSTALLDIR={custom}")
    install(build("1.0.1"))
    assert (custom / "backend/cos.exe").is_file()
    assert not (profile / "Chief of Staff/backend/cos.exe").exists()


def test_update_with_install_directory_in_use(migration_fixture):
    profile, build, install = migration_fixture
    install(build("1.0.0"))
    root = profile / "Chief of Staff"
    with subprocess.Popen(
        [sys.executable, "-c", "input()"], cwd=root, stdin=subprocess.PIPE
    ) as holder:
        try:
            log = install(build("1.0.1"), "AUTOLAUNCHAPP=True")
            assert "Skipping action: CosCleanPrograms" in log
            assert (root / "desktop.exe").is_file()
        finally:
            holder.communicate(input=b"\n", timeout=15)


def test_passive_update_reports_fatal_error(migration_fixture):
    _, build, install = migration_fixture
    log = install(build("1.0.1"), "AUTOLAUNCHAPP=True", "FIXTURE_FAIL=1", fail=True, ui="/passive")
    assert "Doing action: CosReportInstallFailure" in log


def test_migration_closes_the_app_in_the_previous_preview_directory(migration_fixture):
    profile, build, install = migration_fixture
    install(build("1.0.0", old=True))
    preview = profile / "Chief of Staff - PREVIEW"
    child = subprocess.Popen(
        [str(preview / "desktop.exe"), "hold"], creationflags=subprocess.CREATE_NO_WINDOW
    )
    try:
        install(build("1.0.1"), "AUTOLAUNCHAPP=True")
        assert child.poll() is not None
        assert (profile / "Chief of Staff/backend/cos.exe").is_file()
        assert not (preview / "desktop.exe").exists()
    finally:
        if child.poll() is None:
            child.terminate()
            child.wait(timeout=15)


def test_published_installer_uninstall_rollback_control(migration_fixture):
    """Control: file restoration using only the published template, no migration."""
    profile, build, install = migration_fixture
    old = build("1.0.0", old=True)
    install(old)
    log = install(old, "FIXTURE_REMOVE_FAIL=1", fail=True, remove=True)
    if "Info 1321." in log and "System Error 5." in log:
        pytest.xfail(
            "Unchanged published installer also cannot restore files on this host (1321/5)"
        )
    assert (profile / "Chief of Staff - PREVIEW/backend/cos.exe").is_file(), (
        "Unchanged-installer rollback failed; "
        + "\n".join(line for line in log.splitlines() if "1321" in line or "System Error" in line)
    )


def test_same_package_reinstalls_in_one_transaction(migration_fixture):
    profile, build, install = migration_fixture
    msi = build("1.0.1")
    install(msi)
    root = profile / "Chief of Staff"
    (root / "desktop.exe").unlink()
    (root / "obsolete.dll").write_bytes(b"old")
    data = profile / "ChiefOfStaff"
    data.mkdir()
    (data / "cos-v2.db").write_bytes(b"keep")
    install(msi, "REINSTALL=ALL", "REINSTALLMODE=amus", "COS_MANUAL_REINSTALL=1")
    assert not (root / "obsolete.dll").exists()
    assert (root / "desktop.exe").is_file()
    assert (root / "backend/cos.exe").is_file()
    assert (data / "cos-v2.db").read_bytes() == b"keep"


def test_distinct_packages_with_same_version_replace_in_one_run(migration_fixture):
    profile, build, install = migration_fixture
    old = build("1.0.1", old=True)
    install(old)
    preview = profile / "Chief of Staff - PREVIEW"
    assert (preview / "desktop.exe").is_file()
    install(build("1.0.1"))
    assert not preview.exists()
    assert (profile / "Chief of Staff/desktop.exe").is_file()


def skip_fixture_dialogs(msi):
    # Keep full UILevel for the real execute conditions. Skip fixture dialogs so
    # msiexec can consume the same checkbox property without human interaction.
    installer = pytest.importorskip("win32com.client").Dispatch("WindowsInstaller.Installer")
    db = installer.OpenDatabase(str(msi), 1)
    for dialog in (
        "WelcomeDlg",
        "MaintenanceWelcomeDlg",
        "ResumeDlg",
        "PrepareDlg",
        "ProgressDlg",
        "ExitDialog",
        "FatalError",
        "UserExit",
    ):
        view = db.OpenView(f"DELETE FROM `InstallUISequence` WHERE `Action`='{dialog}'")
        view.Execute(None)
        view.Close()
    db.Commit()
    del view, db


@pytest.mark.parametrize(
    ("scenario", "checked"),
    [
        ("fresh", False),
        ("fresh", True),
        ("upgrade", False),
        ("upgrade", True),
        ("maintenance", False),
        ("maintenance", True),
        ("updater", False),
        ("updater", True),
    ],
)
def test_manual_setup_honors_reset_for_user_data_and_credentials(
    migration_fixture, isolated_msi_lifecycle, monkeypatch, scenario, checked
):
    profile, build, install = migration_fixture
    new = build("1.0.1")
    skip_fixture_dialogs(new)
    if scenario != "fresh":
        install(new if scenario == "maintenance" else build("1.0.0"))

    monkeypatch.setenv("LOCALAPPDATA", str(profile))
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("GH_TOKEN", raising=False)
    _, service = isolated_msi_lifecycle
    store = SecretStore(service=service)
    data = profile / "ChiefOfStaff"
    data.mkdir()
    database = data / "cos-v2.db"
    connection = connect(database)
    migrate(connection)
    settings = SettingsRepo(connection)
    settings.set(FIRST_SYNC_KEY, "2026-01-01T00:00:00Z")
    settings.set(VOICE_KEY, {"hotkey": "Ctrl+Shift+Space"})
    connection.close()
    onboarding = (FIRST_SYNC_KEY, "2026-01-01T00:00:00Z")
    user_settings = (VOICE_KEY, {"hotkey": "Ctrl+Shift+Space"})
    # Deployment metadata must survive reset.
    deployment = data / "deployment.env"
    deployment_bytes = b"COS_TIMEZONE=Pacific/Guam\n"
    deployment.write_bytes(deployment_bytes)
    metadata = data / "deployment.json"
    metadata_bytes = b'{"schemaVersion":1,"connections":[]}\n'
    metadata.write_bytes(metadata_bytes)
    fixtures = {
        github.CREDENTIAL_NAME: "fixture-github-token",
        jira.CREDENTIAL_NAME: "Basic " + "x" * KEYRING_MAX_CHARS,
        jira.URL_NAME: "https://jira.example.test/mcp",
        "graph.token": "g" * (KEYRING_MAX_CHARS + 1),
        "cloud.amd-gateway.key": "fixture-gateway-key",
    }
    try:
        for key, value in fixtures.items():
            store.set(key, value)
        assert (data / "vault/jira.mcp_authorization.dpapi").is_file()

        properties = []
        if scenario == "maintenance":
            properties.extend(["REINSTALL=ALL", "REINSTALLMODE=amus", "COS_MANUAL_REINSTALL=1"])
        if checked:
            properties.append(
                "COS_CLEAR_MAINTENANCE=1" if scenario == "maintenance" else "COS_CLEAR_DATA=1"
            )
        if scenario == "updater":
            properties.append("AUTOLAUNCHAPP=True")
        ui = "/passive" if scenario == "updater" and not checked else "/qf"
        log = install(new, *properties, ui=ui)
        reset = checked and scenario != "updater"
        if reset:
            assert "Doing action: CosClearData" in log
        else:
            assert "Skipping action: CosClearData (condition is false)" in log

        assert database.exists() is not reset
        assert deployment.read_bytes() == deployment_bytes
        assert metadata.read_bytes() == metadata_bytes
        if not reset:
            connection = connect(database)
            try:
                settings = SettingsRepo(connection)
                assert settings.get(onboarding[0]) == onboarding[1]
                assert settings.get(user_settings[0]) == user_settings[1]
            finally:
                connection.close()
        assert github.GitHubClient(store).token() == (
            "" if reset else fixtures[github.CREDENTIAL_NAME]
        )
        jira_client = jira.JiraMCPClient(store)
        assert jira_client.authorization() == ("" if reset else fixtures[jira.CREDENTIAL_NAME])
        assert jira_client.url() == (
            jira.legacy_default_url() if reset else fixtures[jira.URL_NAME]
        )
        for key in ("graph.token", "cloud.amd-gateway.key"):
            assert store.get(key) == (None if reset else fixtures[key])
    finally:
        for key in fixtures:
            store.delete(key)


@pytest.mark.parametrize("checked", [False, True])
def test_manual_remove_honors_data_checkbox(migration_fixture, checked):
    profile, build, install = migration_fixture
    msi = build("1.0.1")
    skip_fixture_dialogs(msi)
    install(msi)
    data = profile / "ChiefOfStaff"
    vault = data / "vault"
    vault.mkdir(parents=True)
    key = vault / "example.dpapi"
    key.write_bytes(b"test key")
    database = data / "cos-v2.db"
    database.write_bytes(b"test database")
    args = [
        "msiexec.exe",
        "/i",
        str(msi),
        "REMOVE=ALL",
        "/norestart",
        "/l*v",
        str(profile / "remove.log"),
    ]
    if checked:
        args.append("COS_CLEAR_MAINTENANCE=1")
    run(args)
    assert not (profile / "Chief of Staff/desktop.exe").exists()
    assert key.exists() is not checked
    assert database.exists() is not checked
