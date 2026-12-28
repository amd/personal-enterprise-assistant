# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Is this machine actually set up?

``cos doctor`` used to answer a narrower question than its name implied. It
checked paths, the keyring backend, TLS and migrations -- all of which pass on
a machine with no credentials, no Lemonade and no scopes, so the documented
first-run check reported green on an installation that could not fetch a single
item. A check that cannot fail on an unconfigured machine is not a check.

This module is the shared answer, so ``doctor`` (report) and ``setup`` (report
and fix) can never disagree about what "ready" means. Each step knows three
things: whether it is satisfied, what it means if it is not, and the command
that fixes it. That last part is the difference between a diagnostic and a
dead end.

Steps are ordered by dependency, and each is cheap: no model is called, no
source is fetched. The expensive proof that everything works is ``cos sync``,
which is deliberately not run here.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from .config import Settings
from .platforms import MACOS


class State(StrEnum):
    OK = "ok"
    # Usable, but something is missing or degraded -- a source without scopes
    # fetches nothing, which is a real problem that is not a broken install.
    WARN = "warn"
    MISSING = "missing"
    FAILED = "failed"


@dataclass(frozen=True, slots=True)
class Step:
    name: str
    state: State
    detail: str
    # The command that resolves it. Empty when nothing can: a failure here is
    # for a human to read, and inventing a remedy would be worse than none.
    remedy: str = ""

    @property
    def blocking(self) -> bool:
        return self.state in (State.MISSING, State.FAILED)


@dataclass(frozen=True, slots=True)
class Readiness:
    steps: tuple[Step, ...] = ()

    @property
    def ready(self) -> bool:
        """Every blocking step satisfied. Warnings do not block -- they are
        things that reduce what the app sees, not things that stop it."""
        return not any(step.blocking for step in self.steps)

    @property
    def outstanding(self) -> tuple[Step, ...]:
        return tuple(step for step in self.steps if step.state is not State.OK)


def _paths(settings: Settings) -> Step:
    try:
        settings.ensure_dirs()
    except OSError as exc:
        return Step("data dir", State.FAILED, f"{settings.data_dir}: {exc}")
    return Step("data dir", State.OK, str(settings.data_dir))


def _keyring() -> Step:
    from .auth.secrets import available

    ok, detail = available()
    if ok:
        return Step("credential store", State.OK, detail)
    # Nothing else can be stored, so every credential step below would fail
    # with a less useful message than this one.
    return Step("credential store", State.FAILED, detail)


def _documents() -> Step:
    """Can this interpreter read an Office file at all?

    Four pure-Python packages, imported lazily inside each extractor so that an
    install which indexes no documents does not pay for them. The cost of that
    laziness is that their absence is silent at every level that would normally
    catch it: the connector registers, the crawl runs, every file "succeeds"
    into an item, and the store fills with documents that are a title and
    nothing else. A reviewer found it by asking five questions and being told
    five times that the record held no text.

    A warning rather than a failure, which is a judgement about blast radius
    and not about severity: `Readiness.ready` gates startup, and an install
    that never watches a folder is not broken by this. The source itself
    reports `PARTIAL` with the same package names, which is the signal that
    reaches somebody actually indexing documents.
    """
    from .connectors.files_extract import PACKAGES, missing_libraries

    absent = missing_libraries()
    if absent:
        return Step(
            "document extraction",
            State.WARN,
            f"cannot import {', '.join(absent)} -- Office and PDF files will "
            "index as titles with no text",
            "uv pip install -e .",
        )
    return Step("document extraction", State.OK, f"{len(PACKAGES)} readers available")


def _database(settings: Settings) -> Step:
    try:
        from .storage.db import get_connection
        from .storage.migrate import applied_versions, pending

        conn = get_connection(settings.db_path)
        done, todo = applied_versions(conn), pending(conn)
    except Exception as exc:
        return Step("database", State.FAILED, str(exc), "cos db migrate")
    if todo:
        return Step(
            "database", State.MISSING,
            f"{len(done)} applied, {len(todo)} pending", "cos db migrate",
        )

    # The pre-document-indexing store, if the user upgraded over one. Reported
    # rather than deleted: it holds their old tasks, chat history and
    # briefings, and this is a diagnostic, not a cleanup tool. Saying so here
    # is the point -- "my tasks are gone and there is a 35 MB file next to the
    # new one" should have an answer where people already look.
    legacy = settings.legacy_db_path
    if legacy.exists():
        megabytes = legacy.stat().st_size / 1_000_000
        return Step(
            "database",
            State.OK,
            f"{len(done)} migration(s) applied; {legacy.name} ({megabytes:.0f} MB) "
            "is the pre-v2 store and is no longer read -- delete it when you "
            "no longer want its old tasks and chat history",
        )
    return Step("database", State.OK, f"{len(done)} migration(s) applied")


def _lemonade(settings: Settings) -> tuple[Step, str]:
    """Reachability, and the base URL the later model steps need."""
    from .api.paths import bundle_root
    from .auth.secrets import SecretStore
    from .models.lemonade import Bundle, BundleSource, LemonadeSupervisor

    bundle = Bundle(bundle_root(), BundleSource.from_settings(settings.lemonade))
    if not bundle.is_staged():
        return (
            Step("lemonade sidecar", State.MISSING, "not staged", "cos lemonade bootstrap"),
            "",
        )
    try:
        supervisor = LemonadeSupervisor(
            bundle,
            api_key=SecretStore().ensure_random("lemonade.api_key"),
            preferred_port=settings.lemonade.preferred_port,
            attach_ports=tuple(settings.lemonade.attach_ports),
        )
        existing = supervisor.find_existing()
    except Exception as exc:
        return Step("lemonade sidecar", State.FAILED, str(exc)[:120]), ""

    if existing is None or not existing.base_url:
        # Not blocking: the briefing degrades to its deterministic baseline
        # without a model, which is a worse briefing rather than none.
        return (
            Step("lemonade sidecar", State.WARN, "staged, not running", "cos serve"),
            "",
        )
    # The version is reported, not just the port, because "ok" was hiding the
    # wrong *build*. `find_existing` attaches to whatever answers on
    # `attach_ports` and never gates on version -- it must not, since a
    # user-installed Lemonade holds a named mutex and attaching is the only
    # thing that works (constraint #21). So a developer's `cos serve`, or any
    # other Lemonade that bound the port first, is adopted silently: measured
    # here, the app served the checkout's stock 2026.39.1 while the install had
    # staged the AMD-patched 2026.42.0, and this row said `ok` throughout.
    #
    # Deliberately *reported* rather than compared. Nothing records which
    # version we expect -- `bundle_version` is empty on a real install and
    # `LEMONADE_VERSION` is the stock default -- so a comparison today would
    # flag every correct patched install as wrong, which is the same class of
    # misleading warning as the one `_cloud_provider` above just stopped
    # emitting. Recording the staged version is the fix; guessing at it is not.
    detail = f"{existing.mode.value} on {existing.port}"
    if existing.version:
        detail += f", v{existing.version}"
    return Step("lemonade sidecar", State.OK, detail), existing.base_url


# The silicon this is built and tested against. Neither value is a marketing
# name: `gfx1151` is the ROCm target the `whispercpp` asset is compiled for
# (`whisper-v1.8.4-windows-rocm-gfx1151.zip`), and XDNA2 is the NPU generation
# the FLM path needs. A machine missing either still runs -- slower, and with
# `VoiceSettings.whispercpp_backend` on the wrong default.
SUPPORTED_GPU_FAMILIES = ("gfx1151",)
SUPPORTED_NPU_FAMILIES = ("XDNA2",)


def _hardware(settings: Settings, base_url: str) -> Step:
    """Whether this is the Ryzen AI hardware the local model paths assume.

    Asks Lemonade rather than Windows. ``GET /api/v1/system-info`` reports
    ``devices.amd_gpu[].family`` and ``devices.amd_npu`` -- the machine as the
    *inference stack* sees it, which is the thing that actually decides whether
    a model loads. A WMI probe would describe the same laptop and could still
    disagree with the runtime that has to run on it.

    Never blocking. Unsupported silicon makes the local paths slow or absent,
    which degrades the product rather than breaking the install -- and
    ``Readiness.ready`` already treats a warning that way. Blocking here would
    stop a colleague who could otherwise run everything cloud-routed.
    """
    import httpx

    from .auth.secrets import SecretStore

    name = "hardware"
    if not base_url:
        return Step(name, State.WARN, "cannot check, Lemonade not running", "cos serve")

    try:
        api_key = SecretStore().ensure_random("lemonade.api_key")
        response = httpx.get(
            f"{base_url}/api/v1/system-info",
            headers={"Authorization": f"Bearer {api_key}"} if api_key else {},
            timeout=30.0,
        )
        if response.status_code >= 400:
            return Step(name, State.WARN, f"system-info returned {response.status_code}")
        info = response.json() or {}
    except Exception as exc:
        # Not knowing is not the same as failing. Lemonade was reachable a
        # step ago; if it is not now, that step is the one to report.
        return Step(name, State.WARN, f"could not read system-info: {str(exc)[:80]}")

    devices = info.get("devices") or {}
    processor = str(info.get("Processor") or "unknown")
    if (devices.get("metal") or {}).get("available"):
        # Apple silicon: every local model runs on Metal, with no ROCm or NPU.
        return Step(name, State.OK, f"{processor}, Metal GPU")

    gpus = devices.get("amd_gpu") or []
    families = [
        str((gpu or {}).get("family") or "")
        for gpu in gpus
        if isinstance(gpu, dict) and (gpu or {}).get("available")
    ]
    npu = devices.get("amd_npu") or {}
    npu_family = str(npu.get("family") or "") if isinstance(npu, dict) else ""
    has_npu = bool(isinstance(npu, dict) and npu.get("available"))

    missing: list[str] = []
    if not any(family in SUPPORTED_GPU_FAMILIES for family in families):
        found = ", ".join(f for f in families if f) or "none"
        missing.append(
            f"no {'/'.join(SUPPORTED_GPU_FAMILIES)} GPU (found {found}) -- the rocm "
            "whisper backend will not load; set voice.whispercpp_backend to vulkan or cpu"
        )
    if not has_npu or npu_family not in SUPPORTED_NPU_FAMILIES:
        missing.append(
            f"no {'/'.join(SUPPORTED_NPU_FAMILIES)} NPU (found {npu_family or 'none'}) "
            "-- FLM models cannot run; local work falls back to GPU or CPU"
        )

    if missing:
        return Step(
            name,
            State.WARN,
            f"{processor}: " + "; ".join(missing),
            "See docs/install.md -- supported hardware",
        )
    return Step(name, State.OK, f"{processor}, {npu_family} NPU")


def _embedding_capacity(settings: Settings, base_url: str) -> Step:
    """Whether a full-size chunk can actually be embedded on this machine.

    The one check here that exists to stop a *silent* regression rather than a
    loud failure. ``index_vectors`` degrades an over-long input by halving the
    text and retrying, which is right during a build -- but it means a machine
    where ``cos lemonade embed-setup`` was never run rebuilds its index at the
    old truncated coverage, reports success, and answers slightly worse
    forever. Nothing else would ever say so.

    WARN, not MISSING: retrieval still works, it is just reading a third of the
    corpus. Blocking the install over index quality would be out of proportion.
    """
    from .search import embedder_for
    from .search.indexer import EMBED_CHARS, capacity_error

    name = "embedding capacity"
    if not base_url:
        return Step(name, State.WARN, "cannot check, Lemonade not running", "cos serve")

    try:
        embed, model = embedder_for(settings, base_url)
    except Exception as exc:
        return Step(name, State.WARN, str(exc)[:160], "cos lemonade embed-setup")

    reason = capacity_error(embed)
    if reason:
        short = "physical batch" in reason or "context size" in reason
        detail = (
            "the embedding server truncates a full-size chunk, so the index "
            "would cover a fraction of each long item"
            if short
            else reason
        )
        return Step(name, State.WARN, detail, "cos lemonade embed-setup")
    return Step(name, State.OK, f"{model} embeds a full {EMBED_CHARS}-char chunk")


def _cloud_provider(settings: Settings, base_url: str) -> Step:
    """Whether the gateway is registered with Lemonade *and* serving.

    Registration alone proves nothing: a provider with no resolvable key
    registers fine and discovers zero models, which is the shape of success
    with none of the substance.
    """
    from .config import Provider

    if all(spec.provider is not Provider.CLOUD for spec in settings.models.assignments.values()):
        return Step("cloud provider", State.OK, "All jobs use local models.")

    remedy = "cos lemonade provider"
    if not base_url:
        return Step("cloud provider", State.WARN, "cannot check, Lemonade not running", remedy)

    from .auth.secrets import SecretStore
    from .models.configured_gateways import reconcile
    from .models.provider import register_cloud_provider, resolve_key

    store = SecretStore()
    accounts = reconcile(base_url, settings, store.get("lemonade.api_key"), 5.0)
    if accounts:
        available = sum(item.usable for item in accounts)
        return Step(
            "cloud provider", State.OK if available == len(accounts) else State.WARN,
            f"{available} of {len(accounts)} gateway registrations have available models",
            "" if available == len(accounts) else "Check the gateway in Settings > Onboarding",
        )
    if not settings.models.cloud_base_url:
        return Step("cloud provider", State.OK, "No verified cloud gateway configured")

    # `resolve_key`, not a locally spelled `f"cloud.{provider}.key"`. Keys are
    # addressed by key *name* -- `amdoai` resolves to `cloud.amd-gateway.key` --
    # and `migrate_key_names` deletes the old per-provider entry once it has
    # moved it. Spelling the old name here found nothing, so this check
    # re-registered with no key and reported a perfectly durable setup as "the
    # key is only in Lemonade's memory", sending the user to re-paste a key
    # that was already stored.
    #
    # Going through `resolve_key` rather than just correcting the string is the
    # point: its docstring records that three call sites each re-implementing
    # this lookup *was* the original defect. This was the fourth, and it also
    # silently missed the `LEMONADE_AMDOAI_API_KEY` path, which `resolve_key`
    # checks first and this never looked at.
    resolved = resolve_key(settings.models.cloud_provider_name, store)
    try:
        result = register_cloud_provider(
            base_url,
            settings.models,
            api_key=resolved.key or None,
            lemonade_key=store.get("lemonade.api_key"),
        )
    except Exception as exc:
        return Step("cloud provider", State.FAILED, str(exc)[:120], remedy)

    if not result.usable:
        return Step("cloud provider", State.MISSING, result.describe(), remedy)
    if not result.survives_restart:
        return Step(
            "cloud provider", State.WARN,
            f"{result.models_discovered} models, but the key is only in Lemonade's memory",
            "cos auth gateway",
        )
    return Step("cloud provider", State.OK, result.describe())


def _model_assignments(settings: Settings, base_url: str) -> Step:
    """Whether every tag's assigned model is one this Lemonade can actually serve.

    This replaces what was `_router_policy`. That check read back an
    installed Lemonade policy and compared it to config, because changing a
    tag's model in config used to be invisible to the dispatcher until a
    policy was installed (hard constraint #16). Direct dispatch (see
    `models/router.py`) removed the thing that could drift -- there is no
    installed policy for config to disagree with, because every call reads
    `ModelSettings.assignments` and names that model directly.

    What is still worth checking is narrower but real: a model can be deleted
    from the catalogue, a provider's key can stop resolving, or a wire format
    can change between one `cos doctor` run and the next, and none of those
    announce themselves until the tag is actually called.
    """
    name = "model assignments"
    remedy = "cos lemonade provider; or assign a different model in the Models panel"
    if not base_url:
        return Step(name, State.WARN, "cannot check, Lemonade not running", remedy)

    from .auth.secrets import SecretStore
    from .config import Tag
    from .models.catalogue import available_models, target_for

    try:
        catalogue = {
            entry.name
            for entry in available_models(
                base_url, api_key=SecretStore().get("lemonade.api_key")
            )
        }
    except Exception as exc:
        return Step(name, State.FAILED, str(exc)[:120], remedy)

    if not catalogue:
        return Step(name, State.FAILED, "could not read the model catalogue", remedy)

    missing = [
        f"{tag.value} -> {target_for(settings.models, tag)}"
        for tag in Tag
        if target_for(settings.models, tag) not in catalogue
    ]
    if missing:
        return Step(
            name, State.MISSING,
            f"not in the catalogue: {'; '.join(missing)}", remedy,
        )
    return Step(name, State.OK, f"{len(list(Tag))} tag(s), all dispatchable")


def _chat_context(settings: Settings, base_url: str) -> Step:
    """Whether the chat tag's local model, if it has one, is loaded with
    enough context for a real conversation.

    llama.cpp's shipped default is 4096 tokens, and a multi-round
    tool-calling conversation blows past it fast -- a 5,616-token prompt is
    nothing unusual once a couple of tool results are in the transcript.
    The failure is a loud `400` (`request (N tokens) exceeds the available
    context size`), not silent, but it still needs catching before a user
    hits it mid-conversation. `cos lemonade context-setup` raises it;
    `GET /api/v1/models` reports what is actually loaded right now, so this
    reads that back rather than assuming the setting stuck.

    Only relevant when chat is local at all -- a cloud tag's context is the
    gateway's problem, not this machine's, so this step reports OK (nothing
    to check) when chat is assigned to a gateway.
    """
    from .config import Provider, Tag
    from .models.catalogue import target_for

    name = "chat context"
    remedy = "cos lemonade context-setup"
    spec = settings.models.assignments[Tag.CHAT]
    if spec.provider is not Provider.LEMONADE:
        return Step(name, State.OK, "chat is on a cloud model -- not applicable")
    if not base_url:
        return Step(name, State.WARN, "cannot check, Lemonade not running", remedy)

    from .auth.secrets import SecretStore
    from .models.catalogue import available_models

    try:
        catalogue = {
            entry.name: entry
            for entry in available_models(
                base_url, api_key=SecretStore().get("lemonade.api_key")
            )
        }
    except Exception as exc:
        return Step(name, State.FAILED, str(exc)[:120], remedy)

    target = target_for(settings.models, Tag.CHAT)
    entry = catalogue.get(target)
    if entry is None:
        # `_model_assignments` is where a missing catalogue entry is reported;
        # this step has nothing useful to add about a model that is not there.
        return Step(name, State.WARN, f"{target!r} not in the catalogue", remedy)

    wanted = settings.lemonade.chat_context_size
    if entry.context_length < wanted:
        return Step(
            name, State.WARN,
            f"{target} is loaded with {entry.context_length} tokens of context; "
            f"a multi-round conversation can exceed that", remedy,
        )
    return Step(name, State.OK, f"{target} loaded with {entry.context_length} tokens")


def _loaded_model_capacity(settings: Settings) -> Step:
    """Whether Lemonade will hold more than one local model resident at once.

    `max_loaded_models` bounds concurrently loaded models *per type* (#23), so
    this specifically asks about local chat/completion models. The shipped
    server default is 1: fine until a second local tag is assigned a
    different model than the first, after which every call that alternates
    between them evicts and reloads the other. A sync that classifies and
    extracts on one model while chat is also local would thrash on every
    switch between stages.

    Read from Lemonade's own config file rather than over HTTP: there is no
    `max_loaded_models` field in `GET /api/v1/system-info`, and this file is
    the only place that reports it (`cos lemonade capacity-setup` writes the
    same file). Checking it needs no running Lemonade, so unlike most of this
    module's steps it works even before `cos serve` is up.
    """
    import json
    from pathlib import Path

    name = "model capacity"
    remedy = "cos lemonade capacity-setup"
    config_path = Path.home() / ".config" / "lemonade" / "config.json"
    if MACOS:
        # `lemond` writes to the folder it is started with: our staged bundle.
        from .api.paths import bundle_root

        config_path = bundle_root() / "config.json"
    if not config_path.exists():
        return Step(name, State.WARN, "cannot check, no Lemonade config found yet", remedy)

    try:
        current = int(json.loads(config_path.read_text(encoding="utf-8")).get(
            "max_loaded_models", 1
        ))
    except (OSError, ValueError, TypeError):
        return Step(name, State.WARN, "could not read Lemonade's config", remedy)

    wanted = settings.lemonade.max_loaded_models
    if current < wanted:
        return Step(
            name, State.WARN,
            f"max_loaded_models is {current}; raise it to {wanted} to hold more "
            "than one local model resident at once", remedy,
        )
    return Step(name, State.OK, f"max_loaded_models={current}")


def _registered_binary_missing(command: str) -> str | None:
    """The task's executable, if it is named and no longer on disk.

    ``schtasks`` reports ``Task To Run`` as the command *and* its arguments --
    ``C:\\...\\cosw.exe serve`` -- so testing the whole string would report
    every healthy install as broken. The path is everything up to and including
    the ``.exe``.

    Returns ``None`` whenever the answer is not clear-cut: no command, no
    recognisable executable in it, or a file that is there. A readiness check
    that guesses produces false alarms about the one thing the user cannot
    easily verify themselves.
    """
    from pathlib import Path

    raw = (command or "").strip().strip('"')
    if not raw:
        return None
    cut = raw.lower().rfind(".exe")
    if cut == -1:
        return None
    executable = raw[: cut + 4]
    return None if Path(executable).is_file() else executable


def _service() -> Step:
    """Whether `cos serve` is set to run at logon -- *and* whether it survived.

    Registration alone is a warning, not a blocker, and the distinction is the
    point: someone who runs `cos serve` in a terminal has a working
    installation and does not need to be told it is broken. What they do not
    have is a briefing on a morning they forgot -- which is a real gap, and the
    kind that is only noticed days later.

    Liveness is the part issue #36 was missing. A registered task whose every
    run has crashed reported `logon task: ok` here, because `Status: Ready`
    says only "not currently executing" -- which is equally true of a healthy
    idle task and of one that died on startup a second ago. `Last Result` is
    the field that separates them, and it is a blocker when it says the task
    crashed: that is a configured service that does not work, which is strictly
    worse than an absent one because it looks done.
    """
    from . import service

    try:
        current = service.state()
    except Exception as exc:  # pragma: no cover -- environment-specific
        return Step("logon task", State.WARN, f"could not query: {str(exc)[:80]}")

    if not current.registered:
        # Do not recommend a command that cannot succeed. `cos service install`
        # needs `cosw.exe`, and when that is missing it exits 1 with the same
        # message every time -- so a remedy naming it sends the reader round a
        # loop. The app itself starts the service now, so this is a smaller gap
        # than it used to be: what is actually lost is the briefing on a
        # morning nobody opened the app.
        try:
            service.windowless_executable()
        except Exception:
            return Step(
                "logon task",
                State.WARN,
                "not registered -- cosw.exe is missing, so it cannot be; "
                "the app starts the service itself, but there is no 7am briefing "
                "unless it is open",
                "see `cos doctor` notes; reinstalling only helps if cosw.exe can be written",
            )
        return Step(
            "logon task",
            State.WARN,
            "not registered -- the service only runs while a terminal is open",
            "cos service install",
        )
    if MACOS:
        # launchd has none of Task Scheduler's result codes, so the branches
        # below would misread its exit status.
        if current.status == "running":
            return Step("logon task", State.OK, "running")
        code = current.last_result
        return Step(
            "logon task", State.WARN,
            "registered but not running" + (f" (last exit code {code})" if code else ""),
            "cos service install",
        )
    # Registered and disabled is worse than absent: it looks configured.
    if current.status and current.status.lower() == "disabled":
        return Step("logon task", State.WARN, "registered but disabled", "cos service install")

    running = current.status.lower() == "running" or current.last_result == service.TASK_RUNNING
    if running:
        return Step("logon task", State.OK, "running")

    if current.last_result is None:
        # The label was absent or unreadable -- report registration and say so,
        # rather than inventing a verdict about a field we could not read.
        return Step("logon task", State.OK, current.status or "registered")
    if current.last_result == service.TASK_NEVER_RAN:
        return Step(
            "logon task",
            State.WARN,
            "registered but has not run yet -- it starts at your next logon",
            "schtasks /Run /TN ChiefOfStaff",
        )
    if current.last_result == 0:
        # Zero is "exited cleanly", which for a server that is supposed to stay
        # up means it is no longer there. Never OK.
        return Step(
            "logon task",
            State.WARN,
            "the service exited and is not running",
            "schtasks /Run /TN ChiefOfStaff",
        )
    if current.last_result == service.TASK_TERMINATED:
        # Someone stopped it, which is a deliberate act rather than a fault --
        # `install.ps1` does precisely this before replacing the runtime, so
        # every upgrade passes through here. Reporting that as "crashed on
        # startup" was a false alarm raised at the one moment the user is
        # already anxious about whether the install worked.
        return Step(
            "logon task",
            State.WARN,
            "the service was stopped -- not a crash; an upgrade does this on purpose",
            "schtasks /Run /TN ChiefOfStaff",
        )
    if current.last_result == service.TASK_ACCESS_DENIED:
        # Windows refused to launch it. Reciting 2147942405 and suggesting
        # `schtasks /Run` -- which reproduces the refusal -- was a dead end at
        # the one row that needs a way forward. Not FAILED: the app starts the
        # service itself now, so this costs the unattended briefing rather than
        # the installation.
        return Step(
            "logon task",
            State.WARN,
            "Windows refused to launch it (access denied) -- commonly endpoint "
            "security blocking a windowless exe under %LOCALAPPDATA%",
            "open the app, which starts the service itself; for the 7am briefing, "
            "ask IT to allow cosw.exe, or keep `cos serve` running",
        )
    # Last, deliberately. Every branch above has a specific diagnosis and keeps
    # it; this one replaces the only message that had none -- "crashed on
    # startup (last result N)" -- when we can say something better. An upgrade
    # that could not write `cosw.exe` leaves exactly this state: the task
    # survives, `Status: Ready` looks healthy, and every run fails against a
    # file that is not there.
    missing = _registered_binary_missing(current.command)
    if missing:
        return Step(
            "logon task",
            State.WARN,
            f"registered against a file that no longer exists ({missing})",
            "cos service install, once that binary can be written again",
        )
    return Step(
        "logon task",
        State.FAILED,
        f"the service crashed on startup (last result {current.last_result})",
        "schtasks /Run /TN ChiefOfStaff, then check that `cos serve` works in a terminal",
    )


def _sources() -> Step:
    """Per-source auth, via the connectors' own reporting.

    Asked of the connectors rather than of the vault, because "a token is
    stored" and "the source answers" are different claims and only the second
    one matters.
    """
    from . import connectors  # noqa: F401 -- importing registers them
    from .connectors.base import AuthState
    from .connectors.registry import build_all, safe_auth

    total, bad, degraded, broken = 0, [], [], []
    for connector in build_all():
        total += 1
        status = safe_auth(connector)
        if status.state is AuthState.OK:
            continue
        # Four states, and only one of them means "go and sign in":
        #
        # NOT_CONFIGURED is a *scopes* problem -- a GitHub connector watching
        # no repositories reports it even with a perfectly good PAT, and
        # Hacker News reports it despite needing no credential at all. The
        # scopes step below owns that story; repeating it here as a credential
        # failure would send someone to re-authenticate a source whose
        # credential was never in question.
        #
        # UNAVAILABLE is the upstream being broken, not the user being
        # unconfigured -- Teams rides an API Microsoft does not support and is
        # expected to land here eventually.
        #
        # UNKNOWN means the check itself failed, which is usually something
        # structural rather than anything about a credential.
        if status.state is AuthState.NOT_CONFIGURED:
            continue
        if status.state is AuthState.UNAVAILABLE:
            degraded.append(status.source)
        elif status.state is AuthState.UNKNOWN:
            broken.append(f"{status.source} ({status.detail[:40]})")
        else:
            bad.append(status.source)

    if bad:
        return Step(
            "source credentials", State.MISSING,
            f"not signed in: {', '.join(sorted(bad))}", "cos auth status",
        )
    if broken:
        return Step(
            "source credentials", State.FAILED,
            f"could not check: {', '.join(sorted(broken))}", "cos auth status",
        )
    if degraded:
        return Step(
            "source credentials", State.WARN, f"unavailable: {', '.join(sorted(degraded))}"
        )
    return Step("source credentials", State.OK, f"{total} source(s) ok")


def _scopes(settings: Settings) -> Step:
    """Sources that watch nothing return nothing, and look broken doing it.

    A warning rather than a failure: which repos and topics matter is a
    judgement only the user can make, and an empty list is a valid if useless
    configuration.
    """
    from .storage.db import get_connection
    from .storage.scopes_repo import ScopesRepo

    try:
        scopes = ScopesRepo(get_connection(settings.db_path)).list()
    except Exception as exc:
        return Step("scopes", State.FAILED, str(exc)[:120])

    configured = {scope.source for scope in scopes if scope.enabled}
    missing = sorted({"github", "hackernews", "jira"} - configured)
    if missing:
        return Step(
            "scopes", State.WARN,
            f"nothing configured for {', '.join(missing)} -- those fetch nothing",
            "cos scopes add github repo owner/name",
        )
    return Step("scopes", State.OK, f"{len(scopes)} configured")


def check(settings: Settings | None = None, *, with_network: bool = True) -> Readiness:
    """Every step, in dependency order.

    ``with_network=False`` skips anything that talks to Lemonade or a source,
    which is what makes this usable from a test and from a machine that is
    offline but otherwise configured.
    """
    from .config import get_settings

    config = settings or get_settings()
    database = _database(config)
    # Before the network steps, because it needs none -- which also means
    # `with_network=False` reports it, and a test can ask.
    steps: list[Step] = [_paths(config), _keyring(), _documents(), database]

    if not with_network:
        return Readiness(tuple(steps))

    lemonade, base_url = _lemonade(config)
    steps.append(lemonade)
    # Right after the sidecar, because it reuses the base URL resolved there
    # and because what it reports explains the model steps below it.
    steps.append(_hardware(config, base_url))
    steps.append(_embedding_capacity(config, base_url))
    steps.append(_loaded_model_capacity(config))
    steps.append(_cloud_provider(config, base_url))
    steps.append(_model_assignments(config, base_url))
    steps.append(_chat_context(config, base_url))

    # Both of these read the database, so on an un-migrated one they fail with
    # "no such table" -- three red rows for one cause, and two of them pointing
    # at the wrong fix. A consequence reported as an independent problem is
    # worse than not reporting it: it buries the thing that actually needs
    # doing.
    if database.blocking:
        waiting = "waiting on the database"
        steps.append(Step("source credentials", State.MISSING, waiting, database.remedy))
        steps.append(Step("scopes", State.MISSING, waiting, database.remedy))
        return Readiness(tuple(steps))

    steps.append(_sources())
    steps.append(_scopes(config))
    steps.append(_service())
    return Readiness(tuple(steps))
