# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

<#
.SYNOPSIS
    Rehearse a packaged upgrade without starting the app or background service.
.DESCRIPTION
    Uses real old/new wheels and bundled Lemonade executables in a temporary
    installation. Credentials, service registration and running model servers
    are isolated. Does not test desktop installation, sign-in or model inference.
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$OldPackageZip,
    [Parameter(Mandatory = $true)][string]$NewPackageZip
)

$ErrorActionPreference = 'Stop'
$OldPackageZip = (Resolve-Path $OldPackageZip).Path
$NewPackageZip = (Resolve-Path $NewPackageZip).Path
$work = Join-Path ([IO.Path]::GetTempPath()) ("cos-installer-rehearsal-" + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $work | Out-Null
$work = (Resolve-Path $work).Path
$root = Join-Path $work 'installation'
$environment = @{
    LOCALAPPDATA = (Join-Path $work 'profile')
    COS_DATA_DIR = $root
    COS_LEMONADE__BUNDLE_DIR = (Join-Path $root 'lemonade')
    COS_LEMONADE__ATTACH_PORTS = '[]'
    PYTHON_KEYRING_BACKEND = 'keyring.backends.null.Keyring'
    UV_SYSTEM_CERTS = '1'
}
$previous = @{}
$passed = $false

try {
    foreach ($name in $environment.Keys) {
        $previous[$name] = [Environment]::GetEnvironmentVariable($name, 'Process')
        [Environment]::SetEnvironmentVariable($name, $environment[$name], 'Process')
    }
    $old = Join-Path $work 'old'
    $new = Join-Path $work 'new'
    Expand-Archive -LiteralPath $OldPackageZip -DestinationPath $old
    Expand-Archive -LiteralPath $NewPackageZip -DestinationPath $new
    $oldWheel = @(Get-ChildItem (Join-Path $old 'wheel') -Filter '*.whl')
    $newWheel = @(Get-ChildItem (Join-Path $new 'wheel') -Filter '*.whl')
    $oldSidecar = @(Get-ChildItem (Join-Path $old 'lemonade') -Filter '*.zip')
    if ($oldWheel.Count -ne 1 -or $newWheel.Count -ne 1 -or $oldSidecar.Count -ne 1) {
        throw 'Expected one wheel per package and a bundled old Lemonade.'
    }
    if ($newWheel[0].Name -notmatch '^chief_of_staff-(\d+\.\d+\.\d+)-') {
        throw 'Cannot determine the new wheel version.'
    }
    $wanted = $Matches[1]
    $runtime = Join-Path $root 'runtime'
    uv venv --python 3.12 $runtime
    if ($LASTEXITCODE -ne 0) { throw 'Could not create the isolated runtime.' }
    $python = Join-Path $runtime 'Scripts\python.exe'
    uv pip install --python $python $oldWheel[0].FullName
    if ($LASTEXITCODE -ne 0) { throw 'Could not install the original wheel.' }
    $cos = Join-Path $runtime 'Scripts\cos.exe'
    & $cos db migrate
    if ($LASTEXITCODE -ne 0) { throw 'Could not create the original database.' }
    & $cos lemonade bootstrap --from $oldSidecar[0].FullName
    if ($LASTEXITCODE -ne 0) { throw 'Could not stage the original Lemonade.' }
    $legacy = Join-Path $root 'cos.db'
    if (-not (Test-Path $legacy)) { throw 'The old wheel did not create cos.db.' }
    @'
import os
import sqlite3
from pathlib import Path
path = Path(os.environ["COS_DATA_DIR"]) / "cos.db"
with sqlite3.connect(path) as db:
    db.execute(
        "INSERT INTO tasks (task_key, cluster_key, intent, title, status, title_locked, "
        "created_run, created_at, last_agent_run, last_refreshed_at, last_evidence_at) "
        "VALUES ('rehearsal', 'rehearsal', 'reply', 'Keep my completed task', 'done', 1, "
        "'r1', '2026-01-01T00:00:00Z', 'r1', '2026-01-01T00:00:00Z', "
        "'2026-01-01T00:00:00Z')"
    )
    db.execute(
        "INSERT INTO settings (key, value_json, updated_at) VALUES "
        "('rehearsal', 'true', '2026-01-01T00:00:00Z')"
    )
'@ | & $python -
    if ($LASTEXITCODE -ne 0) { throw 'Could not seed original user data.' }
    $legacyHash = (Get-FileHash $legacy -Algorithm SHA256).Hash
    $config = Join-Path $root 'lemonade\config.json'
    '{"log_level":"debug"}' | Set-Content -LiteralPath $config -Encoding Ascii
    $configHash = (Get-FileHash $config -Algorithm SHA256).Hash
    $cli = Join-Path $root 'lemonade\lemonade.exe'
    $beforeVersion = (& $cli --version) -join ' '
    $powershell = (Get-Command powershell.exe).Source
    $server = Join-Path $root 'lemonade\lemond.exe'

    foreach ($attempt in 1, 2) {
        $log = Join-Path $work "install-$attempt.log"
        $preference = $ErrorActionPreference
        $ErrorActionPreference = 'Continue'
        try {
            & $powershell -NoProfile -NonInteractive -ExecutionPolicy Bypass `
                -File (Join-Path $new 'install.ps1') -Root $root -SkipApp -SkipService *> $log
            $installExit = $LASTEXITCODE
        } finally { $ErrorActionPreference = $preference }
        if ($installExit -ne 0) { throw "Installer attempt $attempt failed. See $log." }
        if (Select-String -LiteralPath $log -Pattern 'Traceback' -Quiet) {
            throw "A Python command crashed during attempt $attempt. See $log."
        }
        $version = (& $cos version) -join ' '
        if ($LASTEXITCODE -ne 0 -or $version.Trim() -ne "chief-of-staff $wanted") {
            throw "New wheel is not active after attempt $attempt."
        }
        if ((Get-FileHash $legacy -Algorithm SHA256).Hash -ne $legacyHash) {
            throw 'The original database was changed.'
        }
        if (-not (Test-Path (Join-Path $root 'cos-v2.db'))) { throw 'No new database.' }
        if ((Get-FileHash $config -Algorithm SHA256).Hash -ne $configHash) {
            throw 'The existing Lemonade configuration was overwritten.'
        }
        $afterVersion = (& $cli --version) -join ' '
        if ($afterVersion -notmatch 'lemonade version 2026\.43\.3') {
            throw "Runtime upgrade failed: $afterVersion"
        }
        $stamp = (Get-Item $server).LastWriteTimeUtc
        if ($attempt -eq 1) { $firstStamp = $stamp }
        elseif ($stamp -ne $firstStamp) { throw 'Rerunning replaced a compatible runtime.' }
    }
    @'
import json
import os
import sqlite3
from pathlib import Path
root = Path(os.environ["COS_DATA_DIR"])
with sqlite3.connect(root / "cos-v2.db") as db:
    assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert {r[0] for r in db.execute("SELECT version FROM schema_migrations")} == set(range(1, 18))
manifest = json.loads((root / "lemonade/resources/backend_versions.json").read_text())
assert int(manifest["llamacpp"]["rocm-stable"].removeprefix("b")) >= 11452
'@ | & $python -
    if ($LASTEXITCODE -ne 0) { throw 'New database or embedding backend verification failed.' }
    Write-Output "PASS: $beforeVersion -> $afterVersion; app $wanted; two installer runs."
    Write-Output 'PASS: original database/config unchanged; new schema/integrity and embedding backend checked.'
    Write-Output 'NOT TESTED: service startup, desktop installation, sign-in, model inference or microphone.'
    $passed = $true
} finally {
    foreach ($name in $previous.Keys) {
        [Environment]::SetEnvironmentVariable($name, $previous[$name], 'Process')
    }
    if ($passed) {
        Remove-Item -LiteralPath $work -Recurse -Force
    } else {
        Write-Host "Rehearsal files retained for diagnosis: $work"
    }
}
