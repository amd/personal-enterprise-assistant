# Models and providers

[Documentation](../README.md) / [Developer setup](development.md) / Models and providers

Personal Enterprise Assistant routes model requests through its bundled Lemonade server. For end-user
gateway setup, see [Connect a model gateway](../LLM_gateway_setup.md).

## Model routing

Each completion request names the registry model assigned to its task tag in
`ModelSettings.assignments`. A local model might be named `Qwen3-8B-GGUF`; a remote
model includes its provider prefix. Lemonade dispatches the request at
`POST /chat/completions`. Check `cos lemonade policy` for the assignments on your
installation and use the model picker to select a model available to that installation.

Search embeddings are not a tag; they use `ModelSettings.embedding_model`
(`nomic-embed-text-v1-GGUF` by default) on `/api/v1/embeddings`.

The build defaults all seven jobs to the local `Qwen3-8B-GGUF` model. A [deployment profile](../deployment_profiles.md#supply-routing-defaults) can supply different starting models for Private, Balanced and Turbo. Each profile remembers its own personal choices in the backend database. A personal choice takes precedence over the supplied default, which takes precedence over the build default. Startup restores the selected profile before scheduled work or CLI model calls begin.

Assignments can be changed in **Settings → Models**, in Demo mode, or via
`PUT /models/{tag}`. A change is checked against Lemonade's catalogue before it is
stored, and is refused (`AssignmentRejected`) for a model that cannot serve the tag.
`cos lemonade policy` prints the current table and confirms each model is still in
the catalogue. Reset removes the selected profile's personal override and restores its applied default. The app never writes to `deployment.json`.

Each CLI process restores the saved routing choices when it starts. If a separate CLI process changes them while the desktop service is running, restart that service to apply the changes there too.

On upgrade, older active model choices seed the initial profile while untouched jobs use the supplied defaults. The desktop imports its older browser profile preferences once at startup. That import preserves any newer explicit profile selection, personal edit or reset made through the service or CLI. Status responses and warm dispatch reuse the applied routing state. Replacing the deployment file does not change the displayed defaults ahead of the running assignments.

### Which cloud models can be called

Cloud models used by this route must expose the OpenAI-compatible chat completions
API. Lemonade serves Anthropic-format registrations through `/v1/messages`.
`is_dispatchable()` checks the wire format when validating an assignment.

The `chat` tag sends function tools, and whether a deployment accepts them changes
over time. Reassigning `chat` to a cloud model probes the deployment
(`models/assignments.probe_tool_support`) and stores the parameters it needs.

### Two constraints that still bite silently

- **Qwen3 spends the completion budget on thinking.** A tight `max_tokens` returns
  empty `content` with `finish_reason: "stop"`. Local budgets are sized for it.
- **Newer gateway deployments reject `max_tokens`** (HTTP 426) and need
  `max_completion_tokens`; carried per model as `ModelSpec.budget_param`.

[`AGENTS.md`](../../AGENTS.md) lists the rest, with the measurements behind them.

## Cloud provider setup

Declare a `gateway` connection in the [deployment profile](../deployment_profiles.md).
Set `endpoint` to the model service's HTTPS base URL. Use `api-key` for a subscription-key
header or `bearer-key` for bearer authentication. Users enter and verify their own keys
under **Settings → Onboarding**. The app stores a verified key in SecretStore and
registers the corresponding account with Lemonade. Select an available model from
that provider for each job that should use it.

For example, a deployment whose OpenAI-compatible API lives at
`https://models.example.org/v1/chat/completions` should set its gateway endpoint
to `https://models.example.org/v1`. Lemonade appends `/chat/completions` when
dispatching a request. A missing or repeated path segment may return HTTP 404
even with a valid key.

Lemonade keeps a key supplied through its API in memory. Personal Enterprise Assistant supplies
verified keys again when the model runtime starts. If a registered provider shows no
models, check the account, endpoint and model access before assigning a job to it.

## The Lemonade sidecar

`cos lemonade bootstrap` stages Lemonade into the runtime directory;
`cos lemonade status` shows where it came from.

**The service starts it.** COS checks `lemonade.preferred_port` (default **13306**)
first at startup and when resolving model requests. If that port is unavailable, it
tries `lemonade.attach_ports` (default **13305**, the standalone Lemonade port).
If neither has a usable instance, the service spawns the staged build on the
preferred port. Attaching lets COS coexist with a standalone server when the
Windows mutex would block a second instance. The service only stops a Lemonade
process it spawned. The packaged Mac app does not attach by default, because it can
neither set up nor download models for a Lemonade it did not start.

The spawn runs on a background thread, so the API answers long before the sidecar is
ready — a cold start takes several minutes, most of it building the model cache. If
the bundle is missing, the spawn fails, or another process holds 13306, the service
still runs and the model stages skip; `cos doctor`'s `lemonade sidecar` row shows it.
Set `lemonade.enabled` to `false` to never spawn one.

`lemonade.bundle_url`, `bundle_sha256` and `bundle_version` can point the bootstrap at
a patched build without code changes; empty (the default) means the public release
pinned in `models/lemonade.py`.

### Tuning commands

`install.ps1` runs all three after the service is up; run them by hand if that wait
timed out. Each one fails quietly if skipped, and each has a `cos doctor` row.

| Command | What it fixes | `cos doctor` row |
|---|---|---|
| `cos lemonade embed-setup` | Raises the embedding batch size. Without it, long mails are indexed only partly. | `embedding capacity` |
| `cos lemonade capacity-setup` | Lets Lemonade keep more than one local model loaded, so sync and chat don't evict each other. | `model capacity` |
| `cos lemonade context-setup` | Raises a local chat model's context from 4096 to `chat_context_size` (32768). A no-op while `chat` is on a cloud model. Re-run after moving `chat` to a different local model. | `chat context` |

## Hardware

Built and tested on a **Ryzen AI MAX+ PRO 395** (`gfx1151` GPU, XDNA2 NPU).
`cos doctor`'s `hardware` row reports what Lemonade can use. On other silicon:

- **Dictation's default `rocm` backend will not load.** Set
  `voice.whispercpp_backend` to `vulkan` or `cpu`.
- **FLM models cannot run**, so local work falls back to GPU or CPU.

If the machine is far from this, route everything to the cloud gateway.

## Model downloads on macOS

Lemonade's macOS build does not use the certificates macOS trusts, so its downloads fail on a network whose proxy re-signs HTTPS traffic. `models/direct_download.py` covers that for a Lemonade the app started itself. It never writes to or restarts one it only attached to.

- **Models:** Lemonade tries first. If it fails, the app downloads the same files into the Hugging Face cache Lemonade uses and checks their published SHA-256. An interrupted download resumes.
- **Backends:** the app installs a missing llama.cpp or whisper.cpp backend before it loads a model. Lemonade would otherwise retry its own download during the load and unload every other model.
- **Restart:** Lemonade finds new files only when it starts. The app restarts it once, after the last queued download, and loads the models that were ready before.

Progress appears in the same place as Lemonade's own downloads. If `lemond` starts to use the system certificates, this module can be removed.
