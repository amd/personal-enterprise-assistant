# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

# Starts all three parts of the app for this worktree -- Lemonade, the backend (cos serve) and
# the desktop app (tauri dev) -- and *returns*, leaving them running. Returning is the point:
# the agent/Tasks window has no equivalent of the debugger's stop button, so start and stop have
# to be two things you can invoke independently at any time. stop.ps1 is the other half.
#
# launch.json does not call this script and this script does not call launch.json: F5 drives the
# same three commands through its own (hidden) configurations, because the debugger wants to own
# the processes it will later stop. The two paths are deliberate twins -- change one, change both.
#
# Ports are read from the files scripts/instance.py rewrites, so each worktree uses its own.
$ErrorActionPreference = "Stop"
$root = $PSScriptRoot
$desktop = Join-Path $root "desktop"
$python = Join-Path $root ".venv\Scripts\python.exe"
$cos = Join-Path $root ".venv\Scripts\cos.exe"

# Same self-heal F5 gets via the compounds' preLaunchTask; a no-op once .venv exists.
& powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $root "scripts\ensure_dev_environment.ps1")
if ($LASTEXITCODE -ne 0) { throw "scripts\ensure_dev_environment.ps1 failed" }
if (-not (Test-Path $cos)) { throw "Missing $cos after scripts\ensure_dev_environment.ps1" }

$apiTs = Get-Content (Join-Path $desktop "src\lib\api.ts") -Raw
if ($apiTs -notmatch 'BASE_URL\s*=\s*"http://127\.0\.0\.1:(\d+)"') { throw "Could not read BASE_URL port from desktop/src/lib/api.ts" }
$apiPort = $Matches[1]

$viteTs = Get-Content (Join-Path $desktop "vite.config.ts") -Raw
if ($viteTs -notmatch 'server:\s*\{\s*port:\s*(\d+)') { throw "Could not read server.port from desktop/vite.config.ts" }
$vitePort = $Matches[1]

$lemonadePort = 13306

if (-not (Test-Path (Join-Path $desktop "node_modules"))) {
    # Run *in* desktop/ rather than `npm --prefix`: --prefix moves where node_modules lands but
    # npm still reads package.json from the cwd, so from the repo root it fails with ENOENT.
    Push-Location $desktop
    try { npm install } finally { Pop-Location }
    if ($LASTEXITCODE -ne 0) { throw "npm install failed" }
}

# Detached processes have nowhere to print, so every one of them gets a log file. .run/ is
# per-worktree scratch (gitignored) and also holds the Lemonade pid stop.ps1 keys off.
$run = Join-Path $root ".run"
New-Item -ItemType Directory -Force -Path $run | Out-Null
$lemonadePidFile = Join-Path $run "lemonade.pid"

# Each part is launched through `cmd /c ... > log 2>&1` rather than Start-Process's own
# -RedirectStandard*, and that detail is load-bearing: any redirection switch forces
# UseShellExecute=$false, the child then *inherits this console*, and the Ctrl+C that ends the
# task kills all three. Measured -- backend, Lemonade and the Tauri window all came up, then died
# together with "^C" in their logs the moment the start task's console went away. Without the
# switches ShellExecute gives each part its own (hidden) console, so they outlive the task, which
# is the entire point of a start task you can stop later.
function Start-Part($name, $file, $argList, $workDir) {
    $quoted = $argList | ForEach-Object { if ("$_" -match '\s') { '"' + $_ + '"' } else { "$_" } }
    $inner = '"{0}" {1} > "{2}" 2>&1' -f $file, ($quoted -join ' '), (Join-Path $run "$name.log")
    # The outer quotes around the whole /c payload are required, not cosmetic: when the string
    # after /c starts with a quote cmd strips the first and last one, which split the command in
    # half here -- cmd exited instantly, nothing ran and no log file was ever created. Wrapping
    # it makes cmd keep the inner quoting verbatim. Measured both ways.
    Start-Process -FilePath "cmd.exe" -ArgumentList ('/c "' + $inner + '"') -WorkingDirectory $workDir `
        -WindowStyle Hidden | Out-Null
    Write-Host ("Started {0} -> .run\{1}.log" -f $name, $name)
}

# COS_* belong to everything below: `cos lemonade provider` reads ATTACH_PORTS to find the
# Lemonade this script just started, and the backend reads all three. COS_DEV_VITE_PORT is what
# admits the UI past CORS. Lemonade runs on its own below: never spawn one from the backend, and
# attach only to it, never the OS install on 13305.
$env:COS_DEV_VITE_PORT = $vitePort
$env:COS_LEMONADE__ENABLED = "false"
$env:COS_LEMONADE__ATTACH_PORTS = "[$lemonadePort]"

# --- Lemonade ------------------------------------------------------------------------------
# Attach, never spawn a second one: lemond holds a named Windows mutex, so a user-installed
# Lemonade blocks our spawn regardless of port. The pid file is what lets stop.ps1 stop only an
# instance *we* started -- stopping one we merely found would break that same rule.
if (Get-NetTCPConnection -LocalPort $lemonadePort -State Listen -ErrorAction SilentlyContinue) {
    Write-Host "Lemonade already listening on $lemonadePort; attaching, not spawning."
    Remove-Item $lemonadePidFile -ErrorAction SilentlyContinue
} else {
    # The embedded bundle staged in the main checkout, on our port, keyed with the secret the
    # backend sends. LEMONADE_API_KEY is Lemonade's own auth -- *not* a gateway key, and the
    # only variable this script sets for lemond.
    #
    # **No LEMONADE_<PROVIDER>_API_KEY here, deliberately.** It used to export the gateway key
    # out of our own vault, and because the backend is started from this same session below it
    # inherited the variable too -- which `api/routes/auth.py: _provider_row` reads as "an
    # operator provisioned a house key". Onboarding then reported the gateway as set by an
    # environment variable the user never set, and `GatewayStep.tsx: EnvState` is a dead end by
    # design, so there was no way to replace the key from the screen built to manage it. The
    # gateway key goes over Lemonade's own API below instead, which is where it belongs: the
    # vault stays the single source of truth and nothing is exported to any process.
    $bundle = Join-Path (Split-Path (git rev-parse --path-format=absolute --git-common-dir)) "resources\lemonade"
    if (-not (Test-Path (Join-Path $bundle "lemond.exe"))) { throw "Missing $bundle\lemond.exe" }
    $env:LEMONADE_API_KEY = & $python -c "from chief_of_staff.auth.secrets import SecretStore; print(SecretStore().ensure_random('lemonade.api_key'))"
    $lemond = Join-Path $bundle "lemond.exe"
    Start-Part "lemonade" $lemond @($bundle, "--port", $lemonadePort) $bundle
    # After Start-Process, never before: the child's environment is copied at creation, so
    # removing it now scopes it to lemond without racing it. The backend reads this secret from
    # the vault, never from its environment (`sidecar.build_supervisor`).
    Remove-Item -Path "env:LEMONADE_API_KEY" -ErrorAction SilentlyContinue
    # Find lemond's own pid rather than trusting what Start-Process hands back: under
    # ShellExecute that pid is the cmd.exe wrapper's and it is gone by the time stop.ps1 reads
    # the file, so stopping by it is a no-op. Match on the bundle path -- another worktree runs
    # the same executable from the same bundle, but only one of us gets the port.
    for ($i = 0; $i -lt 20 -and -not (Test-Path $lemonadePidFile); $i++) {
        Start-Sleep -Milliseconds 500
        $proc = Get-CimInstance Win32_Process -Filter "Name = 'lemond.exe'" |
            Where-Object { $_.ExecutablePath -eq $lemond -and $_.CommandLine -match "--port\s+$lemonadePort" } |
            Select-Object -First 1
        if ($proc) { Set-Content -Path $lemonadePidFile -Value $proc.ProcessId }
    }
    if (-not (Test-Path $lemonadePidFile)) { Write-Warning "Lemonade pid not found; stop.ps1 will leave it running." }
}

# --- Gateway key ---------------------------------------------------------------------------
# What the env var used to do, done the way the app itself does it: `cos lemonade provider`
# POSTs every stored provider key to the Lemonade above. This runs for an instance we attached
# to as well as one we spawned -- a key POSTed to /api/v1/cloud/auth lives in lemond's process
# memory and is cleared on its restart, so it has to be re-asserted every time either way, and
# an attached instance has had nobody assert it at all. The backend cannot do this for us here:
# COS_LEMONADE__ENABLED=false (above) is what stops it spawning a second sidecar, and it gates
# `sidecar.start_in_background` -- the re-assert loop with it (`api/app.py`).
#
# /live rather than /api/v1/health: health may require auth, /live never does
# (`models/lemonade.py`). Non-fatal throughout -- a dev stack with no cloud key still runs
# every local tag, and `cos auth gateway` (or the onboarding screen) is the remedy.
for ($i = 0; $i -lt 60; $i++) {
    try {
        Invoke-WebRequest -Uri "http://127.0.0.1:$lemonadePort/live" -UseBasicParsing -TimeoutSec 2 | Out-Null
        break
    } catch { Start-Sleep -Milliseconds 500 }
}
& $cos lemonade provider
if ($LASTEXITCODE -ne 0) {
    # Non-zero means *a* provider could not be given a usable key, not that none could -- the
    # command's own lines above say which. A machine with no `amdonprem` key lands here while
    # `amdoai` registered perfectly well, so do not word this as a total failure.
    Write-Warning "A cloud provider above has no usable key; tags assigned to it will fail. 'cos auth gateway' stores one."
}

# --- Backend -------------------------------------------------------------------------------
Write-Host "Backend on 127.0.0.1:$apiPort, Vite on $vitePort, Lemonade on $lemonadePort"
Start-Part "backend" $cos @("serve", "--port", $apiPort) $root | Out-Null

# --- Desktop -------------------------------------------------------------------------------
# Resolve npm to its absolute path first. A bare "npm.cmd" under cmd.exe with cwd=desktop made
# the shim compute its own directory as desktop\, and it died on
# "Cannot find module ...\desktop\node_modules\npm\bin\npm-cli.js" -- a missing-module error that
# says nothing about how npm was invoked.
$npm = (Get-Command npm.cmd -ErrorAction Stop).Source
Start-Part "desktop" $npm @("run", "tauri", "dev") $desktop

Write-Host "All three started. Stop them with stop.ps1 (or the 'Chief of Staff: stop' task)."
