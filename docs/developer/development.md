# Developer setup

[Documentation](../README.md) / Developer setup

For working *on* Personal Enterprise Assistant from a clone. If you only want to use the app,
follow [Install](../install.md) instead — the packaged install needs none of this.

The desktop app is the product; the `cos` CLI drives the same pipeline and is how
most of it is tested. The FastAPI service, Tauri shell and Lemonade run locally. Source connectors and
cloud model assignments contact their configured services.

The development instance reads its connector endpoints from its [deployment profile](../deployment_profiles.md). See [Architecture](architecture.md#where-the-data-lives) for how it handles mail and other source data.

## Run your first test

On Windows with Python 3.12 and `uv`, run these commands from the repository root. This test checks the desktop design tokens without signing in, configuring a model gateway or starting Lemonade.

```powershell
uv venv --seed --python 3.12 .venv
uv pip install --python .venv/Scripts/python.exe -e ".[dev]"
.\.venv\Scripts\python.exe -m pytest tests/test_design_tokens.py
```

If `uv` reports an unknown certificate issuer on a network that uses a trusted Windows certificate, set `$env:UV_SYSTEM_CERTS = 'true'` in PowerShell and retry.

On a Mac, see [macOS](#macos) for the equivalent commands.

For a small fix, continue with the [checks before a commit](#checks-before-a-commit). To run the app, follow the setup below.

## Prerequisites

Windows, or a Mac with Apple silicon, plus:

| | Why |
|---|---|
| Python 3.12+ | the service, the pipeline, the CLI |
| Node 20.19+ on the 20.x line, or 22.12+ | the desktop front end |
| [Rust toolchain](https://rustup.rs) | Tauri builds a native shell; `npm run tauri dev` needs `cargo` |
| An authorized work or school Microsoft account | Optional for testing Graph sign-in |
| A key for a configured model gateway | Optional for local development. See [Connect the LLM Gateway](../LLM_gateway_setup.md) for cloud models. |

## Set up the Python side

Use the environment from [your first test](#run-your-first-test). Without `uv`, run `python -m venv .venv` and `.\.venv\Scripts\python.exe -m pip install -e ".[dev]"` first.

```powershell
.\.venv\Scripts\Activate.ps1
cos setup      # migrates, checks everything, and names what is still missing
```

`cos setup` is idempotent — it does what it can unattended and prints the exact
command for each thing it cannot. Work through what it reports and re-run it. The
usual first pass leaves the Lemonade bootstrap, the sign-ins and some scopes; the
[command-line guide](command_line.md) covers each.

When `cos doctor` says **Ready**:

```powershell
cos sync       # fetch → cluster → extract → rank → narrate
cos brief      # the result
```

## Run the desktop app

To try the service without building the desktop app, follow the [local API guide](api.md).

Two processes, and the service must be up first — the shell fetches its API token
by invoking `cos internal api-token`, and every view reads from `127.0.0.1:8765`.

```powershell
cos serve                      # terminal 1: API, SSE, and the 7am schedule

cd desktop; npm install
npm run tauri dev              # terminal 2: the app
```

Nothing renders without `cos serve`: every view shows an error banner naming the
service rather than an empty state. See [`desktop/README.md`](../../desktop/README.md)
for how the shell talks to the service and the generated API contract.

**Running more than one worktree at once?** Backend port, Vite port and window title
collide, and the backend collision is silent — the window shows another branch's
data. Use `scripts/instance.py` and read
[`.claude/skills/running-isolated-instances`](../../.claude/skills/running-isolated-instances/SKILL.md)
before starting a second instance.

`cos service install` registers the same logon task a packaged install uses, if you
want the 7am briefing without leaving a terminal open.

## macOS

The service, the CLI and the desktop app run natively on Apple silicon. Lemonade runs local models and dictation on the Metal GPU. Install the Xcode command line tools as well as the [prerequisites](#prerequisites).

```bash
uv venv --seed --python 3.12 .venv
uv pip install --python .venv/bin/python -e ".[dev]"
source .venv/bin/activate
```

The `cos` and `npm` commands in this guide are the same. In the other commands, replace `.venv/Scripts/python.exe` with `.venv/bin/python`. Set `UV_SYSTEM_CERTS=true` if a corporate proxy signs your network's certificates.

These parts differ from Windows:

- **Data** is in `~/.local/share/ChiefOfStaff`. Set `COS_DATA_DIR` to use another folder.
- **Credentials** are in an encrypted file whose key is in your login keychain. See [Credentials](architecture.md#credentials). To run a second copy without touching your sign-ins, set both `COS_DATA_DIR` and `COS_SECRET_SERVICE`.
- **`cos service install`** registers a launchd agent in `~/Library/LaunchAgents` instead of a logon task.
- **Tests** use an in-memory credential store. Run `COS_LIVE_KEYCHAIN=1 .venv/bin/python -m pytest tests/test_keychain_vault.py` to check the real keychain. Never run it with a different `HOME`, because macOS then asks the user to reset their keychain.

`mypy` checks only the platform it runs on. If you change platform-specific code, run it with `--platform win32` and `--platform darwin`.

## Checks before a commit

```powershell
./.venv/Scripts/python.exe -m pytest        # hermetic; live-Lemonade tests skip if it is down
./.venv/Scripts/ruff.exe check .
./.venv/Scripts/python.exe -m mypy --strict src

cd desktop; npm test; npx tsc --noEmit
```

Tests block mutating calls to a running local Lemonade. Mark a deliberate live test with `@pytest.mark.live_lemonade`; its permission applies only to the test's initiating thread. Unit tests should use a fake or an HTTP transport stub.

Run `cos doctor --offline` to check the environment without waiting on Lemonade or connected services.

## Call measurements

`GET /usage` includes `call_metrics` for staged work in its selected time window.
`inference_calls` counts chat-model and routed completion invocations, while
`tool_calls` counts agent tool invocations. Each object reports `count`, `failed`,
and `duration_ms`.

Durations are summed client invocation time in milliseconds, including request and
response handling. Retries within one invocation contribute to its duration and count
as one call. Concurrent tools can have a combined duration greater than their enclosing
chat turn's wall-clock time. Tool duration includes the handler's work and external
waits. Embeddings and model work within tools have no separate inference count.
`call_metrics` is null when the period has no recorded measurements. Older
records without timings are excluded from the totals.

## Test a packaged upgrade

For the complete MSI installer, follow [Windows installer and releases](../releasing.md),
including clean-machine installation, live update and uninstall verification.
The script below rehearses the older ZIP/wheel packaging path.

```powershell
.\scripts\test_install_upgrade.ps1 -OldPackageZip C:\packages\ChiefOfStaff-0.1.30-preview.zip -NewPackageZip C:\packages\ChiefOfStaff-0.2.1-preview.zip
```

Installs the old wheel and Lemonade in a temporary directory, seeds an old database,
then runs the new installer twice with `-SkipApp -SkipService`. It checks upgraded
versions, that the old database and Lemonade configuration are preserved, and that a
rerun keeps a compatible runtime. Credentials and model-server discovery are
isolated and the real logon task is not stopped. Successful runs clean up; failures
keep their logs. Desktop installation, service startup, sign-in and inference still
need a separate smoke test.

## Source layout

```
src/chief_of_staff/
  cli.py  config.py  readiness.py  ...
  agent/  api/  auth/  briefing/  calendar/  connectors/  dedupe/  evals/
  integrations/  models/  net/  prompts/  scheduler/  search/  signals/  storage/

desktop/                        Tauri 2 + React shell (see desktop/README.md)
scripts/                        install, package, release, probes
```

## Further reading

- [Architecture](architecture.md) — the pipeline, the data store, credentials
- [Models and providers](models_and_providers.md) — model routing, the cloud gateway, the Lemonade sidecar
- [Command-line guide](command_line.md) — every setup and maintenance command
- [Repository guidance](../../AGENTS.md) explains implementation constraints.
