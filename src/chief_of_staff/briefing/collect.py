# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Fan out across sources, cluster what comes back, and persist it.

The first half of the briefing pipeline, and the half that needs no model. It
is deliberately separable: everything here is deterministic, so it can be run,
inspected and trusted on its own before any extraction happens on top of it.

Order matters in one place. Clustering reads the *existing* cluster assignments
before computing new ones, because an established key must win over a freshly
computed one -- that is what keeps a cluster key stable as it grows, and a
stable cluster key is what keeps a completed task completed.

A failed source is data, not an exception: ``safe_fetch`` already converts it,
and this module keeps the failure in the result so the caller can report which
sources contributed and which did not.
"""

from __future__ import annotations

import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from functools import partial

from ..config import Tag
from ..connectors.account_collection import AccountConnector, for_collection
from ..connectors.base import Connector, FetchContext, FetchResult, Item, Outcome
from ..connectors.outlook_calendar import OutlookCalendarConnector
from ..connectors.registry import build_configured, safe_fetch
from ..connectors.text import contribution
from ..dedupe.identity import cluster_items
from ..errors import AuthError, CosError, UpstreamError
from ..events import emit
from ..integrations.github.client import GitHubClient
from ..integrations.graph.client import GraphClient, sync_retry_scope
from ..models.router import ModelRouter, extract_json
from ..progress_feed import friendly_error, short_model, source_label
from ..signals.org_chain import as_distance_map, as_id_map, lookup_chain
from ..storage.items_repo import ItemsRepo, WriteResult
from ..storage.migrate import repair_missing_handles
from ..storage.notes_repo import PROJECT, TASK, NotesRepo
from ..storage.org_chain_repo import OrgChainRepo
from ..storage.projects_repo import ADMINISTRATIVE
from ..storage.reviews_repo import ReviewsRepo
from ..storage.runs_repo import TRIGGER_MANUAL, RunsRepo, run_outcome
from ..storage.scopes_repo import ScopesRepo
from ..storage.stage_log import (
    CLASSIFY,
    CLUSTER,
    EXTRACT,
    FETCH,
    IDENTITY,
    NARRATE,
    PROGRESS_LINE_S,
    RANK,
    REVIEW,
    StageLog,
    log_line,
)
from ..storage.stages_repo import StagesRepo
from ..storage.tasks_repo import TasksRepo, TaskWrite, task_key
from ..time_utils import (
    MONDAY_LOOKBACK_HOURS,
    Window,
    extend_back_to,
    first_run_window,
    parse_iso,
)
from .compose import SYSTEM as SUMMARY_SYSTEM
from .compose import BriefingInput, build_compose_prompt, compose_deterministic
from .extract import (
    TITLE_CHARS,
    Candidate,
    Intent,
    build_classify_prompt,
    build_prompt,
    is_actionable,
    is_digest_only,
    is_task_candidate,
    parse_candidates,
)
from .ownership import MESSAGES, acknowledgement, excludes_work, promised_action, recent_first
from .rank import MAX_RANK_ROWS, apply_model_ranking, baseline_score, prepare_ranking
from .rank import SYSTEM as RANK_SYSTEM
from .review import ReviewOutcome, review_pull_requests

NO_SOURCES_MESSAGE = (
    "No connected sync sources. Open Settings > Onboarding to configure or reconnect a source, "
    "then sync again."
)


def new_run_id() -> str:
    """An opaque per-run identifier.

    Random rather than a timestamp: two runs in the same second must not
    collide, and a run id is never parsed for meaning.
    """
    return f"run-{uuid.uuid4().hex[:12]}"


@dataclass(frozen=True, slots=True)
class Identity:
    """Who the user is, and who is near them. Resolved once per run."""

    me: str = ""
    chain: dict[str, int] = field(default_factory=dict)
    chain_ids: dict[str, int] = field(default_factory=dict)
    # (address, display_name, distance, relation). The maps above answer "how
    # far", which is all ranking needs; this keeps "who", which is what the UI
    # needs to say "Dana Reed, your manager" instead of a bare number --
    # and what distinguishes a peer from a skip-manager, since both are 2.
    people: tuple[tuple[str, str, int, str], ...] = ()
    error: str = ""


@dataclass(frozen=True, slots=True)
class CollectResult:
    run_id: str
    window: Window
    results: tuple[FetchResult, ...] = ()
    write: WriteResult = field(default_factory=WriteResult)
    clusters: int = 0
    merges: int = 0
    identity: Identity = field(default_factory=Identity)
    tasks: TaskWrite = field(default_factory=TaskWrite)
    reviews: ReviewOutcome = field(default_factory=ReviewOutcome)
    extracted: int = 0
    skipped_impersonal: int = 0
    skipped_digest: int = 0
    gated: int = 0
    ranked: int = 0
    briefing: str = ""
    briefing_by_model: bool = False
    outcome: str = "ok"
    latency_ms: int = 0
    # Per-source windows actually used, which differ from the run window
    # whenever a source is catching up after failing.
    windows: dict[str, Window] = field(default_factory=dict)

    @property
    def items(self) -> int:
        return sum(len(r.items) for r in self.results)

    @property
    def failed(self) -> tuple[str, ...]:
        return tuple(r.source for r in self.results if not r.ok)

    @property
    def contributed(self) -> tuple[str, ...]:
        return tuple(r.source for r in self.results if r.contributed)


def resolve_identity(
    client: GraphClient, *, with_chain: bool = True, known_address: str = ""
) -> Identity:
    """The signed-in user and their reporting chain.

    Degrades rather than fails. Without Graph there is no chain, which costs
    ranking a signal -- but GitHub and Hacker News never had one anyway, and a
    briefing without chain distances is far better than no briefing.
    """
    if not client.auth.is_authenticated():
        return Identity(error="Not signed in to Microsoft Graph.")
    try:
        profile = client.me()
        me = (profile.get("mail") or profile.get("userPrincipalName") or known_address).lower()
    except Exception as exc:
        emit("collect.identity.failed", error=str(exc))
        if known_address:
            return Identity(me=known_address, error="Reporting chain unavailable.")
        return Identity(error=str(exc))

    if not with_chain:
        return Identity(me=me)

    try:
        people, complete = lookup_chain(client, profile)
    except Exception as exc:
        emit("collect.chain.failed", error=str(exc))
        return Identity(me=me, error="Reporting chain unavailable.")

    return Identity(
        me=me,
        chain=as_distance_map(people),
        chain_ids=as_id_map(people),
        people=tuple((p.address, p.display_name, p.distance, p.relation) for p in people),
        error="" if complete else "Some reporting-chain information is unavailable.",
    )


def _collection_identities(
    connectors: list[Connector], *, with_chain: bool, targeted: bool, graph: GraphClient | None
) -> dict[str, Identity]:
    """Resolve each directory once. Only the legacy identity serves unbound sources."""
    resolved: dict[str, Identity] = {}
    for connector in connectors:
        if not isinstance(connector, AccountConnector) or connector.graph is None:
            continue
        namespace = "" if connector.legacy else connector.namespace
        if namespace not in resolved:
            with sync_retry_scope(f"{namespace}identity"):
                resolved[namespace] = resolve_identity(
                    connector.graph, with_chain=with_chain, known_address=connector.identity.lower()
                )
        account_identity = resolved[namespace]
        connector.chain = account_identity.chain
        connector.chain_ids = account_identity.chain_ids
    if not targeted and not any(isinstance(c, AccountConnector) for c in connectors):
        with sync_retry_scope("identity"):
            resolved[""] = resolve_identity(graph or GraphClient(), with_chain=with_chain)
    return resolved


def _source_detail(r: FetchResult) -> dict[str, object]:
    """One source's line in the fetch stage's `detail.sources`.

    `error` is the plain-language phrase, never the raw text: this is what the
    sync view prints, and "401 Unauthorized" tells nobody to reconnect Jira.
    The raw error stays in `source_status`, where diagnostics read it.
    """
    detail: dict[str, object] = {
        "items": len(r.items),
        "ms": r.duration_ms,
        "outcome": r.outcome.value,
    }
    if r.error and r.outcome is not Outcome.OK and r.outcome is not Outcome.SKIPPED:
        detail["error"] = friendly_error(r.error)
    return detail


_RELATIONS = (
    ("manager", "manager"),
    ("skip_manager", "skip"),
    ("direct", "reports"),
    ("peer", "peers"),
)

#: Names shown per relation before "+N"; the line is a glance, not a directory.
_NAMES_SHOWN = 5

_NOUNS = {
    "outlook_mail": ("email", "emails"),
    "gmail": ("email", "emails"),
    "outlook_calendar": ("event", "events"),
    "teams": ("message", "messages"),
    "jira": ("issue", "issues"),
    "github": ("item", "items"),
    "hackernews": ("story", "stories"),
    "files": ("file", "files"),
    "shared": ("file", "files"),
    "onenote": ("page", "pages"),
}


def _seconds(ms: int) -> str:
    """`3.8s`, or `2m 46s` once it is over a minute."""
    if ms < 60_000:
        return f"{ms / 1000:.1f}s"
    whole = round(ms / 1000)
    return f"{whole // 60}m {whole % 60}s"


def _log_identity(identity: Identity) -> None:
    """Who the sync is for, and the reporting chain by name."""
    if identity.me:
        log_line(f"identity: {identity.me}")
    else:
        why = friendly_error(identity.error) if identity.error else "not signed in"
        log_line(f"identity: {why}, so no org chain this time", level="error")
        return
    parts = []
    for relation, word in _RELATIONS:
        names = sorted(
            (name or address)
            for address, name, _distance, rel in identity.people
            if rel == relation
        )
        if not names:
            continue
        shown = ", ".join(names[:_NAMES_SHOWN])
        more = f" +{len(names) - _NAMES_SHOWN}" if len(names) > _NAMES_SHOWN else ""
        parts.append(f"{word} {shown}{more}")
    if parts:
        log_line("org chain: " + " · ".join(parts))
    if identity.error:
        log_line("org chain: some reporting-chain information is unavailable", level="warn")


def _log_source_done(r: FetchResult) -> None:
    name = source_label(r.source)
    one, many = _NOUNS.get(r.source, ("item", "items"))
    count = len(r.items)
    what = f"{count:,} {one if count == 1 else many}"
    took = _seconds(r.duration_ms)
    if r.outcome is Outcome.SKIPPED:
        log_line(f"{name}: skipped")
    elif r.outcome is Outcome.FAILED:
        log_line(f"{name}: {friendly_error(r.error)} ({took})", level="error")
    elif r.outcome is Outcome.PARTIAL:
        why = f", {friendly_error(r.error)}" if r.error else ""
        log_line(f"{name}: {what}, partial{why} ({took})", level="warn")
    else:
        log_line(f"{name}: {what} ({took})")


def _log_stage_done(stages: StageLog, name: str, text: str) -> None:
    """`text`, with the model that served the stage and the time it took.

    Nothing for a stage that never ran or was skipped -- `StageLog.skipped`
    already said so, with its reason.
    """
    span = next((s for s in stages.spans if s.name == name), None)
    if span is None or span.outcome == "skipped":
        return
    facts = []
    if span.model:
        facts.append(f"{short_model(span.model, span.placement)}, {span.placement or 'local'}")
    facts.append(_seconds(span.duration_ms))
    failures = int(span.detail.get("failures", 0))
    tail = f", {failures:,} failed" if failures else ""
    level = "warn" if span.outcome in ("degraded", "failed") else "info"
    log_line(f"{text}{tail} ({'; '.join(facts)})", level=level)


def fetch_all_sources(
    window: Window,
    identity: Identity,
    scopes_repo: ScopesRepo,
    *,
    max_items: int = 200,
    read_imap_cursor: Callable[[str], int] | None = None,
    runs_repo: RunsRepo | None = None,
    initial_lookback_days: int = 0,
    initial_max_items: int = 0,
    on_result: Callable[[FetchResult], None] | None = None,
    on_progress: Callable[[str, int, int], None] | None = None,
    on_start: Callable[[str], None] | None = None,
    connectors: list[Connector] | None = None,
) -> tuple[list[FetchResult], dict[str, Window]]:
    """Every configured source, each with its own scopes and its own window.

    The window is per source because catch-up is per source: if Teams was
    broken for three days while mail kept working, only Teams should reach
    back three days. One shared window would either re-fetch everything for
    everyone or quietly lose what the broken source missed.

    A source that has *never* succeeded is the other case, and it is not
    catch-up: there is nothing to extend back to, so a fresh install would
    otherwise start life with a single day of history in it. Those sources get
    `initial_lookback_days` instead, and `initial_max_items` with it -- the
    deeper window is close to pointless under the ordinary 200-item cap, which
    on a busy mailbox is about ten days whatever the window says.

    Both are per source, so a connector configured weeks after the others
    backfills its own history rather than inheriting a window sized for the
    ones that have been running since day one.

    ``on_result`` fires once per source, when it finishes. ``on_progress``
    fires *during* one, as ``(source, done, total)``, and exists because two
    sources take minutes rather than seconds: the first `shared` pass moves a
    gigabyte, and `files` walks and extracts hundreds of documents. Reported
    only at the end, both look from the outside exactly like a hung
    application.

    ``connectors`` lets a caller that already listed the configured sources --
    to show them as queued before fetching starts -- pass that list in rather
    than have it built twice. ``on_start`` fires as each source begins.
    """
    results: list[FetchResult] = []
    windows: dict[str, Window] = {}
    for connector in build_configured() if connectors is None else connectors:
        source_window, limit = window, max_items
        # A deliberate look further back than any routine run needs the deeper
        # cap too, or a busy mailbox is cut off long before the window is.
        if window.reason == "manual" and window.lookback_hours > MONDAY_LOOKBACK_HOURS:
            limit = max(max_items, initial_max_items)
        if runs_repo is not None:
            last_success = runs_repo.last_success_for(connector.name)
            if last_success is None:
                source_window = first_run_window(window, initial_lookback_days)
                # Only when the window actually widened. A `days` of 0, or one
                # shallower than the nominal lookback, leaves both alone --
                # otherwise turning the feature off would still quietly raise
                # the item cap on every source that has not run yet.
                if source_window.reason == "first_run":
                    limit = max(max_items, initial_max_items)
                    emit(
                        "fetch.first_run",
                        source=connector.name,
                        lookback_hours=source_window.lookback_hours,
                        max_items=limit,
                    )
            else:
                source_window = extend_back_to(window, last_success)
        windows[connector.name] = source_window

        ctx = FetchContext(
            window=source_window,
            me=identity.me,
            chain=identity.chain,
            chain_ids=identity.chain_ids,
            scopes=scopes_repo.refs_for(connector.name),
            max_items=limit,
            read_imap_cursor=read_imap_cursor,
            # Bound to this connector's name here rather than passed down,
            # so a connector never has to know what it is called in order to
            # report where it has got to.
            on_progress=(None if on_progress is None else partial(on_progress, connector.name)),
        )
        if on_start is not None:
            on_start(connector.name)
        # Teams can still read messages when an optional Graph name lookup is blocked.
        with sync_retry_scope(connector.name) as fetch:
            result = safe_fetch(connector, ctx)
            if fetch.first_request_blocked and result.outcome is Outcome.FAILED:
                result = replace(result, outcome=Outcome.SKIPPED)
        results.append(result)
        if on_result is not None:
            on_result(result)
    return results, windows


def persist(
    items: list[Item],
    repo: ItemsRepo,
    *,
    run_id: str,
    calendar_deleted_ids: list[str] | None = None,
    imap_cursor: tuple[str, int] | None = None,
    gmail_unread: dict[str, bool] | None = None,
    additional_cursors: tuple[tuple[str, int], ...] = (),
) -> tuple[WriteResult, int, int]:
    """Cluster and store. Returns (write counts, clusters, merges).

    **The transaction is here, and only here.** This pair of writes is the one
    thing in the whole pass that must land together: a run that stored items
    clustered against keys whose aliases never landed leaves a cluster split
    in two, and a split cluster re-keys its tasks -- which is how a completed
    task comes back.

    It used to be covered by a single transaction wrapped around the entire
    sync, which also covered six minutes of model calls. SQLite permits one
    writer, so for the whole of that window every other write in the process
    waited on a five-second busy timeout and then raised: measured here, a
    chat message sent during a sync answered HTTP 500 with
    ``sqlite3.OperationalError: database is locked``, from
    ``chat_sessions_repo.touch``. The sync runs 6-8 minutes every 30, so chat
    was broken roughly a fifth of the time, and the error blamed the service
    in general.

    Every other write in the pass is short and independently safe to land on
    its own: tasks have resync semantics that tolerate a partial pass, a
    review is a single-row upsert keyed on the diff, ranking is per-task, and
    a run that dies before `finish` is re-run next cadence. Holding them under
    one lock bought nothing and cost the chat surface. The same reasoning
    already applied to `index_pass`, which was moved out of the transaction
    for this exact reason -- the model stages simply never got the same
    treatment.
    """
    calendar_deleted_ids = calendar_deleted_ids or []
    if not any((items, calendar_deleted_ids, imap_cursor, gmail_unread, additional_cursors)):
        return WriteResult(), 0, 0

    if items:
        # Read before computing: an established cluster key must win over a newly
        # derived one, or a growing cluster renames itself and re-keys its tasks.
        existing = repo.cluster_keys_for(i.item_key for i in items)
        known_projects = repo.known_jira_projects()

        clustered = cluster_items(items, known_projects=known_projects or None, existing=existing)
    else:
        clustered = None

    with repo.atomic():
        write = (
            repo.upsert_many(items, cluster_keys=clustered.by_item, run_id=run_id)
            if clustered is not None
            else WriteResult()
        )
        if gmail_unread:
            repo.refresh_gmail_flags(gmail_unread)
        if imap_cursor:
            repo.advance_imap_cursor(*imap_cursor)
        for cursor in additional_cursors:
            repo.advance_imap_cursor(*cursor)
        repo.mark_calendar_deleted(calendar_deleted_ids)
        merges = repo.record_aliases(clustered.aliases) if clustered is not None else 0
    return write, len(clustered.clusters) if clustered is not None else 0, merges


def _reconcile_calendar(
    results: list[FetchResult],
    repo: ItemsRepo,
    connector: OutlookCalendarConnector | None,
    ctx: FetchContext,
    bound: AccountConnector | None = None,
) -> tuple[list[str], list[Item], int]:
    """Verify missing cached events individually after a complete calendar view."""
    source = bound.name if bound else "outlook_calendar"
    calendar_result = next((result for result in results if result.source == source), None)
    if (
        connector is None
        or calendar_result is None
        or calendar_result.outcome is not Outcome.OK
        or calendar_result.source_snapshot_ids is None
    ):
        return [], [], 0

    starts_at = calendar_result.stats.get("window_start")
    ends_at = calendar_result.stats.get("window_end")
    limit = calendar_result.stats.get("reconciliation_limit")
    if (
        not isinstance(starts_at, str)
        or not isinstance(ends_at, str)
        or not isinstance(limit, int)
        or limit <= 0
    ):
        return [], [], 0

    fetched_ids = {item.external_id for item in calendar_result.items}
    namespace = bound.namespace if bound and not bound.legacy else None
    cached_ids = repo.calendar_events_overlapping(
        starts_at, ends_at, limit=2 * limit, namespace=namespace
    )
    missing_ids = [event_id for event_id in cached_ids if event_id not in fetched_ids][:limit]
    deleted_ids: list[str] = []
    refreshed: list[Item] = []
    lookup_errors = 0

    for event_id in missing_ids:
        try:
            remote_id = event_id.removeprefix(namespace) if namespace else event_id
            item = connector.lookup_event(remote_id, ctx)
            refreshed.append(bound.bind_item(item) if bound else item)
        except AuthError:
            lookup_errors += 1
        except UpstreamError as exc:
            if exc.status == 404 and exc.code == "ErrorItemNotFound":
                deleted_ids.append(event_id)
            else:
                lookup_errors += 1
        except ValueError:
            lookup_errors += 1

    return deleted_ids, refreshed, lookup_errors


@dataclass(frozen=True, slots=True)
class ExtractOutcome:
    candidates: list[Candidate] = field(default_factory=list)
    skipped_impersonal: int = 0
    skipped_digest: int = 0
    gated: int = 0
    unparseable: int = 0


def _occurrence_clusters(clusters: dict[str, list[Item]], repo: TasksRepo) -> dict[str, list[Item]]:
    from .occurrences import (
        cluster_for_timesheet_week,
        timesheet_week,
        timesheet_week_from_text,
        timesheet_week_groups,
    )

    result: dict[str, list[Item]] = {}
    for cluster, items in clusters.items():
        current_week = timesheet_week(items)
        groups = timesheet_week_groups(items)
        if current_week is None and groups is None:
            result[cluster] = items
            continue
        prior = repo.conn.execute(
            "SELECT DISTINCT i.title, i.body FROM items i JOIN task_evidence e "
            "ON e.item_key=i.item_key JOIN tasks t ON t.task_key=e.task_key "
            "WHERE t.cluster_key=?",
            (cluster,),
        ).fetchall()
        weeks = {
            week
            for row in prior
            if (week := timesheet_week_from_text(row["title"], row["body"])) is not None
        }
        legacy = min(weeks) if weeks else (min(groups) if groups else None)
        if groups:
            for week, subset in groups.items():
                result[cluster_for_timesheet_week(cluster, week, legacy)] = list(subset)
        else:
            result[cluster_for_timesheet_week(cluster, current_week, legacy)] = items
    return result


def _notes_context(notes_repo: NotesRepo | None, cluster_key: str) -> str:
    if notes_repo is None:
        return ""
    return "\n".join(
        f"- {note.topic} at {note.source_at}: {note.content}"
        for note in notes_repo.context_for_cluster(cluster_key)
    )


def _save_extracted_notes(
    notes_repo: NotesRepo, tasks_repo: TasksRepo, candidates: list[Candidate]
) -> None:
    """Persist concise source-backed facts after task placement finishes."""
    for candidate in candidates:
        key = task_key(candidate.cluster_key, candidate.intent)
        task = tasks_repo.get(key)
        if task is None:
            continue
        evidence = {
            str(row["item_key"]): str(row["updated_at"] or row["created_at"] or "")
            for row in tasks_repo.conn.execute(
                "SELECT i.item_key, i.updated_at, i.created_at FROM items i "
                "JOIN task_evidence e ON e.item_key=i.item_key WHERE e.task_key=?",
                (key,),
            )
        }
        latest = None
        latest_at = None
        for stamp in evidence.values():
            if not stamp:
                continue
            try:
                occurred_at = parse_iso(stamp)
            except (TypeError, ValueError):
                continue
            if latest_at is None or occurred_at > latest_at:
                latest_at, latest = occurred_at, stamp
        task_drafts = [draft for draft in candidate.notes if draft.scope == TASK]
        if latest and not task_drafts and candidate.why and not notes_repo.for_scope(TASK, key):
            notes_repo.upsert(
                TASK,
                key,
                "context",
                candidate.why,
                source_ref=f"task:{key}",
                source_at=latest,
            )
        for draft in candidate.notes:
            source_at = evidence.get(draft.item_key)
            if not source_at:
                continue
            scope_key = key
            if draft.scope == PROJECT:
                project_key = task["project_key"]
                if project_key in (None, ADMINISTRATIVE):
                    continue
                scope_key = str(project_key)
            notes_repo.upsert(
                draft.scope,
                scope_key,
                draft.topic,
                draft.content,
                source_ref=draft.item_key,
                source_at=source_at,
            )


def extract_tasks(
    clusters: dict[str, list[Item]],
    router: ModelRouter,
    *,
    me: str = "",
    stages: StageLog | None = None,
    notes_repo: NotesRepo | None = None,
    items_repo: ItemsRepo | None = None,
) -> ExtractOutcome:
    """Turn clusters into candidate tasks.

    Two filters in front of the model, in increasing cost. ``is_task_candidate``
    is free and deterministic; the classify gate is one cheap local call. Both
    exist because the model does not decline -- swept across 37 real clusters
    it returned an empty list zero times, so anything handed to it becomes a
    task whether or not one exists.

    A cluster that fails is skipped, never fatal. Extraction is the stage most
    likely to misbehave, and a briefing missing one task beats no briefing.

    The two stages interleave: every cluster is classified and then extracted,
    so neither occupies a contiguous block of time. That is what ``StageLog``'s
    re-enterable spans are for -- the 312 visits below collapse into two rows.
    """
    # `is None`, not `or`: `StageLog` defines `__len__`, so an *empty*
    # one -- which is exactly what a caller constructs to pass in -- is
    # falsy, and `or` would quietly swap it for a private one whose rows
    # nobody ever reads. Harmless where `collect` calls these in order,
    # because earlier stages have already put something in it; silent and
    # wrong for anything that calls one stage on its own.
    stages = StageLog() if stages is None else stages
    candidates: list[Candidate] = []
    impersonal = digest = gated = unparseable = 0
    total = len(clusters)
    last_line = time.monotonic()
    log_line(f"triage: checking {total:,} threads", force=True)

    for visited, (cluster_key, items) in enumerate(clusters.items(), start=1):
        now = time.monotonic()
        if now - last_line >= PROGRESS_LINE_S:
            last_line = now
            log_line(
                f"triage: {visited:,}/{total:,} threads · extract: {len(candidates):,} tasks so far"
            )
        if not is_task_candidate(items):
            if is_digest_only(items):
                digest += 1
            else:
                impersonal += 1
            continue

        messages = []
        promise = ""
        if all(item.source in MESSAGES for item in items):
            items = recent_first(items)
            lead = items[0]
            history = []
            if items_repo and lead.thread_key and lead.source in {"outlook_mail", "teams"}:
                history = items_repo.recent_messages(cluster_key, lead)
            current = [(i.signals.i_authored, i.body) for i in items[:8]]
            if all(acknowledgement(contribution(body)) for _, body in current):
                gated += 1
                continue
            messages = [(mine, contribution(body)) for mine, body in history or current]
            if lead.signals.i_authored:
                promise = promised_action(contribution(lead.body))
            if excludes_work(messages):
                gated += 1
                continue

        try:
            with stages.span(CLASSIFY, items_in=1) as classify:
                verdict = router.complete(
                    Tag.CLASSIFY, build_classify_prompt(items), max_tokens=512
                )
                if not is_actionable(verdict.text) and not promise:
                    gated += 1
                    continue
                classify.items_out += 1
        except CosError as exc:
            # A broken gate must not cost the item its extraction; the gate
            # saves tokens, it is not the arbiter. We swallowed it, so the span
            # is corrected from `failed` back to `degraded` -- one bad cluster
            # out of 312 is not a failed stage.
            stages.degrade(CLASSIFY, error=str(exc))
            emit("extract.gate.failed", cluster=cluster_key, error=str(exc))

        try:
            with stages.span(EXTRACT, items_in=1) as extract:
                reply = router.complete(
                    Tag.EXTRACT,
                    build_prompt(
                        cluster_key,
                        items,
                        me=me,
                        existing_notes=_notes_context(notes_repo, cluster_key),
                    ),
                )
                payload = extract_json(reply.text)
                extract.items_out += 1
        except (CosError, ValueError) as exc:
            unparseable += 1
            stages.degrade(EXTRACT, error=str(exc))
            emit("extract.failed", cluster=cluster_key, error=str(exc)[:200])
            continue

        item_keys = tuple(i.item_key for i in items)
        parsed = parse_candidates(payload, cluster_key, item_keys)
        if promise and not parsed:
            parsed = [Candidate(cluster_key, Intent.DO, promise[:TITLE_CHARS], item_keys=item_keys)]
        for candidate in parsed:
            if messages and excludes_work(messages, candidate.title, candidate.intent):
                continue
            candidates.append(candidate)

    return ExtractOutcome(
        candidates=candidates,
        skipped_impersonal=impersonal,
        skipped_digest=digest,
        gated=gated,
        unparseable=unparseable,
    )


def _group_by_cluster(items: list[Item], repo: ItemsRepo) -> dict[str, list[Item]]:
    """Items keyed by the cluster they were just persisted under."""
    assigned = repo.cluster_keys_for(i.item_key for i in items)
    grouped: dict[str, list[Item]] = {}
    for item in items:
        grouped.setdefault(assigned.get(item.item_key, item.item_key), []).append(item)
    return grouped


def rank_and_compose(
    tasks_repo: TasksRepo,
    router: ModelRouter | None,
    *,
    run_id: str,
    window: Window,
    failed_sources: tuple[str, ...] = (),
    stages: StageLog | None = None,
    narrate: bool = True,
) -> tuple[int, str, bool]:
    """Order the open tasks, and narrate them unless told not to.

    Ranking always happens; the model only ever refines it. If the cloud is
    unreachable the baseline stands and the narrative falls back to plain
    prose -- the user loses the writing, never the briefing.

    ``narrate=False`` is the tighter task-refresh cadence: a task should get
    created and prioritized promptly, but the one daily story is not
    something a run every thirty minutes should silently rewrite. Returning
    ``""`` here -- not the deterministic fallback, which is always non-empty
    -- is what lets the caller's existing "only save a briefing when there is
    a narrative" guard skip it without a second flag.
    """
    # `is None` rather than `or` -- an empty `StageLog` is falsy; see
    # `extract_tasks` for what that silently costs.
    stages = StageLog() if stages is None else stages
    # Unbounded, not capped: every open task must be rescored every run, or a
    # task whose signals just improved but whose stored priority is still low
    # can never be selected into this batch to have that improvement applied --
    # see `open_tasks`'s docstring for the trap this was.
    rows = []
    baseline = {}
    for task, signals, penalty in tasks_repo.ranking_inputs():
        score = baseline_score(task, signals)
        rows.append({**dict(task), "rank_baseline": score, "rank_penalty": penalty})
        baseline[task["task_key"]] = max(1, score - penalty)
    if not rows:
        empty = BriefingInput([], failed_sources, window_hours=window.lookback_hours)
        stages.skipped(RANK, reason="no open tasks")
        stages.skipped(NARRATE, reason="no open tasks")
        return 0, compose_deterministic(empty) if narrate else "", False

    # Passing None yields the baseline untouched, which is exactly the shape
    # the model pass would return if it fails.
    scored = apply_model_ranking(baseline, None)

    if router is None:
        stages.skipped(RANK, reason="no router", items_in=len(rows))
    else:
        prompt_rows = [
            {**dict(row), "priority": baseline[row["task_key"]]}
            for row in sorted(
                rows, key=lambda r: (r["rank_penalty"] > 0, -baseline[r["task_key"]])
            )[:MAX_RANK_ROWS]
        ]
        try:
            with stages.span(RANK, items_in=len(rows)) as rank:
                # `rank.SYSTEM`, not `""`. That constant was written for this
                # call and reached it from nowhere -- the only import of
                # `rank` took three other names and left it behind -- so
                # every ranking request went out with no system message at
                # all. Measured 2026-10-14, one request per cell:
                #
                #   Qwen3-8B-GGUF          no system -> 200, EMPTY content
                #   amdoai.gpt-6-sol       no system -> 200
                #   amdonprem.Gemma-4-31B  no system -> 200
                #   amdonprem.GLM-5.3-Flash no system -> 500
                #
                # The local row is the one that matters, because it is where
                # Private and Balanced put this tag: hard constraint #7's
                # empty-content-with-`finish_reason: stop`, which `except
                # ValueError` below turns into a silent fall back to the
                # baseline ordering. The briefing looked fine and the model
                # had contributed nothing. With the system message the same
                # request returns real text.
                #
                # GLM's 500 is a null-handling bug in that deployment rather
                # than a rule about system messages, but it is why the gap
                # was found at all, and it is what makes an on-prem GLM
                # assignment safe for this tag.
                prompt, shown = prepare_ranking(prompt_rows, NotesRepo(tasks_repo.conn))
                reply = router.complete(Tag.RANK, prompt, system=RANK_SYSTEM)
                scored.update(apply_model_ranking(shown, extract_json(reply.text)))
                rank.items_out = len(scored)
                rank.detail["model_rows"] = len(shown)
        except (CosError, ValueError) as exc:
            # Swallowed: the baseline ranking stands. A failed rank costs the
            # refinement, never the briefing.
            stages.degrade(RANK, error=str(exc))
            emit("rank.failed", error=str(exc)[:200])

    updates = []
    for row in rows:
        result = scored[row["task_key"]]
        updates.append((
            result.task_key, result.priority, result.rationale,
            row["rank_baseline"], row["rank_penalty"],
        ))
        row["rank_rationale"] = result.rationale
        if not row["priority_locked"]:
            row["priority"] = result.priority
    applied = tasks_repo.apply_ranking(updates, run_id=run_id)
    ordered = sorted(rows, key=lambda t: (t["rank_penalty"] > 0, -t["priority"]))
    data = BriefingInput(
        tasks=ordered, failed_sources=failed_sources, window_hours=window.lookback_hours
    )

    narrative, by_model = "", False
    if not narrate:
        stages.skipped(NARRATE, reason="not on this cadence", items_in=len(ordered))
    elif router is None:
        narrative = compose_deterministic(data)
        stages.skipped(NARRATE, reason="no router", items_in=len(ordered))
    else:
        narrative = compose_deterministic(data)
        try:
            with stages.span(NARRATE, items_in=len(ordered)) as narrate_span:
                reply = router.complete(
                    Tag.SUMMARIZE, build_compose_prompt(data), system=SUMMARY_SYSTEM
                )
                if reply.text.strip():
                    narrative, by_model = reply.text.strip(), True
                    narrate_span.items_out = 1
                else:
                    # A model that returned nothing is not a model that failed,
                    # and the deterministic prose shipped instead. `items_out: 0`
                    # beside a non-zero duration is what says so.
                    narrate_span.outcome = "degraded"
                narrate_span.detail["by_model"] = by_model
        except CosError as exc:
            stages.degrade(NARRATE, error=str(exc))
            emit("compose.failed", error=str(exc)[:200])

    return applied, narrative, by_model


def collect(
    window: Window,
    *,
    items_repo: ItemsRepo,
    scopes_repo: ScopesRepo,
    runs_repo: RunsRepo | None = None,
    tasks_repo: TasksRepo | None = None,
    chain_repo: OrgChainRepo | None = None,
    stages_repo: StagesRepo | None = None,
    reviews_repo: ReviewsRepo | None = None,
    router: ModelRouter | None = None,
    graph: GraphClient | None = None,
    github: GitHubClient | None = None,
    run_id: str | None = None,
    trigger: str = TRIGGER_MANUAL,
    max_items: int = 200,
    with_chain: bool = True,
    narrate: bool = True,
    review: bool = True,
    initial_lookback_days: int = 0,
    initial_max_items: int = 0,
    account_target: tuple[str, str] | None = None,
    connectors: list[Connector] | None = None,
) -> CollectResult:
    """One full pass: identity, fetch, cluster, persist, record."""
    run_id = run_id or new_run_id()
    started = time.monotonic()
    stages = StageLog(run_id=run_id)
    emit("collect.start", run_id=run_id, window_hours=window.lookback_hours)

    if tasks_repo is not None:
        repair_missing_handles(tasks_repo.conn)

    # Callers that need to decide whether model work is useful select once and
    # pass the exact list through. An empty list is meaningful: rebuilding it
    # here would turn the no-source fast path back into a full sync.
    if connectors is None:
        connectors = for_collection(items_repo.connection, account_target)
    if not connectors:
        emit("fetch.no_sources", run_id=run_id, sources=0)
    if account_target and not connectors:
        raise ValueError("Account has no connected sync sources.")

    # The run row must exist before source_status, which references it.
    if runs_repo is not None:
        runs_repo.start(run_id, window, trigger=trigger)

    if not connectors:
        log_line(NO_SOURCES_MESSAGE, level="error", force=True)
        with stages.span(FETCH) as fetch_span:
            fetch_span.outcome = "failed"
            fetch_span.error = NO_SOURCES_MESSAGE
            fetch_span.detail["reason"] = "no_connected_sources"
        outcome = run_outcome((), stages.spans)
        latency_ms = int((time.monotonic() - started) * 1000)
        if runs_repo is not None:
            runs_repo.finish(run_id, outcome=outcome, latency_ms=latency_ms)
        if stages_repo is not None:
            stages.publish(force=True)
            stages.flush(stages_repo, run_id=run_id)
        emit(
            "collect.done",
            run_id=run_id,
            items=0,
            inserted=0,
            updated=0,
            clusters=0,
            outcome=outcome,
        )
        return CollectResult(
            run_id=run_id,
            window=window,
            outcome=outcome,
            latency_ms=latency_ms,
        )

    log_line("identity: looking up you and your org chain…", force=True)
    with stages.span(IDENTITY) as identity_span:
        identities = _collection_identities(
            connectors, with_chain=with_chain, targeted=account_target is not None, graph=graph
        )
        identity = identities.get("", Identity())
        for namespace, current in identities.items():
            _log_identity(current)
            if chain_repo is not None:
                chain_repo.replace(current.people, namespace=namespace)
        identity_span.items_out = sum(len(current.people) for current in identities.values())
        identity_errors = [current.error for current in identities.values() if current.error]
        if identity_errors:
            identity_span.outcome = "degraded"
            identity_span.error = identity_errors[0][:500]

    names = ", ".join(source_label(c.name) for c in connectors)
    log_line(
        f"fetch: {len(connectors)} sources: {names}" if connectors else "fetch: no sources set up"
    )
    progress_logged: dict[str, float] = {}

    with stages.span(FETCH) as fetch_span:

        def source_start(source: str) -> None:
            fetch_span.detail.setdefault("sources", {})[source] = {"outcome": "running"}
            stages.publish(force=True)
            log_line(f"{source_label(source)}: fetching…", force=True)

        def source_done(r: FetchResult) -> None:
            fetch_span.detail.setdefault("sources", {})[r.source] = _source_detail(r)
            stages.publish(force=True)
            _log_source_done(r)

        def source_progress(source: str, done: int, total: int) -> None:
            """Where a still-running source has got to.

            Written into the same `sources` map `source_done` uses, under
            `outcome: "running"`, so a reader has one place to look and a row
            that is replaced rather than accumulated when the source finishes.

            Unforced: `publish` throttles to one snapshot a second
            (`stage_log.PUBLISH_INTERVAL_S`). A first `shared` pass calls this
            176 times over several minutes and a forced publish on each would
            put 176 SSE frames on the wire to say the same thing. The log line
            is throttled harder, to a heartbeat (`PROGRESS_LINE_S`).
            """
            fetch_span.detail.setdefault("sources", {})[source] = {
                "done": done,
                "total": total,
                "outcome": "running",
            }
            stages.publish()
            now = time.monotonic()
            if now - progress_logged.get(source, 0.0) >= PROGRESS_LINE_S:
                progress_logged[source] = now
                log_line(f"{source_label(source)}: {done:,}/{total:,}")

        results, windows = fetch_all_sources(
            window,
            identity,
            scopes_repo,
            max_items=max_items,
            runs_repo=runs_repo,
            read_imap_cursor=items_repo.imap_cursor,
            initial_lookback_days=initial_lookback_days,
            initial_max_items=initial_max_items,
            on_result=source_done,
            on_progress=source_progress,
            on_start=source_start,
            connectors=connectors,
        )
        items = [item for result in results for item in result.items]
        calendar_deleted_ids: list[str] = []
        calendar_lookup_errors = 0
        for entry in connectors:
            bound = entry if isinstance(entry, AccountConnector) else None
            inner = bound.inner if bound else entry
            if isinstance(inner, OutlookCalendarConnector):
                ctx = FetchContext(window, identity.me, identity.chain, identity.chain_ids)
                with sync_retry_scope(entry.name):
                    deleted, refreshed, errors = _reconcile_calendar(
                        results,
                        items_repo,
                        inner,
                        bound.scoped_context(ctx) if bound else ctx,
                        bound,
                    )
                calendar_deleted_ids.extend(deleted)
                items.extend(refreshed)
                calendar_lookup_errors += errors
        fetch_span.items_in = len(results)
        fetch_span.items_out = len(items)
        # Per-source counts are in `source_status` too, but carrying them here
        # means one read answers "where did the time go" without a join -- and
        # this is the stage that is usually the longest.
        fetch_span.detail["sources"] = {r.source: _source_detail(r) for r in results}
        if any(not r.ok and r.outcome is not Outcome.SKIPPED for r in results):
            fetch_span.outcome = "degraded"
    failed_count = sum(1 for r in results if r.outcome is Outcome.FAILED)
    log_line(
        f"fetch done: {len(items):,} items from {len(results)} sources"
        + (f", {failed_count} failed" if failed_count else "")
        + f" ({_seconds(fetch_span.duration_ms)})",
        level="warn" if failed_count else "info",
    )

    with stages.span(CLUSTER, items_in=len(items)) as cluster_span:
        write, clusters, merges = persist(
            items,
            items_repo,
            run_id=run_id,
            calendar_deleted_ids=calendar_deleted_ids,
            gmail_unread={key: flag for r in results for key, flag in r.gmail_unread.items()},
            additional_cursors=tuple(r.imap_cursor for r in results if r.imap_cursor),
        )
        cluster_span.items_out = clusters
        cluster_span.detail.update(
            inserted=write.inserted,
            updated=write.updated,
            merges=merges,
            calendar_deleted=len(calendar_deleted_ids),
            calendar_lookup_errors=calendar_lookup_errors,
        )
    log_line(
        f"grouped {len(items):,} items into {clusters:,} threads"
        f" ({_seconds(cluster_span.duration_ms)})"
    )

    # Extraction is optional so the deterministic half stays runnable and
    # verifiable on its own, with no model and no network.
    extraction = ExtractOutcome()
    tasks = TaskWrite()
    grouped = {}
    if tasks_repo is not None and items:
        grouped = _occurrence_clusters(_group_by_cluster(items, items_repo), tasks_repo)
        tasks_repo.link_thread_updates(grouped, run_id)
    if router is not None and tasks_repo is not None and grouped:
        extraction = extract_tasks(
            grouped,
            router,
            me=identity.me,
            stages=stages,
            notes_repo=NotesRepo(tasks_repo.conn),
            items_repo=items_repo,
        )
        tasks = tasks_repo.upsert_many(extraction.candidates, run_id=run_id)
        classify_span = next((s for s in stages.spans if s.name == CLASSIFY), None)
        if classify_span is not None:
            _log_stage_done(
                stages,
                CLASSIFY,
                f"triage done: {classify_span.items_in:,} threads, "
                f"{classify_span.items_out:,} need action",
            )
        _log_stage_done(
            stages,
            EXTRACT,
            f"extract done: {len(extraction.candidates):,} tasks, {tasks.created:,} new",
        )
    else:
        reason = "no router" if router is None else "nothing fetched"
        stages.skipped(CLASSIFY, reason=reason)
        stages.skipped(EXTRACT, reason=reason)

    # Projects (#22). After the store, so a failed association never costs a
    # task its save; over every due task, not only this run's, so a project
    # edited or deleted since the last sync is re-judged even on a quiet pass.
    from ..storage.stage_log import ASSOCIATE
    from .associate import associate_tasks

    if router is not None and tasks_repo is not None:
        associate_tasks(tasks_repo, router, run_id=run_id, stages=stages)
        _save_extracted_notes(NotesRepo(tasks_repo.conn), tasks_repo, extraction.candidates)
    else:
        stages.skipped(ASSOCIATE, reason="no router" if router is None else "no task store")

    # After extraction, so a pull request that only just became a task is
    # reviewed on the same pass that created it -- the whole point of the
    # tighter cadence is that a review request landing at 9am does not wait
    # for tomorrow. Over *every* open review task rather than only the ones
    # touched this run, for the same reason the ranking pass is unbounded:
    # otherwise nothing that already existed when this shipped would ever get
    # a first review.
    reviews = ReviewOutcome()
    if review and router is not None and reviews_repo is not None:
        reviews = review_pull_requests(
            reviews_repo, router, run_id=run_id, github=github, stages=stages
        )
        if reviews.considered:
            _log_stage_done(
                stages,
                REVIEW,
                f"code review done: {reviews.reviewed} reviewed, {reviews.unchanged} unchanged",
            )
    elif not review:
        stages.skipped(REVIEW, reason="turned off")
    else:
        # Distinguished because the remedies differ and a run that skipped
        # this will be looked at. `extract=False` is the index-only pass and
        # legitimately has no router; no store is a caller wiring it up wrong.
        stages.skipped(REVIEW, reason="no router" if router is None else "no review store")

    ranked_count, narrative, by_model = 0, "", False
    if tasks_repo is not None:
        failed = tuple(r.source for r in results if not r.ok)
        ranked_count, narrative, by_model = rank_and_compose(
            tasks_repo,
            router,
            run_id=run_id,
            window=window,
            failed_sources=failed,
            stages=stages,
            narrate=narrate,
        )
        _log_stage_done(stages, RANK, f"ranked {ranked_count:,} tasks")
        _log_stage_done(
            stages,
            NARRATE,
            "briefing written" if by_model else "briefing: used the plain summary",
        )

    # A briefing row is not just an artefact to read -- it is what
    # `is_briefing_due` reads to decide today is handled, so writing one is
    # what stops the wake-check trying again. That makes "did this pass have
    # anything to say" a correctness question, not a cosmetic one.
    #
    # Measured on a real fresh install: the logon task started the service
    # before the user had signed in to anything, catch-up fired, every source
    # was unauthenticated, and the pass failed in **15 milliseconds** having
    # fetched nothing -- and still wrote a briefing, because narrate's
    # deterministic fallback is non-empty even for zero tasks. `is_briefing_due`
    # then answered False for the rest of the day, so the ten-minute wake-check
    # correctly declined to retry a briefing that had never actually happened.
    # Only the thirty-minute task-refresh rescued it; without that the install
    # would have sat empty until 7am the next morning.
    #
    # `ok` (succeeded or partial), NOT `contributed` (returned items). A quiet
    # Sunday where every source answers cleanly with nothing new *is* a
    # briefing, and keying on item count would suppress it and leave the
    # wake-check retrying all day. What is not a briefing is a pass where no
    # source managed to answer at all -- which is exactly the fresh-install
    # case above, where every source was unconfigured or unauthenticated and
    # so reported `SKIPPED`/`FAILED`, neither of which is `ok`.
    anyone_answered = any(r.ok for r in results)
    if runs_repo is not None and narrative and anyone_answered:
        runs_repo.save_briefing(
            run_id,
            narrative=narrative,
            task_keys=[r["task_key"] for r in tasks_repo.open_tasks(limit=100)]
            if tasks_repo is not None
            else [],
            local_date=window.end.astimezone().strftime("%Y-%m-%d"),
            status={r.source: r.outcome.value for r in results},
        )
    elif narrative and not anyone_answered:
        emit("briefing.not_saved", run_id=run_id, reason="no source contributed")

    # The stages, not just the sources: a run whose every model stage skipped
    # for want of a Lemonade fetched perfectly and did none of the work the
    # fetch was for. See `run_outcome`.
    outcome = run_outcome(results, stages.spans)
    latency_ms = int((time.monotonic() - started) * 1000)
    if runs_repo is not None:
        for result in results:
            runs_repo.record_source(run_id, result)
        runs_repo.finish(run_id, outcome=outcome, latency_ms=latency_ms)
    if stages_repo is not None:
        # Unthrottled: this is the snapshot the UI holds through indexing.
        stages.publish(force=True)
        # Beside `finish`, inside the same transaction, so a run and its stage
        # breakdown commit together -- a run with half its stages would be a
        # worse record than one with none. Never raises.
        stages.flush(stages_repo, run_id=run_id)

    emit(
        "collect.done",
        run_id=run_id,
        sources=len(results),
        items=len(items),
        inserted=write.inserted,
        updated=write.updated,
        clusters=clusters,
        outcome=outcome,
    )
    return CollectResult(
        run_id=run_id,
        window=window,
        results=tuple(results),
        write=write,
        clusters=clusters,
        merges=merges,
        identity=next(iter(identities.values())) if len(identities) == 1 else identity,
        tasks=tasks,
        reviews=reviews,
        extracted=len(extraction.candidates),
        skipped_impersonal=extraction.skipped_impersonal,
        skipped_digest=extraction.skipped_digest,
        gated=extraction.gated,
        ranked=ranked_count,
        briefing=narrative,
        briefing_by_model=by_model,
        outcome=outcome,
        latency_ms=latency_ms,
        windows=windows,
    )
