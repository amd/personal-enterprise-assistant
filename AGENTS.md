# Working on Chief of Staff

Chief of Staff turns activity from connected accounts into a daily briefing and a task list. The current reference app and `cos` CLI share the Python pipeline and SQLite store. The target architecture is documented in [Architecture](docs/developer/architecture.md). Start with the [user workflow](README.md) or the architecture guide.

## How to work

1. **Define the outcome.** State in one sentence what changes for the user. For internal work, name the behavior to preserve or the metric to improve. Decide how to verify it.
2. **Search and reuse.** Before writing code, look for similar behavior in the app, CLI, tests, scripts and docs. Name the closest match and check its callers. Reuse it or extend it where it fits. Before adding a new implementation, explain what's missing and why the existing one can't cleanly cover it. Keep each rule in one place. For example, fix search ranking in the backend shared by chat and the CLI.
3. **Reproduce the problem.** For a bug, start with a failing test or a repeatable example. Add regression coverage where practical. Never weaken a test to make it pass. Understand why a result changed before updating expectations.
4. **Keep the change focused.** Make the smallest complete change. Include only the supporting work it needs. Leave out unrelated cleanup and abstractions for hypothetical uses.
5. **Check the result.** Exercise the affected workflow and a likely failure case. Inspect visual changes in the running app. For performance claims, compare the same workload on the same hardware before and after. Review the whole diff.
6. **Report what you verified.** Summarize the change, which checks passed, failed or skipped, and what remains untested. Distinguish simulated tests from live runs.

## Rust backend rewrite workflow

These rules apply to work for issue [#103](https://github.com/amd/chief-of-staff/issues/103). The issue, [Rust backend parity specification](docs/developer/rust_backend_spec.md), [Rust backend test matrix](docs/developer/rust_backend_test_matrix.md), and [Windows parity procedure](docs/developer/windows_parity.md) are the shared scope and evidence record.

1. Compare against the fixed reference revision `33b418cb9631dee48584fcd0e5996a55d6993596` until the issue documentation records an approved replacement reference. Keep known reference failures separate from Rust failures.
2. Assign each contributor a defined scenario and exclusive files or worktree. Report changed artifacts, commands, evidence, remaining gaps, and `PASS`, `BLOCKED`, or `FAILED`.
3. Start every behavior change with a reference observation and a failing Rust unit, integration, or contract test. Implement the smallest behavior that passes, then run focused regressions before continuing.
4. Run reference and Rust programs against independent copies of the same synthetic data, fixed clock, scripted connector replies, and scripted model replies. Compare normalized HTTP and SSE output, CLI output and exit codes, database invariants, and side effects. Record the revisions, commands, inputs, normalizations, environment, and result in the parity record.
5. Begin executable integration coverage with Windows task ingestion. Verify first sync, evidence, desktop and CLI task visibility, edit, restart, resync, a second independent item, and isolation of a failed source before expanding the migration.
6. Keep platform services behind narrow interfaces. Windows remains the required integration target. Do not add platform-specific business rules to portable domain or service code.
7. Preserve the existing desktop API token bridge, local API security checks, public REST and CLI contracts, SQLite data, calendar approval boundary, MSI upgrade identity, signed updater metadata and trust, and deployment-profile wrapper behavior unless the issue records an approved deviation.
8. Do not use real accounts, real credentials, user data, or a real installation in automated tests. Mark authorized live connector checks separately as untested until evidence is recorded.
9. Use one aggregate draft pull request for the issue. Do not merge or enable auto-merge. Keep unrelated feature work out of its commits.

## Where to start

- Use Python 3.12+, strict mypy and Ruff with `DTZ`. See [Developer setup](docs/developer/development.md) for installation and worktree isolation.
- Before changing the UI, read the [design language](docs/design_language.md). Follow Windows conventions and reuse existing components, hooks and tokens. Keep the contrast checks in `tests/test_design_tokens.py`.
- When an API response shape changes, update `src/chief_of_staff/api/schemas.py` and regenerate the [desktop contract](desktop/README.md#the-contract) from it.
- For connections and model routing, see [deployment profiles](docs/deployment_profiles.md) and [models and providers](docs/developer/models_and_providers.md).
- For installer changes, follow the [Windows release guide](docs/releasing.md).

## Hard constraints

Preserve these behaviors and keep their numbers stable for references in code and tests. Gaps reflect the switch to [direct model dispatch](src/chief_of_staff/models/router.py). Implementation comments explain the failure cases. Python module paths below start at `src/chief_of_staff/`.

### Credentials, local API and calendar

- **#1** Keep `SCOPES` in `auth/graph_auth.py` exactly `Files.ReadWrite.All Sites.ReadWrite.All offline_access`. Adding even a permission present in the issued token can break sign-in with `AADSTS65002`.
- **#6** Store secrets only through `auth.secrets.SecretStore`. Credential Manager caps blobs at 2,560 bytes, so large tokens use DPAPI. Keep the read fallback and clear the old copy when a write switches stores. Never print a secret or prefix. If needed, report only its length and a 12-character SHA-256 fingerprint.
- Keep [diagnostics](docs/diagnostics.md) metadata-only. `COS_VERBOSE` (0–3) overrides the `diagnostics.enabled` marker. Use `record` for lifecycle events, `detail` for requests at level 2 or higher, and `failure` for errors. Use synthetic data in tests and examples.
- The local API records human consent at `POST /approvals/{id}/approve`. Preserve bearer authentication and the Host and Origin checks in `api/security.py`. CORS must use the same `allowed_origins()` list with `allow_credentials=False` so the dev UI can preflight requests without widening access.
- Expose only `propose_*` calendar tools to the agent. Require explicit user approval. Keep approval and application separate. Only `calendar/gate.py` may write to Outlook.
- **#11** Request `Prefer: outlook.timezone="UTC"` for Graph calendar reads and reject unexpected zones. `parse_iso` assumes UTC for naive times. Reject proposed times without explicit offsets in `calendar/args.py` to avoid moving meetings by hours.

### Tasks, storage and CLI

- Build `task_key` from a stable cluster and an intent from a fixed list. Never use model prose in the key. Merge through `cluster_alias` and leave existing `cluster_key` values intact.
- Resync must respect locks and never assign `status`, `completed_at`, `suppressed`, `user_touched_at` or `*_locked` fields. See `USER_OWNED` and `RESYNC_SQL` in `storage/tasks_repo.py`. Use `assign_project` for automated placement.
- Derive `i_authored`, `awaiting_me` and `from_chain` from source data in connectors. Never ask a model to infer them. Chain distance `0` means self, so check for `None` explicitly.
- Refresh signals on every sighting, even when content is unchanged. Exclude signals from `content_hash` so a logic change never creates a false revision.
- Use timezone-aware datetimes and store UTC ISO 8601 with a trailing `Z`. Keep event times (`occurs_at`, `ends_at`) separate from record times (`created_at`, `updated_at`).
- **#10** Use numbered, forward-only migrations. Let `storage/migrate.py` split SQL statements. `executescript` implicitly commits and breaks migration atomicity. See `test_migration_is_atomic`.
- **#19** Serialize concurrent access to a shared SQLite connection with `storage.db.guard(conn)`. Parallel agent tools and the calendar gate need the same lock.
- **#20** Call `cli._force_utf8()` before creating the Windows console to preserve Unicode.

### Connectors

- **#9** Implement `Connector` and register with `@register(SOURCE)`. Return a failed `FetchResult` on errors in `fetch()`. Keep the `BaseException` catch in `safe_fetch` for clients that raise `SystemExit`, and re-raise `KeyboardInterrupt`.
- **#12** For Hacker News topic searches, set `typoTolerance=false` and `restrictSearchableAttributes=title` to avoid unrelated matches.
- **#13** Anonymous GitHub requests share a quota by IP. On a 403, check for `X-RateLimit-Remaining: 0` before diagnosing permissions.
- **#14** Parse Jira MCP timestamps such as `2026-09-15 05:00:25 UTC` with `connectors.jira.parse_stamp`.
- **#15** Match Teams participants by object ID via `FetchContext.chain_ids`. Report an unavailable Teams API as `AuthState.UNAVAILABLE` so other sources can finish.
- **#33** Keep OneNote read-only even when the Graph token permits writes. The personal list omits shared notebooks. Use `getRecentNotebooks(includePersonalNotebooks=true)` and resolve the SharePoint site from `oneNoteWebUrl` in `connectors/onenote.py`.

### Models and usage

- **#4** Completion requests name the assigned model directly. Check `is_dispatchable()` in `models/catalogue.py`. Cloud providers must support OpenAI chat completions. Anthropic registrations serve `/v1/messages`, which this path cannot call.
- **#5** Lemonade appends `/chat/completions` to the configured gateway base URL. Check the provider-specific path for missing or repeated segments on a 404.
- **#25** Populate pickers from `available` in `GET /models`. The assignment rows show only current selections. Reuse `available_models()` to require the `chat` label and exclude `collection.router` entries. Determine placement from `cloud_provider`. `owned_by` is unreliable.
- **#26** Read the wire format from `cloud.providers` in `/api/v1/system-info`. Keep the provider prefix on cloud registry names in the picker, assignments and requests. The same bare model name can belong to incompatible providers.
- **#17** Use [`probe_tool_support`](src/chief_of_staff/models/assignments.py) only for cloud chat assignments. Support can change, and local probes can evict a running model. Distinguish refusals from throttling or outages using the status and structured response. Never match error wording. Apply `tool_params` only to requests that include tools.
- **#27** Use `models.assignments.reassign` to validate against the live catalogue, update cached settings in place, persist the override and roll back on failure. Clearing the cache leaves running schedulers and routers on old settings. Restore saved overrides at CLI and API startup.
- Model reads may show partial data. Unverified assignments must fail without changing settings. [Assignment tests](tests/test_api_models.py) distinguish an unreachable server (503) from a server that cannot confirm the choice (502).
- **#7** Allow for Qwen3 thinking tokens. A small budget can produce empty content with `finish_reason="stop"`. Treat that as failure.
- **#8** Honor `ModelSpec.budget_param`. Some gateways return HTTP 426 for `max_tokens` and require `max_completion_tokens`.
- **#21** A running `lemond` can block a second process via a Windows mutex even on a different port. Let `LemonadeSupervisor` try to attach before spawning. Stop only processes it started.
- **#29** Check the loaded `context_length` in `/api/v1/models`. Local chat may load with only 4,096 tokens despite a much larger model limit. Use `cos lemonade context-setup` to apply `chat_context_size` and verify the result.
- **#36** Runtime keys disappear on Lemonade restart. Reconcile verified accounts through `models/configured_gateways.py` and check `models_discovered` even if registration succeeds.
- For shared provider keys, use `models.provider.resolve_key` at call time. It checks `LEMONADE_<PROVIDER>_API_KEY` first, then the vault entry mapped by `KEY_NAME`. Never copy keys between accounts or providers.
- **#28** Attribute usage by tag in `token_usage`. Lemonade logs include other clients and omit the calling tag, so use them only as a cross-check.
- Track input, cached input and output separately. [Chat turns](src/chief_of_staff/agent/conversation.py) bypass `ModelRouter.on_complete`. Keep `Conversation._record_usage` so each turn includes all tool rounds without counting earlier turns again.

### Search and embeddings

- Use [`search.build`](src/chief_of_staff/search/__init__.py) for both `search_items` and `cos eval retrieval`. Chat can report a keyword fallback via `build_safe`. An empty vector index must return no vector hits. Evaluations must use the requested backend.
- **#24** Pass user text through `search.keyword.match_expression` for FTS5. It quotes tokens and joins them with `OR` so punctuation cannot become query syntax.
- **#22** The llama.cpp physical batch limit applies per input. A single long message can fail a batch of one. Preserve chunking and shorter retries in [the indexer](src/chief_of_staff/search/indexer.py). Use `cos lemonade embed-setup` to adjust the batch limit within the model's context window.
- **#23** Only the `llamacpp` and `flm` recipes support embeddings here. Chat and embeddings have separate type slots, but `flm`, `ryzenai-llm` and NPU-backed `whispercpp` can evict each other on the NPU.
- **#30** Reject cloud recipes even when labeled for embeddings. Use `ModelSettings.embedding_model` with `/api/v1/embeddings` and keep it separate from completion tags.
- **#31** For EmbeddingGemma 2, check the selected llama.cpp backend in `resources/backend_versions.json` against the b11452 minimum. Backends in the same Lemonade release can ship different builds.
- **#34** Register vision models through `/api/v1/pull` with a `user.` name and top-level `mmproj`. Without the projector the text tower can load successfully while images fail. Use the same model for text and images.
- **#32** Set `LLAMA_MEDIA_MARKER` on `lemond` so its child inherits the marker used by `models/router.py` (`<__media__>`). Verify two different images produce different vectors. A valid response can embed just the marker text.
- **#35** `ItemVectorsRepo.put_many` replaces all vectors for an item. Pass both `pictures` and `embed_images` when the CLI or scheduler reindexes an image-capable item, or a text refresh will delete its image vectors.

## Documentation

- Write each Markdown paragraph or list item on one source line and let the editor wrap it. Preserve meaningful line breaks in code blocks, tables and other structured content.
- Extend the relevant guide in `docs/`. Use lowercase Markdown filenames with underscores, preserving `README.md` and initialisms such as `LLM_gateway_setup.md`.
- Put screenshots in `docs/images/`, diagrams in the guide and distribution assets with packaging scripts. Keep temporary specs, verification evidence and release drafts in their ignored directories.

## Verify

Run focused tests while working, then the relevant checks from [Developer setup](docs/developer/development.md#checks-before-a-commit).

```powershell
./.venv/Scripts/python.exe -m pytest
./.venv/Scripts/ruff.exe check .
./.venv/Scripts/python.exe -m mypy --strict src

Push-Location desktop
npm test
npx tsc --noEmit
Pop-Location
```

Choose [CLI checks](docs/developer/command_line.md) for the affected workflow. Live Lemonade tests can skip when the server is down.

- Check connections with `cos doctor` and `cos auth status`. For a live mail check, `cos fetch outlook_mail --limit 10` reads real messages. Keep the output private.
- Check assignments with `cos lemonade policy` and indexing with `cos index status`.
- Run `cos eval retrieval --backend fts5 --k 3` offline or use `--backend all` with Lemonade.
