# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Exercise the full setup script with the payload shape NSIS actually ships."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

INSTALL = Path(__file__).resolve().parents[1] / "scripts" / "install.ps1"


@pytest.mark.parametrize("backup_fails", [False, True])
@pytest.mark.parametrize("tracing", [False, True])
def test_frozen_setup_needs_no_wheel_and_checks_backup_before_migration(
    tmp_path: Path, backup_fails: bool, tracing: bool
):
    powershell = shutil.which("powershell")
    if not powershell:
        pytest.skip("Windows PowerShell required")
    backend = tmp_path / "backend"
    backend.mkdir()
    setup = tmp_path / "setup"
    setup.mkdir()
    calls = tmp_path / "calls.txt"
    harness = tmp_path / "postinstall-test.ps1"
    harness.write_text(
        r"""
Import-Module Microsoft.PowerShell.Utility
Add-Type -OutputType ConsoleApplication -OutputAssembly $env:TEST_EXE -TypeDefinition @'
using System;
using System.IO;
public class FakeCos {
    public static int Main(string[] args) {
        string call = string.Join(" ", args);
        File.AppendAllText(Environment.GetEnvironmentVariable("TEST_CALLS"), call + "\n");
        return call == "internal install-backup" &&
            Environment.GetEnvironmentVariable("TEST_BACKUP_FAIL") == "1" ? 1 : 0;
    }
}
'@
Copy-Item $env:TEST_EXE (Join-Path $env:TEST_BACKEND 'cosw.exe')
function Get-CimInstance { param($ClassName); [pscustomobject]@{Name='Ryzen AI fixture'} }
& $env:TEST_INSTALLER -Package $env:TEST_SETUP -FrozenRuntime $env:TEST_BACKEND `
    -Root $env:TEST_DATA -SkipApp -SkipService
""",
        encoding="utf-8",
    )
    result = subprocess.run(
        [powershell, "-NoProfile", "-NonInteractive", "-File", str(harness)],
        env={
            **os.environ,
            "TEST_EXE": str(backend / "cos.exe"),
            "TEST_BACKEND": str(backend),
            "TEST_SETUP": str(setup),
            "TEST_INSTALLER": str(INSTALL),
            "TEST_DATA": str(tmp_path / "data"),
            "TEST_CALLS": str(calls),
            "TEST_BACKUP_FAIL": "1" if backup_fails else "0",
            "COS_VERBOSE": "2" if tracing else "0",
        },
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert calls.exists(), result.stdout + result.stderr
    commands = calls.read_text().splitlines()
    logs = list((tmp_path / "data/logs").glob("install-*.log"))
    if tracing:
        assert len(logs) == 1 and logs[0].name.startswith("install-trace-")
    else:
        assert logs == []
    assert commands[:2] == ["version", "internal install-backup"]
    if backup_fails:
        assert commands == ["version", "internal install-backup"]
        assert result.returncode != 0
        assert "Database backup failed" in result.stderr
    else:
        assert result.returncode == 0, result.stdout + result.stderr
        assert commands.index("internal install-backup") < commands.index("db migrate")
        assert "lemonade bootstrap" in commands
        assert commands[-1] == "doctor"
