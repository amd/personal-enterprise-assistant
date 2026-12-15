# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The morning run, and what happens when the laptop was shut at 7am.

Two problems the PRD names neither of, and both of which are silent.

**A missed run is invisible.** A briefing that never happened produces no
error, no empty screen and no notification -- the user simply opens the app at
nine and reads yesterday's. So the service asks, at startup and on every wake,
whether today's scheduled briefing has already happened, and runs it if not.
The test is against the ``runs`` table rather than a flag, because a flag has
to be written by the thing that crashed.

**Catching up is per source, not per run.** ``collect`` already extends each
source's window back to its own ``last_successful_run_at``, so a laptop closed
over a long weekend fetches three days for the sources that were down and the
usual day for the ones that were not. Without that, Monday's run reaches back
its usual 24 hours and Friday through Sunday is lost -- and the briefing looks
completely normal, just missing three days of work.

Runs are single-flight. The scheduler and a user hitting "refresh" can easily
coincide, and two passes over one database at once produce interleaved runs
whose per-source windows overlap: not corruption, but duplicated fetch cost and
a run history that cannot be read. The second caller is told it did not run
rather than being queued, because by the time the first finishes the second is
answering a question nobody is still asking.
"""

from __future__ import annotations

import sqlite3
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from ..config import Settings, get_settings
from ..diagnostics import current_run_id, failure
from ..errors import CosError
from ..events import emit
from ..storage.db import get_connection
from ..storage.settings_repo import SettingsRepo
from ..storage.stage_log import PROGRESS_LINE_S, clear_progress, log_line, start_progress
from ..time_utils import Window, compute_window, isoformat, local_now, parse_iso, utc_now

# One pass at a time, process-wide. Not a database lock: two *processes* would
# be a different bug (two copies of the app running), and one this would hide.
_running = threading.Lock()

TRIGGER_SCHEDULE = "schedule"
TRIGGER_MANUAL = "manual"
TRIGGER_CATCH_UP = "catch_up"
# A pass that fetches and indexes but writes no briefing. Distinct from the
# others so `runs` can tell "the index topped itself up" from "the user asked
# for a briefing and got one", which otherwise look identical in the history.
TRIGGER_INDEX = "index"
# A pass that fetches, classifies and extracts -- so a new task shows up
# promptly -- but, like TRIGGER_INDEX, writes no briefing.
TRIGGER_TASK_REFRESH = "task_refresh"

# Why a scheduled job did not run on a fresh install: the user has not started
# a sync yet. See `first_sync_started`.
REASON_FIRST_SYNC_PENDING = "first_sync_pending"


@dataclass(frozen=True, slots=True)
class SyncOutcome:
    """What a requested run actually did."""

    ran: bool
    trigger: str
    run_id: str = ""
    outcome: str = ""
    reason: str = ""
    items: int = 0
    tasks_new: int = 0
    briefing: str = ""
    latency_ms: int = 0
    # Items given a vector on this pass. Zero is ambiguous on its own -- it
    # means "already current" far more often than "could not embed" -- so the
    # distinction lives in the `index.*` events rather than in this number.
    embedded: int = 0
    # Pull requests a *new* review was written for. Ambiguous in the same way
    # and for a better reason: zero overwhelmingly means "every open PR was
    # already reviewed and none of them changed", which is the designed common
    # case on a 30-minute cadence. The `review.*` events carry the split.
    failed_sources: tuple[str, ...] = ()
    reviews_written: int = 0
    sources: int = 0
    skipped_sources: int = 0

    @property
    def skipped(self) -> bool:
        return not self.ran


def last_briefing_at(conn: sqlite3.Connection) -> datetime | None:
    """When a briefing was last produced, whatever its outcome.

    Reads ``briefings``, not ``runs``: a pass "happening" is not the same
    question as a briefing having been produced, now that some passes
    (``TRIGGER_INDEX``, ``TRIGGER_TASK_REFRESH``) deliberately write no
    briefing. With `runs` every ten-minute task-refresh pass would count, and
    the morning catch-up would conclude the day's real briefing already
    happened the instant one of those passes fired after 7am -- even though
    no narrative was ever produced. ``briefings`` only ever gains a row when
    one was.

    Outcome is deliberately not filtered on: a failed run still produces the
    deterministic fallback narrative, which is still saved, so a morning
    where the cloud was unreachable still counts as "happened" -- otherwise
    catching up would re-run it every ten minutes against a source that is
    simply down.
    """
    row = conn.execute("SELECT MAX(created_at) AS latest FROM briefings").fetchone()
    if row is None or not row["latest"]:
        return None
    try:
        return parse_iso(str(row["latest"]))
    except ValueError:
        return None


def first_sync_started(conn: sqlite3.Connection) -> bool:
    """Whether the user has started a sync, so the scheduler may run on its own.

    A fresh install must not sync until the user asks: the service starts at
    logon, before onboarding, and the ten-minute wake check would otherwise
    run a full pass within minutes of the first credential being connected --
    over a half-configured account set, spending model tokens on a run nobody
    asked for.

    An install that has *any* run or briefing predates this flag, and is
    treated as started -- written back here, so the answer is then stable.
    Doing it lazily rather than in a numbered migration keeps upgrading from
    silently stopping someone's 7am briefing without competing for a
    migration number.
    """
    repo = SettingsRepo(conn)
    if repo.first_sync_started_at():
        return True
    row = conn.execute(
        "SELECT EXISTS (SELECT 1 FROM runs) OR EXISTS (SELECT 1 FROM briefings) AS any_"
    ).fetchone()
    if row is not None and row["any_"]:
        repo.mark_first_sync_started()
        return True
    return False


def mark_first_sync_started(conn: sqlite3.Connection) -> None:
    """Record that the user started a sync. `POST /sync` and `cos sync` call it."""
    SettingsRepo(conn).mark_first_sync_started()


def sync_in_progress() -> bool:
    """Whether a pass is under way right now.

    The UI's only honest answer to "am I busy". The event stream cannot be
    one: a window opened mid-run has no event history to replay, and a stream
    that dropped during a run leaves ``sync.finished`` never constructed at
    all -- ``EventBus.emit`` takes its cheap exit with no subscriber attached.
    A question that can be *asked* is self-healing in a way a broadcast that
    can be missed is not.

    The lock itself stays private. A caller holding it would be a second
    single-flight path, which is the bug ``_running`` exists to make
    impossible; the predicate is the whole of what anyone outside needs.
    """
    return _running.locked()


def scheduled_time_today(settings: Settings, now_local: datetime) -> datetime:
    return now_local.replace(
        hour=settings.briefing_hour, minute=0, second=0, microsecond=0
    )


def is_briefing_due(
    conn: sqlite3.Connection, settings: Settings, *, now_local: datetime | None = None
) -> bool:
    """Whether today's briefing is owed and has not been produced.

    False before the hour arrives -- a machine booted at 6am should not get
    yesterday's briefing re-run at boot.
    """
    moment = now_local or local_now(settings.timezone)
    target = scheduled_time_today(settings, moment)
    if moment < target:
        return False
    last = last_briefing_at(conn)
    # `last` is UTC and `target` is local; both are aware, so the comparison
    # is across zones and correct. It is the naive version of this line that
    # would silently be wrong by the offset.
    return last is None or last < target


def run_sync(
    *,
    trigger: str = TRIGGER_MANUAL,
    hours: int = 0,
    extract: bool = True,
    max_items: int = 200,
    with_chain: bool = True,
    narrate: bool = True,
    review: bool | None = None,
    settings: Settings | None = None,
    account_target: tuple[str, str] | None = None,
) -> SyncOutcome:
    """One full pass, or a refusal if one is already under way."""
    from ..briefing.collect import new_run_id
    from ..progress_feed import attached

    config = settings or get_settings()
    if not _running.acquire(blocking=False):
        emit("sync.skipped", trigger=trigger, reason="already_running")
        return SyncOutcome(
            ran=False, trigger=trigger, reason="A sync is already running."
        )
    started = time.monotonic()
    token = current_run_id.set(new_run_id())
    try:
        with attached():
            outcome = _collect(
                config,
                trigger,
                hours,
                extract,
                max_items,
                with_chain,
                narrate,
                # `None` means "whatever the setting says", so a caller that does
                # not care about reviews does not have to know the setting exists.
                config.code_review_on_sync if review is None else review,
                **({"account_target": account_target} if account_target else {}),
            )
    except Exception as exc:
        elapsed = round((time.monotonic() - started) * 1000)
        failure("sync.failed", exc, trigger=trigger, duration_ms=elapsed)
        raise
    finally:
        current_run_id.reset(token)
        clear_progress()
        _running.release()
    # Outside the `try`, so the lock is already free when the event goes out.
    # It used to be the last statement of `_collect`, which put the emit
    # *inside* the lock: anything that reacted to "finished" by asking
    # `sync_in_progress()` could still be told a run was under way. That was
    # survivable only by accident -- `api/sse.py` polls its subscriber queue
    # every 500ms while the release follows within microseconds, so delivery
    # lost the race it was never meant to be in. Here `acquire` leads
    # `sync.started` and `release` leads `sync.finished`, so the lock and the
    # events agree in both directions.
    #
    # Only on the success path, because only the success path emitted before:
    # an exception propagates out of the `try` without a finished event, as it
    # always has.
    #
    # The cost of being outside the lock, named so nobody "tidies" this back
    # into `_collect` to remove it: in the few microseconds between the
    # release and this emit, a second `run_sync` can acquire and emit
    # `sync.started` first, inverting the order and briefly clearing `running`
    # for a run that is live. That is accepted rather than designed around. It
    # is bounded and self-healing -- `sync.finished` invalidates the UI's
    # `/status` query, the refetch reads `sync_running: true` for run #2, and
    # the fresher poll wins -- so it resolves in one round trip, against the
    # up-to-60s trailing edge the old placement produced. Strictly better in
    # both directions. `TestSyncFinishedOrdering` is what makes moving it back
    # fail loudly instead of silently.
    failed_sources = len(outcome.failed_sources) - outcome.skipped_sources
    summary = {}
    if outcome.outcome == "failed":
        if not outcome.sources:
            summary["reason"] = "no_eligible_sources"
        elif failed_sources == outcome.sources - outcome.skipped_sources and failed_sources:
            summary["reason"] = "all_attempted_sources_failed"
    emit(
        "sync.finished",
        trigger=trigger,
        run_id=outcome.run_id,
        outcome=outcome.outcome,
        duration_ms=round((time.monotonic() - started) * 1000),
        items=outcome.items,
        sources=outcome.sources,
        failed_sources=failed_sources,
        skipped_sources=outcome.skipped_sources,
        **summary,
        tasks_new=outcome.tasks_new,
        embedded=outcome.embedded,
        reviews=outcome.reviews_written,
    )
    return outcome


def _collect(
    settings: Settings,
    trigger: str,
    hours: int,
    extract: bool,
    max_items: int,
    with_chain: bool,
    narrate: bool = True,
    review: bool = True,
    account_target: tuple[str, str] | None = None,
) -> SyncOutcome:
    from .. import connectors  # noqa: F401  -- importing registers them
    from ..briefing.collect import NO_SOURCES_MESSAGE, collect, new_run_id
    from ..connectors.account_collection import for_collection
    from ..storage.items_repo import ItemsRepo
    from ..storage.org_chain_repo import OrgChainRepo
    from ..storage.reviews_repo import ReviewsRepo
    from ..storage.runs_repo import RunsRepo
    from ..storage.scopes_repo import ScopesRepo
    from ..storage.stages_repo import StagesRepo
    from ..storage.tasks_repo import TasksRepo
    from ..storage.token_usage_repo import TokenUsageRepo

    settings.ensure_dirs()
    conn = get_connection(settings.db_path)

    window = compute_window(settings.timezone)
    if hours:
        window = Window(
            start=window.end - timedelta(hours=hours),
            end=window.end,
            lookback_hours=hours,
            reason="manual",
        )

    # Minted here rather than inside `collect`, because the router has to carry
    # it: a Completion knows its tag but not which pass it belonged to, and the
    # router is built before the run starts. This is what makes the PRD's
    # "token usage per briefing" attributable at all.
    run_id = current_run_id.get() or new_run_id()

    # Announced, and the live snapshot opened, *before* the model server is
    # probed: that probe and the router are the first seconds of every sync,
    # and with nothing published for them the UI showed a run with no steps.
    emit("sync.started", trigger=trigger, window_hours=window.lookback_hours)
    start_progress(run_id)
    log_line(f"sync started · {_window_text(trigger, window, settings.timezone)}", force=True)

    # Select once, before any model work. `collect` receives this exact list so
    # an intentional empty selection cannot be rebuilt into an expensive pass.
    selected_connectors = for_collection(conn, account_target)

    # One probe for both: the router needs it only when extracting, but the
    # index needs it on every pass -- `extract=False` is the index-only sync,
    # which is precisely when the vectors still have to be brought level.
    if selected_connectors:
        log_line("lemonade: looking for the model server…", force=True)
        probe_started = utc_now()
        base_url = _lemonade_url(settings)
        probe_s = (utc_now() - probe_started).total_seconds()
        if base_url:
            where = base_url.split("://", 1)[-1].rstrip("/")
            log_line(f"lemonade: found at {where} ({probe_s:.1f}s)")
            _log_cloud_providers(settings, base_url)
        else:
            log_line("lemonade: not running, no tasks will be extracted this time", level="error")
        _log_model_plan(
            settings, base_url=base_url, extract=extract, narrate=narrate, review=review
        )
        router = _router(settings, conn, base_url, run_id) if extract else None
    else:
        base_url = ""
        router = None

    # Deliberately NOT wrapped in one transaction. SQLite allows one writer,
    # and this pass spends six-plus minutes in model calls; holding the write
    # lock across them made every concurrent write fail on the five-second
    # busy timeout -- chat answered HTTP 500 for the whole window. The one
    # pair that must land together takes its own transaction, in
    # `briefing.persist`. See its docstring.
    result = collect(
        window,
        items_repo=ItemsRepo(conn),
        scopes_repo=ScopesRepo(conn),
        runs_repo=RunsRepo(conn),
        tasks_repo=TasksRepo(conn),
        chain_repo=OrgChainRepo(conn),
        stages_repo=StagesRepo(conn),
        reviews_repo=ReviewsRepo(conn),
        router=router,
        run_id=run_id,
        # The run table stores the trigger family. Events retain the subtype.
        trigger=TRIGGER_SCHEDULE if trigger in (
            TRIGGER_TASK_REFRESH, TRIGGER_INDEX, TRIGGER_CATCH_UP
        ) else trigger,
        max_items=max_items,
        with_chain=with_chain,
        narrate=narrate,
        review=review,
        account_target=account_target,
        connectors=selected_connectors,
        initial_lookback_days=settings.initial_lookback_days,
        initial_max_items=settings.initial_max_items,
    )
    # After every model stage, so the per-call rows it folds up all exist.
    # It used to also be justified by sharing the pass-wide transaction, so
    # that a rollback could not leave `runs` claiming a spend whose evidence
    # was gone. There is no such transaction now: this is a short read-then-
    # update of one row, and a crash between the ledger rows and this rollup
    # leaves the detail intact in `token_usage`, which is the record anyway
    # (constraint #28). The summary being briefly behind beats chat being
    # down for six minutes.
    if selected_connectors:
        TokenUsageRepo(conn).roll_up_into_run(run_id)

    # After `collect`, so the items this run fetched are what gets embedded
    # rather than next run's problem. It was moved out of the pass-wide
    # transaction first and for the same reason that transaction is now gone
    # entirely -- minutes of model time under the write lock.
    embedded = 0
    if selected_connectors and not account_target:
        embedded = index_pass(settings, conn, base_url)

    # `sync.finished` is deliberately NOT emitted here. It belongs to
    # `run_sync`, after the lock is released -- see the comment there.
    return SyncOutcome(
        ran=True,
        trigger=trigger,
        run_id=result.run_id,
        outcome=result.outcome,
        items=sum(len(r.items) for r in result.results),
        tasks_new=result.tasks.created,
        briefing=result.briefing,
        latency_ms=result.latency_ms,
        embedded=embedded,
        reviews_written=result.reviews.reviewed,
        failed_sources=result.failed,
        reason=NO_SOURCES_MESSAGE if not selected_connectors else "",
        sources=len(result.results),
        skipped_sources=sum(r.outcome == "skipped" for r in result.results),
    )


def _lemonade_url(settings: Settings) -> str:
    """Where Lemonade is, or "" if it is not anywhere.

    Both the router and the embedder need this, and probing twice per sync
    would pay the supervisor's attach scan twice for one answer.
    """
    from ..api.paths import bundle_root
    from ..auth.secrets import SecretStore
    from ..models.lemonade import Bundle, BundleSource, LemonadeSupervisor

    supervisor = LemonadeSupervisor(
        Bundle(bundle_root(), BundleSource.from_settings(settings.lemonade)),
        api_key=SecretStore().ensure_random("lemonade.api_key"),
        preferred_port=settings.lemonade.preferred_port,
        attach_ports=tuple(settings.lemonade.attach_ports),
    )
    existing = supervisor.find_existing()
    return existing.base_url if existing is not None and existing.base_url else ""


_TRIGGER_TEXT = {
    TRIGGER_MANUAL: "manual",
    TRIGGER_SCHEDULE: "scheduled",
    TRIGGER_CATCH_UP: "catch-up",
    TRIGGER_INDEX: "index only",
    TRIGGER_TASK_REFRESH: "task refresh",
}


def _window_text(trigger: str, window: Window, timezone: str) -> str:
    """`"manual · window 24h (since Thu 11:20)"`, in the user's own zone."""
    try:
        from zoneinfo import ZoneInfo

        since = window.start.astimezone(ZoneInfo(timezone)).strftime("%a %H:%M")
    except Exception:
        since = ""
    kind = _TRIGGER_TEXT.get(trigger, trigger.replace("_", " "))
    text = f"{kind} · window {window.lookback_hours}h"
    return f"{text} (since {since})" if since else text


def _short_model(model: str, provider: str = "") -> str:
    """`amdoai.gpt-6-sol` -> `gpt-6-sol`; the placement already says cloud.

    Only the provider's own prefix is stripped. A bare model name can carry
    dots of its own -- `GLM-5.3-Flash` -- and splitting on the first one
    logged it as `3-Flash`.
    """
    prefix = f"{provider}."
    if provider and model.startswith(prefix):
        return model[len(prefix):]
    return model


def _log_cloud_providers(settings: Settings, base_url: str) -> None:
    """One line per cloud provider this sync's model assignments actually use.

    `models_discovered` is the honest signal (constraint #36): a provider that
    is registered but found nothing will answer `model_not_found` on its first
    call, and this is the earliest place a reader can be told why.

    The provider comes from the spec (`catalogue.provider_of`), never from the
    model name: `GLM-5.3-Flash` is a bare name served by `amdonprem`, and
    reading the text before its first dot logged a false "cloud GLM-5: not set
    up" while `amdoai` and `amdonprem` were never checked at all.
    """
    import httpx

    from ..auth.secrets import SecretStore
    from ..config import Provider
    from ..models.catalogue import provider_of

    used = sorted({
        provider_of(settings.models, spec)
        for spec in settings.models.assignments.values()
        if spec.provider is not Provider.LEMONADE
    })
    if not used:
        return
    try:
        key = SecretStore().get("lemonade.api_key")
        response = httpx.get(
            f"{base_url}/api/v1/system-info",
            headers={"Authorization": f"Bearer {key}"} if key else {},
            timeout=5.0,
        )
        providers = ((response.json() or {}).get("cloud") or {}).get("providers") or []
    except Exception:
        return
    found = {str(p.get("name") or ""): p for p in providers if isinstance(p, dict)}
    for name in used:
        provider = found.get(name)
        if provider is None:
            log_line(f"cloud {name}: not set up", level="error")
            continue
        count = int(provider.get("models_discovered") or 0)
        if count:
            log_line(f"cloud {name}: connected, {count} models")
        else:
            log_line(f"cloud {name}: not connected, add the key in Settings", level="error")


def _log_model_plan(
    settings: Settings, *, base_url: str, extract: bool, narrate: bool, review: bool
) -> None:
    """One line naming the model each model step of this sync will use."""
    from ..config import Provider, Tag
    from ..models.catalogue import provider_of
    from ..models.provenance import placement_of

    plan: list[tuple[str, Tag | None]] = []
    if extract:
        plan += [("triage", Tag.CLASSIFY), ("extract", Tag.EXTRACT)]
        if review:
            plan.append(("review", Tag.CODE_REVIEW))
        plan.append(("rank", Tag.RANK))
        if narrate:
            plan.append(("briefing", Tag.SUMMARIZE))
    if settings.index_on_sync and base_url:
        plan.append(("index", None))
    if not plan:
        return

    parts = []
    for word, tag in plan:
        if tag is None:
            # Embeddings are served only by local recipes (constraint #23).
            model, placement = settings.models.embedding_model, "local"
            short = model
        else:
            spec = settings.models.assignments.get(tag)
            placement = placement_of(settings.models, tag)
            if spec is None:
                short = "?"
            elif spec.provider is Provider.LEMONADE:
                short = spec.model
            else:
                short = _short_model(spec.model, provider_of(settings.models, spec))
        parts.append(f"{word}={short} ({placement})")
    log_line("models: " + " ".join(parts))


def index_pass(
    settings: Settings, conn: sqlite3.Connection, base_url: str | None = None
) -> int:
    """Bring the vector index level with the item store. Never fails a run.

    Public because there are two sync paths, not one: the scheduler and
    ``POST /sync`` go through ``run_sync``, while ``cos sync`` drives
    ``collect`` directly. An index that only topped itself up on one of them
    would be stale exactly for the person running the CLI, which is the person
    most likely to be testing whether retrieval works.

    ``base_url`` is optional so the CLI need not repeat the attach probe; pass
    it when the caller already has one.

    Deliberately outside the caller's transaction. Embedding several hundred
    items takes seconds to minutes, and holding a write transaction for that
    long turns every concurrent API read into `database is locked` -- the
    busy timeout is five seconds.

    A run whose indexing fails is still a good run: the items are stored, the
    briefing is written, and the full-text index is current because triggers
    do not depend on a model being up. Only the semantic half is behind, and
    the next pass picks it up, because staleness is recorded per item rather
    than as a flag someone has to remember to set.
    """
    if not settings.index_on_sync:
        return 0
    if base_url is None:
        base_url = _lemonade_url(settings)
    if not base_url:
        return 0

    from ..auth.secrets import SecretStore
    from ..connectors.files_images import pictures_for_item
    from ..models.router import ModelRouter
    from ..search.indexer import index_vectors
    from ..storage.stage_log import publish_extra_stage

    model = settings.models.embedding_model
    started_at = isoformat(utc_now())
    last_logged = [0.0]

    def progress(embedded: int, failed: int, total: int) -> None:
        # Embeddings are served only by local recipes (constraint #23).
        publish_extra_stage({
            "stage": "index", "started_at": started_at, "duration_ms": 0,
            "items_in": total, "items_out": embedded, "tag": "", "model": model,
            "placement": "local", "calls": 0, "input_tokens": 0,
            "cached_input_tokens": 0, "output_tokens": 0, "default_used": False,
            "outcome": "degraded" if failed else "ok", "error": "",
            "detail": {"failed": failed},
        })
        now = time.monotonic()
        if now - last_logged[0] >= PROGRESS_LINE_S:
            last_logged[0] = now
            log_line(f"search index: {embedded:,}/{total:,}")

    try:
        router = ModelRouter(
            base_url, settings.models, api_key=SecretStore().get("lemonade.api_key"),
            prepare_models=True,
        )
        # The picture source is not optional here, even though the parameter
        # is. `ItemVectorsRepo.put_many` deletes every existing row for an
        # item before inserting, so a pass that embeds an item's text without
        # also supplying its pictures **deletes the pictures** -- and this job
        # runs on every sync. Omitting it does not mean "index text only this
        # time", it means "undo image indexing", silently and repeatedly.
        #
        # Caught by watching the real counts: image vectors fell from 1,354 to
        # 1,224 while a CLI build was still adding them, because this job was
        # stripping them in the background at the same time.
        # `getattr`, because a router that cannot embed images is a real
        # state -- a stub in a test, or a provider that never grows the
        # method -- and the right answer there is to index text rather than to
        # fail the sync. Both arguments travel together: without an image
        # embedder there is nothing a picture source could produce.
        sees = getattr(router, "embed_images", None)
        outcome = index_vectors(
            conn,
            router.embed,
            model,
            limit=settings.index_batch_limit,
            on_progress=progress,
            pictures=pictures_for_item if sees else None,
            embed_images=sees,
        )
    except CosError as exc:
        emit("index.skipped", reason=str(exc)[:200])
        return 0

    if outcome.failed:
        emit("index.incomplete", model=model, failed=outcome.failed, error=outcome.error)
    return outcome.embedded


def _router(
    settings: Settings, conn: sqlite3.Connection, base_url: str, run_id: str = ""
) -> Any:
    """A ModelRouter, or None when Lemonade is unreachable.

    A missing model degrades the briefing to its deterministic baseline, which
    is a worse briefing rather than no briefing. Failing the whole run here
    would turn a model outage into a morning with nothing in it.

    The connection is here only so provenance lands somewhere -- the route
    trace and the token ledger, both written by ``completion_recorder`` so the
    CLI's sync path cannot record one and forget the other. Note that the
    caller wraps ``collect`` in a transaction, so both roll back with a run
    that fails. For the route trace that is the honest result: a rolled-back
    run did not happen and should not claim a model served it. For the ledger
    it is a real loss -- the tokens were spent regardless -- and it is the
    first thing the Lemonade usage log cross-check exists to catch.
    """
    from ..models.provenance import completion_recorder
    from ..models.router import ModelRouter

    try:
        if not base_url:
            emit("sync.no_model", reason="lemonade_unreachable")
            return None

        from ..auth.secrets import SecretStore

        return ModelRouter(
            base_url,
            settings.models,
            prepare_models=True,
            api_key=SecretStore().get("lemonade.api_key"),
            on_complete=completion_recorder(conn, settings.models, run_id=run_id),
        )
    except CosError as exc:
        emit("sync.no_model", reason=str(exc)[:200])
        return None


def catch_up(settings: Settings | None = None) -> SyncOutcome:
    """Run the briefing if today's is owed. Called at startup and on wake."""
    config = settings or get_settings()
    config.ensure_dirs()
    conn = get_connection(config.db_path)
    if not is_briefing_due(conn, config):
        return SyncOutcome(
            ran=False, trigger=TRIGGER_CATCH_UP, reason="Today's briefing already ran."
        )
    last = last_briefing_at(conn)
    emit(
        "sync.catch_up",
        last_run=isoformat(last) if last else "never",
        briefing_hour=config.briefing_hour,
    )
    return run_sync(trigger=TRIGGER_CATCH_UP, settings=config)
