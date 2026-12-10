# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

<#
.SYNOPSIS
    Assemble the preview package a colleague installs from.

.DESCRIPTION
    Produces `dist/ChiefOfStaff-<version>-preview.zip` containing the wheel,
    the desktop installer, `install.ps1` and `install.md`.

    Assembled by a script rather than by hand because the failure mode of
    doing it by hand is a zip that is missing one file, which is only
    discovered by the person it was sent to.

.PARAMETER LemonadeBuild
    A local Lemonade build directory (containing lemond.exe, lemonade.exe and
    resources/). When given, also packages it as an embeddable distribution
    and prints the SHA-256 to configure `lemonade.bundle_sha256` with.

    The preview needs a patched build -- PR 3704 (token telemetry) and PR 3716
    (the CA fix) are not in any public release -- and `Bundle.extract` expects
    the public layout: exactly one top-level directory, flattened on extract.

.PARAMETER SkipBuild
    Reuse the existing wheel and installer instead of rebuilding.

.EXAMPLE
    .\scripts\package.ps1 -LemonadeBuild C:\Users\me\work\lemonade\build\Release
#>
[CmdletBinding()]
param(
    [string]$LemonadeBuild,
    [switch]$SkipBuild
)

$ErrorActionPreference = 'Stop'
$repo = Split-Path -Parent $PSScriptRoot
$dist = Join-Path $repo 'dist'

function Write-Step { param($Text) Write-Host "`n==> $Text" -ForegroundColor Cyan }
function Write-Good { param($Text) Write-Host "    $Text" -ForegroundColor Green }

$version = (Select-String -Path (Join-Path $repo 'pyproject.toml') -Pattern '^version = "(.+)"' |
    Select-Object -First 1).Matches[0].Groups[1].Value
Write-Step "Packaging Chief of Staff $version"

# --------------------------------------------------------------------------
# Build inputs
# --------------------------------------------------------------------------

if (-not $SkipBuild) {
    Write-Step "Building the wheel"
    Push-Location $repo
    try {
        uv build --wheel
        if ($LASTEXITCODE -ne 0) { throw "Wheel build failed (exit $LASTEXITCODE)." }
    } finally { Pop-Location }

    Write-Step "Building the desktop installer"
    Push-Location (Join-Path $repo 'desktop')
    try {
        npm run tauri build
        if ($LASTEXITCODE -ne 0) { throw "Desktop build failed (exit $LASTEXITCODE)." }
    } finally { Pop-Location }
}

$wheel = Get-ChildItem $dist -Filter "chief_of_staff-$version-*.whl" | Select-Object -First 1
if (-not $wheel) { throw "No wheel for $version in $dist. Drop -SkipBuild." }

# Matched on the version, not "the first *-setup.exe". cargo never cleans the
# bundle directory, so every installer ever built is still sitting in it --
# and `Select-Object -First 1` takes the alphabetically lowest, which is the
# *oldest*. v0.1.1 shipped a 0.1.0 installer beside a 0.1.1 wheel that way.
$nsis = Join-Path $repo 'desktop\src-tauri\target\release\bundle\nsis'
$matched = @(Get-ChildItem $nsis -Filter "*_${version}_*-setup.exe" -ErrorAction SilentlyContinue)
if ($matched.Count -eq 0) {
    throw ("No installer for $version in $nsis. Drop -SkipBuild, and check that " +
           "desktop/src-tauri/tauri.conf.json carries the same version as pyproject.toml.")
}
if ($matched.Count -gt 1) {
    throw "Several installers match $version in ${nsis}: $($matched.Name -join ', ')"
}
$installer = $matched[0]

# --------------------------------------------------------------------------
# The patched Lemonade, if one was pointed at
# --------------------------------------------------------------------------

if ($LemonadeBuild) {
    Write-Step "Packaging the Lemonade sidecar"
    foreach ($required in 'lemond.exe', 'lemonade.exe', 'resources') {
        if (-not (Test-Path (Join-Path $LemonadeBuild $required))) {
            throw "$LemonadeBuild has no $required -- that is not a complete build."
        }
    }

    # Build all targets, not just lemond. This has been got wrong before: a
    # stale `lemonade.exe` beside a fresh `lemond.exe` fails on config keys
    # the server itself understands, and nothing about the pair looks wrong.
    $lemondTime = (Get-Item (Join-Path $LemonadeBuild 'lemond.exe')).LastWriteTime
    $cliTime = (Get-Item (Join-Path $LemonadeBuild 'lemonade.exe')).LastWriteTime
    if ([Math]::Abs(($lemondTime - $cliTime).TotalHours) -gt 6) {
        Write-Warning "lemond.exe and lemonade.exe differ by more than 6 hours"
        Write-Warning "  lemond:   $lemondTime"
        Write-Warning "  lemonade: $cliTime"
        Write-Warning "That is the shape of a partial rebuild. Build all targets."
    }

    $lemonadeVersion = (& (Join-Path $LemonadeBuild 'lemonade.exe') --version) -replace '^lemonade version ', ''
    # A dev build reports `2026.42.0~1657.9a237e34`. The tilde is legal in a
    # file name and a nuisance everywhere else -- release asset names, URLs,
    # and the shell quoting of anyone who has to curl it -- so it is flattened
    # for the artifact name only. The unmodified string stays as the version.
    $safeVersion = $lemonadeVersion -replace '[^A-Za-z0-9.\-]', '-'
    $name = "lemonade-embeddable-$safeVersion-amd-patched-windows-x64"
    $staging = Join-Path $dist "_lemonade\$name"
    if (Test-Path (Join-Path $dist '_lemonade')) { Remove-Item (Join-Path $dist '_lemonade') -Recurse -Force }
    New-Item -ItemType Directory -Path $staging -Force | Out-Null

    Copy-Item (Join-Path $LemonadeBuild 'lemond.exe') $staging
    Copy-Item (Join-Path $LemonadeBuild 'lemonade.exe') $staging
    Copy-Item (Join-Path $LemonadeBuild 'resources') $staging -Recurse
    $licence = Join-Path $LemonadeBuild 'LICENSE'
    if (Test-Path $licence) { Copy-Item $licence $staging }

    # Clear *every* prior sidecar zip, not just the one about to be written.
    # A version string that changes between builds otherwise leaves the old
    # artifact in dist/, and anything globbing for one then finds two -- which
    # is how v0.1.0 shipped the same sidecar twice under two spellings.
    Get-ChildItem $dist -Filter 'lemonade-embeddable-*.zip' -ErrorAction SilentlyContinue |
        Remove-Item -Force
    $lemonadeZip = Join-Path $dist "$name.zip"
    Compress-Archive -Path $staging -DestinationPath $lemonadeZip
    Remove-Item (Join-Path $dist '_lemonade') -Recurse -Force

    $digest = (Get-FileHash $lemonadeZip -Algorithm SHA256).Hash.ToLower()
    Write-Good "$(Split-Path -Leaf $lemonadeZip) ($('{0:N1}' -f ((Get-Item $lemonadeZip).Length/1MB)) MB)"
    Write-Host ""
    # Compress-Archive stores modification times, so two runs over identical
    # inputs produce different bytes and a different digest. The digest below
    # describes *this* file: configure it against the asset you actually
    # publish, not one rebuilt afterwards.
    Write-Host "    Host this exact file, then configure (rebuilding changes the digest):" -ForegroundColor White
    Write-Host "      lemonade.bundle_version = $lemonadeVersion" -ForegroundColor Cyan
    Write-Host "      lemonade.bundle_url     = <where you hosted it>" -ForegroundColor Cyan
    Write-Host "      lemonade.bundle_sha256  = $digest" -ForegroundColor Cyan
}

# --------------------------------------------------------------------------
# The package
# --------------------------------------------------------------------------

Write-Step "Assembling the package"
$name = "ChiefOfStaff-$version-preview"
$staging = Join-Path $dist $name
if (Test-Path $staging) { Remove-Item $staging -Recurse -Force }
New-Item -ItemType Directory -Path (Join-Path $staging 'app') -Force | Out-Null
New-Item -ItemType Directory -Path (Join-Path $staging 'wheel') -Force | Out-Null

Copy-Item $wheel.FullName (Join-Path $staging 'wheel')
Copy-Item $installer.FullName (Join-Path $staging 'app')
Copy-Item (Join-Path $PSScriptRoot 'install.ps1') $staging
Copy-Item (Join-Path $repo 'docs\install.md') $staging
foreach ($file in 'diagnostics.ps1', 'Start-Diagnostics.cmd', 'Collect-Logs.cmd', 'Trace-Install.cmd') {
    Copy-Item (Join-Path $PSScriptRoot $file) $staging
}
Copy-Item (Join-Path $repo 'docs\diagnostics.md') $staging

# `install.md` tells the reader to run this, so it has to be in the package.
# It was not: the zip shipped five entries, none of them a script, while the
# document instructed `python scripts/import_gateway_key.py` -- a dead
# reference at the one step the install cannot proceed without. Copied to the
# root rather than a `scripts/` subdirectory, because the whole package is
# four files and a folder nobody needs to navigate.
Copy-Item (Join-Path $PSScriptRoot 'import_gateway_key.py') $staging

# The sidecar travels inside the package. It is 5 MB against a 2 MB payload,
# which buys: no hosted URL to rot, no digest for the user to configure, and
# an install that does not fetch a binary at the one step most likely to meet
# a proxy. It is published as a separate release asset too, for anyone who
# would rather point `lemonade.bundle_url` at it.
$sidecar = Get-ChildItem $dist -Filter 'lemonade-embeddable-*.zip' -ErrorAction SilentlyContinue |
    Select-Object -First 1
if ($sidecar) {
    New-Item -ItemType Directory -Path (Join-Path $staging 'lemonade') -Force | Out-Null
    Copy-Item $sidecar.FullName (Join-Path $staging 'lemonade')
} else {
    Write-Warning "No sidecar in dist/ -- the package will download Lemonade at install time."
    Write-Warning "Pass -LemonadeBuild to include it."
}

$zip = Join-Path $dist "$name.zip"
if (Test-Path $zip) { Remove-Item $zip -Force }
Compress-Archive -Path (Join-Path $staging '*') -DestinationPath $zip
Remove-Item $staging -Recurse -Force

Write-Good "$zip ($('{0:N1}' -f ((Get-Item $zip).Length/1MB)) MB)"
Write-Host ""
Write-Host "Not signed. The recipient sees a SmartScreen warning; install.md says so." -ForegroundColor Yellow
