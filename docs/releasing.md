# Building the Windows installer

Releases provide one complete per-user WiX MSI. It contains both frozen backend
launchers, Python and its dependencies, Lemonade and setup scripts. The release also includes the MSI signature,
`SHA256SUMS.txt` and the updater manifest (`latest.json`). EXE and ZIP publication is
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

A version change merged into `main` triggers the [Generic Windows release workflow](../.github/workflows/generic-release.yml). It creates a generic release only. Use the unchanged generic MSI with a separately delivered onboarding profile when an organization needs different connection metadata. The [deployment profile guide](deployment_profiles.md) covers that path.

```mermaid
flowchart TD
    PR[Pull request changes a release-controlled file] --> V[version checks the proposed version]
    V -->|files disagree or version decreases| F[Workflow fails]
    V -->|versions are consistent| M[Review and merge]
    M --> P[Push to main changes pyproject.toml]
    P --> MV[version validates the synchronized change]
    MV -->|invalid version or files disagree| F
    MV -->|version unchanged| N[No release jobs]
    MV -->|valid changed version| B[build creates, signs, and inspects the x64 MSI]
    B --> S[stage creates draft vX.Y.Z with four assets]
    S --> C[verify checks the draft, signature, checksums, and manifest]
    C --> G{main push or publish-release}
    G -->|yes| R[publish makes the verified release latest]
    G -->|no| K[Keep the verified draft]
    D[Workflow dispatch on main] --> BD[build-draft]
    BD --> B
    D --> VD[verify-draft]
    VD --> C
    D --> PD[publish-release with tested MSI SHA-256]
    PD --> C
```

The pull-request path runs `version` only when `pyproject.toml`,
`.github/workflows/generic-release.yml`, or `scripts/release_version.py` changes.
It requires a plain `major.minor.patch` version, compares the proposed
`pyproject.toml` version with the base version, rejects a decrease, and checks that
the backend, desktop package and lock files, Tauri, Cargo, OpenAPI, and Python
package versions agree. It does not build, stage, or publish a release. A `main`
push that changes `pyproject.toml` and has a valid changed version runs the full
build, stage, verify, and publish sequence. A `pyproject.toml` change with the
same version ends after version detection.

For a staged release or recovery, select **Actions → Generic Windows release → Run
workflow** on `main`, select the operation, and enter the plain `X.Y.Z` version from
source. The build condition is restricted to `main`.

| Operation | What it does | SHA-256 requirement | Result |
| --- | --- | --- | --- |
| Push to `main` | Builds, stages, verifies, and publishes a changed version. | The build digest is passed internally to verification. No operator-supplied digest is used. | A published latest generic release. |
| `build-draft` | Builds and updater-signs the MSI, inspects it, creates a new draft, then verifies the draft. | Verification uses the digest produced by that build. | A verified draft, never a publication. |
| `verify-draft` | Skips build and staging, then rechecks an existing draft for the version. | Optional. Supply a recorded MSI digest to pin the recheck to the tested file. | A verified draft, never a publication. |
| `publish-release` | Skips build and staging, rechecks an existing draft, then publishes it. | Required in practice. The workflow rejects a blank or nonmatching input during verification. | The draft becomes the latest stable release. |

`publish-release` is the manual gate after testing a draft on a disposable Windows
profile. Record the SHA-256 of the tested x64 MSI and paste that exact lower-case
digest into the workflow. The publish job also checks that the draft has the same
MSI digest recorded by GitHub and that its version is newer than the current latest
release.

If a run fails after staging, preserve the draft and inspect it before starting
another run. Do not run `build-draft` again for the same version because staging
creates a new release and does not replace an existing draft. If the four assets
are complete and the draft points at the intended commit, use `verify-draft`, test
the MSI, and use `publish-release` with the recorded digest. If the draft is
incomplete, has the wrong target, or cannot be tested, do not publish it. Resolve
the retained draft through the release owner's process and create a new version for
a replacement artifact.

## Verify a published generic release

Verify the exact release that a distributor plans to consume, rather than a file
named similarly on another branch. The check below verifies the release tag, all
four published assets, the updater signature, the versioned MSI URL in `latest.json`,
and a previously recorded test digest.

Before running it, save the approved Minisign public key as a normal decoded
Minisign key file outside the checkout and set `$TrustedUpdaterKey` to that file.
This is a trust input established by the release owner or an existing approved
installer. It must not be copied from the release being checked. The command fetches
the public key in the source tag only to prove that it matches the independently
trusted key. It requires `gh`, `git`, `python`, and `minisign` on `PATH`.

```powershell
$Repository = 'amd/chief-of-staff'
$Version = '0.3.6'
$ExpectedMsiSha256 = '<recorded tested MSI SHA-256>'
$TrustedUpdaterKey = 'C:\release-trust\chief-of-staff-updater.pub'

$ErrorActionPreference = 'Stop'
Remove-Variable -Name VerifiedMsi -ErrorAction Ignore
if ($ExpectedMsiSha256 -cnotmatch '^[0-9a-f]{64}$') { throw 'Expected MSI SHA-256 must be 64 lower-case hexadecimal characters.' }
$Tag = "v$Version"
$Msi = "Chief-of-Staff_${Version}_x64_en-US.msi"
$Signature = "${Msi}.sig"
$ExpectedUrl = "https://github.com/$Repository/releases/download/$Tag/$Msi"
$Work = Join-Path ([IO.Path]::GetTempPath()) ("chief-of-staff-release-" + [guid]::NewGuid())
New-Item -ItemType Directory -Path $Work | Out-Null

if (-not (Test-Path -LiteralPath $TrustedUpdaterKey)) { throw 'Trusted updater key is missing.' }
$Release = gh release view $Tag --repo $Repository --json tagName,targetCommitish,isDraft,assets |
    ConvertFrom-Json
if ($LASTEXITCODE) { throw 'Cannot read the requested release.' }
if ($Release.tagName -ne $Tag -or $Release.isDraft -or $Release.targetCommitish -notmatch '^[0-9a-f]{40}$') {
    throw 'Release is not a published tag with a full commit target.'
}

$ExpectedAssets = @($Msi, $Signature, 'SHA256SUMS.txt', 'latest.json') | Sort-Object
$ActualAssets = @($Release.assets.name) | Sort-Object
if (($ActualAssets -join "`n") -cne ($ExpectedAssets -join "`n")) { throw 'Unexpected release assets.' }

gh release download $Tag --repo $Repository --dir $Work
if ($LASTEXITCODE) { throw 'Cannot download release assets.' }
$MsiPath = Join-Path $Work $Msi
foreach ($Asset in $Release.assets) {
    $Path = Join-Path $Work $Asset.name
    $Actual = (Get-FileHash -Algorithm SHA256 -LiteralPath $Path).Hash.ToLowerInvariant()
    if ($Asset.digest -cne "sha256:$Actual") { throw "GitHub digest mismatch: $($Asset.name)" }
}

$Checksums = @{}
foreach ($Line in Get-Content -LiteralPath (Join-Path $Work 'SHA256SUMS.txt')) {
    if ($Line -notmatch '^(?<hash>[0-9a-f]{64})  (?<name>.+)$' -or $Checksums.ContainsKey($Matches.name)) {
        throw 'Invalid SHA256SUMS.txt.'
    }
    $Checksums[$Matches.name] = $Matches.hash
}
foreach ($Name in @($Msi, $Signature)) {
    $Actual = (Get-FileHash -Algorithm SHA256 -LiteralPath (Join-Path $Work $Name)).Hash.ToLowerInvariant()
    if ($Checksums[$Name] -cne $Actual) { throw "Checksum mismatch: $Name" }
}
if ($Checksums.Count -ne 2) { throw 'SHA256SUMS.txt has unexpected entries.' }
if ((Get-FileHash -Algorithm SHA256 -LiteralPath $MsiPath).Hash.ToLowerInvariant() -cne $ExpectedMsiSha256) {
    throw 'The MSI differs from the recorded tested digest.'
}

$Installer = New-Object -ComObject WindowsInstaller.Installer
$Database = $Installer.OpenDatabase($MsiPath, 0)
$View = $Database.OpenView("SELECT Value FROM Property WHERE Property = 'ProductVersion'")
$View.Execute()
$Record = $View.Fetch()
if ($null -eq $Record -or $Record.StringData(1) -ne $Version) { throw 'MSI ProductVersion differs from the release version.' }
$Template = $Database.SummaryInformation(0).Property(7)
if ($Template -cnotmatch '^x64(?:;|$)') { throw "MSI SummaryInformation Template is not x64: $Template" }

$Source = Join-Path $Work 'source'
git clone --quiet --depth 1 --branch $Tag "https://github.com/$Repository.git" $Source
if ($LASTEXITCODE) { throw 'Cannot fetch source at the release tag.' }
$TagCommit = (git -C $Source rev-parse HEAD).Trim()
if ($LASTEXITCODE -or $TagCommit -cne $Release.targetCommitish) { throw 'The cloned tag does not match the release target.' }
$TaggedVersion = (& python -c "import sys,tomllib; print(tomllib.load(open(sys.argv[1], 'rb'))['project']['version'])" (Join-Path $Source 'pyproject.toml')).Trim()
if ($LASTEXITCODE -or $TaggedVersion -ne $Version) { throw 'The tagged source version differs from the release version.' }
$TaggedKey = Join-Path $Work 'tag-updater.pub'
[IO.File]::WriteAllBytes($TaggedKey, [Convert]::FromBase64String((Get-Content -LiteralPath (Join-Path $Source 'packaging\updater.pub') -Raw).Trim()))
if ((Get-FileHash -Algorithm SHA256 -LiteralPath $TaggedKey).Hash -cne (Get-FileHash -Algorithm SHA256 -LiteralPath $TrustedUpdaterKey).Hash) {
    throw 'The updater key in the release tag is not the trusted key.'
}
[IO.File]::WriteAllBytes((Join-Path $Work 'updater.minisig'), [Convert]::FromBase64String((Get-Content -LiteralPath (Join-Path $Work $Signature) -Raw).Trim()))
& minisign -Vm (Join-Path $Work $Msi) -p $TrustedUpdaterKey -x (Join-Path $Work 'updater.minisig')
if ($LASTEXITCODE) { throw 'Updater signature is invalid.' }

$Manifest = Get-Content -LiteralPath (Join-Path $Work 'latest.json') -Raw | ConvertFrom-Json
$Target = $Manifest.platforms.'windows-x86_64-msi'
if (@($Manifest.platforms.PSObject.Properties.Name).Count -ne 1 -or $Manifest.platforms.PSObject.Properties.Name -cne 'windows-x86_64-msi') {
    throw 'latest.json has unexpected update platforms.'
}
if ($Manifest.version -ne $Version -or $Target.url -cne $ExpectedUrl -or $Target.signature -cne (Get-Content -LiteralPath (Join-Path $Work $Signature) -Raw).Trim()) {
    throw 'latest.json does not describe this versioned signed MSI.'
}

$VerifiedMsi = $MsiPath
Write-Host "Verified $Tag at $($Release.targetCommitish): $ExpectedUrl"
```

The MSI `.sig` is a Tauri updater signature. It proves that the MSI was signed by
the updater identity trusted by the app. It is separate from Windows publisher
certificate signing. This project does not Authenticode-sign the generic MSI, so
Windows publisher identity is not established by the `.sig`.

## Release and update discovery

Build and publish from the same HTTPS `origin`. The installer reads
`releases/latest/download/latest.json` from that repository. Its recovery
links open the same releases page. The build sets `VITE_MSI_RELEASES_URL`
for the desktop link automatically.

The feed contains the release version, notes, installer URLs and update signatures.
Only `windows-x86_64-msi` is supplied. Legacy NSIS clients must migrate manually;
there is no generic target that could accidentally feed an MSI to an EXE client.
The updater fetches this feed without credentials. If the host requires sign-in,
users download the versioned MSI from that repository's releases page. A client
also needs a manual download when it is a legacy non-MSI installation. A signature
or manifest failure is a reason to stop and investigate the release, never a reason
to bypass updater verification with a manual download.

GitHub's latest stable release selects the feed. Prereleases do not advance it.
The app checks after startup and every six hours while open, with a manual check
in About. Installation is explicitly requested by the user and updates the whole
app, including the backend. These are full installer downloads, not delta updates.
The notification offers **Install and restart** and **Not now**. **Not now** hides
the notice until the next successful six-hour check or app restart; it never starts
a download. **Settings → About** keeps the install action available while the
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

An organization's wrapper adds onboarding metadata using the [deployment profile
format](deployment_profiles.md). Delivering that UTF-8 JSON separately leaves the
generic MSI and its generic update feed unchanged. Verify the generic release first
with [Verify a published generic release](#verify-a-published-generic-release), then
test the profile on a disposable Windows account.

If a distributor changes the MSI or its update repository, it owns the matching
updater signing and release manifest. Keep organization-specific metadata,
credentials, distribution tooling, and infrastructure in the distribution
repository.
