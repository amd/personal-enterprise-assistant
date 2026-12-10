# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

<# Stop only this installation's processes before replacing/removing files.
   This script runs from the installer's temporary directory, never from the backend
   directory whose DLLs are about to be replaced. User data is never deleted. #>
[CmdletBinding()]
param(
    [Parameter(Mandatory=$true)][string]$InstallDir,
    [ValidateSet('prepare', 'uninstall')][string]$Stage = 'prepare',
    [switch]$VerifiedLegacyDesktop
)
$ErrorActionPreference = 'Stop'
$installRoot = [IO.Path]::GetFullPath($InstallDir).TrimEnd('\')
if ($installRoot -eq [IO.Path]::GetPathRoot($installRoot).TrimEnd('\')) {
    throw 'An installation directory must not be a drive root.'
}
$backend = Join-Path $installRoot 'backend'
$legacy = Join-Path $env:LOCALAPPDATA 'ChiefOfStaff\runtime'
$bundle = Join-Path $env:LOCALAPPDATA 'ChiefOfStaff\lemonade'
$registration = Get-ItemProperty -LiteralPath 'HKCU:\Software\AMD\ChiefOfStaff\Installer' -ErrorAction SilentlyContinue
$registeredRoot = $registration -and $registration.InstallDir -and (
    [IO.Path]::GetFullPath($registration.InstallDir).TrimEnd('\') -eq $installRoot)

# Inspect the task command before changing a task with this shared legacy name.
# Development worktrees and another user's task must not be touched.
$task = Get-ScheduledTask -TaskName ChiefOfStaff -ErrorAction SilentlyContinue
$ownedTask = $false
if ($task) {
    foreach ($action in $task.Actions) {
        foreach ($prefix in @($backend, $legacy)) {
            if ($action.Execute -and $action.Execute.Trim('"').StartsWith(
                $prefix.TrimEnd('\') + '\', [StringComparison]::OrdinalIgnoreCase)) {
                $ownedTask = $true
            }
        }
    }
}
if ($ownedTask) {
    Stop-ScheduledTask -InputObject $task
    if ($Stage -eq 'uninstall') { Unregister-ScheduledTask -InputObject $task -Confirm:$false }
}

foreach ($process in @(Get-Process -ErrorAction SilentlyContinue)) {
    if (-not $process.Path) { continue }
    $expectedPath = $process.Path
    $ownedProcess = ($registeredRoot -or $VerifiedLegacyDesktop) -and $expectedPath.Equals(
        (Join-Path $installRoot 'desktop.exe'), [StringComparison]::OrdinalIgnoreCase)
    foreach ($prefix in @($backend, $legacy, $bundle)) {
        if ($process.Path.StartsWith($prefix.TrimEnd('\') + '\', [StringComparison]::OrdinalIgnoreCase)) {
            $ownedProcess = $true
        }
    }
    if ($ownedProcess) {
        try {
            # Pin the process handle and refresh its image before termination.
            # Kill() uses that handle; a recycled numeric PID is never a target.
            $null = $process.Handle
            $process.Refresh()
            if ($process.HasExited) { continue }
            if (-not $process.Path.Equals($expectedPath, [StringComparison]::OrdinalIgnoreCase)) {
                throw 'Process identity changed during installation cleanup.'
            }
            $process.Kill()
            if (-not $process.WaitForExit(15000)) { throw 'Process did not exit within 15 seconds.' }
        } catch {
            if (-not $process.HasExited) { throw }
        }
    }
}
