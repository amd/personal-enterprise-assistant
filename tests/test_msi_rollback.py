# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""A failed MSI must restore the pre-install startup task, even before configure."""

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("kind", ["empty", "user-file", "custom"])
def test_commit_clears_transaction_state_and_leaves_program_folders_alone(
    tmp_path: Path, kind: str
):
    powershell = shutil.which("powershell")
    if not powershell:
        pytest.skip("Windows PowerShell required")
    old = tmp_path / ("custom" if kind == "custom" else "Chief of Staff - PREVIEW")
    old.mkdir()
    if kind == "user-file":
        (old / "keep.txt").write_text("user data")
    transaction = "22222222-2222-2222-2222-222222222222"
    data = tmp_path / "data"
    state = data / "installer-state" / transaction
    state.mkdir(parents=True)
    (state / "previous-root.txt").write_text(str(old))
    result = subprocess.run(
        [
            powershell,
            "-NoProfile",
            "-NonInteractive",
            "-File",
            str(ROOT / "packaging/msi-lifecycle.ps1"),
            "-InstallDir",
            str(tmp_path / "Chief of Staff"),
            "-Stage",
            "commit",
            "-Transaction",
            transaction,
        ],
        env={**os.environ, "COS_DATA_DIR": str(data), "LOCALAPPDATA": str(tmp_path)},
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert old.is_dir()
    assert not state.exists()


@pytest.mark.parametrize(
    "existing,configured,retry,previous",
    [
        (True, False, False, False),
        (True, True, False, False),
        (False, True, False, False),
        (True, True, True, False),
        (True, True, False, True),
    ],
)
@pytest.mark.parametrize("early_snapshot", [False, True])
def test_task_state_is_restored_after_file_rollback(
    tmp_path: Path,
    existing: bool,
    configured: bool,
    retry: bool,
    previous: bool,
    early_snapshot: bool,
):
    powershell = shutil.which("powershell")
    if not powershell:
        pytest.skip("Windows PowerShell required")
    harness = tmp_path / "rollback.ps1"
    harness.write_text(
        r"""
Import-Module Microsoft.PowerShell.Utility
$global:events = @()
$global:current = $null
if ($env:TEST_EXISTING -eq '1') {
    $global:current = [pscustomobject]@{
        State='Running'; Actions=@([pscustomobject]@{Execute='C:\old app\backend\cosw.exe'})
    }
}
function Get-ScheduledTask { param($TaskName,$ErrorAction); return $global:current }
function Export-ScheduledTask {
    param($TaskName,$ErrorAction)
    if ($global:current.State -eq 'Running') { '<Task>original definition</Task>' }
    else { '<Task>replacement definition</Task>' }
}
function Get-ItemProperty {
    param($LiteralPath,$ErrorAction)
    if ($env:TEST_PREVIOUS -eq '1') { return [pscustomobject]@{InstallDir='C:\old app'} }
    return $null
}
function Get-Process { param($ErrorAction); return @() }
function Stop-ScheduledTask { param($InputObject); $global:events += 'stop' }
function Unregister-ScheduledTask {
    param($InputObject,[switch]$Confirm); $global:events += 'remove'; $global:current=$null
}
function Register-ScheduledTask {
    param($TaskName,$Xml,[switch]$Force,$ErrorAction)
    $global:events += 'restore'
    $global:restored = $Xml
    $global:current=[pscustomobject]@{State='Ready'}
}
function Start-ScheduledTask { param($TaskName,$ErrorAction); $global:events += 'restart' }
$transaction = '22222222-2222-2222-2222-222222222222'
if ($env:TEST_SNAPSHOT -eq '1') {
    & $env:TEST_WRAPPER -InstallDir $env:TEST_INSTALL -Stage snapshot -Transaction $transaction
    if ($global:events.Count -ne 0) { throw 'Snapshot changed the scheduled task.' }
    # Native shutdown and InstallValidate occur before deferred prepare. Model
    # the task becoming Ready when its original backend exits in that window.
    if ($global:current) { $global:current.State = 'Ready' }
}
& $env:TEST_WRAPPER -InstallDir $env:TEST_INSTALL -Stage prepare -Transaction $transaction
# Model old-product removal, or new configuration replacing the task, before failure.
$global:current = $null
if ($env:TEST_CONFIGURED -eq '1') {
    $global:current=[pscustomobject]@{
        State='Ready'
        Actions=@([pscustomobject]@{Execute=(Join-Path $env:TEST_INSTALL 'backend\cosw.exe')})
    }
}
if ($env:TEST_RETRY -eq '1') {
    & $env:TEST_WRAPPER -InstallDir $env:TEST_INSTALL -Stage prepare -Transaction $transaction
}
& $env:TEST_WRAPPER -InstallDir $env:TEST_INSTALL -Stage rollback -Transaction $transaction
@{events=$global:events; restored=$global:restored; exists=($null -ne $global:current)} |
    ConvertTo-Json -Depth 5 -Compress
""",
        encoding="utf-8",
    )
    result = subprocess.run(
        [powershell, "-NoProfile", "-NonInteractive", "-File", str(harness)],
        env={
            **os.environ,
            "TEST_EXISTING": "1" if existing else "0",
            "TEST_CONFIGURED": "1" if configured else "0",
            "TEST_RETRY": "1" if retry else "0",
            "TEST_PREVIOUS": "1" if previous else "0",
            "TEST_SNAPSHOT": "1" if early_snapshot else "0",
            "COS_DATA_DIR": str(tmp_path / "data"),
            "LOCALAPPDATA": str(tmp_path),
            "TEST_INSTALL": str(tmp_path / "new app"),
            "TEST_WRAPPER": str(ROOT / "packaging/msi-lifecycle.ps1"),
        },
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    restored = json.loads(result.stdout)
    assert restored["exists"] is existing
    if existing:
        assert restored["restored"] == "<Task>original definition</Task>"
        assert restored["events"][-2:] == ["restore", "restart"]
    else:
        assert "restore" not in restored["events"]
    assert not list((tmp_path / "data/installer-state").glob("*/*"))
