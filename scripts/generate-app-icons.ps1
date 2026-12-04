# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

# Run after npm ci in desktop/. SVG files are the editable source of truth.
$ErrorActionPreference = 'Stop'
$repoRoot = Split-Path $PSScriptRoot -Parent
$brandRoot = Join-Path $repoRoot 'desktop/public/brand'
$cliPath = Join-Path $repoRoot 'desktop/node_modules/@tauri-apps/cli/tauri.js'
$iconRoot = Join-Path $repoRoot 'desktop/src-tauri/icons'
$outputRoot = Join-Path $repoRoot '.dev-win/brand-icons'

if (-not (Test-Path -LiteralPath $cliPath)) {
    throw 'Run npm ci in desktop before generating icons.'
}

# Explicit destinations prevent adding unrelated mobile-platform outputs.
$nativeNames = @(
    '32x32.png', '128x128.png', '128x128@2x.png',
    'icon.png', 'icon.ico', 'icon.icns', 'StoreLogo.png',
    'Square30x30Logo.png', 'Square44x44Logo.png', 'Square71x71Logo.png',
    'Square89x89Logo.png', 'Square107x107Logo.png', 'Square142x142Logo.png',
    'Square150x150Logo.png', 'Square284x284Logo.png', 'Square310x310Logo.png'
)

& node $cliPath icon (Join-Path $brandRoot 'priority-icon.svg') --output $outputRoot
if ($LASTEXITCODE -ne 0) { throw 'Native icon generation failed.' }
foreach ($name in $nativeNames) {
    Copy-Item -LiteralPath (Join-Path $outputRoot $name) -Destination (Join-Path $iconRoot $name)
}

foreach ($variant in @('priority-icon', 'priority-on-light', 'priority-on-dark')) {
    $variantOutput = Join-Path $outputRoot $variant
    & node $cliPath icon (Join-Path $brandRoot "$variant.svg") --output $variantOutput --png 1024
    if ($LASTEXITCODE -ne 0) { throw "PNG generation failed for $variant." }
    Copy-Item -LiteralPath (Join-Path $variantOutput '1024x1024.png') -Destination (Join-Path $brandRoot "$variant.png")
}
