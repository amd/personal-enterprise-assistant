# Rust backend parity specification

This specification governs issue [#103](https://github.com/amd/chief-of-staff/issues/103), which replaces the Python backend that serves the unchanged desktop application and the `cos` command-line interface with Rust.

## Reference baseline

The fixed comparison reference is `origin/main` commit `33b418cb9631dee48584fcd0e5996a55d6993596`, release v0.3.15. The baseline was captured before implementation began. Its inventory contains 73 OpenAPI operations over 67 paths, 61 CLI leaves, and 24 migrations. See [Windows parity](windows_parity.md) for the comparison procedure and future evidence record.

The reference build exposed two existing failures that must remain separately recorded until resolved. The OpenAPI voice upload schema describes its body as binary where the check expects the prior representation. Strict mypy reports a `bytes | None` versus `bytes` error in `files_images.py` line 169. Neither result establishes a Rust regression.

## Outcome and boundaries

The released application must retain its existing desktop UI, local REST and SSE behavior, CLI behavior, data, credentials, scheduled work, installer experience, update trust, and downstream wrapper compatibility. The final installed backend contains Rust executables and does not ship Python or Python helper processes.

Windows is the required integration environment. The core must avoid platform-specific business rules so a future platform adapter can support another operating system. Implementing or validating that future adapter is outside this issue.

The existing Python implementation is the behavioral reference while the migration is underway. It is not a second long-term backend. The aggregate pull request remains unmerged until the documented parity evidence is ready for maintainer review.

## Public contracts

The following contracts must remain compatible unless an intentional deviation is recorded in issue #103 and approved by a maintainer.

| Contract | Required behavior |
| --- | --- |
| Desktop | The React UI and Tauri shell remain unchanged. The shell continues to obtain a bearer token through `cos internal api-token`. |
| Local API | Route paths, methods, response shapes, status codes, authentication, Host and Origin validation, CORS behavior, SSE event semantics, and error responses match the reference. The committed OpenAPI document and generated desktop types remain synchronized. |
| CLI | Existing command names, arguments, exit codes, stable output, UTF-8 behavior, and launcher names remain available. |
| Persistent state | A populated reference installation can upgrade without losing tasks, user edits and locks, projects, settings, credentials, model selections, chats, pending approvals, or recoverable data. |
| Safety boundaries | Calendar tools may propose only. Explicit approval and a separate apply operation remain required before an Outlook write. Secrets and diagnostics retain their existing data-protection rules. |
| Distribution | The generic per-user MSI, stable upgrade identity, signed updater metadata and trust, and the downstream deployment-profile wrapper contract remain valid. |

## Proposed Rust layout

`backend/` contains the Rust workspace. The first package is `cos-backend`, with one portable library and binary launchers introduced as the public launcher surface is migrated.

| Area | Responsibility |
| --- | --- |
| `domain` | Stable task keys, intent vocabulary, content and evidence rules, time and validation types, and other business rules shared by every entry point. |
| `storage` | SQLite connection lifecycle, forward migrations, transactions, repositories, backup and recovery operations. |
| `api` | Local HTTP routes, OpenAPI generation, authentication boundary, SSE, request validation, and response mapping. |
| `cli` | Commands that invoke the same library services as the API and preserve their public command contract. |
| `sync` | Connector coordination, deduplication, task extraction and ranking orchestration, scheduled and manual runs. |
| `models` and `agent` | Model routing, usage accounting, chat turns, tool dispatch, and approval-safe calendar proposals. |
| `search` | FTS, embeddings, indexing, retrieval, and evaluation. |
| `platform` | Narrow interfaces for paths, credentials, process control, startup registration, local scheduling hooks, and platform diagnostics. |
| `platform_windows` | Windows implementation of the platform interfaces. It may contain platform APIs but no product business rules. |

The service, CLI, scheduler, and agent call shared library services. HTTP handlers and CLI argument parsing only translate public input and output around those services.

## First vertical slice

The first executable slice creates the portable backend package and proves a read-only task path before broader migration work. It uses a seeded reference-compatible database and compares only the selected public task and local API behavior. It must not change the released application or claim feature completeness.

The portable domain layer owns stable `task_key`, `evidence_hash`, and the closed `Intent` vocabulary. Storage construction, migration behavior, and mutation APIs are introduced only when their corresponding contract tests and migration fixtures are ready. Each blocking database operation owns its connection. Use immediate transactions to serialize writes and never hold a database transaction across a network call.

The slice begins with failing Rust storage and API contract tests. It then compares the read-only task endpoint and the corresponding CLI list behavior against isolated reference fixtures. It does not establish ingestion, mutation, migration compatibility, or recovery until each has dedicated fixtures and tests.

## Platform adapters

Platform code is called through narrow interfaces that represent needed behavior rather than an operating system.

| Interface | Windows implementation requirement |
| --- | --- |
| Paths and environment | Resolve current data, logs, deployment, runtime, and install locations with the existing precedence rules. |
| Secrets | Read existing credential storage and encrypted-file formats before writing a compatible replacement. Never emit a secret or prefix in diagnostics. |
| Process and startup | Start and stop only owned processes, preserve existing logon behavior, and retain launch-race handling. |
| Clock and scheduling | Obtain local zone and schedule daily and refresh jobs without changing stored UTC conventions. |
| Installation | Expose the launcher and runtime layout expected by the existing Tauri shell and MSI lifecycle. |
| Diagnostics | Write metadata-only events and preserve the existing verbosity controls. |

## State, concurrency, migration, and recovery

SQLite remains the source of truth. Business operations own transactions and make user-owned task fields unavailable to automated resync updates. Concurrent callers serialize access according to the current database guarantees. Event time remains distinct from record time, and stored timestamps remain UTC ISO 8601 values with a trailing `Z`.

Migrations are numbered, forward-only, and atomic. Before any Rust migration writes a populated reference database, a test fixture must demonstrate opening it, preserving its data, completing the migration, and recovering safely from an injected failure. Backup and restore paths must be tested from a populated fixture. A reference LangGraph checkpoint needs an explicit compatibility decision backed by test evidence before its writer is replaced.

## Delivery phases

| Phase | Deliverable and gate |
| --- | --- |
| 0. Reference | Fixed SHA, command and API inventory, deterministic fixtures, and the parity matrix. |
| 1. Foundation | Rust workspace, portable domain and storage primitives, local API startup, and contract-test harness. |
| 2. Task ingestion | Synthetic connector input through first sync, task creation, evidence, user edit, restart, resync, and failed-source isolation on Windows. |
| 3. Core workflows | Tasks, projects, briefings, search, indexing, manual and scheduled sync, CLI, and diagnostics with old-versus-new evidence. |
| 4. Connected workflows | Each connector, model route, chat, tools, approvals, voice, usage, and calendar safety boundary with isolated contract tests. |
| 5. Distribution | Rust-only runtime payload, clean install, upgrade, signed update, rollback, repair, uninstall, and deployment-profile wrapper evidence. |
| 6. Final comparison | Complete matrix, full suites, Windows integration results, discrepancy decisions, and aggregate PR review. |

## Test-driven working method

For each scenario, first reproduce the reference behavior using an isolated fixture. Add a failing Rust unit, integration, or contract test. Implement the smallest Rust behavior that passes it. Run the focused test and the relevant regression tests, then record comparison evidence in the matrix.

The comparison harness runs the reference and Rust versions with independent copies of identical synthetic state, a fixed clock, scripted connector replies, and scripted model replies. It compares normalized HTTP responses, SSE events, CLI output and exit codes, selected database invariants, and side effects. Generated identifiers, timestamps, paths, and process identifiers may be normalized only when the normalization is documented with the evidence.

Authenticated synchronization is not a prerequisite for a scenario to pass. It remains separately marked untested until a permitted live integration run records its result. Tests never access a developer's real account, installation, credential store, or data directory.

## Agent workflow

Issue #103 is the single scope contract. The work uses one aggregate draft pull request targeting `main`. Each contributor owns named files or a defined scenario and reports changed files, tests, evidence, and remaining gaps. Do not merge or enable auto-merge.

Update this specification when a public contract, architecture decision, migration strategy, or approved deviation changes. Update [Windows parity](windows_parity.md) and [Rust backend test matrix](rust_backend_test_matrix.md) as scenarios become runnable and evidence is produced.
