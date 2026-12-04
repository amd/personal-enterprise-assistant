# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

# Stops what start.ps1 started for this worktree; other worktrees' instances are left alone.
# Safe to run at any time, including when nothing is up -- it is the Tasks window's stop button.
$ErrorActionPreference = "Stop"
$root = $PSScriptRoot
$desktop = Join-Path $root "desktop"

$apiTs = Get-Content (Join-Path $desktop "src\lib\api.ts") -Raw
if ($apiTs -notmatch 'BASE_URL\s*=\s*"http://127\.0\.0\.1:(\d+)"') { throw "Could not read BASE_URL port from desktop/src/lib/api.ts" }
$apiPort = [int]$Matches[1]

$viteTs = Get-Content (Join-Path $desktop "vite.config.ts") -Raw
if ($viteTs -notmatch 'server:\s*\{\s*port:\s*(\d+)') { throw "Could not read server.port from desktop/vite.config.ts" }
$vitePort = [int]$Matches[1]

$pids = @()
$pids += Get-NetTCPConnection -LocalPort $apiPort, $vitePort -State Listen -ErrorAction SilentlyContinue |
    Select-Object -ExpandProperty OwningProcess
# Matched by path, since desktop.exe from every worktree looks identical in tasklist.
$pids += Get-CimInstance Win32_Process |
    Where-Object { $_.ExecutablePath -and $_.ExecutablePath.StartsWith($root, [StringComparison]::OrdinalIgnoreCase) } |
    Select-Object -ExpandProperty ProcessId

# Lemonade is stopped only when start.ps1 spawned it and recorded the pid. lemond holds a named
# Windows mutex, so an instance on our port that we did not start is somebody else's (a user
# install, or another worktree) -- killing it by port would take down their session. The bundle
# also lives in the main checkout, outside $root, so the path match above cannot reach it.
$lemonadePidFile = Join-Path $root ".run\lemonade.pid"
if (Test-Path $lemonadePidFile) {
    $lemonadePid = [int](Get-Content $lemonadePidFile -Raw).Trim()
    if (Get-Process -Id $lemonadePid -ErrorAction SilentlyContinue) { $pids += $lemonadePid }
    Remove-Item $lemonadePidFile -ErrorAction SilentlyContinue
}

$pids = $pids | Where-Object { $_ -and $_ -ne $PID } | Sort-Object -Unique

if (-not $pids) {
    Write-Host "Nothing running for this worktree (ports $apiPort, $vitePort)."
    return
}

foreach ($p in $pids) {
    $proc = Get-Process -Id $p -ErrorAction SilentlyContinue
    # Killing a parent with /T takes its children with it, so by the time the loop reaches one of
    # those the pid is already gone -- normal, not a failure. taskkill's complaint about it must
    # go to $null rather than through `2>&1 |`: merged into the pipeline it becomes an error
    # record, and $ErrorActionPreference = "Stop" then aborts the loop with processes still up.
    if (-not $proc) { continue }
    Write-Host "Stopping $($proc.ProcessName) (PID $p)"
    & taskkill.exe /PID $p /T /F 2>$null | Out-Null
}
