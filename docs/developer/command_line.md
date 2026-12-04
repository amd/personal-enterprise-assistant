# Command-line guide

[Documentation](../README.md) / [Developer setup](development.md) / Command line

Use the `cos` command for scripted setup,
troubleshooting, or a development checkout. Most people never need it — see
[Install](../install.md) for the normal path.

## Check what is missing

```powershell
cos doctor             # every check; each failing row prints the command that fixes it
cos doctor --offline   # skip anything that contacts Lemonade or a source
cos setup              # migrate the database, then run the same checks
```

`cos setup` and `cos doctor` run the same checks, so they cannot disagree about what
"ready" means. Work down the list and re-run until it says **Ready**.

## Sign in

```powershell
cos auth gateway      # the AMD gateway key, pasted; never echoed or logged
cos auth graph        # Microsoft device code -- also enables Teams
cos auth github       # a fine-grained PAT; see permissions below
cos auth jira         # see below
cos auth status       # what is connected
```

The gateway, GitHub and Jira commands read secrets from stdin and store them in
Windows Credential Manager or a DPAPI-encrypted file. Microsoft uses a device code
instead.

**Microsoft.** `cos auth graph` prints Microsoft's URL and code and waits.
`--no-wait` starts the flow and returns; run `cos auth graph --finish` after
completing the browser sign-in. To force a fresh sign-in, `cos auth signout` then
`cos auth graph` — this removes the Graph credential, so Mail and Calendar go
offline too until you finish.

**GitHub.** A PAT is effectively required on the corporate network: the anonymous
quota is 60 requests/hour per IP, and the shared NAT exhausts it. Public repositories
need no permissions; for private repositories select each repository and grant read
access to Metadata, Issues and Pull requests.

**Jira comes in two flavours.** Pick the one where your issues live; the wrong one is
refused with *"Jira resolved it to no account with access"*, which looks like a
permissions problem.

| your Jira | token from | command |
|---|---|---|
| `amd.atlassian.net` (Cloud) | `id.atlassian.com/manage-profile/security/api-tokens` | `cos auth jira --email you@example.com` (token on stdin) |
| `jira.xilinx.com` (on-prem) | `jira.xilinx.com/secure/ViewProfile.jspa` → Personal Access Tokens | `cos auth jira --url https://mcp-platform.amd.com/mcp/xilinx_atlassian` |

For on-prem, paste `Token` followed by a space and your PAT at the prompt. The
scheme is `Token`, not `Bearer`; `Bearer` answers HTTP 401.

**Checking Teams** without calling a model (prints real message content — run it
privately):

```powershell
cos fetch teams --hours 24 --limit 5
```

## Tell it what to watch

The database starts empty. GitHub and Hacker News fetch nothing until you add
scopes for them; Jira fetches all accessible projects when none are specified.

```powershell
cos scopes list
cos scopes add github repo ggml-org/llama.cpp
cos scopes add github login your-github-username     # makes review requests "yours"
cos scopes add hackernews topic "AMD" --weight 2
cos scopes disable hackernews topic "AMD"          # pause this scope
cos scopes remove github repo ggml-org/llama.cpp    # remove this repository
```

## Sync and read the results

```powershell
cos sync       # fetch -> cluster -> extract -> rank -> narrate
cos brief      # today's briefing
cos review     # only the pull-request review stage
cos runs       # recent runs and their outcome
cos tasks list
```

- **The default first CLI sync reaches back 30 days** per source and can take tens of minutes;
  later ones cover 24 hours (72 on a Monday). `initial_lookback_days` and
  `initial_max_items` control the initial backfill. The desktop **Start first sync** button explicitly requests eight hours.
- **Scheduled syncing starts only after the first manual sync** — from the app or
  `cos sync`. Until then scheduled jobs skip with `reason=first_sync_pending`.
- **The full briefing runs at 7am.** Tasks also refresh every 30 minutes without a
  new narrative (`task_refresh_minutes`, `0` to disable).
- **Pull requests awaiting your review get a written review** on each pass
  (`code_review_on_sync`). An unchanged diff is never re-reviewed.

## The background service

```powershell
cos service install    # logon task: API, live updates, and the 7am schedule, no console
cos service status
cos service remove
cos serve              # the same service, in a terminal
```

It is a logon task rather than a Windows service because a service runs with no user
profile, and every credential here belongs to the signed-in user. Opening the desktop
app also starts the service if nothing is listening, so the task only matters for the
7am briefing on a morning you never open the app.

**"Access denied" when installing the logon task** is usually endpoint security: a
logon task launching a windowless executable under `%LOCALAPPDATA%` matches a malware
persistence pattern. The app still works; for the unattended briefing, keep
`cos serve` running or ask IT to allow `cosw.exe`.

## Backups

Each update backs up your projects and manual task moves to
`%LOCALAPPDATA%\ChiefOfStaff\backup\` before changing the database (`install.ps1
-SkipBackup` skips it).

```powershell
cos backup list
cos backup create
cos backup restore --dry-run   # what restoring the newest would change
cos backup restore             # close the app first
```

Restoring is safe to repeat. After a fresh database there are no tasks yet, so
restore, sync, then restore again to put manual moves back.

## Models and Lemonade

```powershell
cos lemonade status       # where the sidecar came from, whether it is up
cos lemonade provider     # re-register the gateway key with Lemonade
cos lemonade policy       # which model each job uses, checked against the catalogue
```

See [Models and providers](models_and_providers.md) for the tuning commands
(`embed-setup`, `capacity-setup`, `context-setup`) and how the sidecar is run.

## Handing the machine on

`cos auth signout --all` removes every stored credential. The database is separate
and has to be deleted by hand: `%LOCALAPPDATA%\ChiefOfStaff\cos-v2.db`.

## Troubleshooting

| Symptom | Check |
|---|---|
| App opens, everything empty | check `cos service status` and `cos runs`; start the first sync if none has run |
| A source always fetches 0 items | check its sign-in with `cos auth status` and its configured scopes with `cos scopes list` |
| Cloud jobs fail, local ones work | `cos lemonade provider`; look for models discovered on both providers |
| Briefing reads oddly, nothing errors | which model a job is on — `cos lemonade policy` |
| Microsoft sign-in stuck after the browser finished | `cos auth graph --finish` |
