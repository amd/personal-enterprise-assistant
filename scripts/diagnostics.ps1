# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

<#
.SYNOPSIS
    Launch with local diagnostics, trace an installation, or collect a support ZIP.
.DESCRIPTION
    No admin rights, downloads, uploads, environment persistence or automatic sync.
    Close the app and stop its backend before Start. Collect works without either.
#>
[CmdletBinding()]
param(
    [ValidateSet('Start', 'Install', 'Collect')]
    [string]$Action = 'Collect',
    [string]$Root,
    [string]$Package,
    [string]$AppExe,
    [string]$OutputDirectory = $PSScriptRoot,
    [switch]$IncludeServiceLog
)
$ErrorActionPreference = 'Stop'
if (-not $Root) {
    $Root = $env:COS_DATA_DIR
    if (-not $Root) { $Root = Join-Path $env:LOCALAPPDATA 'ChiefOfStaff' }
}
$Root = [IO.Path]::GetFullPath($Root)
$logs = Join-Path $Root 'logs'

function Start-SupportTranscript([string]$Prefix) {
    New-Item -ItemType Directory -Path $logs -Force | Out-Null
    Get-ChildItem $logs -Filter "$Prefix-trace-*.log" |
        Sort-Object LastWriteTimeUtc -Descending | Select-Object -Skip 4 | Remove-Item -Force
    $path = Join-Path $logs ("{0}-trace-{1:yyyyMMdd-HHmmss}-{2}.log" -f $Prefix, (Get-Date), $PID)
    Start-Transcript -Path $path -Force | Out-Null
    return $path
}

if ($Action -eq 'Install') {
    if (-not $Package) { $Package = $PSScriptRoot }
    $installer = Join-Path $Package 'install.ps1'
    if (-not (Test-Path -LiteralPath $installer)) { throw "No install.ps1 in $Package. Pass -Package pointing to the extracted preview." }
    $path = Start-SupportTranscript 'install'
    $previousVerbose = $env:COS_VERBOSE
    $previousRoot = $env:COS_DATA_DIR
    $env:COS_VERBOSE = '2'
    $env:COS_DATA_DIR = $Root
    try {
        # A child shell also captures parse errors and early failures in older installers.
        $previousEap = $ErrorActionPreference
        $ErrorActionPreference = 'Continue'
        try {
            & powershell.exe -NoProfile -ExecutionPolicy Bypass -File $installer -Root $Root 2>&1 |
                ForEach-Object { Write-Host $_ }
            $installerExit = $LASTEXITCODE
        } finally { $ErrorActionPreference = $previousEap }
        if ($installerExit -ne 0) { throw "Installer exited with $installerExit. See $path" }
    } finally {
        Stop-Transcript | Out-Null
        $env:COS_VERBOSE = $previousVerbose
        $env:COS_DATA_DIR = $previousRoot
    }
    return
}

if ($Action -eq 'Start') {
    $path = Start-SupportTranscript 'launcher'
    $previousVerbose = $env:COS_VERBOSE
    $previousRoot = $env:COS_DATA_DIR
    try {
        Write-Host "Diagnostic launch at $([DateTime]::UtcNow.ToString('o')); transcript: $path"
        $port = 8765
        if ($env:COS_API_PORT) { $port = [int]$env:COS_API_PORT }
        $client = [Net.Sockets.TcpClient]::new()
        try {
            $connect = $client.ConnectAsync('127.0.0.1', $port)
            try { $listening = $connect.Wait(1000) -and $client.Connected } catch { $listening = $false }
        } finally { $client.Dispose() }
        if ($listening) {
            throw "A backend is already listening on $port; it will not inherit COS_VERBOSE. Close the app and stop your ChiefOfStaff logon task/backend, then retry. No processes were stopped."
        }
        if (-not $AppExe) {
            $shell = New-Object -ComObject WScript.Shell
            $menus = @(
                (Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs'),
                (Join-Path $env:ProgramData 'Microsoft\Windows\Start Menu\Programs')
            )
            foreach ($pattern in 'Personal Enterprise Assistant*.lnk', '*Chief*Staff*.lnk') {
                $shortcut = Get-ChildItem $menus -Filter $pattern -Recurse -File -ErrorAction SilentlyContinue |
                    Select-Object -First 1
                if ($shortcut) {
                    $AppExe = $shell.CreateShortcut($shortcut.FullName).TargetPath
                    if ($AppExe -and (Test-Path -LiteralPath $AppExe -PathType Leaf)) { break }
                }
            }
        }
        if (-not $AppExe -or -not (Test-Path -LiteralPath $AppExe -PathType Leaf)) {
            throw "Could not locate the installed app. Pass -AppExe with the full path to its .exe."
        }
        $env:COS_VERBOSE = '2'
        $env:COS_DATA_DIR = $Root
        $process = Start-Process -FilePath $AppExe -PassThru
        Write-Host "Started app PID $($process.Id) with COS_VERBOSE=2."
        Write-Host "App version: $((Get-Item -LiteralPath $AppExe).VersionInfo.ProductVersion)"
        Write-Host 'Checking for an API response for up to 45 seconds...'
        $ready = $false
        $timer = [Diagnostics.Stopwatch]::StartNew()
        while ($timer.Elapsed.TotalSeconds -lt 45) {
            $process.Refresh()
            if ($process.HasExited) {
                Write-Warning "App exited with code $($process.ExitCode)."
                break
            }
            try {
                $response = Invoke-WebRequest "http://127.0.0.1:$port/health" -UseBasicParsing -TimeoutSec 2
                Write-Host "API health HTTP $($response.StatusCode) after $([int]$timer.Elapsed.TotalSeconds)s."
                $ready = $response.StatusCode -eq 200
                if ($ready) { break }
            } catch {
                Write-Host "API not ready at $([int]$timer.Elapsed.TotalSeconds)s ($($_.Exception.GetType().Name))."
            }
            Start-Sleep -Seconds 1
        }
        if (-not $ready) { Write-Warning 'No API health confirmation. Collect logs even if the app is blank.' }
        Write-Host 'Reproduce the problem (start a sync yourself if needed), then run Collect-Logs.cmd.'
        Write-Host 'This does not turn diagnostics on for an app that was already running.'
    } catch {
        Write-Host "Diagnostic launch failed: $_"
        throw
    } finally {
        $env:COS_VERBOSE = $previousVerbose
        $env:COS_DATA_DIR = $previousRoot
        Stop-Transcript | Out-Null
    }
    return
}

New-Item -ItemType Directory -Path $OutputDirectory -Force | Out-Null
$OutputDirectory = [IO.Path]::GetFullPath($OutputDirectory)
$id = [Guid]::NewGuid().ToString('N')
$staging = Join-Path ([IO.Path]::GetTempPath()) "ChiefOfStaff-support-$id"
New-Item -ItemType Directory -Path $staging | Out-Null
$zip = Join-Path $OutputDirectory ("ChiefOfStaff-support-{0:yyyyMMdd-HHmmss}-{1}.zip" -f (Get-Date), $id.Substring(0, 8))

function Protect-LogText([string]$Text) {
    if ($env:USERPROFILE) { $Text = $Text.Replace($env:USERPROFILE, '<USERPROFILE>') }
    $Text = $Text -replace '(?i)Bearer\s+[A-Za-z0-9._~+/\-=]+', 'Bearer <REDACTED>'
    $Text = $Text -replace '(?i)((?:api[_-]?key|access[_-]?token|refresh[_-]?token|password|authorization|Ocp-Apim-Subscription-Key)["'']?\s*[:=]\s*["'']?)[^\s"'',;]+', '$1<REDACTED>'
    $Text = $Text -replace '(?<![A-Za-z0-9._%+\-])[A-Za-z0-9._%+\-]{1,64}@[A-Za-z0-9.\-]{1,253}\.[A-Za-z]{2,63}', '<EMAIL>'
    return $Text
}

try {
    $manifest = [ordered]@{
        collectedUtc = [DateTime]::UtcNow.ToString('o')
        windows = [Environment]::OSVersion.VersionString
        architecture = [Runtime.InteropServices.RuntimeInformation]::OSArchitecture.ToString()
        powershell = $PSVersionTable.PSVersion.ToString()
        diagnosticBuildRequired = 'Deep tracing requires a preview built with diagnostics support.'
        limits = 'Newest 20 allowlisted files; final 2 MiB of each. No database, vault, settings or environment dump.'
        serviceLogIncluded = [bool]$IncludeServiceLog
        runtimeVersion = $null
        files = @()
    }
    $metadata = Get-ChildItem (Join-Path $Root 'runtime\Lib\site-packages') -Filter 'chief_of_staff-*.dist-info' -Directory -ErrorAction SilentlyContinue
    $manifest.runtimeVersion = @($metadata | ForEach-Object {
        $versionFile = Join-Path $_.FullName 'METADATA'
        if (Test-Path -LiteralPath $versionFile) {
            (Select-String -LiteralPath $versionFile -Pattern '^Version: ([0-9A-Za-z.+-]+)$').Matches |
                ForEach-Object { $_.Groups[1].Value }
        }
    })
    $files = @(Get-ChildItem -LiteralPath $logs -File -ErrorAction SilentlyContinue |
        Where-Object {
            -not ($_.Attributes -band [IO.FileAttributes]::ReparsePoint) -and (
                $_.Name -match '^(diagnostics-\d+|desktop-\d+)\.log(\.1)?$' -or
                $_.Name -match '^install-(trace-)?[\d-]+\.log$' -or
                $_.Name -match '^launcher-trace-[\d-]+\.log$' -or
                ($IncludeServiceLog -and $_.Name -match '^cos\.log(\.[1-4])?$')
            )
        } | Sort-Object LastWriteTimeUtc -Descending | Select-Object -First 20)
    foreach ($file in $files) {
        # Read shared and bounded, even while the app writes or rotates a log.
        $share = [IO.FileShare]::ReadWrite -bor [IO.FileShare]::Delete
        try {
            $stream = [IO.File]::Open($file.FullName, [IO.FileMode]::Open, [IO.FileAccess]::Read, $share)
        } catch [IO.FileNotFoundException] {
            $manifest.files += @{ name = $file.Name; skipped = 'rotated_before_read' }
            Write-Warning "Log rotated before it could be read: $($file.Name)"
            continue
        }
        try {
            $length = [int][Math]::Min($stream.Length, 2MB)
            $truncated = $stream.Length -gt $length
            [void]$stream.Seek(-$length, [IO.SeekOrigin]::End)
            $bytes = New-Object byte[] $length
            $read = 0
            while ($read -lt $length) {
                $n = $stream.Read($bytes, $read, $length - $read)
                if ($n -eq 0) { break }
                $read += $n
            }
            $text = [Text.Encoding]::UTF8.GetString($bytes, 0, $read)
            Protect-LogText $text | Set-Content -LiteralPath (Join-Path $staging $file.Name) -Encoding UTF8
            $manifest.files += @{ name = $file.Name; truncated = $truncated; bytesRead = $read }
        } finally { $stream.Dispose() }
    }
    if ($files.Count -eq 0) { Write-Warning 'No supported logs found. Reproduce with Start-Diagnostics.cmd, or trace an install first.' }
    $manifest | ConvertTo-Json -Depth 5 | Set-Content (Join-Path $staging 'manifest.json') -Encoding UTF8
    Compress-Archive -Path (Join-Path $staging '*') -DestinationPath $zip
    Write-Host "Support ZIP: $zip"
    Write-Warning 'Review the ZIP before sharing internally. Redaction is best-effort, especially installer/service logs. Nothing was uploaded.'
} finally {
    # Only the unique staging directory created above; never a supplied data directory.
    Remove-Item -LiteralPath $staging -Recurse -Force
}
