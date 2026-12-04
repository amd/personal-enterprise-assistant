# Diagnostics

Opt-in, local, metadata-only tracing of install, startup and sync. Nothing is uploaded.

## Turning it on: `COS_VERBOSE`

| Value | Level | Adds | Python `logging` captured |
|---|---|---|---|
| `0` / unset | off | — | — |
| `1` | basic | startup, CLI exit code, sync stages, native/React, all failures | `WARNING`+ |
| `2` | detailed | every API request and model call | `INFO`+ |
| `3` | debug | framework debug records (httpx, uvicorn, LangChain) | `DEBUG`+ |

1. `COS_VERBOSE`, if set, wins.
2. Otherwise the number in `%LOCALAPPDATA%\ChiefOfStaff\diagnostics.enabled`
   (no number = `2`). Use this file for users without admin rights, and for the
   logon task, which does not see terminal environment variables.
3. Otherwise off.

The level is read at process start, so restart the app and backend after changing it.

```powershell
$env:COS_VERBOSE = '2'; cos sync   # one-off CLI trace
```

After reproducing the problem, review `%LOCALAPPDATA%\ChiefOfStaff\logs\ChiefOfStaff-diagnostics.log` before sharing it.

## What is and is not recorded

Recorded: event names, timings, IDs, counts, route templates, model names, status
codes, exit codes, exception types and frame locations.

Never recorded: message text, prompts, responses, request bodies, headers, query
strings, exception messages, or secrets. Installer transcripts can still contain
tool error output, so review the log before sharing it outside the team.

## Adding trace points (developers)

Use `chief_of_staff.diagnostics`:

- `record(event, **fields)`: lifecycle events (level 1+).
- `detail(event, **fields)`: per-request or per-item events (level 2+).
- `failure(event, exc)`: errors (level 1+).

Field values must be metadata only (see `_METRICS` and the allowlist in
`record_event`). The native app (`desktop/src-tauri/src/diagnostics.rs`) parses the
level the same way and records everything from level 1.
