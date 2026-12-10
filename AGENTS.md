# Working in this repo

A Windows desktop agent that prepares a workday from Outlook mail and calendar, Teams,
Jira, GitHub and Hacker News, using local and cloud models through Lemonade. See
`docs/developer/architecture.md` for current product requirements and architecture.
References to "the PRD" in historical comments refer to the original demo brief.
Read `README.md` for the user-facing view and `docs/developer/` for setup and model routing.
**Anything that changes how the app looks: `docs/design_language.md` first** —
Windows conventions over Apple's, WCAG floors enforced by `tests/test_design_tokens.py`,
and the AMD palette's one genuine surprise (every accent fails the text bar on white,
which is why the neutral ramp and the caution colour are what they are).

## Hard constraints — verified empirically, do not "clean up"

Each of these cost real time to find, and each fails *silently* or with a misleading
error. The authoritative comment lives next to the code; this is the index.

1. **Graph scope string is exact.** `auth/graph_auth.py: SCOPES` must stay
   `"Files.ReadWrite.All Sites.ReadWrite.All offline_access"`. The registration
   pre-authorizes only this set; requesting anything else — including scopes the issued
   token *demonstrably carries* — fails at the user's sign-in page with `AADSTS65002`,
   and there is no remedy available to us.

2. **RETIRED.** Was: Lemonade router `metadata` match is flat. Applied only to the
   `collection.router` policy this project generated, installed and validated —
   `models/assignments.reassign` dispatched every tag through `user.cos-router` with a
   task tag as metadata, and Lemonade matched it against installed rules. That mechanism
   is gone: every call now names its model directly (`models/router.py`), sends no
   metadata, and there is no installed policy for a match shape to apply to. Number kept
   rather than reused, since other constraints below cite it by number.

3. **RETIRED.** Was: metadata values must be strings. Same mechanism as #2 — there is no
   longer any metadata to type-check, because there is no longer a router to match it.

4. **Anthropic-wire cloud providers cannot be called from here.** Every tag dispatches
   directly to `POST /chat/completions` (`models/router.py`); an `anthropic` provider is
   served from `/v1/messages` only, and nothing in this application calls that endpoint.
   AMD's gateway serves Claude *only* over Anthropic wire and returns 500 for Claude on
   its OpenAI surface — so Claude cannot be used this way at all. We use `gpt-6-sol` on
   `/OpenAI` instead. `is_dispatchable()` in `models/catalogue.py` keys off `WireFormat`,
   so switching back to Claude makes those tags refuse assignment (`AssignmentRejected`)
   automatically rather than accepting them and failing on the first real call.

5. **Gateway base-URL suffix differs per wire format.** `/Anthropic/v1` (Lemonade
   appends `/messages`) vs `/OpenAI` (appends `/chat/completions`). Wrong suffix yields
   an APIM 404 that reads like an auth failure.

6. **Windows Credential Manager caps a blob at 2560 bytes.** keyring writes UTF-16, so
   ~1200 chars. A real Graph token is 5136 chars and `CredWrite` fails with
   `error 1783: The stub received bad data`. `auth/secrets.py` routes anything large to
   a DPAPI-encrypted file; both backends are read and `set()` clears the other.

7. **Qwen3 spends the completion budget on thinking.** Too small a `max_tokens` returns
   empty `content` with `finish_reason: "stop"` — indistinguishable from success.
   32 tokens → `""`, 512 → `"pong"`. Local budgets are sized to survive `/no_think`
   being omitted.

8. **Newer gateway deployments reject `max_tokens`** with HTTP 426 and require
   `max_completion_tokens`. Carried per-model as `ModelSpec.budget_param`.

9. **`safe_fetch` must catch `BaseException`.** The skill clients we port from call
   `sys.exit(1)` on HTTP errors, which raises `SystemExit` — not an `Exception`
   subclass. Catching only `Exception` lets one throttled source kill the whole 7am run.
   `KeyboardInterrupt` is deliberately re-raised.

10. **Never wrap `executescript` in a transaction.** It issues an implicit COMMIT first,
    silently discarding it. `storage/migrate.py` splits statements instead;
    `test_migration_is_atomic` covers it.

11. **Graph pairs a naive time with a *Windows* zone name.** `"2026-09-24T14:00:00"`
    + `"Pacific Standard Time"`, which `ZoneInfo` cannot parse -- so the obvious
    "use the mailbox timezone" yields a naive datetime wrong by the offset.
    `outlook_calendar` sends `Prefer: outlook.timezone="UTC"` and `_event_time`
    *refuses* anything else rather than guessing.

12. **Algolia is typo-tolerant by default**, so a Hacker News topic of `"AMD"`
    matches "ad" and "and": 0 of the first 6 hits were on-topic. `typoTolerance
    =false` plus `restrictSearchableAttributes=title` gives 6/6. Pinned by a test.

13. **Anonymous GitHub is per-IP, and the corporate NAT shares it.** The 60/hour
    quota was already exhausted on first use. A PAT is effectively mandatory here.
    A spent quota is a 403 *with* `X-RateLimit-Remaining: 0` -- indistinguishable
    from a real permission failure without that header, and the remedies are
    opposite.

14. **The Jira MCP server does not speak ISO 8601.** It returns
    `"2026-09-15 05:00:25 UTC"`, which `fromisoformat` rejects, so every Jira
    timestamp silently becomes None without `connectors.jira.parse_stamp`.

15. **Teams rides an unsupported API** (`api.spaces.skype.com` via a FOCI swap).
    It will break without notice; that is why every failure becomes
    `AuthState.UNAVAILABLE` rather than an exception. Teams names people only by
    AAD object id, never by address, which is what `FetchContext.chain_ids` is for.

16. **RETIRED.** Was: a config change does not reach the router until it is installed.
    Direct dispatch means config *is* the dispatch target — every call reads
    `ModelSettings.assignments` and names that model, so there is no separate installed
    policy for it to disagree with. `models/assignments.reassign` no longer has an
    install step; see #27 for what replaced it.

17. **A deployment's appetite for function tools is one of three things, and only the
    running server knows which.** Measured live on 2026-10-06, one tool-bearing
    `/chat/completions` per cell:
    - **class 1** — accepts tools bare, needs nothing (`gpt-5.4`, `gpt-5.5`,
      `gpt-5-nano`, `gpt-5-mini`).
    - **class 2** — 400s unless `reasoning_effort` is `"none"`; `"minimal"` is refused
      too (`gpt-6-sol`, `gpt-6-luna`).
    - **class 3** — **cannot serve a tool-bearing chat turn at any value**
      (`gpt-6-astra`, `gpt-6.1-sol`). The gateway says so in two contradictory
      messages: omitting the param returns *"Function tools with reasoning_effort are
      not supported for this model in /v1/chat/completions. To use function tools, use
      /v1/responses or set reasoning_effort to 'none'."*, and setting it to `none`
      returns *"Unsupported value: 'reasoning_effort' does not support 'none' with this
      model. Supported values are: 'low', 'medium', 'high', and 'xhigh'."* Every
      `amdoai.Claude-*` row is class 3 by a different route, answering **500** —
      *"Generator of Request Content is not supported for specific deployment. Version:
      2023-06-01."* — so the refusal cannot key on 400.

    **Class membership is time-varying, and that is the durable fact here — not the
    lists above.** It was observed to change *within a single session*: `o4-mini` and
    `gpt-4.1` were measured at 426 bare one morning and at **200** bare roughly forty
    minutes later, confirmed by two independent re-runs. Treat every model name above
    as an example of its class, never as a fact to code against. A static table built
    from these very measurements would already be refusing a model that works, which is
    the whole reason the mechanism below is a probe.

    Nothing in the catalogue distinguishes the classes — a class-3 model carries a
    `chat` label, is OpenAI-wire and passes every filter — so the **discovery mechanism
    is a probe at assignment time**: `models/assignments.probe_tool_support` sends one
    synthetic tool-bearing request per row of `TOOL_REMEDIATIONS`, cheapest first, keys
    on **status code only** (the wording above is not a contract), and raises
    `AssignmentRejected` when nothing works rather than storing a model that cannot
    serve chat. `ModelSpec.tool_params` remains where the answer is *stored*; it is no
    longer where the answer comes from, and `config.py`'s `Tag.CHAT` value is a
    boot-time seed for the fresh install the probe never runs on. The probe is gated to
    `TOOL_BEARING_TAGS` (today `chat` alone) and to cloud placement — generalising it
    would write `reasoning_effort: "none"` onto `rank`/`summarize`, whose reasoning it
    would silently disable, and probing a local model evicts whatever chat model is
    loaded (#23) in a way `reassign`'s rollback cannot undo.

    "Applied only to tool-bearing calls" is now structurally true rather than true by
    luck: `router.py` used to splat `tool_params` into `complete()`'s body
    unconditionally, and that was harmless only because every non-`chat` tag happened
    to carry an empty dict. That splat is gone — `models/chat_model.py` is the one
    place these fields are sent.

18. **RETIRED.** Was: LangChain drops `x_lemonade_route` from the response body. There is
    no longer a route to trace — a chat call names its model directly and a mismatch is
    an HTTP error, not a silent fall-through — so nothing needs the header anymore.
    `response_metadata["model_name"]` is still read (`models/chat_model.py: route_of`)
    for the honest answer to "what actually served this", independent of any header.

19. **A `sqlite3.Connection` is not safe for *concurrent* use, and LangGraph runs a
    turn's tool calls in parallel.** It surfaces as `InterfaceError: bad parameter or
    other API misuse` — a message that points at the parameters, which are fine.
    `storage.db.guard(conn)` returns the lock for a connection; the agent's read tools
    and the calendar gate share one connection, so two separate locks would protect
    nothing.

20. **Python picks cp1252 on a Windows console.** A model writing ordinary prose emits
    curly quotes and em dashes constantly, so a briefing arrives full of `?` or raises
    `UnicodeEncodeError` mid-sentence. `cli._force_utf8()` reconfigures stdout/stderr at
    import, before `Console()` exists.

21. **`lemond` holds a named Windows mutex.** A user-installed Lemonade blocks our spawn
    regardless of port, so `LemonadeSupervisor` probes and **attaches**, and never stops
    an instance it did not start.

22. **llama-server's physical batch limit is per *input*, not per request.** 512 tokens
    by default, so one long mail fails a request of one exactly as it fails a request of
    thirty-two — batching smaller does not help, and that is the obvious first thing to
    try. It surfaces as HTTP 500 from Lemonade with llama-server's real message nested
    two levels deep in `details.response.error`, so the top-level status says only
    "server error". The first live index build lost all 663 items to it. Character
    density is not a reliable proxy either: the same 2000 characters measured 938 tokens
    in one real mail and 533 in another. `search/indexer.py` budgets against the dense
    end and halves-and-retries a batch that still overflows.

23. **Embeddings are served only by the `llamacpp` and `flm` recipes.** ONNX/OGA models
    do not support `/api/v1/embeddings` at all. Separately, `flm`, `ryzenai-llm` and
    `whispercpp` are mutually exclusive on the NPU and loading from one evicts the
    others — so moving a chat tag to `ryzenai-llm` for NPU speed would silently evict an
    FLM embedding model and stop indexing, with nothing raising. `max_loaded_models`
    defaults to 1 but is per *type* slot, and Embedding is its own type, so an embedder
    does not evict the chat model. Verified live by `scripts/probe_embeddings.py`.

24. **FTS5 `MATCH` takes a query language, not a string.** Unquoted user text is parsed:
    `-` negates, `*` truncates, `:` filters a column, and a stray `"` raises
    `fts5: syntax error`. A mail subject like `Re: Q3 -- status?` is a parse error rather
    than a search. `search.keyword.match_expression` quotes every token — and joins them
    with **OR**, not FTS5's default implicit AND, because AND additionally requires the
    query's function words to appear: it scored 0.38 coverage on the seed set and missed
    "when is the team lunch" outright. BM25's IDF already discounts common terms, so no
    stopword list is needed.

25. **Lemonade's model catalogue is a mixed bag, and two kinds of row in it
    cannot serve a tag.** `owned_by` is `"lemonade"` for every row and says
    nothing; `recipe` and `cloud_provider` are what distinguish them. The
    catalogue is **not** local-only — an earlier probe saw only local models
    and concluded it could not hold cloud ones, but with provider keys set it
    holds 56 of them (`recipe: "cloud"`, `cloud_provider: "amdoai"`), so
    reporting every row as local puts a Desktop icon beside
    `amdoai.Claude-Opus-5`. Of 63 rows here, two are embedding models with no
    `chat` label (a tag pointed at one dispatches to something with no chat
    surface). A `user.cos-router` row can also still be present on a machine
    upgraded from before this project stopped creating one — nothing creates
    it anymore, but nothing removes an old one either, and it carries `chat`
    like any other row. `catalogue.available_models` filters both cases, plus
    anything belonging to an Anthropic-wire provider (#4). Pinned by
    `scripts/probe_available_models.py`.

26. **A cloud provider's wire format is only knowable from the running
    server.** `GET /api/v1/system-info` under `cloud.providers` is the only
    place that reports it — there is no `/api/v1/providers` — and the
    registrations disagree: `amdoai` and `instinct-coder` are OpenAI-wire and
    callable from here, `amdgw` is the same gateway's `/Anthropic/v1` surface
    and is not. So a bare model name never identifies an assignable model:
    `gpt-6-sol` could be served by either kind of registration, and choosing
    the wrong one dispatches straight into a wire-format error on the first
    real call. Everything that names a model uses the *registry* name
    (`amdoai.gpt-6-sol`) — `catalogue.target_for`, `AvailableModel.model`, and
    the body of `PUT /models/{tag}` are all the same string on purpose.

27. **A model change is not real until two things are true.** (Used to be
    four; direct dispatch removed the two that were about an installed
    policy — see #16.) `models/assignments.py` owns both, and each fails
    silently if skipped: the change must be applied **in place** to the
    `Settings` object `get_settings()` already cached, because `Scheduler` and
    every live `ModelRouter` captured that object and
    `get_settings.cache_clear()` would strand them on the old one forever; and
    it must be written to the `settings` table, or the next start reverts it.
    `cos`'s root callback and `api.create_app` both hydrate from that table at
    startup. The model must also pass #25 and #4 before either of the above
    runs, refused by `AssignmentRejected` rather than discovered on the first
    real call.

28. **Lemonade's usage log records the model, never the calling tag.** One JSON
    line per request in `~/.config/lemonade/usage/usage-YYYY-MM-DD.jsonl`, with
    `model`, `backend`, `status`, `input_tokens`, `output_tokens` and
    `cached_tokens` — and no tag, no run id, and `session_id` null on all 98
    rows of a real day. Four of the six tags share two models here, so
    attributing spend by model is wrong in a way that produces confident
    per-tag numbers: `chat`'s 260,046 tokens would land on `rank`. It also
    counts every *other* client of the same sidecar. `token_usage` (migration
    008), written from the router's own callback, is the record;
    `models/usage_log.py` reads the log only as a cross-check — and is the one
    place that sees calls which failed before returning a body, since
    `ModelRouter._post` raises and no `Completion` ever exists.

29. **A local chat model loads with 4096 tokens of context, which is not a model
    limit.** llama.cpp's shipped default, and a real multi-round tool-calling
    conversation blows past it fast — a 5,616-token prompt is nothing unusual
    once a couple of tool results are in the transcript, and that exact failure
    reached a user. Unlike the embedding model's 2048-token ceiling (#22, a true
    limit `-c`/`--ctx-size` cannot move), a local chat model reports a much
    larger `max_context_window` (262144 measured on
    `Qwen3.6-35B-A3B-MTP-GGUF`) — `--ctx-size` genuinely works here, confirmed
    live: `lemonade status` reported the new size, and a request that 400'd
    ("exceeds the available context size") at 4096 succeeded afterward. `cos
    lemonade context-setup` raises it (`config.chat_context_size`, default
    32768) and persists via `--save-options`; `readiness._chat_context` checks
    it by reading `GET /api/v1/models`' live `context_length` back, not by
    assuming the setting stuck. A no-op whenever `chat` is on a cloud model,
    which is the shipped default.

30. **A cloud-recipe model cannot serve embeddings at all**, however it is labelled.
    `amdonprem.EmbeddingGemma-300m` and `amdonprem.Qwen3-Embedding-4B` both appear in
    the catalogue as embedding models and both answer `/api/v1/embeddings` with
    **400 `"Embeddings not supported by none"`** -- the "none" is the backend that a
    cloud recipe resolves to. This extends #23: it is not only ONNX/OGA that cannot,
    it is everything that is not `llamacpp` or `flm`. So "switch the embedding model"
    is never a config change to a cloud row.

31. **EmbeddingGemma 2 needs llama.cpp b11452 or newer, and the *backend* -- not the
    release -- decides whether you have it.** Below that the GGUF fails to load with
    `unknown model architecture: 'gemma-embedding2'`. Read
    `resources/backend_versions.json` inside the package; it is the file that drives
    the download, and it can be read without installing anything. Measured:

        v2026.39.1 (embedded)   rocm b10825                       -- too old
        v2026.42.1 (stable)     rocm-stable b11395                -- too old
        v2026.43.3 (stable)     rocm-stable b11580                -- works

    In every Lemonade release so far the other backends lag: `vulkan`, `cpu` and
    `metal` are b11393 and `cuda` is b11395, all below the floor. **That is a
    Lemonade pin, not a llama.cpp limitation** -- a distinction worth keeping,
    because the first reading of it was "this model is AMD-ROCm-only", and that
    is wrong. ggml-org publishes prebuilt Windows binaries for both backends at
    the same commit; measured at b11972 (`.dev-docs/compare_backends.py`):

        backend   text batch   one image   agreement with the other
        vulkan         0.25s       1.97s   cosine >= 0.99987
        rocm           0.75s       8.62s

    Vulkan loads it, agrees with ROCm to six decimal places on text *and*
    images, and is roughly 3x faster on text and 4x on images on this APU.
    Warm numbers -- Vulkan's first text batch is ~3.3s while its shader
    pipelines build, which is what made an earlier reading say ROCm was 4x
    faster on text. So the real constraint is only that Lemonade has not
    bumped its vulkan pin. A second Lemonade on another port with its own cache and config
    dirs (`lemond <cache> <config> --port N`) coexists with the embedded one; the
    named-mutex problem in #21 is about spawning, not about two installs.

    `lemond` logs `Building models cache...` and then binds about **two minutes**
    later. That is not a hang, and it has been mistaken for one twice.

32. **`llama-server` randomises its media marker, and the failure looks like success.**
    The marker is `"<__media_" + random_string() + "__>"` per process unless
    `LLAMA_MEDIA_MARKER` is set, so that untrusted text cannot forge an image slot.
    Sending the documented default `<__media__>` without pinning it fails with
    *"number of media markers in text (0) does not match number of bitmaps (1)"* -- and
    an earlier spelling that put the marker in `input` with a separate `image_data`
    field returned **HTTP 200 with a valid 768-dim vector every time**, because it had
    embedded the marker *string*. Two different images gave byte-identical vectors.
    Any image-embedding path must assert that two different images produce two
    different vectors; nothing else distinguishes working from silently broken.
    **Through Lemonade, the variable has to be set on `lemond` itself**: it spawns
    `llama-server` as a child, which inherits the environment, and there is no
    per-model option for it. Unpinned, the request comes back
    `500 "Failed to tokenize prompt"` nested in Lemonade's `details.response.error`.

34. **A vision model is registered with a top-level `mmproj` key and a `user.` name.**
    `POST /api/v1/pull` with `{"model_name": "user.X", "checkpoint": "repo:file.gguf",
    "mmproj": "mmproj-Q8_0.gguf", "recipe": "llamacpp"}` -- the same shape Lemonade's own
    catalogue uses for its 41 vision models (`resources/server_models.json`). The
    `user.` prefix is enforced: without it the call 400s. A registration that omits
    `mmproj` loads the text tower only and reports `components: []`, with no error
    anywhere -- the model simply cannot see, and image requests fail at tokenisation.
    Adding the projector does **not** change text embeddings: measured cosine 1.000000
    between the text-only and vision registrations of the same checkpoint, which is why
    one model name can serve both and must (see #35).

35. **`ItemVectorsRepo.put_many` deletes every row for an item before inserting, so a
    pass that embeds text without supplying pictures deletes the pictures.** The
    `pictures` argument to `index_vectors` is optional, which makes omitting it read
    like "index text only this time" when it means "undo image indexing". Every caller
    that can re-index an item -- the CLI, the sync scheduler -- must pass it. Observed
    live: image vectors falling 1,354 -> 1,224 while a foreground build was still
    adding them, because the background sync job was stripping them.

33. **The Graph token carries far more than `SCOPES` asks for, and that is the supported
    way to reach OneNote.** Decoding `scp` shows `Notes.ReadWrite.All`,
    `ChannelMessage.Read.All`, `Tasks.ReadWrite` and more, all inherited from the
    registration (#1 explains why they cannot be *requested*). So the OneNote API works
    today with no change to `SCOPES` -- and `SCOPES` must still not be touched.
    Note the permission is **ReadWrite**: only ever read.
    `/me/onenote/notebooks` returns **personal notebooks only** and silently omits
    shared ones; `getRecentNotebooks(includePersonalNotebooks=true)` is the only call
    that lists them, and it gives no id -- just `links.oneNoteWebUrl`, from which the
    SharePoint host and site path must be parsed and resolved via
    `/sites/{host}:/sites/{path}`. Measured: 1 notebook from `/me`, 7 this way.

36. **A Lemonade cloud key lives in process memory and is lost on every restart.**
    `POST /v1/cloud/auth` never writes it to disk. Supplied that way, the running
    server discovers its cloud models and the next restart discovers none -- so
    `Tag.CHAT` (`amdoai.gpt-6-sol`) answers `404 model_not_found` while the server is
    healthy, every local model works and nothing else changes. Set
    `LEMONADE_<PROVIDER>_API_KEY` in `lemond`'s environment instead; it persists
    across restarts and takes precedence over any runtime key.
    `GET /api/v1/system-info` reports `env_var`, `env_var_set` and
    `models_discovered` per provider, which answers "why is chat the only thing
    broken?" in one call. Two sessions were spent blaming a release's changelog for
    this.

## Invariants the design depends on

- **The LLM supplies content, never key material.** Task identity is
  `(cluster of source items) × (intent from a closed vocabulary)`. Free text must never
  reach a `task_key`, or "no duplicates" stops being structural.
- **User-owned task columns are never named in a resync statement** — `status`,
  `completed_at`, `suppressed`, `*_locked`. That is why the briefing
  cannot clear a checkbox: no SQL in that path mentions the column.
- **Signals are computed in connectors, never asked of a model.** `i_authored`,
  `awaiting_me`, `from_chain` are string compares over source data.
- **Signals are refreshed on every sighting; content is not.** They are derived
  from *our* logic, so they must not live behind `content_hash` — a fix to
  `awaiting_me` would otherwise never reach a stored item. They are equally kept
  out of the hash, or every signal tweak would archive a revision nobody made.
- **The local API is the gate's other door.** `POST /approvals/{id}/approve` *is* the
  human confirmation the calendar gate is built around, so `api/security.py` is
  load-bearing for M6 as much as M7: a bearer token (not a cookie — that is what
  defeats CSRF), a `Host` allowlist (binding 127.0.0.1 does not stop DNS rebinding),
  and **no CORS wider than that `Host` allowlist already permits**. There *is* a
  `CORSMiddleware` (`api/app.py`), and it is load-bearing rather than a concession:
  `tauri dev` points the webview at the Vite dev server, so the frontend's origin
  differs from the API's own port even for our own app, and the browser will not
  deliver a request carrying an `Authorization` header cross-origin until a preflight
  grants it — no server-side `Origin` check runs before that preflight succeeds.
  `api/security.py`'s own docstring records this and retracts the older
  "no CORS middleware" claim. Its `allow_origins` is built from `allowed_origins()`,
  the same list `LocalOnlyMiddleware` enforces, and `allow_credentials` is `False`,
  so it cannot be more permissive than the checks it makes reachable. **Widening
  `allow_origins` to "make the UI work" is what returns exactly what the Origin check
  takes away** — the method list is not the boundary.
- **Calendar writes go through `calendar/gate.py` only.** The agent sees `propose_*`
  tools; the functions that call Graph are private. This is a security boundary —
  untrusted mail and Jira text shares a context with those tools — not a UX nicety.
- **`parse_iso` stamps UTC on a naive string; a calendar *write* must not.** Reading
  Graph, a missing offset genuinely means UTC — the connector pinned it. In a *proposal*
  it means the model never said which zone it meant, and defaulting turns a 10am meeting
  into a 3am one with a preview that agrees with itself. `calendar/args.py` uses
  `fromisoformat` and refuses a naive time.
- **`cluster_key` is never rewritten in place.** Doing so re-keys every task on that
  cluster. Merges go through `cluster_alias`.
- **`occurs_at`/`ends_at` are when a thing *happens*; `created_at`/`updated_at` are
  when the *record* changed.** Conflating them made a two-week OOO block report its
  October end date as the time it was last modified.
- **Chain distance 0 means "me", and 0 is falsy.** Never write
  `ctx.distance(a) or ctx.distance(b)` -- it silently discards self-authored items.
- **An assignment list is not a choice list.** `GET /models` holds one row per
  tag, so the distinct model names in it are exactly the ones config already
  picked. A picker built from that field can only ever offer what is already
  in use — six tags on two models rendered a two-item dropdown while Lemonade
  held eight. `available` is the field that answers "what could this be", and
  the two must not be conflated again.
- **A picker that cannot confirm a choice is a picker that lies.** Every read in
  `api/routes/models` degrades when Lemonade is unreachable, because a missing
  column is honest. `PUT /models/{tag}` refuses with a 503 instead, and rolls the
  assignment back if the catalogue check or the persist fails: a change stored but
  never confirmed against the catalogue looks exactly like success and might not be
  one.
- **A gateway key is addressed by key *name*, never by provider.** `amdoai` and
  `amdonprem` are two surfaces of one AMD gateway behind one subscription key, so
  `models/provider.KEY_NAME` maps both onto `amd-gateway` and the vault holds one entry
  (`cloud.amd-gateway.key`). Storing it per provider was the live defect: pasting the key
  once filled `cloud.amdoai.key`, left on-prem registered with **zero models discovered**,
  and every on-prem assignment was refused with a 422 blaming the model. `resolve_key` is
  the only function that answers "which key does this provider use" — env var, then that
  provider's key name, then none — and **nothing may copy a key into a second entry**: it is
  read at use time, so a re-paste reaches every provider at once. A provider on a genuinely
  separate credential is one `KEY_NAME` entry and nothing else; onboarding draws one paste
  box per distinct name, so a second box appears by itself.
- **The embedding model is not a `Tag`.** Every tag dispatches to `/chat/completions`
  (#4); an embedding call is a different endpoint (`/api/v1/embeddings`) with a
  different request shape, and there is no completion for it to dispatch. It lives in
  `ModelSettings.embedding_model` instead, addressed directly by name like every other
  call.
- **Retrieval has exactly one implementation.** The agent's `search_items` and
  `cos eval retrieval` both go through `search.build`, so a change measured by the eval
  is the change the agent gets. Inlining a query anywhere else re-creates the problem
  the eval exists to solve: before this, retrieval lived inside a LangChain tool closure
  and could not be scored without standing up an agent and a model.
- **Context is the cost, and the chat path is not the router.** Measured here: one
  chat turn spent 260,046 cloud input tokens across seven tool-calling rounds —
  1,587 growing to 53,211 as the transcript compounds — for 616 output tokens.
  About 420 in per 1 out, so anything that reports a single "tokens" total, or
  leads with output, describes 0.2% of the spend. That turn also goes through
  `build_chat_model`/LangChain rather than `ModelRouter`, so it never reaches
  `on_complete`: `Conversation._record_usage` exists because wiring token
  accounting only to the router omits precisely the expensive case.
- **A vector backend with nothing embedded returns no hits, not keyword hits.** Falling
  back would report BM25's answers as the vector backend's, which in an eval is a
  measurement of the wrong thing, and in the app is "semantic search is on" silently
  meaning it is not.

## Documentation

- Write maintained guides in `docs/` as Markdown. Use lowercase words separated by underscores.
  Keep `README.md` uppercase and preserve established initialisms, as in `LLM_gateway_setup.md`.
- Keep screenshots in `docs/images/` and put architecture diagrams in the relevant Markdown guide.
  Keep installer inserts and other distribution assets with the packaging scripts.
- Extend an existing guide when it serves the same reader. Keep temporary specs, verification
  evidence and release-note drafts in the ignored directories.

## Conventions

- Python 3.12+, `src/` layout, strict mypy, ruff with `DTZ` on (naive datetimes banned —
  they caused the "bare 14:00 reported as UTC" bug in the prototype).
- Every datetime is timezone-aware; SQLite stores UTC ISO-8601 with a trailing `Z`.
- Connectors implement the `Connector` protocol and register with `@register(SOURCE)`.
  `fetch()` must not raise.
- New schema goes in a numbered migration; forward-only, no down-migrations.
- Secrets only via `auth.secrets.SecretStore`. Never print one, not even a prefix —
  fingerprint it (`sha256[:12]`) and report length.
- Tracing: `chief_of_staff.diagnostics`, enabled by `COS_VERBOSE` (0-3) or the
  `diagnostics.enabled` marker. `record` for lifecycle, `detail` per request (2+),
  `failure` for errors. Metadata only, never content. See `docs/diagnostics.md`.

## Verify

```bash
./.venv/Scripts/python.exe -m pytest      # live-server tests skip if Lemonade is down
./.venv/Scripts/ruff.exe check .
cos doctor && cos auth status
cos fetch outlook_mail --limit 10
cos lemonade policy                       # task->model table, confirmed against the catalogue

cos index status                          # embedding coverage
cos eval retrieval --backend all --k 3    # self-contained; no Lemonade needed for
                                          # like/fts5, which is the baseline comparison
```
