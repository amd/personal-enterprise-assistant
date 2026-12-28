# Documentation

The [in-app manual](app_manual.md) is available from **Help** in the lower-left corner of the desktop app.

## Get started

1. [Install Personal Enterprise Assistant](install.md)
2. [Connect a model gateway](LLM_gateway_setup.md) if your deployment supplies one
3. [Connect Microsoft and Teams](teams_setup.md): one sign-in covers Mail, Calendar and Teams
4. [Using Personal Enterprise Assistant](user_guide.md): the workspace, tasks, chat and dictation

## Organize your work

| I want to… | Guide |
|---|---|
| Create a project | [Create a project](projects.md) |
| Correct a task's project | [Move tasks between projects](task_projects.md) |
| Improve automatic assignment | [Project instructions](project_instructions.md) |
| See and change which models do the work | [Demo mode](demo_mode.md) |
| Search current public information with sources | [Public web search](web_search.md) |

Screenshots use fictional data, dark mode and a 1280 × 1024 app window.

## For developers

Technical documentation for building, running and maintaining Personal Enterprise Assistant.

- [Developer setup](developer/development.md): prerequisites, running from source, checks, upgrade testing
- [Local API](developer/api.md) shows how to make a first request, explore the routes and configure a model gateway or Teams.
- [Installers and releases](releasing.md) covers the release workflow, MSI verification and recovery, and the Mac app.
- [Deployment profiles](deployment_profiles.md) covers onboarding JSON, distribution options and repeatable upgrades.
- [Command-line guide](developer/command_line.md): `cos` commands for sign-in, scopes, sync, service, backups
- [Models and providers](developer/models_and_providers.md): model routing, cloud gateway registration, the Lemonade sidecar
- [Architecture](developer/architecture.md): the pipeline, the data store, credentials and calendar approval
- [Diagnostics](diagnostics.md): `COS_VERBOSE` tracing levels and local logs
- [Desktop shell](../desktop/README.md): how the app talks to the service, and the API contract
- [Design language](design_language.md) covers desktop styling and accessibility.
- [Connection wizard behavior](connect_wizard_spec.md) covers credential status and sign-in.

[Back to the project](../README.md)
