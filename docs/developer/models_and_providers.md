# Models and providers

[Documentation](../README.md) / [Developer setup](development.md) / Models and providers

How Chief of Staff picks a model for each job, how the AMD gateway is registered as
a cloud provider, and how the bundled Lemonade server is run. For the user-facing
key setup, see [Connect the LLM Gateway](../LLM_gateway_setup.md).

## Model routing

Every LLM call names its model directly — the registry name
`ModelSettings.assignments` holds for that tag, e.g. `amdoai.gpt-6-sol` or
`Qwen3-8B-GGUF` — and dispatches to Lemonade's `POST /chat/completions`. There is no
routing policy to install: a wrong or missing model is an ordinary HTTP error on the
same request, never a silent fall-through to a model nobody chose.

Shipped defaults (`src/chief_of_staff/config.py`):

| tag | model | where |
|---|---|---|
| `classify`, `extract` | `Qwen3-8B-GGUF` | local |
| `dictate` | `Qwen3-4B-Instruct-2507-GGUF` | local |
| `rank`, `code_review`, `chat`, `associate` | `amdoai.gpt-6-sol` | cloud |
| `summarize` | `amdonprem.GLM-5.3-Flash` | AMD on-prem |

Search embeddings are not a tag; they use `ModelSettings.embedding_model`
(`nomic-embed-text-v1-GGUF` by default) on `/api/v1/embeddings`.

Assignments can be changed in the app (Demo mode's model picker or profiles) or via
`PUT /models/{tag}`. A change is checked against Lemonade's catalogue before it is
stored, and is refused (`AssignmentRejected`) for a model that cannot serve the tag.
`cos lemonade policy` prints the current table and confirms each model is still in
the catalogue.

### Which cloud models can be called

AMD's gateway exposes two surfaces:

- **`/OpenAI`** — GPT, DeepSeek, Grok, Kimi, Phi. OpenAI wire, callable from
  `/chat/completions`. This is the default.
- **`/Anthropic`** — Claude. Anthropic wire, **not callable from here**: Lemonade
  serves that wire only from `/v1/messages`, which nothing here calls, and Claude
  returns 500 on the OpenAI surface. `is_dispatchable()` refuses such assignments
  up front.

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

```powershell
cos auth gateway          # paste the APIM key; stored in this app's vault, never echoed
cos lemonade provider     # registers it with Lemonade and verifies
```

`cos auth gateway` reads from stdin and reports only a length and a `sha256[:12]`
fingerprint. It verifies by registering with Lemonade and checking
`models_discovered`, and rolls back a key that resolves nothing — unless an
environment variable is taking precedence, which reports the same zero.

`cos lemonade provider` sends `ModelSettings.cloud_base_url` and the header settings
to Lemonade's `POST /v1/install`, then reports `models_discovered` — the only honest
success signal, since a provider with no usable key registers fine and serves
nothing. The app's first onboarding screen stores and registers a pasted key the same
way.

**One key, two providers.** `amdoai` (`/OpenAI`) and `amdonprem` (`/OnPrem`) are two
surfaces of the same gateway behind one subscription key. Both map to a single vault
entry, `amd-gateway` (`models/provider.KEY_NAME`); never copy the key into a second
entry.

**The key does not survive a Lemonade restart on its own.** The registration persists
to Lemonade's config; a key supplied over the API lives only in `lemond`'s memory. The
service re-asserts every stored key whenever it starts the sidecar, and
`cos lemonade provider` does the same by hand. Setting `LEMONADE_<PROVIDER>_API_KEY`
in `lemond`'s environment also persists, and takes precedence over a pasted key.

The registration `cos lemonade provider` sends:

```jsonc
{"backend": "cloud", "provider": "amdoai",
 "base_url": "https://llm-api.amd.com/OpenAI",      // no /v1; Lemonade appends /chat/completions
 "auth_header_name": "Ocp-Apim-Subscription-Key",   // not Authorization
 "auth_header_prefix": "",                          // bare key, no "Bearer "
 "wire_format": "openai"}
```

A wrong base-URL suffix yields an APIM 404 that reads like an auth failure.

## The Lemonade sidecar

`cos lemonade bootstrap` stages Lemonade into the runtime directory;
`cos lemonade status` shows where it came from.

**The service starts it.** COS checks `lemonade.preferred_port` (default **13306**)
first at startup and when resolving model requests. If that port is unavailable, it
tries `lemonade.attach_ports` (default **13305**, the standalone Lemonade port).
If neither has a usable instance, the service spawns the staged build on the
preferred port. Attaching lets COS coexist with a standalone server when the
Windows mutex would block a second instance. The service only stops a Lemonade
process it spawned.

The spawn runs on a background thread, so the API answers long before the sidecar is
ready — a cold start takes several minutes, most of it building the model cache. If
the bundle is missing, the spawn fails, or another process holds 13306, the service
still runs and the model stages skip; `cos doctor`'s `lemonade sidecar` row shows it.
Set `lemonade.enabled` to `false` to never spawn one.

`lemonade.bundle_url`, `bundle_sha256` and `bundle_version` can point the bootstrap at
a patched build without code changes; empty (the default) means the public release
pinned in `models/lemonade.py`. Two upstream Lemonade PRs are why that exists:

| PR | What it gives us |
|---|---|
| **3704** | per-request token telemetry — the per-model spend and speed in `GET /usage` |
| **3716** | a certificate fix needed to reach the `instinct-coder` provider's CA |

Once both are in a public release, bump the pinned version and the `instinct-coder`
assignment noted in `config.py` can be restored.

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
