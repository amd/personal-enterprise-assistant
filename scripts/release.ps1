# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

<#
.SYNOPSIS
    Build and publish the MSI and Tauri update feed.
.DESCRIPTION
    Uses git's stored publishing credential, never a credential embedded in the app.
    Creates a draft, uploads all assets and latest.json, then publishes last.
    -Draft leaves the completed release for manual publication. Failed uploads leave
    an unpublished draft for inspection; reruns refuse an existing tag/release.
.EXAMPLE
    .\scripts\release.ps1 -LemonadeArchive C:\packages\lemonade-embeddable-2026.43.3-windows-x64.zip -Draft
.EXAMPLE
    .\scripts\release.ps1 -SkipBuild -Draft
#>
[CmdletBinding()]
param(
    [string]$Version,
    [string]$LemonadeArchive,
    [string]$Python,
    [switch]$Draft,
    [switch]$Prerelease,
    [switch]$SkipBuild,
    [switch]$AllowDirty
)
$ErrorActionPreference = 'Stop'
$repo = Split-Path -Parent $PSScriptRoot
$dist = Join-Path $repo 'dist'
if (-not $Python) { $Python = Join-Path $repo '.venv\Scripts\python.exe' }
if (-not (Test-Path -LiteralPath $Python)) { throw 'Install the build environment first; see docs/releasing.md.' }
$sourceVersion = (Select-String -Path (Join-Path $repo 'pyproject.toml') -Pattern '^version = "(.+)"' |
    Select-Object -First 1).Matches[0].Groups[1].Value
if (-not $Version) { $Version = $sourceVersion }
if ($Version -ne $sourceVersion) { throw 'Release version must match pyproject.toml.' }
if ($Version -match '-') { $Prerelease = $true }
$tag = "v$Version"

Push-Location $repo
try {
    $remote = git remote get-url origin
    if ($LASTEXITCODE -ne 0 -or $remote -notmatch '^https://([^/]+)/([^/]+)/(.+?)(\.git)?$') {
        throw 'The origin must be an HTTPS GitHub repository.'
    }
    $apiHost = $Matches[1]; $owner = $Matches[2]; $name = $Matches[3]
    $api = if ($apiHost -eq 'github.com') { 'https://api.github.com' } else { "https://$apiHost/api/v3" }
    Write-Host "Release target: $apiHost/$owner/$name ($tag)"
    $dirty = git status --porcelain
    if ($dirty -and -not $AllowDirty) { throw 'Commit changes before publishing, or explicitly use -AllowDirty.' }
    $commit = (git rev-parse HEAD).Trim()
    if (git tag --list $tag) { throw "Tag $tag already exists. Do not move a published tag." }
    $fill = "protocol=https`nhost=$apiHost`n`n" | git credential fill
    $token = ($fill | Where-Object { $_ -like 'password=*' }) -replace '^password=', ''
    if (-not $token) { throw "No stored publishing credential for $apiHost." }
    $headers = @{
        Authorization = "Bearer $token"
        Accept = 'application/vnd.github+json'
        'User-Agent' = 'chief-of-staff-release'
    }
    $check = Invoke-RestMethod -Uri "$api/repos/$owner/$name" -Headers $headers
    if (-not $check.permissions.push) { throw 'The publishing credential cannot push to this repository.' }
    $existing = Invoke-RestMethod -Uri "$api/repos/$owner/$name/releases" -Headers $headers
    if ($existing | Where-Object { $_.tag_name -eq $tag }) { throw "Release $tag already exists." }

    if (-not $SkipBuild) {
        if (-not $LemonadeArchive) { throw '-LemonadeArchive is required when building.' }
        & $Python (Join-Path $PSScriptRoot 'build_installer.py') --lemonade-archive $LemonadeArchive
        if ($LASTEXITCODE -ne 0) { throw 'Installer build failed; nothing was published.' }
    }
    git diff --quiet HEAD -- THIRD_PARTY_NOTICES.html
    if ($LASTEXITCODE -ne 0) { throw 'Commit the generated THIRD_PARTY_NOTICES.html before tagging the release.' }
    $msiInstallers = @(Get-ChildItem -LiteralPath $dist -Filter "*_${Version}_x64_*.msi")
    if ($msiInstallers.Count -ne 1) { throw "Expected one complete MSI for $Version in dist/." }
    $msi = $msiInstallers[0]
    $msiSignature = Get-Item -LiteralPath ($msi.FullName + '.sig')
    # Validate the feed before creating a tag or release, then replace its URL
    # with GitHub's returned asset URL after upload.
    $feed = Join-Path $dist 'latest.json'
    $expectedMsiUrl = "https://$apiHost/$owner/$name/releases/download/$tag/$([uri]::EscapeDataString($msi.Name))"
    & $Python (Join-Path $PSScriptRoot 'release_manifest.py') --version $Version `
        --url $expectedMsiUrl --signature $msiSignature.FullName --output $feed
    if ($LASTEXITCODE -ne 0) { throw 'Invalid update manifest; nothing was published.' }
    # Upload only the user downloads. Signatures are embedded in latest.json.
    $assets = @($msi)

    git tag -a $tag -m "Chief of Staff $Version"
    if ($LASTEXITCODE -ne 0) { throw 'Could not create release tag.' }
    git push origin $tag
    if ($LASTEXITCODE -ne 0) { throw 'Could not push release tag.' }
    $body = @"
Download **$($msi.Name)**, double-click it, and follow setup. It includes the complete app; no Python, Node, Rust, ZIP extraction, or terminal is required.

Setup closes Chief of Staff and replaces a default per-user 0.1.30 PREVIEW EXE installation automatically. Setup keeps your data unless you select **Clear existing app data and settings**. Keys and sign-ins are preserved.

The installer includes the backend and Lemonade. Sign in and enter your personal AMD gateway key in the app. Future updates are checked automatically and installed when you choose **Install and restart**.

Windows certificate signing is not enabled; Windows may show an unknown publisher or SmartScreen warning. Requires Windows 11 and access to AMD's network. Built from ``$commit``.
"@
    $payload = @{
        tag_name=$tag; target_commitish=$commit; name="Chief of Staff $Version"
        body=$body; draft=$true; prerelease=[bool]$Prerelease
    } | ConvertTo-Json
    $release = Invoke-RestMethod -Uri "$api/repos/$owner/$name/releases" -Headers $headers `
        -Method Post -Body $payload -ContentType 'application/json'
    $uploadBase = $release.upload_url -replace '\{.*\}$', ''
    foreach ($asset in $assets) {
        $uri = "${uploadBase}?name=$([uri]::EscapeDataString($asset.Name))"
        $uploaded = Invoke-RestMethod -Uri $uri -Headers $headers -Method Post `
            -InFile $asset.FullName -ContentType 'application/octet-stream'
        # Draft download URLs can contain an ephemeral `untagged-*` tag. Use
        # the permanent tag and GitHub's normalized asset name for the feed.
        if ($asset.FullName -eq $msi.FullName) {
            if (-not $uploaded.name) { throw 'GitHub did not return the uploaded asset name; release remains draft.' }
            $permanentUrl = "https://$apiHost/$owner/$name/releases/download/$tag/$([uri]::EscapeDataString($uploaded.name))"
            if ($asset.FullName -eq $msi.FullName) { $msiUrl = $permanentUrl }
        }
        Write-Host "Uploaded $($asset.Name)"
    }
    if (-not $msiUrl) { throw 'GitHub did not return an MSI download URL; release remains draft.' }
    & $Python (Join-Path $PSScriptRoot 'release_manifest.py') --version $Version `
        --url $msiUrl --signature $msiSignature.FullName --output $feed
    if ($LASTEXITCODE -ne 0) { throw 'Could not generate update feed; release remains draft.' }
    $uri = "${uploadBase}?name=latest.json"
    Invoke-RestMethod -Uri $uri -Headers $headers -Method Post -InFile $feed `
        -ContentType 'application/json' | Out-Null
    if (-not $Draft) {
        Invoke-RestMethod -Uri "$api/repos/$owner/$name/releases/$($release.id)" -Headers $headers `
            -Method Patch -Body (@{draft=$false} | ConvertTo-Json) -ContentType 'application/json' | Out-Null
    }
    Write-Host "$($release.html_url)$(if ($Draft) { ' (draft)' })"
} finally { Pop-Location }
