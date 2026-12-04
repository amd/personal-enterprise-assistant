# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Run the actual PowerShell lifecycle against controlled process/task boundaries."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "packaging" / "lifecycle.ps1"


@pytest.mark.parametrize(
    "stage,owned", [("prepare", True), ("uninstall", True), ("uninstall", False)]
)
@pytest.mark.parametrize("registered", [True, False])
def test_cleanup_stops_only_app_processes_and_removes_only_its_own_task(
    tmp_path: Path, stage: str, owned: bool, registered: bool
):
    powershell = shutil.which("powershell")
    if not powershell:
        pytest.skip("Windows PowerShell required")
    log = tmp_path / "calls.txt"
    harness = tmp_path / "lifecycle-test.ps1"
    harness.write_text(
        r"""
function Get-ScheduledTask {
    param($TaskName, $ErrorAction)
    $exe = if ($env:TEST_OWNED -eq '1') {
        Join-Path $env:TEST_INSTALL 'backend\cosw.exe'
    } else { 'C:\another-checkout\cosw.exe' }
    [pscustomobject]@{ Actions = @([pscustomobject]@{ Execute = $exe }) }
}
function Stop-ScheduledTask { param($InputObject); 'task-stop' | Add-Content $env:TEST_LOG }
function Get-ItemProperty {
    param($LiteralPath,$ErrorAction)
    if ($env:TEST_REGISTERED -eq '0') { return $null }
    [pscustomobject]@{InstallDir=$env:TEST_INSTALL}
}
function Unregister-ScheduledTask {
    param($InputObject, [switch]$Confirm); 'task-remove' | Add-Content $env:TEST_LOG
}
function Get-Process {
    param($ErrorAction)
    $paths = @(
        (Join-Path $env:TEST_INSTALL 'backend\cosw.exe'),
        (Join-Path $env:LOCALAPPDATA 'ChiefOfStaff\runtime\Scripts\python.exe'),
        (Join-Path $env:LOCALAPPDATA 'ChiefOfStaff\lemonade\lemond.exe'),
        (Join-Path $env:TEST_INSTALL 'backend-other\cos.exe'),
        'C:\another-app\lemond.exe',
        (Join-Path $env:TEST_INSTALL 'desktop.exe'),
        (Join-Path $env:TEST_INSTALL 'desktop.exe.other'),
        'C:\another-app\desktop.exe'
    )
    $number = 0
    foreach ($path in $paths) {
        $number++
        $p = [pscustomobject]@{ Id = $number; Path = $path; HasExited = $false; Handle = 1 }
        $p | Add-Member ScriptMethod Refresh { }
        $p | Add-Member ScriptMethod Kill { "stop-$($this.Id)" | Add-Content $env:TEST_LOG }
        $p | Add-Member ScriptMethod WaitForExit { param($Timeout); return $true }
        $p
    }
}
function Stop-Process {
    param($Id, [switch]$Force, $ErrorAction); "stop-$Id" | Add-Content $env:TEST_LOG
}
& $env:TEST_SCRIPT -InstallDir $env:TEST_INSTALL -Stage $env:TEST_STAGE
""",
        encoding="utf-8",
    )
    result = subprocess.run(
        [powershell, "-NoProfile", "-NonInteractive", "-File", str(harness)],
        env={
            **os.environ,
            "TEST_SCRIPT": str(SCRIPT),
            "TEST_LOG": str(log),
            "TEST_INSTALL": str(tmp_path / "Installed App"),
            "LOCALAPPDATA": str(tmp_path),
            "TEST_STAGE": stage,
            "TEST_OWNED": "1" if owned else "0",
            "TEST_REGISTERED": "1" if registered else "0",
        },
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    calls = log.read_text(encoding="utf-8-sig").splitlines()
    expected = ["stop-1", "stop-2", "stop-3"] + (["stop-6"] if registered else [])
    assert [c for c in calls if c.startswith("stop-")] == expected
    assert ("task-stop" in calls) is owned
    assert ("task-remove" in calls) is (owned and stage == "uninstall")
