# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

<#
.SYNOPSIS
    Set up Chief of Staff on a machine that has none of the developer toolchain.

.DESCRIPTION
    Does only what can be done unattended, then hands off to `cos doctor`.

    That handoff is the design, not a shortcut. `readiness.py` is the single
    definition of "set up", and a script that restated that list would be a
    second definition that disagreed with it within a release.

    **One report, at the end.** This used to run `cos setup` early as well --
    migrate-then-report -- so a fresh machine got a full readiness table
    *before* the service, Lemonade and gateway steps had run, listing as
    missing what had simply not happened yet, and the closing `cos doctor`
    then superseded it row for row. Two tables that disagree by design is how
    a clean install came to read like a failing one. The migration still runs
    early, because every check below reads the database; only the duplicate
    report is gone.

    Safe to re-run. Every step checks before it acts.

.PARAMETER Package
    The unpacked release directory. Defaults to this script's own directory,
    which is where it sits inside the zip.

.PARAMETER SkipApp
    Set up the service only, without running the desktop installer.

.PARAMETER SkipService
    Do not register the logon task. The app then needs `cos serve` running in
    a terminal before it will start, and there is no 7am briefing.

.PARAMETER SkipBackup
    Update without first backing up your projects. Only for when the backup
    itself is what fails: without it the installer stops before migrating, so
    an update cannot run on top of a backup that was never written.

.PARAMETER Root
    Where the runtime and data directory go. Defaults to
    %LOCALAPPDATA%\ChiefOfStaff. Mainly so this script can be rehearsed
    against a throwaway directory without touching a real installation --
    which is the only way to test it short of a second machine.

.EXAMPLE
    .\install.ps1
#>
[CmdletBinding()]
param(
    [string]$Package,
    [string]$Root,
    [string]$FrozenRuntime,
    [switch]$SkipApp,
    [switch]$SkipService,
    [switch]$SkipBackup
)

$ErrorActionPreference = 'Stop'
if ($PSBoundParameters['Verbose'] -and -not $env:COS_VERBOSE) { $env:COS_VERBOSE = '2' }
$traceInstall = $env:COS_VERBOSE -match '^([1-9]|true|yes|on)$'
$transcribing = $false
if ($FrozenRuntime) {
    $level = 0
    $traceInstall = [int]::TryParse($env:COS_VERBOSE, [ref]$level) -and $level -ge 2
}
if ($traceInstall) {
    $traceRoot = $Root
    if (-not $traceRoot) { $traceRoot = Join-Path $env:LOCALAPPDATA 'ChiefOfStaff' }
    $traceDir = Join-Path $traceRoot 'logs'
    try {
        New-Item -ItemType Directory -Path $traceDir -Force | Out-Null
        Get-ChildItem $traceDir -Filter 'install-trace-*.log' |
            Sort-Object LastWriteTimeUtc -Descending | Select-Object -Skip 4 | Remove-Item -Force
        $tracePath = Join-Path $traceDir ("install-trace-{0:yyyyMMdd-HHmmss}-{1}.log" -f (Get-Date), $PID)
        Start-Transcript -Path $tracePath -Force | Out-Null
        $transcribing = $true
        Write-Host "Installer transcript: $tracePath"
    } catch { Write-Warning "Could not enable installer tracing: $_" }
}
try {

# Resolved here rather than as `[string]$Package = $PSScriptRoot` in the param
# block. With [CmdletBinding()] *and* `powershell.exe -File`, $PSScriptRoot is
# empty while parameter defaults are evaluated -- verified both ways: the same
# default works without [CmdletBinding()], and works with it when the script is
# invoked as `.\install.ps1`.
#
# That combination is not exotic, it is the likely one. A default Windows
# execution policy blocks `.\install.ps1`, and the standard workaround is
# `powershell -ExecutionPolicy Bypass -File .\install.ps1` -- so the first
# thing a locked-down machine does is take the broken path, and it fails with
# "Cannot bind argument to parameter 'Path'", naming nothing useful.
if (-not $Package) { $Package = $PSScriptRoot }
if (-not $Package) { $Package = (Get-Location).Path }
if (-not $FrozenRuntime -and -not (Test-Path (Join-Path $Package 'wheel'))) {
    throw ("No 'wheel' directory under $Package. Run this from the unpacked " +
           "release, or pass -Package <path to it>.")
}

function Write-Step {
    param($Text)
    if ($traceInstall) { Write-Host ("[{0:o}] elapsed={1:N1}s" -f [DateTime]::UtcNow, $installTimer.Elapsed.TotalSeconds) }
    Write-Host "`n==> $Text" -ForegroundColor Cyan
}
function Write-Note { param($Text) Write-Host "    $Text" -ForegroundColor DarkGray }
function Write-Good { param($Text) Write-Host "    $Text" -ForegroundColor Green }
function Write-Warn { param($Text) Write-Host "    $Text" -ForegroundColor Yellow }

# "Is anything listening on this port?", without `Get-NetTCPConnection`.
#
# That cmdlet is the obvious answer and it is **unusable here**: measured on
# the machine this installer targets, it returned nothing in over 200 seconds.
# It loads the NetTCPIP CIM module and queries through WMI, which endpoint
# security can make arbitrarily slow -- and the failure is the worst shape
# available, because the installer simply stops with no output at all. A user
# reported exactly that: the log ended at `==> Background service` and sat
# there. A loopback connect answers the same question in about 400ms with no
# module to load, no WMI, and no provider in the way.
#
# A refused connection faults the task, so `Wait` throws and the catch reports
# "nothing there" -- which is the correct reading. A dropped packet times out
# and reads the same way, deliberately: an unreachable port is not a service.
function Test-Listening {
    param([int]$Port)
    $client = New-Object Net.Sockets.TcpClient
    try { return $client.ConnectAsync('127.0.0.1', $Port).Wait(400) }
    catch { return $false }
    finally { $client.Close() }
}

function Stop-InstallationProcess {
    param($Process)

    try {
        Stop-Process -Id $Process.Id -Force -ErrorAction Stop
    } catch {
        if (-not $Process.HasExited) { throw }
        Write-Note "process $($Process.Id) already exited"
    }
    if (-not $Process.WaitForExit(15000)) {
        throw "Process $($Process.Id) did not stop; the update cannot continue."
    }
}

function Install-BundledLemonade {
    param([string]$Cos, [string]$BundleRoot, [string]$Archive)

    $archiveName = Split-Path -Leaf $Archive
    if ($archiveName -notmatch '^lemonade-embeddable-(\d+\.\d+\.\d+)') {
        throw "Cannot determine the bundled Lemonade version from $archiveName."
    }
    $wanted = [version]$Matches[1]
    $cli = Join-Path $BundleRoot 'lemonade.exe'
    $refresh = $true
    if (Test-Path $cli) {
        $reported = (& $cli --version) -join ' '
        if ($LASTEXITCODE -ne 0 -or $reported -notmatch '\blemonade version (\d+\.\d+\.\d+)') {
            throw "Could not read the installed Lemonade version at $cli."
        }
        $current = [version]$Matches[1]
        $refresh = $current -lt $wanted
        if ($refresh) {
            Write-Note "upgrading Lemonade $current to $wanted"
        } else {
            Write-Note "keeping Lemonade $current (package: $wanted)"
        }
    }

    $bootstrapArgs = @('lemonade', 'bootstrap', '--from', $Archive)
    if ($refresh) {
        # A separately installed Lemonade is not ours to stop.
        $server = Join-Path $BundleRoot 'lemond.exe'
        Get-Process lemond, lemonade -ErrorAction SilentlyContinue |
            Where-Object { $_.Path -eq $server -or $_.Path -eq $cli } |
            ForEach-Object { Stop-InstallationProcess -Process $_ }
        $bootstrapArgs += '--force'
    }
    & $Cos @bootstrapArgs
    if ($LASTEXITCODE -ne 0) { throw "Could not stage Lemonade. See the error above." }
}

# --------------------------------------------------------------------------
# Preconditions
# --------------------------------------------------------------------------

$installTimer = [Diagnostics.Stopwatch]::StartNew()
Write-Step "Checking this machine"

if (-not $IsWindows -and $PSVersionTable.PSVersion.Major -ge 6) {
    throw "Chief of Staff is Windows-only: it uses DPAPI, Credential Manager and SendInput."
}

# WebView2 is what the Tauri shell renders in. It ships with Windows 11, so a
# missing runtime is rare -- but when it is missing the app installs happily
# and then opens a blank white window, which is a far worse way to find out.
$webview = @(
    'HKLM:\SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}',
    'HKLM:\SOFTWARE\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}',
    'HKCU:\SOFTWARE\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}'
) | Where-Object { Test-Path $_ } | Select-Object -First 1

if ($webview) {
    Write-Good "WebView2 runtime present"
} else {
    Write-Warn "WebView2 runtime not found. If the app opens a blank window, install it from"
    Write-Warn "https://developer.microsoft.com/microsoft-edge/webview2/ and re-run this."
}

$cpu = (Get-CimInstance Win32_Processor | Select-Object -First 1).Name
Write-Note "CPU: $cpu"
if ($cpu -notmatch 'Ryzen AI|RYZEN AI') {
    Write-Warn "This is tested on Ryzen AI hardware (gfx1151 GPU, XDNA2 NPU)."
    Write-Warn "It will install and run, but local models will be slower and dictation's"
    Write-Warn "default rocm backend will not load. `cos doctor` reports the specifics."
}

# --------------------------------------------------------------------------
# Python, via uv
# --------------------------------------------------------------------------

if ($FrozenRuntime) {
    # Tauri has already laid down both frozen launchers and their shared files.
    # No uv, Python download, dependency installation, or PATH change is needed.
    if (-not $Root) { $Root = Join-Path $env:LOCALAPPDATA 'ChiefOfStaff' }
    $root = $Root
    $env:COS_DATA_DIR = $root
    $installLog = $tracePath
    $cos = Join-Path $FrozenRuntime 'cos.exe'
    $cosw = Join-Path $FrozenRuntime 'cosw.exe'
    if (-not (Test-Path $cos) -or -not (Test-Path $cosw)) {
        throw 'The bundled backend is incomplete. Re-run the setup EXE.'
    }
    $coswMissing = $false
    $previousVersion = ''
    Write-Step "Bundled Python runtime"
    & $cos version
    if ($LASTEXITCODE -ne 0) { throw 'The bundled backend could not start.' }
} else {
Write-Step "Python runtime"

# uv bundles its own root certificate store, which does not include the
# corporate CA that re-signs TLS here -- so without this its downloads fail
# with a certificate error that looks like a network outage.
$env:UV_SYSTEM_CERTS = '1'

if (Get-Command uv -ErrorAction SilentlyContinue) {
    Write-Good "uv already installed ($(uv --version))"
} else {
    Write-Note "Installing uv (it fetches its own Python, so none is required here)"
    Invoke-RestMethod https://astral.sh/uv/install.ps1 | Invoke-Expression
    $env:Path = "$env:USERPROFILE\.local\bin;$env:Path"
    if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
        throw "uv installed but is not on PATH. Open a new terminal and re-run this script."
    }
}

# Beside the data directory rather than under Program Files: everything this
# app owns then lives in one place the user can delete, and no step of the
# install needs administrator rights.
if (-not $Root) { $Root = Join-Path $env:LOCALAPPDATA 'ChiefOfStaff' }
$root = $Root
# Everything below reads this, including `cos` itself: the data directory is
# where the database, the credentials vault and the staged sidecar live.
$env:COS_DATA_DIR = $root
if ($env:COS_DIAGNOSTIC_INSTALL -ne '1') {
    $diagnosticMarker = Join-Path $root 'diagnostics.enabled'
    if (Test-Path -LiteralPath $diagnosticMarker) {
        Remove-Item -LiteralPath $diagnosticMarker -Force
        Write-Note "Persistent diagnostic-preview tracing disabled by this normal installation."
    }
}
$venv = Join-Path $root 'runtime'
$wheel = Get-ChildItem (Join-Path $Package 'wheel') -Filter '*.whl' -ErrorAction SilentlyContinue |
    Select-Object -First 1
if (-not $wheel) { throw "No wheel found in $(Join-Path $Package 'wheel')." }

# Stop a service that is already running out of this venv, or the install
# below cannot replace the files it has open. Windows will not let anyone
# overwrite a loaded `python312.dll` or a running `cosw.exe`: `uv pip install`
# fails with "Access is denied", and `$ErrorActionPreference = 'Stop'` turns
# that into an aborted install on a machine that was working a minute ago.
#
# This did not bite before issue #36 only because the logon task crashed on
# startup every time and so held nothing open. Fixing the crash is what makes
# this step necessary, which is why it arrives in the same change.
#
# Both commands are best-effort: on a first install there is no task and no
# process, and neither absence is an error.
#
# The `try`/`catch` is load-bearing and `2>$null` is not enough -- that is a
# measured correction, not caution. `schtasks /End` writes to stderr and exits
# non-zero when the task does not exist, which is the normal case on a first
# install; `$ErrorActionPreference = 'Stop'` (line 44) turns native-command
# stderr into a *terminating* NativeCommandError, and the redirection does not
# prevent it. So this step, which exists so an upgrade cannot fail, aborted
# every *fresh* install at this line having installed nothing -- strictly
# worse than not having the step at all. Measured on PS 5.1.26100 with no
# such task registered:
#
#     schtasks /End /TN ChiefOfStaff 2>$null | Out-Null    -> THREW
#     try { schtasks /End ... } catch { }                  -> SURVIVED
#     cmd /c "schtasks /End ... >nul 2>&1"                 -> SURVIVED
#
# `try`/`catch` is chosen over the `cmd /c` form because it is correct for
# *any* reason the call fails, on any PowerShell: 5.1 throws on the stderr,
# and 7.4 additionally throws on a non-zero exit code
# (`$PSNativeCommandUseErrorActionPreference`), which would resurface this bug
# through the `cmd /c` wrapper. Swallowing everything is the actual intent
# here -- stop it if it is there, carry on regardless.
# The version being replaced, read from the runtime that is about to be
# overwritten, so the backup below can say what it was taken from. Empty on a
# first install, or from a runtime too broken to answer -- neither stops the
# install. `version` reads nothing but its own package.
$previousVersion = ''
$previousCos = Join-Path $venv 'Scripts\cos.exe'
if (Test-Path $previousCos) {
    $previousEap = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $reported = (& $previousCos version 2>$null) -join ' '
        if ($reported -match '(\d+\.\d+\.\d+\S*)') { $previousVersion = $Matches[1] }
    } catch { } finally { $ErrorActionPreference = $previousEap }
}
if ($previousVersion) { Write-Note "updating from $previousVersion" }

Write-Note "Stopping the service if it is running"
if (-not $SkipService) {
    try { schtasks /End /TN ChiefOfStaff 2>&1 | Out-Null } catch { }
}
# `cos` as well as `cosw`, and scoped to *this* runtime. The service step below
# falls back to starting `cos serve` directly when the logon task cannot run,
# so on such a machine the thing holding `python312.dll` open is a `cos.exe`,
# not a `cosw.exe` -- and the next run of this installer would fail to replace
# files it has open. Filtering on path matters: an unrelated `cos serve` from a
# development checkout is not ours to kill.
#
# `python`/`pythonw` as well as `cos`: `cos.exe` is a trampoline that runs the
# interpreter, and it is the *child* that holds `python312.dll` open. Stopping
# only the launcher leaves exactly the handle that blocks the install.
$runtimePrefix = $venv.TrimEnd('\') + '\'
Get-Process cos, cosw, python, pythonw -ErrorAction SilentlyContinue |
    Where-Object { $_.Path -and $_.Path.StartsWith($runtimePrefix, [StringComparison]::OrdinalIgnoreCase) } |
    ForEach-Object { Stop-InstallationProcess -Process $_ }

Write-Note "Installing $($wheel.Name) into $venv"
uv venv --python 3.12 --allow-existing $venv | Out-Null
if ($LASTEXITCODE -ne 0) { throw "Python runtime creation failed (exit $LASTEXITCODE)." }
# --python so the venv's interpreter is pinned rather than inherited from
# whatever happens to be first on PATH on this machine.
#
# --allow-existing because this script promises to be idempotent and uv
# stopped letting it be. Current uv refuses *any* occupied target -- "A
# virtual environment already exists at" for a healthy runtime, "A directory
# already exists at" for a half-made one -- and install.md tells the reader
# that re-running is the intended way to work down `cos doctor`'s list. The
# two failures are not equally bad, which is why this is worth a comment:
#
#   * Over a *healthy* runtime the install still completes, because the
#     `uv pip install` below targets the venv's python.exe directly and that
#     exists. The user just gets a block of red text through the middle of a
#     working install, which teaches them to distrust the next one.
#   * Over a runtime left half-made by an interrupted run there is no
#     python.exe, so `uv pip install` fails too and the script throws at the
#     `cos.exe is missing` check below -- and the documented remedy, re-run
#     it, cannot ever clear it. That is the one that strands somebody.
#
# `--allow-existing` rather than `--clear`: the target is reused, not wiped.
# Clearing would discard a working runtime on every ordinary re-run, and
# `uv pip install` overwrites the wheel regardless.
$env:VIRTUAL_ENV = $venv

# Captured rather than streamed, and written to a log either way. uv's own
# output is the authoritative detail when something is genuinely wrong, and
# pure noise when the only casualty is a launcher we already know how to
# describe -- so it is kept, and shown only when it is the former. Nothing is
# lost: the log holds every line regardless of which branch runs.
$logDir = Join-Path $root 'logs'
New-Item -ItemType Directory -Path $logDir -Force | Out-Null
$installLog = Join-Path $logDir ("install-{0:yyyyMMdd-HHmmss}.log" -f (Get-Date))
Write-Note "this can take a minute on a fresh machine; full log: $installLog"
# `Continue` for the duration of this one call, and it is load-bearing for the
# same reason the `schtasks` comment above is: under `Stop`, merging a native
# command's stderr with `2>&1` makes *any* line it writes there a terminating
# NativeCommandError. uv writes ordinary progress to stderr -- "Using Python
# 3.12.14 environment at ..." -- so capturing its output aborted the install at
# the first such line, before the exit code this block exists to read could be
# looked at. Measured: a clean 0.1.29 install died here with
# `FullyQualifiedErrorId : NativeCommandError` and nothing after it.
$previousEap = $ErrorActionPreference
$ErrorActionPreference = 'Continue'
try {
    $pipArgs = @('pip', 'install', '--python', (Join-Path $venv 'Scripts\python.exe'))
    if ($env:COS_DIAGNOSTIC_INSTALL -eq '1') {
        $pipArgs += @('--reinstall-package', 'chief-of-staff')
    }
    $installOutput = & uv @pipArgs $wheel.FullName 2>&1 | ForEach-Object {
        if ($traceInstall) { Write-Host $_ }
        $_
    }
    $installExit = $LASTEXITCODE
} finally {
    $ErrorActionPreference = $previousEap
}
$installOutput | Out-File -FilePath $installLog -Encoding utf8
$cos = Join-Path $venv 'Scripts\cos.exe'
$cosw = Join-Path $venv 'Scripts\cosw.exe'

# `uv pip install` failing used to be invisible here. The only check was
# `Test-Path cos.exe`, and `cos.exe` *survives* the failure we actually hit --
# uv installs the console script, then dies writing the windowless one -- so a
# hard error printed a block of red text and then "cos installed" in green,
# immediately below it. That is worse than no check: it teaches the reader that
# installer errors do not matter.
#
# Not a blanket `throw` on a non-zero exit, though, and that is the measured
# part. On the machine this was found on, the package is fully installed and
# importable after the failure and only the launcher is missing; aborting would
# turn a usable degraded install into no install at all. So the exit code opens
# the question and the runtime answers it.
#
# **`cos --help` is not that answer on its own.** It proves the console script
# and the top-level import, and nothing about the dependencies imported lazily
# underneath -- which is exactly the half a partial `uv` run would leave out.
# An install missing `python-docx` passes `--help` and then indexes every
# document in the user's OneDrive as a title with no text, silently. So the
# runtime is asked the question the symptom would otherwise ask months later.
# A real import of each, not `find_spec`. What an interrupted `uv pip install`
# leaves behind is a package whose files are on disk and whose import raises --
# which has a spec, so the cheaper check would report the all-clear on the
# exact failure this exists to catch.
$verify = @'
import importlib, sys
absent = []
for m in ("docx", "pptx", "pypdf", "openpyxl", "numpy", "httpx"):
    try:
        importlib.import_module(m)
    except ImportError:
        absent.append(m)
print(",".join(absent))
sys.exit(1 if absent else 0)
'@
if ($installExit -ne 0) {
    $works = $false
    if (Test-Path $cos) {
        try { & $cos --help *> $null; $works = $LASTEXITCODE -eq 0 } catch { $works = $false }
    }
    if ($works) {
        $absent = & (Join-Path $venv 'Scripts\python.exe') -c $verify
        if ($LASTEXITCODE -ne 0) {
            $installOutput | ForEach-Object { Write-Host $_ }
            throw ("uv pip install failed (exit $installExit) and left these " +
                   "packages missing: $absent. $cos runs, but the app would " +
                   "silently produce empty results from whatever needs them. " +
                   "The error above is the real one.")
        }
    }
    if (-not $works) {
        # The real failure. Show uv's own words -- they are the only thing
        # that says what went wrong -- and stop, because nothing below would
        # work anyway.
        $installOutput | ForEach-Object { Write-Host $_ }
        throw ("uv pip install failed (exit $installExit) and $cos does not run. " +
               "The error above is the real one; nothing below this would work.")
    }
}
if (-not (Test-Path $cos)) { throw "Install finished but $cos is missing." }

# **One statement of the cosw situation, in one place.** It used to be four:
# uv's raw error, a "degraded install" warning, a five-line explanation here,
# and then `cos service install`'s own `ConfigError` a hundred lines later --
# all describing the same missing launcher. A reader cannot tell four reports
# of one problem from four problems, and the install looked far more broken
# than it was. $coswMissing carries it to the service step instead of that
# step rediscovering it.
$coswMissing = -not (Test-Path $cosw)
if (-not $coswMissing) {
    Write-Good "cos installed"
} else {
    Write-Good "cos installed (without cosw.exe)"
    Write-Warn "cosw.exe could not be written, so there is no logon task and no 7am"
    Write-Warn "briefing unless the app is open -- it starts the service itself, so"
    Write-Warn "everything else works. Endpoint security blocking a windowless exe"
    Write-Warn "under %LOCALAPPDATA% is the usual cause; re-running will not change"
    if ($installLog) { Write-Warn "Details: $installLog" }
}

# --------------------------------------------------------------------------
# Database, sidecar, service
# --------------------------------------------------------------------------

} # legacy wheel/uv provisioning

if ($FrozenRuntime) {
    Write-Step "Backing up your database"
    & $cos internal install-backup
    if ($LASTEXITCODE -ne 0) { throw 'Database backup failed; no migrations were applied.' }
}

Write-Step "Backing up your projects"
# **Before `cos db migrate`, and that position is the point.** The new version
# is installed by now but has not touched the database yet -- migrations are
# the first thing that does -- so this reads exactly what the previous version
# left. It uses the *new* `cos` because the command did not exist before it,
# and it is written to read an older schema (no projects table yet, or no
# priority order) as "less to back up", never as an error.
#
# Writes <data dir>\backup\backup-<UTC timestamp>-to-v<new version>.json. No
# database yet (a first install), or nothing the user wrote in it, writes
# nothing and is not a failure. A backup that genuinely fails stops the
# install here, before the migration it exists to protect against.
if ($SkipBackup) {
    Write-Note "skipped (-SkipBackup)"
} else {
    $backupArgs = @('backup', 'create', '--reason', 'install')
    # Only when known: PowerShell 5.1 drops an empty-string argument to a
    # native command, which would leave `--from-version` with no value.
    if ($previousVersion) { $backupArgs += @('--from-version', $previousVersion) }
    & $cos @backupArgs
    if ($LASTEXITCODE -ne 0) {
        throw ("Could not back up your projects, so the update stopped before " +
               "changing the database. The error above says why. To update " +
               "anyway, re-run with -SkipBackup.")
    }
}

Write-Step "First-run setup"
# `cos db migrate`, not `cos setup`, and the difference is one table rather
# than two. `setup` is migrate-then-report, and its report ran here -- *before*
# the service, Lemonade and the gateway steps below -- so on a fresh machine it
# printed a full readiness table of "cannot check, Lemonade not running" rows
# that the `cos doctor` at the end then superseded line for line. Two tables
# disagreeing by design is how a clean install came to look like a failing one.
#
# The migration still has to happen here: every check below reads the database.
& $cos db migrate
if ($LASTEXITCODE -ne 0) { throw "Database migration failed. See the error above." }

Write-Step "Lemonade sidecar"
# Staged from the copy inside this package when there is one, so the install
# does not depend on a hosted URL being reachable -- or still being there.
$sidecar = Get-ChildItem (Join-Path $Package 'lemonade') -Filter '*.zip' -ErrorAction SilentlyContinue |
    Select-Object -First 1
if ($sidecar) {
    Write-Note "using the bundled build: $($sidecar.Name)"
    $bundleRoot = Join-Path $root 'lemonade'
    if ($env:COS_LEMONADE__BUNDLE_DIR) { $bundleRoot = $env:COS_LEMONADE__BUNDLE_DIR }
    Install-BundledLemonade -Cos $cos -BundleRoot $bundleRoot -Archive $sidecar.FullName
} else {
    Write-Note "no bundled sidecar; downloading"
    & $cos lemonade bootstrap
}
if ($LASTEXITCODE -ne 0) { throw "Could not stage Lemonade. See the error above." }

Write-Step "Background service"
# **Before the four steps below, not after them, and that ordering is the
# whole point of this block's position.** Each of those registers something
# *with* a running Lemonade, and the only thing that starts Lemonade is
# `cos serve` -- which is what this step launches. Running them first meant
# that on a fresh machine all four warned, every time, so a genuinely broken
# install looked exactly like a normal first pass and `install.md` had to tell
# the reader to run the whole installer again.
$serviceStarted = $false

# Step one: the logon task, when it can exist at all.
if ($SkipService) {
    Write-Note "skipped; run ``cos serve`` yourself, or ``cos service install`` later"
} elseif ($coswMissing) {
    # Not attempted, because the answer is already known. `cos service install`
    # resolves `cosw.exe` and exits 1 with a nine-line ConfigError when it is
    # absent -- and the Python runtime step above has already tested for that
    # exact file and explained it. Calling it anyway printed the same fact a
    # second time, in a louder format, under a heading that made it read like a
    # fresh failure. One line is the honest report of a step whose outcome is
    # already known.
    Write-Note "no logon task: cosw.exe is missing (explained above)"
} else {
    & $cos service install
    if ($LASTEXITCODE -ne 0) {
        Write-Warn "Could not register the logon task. The app starts the service"
        Write-Warn "itself when you open it, so this costs the 7am briefing on a"
        Write-Warn "morning you do not -- not the installation."
    } else {
        # The trigger is at logon, so a task registered now does not start
        # until the next sign-in -- and on an *upgrade* we stopped the one that
        # was running, so without this the machine is left with no service at
        # all until the user reboots.
        #
        # Same `try`/`catch` reason as the `/End` above, and it is what makes
        # the warning below reachable at all: without it a `schtasks` that
        # wrote to stderr would abort the script under `Stop` *before* the
        # exit-code test ran, so the branch meant to report a failure was dead
        # code in exactly the case it was written for.
        try {
            schtasks /Run /TN ChiefOfStaff 2>&1 | Out-Null
            $serviceStarted = $LASTEXITCODE -eq 0
        } catch { }
        if (-not $serviceStarted) {
            Write-Warn "Registered, but could not start it now. It will start at your next logon."
        }
    }
}

# Step two: a running service, by whatever route. Guarded only by
# `-SkipService`, and deliberately *outside* the branches above -- the machine
# that cannot register a task is exactly the machine whose four steps below
# would otherwise fail for want of a Lemonade nothing started, so nesting this
# in the `else` would skip precisely the case it exists for.
#
# Not a workaround for the task's absence: `cos serve` *is* the service, and
# the task only runs it unattended at logon. This process survives the
# installer, and the desktop app adopts it rather than starting a second one,
# so what remains missing is the briefing on a morning nobody opens the app.
if (-not $SkipService -and -not $serviceStarted) {
    if (Test-Listening 8765) {
        Write-Note "a service is already listening on 8765; leaving it alone"
        $serviceStarted = $true
    } else {
        Write-Note "starting the service so the steps below have a Lemonade"
        try {
            Start-Process -FilePath $cos -ArgumentList 'serve' -WindowStyle Hidden
            $serviceStarted = $true
        } catch {
            Write-Warn "Could not start it: $($_.Exception.Message)"
        }
    }
}

Write-Step "Waiting for Lemonade"
# `cos serve` answers immediately and brings Lemonade up on a background
# thread that is allowed two minutes (`sidecar.py`), so there is a real window
# in which the service is up and Lemonade is not. Without this wait the four
# steps below would race it and lose on every fresh install.
#
# Non-fatal by design. If no service could be started at all -- `-SkipService`,
# or a `cos serve` that would not launch -- this times out and the steps below
# warn exactly as they did before, which is no worse than the old ordering was.
if ($serviceStarted) {
    & $cos lemonade status --wait 150
    if ($LASTEXITCODE -ne 0) {
        Write-Warn "No Lemonade yet. The steps below will say what they could not do;"
        Write-Warn "re-run this installer once it is up."
    }
} else {
    Write-Note "no service running -- skipping the wait"
    Write-Warn "The steps below need a Lemonade and will say what they could not do."
    Write-Warn "Open the app, or run ``cos serve``, then re-run this installer."
}

Write-Step "Embedding capacity"
# Raises llama-server's physical batch for the embedding model only. Without
# it indexing still *succeeds* -- it halves every over-long input and retries,
# so the search index quietly rebuilds covering about a third of each long
# mail. Nothing errors, which is exactly why this is a step and not a note.
#
# Non-fatal: it needs a running Lemonade, and on a fresh machine there may not
# be one yet. `cos doctor` reports the same thing with the same remedy, and the
# `embedding capacity` row is what the user is told to re-run against.
& $cos lemonade embed-setup
if ($LASTEXITCODE -ne 0) {
    Write-Warn "Could not raise the embedding batch -- search will index long items"
    Write-Warn "truncated. Start Lemonade, then run: cos lemonade embed-setup"
}

Write-Step "Model capacity"
# Lets Lemonade hold more than one local model resident at once. The server
# default keeps exactly one, which is invisible until two tags are assigned
# different local models -- then every call that alternates between them
# evicts and reloads the other. Nothing errors here either; `cos doctor`'s
# `model capacity` row is the check.
& $cos lemonade capacity-setup
if ($LASTEXITCODE -ne 0) {
    Write-Warn "Could not raise model capacity. Start Lemonade, then run:"
    Write-Warn "  cos lemonade capacity-setup"
}

Write-Step "Chat context"
# A no-op unless chat is assigned to a local model -- the shipped default,
# gpt-6-sol, has nothing for this to do. If chat is ever moved local,
# llama.cpp's 4096-token default context fails a real multi-round
# conversation with a loud 400 ("exceeds the available context size") well
# before it would feel long. `cos doctor`'s `chat context` row is the check.
& $cos lemonade context-setup
if ($LASTEXITCODE -ne 0) {
    Write-Warn "Could not raise the chat context. Start Lemonade, then run:"
    Write-Warn "  cos lemonade context-setup"
}

Write-Step "Cloud gateway"
# Hands Lemonade the stored APIM key so the cloud-routed tags -- chat, rank,
# code review -- have a model to reach. **Needed more than once, by design:**
# the provider registration persists in Lemonade's config but the key lives
# in `lemond` process memory and is cleared on restart, so a Lemonade we
# attached to rather than spawned has to be told again.
#
# This step exists because skipping it fails in the least legible way there
# is. Without the key, Lemonade reports the provider as registered and serves
# **zero** models from it, and every chat turn dies on
# `404 model_not_found: Model 'amdoai.gpt-6-sol' was not found` -- which
# surfaces to the user as "The Chief of Staff service hit an unexpected
# error" and says nothing about a key.
#
# Non-fatal, and expected to warn on a first pass: `cos auth gateway` has not
# been run yet on a fresh machine, so there is no key to assert. Re-running
# this installer after that -- the documented way to work down `cos doctor`'s
# list -- is what completes it.
& $cos lemonade provider
if ($LASTEXITCODE -ne 0) {
    Write-Warn "No cloud models yet. Once you have the APIM key:"
    Write-Warn "  cos auth gateway        (or: python import_gateway_key.py)"
    Write-Warn "  cos lemonade provider"
}


# --------------------------------------------------------------------------
# The desktop app
# --------------------------------------------------------------------------

if (-not $SkipApp) {
    Write-Step "Desktop app"
    $installer = Get-ChildItem (Join-Path $Package 'app') -Filter '*setup.exe' -ErrorAction SilentlyContinue |
        Select-Object -First 1
    if ($installer) {
        Write-Warn "This build is not code-signed. Windows SmartScreen will warn:"
        Write-Warn "choose 'More info' then 'Run anyway'."
        $desktopInstall = Start-Process -FilePath $installer.FullName -Wait -PassThru
        Write-Note "Desktop installer exit code: $($desktopInstall.ExitCode)"
        if ($desktopInstall.ExitCode -ne 0) {
            throw "Desktop installer failed (exit $($desktopInstall.ExitCode))."
        }
        Write-Good "Installer finished"
    } else {
        Write-Warn "No installer found in $(Join-Path $Package 'app') -- skipping."
    }
}

# --------------------------------------------------------------------------
# What is left
# --------------------------------------------------------------------------

Write-Step "Where this leaves you"
# The one readiness report in the run, and now the only one -- `cos setup`'s
# duplicate above is gone. Read *after* every step that can fix something, so
# what it lists is genuinely what is left rather than what had not happened
# yet. Its exit code is the verdict; there is no second opinion to reconcile.
& $cos doctor
$doctorExit = $LASTEXITCODE
Write-Host ""
if ($doctorExit -eq 0) {
    Write-Good "Nothing outstanding."
} else {
    Write-Host "Finish the signed-in steps above, then re-run:" -ForegroundColor White
    Write-Host "    $cos doctor" -ForegroundColor Cyan
}
Write-Host ""
if (-not $FrozenRuntime) {
    Write-Host "Add this to PATH to drop the full path:" -ForegroundColor White
    Write-Host "    $(Join-Path $venv 'Scripts')" -ForegroundColor Cyan
}
Write-Host "See install.md for what each remaining step needs." -ForegroundColor White
} catch {
    Write-Host ("Install failed at {0:o}: {1}" -f [DateTime]::UtcNow, $_) -ForegroundColor Red
    Write-Host $_.ScriptStackTrace
    throw
} finally {
    if ($transcribing) { Stop-Transcript | Out-Null }
}
# Missing sign-in/model readiness is addressed by onboarding, not a failed install.
exit 0
