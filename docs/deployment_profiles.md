# Deployment profiles

A deployment profile provides public connection metadata for an organization's installation. It changes the connection sequence shown in onboarding. It never contains a user credential. Each user enters and verifies their own account credentials after installation.

This guide covers the profile and distribution choices. For the generic Windows release, its assets, signatures, and update feed, see [Windows installer and releases](releasing.md).

## Choose a distribution route

```mermaid
flowchart TD
  A["Verified generic MSI"] --> B["Install unchanged"]
  B --> C["Built-in connections"]
  B --> D["Deliver deployment.json separately"]
  C --> E["Built-in update feed"]
  D --> E
  A --> F["Distributor packages deployment.json and signed update policy"]
  F --> G["Signs the changed MSI and publishes a matching update manifest"]
  G --> H["Marked installation uses its verified distribution route"]
```

| Route | Onboarding connections | Update source | Distributor responsibility |
| --- | --- | --- | --- |
| Generic MSI | Built-in list in that released MSI | Generic release feed | None beyond verifying and installing the generic MSI |
| Generic MSI with a separate profile | `deployment.json` supplied beside the installation | Generic release feed | Validate and deliver the public JSON file |
| Marked distribution MSI | Packaged `deployment.json` and a signed update policy | The signed distribution repository | Package and sign the changed MSI, publish its matching update manifest and assets, and operate its distribution infrastructure |

The second route changes only the connection list. It does not redirect updates. The third route is for a distributor that owns the complete update route. Its wrapper records that the installation requires a profile, so a broken profile does not silently use the generic update host.

Use the generic MSI unchanged when its built-in connections are sufficient. Use a separate JSON file when only the onboarding metadata differs. Use a marked distribution when the distributor will also maintain the matching update repository and signed artifacts. Keep distribution-specific automation, credentials, hosting, and operator procedures outside this repository.

## Create and validate `deployment.json`

Start from the [synthetic example](examples/deployment.json) and keep the [JSON Schema](examples/deployment.schema.json) with the profile. The file is UTF-8 JSON, up to 1 MiB, with this top-level shape.

```json
{
  "schemaVersion": 1,
  "connections": []
}
```

`schemaVersion` must be the integer `1`. Unknown properties and duplicate JSON property names are errors. There can be at most 128 connections, and every connection `id` must be unique.

The schema describes the document shape. Run `read_deployment` before delivery because it also enforces duplicate connection IDs and the application's URL rules. Validate with the schema and loader from the release being installed. Current source accepts `outlook` with `unavailable`, while v0.3.6 did not, despite both accepting `schemaVersion: 1`. The supplied example is accepted by v0.3.5, v0.3.6, and current source.

`connections` is an ordered list. The first-run wizard starts at its first entry, and **Settings → Onboarding** presents the same order. Changing the array order changes both screens. The example lists Microsoft first, then two Jira configurations, a model gateway, and Gmail. It deliberately uses only `example.test` endpoints.

The generic fallback list belongs to the installed application version. Current source falls back to Outlook.com, Gmail, GitHub, Jira Cloud, and Hacker News. The generic v0.3.6 MSI used Microsoft, Google, GitHub, Jira Cloud, and Hacker News. Verify the screen order from the MSI you actually distribute rather than assuming that current source describes an earlier release.

Validate the checked-in example with the project's Python environment.

```powershell
.\.venv\Scripts\python.exe -c "from pathlib import Path; from chief_of_staff.deployment import read_deployment; read_deployment(Path('docs/examples/deployment.json'))"
if ($LASTEXITCODE) { throw 'The example deployment profile is invalid.' }
```

The following edit is invalid because the two connection entries reuse `id`.

```json
{
  "schemaVersion": 1,
  "connections": [
    {"id": "mail", "type": "gmail", "label": "Personal inbox", "authMethod": "app-password"},
    {"id": "mail", "type": "github", "label": "Source control", "authMethod": "pat"}
  ]
}
```

Give the second entry its own stable ID, such as `source-control`, then run the same `read_deployment` command against the edited file. A duplicate ID is rejected rather than choosing one configuration.

## Define each connection

Every entry requires `id`, `type`, `label`, and `authMethod`.

| Field | Meaning and validation |
| --- | --- |
| `id` | Stable configuration identity. It starts with a lowercase ASCII letter, then uses lowercase letters, digits, `_`, or `-`, with at most 64 characters. IDs are unique across the list. Keep an ID when changing only a label or position. |
| `type` | One of `gateway`, `jira`, `outlook`, `microsoft`, `gmail`, `github`, or `hackernews`. It determines the permitted authentication methods and fields below. |
| `label` | Visible onboarding label. It contains printable non-blank text and is at most 128 characters. |
| `authMethod` | Authentication method permitted for the selected `type`. The exact combinations are listed below. |
| `endpoint` | Credential-free absolute HTTPS URL for a gateway or Jira MCP connection. It is required for those methods and forbidden for the other connection kinds. It cannot contain a user name, password, query string, fragment, whitespace, or an invalid port. |
| `keyRequestUrl` | Optional credential-free absolute HTTPS page that tells a user how to obtain their own key. It follows the same URL restrictions as `endpoint`. |
| `instructionsMarkdown` | Optional user-facing guidance, up to 4,096 characters. It supports text, emphasis, lists, and HTTPS links as safe display content. HTML, scripts, and embedded images do not execute. Do not put credentials or confidential values in this text. |
| `tenantId` | Optional Microsoft directory GUID. It is accepted only for a `microsoft` connection. |

Use these exact type and authentication combinations.

| Type | `authMethod` | `endpoint` | `tenantId` |
| --- | --- | --- | --- |
| `gateway` | `api-key` or `bearer-key` | Required | Forbidden |
| `jira` | `mcp-basic` or `mcp-pat` | Required | Forbidden |
| `jira` | `cloud-api-token` | Omit or set to `null` | Forbidden |
| `outlook` | `unavailable` | Omit or set to `null` | Forbidden |
| `microsoft` | `device-code` | Omit or set to `null` | Optional directory GUID |
| `gmail` | `app-password` | Omit or set to `null` | Forbidden |
| `github` | `pat` | Omit or set to `null` | Forbidden |
| `hackernews` | `none` | Omit or set to `null` | Forbidden |

In this table, **Forbidden** means that a non-null value is rejected. Omit the field or set it to `null`.

`keyRequestUrl` and `instructionsMarkdown` are optional for every supported connection. They are public display metadata. A profile must never add a key, a token, an update URL, or any other unsupported property.

Connection IDs name configurations. A user account has an additional local identity, so one connection can support multiple accounts where the connector allows it. Repeat a type or endpoint when the deployment needs separate configuration entries. A changed endpoint, authentication method, provider, or tenant requires the account to be verified again before its saved credential is reused.

Each verified model-gateway account appears under its own Lemonade provider in model settings. Removing an account clears its runtime key when Lemonade is available, or schedules that cleanup for the next start. A changed gateway destination receives a new provider registration after the user verifies the account again.

## Deliver the onboarding profile

At startup, Chief of Staff selects the first applicable JSON file in this order.

1. The absolute path in `COS_DEPLOYMENT_JSON`.
2. `%LOCALAPPDATA%\ChiefOfStaff\deployment.json`.
3. `%ProgramData%\ChiefOfStaff\deployment.json`.

The first existing path wins. An invalid selected file is a configuration error. The application does not skip it and try a later file. A missing, unreadable, or relative `COS_DEPLOYMENT_JSON` path is an error, rather than a request to fall back. An installation marked by a distribution wrapper requires its profile. A missing or invalid marked profile is also a configuration error, with a repair or upgrade through that distributor's wrapper as the recovery path.

For an unchanged generic MSI, a distributor can deliver a validated JSON file to one of those locations. For a per-user installation, place it under the recipient's `%LOCALAPPDATA%\ChiefOfStaff` directory. A machine-wide delivery can use `%ProgramData%\ChiefOfStaff` when no per-user file is intended. Test the same location and account context that the deployment system will use.

## Keep settings and updater policy separate

`deployment.env` remains a UTF-8 settings file. The backend requires an existing absolute `COS_DEPLOYMENT_FILE` when that variable is set. Otherwise it looks for `%LOCALAPPDATA%\ChiefOfStaff\deployment.env`, then `%ProgramData%\ChiefOfStaff\deployment.env`. If none is selected, it uses the product defaults. Process environment values take precedence over values in the selected file. For example, a distributor may provide a supported setting such as `COS_TIMEZONE=UTC`.

`deployment.env` has no connection list. It cannot substitute for `deployment.json`, and changing JSON alone leaves the generic update source unchanged.

A marked distribution adds one signed `COS_SIGNED_UPDATE_REPOSITORY` policy to its installed `%LOCALAPPDATA%\ChiefOfStaff\deployment.env`. The policy names a credential-free HTTPS repository and is verified against the updater public key already compiled into the generic desktop shell. It cannot replace that trusted key. The update router reads this installed per-user file only. It does not use `COS_DEPLOYMENT_FILE` or the `%ProgramData%` settings search when choosing a marked installation's update route.

The JSON file is public connection metadata. The signed policy is a distinct environment-file value. An authorized distributor signs it with the existing trusted updater identity using [sign_update_repository.py](../scripts/sign_update_repository.py).

If a marked installation has no policy, a duplicate policy, an invalid signature, or an invalid repository URL, the updater clears its endpoints and records the rejected policy. It does not fall back to the generic update host. Repair or upgrade it with a valid distribution package. An unmarked generic MSI continues to use its baked-in generic feed.

The marked stable route ends in `releases/latest/download/latest.json`. A prerelease binary uses `releases/download/beta-channel/latest.json`. Neither route is controlled by display JSON. Marked routes require a signed update version, so the distribution MSI signature must carry the version that its update manifest declares.

## Script a repeatable distribution check

The following PowerShell outline is an interface for a distributor's own automation. `Build-Distribution.ps1`, `Test-DistributionCandidate.ps1`, `Publish-DistributionRelease.ps1`, the approved digest record, signing service, distribution repository, and delivery system are supplied by the distributor. They are intentionally not included here. Run the test hook only on a disposable Windows profile or test machine.

Run [Verify a published generic release](releasing.md#verify-a-published-generic-release) in the same PowerShell session first. It leaves the verified generic MSI in `$VerifiedMsi` and its recorded digest in `$ExpectedMsiSha256`. That recipe verifies the versioned MSI, `.sig`, `SHA256SUMS.txt`, and `latest.json`. Set `$DistributionDirectory` to the folder holding the distributor's inputs and hooks. Set `$TargetCheckout` to a checkout of the release being distributed and prepare its `.venv` with that release's dependencies. Each distributor script must exit 0 on success and exit nonzero or throw on failure.

```powershell
$ErrorActionPreference = 'Stop'
$DistributionDirectory = 'C:\distribution-inputs'
$TargetCheckout = 'C:\src\chief-of-staff-release'
$stateFile = Join-Path $DistributionDirectory 'processed-tags.txt'
$approvedDigests = Get-Content (Join-Path $DistributionDirectory 'approved-msi-digests.json') -Raw |
    ConvertFrom-Json

# Run from the verified generic repository checkout. Do not overwrite the
# $Repository, $Tag, $VerifiedMsi, or $ExpectedMsiSha256 variables above.
$genericRepository = gh repo view --json nameWithOwner --jq .nameWithOwner
if ($LASTEXITCODE -ne 0) { throw 'Could not identify the generic repository.' }
if ($genericRepository -cne $Repository) { throw 'The checkout is not the verified generic repository.' }
$publishedRelease = gh release view --repo $genericRepository --json tagName,isDraft,isPrerelease |
    ConvertFrom-Json
if ($LASTEXITCODE -ne 0) { throw 'Could not read the published generic release.' }
if ($publishedRelease.isDraft -or $publishedRelease.isPrerelease) { throw 'A published stable generic release is required.' }
if ($publishedRelease.tagName -cne $Tag) { throw 'The discovered release differs from the verified tag.' }

$candidateTag = $publishedRelease.tagName
if ((Test-Path $stateFile) -and ((Get-Content $stateFile) -contains $candidateTag)) {
    Write-Host "Already processed $candidateTag"
    return
}

$approvedDigest = $approvedDigests.PSObject.Properties[$candidateTag].Value
if ($approvedDigest -notmatch '^[0-9a-f]{64}$') { throw "No approved digest for $candidateTag" }
if (-not (Test-Path -LiteralPath $VerifiedMsi)) { throw 'Run the generic release verification first.' }
$actualDigest = (Get-FileHash -LiteralPath $VerifiedMsi -Algorithm SHA256).Hash.ToLowerInvariant()
if ($actualDigest -ne $ExpectedMsiSha256 -or $actualDigest -ne $approvedDigest) {
    throw 'The verified MSI does not match the approved digest.'
}

$deploymentJson = Join-Path $DistributionDirectory 'deployment.json'
$deploymentEnv = Join-Path $DistributionDirectory 'deployment.env'
$targetPython = Join-Path $TargetCheckout '.venv\Scripts\python.exe'
& $targetPython -c "from pathlib import Path; from chief_of_staff.deployment import read_deployment; import sys; read_deployment(Path(sys.argv[1]))" $deploymentJson
if ($LASTEXITCODE -ne 0) { throw 'deployment.json is invalid.' }
$jsonDigest = (Get-FileHash -LiteralPath $deploymentJson -Algorithm SHA256).Hash
$envDigest = (Get-FileHash -LiteralPath $deploymentEnv -Algorithm SHA256).Hash

$candidateMsi = Join-Path $DistributionDirectory "output\ExampleOrg-Chief-of-Staff_$($candidateTag.TrimStart('v'))_x64_en-US.msi"
& (Join-Path $DistributionDirectory 'Build-Distribution.ps1') `
    -InputMsi $VerifiedMsi -DeploymentJson $deploymentJson -DeploymentEnv $deploymentEnv `
    -OutputMsi $candidateMsi -ReleaseTag $candidateTag
if ($LASTEXITCODE -ne 0) { throw 'Distribution packaging failed.' }

# The distributor supplies an older distribution MSI. The test hook checks the
# candidate ProductVersion, upgrades a disposable profile, checks both deployed
# file digests and DeploymentProfile=1, and fails on any mismatch.
& (Join-Path $DistributionDirectory 'Test-DistributionCandidate.ps1') `
    -PreviousMsi $env:PREVIOUS_DISTRIBUTION_MSI -CandidateMsi $candidateMsi `
    -ExpectedProductVersion ($candidateTag.TrimStart('v')) `
    -ExpectedDeploymentJsonSha256 $jsonDigest -ExpectedDeploymentEnvSha256 $envDigest
if ($LASTEXITCODE -ne 0) { throw 'Distribution upgrade verification failed.' }

& (Join-Path $DistributionDirectory 'Publish-DistributionRelease.ps1') `
    -Msi $candidateMsi -ReleaseTag $candidateTag
if ($LASTEXITCODE -ne 0) { throw 'Distribution publication failed.' }
Add-Content -LiteralPath $stateFile -Value $candidateTag
```

The test hook must install the previous package before the candidate, quote MSI paths, and use a hidden installer process when it invokes `msiexec`. It must return a nonzero status for a missing previous package, a ProductVersion mismatch, failed upgrade, changed profile digest, missing marked-installation registry value, or absent policy. Record the first-run and **Settings → Onboarding** screen order as part of that disposable-profile test. It exits 0 only after every check passes, and exits nonzero or throws for every failure.

The example pins the input generic MSI before the distributor changes it. The resulting distribution MSI needs its own updater signature under the public key trusted by the generic shell, plus its own update manifest, release assets, and verification because its bytes differ. Windows publisher signing is separate from the updater signature. It is an optional Windows trust decision and cannot replace the updater signature used by the application.

## Test the installed experience

For each supported release, use separate disposable Windows accounts for the generic MSI and the distribution package. Before the update, record the visible connection labels and order from first-run onboarding. Reopen **Settings → Onboarding** and record the same order. Upgrade with the next package from the same route, then repeat the two observations and confirm the delivered JSON and `deployment.env` remain present.

For an unchanged generic MSI plus separate JSON, also check that the connection order changes while the updater still resolves the generic feed. For a marked distribution, check that its valid signed policy chooses its distribution feed. Then test a missing or invalid policy and confirm that update checks have no fallback feed. These are package-level checks. Do not perform them against a developer installation or an account containing real user data.
