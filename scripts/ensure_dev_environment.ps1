# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

$ErrorActionPreference = 'Stop'

# Does this checkout have an environment that matches its own pyproject.toml?
#
# "Does a venv exist" was the test, and it is the wrong one. The failure it
# allows is quiet and expensive: a branch adds a dependency, a reviewer who
# already has a venv checks it out, and the editable install hands them the
# branch's *code* against the previous branch's *packages*. Nothing errors at
# startup, because the imports that need the new package are lazy.
#
# That happened. Four extraction packages were added, a reviewer's venv predated
# them, and every Office and PDF document indexed as a title with no text --
# through a sync that reported success, against an app that reported healthy.
#
# So the test is the file that declares the dependencies, against a stamp
# written when they were last installed. Cheap: one `Get-Item` on the common
# path, where the old check cost two `Test-Path`.

$root = Split-Path -Parent $PSScriptRoot
$venv = Join-Path $root '.venv'
$python = Join-Path $venv 'Scripts\python.exe'
$cos = Join-Path $venv 'Scripts\cos.exe'
$pyproject = Join-Path $root 'pyproject.toml'
# Inside the venv, so deleting the venv cannot leave a stamp claiming its
# contents are current.
$stamp = Join-Path $venv '.dependencies-installed'

$usable = (Test-Path $python) -and (Test-Path $cos)
$current = (Test-Path $stamp) -and
           ((Get-Item $stamp).LastWriteTimeUtc -ge (Get-Item $pyproject).LastWriteTimeUtc)

if ($usable -and $current) {
    exit 0
}

# uv when present (as install.ps1 already requires); pip keeps a uv-less machine working.
$uv = Get-Command uv -ErrorAction SilentlyContinue

if (-not (Test-Path $python)) {
    if ($uv) {
        & $uv.Source venv --seed --python 3.12 $venv
    }
    else {
        $basePython = Get-Command python -ErrorAction SilentlyContinue
        if (-not $basePython) {
            throw 'Python 3.12 or newer (or uv) is required to create the project environment.'
        }
        & $basePython.Source -m venv $venv
    }
    if ($LASTEXITCODE -ne 0) {
        exit $LASTEXITCODE
    }
}
elseif ($usable) {
    # The reinstall path, and worth a line of output: it runs for every dev
    # with an existing venv the first time they pick up a branch that moved
    # pyproject.toml, and an unexplained minute of pip looks like a hang.
    Write-Host 'pyproject.toml is newer than the last install -- re-resolving dependencies.'
}

if ($uv) {
    & $uv.Source pip install --python $python -e "${root}[dev]"
}
else {
    & $python -m pip install -e "${root}[dev]"
}
if ($LASTEXITCODE -ne 0) {
    exit $LASTEXITCODE
}

# Last, and only on success: a stamp written beside a failed install would
# claim the very state the next run needs to go and fix.
Set-Content -Path $stamp -Value (Get-Date -Format 'o') -Encoding utf8
