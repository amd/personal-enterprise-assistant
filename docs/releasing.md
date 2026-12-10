# Building the Windows installer

Releases provide one complete per-user WiX MSI. It contains both frozen backend
launchers, Python and its dependencies, Lemonade and setup scripts. The only other
release asset is `latest.json` for signed updates. EXE and ZIP publication is
discontinued; existing release assets are not deleted. `scripts/package.ps1`
remains a legacy support tool, outside the normal release path.

The project uses the MIT license. The MSI installs it in `setup/LICENSE`.
AMD copyright and SPDX headers apply to authored code, including tests,
developer tools, build scripts, and installer sources. Generated files, upstream
notices, historical fixtures, JSON, documentation, and image assets are outside
the header scope. Third-party components retain their own licenses.

The MSI installs frontend and native third-party notices in `setup/notices/`.
The frozen backend carries its own `backend/_internal/PYTHON-NOTICES.txt`,
including the PyInstaller bootloader exception for both launchers.
The installer build combines these files in `THIRD_PARTY_NOTICES.html` at the
repository root. Commit the regenerated document with the release changes.

The MSI registers with Windows Installed Apps and preserves the existing user
data directory. MSI files are owned by Windows Installer. Deferred actions run as
the installing user, using an embedded helper to invoke the shared PowerShell
scripts. The helper uses .NET Framework, supplied by the supported Windows 11 OS;
no compiler is required on recipient machines. MSI checks for Edge WebView2 and
gives a repair/install message if it is missing.

Setup recognizes the per-user 0.1.30 PREVIEW registration and runs its verified
uninstaller before installing new files. The legacy database stays in place unless
the user selects Clear data. Other registered EXE versions and machine-wide EXE
installations require a separate uninstall. MSI upgrades preserve custom
installation locations. The exact default `%LOCALAPPDATA%\Chief of Staff - PREVIEW`
migrates automatically to `%LOCALAPPDATA%\Chief of Staff`, in both downloaded MSI
and updater installations. Other directory changes remain blocked.

Interactive setup, including a downloaded replacement MSI, offers an unchecked
**Clear existing app data and settings** option after Welcome. It recycles the
previous work data, resets the desktop app's WebView settings, and clears
app-owned runtime credentials from Windows Credential Manager and the DPAPI vault.
The installer retains its transaction state until commit. Release-publisher signing
credentials belong to the build workflow and are excluded from the end-user reset.
Reopening the same MSI offers **Reinstall** and **Remove**. Reinstall uses
Windows Installer's full file replacement in one transaction and offers the same
opt-in reset. Manual removal honors the same checkbox. Standard repairs, unattended uninstalls and automatic updates preserve data.

MSI's upgrade code stays stable. `Layout` in the installer registry key records
the component generation: existing custom-location installs retain generation 1;
new and migrated installs use generation 2, with separate GUIDs and registry
markers because their file/shortcut locations differ. Never collapse these
generations or re-key a component in place. `CosSelectDirectory` runs before
costing in both sequences, and preflight synchronizes the selected payload path
after costing. After the task snapshot, `CosCloseApplication` closes owned processes
under both old and new roots before file replacement. Windows Installer removes the previous product
after InstallInitialize. During an in-app update, Windows Installer replaces the files
it owns. Manual installation and explicit reinstallation clean the default application
directories first. Cleanup retries temporary file locks and can continue if Windows
holds an empty program directory open.

If an interactive MSI installation fails during execution, setup offers to open the
latest release so the user can install manually. Leave **Clear existing app data and
settings** unchecked to keep the profile. Database snapshots remain the recovery path
for forward-only schema changes.

### Directory migration regression rehearsal

Set `COS_MSI_MIGRATION_TESTS=1` and run
`python -m pytest tests/test_msi_directory_migration.py`. These opt-in Windows
tests compile small real MSIs using isolated product/component identities,
registry keys, profile folders and shortcuts. Runtime/scheduler configuration
is replaced by a fixture helper; task rollback is exercised separately by
`tests/test_msi_rollback.py` with mocked scheduler boundaries.

The suite checks direct/updater migration, a subsequent update, preservation of
custom paths, uninstall, and failure after configuration. It also exercises
failed removal using the unchanged published template as a rollback control.
Some Windows environments deny rollback restoration with installer error 1321,
system error 5; only that specific failure is reported as expected failure.
This is unverified rollback coverage, not a passing rollback test. Rehearse the
full release payload on a machine that supports restoration before shipping.

## Build prerequisites

Use Windows with Python 3.12+, Node, Rust and the normal Tauri Windows prerequisites.
The build also uses the Windows .NET Framework C# compiler for the lifecycle helper
and `rustc` for the native folder-preflight and shell-shutdown DLL. Recipients need neither compiler.
The preflight is linked with the static C runtime so it does not depend on a
separately installed Visual C++ Redistributable before setup can begin.
Install the project/build dependencies and frontend packages:

```powershell
uv venv --python 3.12 .venv
uv pip install --python .venv/Scripts/python.exe -e ".[dev,build]"
cd desktop
npm ci
cd ..
```

If your organization uses TLS inspection, use the system trust
store (`$env:NODE_USE_SYSTEM_CA = '1'`) on a supported Node version. Do not disable
certificate verification.

## Updater identity

Windows publisher-certificate signing is intentionally disabled. Tauri update
signatures are mandatory and use the public key in `packaging/updater.pub`.
The private counterpart is stored through `auth.secrets.SecretStore` under
`updates.signing.private-key`, outside the checkout and all release artifacts.
The initial identity was generated for this work; **do not generate another key
for each release**.

The initial publisher can build using that secret store. Another publisher must
receive the same private key through an approved secret transfer and supply
`TAURI_SIGNING_PRIVATE_KEY` (and its password, if applicable) to the build process,
or import it into the same SecretStore entry. Never put it in a repository,
release asset, shell command literal, or log. Keep a recoverable secured copy:
losing the private key prevents updates to already installed clients. A different
identity requires a deliberate migration through an installer clients trust.

Only for a new application identity, before a public key exists:

```powershell
.venv/Scripts/python.exe scripts/build_installer.py --init-update-key
```

## Build

Bump the backend, pyproject, desktop package/lock, Cargo/lock, Tauri and OpenAPI
versions together. Refresh the editable install after a version bump.
Use the supported Lemonade embeddable ZIP, checking its SHA-256 against the
source release. The build does not download an arbitrary replacement automatically.

```powershell
.venv/Scripts/python.exe scripts/build_installer.py --lemonade-archive C:\packages\lemonade-embeddable-2026.43.3-windows-x64.zip
```

The script freezes both launchers into one shared backend directory, stages Tauri
resources, runs frontend checks/build and the Rust release build, then creates
the `.msi` and its local `.sig` in `dist/`.
`--skip-backend` reuses an existing frozen
backend for installer-only iteration; never use it after changing Python code.
For packaging-only edits with an unchanged shell and backend, add
`--skip-backend --bundle-only` to avoid recompiling those binaries. Keep the
frontend notice, Cargo lockfile and Rust toolchain from that shell build. New code from
main requires a full build. The frozen entry point follows the project's bootstrap
so opt-in diagnostics start before CLI imports.
No secret is written into the generated Tauri configuration; only the public key
is included. Generated payloads and binaries are gitignored.

## Generic upstream releases with GitHub Actions

Open **Actions â†’ Generic Windows release â†’ Run workflow** and select **main**.
The version is the MSI version, for example `0.3.0`.

1. Choose **build-draft** for a new version. The Windows runner downloads the
   pinned Lemonade archive, verifies its checksum, builds the MSI, and runs the
   MSI inspection tests. Actions stages the installer, detached signature, SHA256SUMS.txt, and signed-update manifest
   latest.json in a draft tied to the build commit. Configure the existing
   publisher key as the Actions secret `TAURI_SIGNING_PRIVATE_KEY` and its
   password as `TAURI_SIGNING_PRIVATE_KEY_PASSWORD` if required. The organization
   must allow GitHub-hosted Windows and Ubuntu runners and the referenced actions.
2. Choose **verify-draft** for an existing draft, including the first manually
   staged 0.3.0. It checks the target commit and version, exact asset list,
   checksums, and the updater signature. The job summary records the MSI digest.
   Supply the digest of the independently tested installer to compare it.
3. After installation testing, choose **publish-prerelease** and supply that
   tested digest. Actions repeats verification and publishes the same bytes as
   a tagged GitHub prerelease. The Enterprise wrapper can pin that tag and digest.
   This operation leaves stable update discovery on its existing release.

If a run fails after staging, inspect its draft before retrying. Use verify-draft
to recheck a complete upload. A version already published requires a new version
for another build. The commands below describe the separate stable-feed path;
stable promotion requires the installed-upgrade rehearsal.

### Beta pilot and graduation

Manually dispatch **build-draft** for `0.3.1-beta.1`. Install the verified first
MSI manually on the pilot machine. For the next build, increment the beta
number and repeat. A generic beta MSI reads
`releases/download/beta-channel/latest.json`. A stable MSI reads
`releases/latest/download/latest.json`. Both files are named `latest.json`;
their release URLs separate the channels. Enterprise deployment settings
belong to the wrapper and are supplied separately.

After verifying and publishing the versioned prerelease, download its verified
manifest from Releases. To start the pilot feed, upload that unchanged
`latest.json` to a prerelease tagged `beta-channel`; for subsequent pilots,
replace that asset on the same prerelease. Keep the channel release marked as a
prerelease. Confirm the downloaded feed names the tested version and points to
the immutable versioned MSI. The desktop updater fetches without GitHub
credentials: prove that both URLs are readable from the intended pilot
environment before treating an in-app update as verified.

For graduation, build and rehearse the plain `0.3.1` MSI from source and verify
its signature and manifest. After upgrade sign-off, publish the plain version
as stable and copy its manifest to the pilot feed as well. A pilot can then
upgrade to the plain version and its next check uses the stable URL. Record a
beta-to-beta update, a stable client ignoring the beta, and the switch to the
stable URL after graduation. The workflow's publish-prerelease operation does
not promote stable.

## Release and update discovery

Build and publish from the same HTTPS `origin`. The installer reads
`releases/latest/download/latest.json` from that repository. Its recovery
links open the same releases page. The build sets `VITE_MSI_RELEASES_URL`
for the desktop link automatically.

The feed contains the release version, notes, installer URLs and update signatures.
Only `windows-x86_64-msi` is supplied. Legacy NSIS clients must migrate manually;
there is no generic target that could accidentally feed an MSI to an EXE client.
The updater fetches this feed without credentials. If the host requires sign-in,
users download the MSI from that repository's releases page.

From a clean checkout of the intended release commit, stage a reviewable draft:

```powershell
.\scripts\release.ps1 -SkipBuild -Draft
```

With `-SkipBuild`, first build the MSI and its signature with `build_installer.py`.

Or build and stage it in one operation with `-LemonadeArchive <path> -Draft`.
The publishing script uses the publisher's existing Git credential. It checks
the exact host/repository/version and refuses an existing tag or release. It
requires the MSI and local signature before creating a tag/release.
It creates the release as a draft and uploads the MSI, plus the small
`latest.json` required for auto-updates. Signatures are embedded in that manifest;
separate signature files, checksums, wheels and Lemonade archives are not uploaded.
It publishes only after all uploads finish unless `-Draft` was passed.
The script does not delete assets from existing releases or clean unrelated files.
It does not automatically retry uncertain writes. Inspect a failed draft and its
assets before recovery; do not move an existing published tag.

GitHub's latest stable release selects the feed. Prereleases do not advance it.
Publish subsequent stable releases with this script so each has `latest.json`.
The app checks after startup and every six hours while open, with a manual check
in About. Installation is explicitly requested by the user and updates the whole
app, including the backend. These are full installer downloads, not delta updates.
The notification offers **Install and restart** and **Not now**. **Not now** hides
the notice until the next successful six-hour check or app restart; it never starts
a download. **Settings â†’ About** keeps the install action available while the
notice is deferred, so users can install whenever they are ready.

## Verification before distribution

Run Python tests/ruff, frontend tests/build and Rust library tests. The existing
`probe_hotkey` Rust example currently prevents bare `cargo test` on Windows
because it imports an undeclared `windows` crate; library tests can run with
`cargo test --lib` until that unrelated example is repaired.

On a clean Windows VM verify: first install with no development tools; onboarding;
logon startup; update from the preceding installer while the backend is running;
preservation of tasks, credentials, chats and models; failure on an invalid
signature; offline operation; interrupted setup and rerun; uninstall preserving
user data; and rejection of installing the other format over an existing install.
Test standalone MSI installation and in-app updates with desktop and backend
processes running. The execute-only CosCloseApplication action must close the
installed shell, backend and bundled runtime before InstallValidate. CosSnapshot
must save the startup task before that shutdown; deferred CosPrepare reuses the
snapshot and checks again for running processes before replacing files. Folder preflight
in the UI sequence stays read-only: cancelling the wizard before execution must
leave COS running. Test full UI, passive and silent installation, shutdown failure,
rollback and unrelated process survival. No Task Manager Retry prompt is expected.
Frozen CLI, controlled hook tests and read-only MSI database
inspection do not substitute for this check.

After a build, inspect the actual MSI without installing it:

```powershell
$env:COS_MSI_TEST_PACKAGE = (Get-Item 'dist/*_x64_en-US.msi').FullName
.venv/Scripts/python.exe -m pytest tests/test_msi_artifact.py
```

This checks ownership of every payload file, HKCU key paths, per-user installation,
the stable upgrade code, impersonated actions and prepare/configure/rollback order.
WiX's ICE61 warning is expected for the allowed same-version preview upgrade;
published releases still require a new version/tag.

When `COS_VERBOSE` is 2 or higher, MSI install logs are under `%LOCALAPPDATA%\ChiefOfStaff\logs\install-*.log`. Full SQLite
snapshots are under `backup\cos-v2-before-install-*.db`; they include WAL data.
MSI action logs use `install-msi-*.log` in the same directory. Temporary startup-task
rollback snapshots are in `installer-state\<product-code>` and are removed after
successful commit or rollback; a failed rollback retains them for recovery.
The execute-only early snapshot can also remain if setup stops before its
transaction starts; rerunning the same MSI reuses the original task state.
Close the app and stop its backend before restoring a snapshot. Schema migrations
are forward-only: restoring an older application also requires a compatible
database snapshot. Unpublishing a bad release stops new discoveries but does not
undo updates already installed; issue a higher-version corrective release.

## Deployment-specific onboarding

Build the generic MSI from the intended distribution checkout. To rehearse a build elsewhere, pass the intended generic distribution URL with `--repository` to `scripts/build_installer.py`. This sets the compiled homepage and update endpoint. The signing key remains the configured publisher key.

An organization's wrapper adds onboarding metadata using the [deployment profile format](deployment_profiles.md). Keep organization-specific metadata and packaging instructions in the distribution repository.
