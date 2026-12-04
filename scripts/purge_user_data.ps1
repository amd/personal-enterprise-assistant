# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

# Removes every trace of Chief of Staff from this machine: its whole data directory (database,
# chat history, logs, caches, vault, runtime, embedded Lemonade), the logon task, its credentials
# and the desktop shell's WebView state. A system-wide Lemonade install and its settings stay.
param([switch]$Force)
$ErrorActionPreference = "Stop"

$dataDir = if ($env:COS_DATA_DIR) { $env:COS_DATA_DIR } else { Join-Path $env:LOCALAPPDATA "ChiefOfStaff" }
$dirs = @(
    $dataDir,
    (Join-Path $env:LOCALAPPDATA "com.amd.chiefofstaff"),
    (Join-Path $env:APPDATA "com.amd.chiefofstaff")
)
# keyring stores a target as the service name, or "key@service" once a second key exists.
$credTargets = cmdkey /list | ForEach-Object {
    if ($_ -match 'target=(.*\bChiefOfStaff)\s*$') { $Matches[1] }
} | Sort-Object -Unique

Write-Host "This permanently deletes:"
$dirs | ForEach-Object { Write-Host "  $_" }
Write-Host "  the ChiefOfStaff logon task"
Write-Host "  $(@($credTargets).Count) Credential Manager entr(y/ies) for ChiefOfStaff"
if (-not $Force) {
    if ((Read-Host "Type 'purge' to continue") -ne "purge") { Write-Host "Aborted."; return }
}

try { schtasks /End /TN ChiefOfStaff 2>&1 | Out-Null } catch { }
try { schtasks /Delete /TN ChiefOfStaff /F 2>&1 | Out-Null } catch { }

# Open handles would block deletion. A Lemonade running from outside $dataDir is not ours.
Get-CimInstance Win32_Process |
    Where-Object {
        $_.ProcessId -ne $PID -and (
            ($_.ExecutablePath -and $_.ExecutablePath.StartsWith($dataDir, [StringComparison]::OrdinalIgnoreCase)) -or
            ($_.Name -notmatch '^lemon|^llama' -and (
                $_.Name -in @("cos.exe", "cosw.exe") -or
                ($_.ExecutablePath -and $_.ExecutablePath -match 'Chief of Staff|chief-of-staff\\desktop') -or
                ($_.CommandLine -and $_.CommandLine -match 'chief_of_staff')
            ))
        )
    } |
    ForEach-Object {
        Write-Host "Stopping $($_.Name) (PID $($_.ProcessId))"
        Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue
    }

foreach ($dir in $dirs) {
    if (Test-Path $dir) { Write-Host "Removing $dir"; Remove-Item $dir -Recurse -Force }
}
foreach ($target in $credTargets) {
    Write-Host "Removing credential $target"
    cmdkey "/delete:$target" | Out-Null
}

Write-Host "Done."
