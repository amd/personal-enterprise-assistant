# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Application configuration.

Split deliberately in two:

* **Settings** (here) -- machine/deployment facts: paths, ports, timezone,
  budgets and task-tag assignments. Loaded from the environment and an optional .env file.
* **User config** (``storage.settings_repo`` / ``scopes`` table) -- onboarding
  choices: which repos, projects, chats and topics are in scope, and the system
  prompts that guide prioritization. Those live in SQLite because the UI edits
  them at runtime.

Secrets are in neither. They live in Windows Credential Manager, reached through
``auth.secrets``.
"""

from __future__ import annotations

import hashlib
import os
from enum import StrEnum
from functools import lru_cache
from pathlib import Path
from typing import ClassVar
from urllib.parse import urlsplit

from pydantic import BaseModel, Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Tag(StrEnum):
    """Task tags -- the closed vocabulary sent to Lemonade's router as metadata.

    A caller-side fact about *what stage is running*, never inferred from prompt
    content. Values are strings because Lemonade silently drops non-string
    metadata values and treats them as absent, which would fall through to the
    policy's default_model and route a cloud task onto a local one with no error.
    """

    CLASSIFY = "classify"
    EXTRACT = "extract"
    RANK = "rank"
    SUMMARIZE = "summarize"
    CODE_REVIEW = "code_review"
    CHAT = "chat"
    # Cleaning up a raw dictation transcript. An ordinary routable chat call,
    # so it belongs in this vocabulary -- unlike the ASR model itself, which
    # cannot be routed at all (see VoiceSettings.asr_model).
    DICTATE = "dictate"
    # Assigning a task to one of the user's projects. Separate from CLASSIFY:
    # classify is the cheap local actionability gate, this is a judgement over
    # the user's own project instructions and wants a stronger model.
    ASSOCIATE = "associate"


class Provider(StrEnum):
    LEMONADE = "lemonade"  # local, via the embedded sidecar
    CLOUD = "cloud"  # AMD's gateway, direct


class WireFormat(StrEnum):
    """How a cloud provider speaks -- and therefore whether it is routable.

    Lemonade's router only dispatches from ``chat/completions``. A provider
    registered as ``anthropic`` is served from ``/v1/messages`` only, so the
    router can *select* it and then fails with ``unsupported_operation``.
    Verified against live v2026.39.1; see models/policy.py.
    """

    OPENAI = "openai"  # routable
    ANTHROPIC = "anthropic"  # NOT routable -- must be called directly


class ModelSpec(BaseModel):
    provider: Provider
    model: str
    max_tokens: int = 4096
    # Newer gateway deployments reject `max_tokens` with HTTP 426 and require
    # `max_completion_tokens`. Verified: gpt-4o-mini, gpt-5.2, gpt-6-sol all
    # 426 on the old name; Phi-4 and DeepSeek-V4-Flash accept either.
    budget_param: str = "max_tokens"
    # Extra body fields this model needs *only when the request carries tools*.
    # gpt-6-sol's deployment rejects function tools alongside reasoning_effort
    # on /chat/completions -- "use /v1/responses or set reasoning_effort to
    # 'none'" -- and refuses 'minimal' too. Applied per-call rather than
    # globally, because setting it on every call would also disable reasoning
    # for rank and summarize, which have no tools and want it.
    tool_params: dict[str, str] = Field(default_factory=dict)

    # Which cloud provider registration serves this model. Empty means the
    # default, `ModelSettings.cloud_provider_name`. Lemonade namespaces cloud
    # models by the provider that discovered them, so this is what turns
    # "glm-5.2" into the registry name "instinct-coder.glm-5.2".
    provider_name: str = ""

    # Wire format of *this* model's provider, when it differs from the default.
    # Load-bearing rather than decorative: hard constraint #4 says Lemonade
    # only serves `chat/completions` for OpenAI-wire providers -- an
    # `anthropic` one answers only `/v1/messages`, which this application
    # never calls, so a tag assigned to one would dispatch straight into a 500.
    # Before per-tag providers existed the global setting was always right;
    # now a tag could point at `amdgw`, which is Anthropic-wire, and
    # `is_dispatchable` would wrongly say yes without this.
    wire_format: WireFormat | None = None

    # Which physical Lemonade answers this tag's calls, when it is not the one
    # this install resolves locally. A full base URL
    # (`http://192.0.2.29:13305`), or empty for the default: whatever
    # `LemonadeSupervisor.find_existing()` finds on this machine. Orthogonal to
    # `provider_name`/`wire_format` above -- those pick which registration on a
    # Lemonade serves the call, this picks which Lemonade gets asked at all.
    # `ModelRouter` reads it per call (`models/router.py: complete`), so every
    # existing construction site respects it with no change of its own. The
    # same shared `api_key` is sent to whichever host this names; fine for a
    # host with no auth of its own, not yet a per-host credential.
    host: str = ""


# Fingerprints of the gateway used by existing installations.
LEGACY_GATEWAY_HOST_SHA256 = "6ca1021b196f5e5500f91a5299181660505c05be566b1dc1c768cb1f0767ba9f"
LEGACY_GATEWAY_URL_SHA256 = "2fa7e15b6008b84d01e37fced1542c4cc940916ecf3a6cec74482535ef8d914a"


def validate_cloud_base_url(value: str) -> str:
    """Permit cloud registrations only on AMD's sanctioned HTTPS gateway.

    Check the raw authority rather than a suffix or a normalized hostname:
    userinfo, empty ports and encoded hosts must not become alternate spellings
    accepted by one URL parser and interpreted differently by Lemonade's.
    The error deliberately excludes the supplied URL, which may carry secrets.
    """
    error = "cloud_base_url must use the approved HTTPS gateway without credentials or parameters"
    if any(char.isspace() or ord(char) < 33 or 127 <= ord(char) <= 159 for char in value):
        raise ValueError(error)
    if any(char in value for char in ("\\", "?", "#")):
        raise ValueError(error)
    try:
        parsed = urlsplit(value)
    except ValueError:
        raise ValueError(error) from None
    # This legacy destination is pinned independently of administrator-editable
    # metadata. Old global credentials may never be used with a newly supplied host.
    authority = parsed.netloc.lower().removesuffix(":443")
    if parsed.scheme != "https" or hashlib.sha256(authority.encode()).hexdigest() != LEGACY_GATEWAY_HOST_SHA256:
        raise ValueError(error)
    return value


def legacy_gateway_endpoint() -> str:
    """Find the original pinned service only when provisioned by the distribution."""
    from .deployment import ProfileError, load_deployment

    try:
        profile = load_deployment()
    except ProfileError:
        # Surface this error at the onboarding API without disabling local storage.
        return ""
    for entry in profile.connections:
        if entry.type == "gateway" and entry.auth_method == "api-key" and entry.endpoint:
            try:
                validate_cloud_base_url(entry.endpoint)
                if hashlib.sha256(entry.endpoint.encode()).hexdigest() != LEGACY_GATEWAY_URL_SHA256:
                    continue
            except ValueError:
                continue
            return entry.endpoint
    return ""


class ModelSettings(BaseModel):
    # AMD's gateway exposes two surfaces. The OpenAI one serves GPT/DeepSeek/
    # Grok/Phi and is routable; the Anthropic one serves Claude and is not
    # (Claude 500s on the OpenAI surface, so it cannot simply be moved).
    cloud_provider_name: str = "amdoai"
    cloud_base_url: str = Field(default_factory=legacy_gateway_endpoint)
    cloud_wire_format: WireFormat = WireFormat.OPENAI
    # Not Authorization, and the key is sent bare with no "Bearer " prefix.
    cloud_auth_header: str = "Ocp-Apim-Subscription-Key"
    cloud_auth_prefix: str = ""

    @field_validator("cloud_base_url")
    @classmethod
    def _cloud_base_url(cls, value: str) -> str:
        return validate_cloud_base_url(value) if value else ""

    # Per-tag assignment. Used directly in EXPLICIT mode, and used to generate
    # resources/router/cos-router.json in POLICY mode -- one source of truth.
    assignments: dict[Tag, ModelSpec] = Field(
        default_factory=lambda: {
            # Qwen3 is a reasoning model: thinking tokens come out of the same
            # budget, so a tight max_tokens yields an EMPTY content field with
            # finish_reason=stop -- success-shaped, but useless. Verified: 32
            # tokens returns "", 512 returns "pong". Prompts for these stages
            # append "/no_think", which removes the thinking pass entirely; the
            # budgets below are sized to survive it being forgotten.
            # Measured, not assumed. On six real inbox items -- three
            # marketing, three genuine requests -- Qwen3-1.7B answered ACTION
            # to all six. Its 3/6 was the base rate, not judgement: a gate that
            # never says no is not a gate. Qwen3-8B scored 6/6 on the same set
            # and gpt-6-sol 5/6, its one error a false negative that would have
            # dropped real work. So the larger *local* model wins on accuracy
            # and on cost, and classify shares extract's model.
            Tag.CLASSIFY: ModelSpec(
                provider=Provider.LEMONADE, model="Qwen3-8B-GGUF", max_tokens=1024
            ),
            Tag.EXTRACT: ModelSpec(
                provider=Provider.LEMONADE, model="Qwen3-8B-GGUF", max_tokens=4096
            ),
            Tag.RANK: ModelSpec(
                provider=Provider.CLOUD, model="gpt-6-sol",
                budget_param="max_completion_tokens"
            ),
            # Served by the `amdonprem` registration rather than the default
            # gateway -- a second cloud provider on the same Lemonade, with
            # its own base URL. It is OpenAI-wire, so the router can still
            # dispatch it; `amdgw` on the same server is Anthropic-wire and
            # could not be used here.
            #
            # **Was `instinct-coder.glm-5.2`, and that appliance cannot be
            # reached from this machine.** It is published under a private
            # CA, and `lemond` verifies against a CA list
            # compiled into the binary: installing the root in the Windows
            # store fixes every other client here and does nothing for it,
            # and `SSL_CERT_FILE` is ignored because certifi's bundle is
            # passed explicitly. Measured 2026-10-13/14: the provider
            # registers and the key lands, `models_discovered` stays 0, a
            # direct dispatch answers 404, and `token_usage` shows no call
            # ever routed there. Lemonade PR 3716 is the fix
            # (docs/developer/models_and_providers.md)
            # -- restore the two lines below, and `ON_PREM_PROVIDER` plus
            # `ENDPOINT_MODEL` in `desktop/src/components/hero/`, once it
            # ships.
            #
            # `amdonprem` is the legacy on-prem service: AMD's own on-prem
            # surface, behind the ordinary gateway certificate and the same
            # subscription key as `amdoai`, so it needs no new trust and no
            # new credential. 13 models discovered, `GLM-5.3-Flash` among
            # them -- the closest sibling to the `glm-5.2` this replaces.
            #
            # **It took two measurements to land on, and both near-misses
            # look like the model being broken.** Correcting the record,
            # because an earlier revision of this comment said it answered
            # 500 unconditionally and that was wrong twice over:
            #
            # 1. Sent with NO system message it answers
            #    `500 type must be string, but is null` -- a null-handling
            #    bug in that deployment, not a rule about this model. Every
            #    tag routed here sends one; `rank` only does because
            #    `briefing/collect.py` now passes `rank.SYSTEM` where it
            #    passed `""`. Check that before adding a tag to an on-prem
            #    routing table.
            # 2. It is a REASONING model, so a small budget is spent entirely
            #    on thinking: measured 2026-10-14 at `max_completion_tokens`
            #    64 it returns `finish_reason: "length"`, empty content and
            #    `reasoning_tokens: 64`. At 1024 and 4096 it returns real
            #    JSON. That is hard constraint #7 in a second deployment, and
            #    it is why the budget below is not negotiable downward.
            #
            # `Gemma-4-31B` is the fallback if this one ever stops serving:
            # same provider, verified against a real completion, and not a
            # reasoning model, so it answers at any budget.
            #
            # Not `chat`: this is the summarizing tag, and chat is the only
            # tag that sends tools -- it carries the calendar proposal path,
            # so a model that cannot call them breaks it.
            Tag.SUMMARIZE: ModelSpec(
                provider=Provider.CLOUD, model="GLM-5.3-Flash",
                provider_name="amdonprem",
                budget_param="max_completion_tokens"
            ),
            Tag.CODE_REVIEW: ModelSpec(
                provider=Provider.CLOUD, model="gpt-6-sol",
                budget_param="max_completion_tokens"
            ),
            # chat is cloud on purpose: it is the surface with the calendar write
            # path, and a small local model driving a tool loop is unreliable there.
            # It is also the only tag that sends tools, hence tool_params.
            #
            # `tool_params` here is a **boot-time seed, not the source of the
            # knowledge** -- `assignments.probe_tool_support` supersedes it the
            # moment chat is reassigned, by asking the deployment. It stays
            # because a fresh install is a first-class case rather than an edge:
            # `hydrate` reads stored overrides only, so an install that has never
            # opened the picker is served entirely by this line, and nothing
            # probes at startup. Removing it would make the out-of-box state the
            # broken one.
            Tag.CHAT: ModelSpec(
                provider=Provider.CLOUD, model="gpt-6-sol",
                budget_param="max_completion_tokens",
                tool_params={"reasoning_effort": "none"},
            ),
            # Dictation stays local: raw speech needs only a short cleanup,
            # not a cloud reasoning pass. The live catalogue confirms this
            # instruction-only Qwen3 variant at 2.33 GB, versus Gemma 4 E4B's
            # 5.56 GB. Smaller downloaded Qwen3-0.6B advertises reasoning;
            # this default avoids depending on a template switch to disable it.
            # This is catalogue evidence, not a cold/warm latency benchmark.
            #
            # Keep the existing 1024-token budget and truncation guard. The
            # historical Qwen3-8B test used 282 tokens for a 1421-character
            # utterance, while 256 truncated it; that measurement is NOT a
            # benchmark of this newer default. Legacy Qwen3 assignments use
            # the explicit no-thinking template control in models/dictation.py.
            Tag.DICTATE: ModelSpec(
                provider=Provider.LEMONADE,
                model="Qwen3-4B-Instruct-2507-GGUF",
                max_tokens=1024,
            ),
            # Not tool-bearing, so deliberately absent from TOOL_BEARING_TAGS.
            # `briefing/associate.py` always sends a system message, because the
            # Private profile routes this tag on-prem (see Tag.SUMMARIZE above).
            Tag.ASSOCIATE: ModelSpec(
                provider=Provider.CLOUD, model="gpt-6-sol",
                budget_param="max_completion_tokens"
            ),
        }
    )

    # Retrieval embeddings. Deliberately NOT a Tag in `assignments` above:
    # every tag there is called through `/chat/completions`, and embeddings
    # are a different endpoint (`/api/v1/embeddings`) with a different request
    # shape -- there is no completion to dispatch, so it is addressed directly
    # by name instead.
    #
    # `/api/v1/embeddings` is served only by the `llamacpp` and `flm` recipes;
    # ONNX/OGA models do not support it at all. The default below is llamacpp
    # (GPU) because that is the recipe already proven on this machine --
    # Qwen3-8B-GGUF. An FLM model runs on the NPU instead and does not contend
    # with it, since Embedding is its own `max_loaded_models` type slot.
    #
    # Both values come from `scripts/probe_embeddings.py` against a live
    # Lemonade. Change them together: a dimension that disagrees with the
    # stored vectors is rejected by ModelRouter.embed rather than reshaped.
    embedding_model: str = "nomic-embed-text-v1-GGUF"
    embedding_dim: int = 768
    # Same override as `ModelSpec.host` above, for `embed()` -- which has no
    # `Tag` of its own to carry it on.
    embedding_host: str = ""

    # Which retrieval backend the agent's `search_items` builds. A setting
    # rather than a constant *temporarily*, so `anchored` can be run against a
    # real corpus without being imposed on one.
    #
    # `anchored` wins on every metric of the document seed set -- coverage
    # 0.753 against hybrid's 0.721, MRR 0.806 against 0.694, and results for
    # an unanswerable question down from ten to one and a half. But that set
    # is documents-heavy by construction, and this corpus is mostly mail and
    # Teams, where the median message is 69 characters and a two-word anchor
    # may behave quite differently. Measure there before flipping this, and
    # delete the setting when it is flipped: two retrieval paths in the
    # shipped product is the thing `search/__init__` exists to prevent.
    search_backend: str = "hybrid"

    # Bounds a wide-scope morning. Nothing enforces it yet, and `GET /usage`
    # says so rather than implying a guard that is not there -- but it is now
    # *counted*, which it was not when this number was chosen.
    #
    # The measurement changes what the right limit is. A whole day of real
    # briefing work here cost a small fraction of this, while one chat turn --
    # seven tool-calling rounds, each re-sending the transcript -- spent
    # 260,046 cloud input tokens, 65% of the ceiling on its own. Chat writes no
    # `runs` row, so a per-*run* limit would not have seen it. Making this real
    # means first deciding what unit it bounds.
    max_cloud_input_tokens_per_run: int = 400_000


class LemonadeSettings(BaseModel):
    enabled: bool = True

    # The fixed port lets the service, desktop API, and CLI find the same
    # embedded Lemonade even when a standalone server starts later.
    preferred_port: int = 13306

    # Fallback ports, probed in order after preferred_port is unavailable.
    attach_ports: list[int] = Field(default_factory=lambda: [13305])
    bundle_dir: Path | None = None
    # How long to wait for a spawned `lemond` to answer before giving up.
    #
    # **450, because 120 was measured to be wrong.** A cold start on this
    # machine -- nothing else running, a bundle just staged -- sat in
    # `ModelManager: Building models cache...` for roughly four minutes and
    # first answered on its port at **~290 seconds**. At 120 the supervisor
    # spawned, polled, timed out, and killed the process it had just started,
    # reporting DOWN; watched happen, twice. So the autostart could never
    # succeed on exactly the machine it exists for -- one that has never run
    # Lemonade before.
    #
    # It was invisible until then because a developer's machine already has a
    # lemond up: the attach path returns in milliseconds and never reaches
    # this number. That is also why raising it is close to free -- it is only
    # ever paid on a genuine cold spawn, and that spawn is already off the
    # request path on its own thread.
    #
    # Generous rather than exact. The cost of overshooting is a background
    # thread waiting longer on a machine where Lemonade was never going to
    # start; the cost of undershooting is the feature silently not working.
    startup_timeout_s: float = 450.0
    health_interval_s: float = 15.0
    max_restarts_per_hour: int = 3

    # Where the embeddable distribution comes from. Empty means "the public
    # release pinned in `models.lemonade`" -- these exist so a *patched* build
    # can be staged without editing code.
    #
    # Not hypothetical: the machine this was built on runs a local build
    # carrying two unmerged PRs -- 3704 (the token telemetry `GET /usage`
    # reports per model) and 3716 (the CA fix the instinct-coder provider needs)
    # -- and the public release has neither. A teammate following the docs would
    # get a Lemonade that is silently less capable. Retire these three once both
    # PRs land upstream and `bundle_version` can simply be bumped.
    bundle_version: str = ""
    bundle_url: str = ""
    # Verified after download when set. Worth the field only because the
    # artifact is now one *we* host: a stale or half-written zip on an internal
    # share is a realistic failure, and without this it surfaces much later as
    # lemond failing to spawn, which points at the wrong problem.
    bundle_sha256: str = ""

    # How many models of each *type* Lemonade keeps resident at once --
    # "type" being llm / embedding / etc, each its own slot (#23), so this
    # specifically bounds how many distinct *local chat/completion* models
    # can be loaded together. The shipped default is 1, which is fine until a
    # second local tag is assigned a different model from the first: then
    # every call that alternates between them evicts and reloads the other,
    # turning a sync (classify/extract on one model) into a thrash the moment
    # chat is also local. `cos lemonade capacity-setup` applies this;
    # `readiness._loaded_model_capacity` checks it. 3 covers the realistic
    # near-term set -- today's local assignments plus one more -- without
    # reserving for a worst case that is not in sight yet.
    max_loaded_models: int = 3

    # The context window a *local* chat model is loaded with, when `cos
    # lemonade context-setup` is run. Shipped llama.cpp defaults load at 4096,
    # which a real multi-round tool-calling conversation blows past fast: a
    # 5,616-token prompt is nothing unusual once a few tool results are in the
    # transcript, and the server's answer is a loud 400 ("exceeds the
    # available context size"), not a silent truncation. Unlike the
    # embedding model's 2048-token ceiling (`search.indexer.EMBED_CHARS`),
    # this is not a model limit -- local chat models report a much larger
    # `max_context_window` (262144 measured here) -- it is just the
    # conservative default nothing had asked to raise. 32768 was verified
    # live to clear the reported failure with headroom (a 5,616-token
    # request succeeded, 2,700 of it served from cache) without the KV cache
    # cost of reserving for the cloud path's measured worst case (53,211
    # tokens by round seven of one real turn) on hardware that has to share
    # memory with everything else loaded at once (`max_loaded_models` above).
    chat_context_size: int = 32_768


# Everything Lemonade's `whispercpp` recipe can be asked for, minus the ones
# this project will not use. `metal` is macOS-only and this is a Windows
# application; `npu` is excluded on the evidence in `whispercpp_backend`.
WHISPERCPP_BACKENDS = ("rocm", "vulkan", "cpu")


class VoiceSettings(BaseModel):
    """Dictation: a global hotkey, an ASR model, and the language it hears.

    Unlike everything in ``ModelSettings``, these are edited while the service
    runs -- ``PUT /voice/config`` writes them to the ``settings`` table and
    applies them in place, the same sequence a model reassignment uses and for
    the same reason (``models/assignments.py``). The field set is fixed by the
    issue's acceptance criterion, which names the exact JSON a fresh install
    must return, so an extra field here is a contract change.

    **``asr_model`` is deliberately not a ``Tag``.** Transcription is a
    different endpoint (``/api/v1/transcriptions``, not
    ``/chat/completions``), with no completion to dispatch -- exactly the
    reasoning already recorded for ``embedding_model``. The *cleanup* step
    after transcription is a tag, ``Tag.DICTATE``, because that one is an
    ordinary chat completion.

    ``Whisper-Base`` is recipe ``whispercpp``. Note hard constraint #23: on the
    NPU, ``whispercpp`` is mutually exclusive with ``flm`` and ``ryzenai-llm``,
    so loading it would evict an FLM embedding model and stop indexing with
    nothing raising. Every embedding model installed here is ``llamacpp``, so
    this is safe today and would not be if that moved.
    """

    enabled: bool = True
    # Not the bare right Alt key this shipped with, and not the ``Alt+Space``
    # the spec named as its fallback either. Both were measured on Windows by
    # ``desktop/src-tauri/examples/probe_hotkey.rs``, and both fail in a way
    # reading cannot show: ``RegisterHotKey`` *accepts* a bare ``VK_RMENU``
    # and then never fires it, because right Alt is itself the Alt modifier
    # and so sets the modifier state a bare registration requires to be empty;
    # and ``Alt+Space`` is already owned by another process
    # (``ERROR_HOTKEY_ALREADY_REGISTERED``). ``Ctrl+Shift+Space`` registers
    # and fires. It carries no letter, so it cannot collide with an
    # application's own accelerator, and unlike a bare ``F9`` -- which also
    # works -- it does not swallow a function key from every other program on
    # the machine. Must stay equal to ``voice::DEFAULT_HOTKEY`` in
    # ``desktop/src-tauri/src/voice.rs``, which is what a build binds before
    # this value has been read.
    hotkey: str = "Ctrl+Shift+Space"
    asr_model: str = "Whisper-Base"
    language: str = "en"
    # **Named on every load, never left to Lemonade's default.**
    #
    # `GET /api/v1/system-info` reports `recipes.whispercpp.default_backend:
    # "npu"`, and on this machine the NPU build does not work: `flexmlrt.dll`
    # loads and a required export is missing, with no CPU fallback -- proven
    # by removing the Vitis AI encoder and watching it still refuse to start.
    # An unspecified option resolving to something broken is the same failure
    # class as hard constraint #3: it is indistinguishable from success right
    # up to the moment it is not.
    #
    # Measured with `whisper-cli.exe` on a real WAV, because *loading* is not
    # evidence of *working*:
    #
    #   npu     will not load
    #   vulkan  loads on the GPU, reports `status: "ready"` and
    #           `device: "gpu"`, then dies during inference (exit 127)
    #   rocm    works -- gfx1151, exit 0
    #   cpu     works
    #
    # So `rocm`, and the Vulkan row is why: a backend that reports ready and
    # then fails on the first request is the most expensive kind of wrong
    # default, and it is the one we would have shipped.
    #
    # **`npu` is not a legal value**, based on the
    # evidence above -- not as a choice, not as a fallback. `validate_backend`
    # enforces it rather than a comment asking nicely.
    #
    # The ROCm asset is `whisper-v1.8.4-windows-rocm-gfx1151.zip`, which is
    # GPU-architecture-specific. That is exactly why this is a field: `rocm`
    # is right for this machine and is not a universal truth, and
    # `GET /voice/asr-models` reports what the running server says is
    # installed rather than assuming.
    whispercpp_backend: str = "rocm"

    @field_validator("whispercpp_backend")
    @classmethod
    def _a_backend_we_will_actually_ask_for(cls, value: str) -> str:
        """Refuse ``npu``, loudly, wherever it comes from.

        A validator and not a comment, because the ways in are not all code
        we write: ``PUT /voice/config``, the ``settings`` table left over from
        an older build, and ``COS_VOICE__WHISPERCPP_BACKEND`` all land here.
        Rejecting it in one of those three and not the others is the same as
        not rejecting it.
        """
        if value not in WHISPERCPP_BACKENDS:
            raise ValueError(
                f"whispercpp_backend must be one of {', '.join(WHISPERCPP_BACKENDS)}; "
                f"got {value!r}. 'npu' is excluded deliberately -- it does not "
                f"load here and there is no fallback from it."
            )
        return value


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="COS_",
        env_nested_delimiter="__",
        extra="ignore",
    )

    data_dir: Path = Field(
        default_factory=lambda: Path(
            os.environ.get("LOCALAPPDATA", Path.home() / ".local" / "share")
        )
        / "ChiefOfStaff"
    )
    timezone: str = "America/Los_Angeles"
    api_host: str = "127.0.0.1"
    api_port: int = 8765
    briefing_hour: int = 7
    approval_ttl_hours: int = 24

    # Keep the vector index level with the item store on every sync. The
    # full-text index needs nothing here -- migration 005's triggers keep it
    # current by construction -- but embeddings are a model call and cannot be
    # a trigger, so without this the semantic half goes stale the first time a
    # sync lands new items, and says nothing while it does.
    index_on_sync: bool = True

    # Ceiling on how much a single sync will embed, so a pass stays bounded no
    # matter how far behind the index is. A 90-day backfill lands thousands of
    # items at once; embedding all of them inline would turn one resync into
    # several minutes with the UI waiting on it. The rest is picked up by the
    # next pass, which is what makes the index converge rather than block.
    # `cos index build` is the unbounded version, for when you mean it.
    index_batch_limit: int = 500

    # An independent index cadence, off by default. Sync already keeps the
    # index current at whatever rate syncs happen; this is for wanting it
    # fresher than the 7am run without asking for a briefing. Off because it
    # spends battery, network and model time on a schedule the user did not
    # ask for -- opt in with a number of minutes.
    index_refresh_minutes: int = 0

    # Classify, extract and rank on a tighter cadence than the once-daily
    # briefing, without writing a new narrative. A new task (a review
    # request, say) otherwise sits invisible -- to the to-do list and to
    # chat alike -- until tomorrow's 7am sync, because extraction only ever
    # ran there. Classify/extract run on the local model and rank-refine's
    # cloud cost is one short call over at most 20 tasks, so this is on by
    # default; narrate (the one daily story, and the only step that would
    # make the thing the user reads reshuffle under them) stays pinned to
    # the 7am cadence regardless of this setting.
    task_refresh_minutes: int = 30

    # Read the diff of every pull request waiting on the user and write a
    # review for it, as part of the same pass that creates the task. On by
    # default because a review request that arrives already reviewed is the
    # point -- a task reading "Review Dana's PR #412" and nothing else still
    # leaves the whole job to be done elsewhere.
    #
    # Affordable on the 30-minute cadence because the expensive half is
    # skipped unless the code actually moved: the diff is fetched (cheap --
    # 5000 GitHub requests an hour authenticated), hashed, and compared
    # against the stored hash before any model is asked anything. See
    # `storage/reviews_repo.needs_review`. Turn it off if the gateway budget
    # matters more than the reviews do.
    code_review_on_sync: bool = True

    # How far back a source reaches the *first* time it successfully fetches.
    #
    # The ordinary window is 24 hours (72 on Mondays), which is right for a
    # running install and wrong for a new one: a fresh database with one day
    # in it has no history to answer a question against, and the catch-up
    # machinery cannot help because it extends back to a source's last
    # success and there has never been one.
    #
    # Per source, so a connector configured weeks after the others still
    # backfills its own history. Deliberately not clamped by
    # `MAX_LOOKBACK_HOURS` -- that ceiling exists to stop a laptop waking
    # after a month and replaying a backlog the user has already seen, which
    # is the opposite of this case. Set to 0 to turn it off and have every
    # source start from the nominal window.
    initial_lookback_days: int = 30

    # The per-source item cap for that first run, in place of `max_items`.
    #
    # Without this the deeper window buys almost nothing: the cap is 200, so
    # thirty days of a busy mailbox silently becomes "the most recent 200" --
    # about ten days at 20 mails a day. Raised rather than removed, because
    # the whole first pass is classify + extract on the local model and that
    # is where the time goes: measured here, 172 items clustered to 65 and
    # cost ~370 seconds, so the cost is roughly linear in clusters and an
    # unbounded month would run for hours.
    initial_max_items: int = 500

    # Whether `GET /auth/graph/health` may actually ask Microsoft. Off makes
    # it answer `ok` unconditionally, without a probe.
    #
    # A kill switch rather than a preference. The desktop half of this feature
    # opens the sign-in wizard on its own when the answer is `expired`, and
    # the only rollback for a frontend that opens it when it should not is a
    # rebuild and a reinstall. This is server-side, so a misfire is one
    # setting away from stopping rather than a new bundle away.
    graph_health_probe: bool = True

    models: ModelSettings = Field(default_factory=ModelSettings)
    lemonade: LemonadeSettings = Field(default_factory=LemonadeSettings)
    voice: VoiceSettings = Field(default_factory=VoiceSettings)

    #: The store's file name. Bumped once, deliberately, when document
    #: indexing landed.
    #:
    #: The alternative was to migrate: migration 012 is additive and an
    #: existing `cos.db` would have come through it intact. What it could not
    #: fix is a *half-indexed* store -- items embedded by nomic sitting beside
    #: items embedded by EmbeddingGemma 2, with no record of which is which
    #: beyond the model name on each row, and no images at all for the older
    #: half. That is a corpus where retrieval quality varies by how old an
    #: item is, and nothing in the UI could explain why.
    #:
    #: A new file is the whole fix: the first run rebuilds from the sources,
    #: which is minutes of fetch and an hour of GPU, and every vector in it
    #: comes from one model. Two installs existed when this was decided, and
    #: the owner's call was to take the clean break.
    #:
    #: **Renaming `data_dir` would have been wrong**, which is why only the
    #: file moved. `auth/secrets.py` builds the vault path from
    #: `%LOCALAPPDATA%/ChiefOfStaff` independently of this setting, the
    #: desktop binary has `%LOCALAPPDATA%\\ChiefOfStaff\\runtime\\Scripts\\cos.exe`
    #: compiled into it (`src-tauri/src/lib.rs`), and `service.py` registers a
    #: scheduled task under the same name. Moving the directory would have
    #: broken the launcher and orphaned the credentials to rebuild an index.
    #:
    #: The old file is left where it is rather than deleted: it holds the
    #: user's task state, chat history and briefings, and this is not the
    #: layer that should decide those are expendable.
    #: `ClassVar`, so it is a constant rather than a field. Annotated as one
    #: because pydantic otherwise makes every bare attribute a setting --
    #: which would mean `COS_DB_NAME` could point the store at an arbitrary
    #: file from the environment, and the one thing this change is for is
    #: there being exactly one answer to "which database am I using".
    DB_NAME: ClassVar[str] = "cos-v2.db"

    @property
    def db_path(self) -> Path:
        return self.data_dir / self.DB_NAME

    @property
    def legacy_db_path(self) -> Path:
        """The pre-document-indexing store, if it is still lying around.

        Read by `cos doctor` so that "why did my tasks disappear?" has an
        answer in the place people look, rather than being a mystery with a
        35 MB file next to it.
        """
        return self.data_dir / "cos.db"

    @property
    def log_dir(self) -> Path:
        return self.data_dir / "logs"

    def ensure_dirs(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.log_dir.mkdir(parents=True, exist_ok=True)


def load_settings() -> Settings:
    """Read existing COS_* settings for a fresh startup or model assignment reset."""
    override = os.environ.get("COS_DEPLOYMENT_FILE")
    if override is not None:
        path = Path(override)
        if not path.is_absolute() or not path.is_file():
            raise ValueError("COS_DEPLOYMENT_FILE must name an existing absolute file")
    elif (local := os.environ.get("LOCALAPPDATA")) and (
        path := Path(local) / "ChiefOfStaff" / "deployment.env"
    ).is_file():
        pass
    elif program_data := os.environ.get("ProgramData"):
        path = Path(program_data) / "ChiefOfStaff" / "deployment.env"
    else:
        return Settings()
    return Settings(_env_file=path, _env_file_encoding="utf-8")  # type: ignore[call-arg]


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return load_settings()
