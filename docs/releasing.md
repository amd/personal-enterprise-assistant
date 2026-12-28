# Building the Windows installer

The [Generic Windows release workflow](../.github/workflows/generic-release.yml) publishes a per-user x64 MSI, its updater signature, checksums and a manifest. For a custom connection list or update host, see [Deployment profiles](deployment_profiles.md).

## Generic upstream releases with GitHub Actions

**Check versions in the PR → Merge to `main` → Build and sign → Verify the draft → Publish**

PRs touching `pyproject.toml`, the workflow or [release_version.py](../scripts/release_version.py) run version checks only. Use plain `X.Y.Z` and synchronize the backend, Python and desktop packages, Tauri, Cargo, OpenAPI and lockfiles. A decrease or mismatch fails validation. On `main`, a push changing `pyproject.toml` publishes automatically only if the version increases.

For manual runs, open **Actions → Generic Windows release → Run workflow** on `main`. Enter the source version without `v`.

| Operation | Result | MSI SHA-256 |
| --- | --- | --- |
| `build-draft` | Build, inspect, stage and verify a new draft | Supplied by the build |
| `verify-draft` | Recheck an existing draft without publishing | Optional, pins verification to the tested file |
| `publish-release` | Recheck the draft and publish it as latest if newer | Required, use the lowercase digest of the tested MSI |

**If a run fails after staging**, keep the draft. Check the target commit and four files, run `verify-draft`, test the MSI on a disposable Windows account and record its digest. Resume with `publish-release`. Stop if any file is missing or differs. Resolve the draft with the release owner and use a new version for replacement bytes.

## Verify a published generic release

From a trusted checkout, download one stable release into a fresh directory. Replace the example tag with the version under review.

```powershell
$tag = 'v0.3.7'
gh release view $tag --json tagName,targetCommitish,isDraft,isPrerelease,assets
gh release download $tag --dir ".\$tag"
Get-FileHash ".\$tag\*.msi", ".\$tag\*.sig" -Algorithm SHA256
```

Stop on any failed command or mismatch. Use the [workflow's verification job](../.github/workflows/generic-release.yml) as the reference for these checks.

| Check | Expected result |
| --- | --- |
| Source | The published stable tag resolves to the release commit. Its `pyproject.toml` version matches the x64 MSI ProductVersion. |
| `SHA256SUMS.txt` | The MSI and `.msi.sig` hashes match the two listed entries and release asset digests. The MSI matches the recorded test digest. |
| `.msi.sig` | Compare the tag's `packaging/updater.pub` with an independently trusted key. Base64-decode the signature to `updater.minisig` and the trusted key to `updater.pub`. Run `minisign -Vm <msi> -p updater.pub -x updater.minisig`. |
| `latest.json` | The version matches the tag without `v`. The only platform, `windows-x86_64-msi`, contains the original encoded signature and the exact URL `https://github.com/<owner>/<repo>/releases/download/vX.Y.Z/Chief-of-Staff_X.Y.Z_x64_en-US.msi`. |

Check that the signed version matches the tag. The Tauri updater signature authenticates the installer to the app. The generic MSI has no Windows publisher signature.

## Release and update discovery

Build and publish from the same HTTPS `origin`. The desktop checks `releases/latest/download/latest.json` after startup, every six hours while open and from **Settings → About**. Prereleases leave this stable feed unchanged. The build sets `VITE_MSI_RELEASES_URL` to the repository’s releases page for recovery. **Install and restart** downloads the full MSI. **Not now** defers the notice until the next successful check or restart.

The updater sends no credentials. Test anonymous access to both the manifest and MSI. If hosting requires sign-in or a legacy EXE client cannot use the MSI feed, download the verified installer manually. Investigate any failed signature or manifest check before installing.

## Build prerequisites

On Windows, install Python 3.12+, Node, Rust and the [desktop build prerequisites](developer/development.md). The build uses the .NET Framework C# compiler and Rust for native helpers. Recipients need WebView2 and no build tools.

```powershell
uv venv --python 3.12 .venv
uv pip install --python .venv/Scripts/python.exe -e ".[dev,build]"
npm ci --prefix desktop
```

Refresh the editable install after a version bump. For TLS inspection, use the system trust store with `$env:NODE_USE_SYSTEM_CA = '1'` on supported Node versions. Keep certificate verification enabled.

## Updater identity

Reuse the private key matching `packaging/updater.pub`. The builder reads `updates.signing.private-key` from SecretStore or accepts `TAURI_SIGNING_PRIVATE_KEY` and its optional password from a protected environment. Keep a secure backup. Never include the key in a checkout, asset, command literal or log. Changing keys requires a migration through an installer existing clients trust.

Use `scripts/build_installer.py --init-update-key` only for a new application identity without a public key.

## Build

Verify the supported Lemonade archive's SHA-256 against its source release, then run from the repository root.

```powershell
.venv/Scripts/python.exe scripts/build_installer.py --lemonade-archive C:\packages\lemonade-embeddable-2026.43.3-windows-x64.zip
```

The build freezes both backend launchers, builds the frontend and shell, and writes the MSI and signature to `dist/`. The package includes the Python runtime, dependencies, Lemonade and setup scripts. Use `--skip-backend` only with unchanged Python code. Add `--bundle-only` only when the shell, frontend notices, Cargo lockfile and Rust toolchain also match that build. Use a full build for release. The legacy `scripts/package.ps1` does not publish installers.

Commit the regenerated `THIRD_PARTY_NOTICES.html`. Authored source files require copyright and SPDX headers. The MSI ships the MIT license in `setup/LICENSE`, frontend and native notices in `setup/notices/` and Python notices and the PyInstaller exception in `backend/_internal/PYTHON-NOTICES.txt`. Third-party licenses remain in effect.

## Verification before distribution

Run Python tests and Ruff, frontend tests and build, and `cargo test --lib`. Inspect the actual MSI from a clean output directory.

```powershell
$env:COS_MSI_TEST_PACKAGE = (Get-Item 'dist/*_x64_en-US.msi').FullName
.venv/Scripts/python.exe -m pytest tests/test_msi_artifact.py
```

This checks payload ownership, per-user registry paths, UpgradeCode and action order. WiX ICE61 is expected for the same-version preview migration. Published releases still require a version increase.

On a clean Windows VM, test these paths with the full installer.

- **First install.** Check onboarding, logon startup, offline use and recovery after interrupted setup.
- **Upgrade.** Test both a downloaded MSI and the in-app updater with the desktop and backend running. Confirm one installation, retained tasks, credentials, chats and models, and rejection of an invalid signature.
- **Shutdown and rollback.** Test interactive, passive and silent setup. Cancelling before execution must leave the app running. Verify shutdown failures roll back cleanly and unrelated processes survive.
- **Reinstall and remove.** The unchecked **Clear existing app data and settings** option resets work data, WebView settings and app credentials only when selected. Standard repair, unattended uninstall and automatic updates preserve data.

### Directory migration regression rehearsal

Setup runs the verified per-user 0.1.30 PREVIEW uninstaller automatically. Remove other registered or machine-wide EXE installs separately. The default `%LOCALAPPDATA%\Chief of Staff - PREVIEW` migrates to `%LOCALAPPDATA%\Chief of Staff`. Preserve custom locations and the UpgradeCode. Existing custom paths keep layout 1. New and migrated paths use layout 2 with separate component GUIDs and registry markers. Never merge the layouts or change a component's key path in place.

With `COS_MSI_MIGRATION_TESTS=1`, run `python -m pytest tests/test_msi_directory_migration.py`. These isolated MSI tests use a fixture helper. Task rollback in `tests/test_msi_rollback.py` uses a mocked scheduler. Error 1321 with system error 5 leaves rollback unverified. Repeat with the full payload where restoration is permitted.

For lifecycle changes, check directory selection before costing and path synchronization afterward. `CosSnapshot` saves the startup task. `CosCloseApplication` must stop owned processes under both roots before `InstallValidate`. Deferred `CosPrepare` reuses the snapshot and rechecks running processes. Remove the previous product after `InstallInitialize`.

## Recovery

With `COS_VERBOSE` at least 2, inspect `%LOCALAPPDATA%\ChiefOfStaff\logs\install-*.log` and `install-msi-*.log`. Failed rollback can leave task snapshots under `installer-state\<product-code>`. Rerunning the MSI reuses an early snapshot.

Stop the app and backend before restoring a `backup\cos-v2-before-install-*.db` snapshot. Forward-only migrations require a compatible database for older versions. Withdrawing a release stops new offers. Ship a higher corrective version for clients already upgraded.

## Building the Mac app

`scripts/build_macos.py` builds `dist/Personal-Enterprise-Assistant_X.Y.Z_aarch64.dmg` on a Mac with Apple silicon. The app contains its own Python, the backend and the Lemonade archive. The [macOS build workflow](../.github/workflows/macos-build.yml) runs the same steps and attaches the disk image to the run. It does not publish a release.

Install Node, the Xcode command line tools and Rust from [rustup](https://rustup.rs), then run from the repository root:

```bash
uv python install 3.12.16
uv venv --managed-python --python 3.12.16 .venv
uv sync --frozen --extra dev --extra build
rustup component add rust-docs
npm ci --prefix desktop
.venv/bin/python scripts/build_macos.py --lemonade-archive /path/to/lemonade-embeddable-2026.43.3-macos-arm64.tar.gz
COS_MACOS_TEST_IMAGE=$(ls dist/*.dmg) .venv/bin/python -m pytest tests/test_macos_artifact.py
```

- **Use a Python from `uv python install`.** It runs on older macOS versions and includes the license texts the build needs. Homebrew's Python has neither.
- **Verify the Lemonade archive** against its source release. A new Lemonade version needs its component notices added in `scripts/native_notices.py`.
- **The app needs macOS 26** because Lemonade's macOS build does.
- **The app is signed ad hoc.** Without an Apple Developer ID signature and notarization, users must choose **Open Anyway** on the first launch, and macOS asks for microphone access again after each update.
- **There is no update feed for macOS.** Adding one needs the updater signing key and a `darwin-aarch64` entry in `latest.json`.
