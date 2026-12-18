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

## Run the HTTP comparison

Use the [developer setup](development.md) in a separate worktree at the reference commit. Run these commands in the candidate worktree, replacing the reference path with the actual checkout. The reference interpreter must have the reference package installed in editable mode. The candidate supplies the test driver and the Rust executable.

```powershell
$reference = '..\cos103-reference\.venv\Scripts\python.exe'
cargo build --locked --manifest-path backend/Cargo.toml --example parity_server
if ($LASTEXITCODE) { throw 'Rust build failed' }
$env:COS_PARITY_SERVER = (Resolve-Path backend/target/debug/examples/parity_server.exe).Path
try {
    & $reference -m pytest tests/test_rust_parity.py -o addopts= -q
} finally {
    Remove-Item Env:COS_PARITY_SERVER
}
```

The test starts the reference in process with FastAPI's test client and connects over HTTP to the Rust process on a dynamically assigned loopback port. Only the test executable receives the synthetic token. On a host without a Rust toolchain, transfer the verified executable and set `COS_PARITY_SERVER` to its location. An ordinary Python suite run without this variable skips the comparison.
