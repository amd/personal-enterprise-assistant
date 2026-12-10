# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Round-trip the real helper's arguments through Windows' command-line parser."""

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def test_msi_helper_preserves_paths_without_shell_interpretation(tmp_path: Path):
    powershell = shutil.which("powershell")
    if not powershell:
        pytest.skip("Windows PowerShell required")
    script = tmp_path / "quote-test.ps1"
    script.write_text(
        r"""
Import-Module Microsoft.PowerShell.Utility
Add-Type -Path $env:TEST_SOURCE -ReferencedAssemblies System.Windows.Forms -ErrorAction Stop
Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
public static class NativeArgs {
    [DllImport("shell32.dll", SetLastError=true, CharSet=CharSet.Unicode)]
    private static extern IntPtr CommandLineToArgvW(string command, out int count);
    [DllImport("kernel32.dll")]
    private static extern IntPtr LocalFree(IntPtr memory);
    public static string[] Parse(string command) {
        int count; IntPtr memory = CommandLineToArgvW(command, out count);
        if (memory == IntPtr.Zero) throw new Exception("Command-line parse failed");
        try {
            string[] result = new string[count - 1];
            for (int i=1; i<count; i++) {
                result[i-1] = Marshal.PtrToStringUni(Marshal.ReadIntPtr(memory, i*IntPtr.Size));
            }
            return result;
        } finally { LocalFree(memory); }
    }
}
'@
$results = @()
foreach ($value in ($env:TEST_VALUES | ConvertFrom-Json)) {
    $results += ,([NativeArgs]::Parse('program.exe ' + [CosMsiActions]::QuoteArgument($value)))
}
$command = [CosMsiActions]::PowerShellArguments(
    $env:TEST_SCRIPT_PATH, $env:TEST_ROOT, 'configure', '11111111-1111-1111-1111-111111111111')
$parsed = @{ quoted=$results; configure=[NativeArgs]::Parse('powershell.exe ' + $command) }
$parsed | ConvertTo-Json -Depth 6 -Compress
""",
        encoding="utf-8",
    )
    values = ["", "normal", "two words", 'a"b', "C:\\trailing\\", "C:\\O'Connor & $name\\工具\\"]
    root = "C:\\O'Connor & Tools\\工具"
    script_path = "C:\\script folder\\install.ps1"
    result = subprocess.run(
        [powershell, "-NoProfile", "-NonInteractive", "-File", str(script)],
        env={
            **os.environ,
            "TEST_SOURCE": str(ROOT / "packaging/msi-actions.cs"),
            "TEST_VALUES": json.dumps(values),
            "TEST_ROOT": root,
            "TEST_SCRIPT_PATH": script_path,
        },
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    parsed = json.loads(result.stdout)
    assert parsed["quoted"] == [[value] for value in values]
    assert parsed["configure"] == [
        "-NoProfile",
        "-NonInteractive",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        script_path,
        "-InstallDir",
        root,
        "-Stage",
        "configure",
        "-Transaction",
        "11111111-1111-1111-1111-111111111111",
    ]
