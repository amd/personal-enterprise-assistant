# Local API

[Documentation](../README.md#for-developers) / Local API

The desktop app calls a local HTTP service. Browse the [OpenAPI contract](../../openapi.json) for paths, parameters and response types without running the app. With the service running, open `/docs` for interactive requests, `/redoc` for reference or `/openapi.json` for the schema of that build.

## Make a first request

Use the [Python environment](development.md#run-your-first-test) from Developer setup. Open two PowerShell terminals at the repository root. In the first, start the service on its default port.

```powershell
.\.venv\Scripts\Activate.ps1
cos serve --no-scheduler
```

This skips scheduled jobs and automatic Lemonade startup. The service still opens and migrates the configured database. If another instance uses port 8765, choose a free port with `--port` and change `$base` below.

In the second terminal, check that the service is running and read its state.

```powershell
.\.venv\Scripts\Activate.ps1
$base = 'http://127.0.0.1:8765'
Invoke-RestMethod "$base/health"
Invoke-RestMethod "$base/status" -Headers @{ Authorization = "Bearer $(cos internal api-token)" } |
    Select-Object version, scheduler_running, sync_running
```

`GET /health` returns `status` and `version` even before you connect an account. Expect `scheduler_running` to be false for this launch. A successful `GET /status` also confirms that the service accepted your token.

Only `/health`, `/docs`, `/redoc` and `/openapi.json` are token-free. Capture the CLI output directly in the authorization header as above. Keep the token out of terminal output, URLs and logs. A missing or invalid token returns 401. If you get 403, check the request's Host and Origin against the [local access rules](../../src/chief_of_staff/api/security.py).

## Find a route

| Goal | Starting points |
| --- | --- |
| Read a briefing or manage work | `GET /briefing`, `GET /projects`, `GET /tasks` and `POST /tasks/{task_key}/edit` |
| Check collection | `GET /sources`, `GET /scopes` and `GET /runs` |
| Start a sync | `POST /sync` queues work. Poll `GET /sync/progress` or stream server-sent events from `GET /events`. |
| Chat or transcribe audio | `POST /chat`, `GET /chat/sessions` and `POST /voice/transcribe` |
| Inspect connections, models and usage | `GET /connections`, `GET /models` and `GET /usage` |
| Review calendar changes | `GET /calendar/events` and `GET /approvals` |

Calendar writes require explicit human consent. Only call `POST /approvals/{proposal_id}/approve` in response to the user's approval. Applying the approved change is a separate request to `POST /approvals/{proposal_id}/apply`.

## Configure a model gateway or Teams

Start with `GET /connections` to see which connections and accounts the service knows about. To add a connection, copy the [example deployment.json](../examples/deployment.json) outside the checkout, edit its `connections` list and [validate the profile](../deployment_profiles.md#create-and-validate-deploymentjson). Set `COS_DEPLOYMENT_JSON` to the file's absolute path in the service terminal before starting `cos serve`. Keep credentials out of the file.

- **LLM gateway** — Set `type` to `gateway`, choose `api-key` or `bearer-key` for `authMethod` and set `endpoint` to the HTTPS API base URL. Lemonade appends `/chat/completions`. [Verify your key in Onboarding](../LLM_gateway_setup.md), then check `available` in `GET /models` with Lemonade running. To assign models by task, see [routing defaults](../deployment_profiles.md#supply-routing-defaults).
- **Teams** — Set `type` to `microsoft` and `authMethod` to `device-code`. Omit `endpoint`. You can specify a directory GUID in `tenantId`. [Sign in with a work or school account](../teams_setup.md) once for Mail, Calendar and Teams. Teams can be unavailable even when Mail works. To fetch data for just that account, call `POST /connections/{connection_id}/accounts/{account_id}/sync` and check the `failed` list for Teams even on HTTP 200.

For implementation details, follow a request from the [desktop client](../../desktop/src/lib/api.ts) to its [route handler](../../src/chief_of_staff/api/routes) and [schemas](../../src/chief_of_staff/api/schemas.py). If you change the API, [regenerate the desktop contract](../../desktop/README.md#the-contract).
