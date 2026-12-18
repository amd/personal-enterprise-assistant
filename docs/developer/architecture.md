# Architecture

[Documentation](../README.md) / [Developer setup](development.md) / Architecture

## Product scope

Chief of Staff prepares one person's workday from their connected accounts. It gathers
items within the user's scopes, groups related evidence into tasks, and ranks those tasks
for the briefing. Chat can explain a priority using its source items. Users can edit or
complete tasks and review proposed calendar changes. The service records briefing latency
and model usage per run.

This guide describes both the current reference implementation and the proposed Rust replacement design for issue [#103](https://github.com/amd/chief-of-staff/issues/103). The reference behavior remains authoritative until its Rust replacement has recorded parity evidence. The full migration contract and scenario inventory are in [Rust backend parity specification](rust_backend_spec.md) and [Rust backend test matrix](rust_backend_test_matrix.md).

```mermaid
flowchart LR
    Sources[Configured sources] --> Sync[Collect, group and rank]
    Sync --> Store[(Local SQLite database)]
    Store --> API[Local service API]
    API <--> Desktop[Tauri and React desktop]
    API <--> Chat[Conversation agent]
    Chat --> Gate[Calendar approval]
    Gate -->|User approves| Outlook
    Sync <--> Lemonade
    Chat <--> Lemonade
```

## Rust replacement architecture

The replacement retains the product boundaries in the diagram above. The desktop continues to use the local API, and the `cos` CLI and service use the same backend services. SQLite remains the local source of truth. Rust changes the implementation behind these boundaries while preserving the UI, public API, CLI, installer, and deployment-profile contract.

```mermaid
flowchart TB
    Desktop[Unchanged Tauri and React desktop] --> Api[Local API]
    Cli[cos and cosw launchers] --> CliLayer[CLI translation]
    Api --> Services[Shared backend services]
    CliLayer --> Services
    Services --> Domain[Portable domain rules]
    Services --> Storage[SQLite storage and migrations]
    Services --> Connectors[Connectors and sync]
    Services --> Agent[Models, chat, tools, and approvals]
    Services --> Search[Search and indexing]
    Services --> Platform[Platform interfaces]
    Platform --> Windows[Windows adapters]
    Storage --> Database[(Existing local SQLite data)]
    Connectors --> Sources[Connected sources]
    Agent --> Lemonade[Lemonade and cloud providers]
```

The `backend/` workspace begins with the `cos-backend` package. Its portable library owns domain rules, storage, service orchestration, API, CLI, connectors, models, agent behavior, search, and scheduling. The executable launchers call the same library. Platform code sits behind small interfaces for paths, credentials, process ownership, logon startup, clock and scheduling hooks, installer layout, and diagnostics. The Windows adapter implements the current product requirements without putting platform choices into domain rules.

The first vertical slice proves only a seeded read-only task path using portable domain and SQLite components. It then compares selected public API behavior. It grows through deterministic task ingestion on Windows before connected workflows, agent behavior, and packaging. Each slice starts with a reference observation and a failing Rust test, then records comparison evidence after the focused regression passes.

SQLite migration remains forward-only and atomic. Rust may not write a populated reference database until fixtures demonstrate opening it, preserving its data, recovering from an injected migration failure, and preserving user-owned task fields through resync. Existing credentials, chats, and pending approvals need explicit compatibility evidence before their writers are replaced.

Windows is the required integration target for this issue. The core stays portable through the adapter boundary. Future support for another operating system needs its own implementation and validation work.

## Reference implementation

A fixed LangGraph pipeline runs each morning at 7am local (24h lookback, 72h on
Mondays): it fans out across every configured source, deduplicates what it finds,
extracts and ranks tasks, and composes a briefing. A LangChain conversation agent built with `create_agent` and LangGraph checkpoints
then answers questions about it and can propose calendar changes.

A lighter pass (`task_refresh_minutes`, 30 by default) fetches, classifies, extracts
and re-ranks without composing a briefing, so something that lands mid-morning does
not wait for tomorrow. `briefing/rank.py`'s `rank_and_compose(..., narrate=False)` is
the split.

Both passes **read the diff of every pull request waiting on you** and write a review
(`briefing/review.py`, `code_review_on_sync`). The diff is hashed and compared before
any model is called, so an untouched PR costs one GitHub request.

**On a fresh install nothing syncs until you start it.** The service starts at logon,
before onboarding, so every scheduled job skips with
`sync.skipped reason=first_sync_pending` until the first sync is started by hand
from the desktop, `POST /sync` or `cos sync`. The desktop **Start first sync** button requests eight hours. Starting a sync sets
`sync.first_started` in the `settings` table. An install that already has a run or a
briefing counts as started. `GET /status` reports it as `first_sync_started`.

Three properties are enforced structurally:

**A failed source never takes down the briefing.** `connectors.registry.safe_fetch`
traps everything a connector can throw — including `SystemExit`, because the upstream
skill clients call `sys.exit(1)` on HTTP errors. Failure becomes graph state.

**Resync never duplicates a task and never overwrites your edits.** Task identity is
`(cluster of source items) × (intent from a closed vocabulary)` — never text, never a
hash of model output. User-owned columns (`status`, `suppressed`,
the `*_locked` flags) are not named in any resync statement.

**No calendar write reaches Outlook without explicit approval.** The agent only sees
`propose_*` tools; the functions that call Graph are private to `calendar/gate.py`,
enforced by an AST-walking test. Untrusted mail and Jira text shares a context with
those tools, so this is a security boundary.

## Where the data lives

One SQLite file, `%LOCALAPPDATA%\ChiefOfStaff\cos-v2.db`, holding tasks, evidence,
briefings, chat history and LangGraph checkpoints — so a pending calendar approval
survives a restart. **It contains mail bodies and Teams messages.** Source connectors contact their respective services. Configured cloud models receive
the context needed for their calls. See [web search](../web_search.md) for what a search sends. An older `cos.db` from before
0.2.0 is left untouched and not imported; `cos doctor` mentions it if present.

Main tables:

| table | holds |
|---|---|
| `items` | current state of every fetched thing, keyed `source:kind:external_id` |
| `item_revisions` | superseded content, one row per observed change |
| `tasks` | extracted tasks, keyed `(cluster of items) × intent` |
| `task_evidence` | which items justify which task |
| `task_history` | every field change, with actor and run id |
| `briefings` | one narrative per day |
| `runs`, `source_status`, `source_state` | per-run outcome, latency, high-water marks |
| `token_usage` | per-call model token accounting |
| `projects` | the user's projects: title, instructions, priority order |

**Task identity persists across days.** Tuesday's run updates Monday's task rows, so a task
carries its whole life. Day-over-day questions are answered from `runs` and the
history tables. `item_revisions` is written only when content changes, so re-fetching
an unchanged item creates no revision. Its signals can still change.

Chat reads from this store rather than re-fetching, which keeps an explanation
consistent with the briefing that produced it.

**Back up projects and manual task moves before recreating the database.** When testing a database change,
snapshot them first:

```powershell
./.venv/Scripts/python.exe scripts/projects_snapshot.py backup    # to %TEMP%\cos-projects
./.venv/Scripts/python.exe scripts/projects_snapshot.py restore   # newest snapshot
```

`restore` migrates first and is safe to repeat. After recreating the database:
restore, sync, then restore again to put manual moves back. Packaged installs use
`cos backup` instead ([command-line guide](command_line.md#backups)).

## Credentials

Nothing secret is written to the database, a config file, or a log. Storage picks a
backend by size:

- **≤1000 chars → Windows Credential Manager** via `keyring`.
- **larger → DPAPI-encrypted file** under the app data directory. Credential Manager
  caps a blob at 2560 bytes, and a real Graph token is ~5100 chars.

Both are read, and `set()` clears the other, so a stale copy can never win.

| Source | Flow |
|---|---|
| Model gateway | Deployment-specified authentication, with a verified key stored per account |
| Microsoft Graph (mail, calendar, people) | device code using the configured organizational sign-in flow |
| Teams | FOCI token swap, free once Graph is signed in |
| Personal Gmail | IMAP with a Google app password |
| Jira | Jira Cloud site, email and classic API token, or an organization-configured Jira MCP service |
| GitHub | fine-grained PAT; private repositories require read access to Metadata, Issues and Pull requests |
| Hacker News | none |

**Teams rides an API Microsoft does not support for third parties.** The connector
swaps the Graph refresh token for one scoped to
`api.spaces.skype.com`. Every failure becomes `AuthState.UNAVAILABLE` and the briefing
continues without it.

> **Do not "tidy" the Graph scope string.** The registration pre-authorizes exactly
> `Files.ReadWrite.All Sites.ReadWrite.All offline_access`. Requesting anything else —
> even scopes the token already carries — fails at sign-in with `AADSTS65002`.

## Local API security

The desktop shell gets its bearer token from `cos internal api-token`; the service
also checks the `Host` header (loopback does not stop DNS rebinding). CORS is no wider
than that `Host` allowlist. See [`desktop/README.md`](../../desktop/README.md) and
`api/security.py`.
