# Architecture

[Documentation](../README.md) / [Developer setup](development.md) / Architecture

## Product scope

Personal Enterprise Assistant prepares one person's workday from their connected accounts. It gathers
items within the user's scopes, groups related evidence into tasks, and ranks those tasks
for the briefing. Chat can explain a priority using its source items. Users can edit or
complete tasks and review proposed calendar changes. The service records briefing latency
and model usage per run.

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

## How it works

A fixed LangGraph pipeline runs each morning at 7am local (24h lookback, 72h on
Mondays): it fans out across every configured source, deduplicates what it finds,
extracts and ranks tasks, and composes a briefing. A DeepAgents conversation agent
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

**No calendar write reaches Outlook without explicit approval.** Chat can read meetings and propose changes. Only `calendar/gate.py` can apply approved proposals through Graph. An import boundary test enforces that restriction.

## Chat tools

The model chooses a tool by area and supplies its required `action`. The schemas and [chat prompt](../../src/chief_of_staff/prompts/chat.py) describe each operation. [Tool tests](../../tests/test_agent_tools.py) check the complete list.

| Tool | Actions | Purpose |
| --- | --- | --- |
| `task` | `list`, `get`, `create`, `edit`, `complete`, `move` | Read tasks and evidence, create tasks with notes, edit fields, mark tasks done or change their project. |
| `note` | `get`, `append`, `replace`, `delete` | Read, append or replace task, project or personal notes. Delete one task note by explicit note number, unique match today (local creation date), or sole note on the task. |
| `activity` | `search`, `recent` | Search synced items by relevance or list them by time window, source and author. |
| `calendar` | `upcoming`, `pending`, `find`, `assign_project` | Look up synced meetings or proposals and file a meeting locally. |
| `propose_calendar` | `create`, `update`, `move`, `cancel`, `accept`, `tentative`, `decline` | Propose one Outlook change for explicit approval. |
| `briefing` | `latest` | Read the latest briefing and source status. |
| `web` | `search` | Send a public query to hosted search. |

Use `task` with `action="create"` and a short `title` or an array of titles. Pass a named project in `project_id` or omit it for Unfiled. Save supporting context in `notes`, with one entry per title for distinct notes. An open task with the same title in that project is returned unchanged. The last returned task becomes the focus for follow-up questions.

Each action on existing tasks accepts a single ID or an array in `task_ref`. For example, `{"action":"move","task_ref":["R921","B305"],"project_id":"7WZ4"}` moves both tasks together. A batch write requires one shared change and the complete set of explicitly named tasks. If any ID fails validation, no tasks change.

For a proposed task or note write, chat checks the current request with a separate model call that excludes retrieved evidence, tools and prior turns. It reuses the result within the turn. The backend checks the action, scope and target before writing. Intent classification is probabilistic, and an ambiguous request may require clarification.

## Where the data lives

One SQLite file, `%LOCALAPPDATA%\ChiefOfStaff\cos-v2.db` (`~/.local/share/ChiefOfStaff/cos-v2.db` on macOS), holding tasks, evidence,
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

On macOS, `auth/keychain_vault.py` keeps every credential in one AES-GCM encrypted file under the app data directory, and the login keychain holds only its key. The app reads that key through Apple's `security` tool, so an updated or rebuilt app does not ask for the keychain password once per credential.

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
