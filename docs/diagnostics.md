# Diagnostics

## Find the support log

In **Settings → About**, select **Open log file** to view `cos.log`. On Windows this opens Notepad directly. Choose **Show in File Explorer** to select the same file in its folder. Click the path and press Ctrl+C to copy it into an attachment dialog. This is the single rolling service log. Other files in the folder may contain separate diagnostic traces. The service records startup, syncs, source fetches, stage timings, model activity and failures as they happen. Routine activity is marked `INFO`, degraded or missing results are marked `WARNING`, and failed operations are marked `ERROR`. Successful HTTP polling is omitted. The service prunes entries older than 24 hours at startup and every minute, including while idle. The live file has a 10 MiB limit, so very busy systems may retain less history.

Follow a sync by searching for its `run_id`. Check the fetch results for each source, then the stage timings and final outcome. Graph retries include the operation, attempt number, elapsed time and delay. Failed HTTP requests use route templates or fixed operation names to avoid recording personal URLs. Exception frames show file names, functions and line numbers. Routine scheduler messages are omitted.

If a sync fails, start with `sync.finished`. The reason `no_eligible_sources` means nothing could be fetched. Look at `fetch.selection` for the number of account-based connections, pending accounts, accounts requiring sign-in and unconfigured connectors. Independent connectors report `source.unconfigured` separately. The reason `all_attempted_sources_failed` means sources were available but every attempted fetch failed. Skipped sources have their own count.

Settings and onboarding events identify the section and flag empty or failed onboarding. Connection attempts report the provider without account identities or credentials.

For either log button, match `desktop.action` entries by `request_id`. A `launched` result means Windows accepted the launch. It cannot confirm that the external window stayed responsive. These events require a running local service.

A background worker writes the log and removes expired records. If storage stalls and the queue fills, the app continues running and records how many entries it dropped when the writer catches up.

To share the log, copy the file and review the copy before attaching it to a support request. The live file continues to change. Nothing is sent automatically. Separate diagnostic tracing remains opt-in.

## Diagnostic tracing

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
