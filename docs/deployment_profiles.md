# Deployment profiles

A deployment profile describes the connections that appear in onboarding. Administrators can distribute the same Windows app to different organizations and supply different metadata. Users enter their own credentials after installation.

The first-run wizard and **Settings → Onboarding** follow the same connection order. The
first-run wizard opens before the first sync, and users can return to Settings after dismissing it.

## Locate or validate a profile

CoS checks an absolute path in `COS_DEPLOYMENT_JSON`, then `%LOCALAPPDATA%\ChiefOfStaff\deployment.json`, then `%ProgramData%\ChiefOfStaff\deployment.json`. The first available file wins. Without a file, a generic installation shows Outlook.com (personal sign-in is pending), personal Gmail, GitHub, Jira Cloud and Hacker News. A Windows installation marked by a wrapper requires its distribution's profile. A malformed file, missing explicit override or missing marked profile produces a configuration error.

Use UTF-8 JSON, schema version 1, up to 128 connections and a maximum file size of 1 MiB. Unknown properties and duplicate JSON members are errors. The [schema](examples/deployment.schema.json) describes field types. The [example](examples/deployment.json) includes two different connections to the same Jira service. Validate with the project's Python environment:

```powershell
.\.venv\Scripts\python.exe -c "from pathlib import Path; from chief_of_staff.deployment import read_deployment; read_deployment(Path('docs/examples/deployment.json'))"
```

## Describe a connection

Every entry requires `id`, `type`, `label` and `authMethod`. The array order sets the onboarding order. IDs start with a lowercase letter and contain lowercase ASCII letters, digits, underscores or hyphens, up to 64 characters. Keep the ID fixed when translating a label or moving a screen.

| Type | Supported authentication | Required configuration |
| --- | --- | --- |
| `gateway` | `api-key` (subscription-key header) or `bearer-key` (Bearer) | `endpoint`, the approved model API base URL |
| `jira` | `cloud-api-token` | Each account supplies its own Atlassian Cloud site, email and classic API token during onboarding |
| `jira` | `mcp-basic` or `mcp-pat` | `endpoint`, the approved Jira MCP service URL |
| `outlook` | `unavailable` | Personal Outlook.com onboarding placeholder |
| `microsoft` | `device-code` | Optional `tenantId` as a directory GUID for an organizational tenant |
| `gmail` | `app-password` | Personal Gmail using IMAP |
| `github` | `pat` | GitHub personal access token |
| `hackernews` | `none` | Public feed |

Only Jira MCP and gateway entries accept a profile endpoint. The optional `keyRequestUrl` opens an information page for the user. These URLs must be absolute HTTPS destinations without embedded credentials, query strings or fragments. Optional `instructionsMarkdown` supports text, emphasis, lists and HTTPS links. The app treats it as display content. HTML, scripts and embedded images cannot execute. Keep secrets out of labels, free text, links and comments in packaging inputs. Field validation cannot recognize every credential embedded in ordinary prose.

## Account identity and access

The connection ID identifies a configuration. CoS assigns an additional local identity to each user account. Repeat a connector type or endpoint when separate configuration entries are needed. Users may also attach multiple accounts to one supported connection. Labels affect display. The connection endpoint, provider, authentication method and tenant determine where its account can authenticate. Changes to these values require explicit verification before reusing credentials. SecretStore stores verified credentials in Windows Credential Manager or, for large values, the existing per-user protected storage. Ship public metadata only. Every recipient can extract MSI resources.

Each verified model gateway account appears under its own Lemonade provider name. Choose a model from that provider in model settings. Removing an account clears its runtime key when Lemonade is available. The app retries cleanup at the next start if Lemonade is offline. A gateway that changes its destination receives a new provider registration after the user verifies the account again. Existing saved assignments for the original enterprise service keep their provider aliases.

## Migration and updater trust

The JSON file supplies the ordered connection list. Existing `deployment.env` continues to supply supported runtime settings and the separately signed update policy. The updater's repository, channel and signing key remain outside the display schema. Install both files through the distribution wrapper before testing an upgrade from an earlier package. An older marked installation without JSON needs its distributor's replacement profile because the old environment format omitted the ordered connection list.

For a pre-release test, use one pinned generic MSI and record its SHA-256. Test unwrapped, wrapped with the primary organization's metadata, and wrapped again using the synthetic example. Use separate disposable Windows accounts. Record the input digest, the installed file digest, the actual screen order and labels, and the credential and stable-update checks on an upgrade. Reinstall or reset with a configured wrapper should preserve its installed metadata.
