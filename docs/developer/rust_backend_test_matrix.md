# Rust backend test matrix

This matrix is the evidence index for issue [#103](https://github.com/amd/chief-of-staff/issues/103). It records behavioral comparison between the fixed Python reference and the Rust backend. It does not claim that a scenario passed until a command, revision, environment, and result are entered.

## Reference record

| Field | Value |
| --- | --- |
| Reference revision | `33b418cb9631dee48584fcd0e5996a55d6993596` |
| Reference release | v0.3.15 |
| Captured inventory | 73 OpenAPI operations, 67 paths, 61 CLI leaves, 24 migrations |
| Baseline suite | The [Windows parity procedure](windows_parity.md) will hold execution results when they are available. |
| Known reference failures | OpenAPI voice body format discrepancy and a strict mypy `bytes | None` error in `files_images.py` line 169. |

## Evidence rules

Each completed row records the reference and Rust revisions, fixture name and checksum, command, operating-system build, result, and artifact location. Record any normalization of generated values. A simulated result must name the fake connector or model. A live run must state that it used an authorized account and omit private output.

`Planned` means that no pass claim exists. `Running`, `Passed`, `Failed`, `Blocked`, and `Untested` require a dated evidence entry in [Windows parity](windows_parity.md). Existing reference failures remain separate from Rust results.

## Fixture and comparison harness

| Scenario | Reference result | Rust result | Status | Evidence |
| --- | --- | --- | --- | --- |
| Isolated data directory, credential store, deployment profile, fixed clock, and network fakes | Planned | Planned | Planned | `TBD` |
| Captured API and CLI inventory detects unexpected omission or addition | Planned | Planned | Planned | `TBD` |
| Response, CLI, SSE, database, and side-effect comparator normalizes only documented generated values | Planned | Planned | Planned | `TBD` |
| No test contacts a real account, mutates a real install, or downloads user files | Planned | Planned | Planned | `TBD` |

## Startup, UI, API, and CLI

| Scenario | Reference result | Rust result | Status | Evidence |
| --- | --- | --- | --- | --- |
| `cos serve` starts the local service and health endpoint | Planned | Planned | Planned | `TBD` |
| Seeded read-only task and local API comparison, including authentication, validation and task ordering | Reference API | Rust parity server | Passed | [Windows run](windows_parity.md#windows-checkpoint-on-2026-12-18) |
| Tauri shell obtains the API token through `cos internal api-token` and unchanged UI renders service data | Planned | Planned | Planned | `TBD` |
| Bearer authentication, Host and Origin checks, and CORS preflight | Planned | Planned | Planned | `TBD` |
| OpenAPI document, generated TypeScript types, route methods, response shapes, status codes, and errors | Planned | Planned | Planned | `TBD` |
| SSE connection, event order, reconnect behavior, and error behavior | Planned | Planned | Planned | `TBD` |
| All 61 CLI leaves, stable output, exit codes, and UTF-8 output | Planned | Planned | Planned | `TBD` |
| `cos.exe`, `cosw.exe`, service startup, and desktop launch race handling | Planned | Planned | Planned | `TBD` |

## Storage, recovery, and task state

| Scenario | Reference result | Rust result | Status | Evidence |
| --- | --- | --- | --- | --- |
| Empty database creation, numbered migrations, and atomic migration failure | 24 migrations | Reopened in both directions, injected failure rolled back in Rust | Passed | [Windows run](windows_parity.md#windows-checkpoint-on-2026-12-18) |
| Open populated reference database and preserve rows, indexes, settings, projects, and history | Planned | Planned | Planned | `TBD` |
| Backup, restart, restore, and interrupted migration recovery | Planned | Planned | Planned | `TBD` |
| Task key, intent, evidence hash, deduplication, aliases, revision, and signal refresh | Planned | Planned | Planned | `TBD` |
| User edits, status, completion, suppression, locks, project placement, and resync preservation | Planned | Planned | Planned | `TBD` |
| Concurrent request, scheduler, agent, and calendar storage access | Planned | Planned | Planned | `TBD` |
| UTC storage, local display boundaries, daylight saving, and event versus record timestamps | Planned | Planned | Planned | `TBD` |
| Credentials, model choices, chats/checkpoints, and pending approvals survive upgrade | Planned | Planned | Planned | `TBD` |

## Early Windows ingestion integration

| Scenario | Reference result | Rust result | Status | Evidence |
| --- | --- | --- | --- | --- |
| Replay normalized mail, edit with the CLI, restart, replay and ingest a second message | Python collection | Rust ingestion and CLI | Passed | [Windows run](windows_parity.md#windows-checkpoint-on-2026-12-18) |
| Show both resulting task titles through the unchanged desktop | Both visible | Both visible, fewer controls overall | Passed | [Display check](windows_parity.md#windows-checkpoint-on-2026-12-18) |
| First sync with scripted mail produces one task and evidence in the UI and `cos tasks list` | One task and source excerpt | One task and source excerpt | Passed | [Simulated desktop run](windows_parity.md#manual-sync-on-2026-12-18) |
| Edit the task, restart, resync, and retain exactly one edited task | One edited task with title lock | One edited task with title lock | Passed | [Simulated desktop run](windows_parity.md#manual-sync-on-2026-12-18) |
| Add a second independent message and produce two tasks | Two tasks and distinct excerpts | Two tasks and distinct excerpts | Passed | [Simulated desktop run](windows_parity.md#manual-sync-on-2026-12-18) |
| One source fails while healthy sources still update | Planned | Planned | Planned | `TBD` |
| First-sync gate blocks scheduled work until an explicit start | Planned | Planned | Planned | `TBD` |

## Synchronization and connectors

| Scenario | Reference result | Rust result | Status | Evidence |
| --- | --- | --- | --- | --- |
| Manual sync, refresh sync, scheduled daily sync, run history, source status, and briefing creation | Planned | Planned | Planned | `TBD` |
| Outlook mail, calendar, people, files, shared documents, and OneNote | Planned | Planned | Planned | `TBD` |
| Teams, including unavailable-service behavior and source-derived participant state | Planned | Planned | Planned | `TBD` |
| GitHub, Jira API, Jira MCP, Hacker News, Gmail, and local files | Planned | Planned | Planned | `TBD` |
| Pull-request review, deduplication, retry, rate-limit, malformed input, and connector failure isolation | Planned | Planned | Planned | `TBD` |
| Authorized live connector checks | Untested | Untested | Untested | `TBD` |

## Tasks, projects, briefings, search, and indexing

| Scenario | Reference result | Rust result | Status | Evidence |
| --- | --- | --- | --- | --- |
| Task list, filters, detail, history, edit, complete, suppress, reopen, and project assignment | Planned | Planned | Planned | `TBD` |
| Project ordering, matching, manual move, and resync preservation | Planned | Planned | Planned | `TBD` |
| Briefing composition, ranking, narrative, source failure, and refresh without narrative | Planned | Planned | Planned | `TBD` |
| FTS query escaping, vector retrieval, empty index, fallback, and evaluation commands | Planned | Planned | Planned | `TBD` |
| Text, image, and document indexing, batching, retry, reindex, and vector preservation | Planned | Planned | Planned | `TBD` |

## Models, chat, tools, approvals, and voice

| Scenario | Reference result | Rust result | Status | Evidence |
| --- | --- | --- | --- | --- |
| Model catalogue, routing profiles, assignment validation, retry, token budget, and usage attribution | Planned | Planned | Planned | `TBD` |
| Lemonade attach, launch, ownership, context configuration, model discovery, and provider key recovery | Planned | Planned | Planned | `TBD` |
| Multi-turn chat, persisted history, tool calls, public web search, cancellation, and usage timing | Planned | Planned | Planned | `TBD` |
| Calendar proposal, explicit approval, separate apply, rejection, expiry, and restart persistence | Planned | Planned | Planned | `TBD` |
| No agent route can perform a calendar write without the approval gate | Planned | Planned | Planned | `TBD` |
| Voice recording, transcription, error handling, and API upload contract | Planned | Planned | Planned | `TBD` |

## Diagnostics, configuration, and security

| Scenario | Reference result | Rust result | Status | Evidence |
| --- | --- | --- | --- | --- |
| Deployment profile validation, precedence, reload, and protected update repository selection | Planned | Planned | Planned | `TBD` |
| Secret-store fallback and cleanup, redaction, and metadata-only diagnostics | Planned | Planned | Planned | `TBD` |
| `COS_VERBOSE`, log rotation, service logs, doctor output, readiness, and offline operation | Planned | Planned | Planned | `TBD` |
| Invalid authentication, malformed input, unavailable dependencies, and safe error responses | Planned | Planned | Planned | `TBD` |

## Installer and release integration

| Scenario | Reference result | Rust result | Status | Evidence |
| --- | --- | --- | --- | --- |
| Generic per-user x64 MSI builds with Rust-only backend payload and existing updater signature metadata | Planned | Planned | Planned | `TBD` |
| Clean Windows install, onboarding, offline use, service startup, and interrupted setup recovery | Planned | Planned | Planned | `TBD` |
| Upgrade populated reference installation, in-app signed update, retained data, credentials, chats, and model settings | Planned | Planned | Planned | `TBD` |
| Invalid signature rejection, shutdown failure rollback, repair, silent paths, uninstall, and data-clear choice | Planned | Planned | Planned | `TBD` |
| Stable upgrade identity, updater key, installer action order, and artifact database checks | Planned | Planned | Planned | `TBD` |
| Downstream wrapper with synthetic deployment profile packages the generic MSI without rebuilding the application | Planned | Planned | Planned | `TBD` |

## Completion evidence

Issue #103 can move to maintainer review only after every applicable row contains evidence or a documented, approved deviation. Any blocked or untested live integration remains visible in the final pull-request description.
