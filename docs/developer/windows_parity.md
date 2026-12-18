# Windows comparison procedure

Compare the candidate with [the fixed reference](https://github.com/amd/chief-of-staff/commit/33b418cb9631dee48584fcd0e5996a55d6993596). Use separate working directories, database copies, credential stores and model settings. Leave the installed application and its data alone. Record both commit IDs, Windows version, input fixture, commands, observed results and any differences. Keep account identifiers, message contents, machine names and credentials out of reports.

## First runnable comparison

1. Run the reference Outlook inbox fixture with its fixed collection windows and scripted model replies. Expect one task with evidence after the first message. Replaying that message alongside a new independent message must leave two tasks, one evidence link per message and no spurious revision. Close the database before copying it.
2. Start the reference API without the scheduler and the Rust API on loopback with independent copies of that database. Use a synthetic bearer token. Check public health and version, foreign Host and Origin rejection, missing and incorrect tokens, and successful and rejected browser preflights. Compare status, body and CORS headers.
3. Compare authenticated task lists including order, keys, dates, source snippets, project assignment and locks. Exercise the limit, empty completed list and invalid status. A missing route, an empty fixture or a skipped test cannot count as a pass.
4. Repeat on both Windows machines with the same Rust binary. Record fixture-based results separately from authenticated connector checks. The seeded comparison proves compatibility with existing data. Rust ingestion requires the next scenario.

## Exit criteria for ingestion

Run each backend from empty state behind the unchanged desktop. Start first sync through the UI with the same simulated mailbox and model responses. Verify one task and its evidence in the desktop and the matching row in `cos tasks list`. Edit its title, close the app, restart and resync the original message. Check the title, lock, evidence and task key survive. Add the second message and verify exactly two tasks. Fail one connector and verify another still updates, with the failure visible to the user. Compare HTTP events, persisted rows, CLI output and exit status after each action. Normalize only documented generated values and preserve cross-record references.

Repeat with a connected test account where available. Use read-only mailbox access. Report sign-in, fetch, ingestion, task display and restart separately. Record a blocked sign-in as untested for the dependent steps. Never substitute a connectivity probe for a successful fetch.

## Run the HTTP and CLI comparisons

Use the [developer setup](development.md) in a separate worktree at the reference commit. Run these commands in the candidate worktree, replacing the reference path with the actual checkout. The reference interpreter must have the reference package installed in editable mode. The candidate supplies the test driver and the Rust executable.

```powershell
$reference = '..\cos103-reference\.venv\Scripts\python.exe'
cargo test --locked --manifest-path backend/Cargo.toml
if ($LASTEXITCODE) { throw 'Rust tests failed' }
cargo build --locked --manifest-path backend/Cargo.toml --example parity_server --example replay --bin cos
if ($LASTEXITCODE) { throw 'Rust build failed' }
$env:COS_PARITY_SERVER = (Resolve-Path backend/target/debug/examples/parity_server.exe).Path
$env:COS_PARITY_INGEST = (Resolve-Path backend/target/debug/examples/replay.exe).Path
$env:COS_PARITY_CLI = (Resolve-Path backend/target/debug/cos.exe).Path
try {
    & $reference -m pytest tests/test_rust_parity.py -o addopts= -q
} finally {
    Remove-Item Env:COS_PARITY_SERVER, Env:COS_PARITY_CLI, Env:COS_PARITY_INGEST
}
```

The test starts the reference in process with FastAPI's test client and connects over HTTP to the Rust process on a dynamically assigned loopback port. Only the test executable receives the synthetic token. The CLI test uses the reference interpreter's adjacent `cos.exe` and a separate Rust executable with independent data directories. On a host without a Rust toolchain, transfer the three verified executables and set the variables to their locations. An ordinary Python suite run without these variables skips the comparisons.

Compare JSON in sorted key order without coercing booleans to numbers. Validate generated project, history and completion timestamps as UTC before replacing their values for comparison. The CLI history table displays timestamps to the second. Normalize those timestamps and validate each database status heading against its own path before comparing the tables. Run CLI tests with a 120-column terminal and color disabled.

The replay test starts with two empty databases. It captures normalized messages from the reference Outlook connector using `InboxGraph`, replays the scripted extraction and project assignment from `DeterministicRouter`, and lets Rust compute fresh task priorities from the normalized signals. Each Rust replay runs in a new process. The Rust CLI edits the first task before the repeated collection and the second independent message. Compare task identity, title and lock, content hashes, evidence, priority and project assignment. These checks exercise persistence after normalization. Connector transport, model calls, overdue and stale task adjustments, and model-assisted ranking require separate coverage.

## Reference run on 2026-12-18

The Windows reference build produced the desktop executable and both frozen backend launchers. The frontend passed 683 tests. Python passed 2,830 tests, skipped 30 and failed one OpenAPI comparison. The generated voice file field adds `format: binary`. Strict mypy also rejected a possible null image payload in `files_images.py` at line 169. See the [reference record](https://github.com/amd/chief-of-staff/issues/103#issuecomment-7846217203).

## Windows checkpoint on 2026-12-18

The [candidate implementation](https://github.com/amd/chief-of-staff/commit/c43584d4a32004610fef4dac192f93f738d6360f) passed all 28 HTTP, CLI and replay comparisons against the fixed reference on two independent Windows x64 hosts running build 26300. The same three executables ran on both hosts. The second host also ran the 24 reference connector and first-sync cases in the same invocation, for 52 passes. The local Rust suite passed 15 library tests and 9 ingestion tests. Formatting, Clippy with warnings denied and Ruff passed.

| Input or executable | SHA-256 of the tested Windows file |
| --- | --- |
| `tests/test_outlook_mail_sync.py` | `f2e70a5f2df4a96bdcd6a2e6cbfc17a0ac9913d0485d15923cf4ec4029c87bb9` |
| `cos.exe` | `3f85e036fdfc8b429d1fea2f44ad3caaecd2290027cf5a50fce48e286b6b1068` |
| `parity_server.exe` | `1a9ffa0cc3e2760b69e55c9dddae0e7a955bc7d74c021c0dce08009b47f4674e` |
| `replay.exe` | `106bc01cf0d13a19b8af4caf3fda82fb3888ed710c6f51f9bf83576b1230beaa` |

The replay created one task, preserved the edited title across a replay and fresh process, and produced two tasks on the next independent message. The comparison covered stable keys, content hashes, item revision numbers, evidence links, intent, status, title, title lock, detail, priority and project. A separate Rust test exercised a failed source alongside a healthy one. A failing migration test verified rollback of schema, data and migration version.

On the first host, the unchanged release desktop displayed both `Review the project plan` and `User wording` with each backend. Windows UI Automation found both names in both runs. The task API and both CLIs reported two tasks. The accessible control counts differed, 87 with Python and 65 with Rust. This check covered task visibility only. It did not click through first sync or verify every control.

To repeat the display check, use copies of `reference.db` and `cos-v2.db` from the two-sync test as the respective `cos-v2.db` files in separate test directories. Build the reference shell with the updater public key from packaging, empty endpoints and no bundle. An unconfigured release build exits during updater initialization. Run one server at a time on an unused loopback port 8765, disable the scheduler and use separate WebView2 data directories. Set `COS_NO_AUTOSTART=1` and point `COS_BIN` to a test-only token bridge returning the same synthetic token used by the isolated server. The test bridge does not exercise Windows credential storage.

Live mailbox sync through Rust, full desktop interaction, production startup, update trust and the installer lifecycle remain untested. The installed app still uses the reference backend.

The candidate Python suite recorded 2,829 passes, 58 skips and two failures. The 28 comparisons skipped without explicit executable paths ran separately above. The OpenAPI mismatch reproduced the reference failure. One MSI preflight updater case returned 1603 on a repeated close request. All 18 tests in `tests/test_msi_preflight.py` passed when rerun separately. The cause of the intermittent failure is unresolved.

## Manual sync on 2026-12-18

The [manual sync candidate](https://github.com/amd/chief-of-staff/commit/cba9092c6bfd817fe99882bfbf0acda9098fcfa5) passed 35 checks in `tests/test_rust_parity.py` on each Windows host. These include direct comparisons and candidate-only lifecycle and failure tests. The second host also passed 24 simulated reference tests, for 59 total. All 33 Rust tests passed on the first host, along with formatting, Clippy with warnings denied and Ruff. The full Python suite figures above apply to the earlier checkpoint.

| Input or executable | SHA-256 of the tested Windows file |
| --- | --- |
| `tests/test_rust_parity.py` | `0f2888bb3920805b4dc69717a24b673d180c7a722cdbbfd8c2dbc38330d6dd29` |
| `cos.exe` | `298dca0e85f328230eb95984aa6f419f0033f7b59ab2a74d1149d8411459e2c0` |
| `parity_server.exe` | `864ab9d492ee2727b79abaa4eb74d97b99ba8e24166ee04f81ec7f7dc0af1161` |
| `replay.exe` | `b39f4ea2bc0202b3ea90f82582c262eb26d319f6e46d0c145ea4258f9d1547f5` |

On the first host, run the unchanged release shell with the isolation settings above and two fresh databases. Use `InboxGraph` and `DeterministicRouter` in the reference scheduler's collection callback. For Rust, pass `--snapshot <file>` to the parity server and use the three JSON strings returned by `captured_inbox`, in order, replacing the file between runs. The callback consumes already normalized messages and scripted proposals. It does not implement mailbox access, lookback filtering or model dispatch.

1. Invoke **Start first sync** with Windows UI Automation. Both desktops went from zero tasks to one, with the source excerpt, one source, the explanation and priority 82. Both CLIs showed `69e79aa5` with the title `Review the project plan`.
2. Close the shell and service. Run `cos tasks edit 69e79aa5 --value "User wording"` with the respective CLI and restart. Choose **Sync** and **Last 8 hours**. Both databases recorded the repeat sighting. The UI and CLI retained one edited task and the title lock stayed set.
3. Add the second message and repeat the desktop sync. Both desktops showed both source excerpts. Both CLIs listed `9abb2c8a` followed by `69e79aa5`. The database priorities were 97 and 82. The original title lock survived. Compare sighting changes within each database because the test drivers assign different run IDs.

The initial Rust run hid the first-sync action when the activity request returned 404. Reading stored sync stages fixed that failure. The first hand-built snapshot also omitted the model explanation. Reusing the reference fixture restored it. The tests now check the first-sync marker, refusal without a source, started and finished events, idle status on completion, and recovery from a failing callback. Production stage recording, complete event metrics, progress, scheduling, failure visibility with mixed sources and live Rust mailbox sync remain unverified.
