# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

[CmdletBinding()]
param([Parameter(Mandatory=$true)][string]$Output)
$ErrorActionPreference = 'Stop'
$compiler = Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
if (-not (Test-Path -LiteralPath $compiler)) { throw 'The Windows .NET Framework C# compiler is required on the build machine.' }
$source = Join-Path $PSScriptRoot 'msi-actions.cs'
$lifecycle = Join-Path $PSScriptRoot 'lifecycle.ps1'
$msiLifecycle = Join-Path $PSScriptRoot 'msi-lifecycle.ps1'
& $compiler /nologo /target:winexe /platform:x64 "/out:$Output" `
    "/resource:$lifecycle,CosLifecycle" "/resource:$msiLifecycle,CosMsiLifecycle" $source
if ($LASTEXITCODE -ne 0) { throw 'MSI lifecycle helper compilation failed.' }
$preflight = Join-Path (Split-Path -Parent $Output) 'CosMsiPreflight.dll'
& rustc --edition 2021 --crate-type cdylib -C opt-level=2 -C target-feature=+crt-static `
    (Join-Path $PSScriptRoot 'msi-preflight.rs') -o $preflight
if ($LASTEXITCODE -ne 0) { throw 'MSI preflight DLL compilation failed.' }
