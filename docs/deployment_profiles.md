# Deployment profiles

Use `deployment.json` to choose which connections people see on first run and in **Settings → Onboarding**, and to supply starting models for each routing profile. The file contains public configuration. Users supply their own credentials. The application only reads this file. Personal model choices are stored separately.

## Choose a distribution route

Start with a [verified Windows release](releasing.md#verify-a-published-generic-release).

| If you need | Deliver | Update source |
| --- | --- | --- |
| Built-in connections | Generic MSI unchanged | Built-in feed |
| Different connections or routing defaults | Generic MSI plus a separate `deployment.json` | Built-in feed |
| Your own update channel | A marked MSI with the profile and a signed repository policy | Your signed distribution feed |

Changing the JSON alone cannot redirect updates. A distributor that changes the MSI must sign the new bytes with the trusted updater identity and publish a matching manifest and installer.

## Create and validate `deployment.json`

Copy the [example](examples/deployment.json) and use the [schema](examples/deployment.schema.json) and loader from the release you will install. For example, v0.3.7 accepts the Outlook.com placeholder and v0.3.6 does not. Both use `schemaVersion: 1`.

Save UTF-8 JSON up to 1 MiB. Set `schemaVersion` to integer `1` and list up to 128 entries in `connections`. Their array order sets both screen sequences. Unknown fields and duplicate JSON keys are errors.

From the target checkout, substitute your file path in this validation command.

```powershell
.\.venv\Scripts\python.exe -c "from pathlib import Path; from chief_of_staff.deployment import read_deployment; read_deployment(Path('docs/examples/deployment.json'))"
```

The loader also checks IDs and URLs. For example, changing the example's `south` ID to `north` fails because `north` already exists. Restore `south` and rerun validation.

## Define each connection

Each entry needs a unique, stable `id`, a visible `label`, a `type` and its matching `authMethod`. Use `[a-z][a-z0-9_-]{0,63}` for IDs and 1–128 printable, nonblank characters for labels.

| `type` | `authMethod` | `endpoint` |
| --- | --- | --- |
| `gateway` | `api-key` or `bearer-key` | Required model API base URL |
| `jira` | `mcp-basic` or `mcp-pat` | Required Jira MCP URL |
| `jira` | `cloud-api-token` | Omit |
| `microsoft` | `device-code` | Omit |
| `outlook` | `unavailable` (placeholder) | Omit |
| `gmail` | `app-password` | Omit |
| `github` | `pat` | Omit |
| `hackernews` | `none` | Omit |

- **`tenantId`** is an optional directory GUID for `microsoft` only. Omit forbidden fields or set them to `null`.
- **`keyRequestUrl`** optionally links to a key request page. Both URL fields require absolute HTTPS without credentials, whitespace, query strings or fragments.
- **`instructionsMarkdown`** optionally supplies up to 4,096 characters of display text, emphasis, lists and HTTPS links. Keep secrets out of all fields.

An ID identifies a configuration. Multiple accounts can share it where supported. Keep the ID when renaming or reordering a screen. Changing provider, endpoint, authentication or tenant requires account verification before credential reuse. Each verified gateway account has its own Lemonade provider. Removing the account clears its runtime key immediately or at the next start if Lemonade is offline.

## Supply routing defaults

Set `defaultProfile` to `private`, `balanced` or `turbo` to choose the initial routing profile. It defaults to `balanced`. Under `routingProfiles`, each profile maps job names to targets. Omitted profiles and jobs use the existing build defaults. A connections-only file keeps the existing behavior.

Use a release whose loader supports these fields. Older installers reject routing fields even when the file still uses `schemaVersion: 1`.

The supported jobs are `classify`, `extract`, `associate`, `summarize`, `rank`, `code_review` and `chat`. Voice dictation has no routing entry. Unknown profiles, jobs, target fields and connection references are rejected during validation.

```json
{
  "defaultProfile": "balanced",
  "routingProfiles": {
    "private": {
      "chat": {"kind": "local", "model": "Qwen3-8B-GGUF"}
    },
    "balanced": {
      "summarize": {"kind": "gateway", "connectionId": "models", "route": "internal", "model": "document-reader"},
      "chat": {"kind": "gateway", "connectionId": "models", "model": "assistant"}
    },
    "turbo": {
      "classify": {"kind": "gateway", "connectionId": "models", "model": "fast-text"},
      "chat": {"kind": "gateway", "connectionId": "models", "model": "assistant"}
    }
  }
}
```

Add these fields beside `schemaVersion` and `connections`. The example gateway model names are illustrative. Replace them with model names available through your connection. A local target names its Lemonade registry model. A gateway target names a stable gateway `connectionId` and the model within that gateway. The app resolves the account-specific provider prefix on each installation. Keep account IDs, credentials and machine-specific provider prefixes out of the file.

A gateway target without `route` uses the connection's `endpoint`. For a second API surface under the same service, declare an object with `endpoint` in the connection's optional `routes` map and reference its key from the target. Named endpoints use the connection's authentication method and verified account. Each endpoint must be an HTTPS URL on the same origin as the main endpoint. Set `location` to `onprem` on a gateway connection or named route to identify an internal server in Demo mode. It defaults to `cloud` and does not change request routing.

```json
{
  "id": "models",
  "type": "gateway",
  "label": "Model service",
  "authMethod": "api-key",
  "endpoint": "https://models.example.test/v1",
  "routes": {"internal": {"endpoint": "https://models.example.test/internal/v1", "location": "onprem"}}
}
```

Changing the endpoint or named routes requires account verification before credentials can be reused. With multiple verified accounts for one connection, the app must have an unambiguous account binding. An unavailable account or model leaves the affected job unavailable and visible in Models. Verify the intended account or choose an available model, then retry. Cloud Chat models must also pass the application's tool-support check. The app does not preload models when it reads these defaults.

Each job uses its personal override for the selected profile, then the supplied profile default, then the build default. Users can customize every job in every profile, including the startup profile. Switching profiles restores that profile's personal choices. Reset removes the personal override and follows the default currently applied to that profile. A replaced deployment file takes effect when the profile is selected again or the service restarts. Inherited values update while saved choices and the user's selected profile remain intact. Models shows the assignments the running service actually uses. Save, Reset, switching profiles and restarting never write to `deployment.json`.

## Deliver the profile

1. If `COS_DEPLOYMENT_JSON` is set, it must name an existing absolute file.
2. Otherwise the app checks `%LOCALAPPDATA%\ChiefOfStaff\deployment.json`, then `%ProgramData%\ChiefOfStaff\deployment.json`. On a Mac it checks `~/.local/share/ChiefOfStaff/deployment.json`, then `Contents/Resources/deployment.json` inside the app.
3. The first existing file wins. An unreadable or invalid selection is an error. With no file, generic installs use built-in connections. A marked installation needs its distributor's profile.

Personal Enterprise Assistant detects the operating system’s time zone when the service starts. Restart the service after changing the system zone. The briefing schedule, calendar day boundaries and usage reports follow that zone, including daylight saving changes. If detection fails, the service uses UTC. Stored timestamps and export timestamps remain UTC.

To override the service time zone, set `COS_TIMEZONE` in `deployment.env`, for example `COS_TIMEZONE=UTC`. Omit it to follow the operating system. Desktop meeting times use the operating system’s clock. The backend requires an existing absolute file in `COS_DEPLOYMENT_FILE` if set, otherwise the same user-then-machine order. Process values override file settings.

For updates, a marked installation reads only `%LOCALAPPDATA%\ChiefOfStaff\deployment.env`. Use [sign_update_repository.py](../scripts/sign_update_repository.py) to sign one `COS_SIGNED_UPDATE_REPOSITORY` with the existing updater identity. Missing, duplicate or invalid policy disables updates. Repair the wrapper. Stable versions use `releases/latest/download/latest.json` and prereleases use `releases/download/beta-channel/latest.json`.

To distribute a Mac app with your profile, copy `deployment.json` into the app's `Contents/Resources`, sign the app again because this changes it, and create a new disk image.

## Automate a distribution check

This PowerShell example runs from the source checkout. The distributor supplies four functions for its own release process. Each must throw on failure. Keep processed tags and their pinned asset IDs and SHA-256 values in durable storage.

```powershell
$tags = @(gh api --paginate 'repos/{owner}/{repo}/releases' --jq '.[] | select(.published_at and (.draft == false) and (.prerelease == false)) | .tag_name')
if ($LASTEXITCODE) { throw 'Could not list releases' }
foreach ($tag in ($tags -cmatch '^v[0-9]+\.[0-9]+\.[0-9]+$' | Sort-Object { [version]$_.Substring(1) })) {
    if (Test-ProcessedTag $tag) { continue }
    $msi = Get-VerifiedInstaller $tag
    Install-TestUpgrade $msi 'docs/examples/deployment.json'
    Save-ProcessedTag $tag
}
```

`Test-ProcessedTag` skips previously checked tags and rejects changed assets. `Get-VerifiedInstaller` pins the tag, commit, asset and hash and runs the [release checks](releasing.md#verify-a-published-generic-release). `Install-TestUpgrade` validates and delivers the profile, upgrades a disposable Windows account from the preceding package and checks the version, installed hashes, screen order, retained sign-in and next update source. For a marked installer, check the registry marker and that invalid policy stops updates. For separate JSON, verify that the built-in feed stays unchanged. `Save-ProcessedTag` records success only after every check passes.
