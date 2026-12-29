# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The HTTP contract, in one place.

Two people work against this boundary in parallel, so it exists as an artifact
rather than as whatever the handlers happen to return today. Every model here
becomes a named schema in ``openapi.json``, which is committed, diffed by a
test, and compiled into ``desktop/src/lib/schema.d.ts``. Changing a field is
therefore a reviewable line in a pull request rather than a silent event that
surfaces as a runtime error in somebody else's branch.

**These are narrower than the tables on purpose.** Several handlers used to
return ``dict(row)`` straight from SQLite, so ``GET /tasks`` sent all 27
columns of ``tasks`` and a migration quietly changed the wire format. The
field sets below come from what the UI actually consumes -- verified against
``desktop/src/lib/types.ts``, which declared 18 of those 27, with none of the
other nine appearing anywhere in ``desktop/src``. Adding a column to a table
no longer changes the API; adding it here is a decision.

Names match the TypeScript interfaces exactly, so the generated aliases are
one-to-one and there is no translation layer to get wrong.

``response_model`` also buys runtime validation: a handler that stops
returning a declared field fails in our tests instead of in the UI.
"""

from __future__ import annotations

from datetime import date
from typing import Any, Literal

from pydantic import BaseModel, Field, SecretStr

from ..connectors.base import AuthState

# Auth and connector sign-in -----------------------------------------------

# Which stored credential a source signs in with. Three sources share
# "graph", which is why the sign-in wizard is keyed on this rather than on
# `source`.
CredentialKind = Literal["graph", "github", "jira", "gmail", "none"]


class ConnectorAuth(BaseModel):
    """One row of ``GET /auth/status``: a source and what it says about itself.

    Named ``ConnectorAuth`` rather than ``AuthStatus`` on purpose.
    ``connectors.base.AuthStatus`` is a frozen dataclass with the same five
    fields, and the route needs both -- a same-name collision in the one
    module that imports each. The frontend would have fared worse: it already
    carries ``SourceState``, which means *fetch* health rather than auth.

    ``state`` reuses ``AuthState`` instead of re-declaring a ``Literal``, so a
    new member cannot be added to one and forgotten in the other.
    """

    source: str
    state: AuthState
    account: str | None
    detail: str | None
    remedy: str | None
    credential: CredentialKind


class GraphStartRequest(BaseModel):
    """Whether to issue a code even though a token already exists.

    Default ``False``, and that default is load-bearing: a bare
    ``POST /auth/graph/start`` while signed in answers ``{"already": true}``
    and mints nothing, which is an acceptance criterion of its own and is
    pinned by a test. Without the opt-in, though, re-running onboarding to
    switch account or repair a broken token is a dead end -- the screen says
    "connected" and offers no way through.

    Forcing is safe to abandon. ``GraphAuth.start`` writes exactly one thing,
    the device-code blob, and the stored token is only ever replaced by
    ``_persist_token`` on a *successful* poll. So a user who starts a
    re-connect and walks away is still signed in as whoever they were.
    """

    force: bool = False


class GraphStart(BaseModel):
    """What the user must do to finish a Microsoft sign-in.

    The only model in this file whose nullable fields carry defaults, and the
    reason is the one ``TaskRow.context`` documents: these really can be
    absent. When the user is already signed in the route answers
    ``{"already": true}`` and nothing else -- there is no code to show, and
    sending ``user_code: null`` would invite the UI to render an empty one.

    ``device_code`` is deliberately not here and must never be added: it is
    the flow's bearer-equivalent, and ``pending_code()`` returns it raw.
    """

    already: bool
    user_code: str | None = None
    verification_url: str | None = None
    expires_in: int | None = None
    # AAD's own minimum poll cadence, typically 5s. Returned because the
    # client is what sets the rate: a UI polling faster than this makes the
    # token endpoint answer `slow_down` on essentially every call, and the
    # sign-in never completes while looking perfectly healthy.
    interval: float | None = None
    message: str | None = None


class GraphFinish(BaseModel):
    upn: str | None
    # A count, not the list. The UI says "N scopes granted"; the names are a
    # terminal's business.
    scopes: int


class GraphHealth(BaseModel):
    """Whether the Microsoft session still works, answered on its own.

    Deliberately not ``GET /auth/status`` narrowed to Graph. That route checks
    five of six connectors over the network, serially -- GitHub alone is ~127s
    worst case -- and its Teams row rotates the Graph refresh token on every
    call. This answers only the question the desktop app's expiry trigger
    asks, behind a cache of its own, so it is cheap enough to poll.

    **One field, and it carries no free text on purpose.** ``_refresh()``
    embeds AAD's raw ``response.text[:200]`` in its ``AuthError`` and
    ``_refused()`` forwards ``str(exc)`` verbatim, so a body built from the
    exception would forward upstream text into the UI. There is nothing here
    for it to travel in.

    ``state`` reuses ``AuthState`` rather than re-declaring a ``Literal``, for
    the reason ``ConnectorAuth`` gives: a new member cannot be added to one
    and forgotten in the other. ``UNREACHABLE`` was added there rather than
    forked into a second vocabulary here.
    """

    state: AuthState


class GitHubCredential(BaseModel):
    """A pasted GitHub token.

    A bare ``str`` with **no** constraints, and that is load-bearing rather
    than lazy. Pydantic v2 puts the offending value verbatim into ``input`` on
    a validation error, so any ``min_length``, ``pattern`` or
    ``strip_whitespace`` here turns a 422 into a response body containing the
    whole credential. Emptiness is checked in the domain layer instead, where
    the answer is a fingerprint rather than an echo.
    """

    token: str


class JiraCredential(BaseModel):
    """A Jira credential, in either of the two shapes a server can want.

    ``email`` + ``token`` is Atlassian Cloud, which is the default endpoint.
    The client sends the two parts and the **backend** assembles HTTP Basic --
    a UI that base64s a credential itself has the assembled header sitting in
    a JS string, and makes what the user pasted differ from what is sent.

    ``value`` is a whole ``Authorization`` header value, scheme included, for
    anyone pointed at an on-prem server by ``url``. Kept rather than replaced:
    dropping it would have regressed those users to fix Cloud ones.

    Every field is a bare ``str`` with no constraints, for the same reason as
    ``GitHubCredential`` -- Pydantic v2 echoes the offending value in ``input``
    on a validation error, so a ``min_length`` here is a credential in a 422.
    Which combination is meaningful is decided in the domain layer, where the
    answer is a fingerprint rather than an echo.
    """

    value: str = ""
    email: str = ""
    token: str = ""
    url: str = ""


class GatewayCredential(BaseModel):
    """A pasted subscription key, identified by the key's own name.

    A bare ``str`` with no constraints -- same reasoning as ``GitHubCredential``:
    Pydantic v2 echoes a rejected value verbatim into ``input``, so any
    ``min_length`` or ``pattern`` here would put the key in a 422 body.

    ``name`` is a **key name, not a provider** (``models.provider.KEY_NAME``),
    empty meaning this install's first. That is the correction this field
    carries: it used to be ``provider``, which asserted one key per provider
    and left the AMD gateway's single subscription key stored against
    ``amdoai`` alone while ``amdonprem`` registered with nothing.
    """

    key: str
    name: str = ""


class GatewayForget(BaseModel):
    """Which stored key to delete, by key name -- see ``GatewayCredential``.

    Its own body rather than a query parameter: the credential routes already
    take a body for everything else, and ``name`` alone is not a secret, but
    keeping the shape consistent means one fewer thing to remember across
    this file.
    """

    name: str = ""


class GatewayProvider(BaseModel):
    """One provider's key, as the three states the onboarding screen renders.

    ``env`` and ``stored`` and ``none`` -- not independent booleans -- for the
    same reason ``Verdict`` is an enum rather than two flags: the precedence
    is ``env`` > ``stored`` > ``none``, strict, and a boolean pair would admit
    a combination ("env set AND stored") that this screen must never render as
    two sets of controls at once. ``length``/``sha256_12`` are populated only
    when ``source == "stored"`` -- there is nothing to fingerprint in the
    other two states, and leaving them at their defaults says so without a
    second field.

    ``source == "stored"`` means **the key named by ``key_name`` covers this
    provider**, which may be a key another provider also uses. It does not
    mean this provider has an entry of its own -- it no longer can.
    """

    provider: str  # "amdoai", "amdonprem"
    # The registry name, for every provider including the default -- the same
    # string Lemonade answers to. Deliberately not a friendlier name for the
    # default: the screen's own heading already reads "LLM gateway", so one
    # did nothing but repeat the heading while its sibling block showed a
    # registry name, and two blocks labelled in two vocabularies read as two
    # different kinds of thing.
    label: str
    env_var: str  # "LEMONADE_AMDOAI_API_KEY"
    #: Which key this provider uses (``models.provider.KEY_NAME``). Two
    #: providers reporting the same value share one credential, which is what
    #: lets the onboarding screen draw one paste box for both.
    key_name: str = ""
    source: Literal["env", "stored", "none"]
    length: int = 0
    sha256_12: str = ""


class GatewayKey(BaseModel):
    """One credential the user pastes, and every provider it serves.

    The unit the onboarding screen renders a paste box for. Keyed on the
    credential rather than the provider because two providers can share one --
    ``amdoai`` and ``amdonprem`` are two surfaces of the same AMD gateway
    behind the same subscription key -- and a box per provider asked for that
    key twice, which is how one of them ended up with no key at all.

    ``providers`` carries each one's own row, because an environment variable
    is still per provider: one of these can be pinned by ``LEMONADE_X_API_KEY``
    while its sibling runs on the stored key, and the screen has to be able to
    say so without hiding the box the sibling still needs.
    """

    name: str  # "amd-gateway"
    label: str  # "AMD gateway key"
    #: Whether anything is stored under this name. Only two states, unlike
    #: ``GatewayProvider.source``: an environment variable belongs to a
    #: provider, not to a stored credential, so it cannot be an answer here.
    source: Literal["stored", "none"]
    length: int = 0
    sha256_12: str = ""
    providers: list[GatewayProvider]


class GatewayHealth(BaseModel):
    """Whether every onboarded provider's key is in a state cloud calls can use.

    Not the same question as ``Registration.usable`` in ``models/provider.py``
    -- that asks Lemonade "did a call just discover models", which is a
    network round trip this route deliberately avoids (see
    ``routes/auth.py: _gateway_health``). This asks the cheaper question a
    polled route can afford: for each provider, is there a key anywhere that
    could work, and is there a Lemonade to hand it to.

    ``needs_key`` means a provider serving an assigned cloud job lacks a key.
    With all required credentials present (including fully local routing),
    ``state`` is ``ok`` when Lemonade is reachable and ``unreachable`` otherwise.

    **Both views of the same rows, deliberately.** ``providers`` is the flat
    per-provider list the Settings account list renders among GitHub, Jira and
    Mail; ``keys`` groups those same rows under the credential each one uses,
    which is what the onboarding screen needs to draw one paste box per key.
    Derived together in one pass so they cannot disagree.
    """

    state: Literal["ok", "needs_key", "unreachable"]
    providers: list[GatewayProvider]
    keys: list[GatewayKey] = []
    recovery_connection_id: str | None = None


class GmailCredential(BaseModel):
    email: str = Field(max_length=254)
    app_password: SecretStr = Field(max_length=64)


class GmailConnected(BaseModel):
    ok: Literal[True]


class CredentialStored(BaseModel):
    """The outcome of saving a pasted credential.

    Never carries the value -- ``length`` and ``sha256_12`` are what a user
    needs to tell two pastes apart, and are what the CLI has always printed.

    ``account`` being null on a ``stored: true`` already says "saved, but we
    could not check it", so there is no separate ``verified`` flag: as
    independent booleans ``stored``/``verified`` admit ``stored=False,
    verified=True``, which is not a state this operation can be in.
    """

    credential: Literal["github", "jira", "gateway"]
    stored: bool
    length: int
    sha256_12: str
    # The GitHub login, or the Jira endpoint. Null means the check call could
    # not be made at all -- not that it failed, which is a 400.
    account: str | None
    # The Jira MCP endpoint the credential was checked against; null for
    # GitHub, which has only the one.
    url: str | None
    detail: str | None


# Tasks, briefings and their parts ----------------------------------------

TaskStatus = Literal["open", "done", "dismissed", "likely_done"]
EvidenceRole = Literal["primary", "supporting"]


class TaskContext(BaseModel):
    """Where a task came from: the single most relevant item behind it.

    Attached to list rows because a title alone is not identifying -- three
    separate threads legitimately produce three "Respond to Jeremy's message"
    tasks, and only the source and the snippet tell them apart.
    """

    source: str
    title: str
    author: str
    url: str
    snippet: str


class ChainMember(BaseModel):
    """The nearest person on a task's evidence who is in the reporting chain.

    ``relation`` rather than a bare distance, because 1 is manager *or* direct
    report and 2 is skip-manager *or* peer -- the number cannot disambiguate.
    """

    name: str
    relation: str
    distance: int
    phrase: str


class TaskRow(BaseModel):
    task_key: str
    #: Short permanent handle for talking about this task. It has no project meaning.
    handle: str | None = None
    cluster_key: str
    intent: str
    title: str
    detail: str
    priority: int
    due_at: str | None
    rank_rationale: str
    rank_baseline: int | None = None
    rank_penalty: int = 0
    agent_priority: int
    status: TaskStatus
    completed_at: str | None
    # SQLite has no boolean; these are 0/1 and the UI reads them as numbers.
    suppressed: int
    title_locked: int
    detail_locked: int
    priority_locked: int
    due_locked: int
    last_evidence_at: str
    #: Earliest valid creation time among this task's linked source items.
    #: Missing or malformed source timestamps stay unknown rather than being
    #: replaced with a sync, update, schedule, or task timestamp.
    first_seen_at: str | None = None
    # The genuinely optional fields in this module. Every other field is
    # required-but-nullable, because a response model describes what the
    # server always sends and a Pydantic default would render as `field?:` in
    # TypeScript -- "may be absent", which is not true and would push an
    # `undefined` check onto every consumer. `context` and the list-only
    # fields below can be absent from a bare `dict(row)` returned by a mutation.
    context: TaskContext | None = None
    #: 0/1, as SQLite returns it. Whether a code review has been written for
    #: this task -- not the review, which is on `TaskDetail`. It is here so the
    #: list can mark the rows that have one: a review the user has to expand
    #: rows at random to discover is one they will never look at.
    has_review: int = 0
    #: The project this task is part of; null is shown as "Unfiled".
    project_key: str | None = None
    #: Whether the user chose the project, so the model leaves it alone.
    project_locked: bool = False


class TaskEnvelope(BaseModel):
    """What a mutation answers with. Shared by status, edit and unlock."""

    task: TaskRow


class Evidence(BaseModel):
    item_key: str
    source: str
    title: str
    author: str
    url: str
    # Only calendar items carry `occurs_at`; everything else keeps its
    # timestamp in `created_at`, and the route falls back so a Teams message
    # is not dated null. See search.base.Hit.when for the same reasoning.
    occurs_at: str | None
    role: EvidenceRole
    excerpt: str


class TaskHistoryEntry(BaseModel):
    field: str
    # Both nullable in the table, and `old_value` is null on 117 of 178 real
    # rows -- a field set for the first time has no previous value. The
    # hand-written TypeScript declared both as plain `string`, which was
    # simply wrong and went unnoticed because nothing type-checks a response
    # at runtime. Now something does.
    old_value: str | None
    new_value: str | None
    actor: str
    at: str


class TaskReview(BaseModel):
    """The pipeline's own review of the pull request behind a review task.

    Only ever present on a task whose evidence is a GitHub pull request --
    "review this document" from a mail has nothing to fetch, so the field is
    `null` there rather than an empty review, which would read as a failure.
    """

    repo: str
    number: int
    url: str
    #: Markdown. Rendered through the UI's `Markdown` component, never as HTML.
    review_md: str
    model: str
    files: int
    #: Changed files too large for the prompt's budget. Non-zero means this
    #: review is of *part* of the change, and the UI says so -- a partial
    #: review presented as a whole one is the failure worth avoiding here.
    files_omitted: int
    additions: int
    deletions: int
    #: When this pull request was first reviewed, and when the review was last
    #: rewritten. They differ only when the code itself changed, since an
    #: unchanged diff never earns a new review.
    created_at: str
    updated_at: str


class TaskNote(BaseModel):
    id: int
    scope: Literal["personal", "project", "task"]
    topic: str
    content: str
    source_ref: str
    source_at: str
    updated_at: str


class TaskNoteCreate(BaseModel):
    content: str


class TaskNoteUpdate(BaseModel):
    """A user correction to one note returned by ``GET /tasks/{task_key}``."""

    id: int
    content: str
    #: Optimistic concurrency token from the displayed note.
    updated_at: str


class TaskDetail(BaseModel):
    task: TaskRow
    evidence: list[Evidence]
    history: list[TaskHistoryEntry]
    # Open-ended on purpose: signals are computed per connector and the set
    # grows. Pinning it here would make every new signal a contract change.
    signals: dict[str, Any]
    chain: ChainMember | None
    #: `null` for every task that is not a GitHub pull request review, and for
    #: one that is but has not been through a review pass yet.
    review: TaskReview | None = None
    #: Current personal, project and task notes relevant to this task.
    notes: list[TaskNote] = Field(default_factory=list)


class Briefing(BaseModel):
    briefing_id: str
    run_id: str
    date: str
    headline: str
    narrative: str
    sources: dict[str, Any]
    tasks: list[TaskRow]


# Calendar and approvals ---------------------------------------------------


class ProposalPreview(BaseModel):
    """The approval surface. Everything in it came from validated arguments."""

    action: str
    headline: str
    # Label/value pairs, rendered as a table. A list rather than a mapping
    # because order is meaningful and labels are not guaranteed unique.
    lines: list[list[str]]
    notifies: list[str]
    warnings: list[str]


ProposalStatus = Literal[
    "pending", "approved", "rejected", "edited", "applied", "failed", "expired"
]


class Proposal(BaseModel):
    proposal_id: str
    thread_id: str
    batch_id: str
    action: str
    status: ProposalStatus
    preview: ProposalPreview
    text: str
    created_at: str
    decided_at: str | None
    applied_at: str | None
    expires_at: str
    graph_event_id: str | None
    result: dict[str, Any] | None


class CalendarEvent(BaseModel):
    handle: str
    project_name: str | None = None
    project_id: str | None = None
    event_id: str
    subject: str
    starts_at: str
    ends_at: str | None
    location: str
    attendees: list[str]
    is_all_day: bool
    you_organize_it: bool
    in_briefing_window: bool
    is_cancelled: bool
    conflicts_with: list[str]


class ProposalCreated(BaseModel):
    """A freshly proposed change. Nothing has been written to the calendar."""

    proposal_id: str
    status: ProposalStatus
    preview: ProposalPreview
    text: str


# Chat ---------------------------------------------------------------------


class ChatProposal(BaseModel):
    proposal_id: str
    action: str
    preview: ProposalPreview
    text: str


class ChatReply(BaseModel):
    thread_id: str
    text: str
    tools_used: list[str]
    model: str
    # Always true under direct dispatch (see models/router.py) -- kept rather
    # than removed because the UI still reads it, and a field that can only
    # ever be true is a smaller change than teaching every reader it is gone.
    routed_correctly: bool
    needs_approval: bool
    proposals: list[ChatProposal]
    # When the reply was written, UTC ISO-8601 with a trailing Z. Carried on
    # the live reply so the desktop's stream can sort this turn against the
    # sync runs beside it without refetching the whole thread -- the client's
    # own clock would drift against the server's, and the two are compared
    # directly.
    at: str
    web_search_status: Literal["completed", "unavailable"] | None = None


class ChatSession(BaseModel):
    """A named conversation in the list. Carries no transcript.

    `title` is empty until the first turn names it, and empty means
    "unnamed" rather than "called nothing" -- the client renders its own
    placeholder. Storing one here would make a placeholder indistinguishable
    from a title the user actually chose.

    `task_key` is the task the chat is about: set when the chat is created
    for that task (`POST /chat/sessions` with `task_key`), never changed
    afterwards, null for a chat about no task. A task has at most one chat.
    It is the session's record, not the task's -- the star in the task list
    stays client view-state.
    """

    thread_id: str
    title: str
    title_locked: bool
    created_at: str
    updated_at: str
    task_key: str | None


class ChatTurn(BaseModel):
    """One bubble of a replayed conversation.

    Deliberately not the same shape as `ChatReply`: a replayed turn has no
    routing verdict to report. `model`/`routed_correctly` are a fact about a
    request that has already happened and is not recorded per message, so
    inventing values for them here would make a reloaded chat claim its
    answers were correctly routed without having checked.
    """

    role: Literal["user", "assistant"]
    text: str
    tools_used: list[str]
    # When it was said, UTC ISO-8601 with a trailing Z -- or `null` for a
    # message written before the app recorded one. `null` is not a bug and not
    # a default: the time was never captured, and there is no backfill that
    # could recover it. The client shows no time rather than a guessed one.
    at: str | None = None
    web_search_status: Literal["completed", "unavailable"] | None = None


class ChatSessionDetail(BaseModel):
    """A conversation, reopened.

    `pending_proposals` is attached to the session rather than to a turn on
    purpose. A proposal knows the thread it came from but not the message,
    and what matters when reopening a chat is what is still waiting on the
    user -- not which paragraph asked for it.
    """

    session: ChatSession
    turns: list[ChatTurn]
    pending_proposals: list[ChatProposal]


class ChatSessionDeleted(BaseModel):
    deleted: bool


# Scopes -------------------------------------------------------------------


class ScopeRow(BaseModel):
    source: str
    kind: str
    value: str
    label: str
    enabled: bool
    # REAL in the schema and genuinely fractional in practice -- live data
    # holds 1.5. Declaring this `int` passed every test (all fixtures use
    # whole numbers) and 500'd on the real database the first time the route
    # was called; TypeScript's `number` had been quietly covering for it.
    weight: float


class ScopeRemoved(BaseModel):
    removed: bool


class ScopeToggled(BaseModel):
    enabled: bool


# Projects -----------------------------------------------------------------


class ProjectRow(BaseModel):
    project_key: str
    name: str
    #: Configurable project label, independent of task handles and stable on rename.
    code: str
    handle: str
    instructions: str
    #: True for Administrative, which cannot be renamed, re-instructed or deleted.
    is_default: bool
    #: Precedence among the user's projects, 1 = highest. Administrative always
    #: ranks after them, whatever this holds.
    position: int
    open_task_count: int
    created_at: str
    updated_at: str


class ProjectReorder(BaseModel):
    #: Every user project's key, highest precedence first. Not Administrative.
    project_keys: list[str]


class ProjectsResponse(BaseModel):
    projects: list[ProjectRow]
    #: Open tasks with no project, shown under "Unfiled".
    other_open_task_count: int


class ProjectCreate(BaseModel):
    name: str
    instructions: str = ""
    code: str | None = None


class ProjectUpdate(BaseModel):
    name: str
    instructions: str = ""
    #: Omit to preserve the existing code when the project is renamed.
    code: str | None = None


class ProjectDeleteResponse(BaseModel):
    project_key: str
    tasks_affected: int


# Models -------------------------------------------------------------------


class RouteUse(BaseModel):
    """What actually served a tag last time one ran.

    ``matched_rule``/``default_used``/``routed_correctly`` are historical:
    they described a routing decision that a Lemonade policy made, back when
    one existed to make it. Direct dispatch means a call either reaches the
    named model or fails outright, so these are always ``"direct"`` /
    ``False`` / ``True`` for anything recorded from here on -- true facts, not
    placeholders, just no longer facts *about a decision*.
    """

    route_to: str
    matched_rule: str
    default_used: bool
    routed_correctly: bool
    at: str


class ModelAssignment(BaseModel):
    tag: str
    model: str
    # The registry name this tag actually dispatches to -- namespaced for a
    # cloud model (``amdoai.gpt-6-sol``). Direct dispatch means this is simply
    # what the next call for this tag will name; there is no separate
    # "installed" value it could disagree with anymore (see
    # ``api/routes/models.py``).
    target: str
    placement: Literal["local", "cloud"]
    # Physical location is richer than placement. Cloud placement can point
    # at a declared on-prem gateway route; unknown providers remain cloud.
    # Older API producers did not attach physical location. Keep that
    # absence distinct from a proven local model so clients can retain their
    # established placement fallback during an upgrade.
    location: Literal["local", "cloud", "onprem"] | None = None
    last_used: RouteUse | None
    # Whether a stored choice exists for this tag, i.e. whether
    # ``DELETE /models/{tag}`` would change anything. True also for a stored
    # row ``hydrate`` refused (issue #71) -- the tag already runs on the build
    # default then, and the reset is what clears the dead row.
    overridden: bool = False
    source: Literal["build", "deployment", "override"] = "build"
    error: str | None = None
    # A one-time browser import keeps old names until the normal assignment
    # path can validate them. The active target stays fail-safe meanwhile.
    pending_model: str | None = None

class AvailableModel(BaseModel):
    """A model a tag could be moved to, as opposed to one already assigned.

    This exists because ``assignments`` cannot answer the question. It holds
    one row per tag, so the model names in it are exactly the ones config
    already chose -- a picker built from it can only ever offer what is
    already picked. Six tags on two models produced a two-item dropdown while
    Lemonade held eight models.

    ``model`` is the registry name, namespaced by the provider for a cloud
    model (``amdoai.gpt-6-sol``). That is deliberately the same string as
    ``ModelAssignment.target`` and the same one a router rule routes to, so
    the picker can compare its options against the current assignment and
    send back exactly what it displayed.

    ``recipe`` is Lemonade's word for how a model is executed -- ``llamacpp``,
    ``flm``, or ``cloud`` for one reached through a gateway; it is empty only
    for a model config knows about and the catalogue did not list.
    ``downloaded`` is always true for cloud, which has nothing to download.
    """

    model: str
    placement: Literal["local", "cloud"]
    location: Literal["local", "cloud", "onprem"] | None = None
    recipe: str
    downloaded: bool


class ModelAssignmentRequest(BaseModel):
    """Which model a task type should use from now on.

    One field, and it is a registry name rather than a bare model name --
    ``amdoai.gpt-6-sol``, not ``gpt-6-sol``. The bare name is ambiguous: the
    same model can be served by more than one provider registration on one
    Lemonade, with different base URLs, different keys and -- the part that
    matters -- different wire formats, only one of which the router can
    dispatch to. It is the value ``AvailableModel.model`` carries, so the
    picker sends back the row it drew.
    """

    model: str


class ModelProfileRequest(BaseModel):
    """The server-owned profile that schedules and dispatches work."""

    profile: Literal["private", "balanced", "turbo"]


class ModelProfileImportRequest(BaseModel):
    """One-time transfer of the prior browser-only profile preferences."""

    selected: Literal["private", "balanced", "turbo"]
    overrides: dict[str, dict[str, str]] = Field(default_factory=dict)


class RoutingStatus(BaseModel):
    selected: Literal["private", "balanced", "turbo"]
    default_profile: Literal["private", "balanced", "turbo"]
    browser_imported: bool


class ModelStatus(BaseModel):
    cloud_provider: str
    assignments: list[ModelAssignment]
    # Empty when Lemonade could not be asked -- which is not the same as
    # "there are none", and the UI is expected to fall back rather than
    # present an empty picker as the truth.
    available: list[AvailableModel]
    routing: RoutingStatus | None = None


# System -------------------------------------------------------------------


class SupportLogExport(BaseModel):
    path: str


class Health(BaseModel):
    """Liveness only. Deliberately says nothing about the user's data."""

    status: str
    version: str


class IndexState(BaseModel):
    """Vector coverage for the configured embedding model."""

    embedded: int
    total: int
    model: str
    batch_limit: int | None = None
    on_sync: bool = True


class ServiceStatus(BaseModel):
    running_as: str | None = None
    version: str
    timezone: str
    briefing_hour: int
    scheduler_running: bool
    # Whether a pass is under way *now*. Distinct from `scheduler_running`,
    # which is only whether the 7am job is armed. This is what lets a window
    # opened mid-run render the Resync button correctly: the event stream has
    # no history for a fresh mount to replay.
    sync_running: bool
    next_briefing: str
    briefing_due: bool
    #: Whether the user has started a sync. False only on a fresh install,
    #: where no scheduled job syncs until they do.
    first_sync_started: bool
    counts: dict[str, int]
    #: ``{embedded, total, model}`` -- how much of the store has a current
    #: vector. The UI reads it to say that answers are partial while a first
    #: install catches up, which is a wait that spans several syncs and so
    #: cannot be told from the event stream.
    index: IndexState


class AccountSyncResult(BaseModel):
    account_id: str
    items: int
    failed: tuple[str, ...]


class SyncStarted(BaseModel):
    started: bool
    detail: str


class SourceState(BaseModel):
    source: str
    enabled: int = 1
    last_attempt_at: str | None
    last_successful_run_at: str | None
    last_successful_run_id: str | None
    consecutive_failures: int
    last_error: str | None


class SourcesStatus(BaseModel):
    timezone: str
    briefing_hour: int
    sources: list[SourceState]


class RunRow(BaseModel):
    """One pass over the sources. Nullability matches the table: a run in
    flight has no `finished_at`, `outcome` or `latency_ms` yet, but its window
    was fixed before it started."""

    run_id: str
    trigger: str
    started_at: str
    finished_at: str | None
    outcome: str | None
    window_start: str
    window_end: str
    window_reason: str
    lookback_hours: int
    latency_ms: int | None
    # Rolled up from `token_usage` at the end of a run. Zero on every run
    # older than migration 008, which is when anything first wrote them --
    # so an empty history here means "not measured", not "free".
    cloud_input_tokens: int
    cloud_output_tokens: int
    # One column, so it necessarily carries input and output together. The
    # cloud pair is kept apart because that is the pair that costs money.
    local_tokens: int


# Stage timing -------------------------------------------------------------
#
# Where a run's time actually went. `runs.latency_ms` gives the total and
# `source_status.duration_ms` gives the fetch; everything the models do sat
# between the two and was never timed. These shapes are what make
# "which stage spent the four minutes, over how many items, on which model"
# answerable without the UI deriving it from an event dump.


class StageRow(BaseModel):
    """One stage of one activity.

    `duration_ms` is time *spent in* the stage, summed across every visit --
    not wall-clock elapsed across it. Those differ for `classify` and
    `extract`, which interleave over the same loop of clusters, and spent is
    the useful one: it is what the stage would cost if it ran alone. It also
    means a run's stage durations sum to roughly, not exactly, its
    `latency_ms` -- the difference is the deterministic work between stages.

    `model` is the dominant model, not the only one; `detail.models` carries
    the split when a stage used more than one, which happens when a tag falls
    through to `default_model` partway.

    `tag` and `model` are empty for a stage that calls no model, and that is
    the point rather than a gap: `fetch` and `cluster` spend wall-clock
    without spending tokens, and on a real sync `fetch` is often the longest.
    """

    stage: str
    seq: int
    started_at: str
    duration_ms: int
    items_in: int
    items_out: int
    tag: str
    model: str
    placement: str
    calls: int
    input_tokens: int
    cached_input_tokens: int
    output_tokens: int
    default_used: bool
    outcome: str
    error: str
    detail: dict[str, Any] = Field(default_factory=dict)


class Activity(BaseModel):
    """One sync run or one chat turn, with its stages.

    `kind` distinguishes them because they are genuinely different shapes: a
    sync is seven stages under a `run_id`, a chat turn is one stage under a
    `thread_id`. `id` is unique within a kind; for chat it identifies the
    *turn*, not the conversation, which is what `thread_id` is for.
    """

    kind: str
    id: str
    thread_id: str
    started_at: str
    duration_ms: int
    stages: list[StageRow]


class SyncLogLine(BaseModel):
    """One line of a live sync's log.

    `seq` orders and de-duplicates lines arriving from both the stream and the
    poll; `ms` is time since the run started. `text` is already plain language
    ("jira: not connected"); `level` is `info`, `warn` or `error`.
    """

    seq: int
    ms: int
    level: str
    text: str


class SyncProgress(BaseModel):
    """The in-flight sync's latest stage snapshot, plus its live log.

    The `sync.progress` event carries the same payload without `log` -- new
    lines arrive as `sync.log` deltas instead. This endpoint carries the whole
    log (up to the newest 500 lines, `log_dropped` counting any before them),
    so a window opened mid-run catches up. Never persisted.
    """

    run_id: str
    started_at: str
    stages: list[StageRow]
    log: list[SyncLogLine] = Field(default_factory=list)
    log_dropped: int = 0


class RunDetail(BaseModel):
    """A run's own row plus its stage breakdown.

    `stages` is empty for any run older than migration 009, and for one still
    in flight. Empty means "not measured", not "instant" -- the same honesty
    `RunRow`'s zero token columns already carry.
    """

    run: RunRow
    stages: list[StageRow]
    totals: dict[str, int]


# Token usage --------------------------------------------------------------
#
# The PRD's last unmet line: "Record briefing latency and cloud token usage per
# briefing." Latency was already in `runs`; these are the shapes that make the
# other half readable.
#
# Everything below is built so a person can answer three questions -- what did
# today cost, which task types are expensive, and is anything anomalous --
# without the UI re-deriving any of them from an event dump. In particular
# nothing here emphasises output tokens, because on real traffic from this
# machine they are noise: one chat turn spent 260,046 input tokens to produce
# 616 output ones, about 420 in per 1 out. Context is the cost.


class UsageTotals(BaseModel):
    """Spend over some slice of the window.

    `units` and `calls` differ and both matter. A unit is one thing that was
    asked for -- a briefing stage, or a whole chat turn. `calls` is the number
    of model round-trips behind those units, which for a chat turn is however
    many tool-calling rounds it took. One unit of 7 calls and 7 units of 1 call
    are completely different events and only the pair tells them apart.

    `cached_input_tokens` is reported beside `input_tokens`, never subtracted
    from it. It is best-effort: it is only populated when the upstream reports
    `prompt_tokens_details.cached_tokens`, so 0 means "not reported" at least
    as often as it means "nothing was cached". It is carried because it is
    large -- Lemonade's own log recorded 153,996 of 260,046 input tokens on one
    measured turn as cache reads -- and a view that silently treated 0 as
    "none cached" would overstate that turn's real cost by about 2.5x.
    """

    units: int
    calls: int
    input_tokens: int
    cached_input_tokens: int
    output_tokens: int


class UsageByTag(BaseModel):
    """Per task type -- the question the Lemonade usage log cannot answer.

    That log records the model and the backend but never the calling tag, and
    three tags share `gpt-6-sol` on this install while two share `Qwen3-8B`.
    This row exists because the router's own callback knows the tag.
    """

    tag: str
    placement: Literal["local", "cloud"]
    # Richer than placement, as in `ModelAssignment`: a gateway route can be on-prem.
    location: Literal["local", "cloud", "onprem"]
    units: int
    calls: int
    input_tokens: int
    cached_input_tokens: int
    output_tokens: int
    # Units whose spend landed on a model nobody assigned. Money spent on the
    # wrong model is worse than money spent, so it is counted separately
    # rather than folded into the totals.
    fell_through: int


class UsageDay(BaseModel):
    """One local day. Bucketed in the user's timezone, not in UTC.

    A 7am briefing in Los Angeles is 14:00Z, so UTC buckets would be right by
    accident here and wrong by a day for anyone east of Greenwich.
    """

    date: str
    cloud: UsageTotals
    onprem: UsageTotals
    local: UsageTotals


class UsageRun(BaseModel):
    """One briefing's spend, which is the PRD's literal ask.

    Read from the ledger rather than from the `runs` columns, so a run whose
    roll-up never happened still reports honestly. The cloud figures here match
    those columns, so they include on-prem gateway spend.
    """

    run_id: str
    trigger: str
    started_at: str
    outcome: str | None
    latency_ms: int | None
    cloud_input_tokens: int
    cloud_cached_input_tokens: int
    cloud_output_tokens: int
    local_tokens: int




class UsageModel(BaseModel):
    """One model's spend and speed, from Lemonade's own log.

    The companion to `UsageByTag`, and the two answer different questions.
    `by_tag` comes from our ledger and says what a *task type* cost; it cannot
    compare models, because several tags share one. This says what a *model*
    cost and how fast it was, which is the view that compares two providers --
    but it comes from the log, so it counts every client of that Lemonade, not
    only this app.

    `duration_ms_*` includes failed calls on purpose: a call that timed out
    after 30s is the most informative latency sample there is, and dropping it
    would hide the failure this view exists to show. Read it with
    `failed_calls`.

    `ttft_ms_*` and `tokens_per_second_*` carry a sample count because both
    fields are nullable upstream -- time-to-first-token is absent on
    non-streaming cloud calls -- so a median may rest on far fewer rows than
    `calls` suggests. `null` means nothing reported it, never zero.
    """

    model: str
    backend: str
    calls: int
    failed_calls: int
    input_tokens: int
    cached_input_tokens: int
    output_tokens: int
    duration_ms_median: int
    duration_ms_max: int
    ttft_ms_median: int | None
    ttft_ms_samples: int
    tokens_per_second_median: float | None
    tokens_per_second_samples: int


class UsageCrossCheck(BaseModel):
    """What Lemonade's own usage log says, independently of our ledger.

    Not a second opinion for its own sake. It sees three things the ledger
    structurally cannot: calls that failed before returning a body (the router
    raises, so no completion exists), embedding calls (which report no route
    and therefore no completion), and spend from any other client of the same
    Lemonade. It is also the only *verified* source of cache-read figures here.

    `available=False` carries a reason and must be rendered as "could not ask",
    never as agreement -- the same discipline as `ModelStatus.installed_known`.
    """

    available: bool
    detail: str
    cloud_calls: int
    cloud_failed_calls: int
    cloud_input_tokens: int
    cloud_cached_input_tokens: int
    cloud_output_tokens: int
    local_input_tokens: int
    # Never in the ledger by design: an embedding call has no route to trace.
    embedding_input_tokens: int
    # Positive means the log saw input tokens the ledger did not.
    cloud_input_token_delta: int


class CallMetric(BaseModel):
    """Observed calls of one kind and their summed invocation duration."""

    count: int = Field(ge=0)
    duration_ms: int = Field(ge=0)
    failed: int = Field(ge=0)

    def add(self, other: CallMetric) -> None:
        self.count += other.count
        self.duration_ms += other.duration_ms
        self.failed += other.failed


class CallMetrics(BaseModel):
    """Summed invocation times include overlapping work from parallel tools."""

    inference_calls: CallMetric
    tool_calls: CallMetric


class UsageReport(BaseModel):
    days: int
    since: str
    until: str
    timezone: str
    cloud: UsageTotals
    onprem: UsageTotals
    local: UsageTotals
    by_tag: list[UsageByTag]
    by_day: list[UsageDay]
    runs: list[UsageRun]
    by_model: list[UsageModel]
    cross_check: UsageCrossCheck
    call_metrics: CallMetrics | None = None


class UsageExport(BaseModel):
    """Seven local calendar days saved to Downloads. The end date is exclusive."""

    path: str
    week_start: date
    week_end: date = Field(description="Exclusive end of the displayed date range.")
    report_id: str


# Voice dictation -----------------------------------------------------------


class VoiceConfig(BaseModel):
    """The whole of the dictation configuration, every time.

    ``PUT`` returns this rather than an acknowledgement, so the settings view
    never has to merge a reply with what it already had -- and a field the
    server normalised is visible immediately instead of on the next read.
    """

    enabled: bool
    hotkey: str
    asr_model: str
    language: str
    # Fifth field, added after the issue's original acceptance criterion
    # fixed four. Deliberate: Lemonade's `whispercpp` default is `npu`, that
    # backend does not load here, and an option we do not name is an option
    # the server chooses for us. It is configuration rather than a constant
    # because the working value is machine-dependent -- the ROCm build is
    # `gfx1151`-specific.
    whispercpp_backend: str


class VoiceConfigPatch(BaseModel):
    """A partial update. Absent means "leave it", never "clear it".

    Separate from ``VoiceConfig`` because an optional-everything model would
    also accept an empty ``PUT`` as a valid full replacement, and the two
    requests mean different things.
    """

    enabled: bool | None = None
    hotkey: str | None = None
    asr_model: str | None = None
    language: str | None = None
    whispercpp_backend: str | None = None


class VoiceAsrModels(BaseModel):
    """What this Lemonade can transcribe with, and whether we are pointed at
    one of them.

    ``present`` is a field rather than an inference the settings view draws
    from ``configured in installed``, because the match is not string
    equality: a cloud row is namespaced by the provider that discovered it,
    so the configured bare name is a suffix there and the whole id locally.
    Two places deciding that independently is how they come to disagree.

    ``installed`` is also the only honest source for an ASR model picker.
    ``ModelStatus.available`` cannot serve one -- it is filtered to rows
    labelled ``chat``, and a transcription model has no chat surface.
    """

    configured: str
    present: bool
    installed: list[str]
    # **`present` is not "works".** It means one thing and keeps meaning it:
    # the configured name is a row in this Lemonade's catalogue. Measured
    # here, `Whisper-Base` satisfies that -- `downloaded: true`, labelled
    # `transcription` -- and still cannot load, because the only
    # `whisper-server` build installed is the NPU one and its runtime is
    # broken. A UI that read `present` as "ready" offered to download a model
    # that was already on disk.
    #
    # So usability is a *separate* field rather than a redefinition of
    # `present`: the two are answered by different evidence (a catalogue read
    # versus an actual load), and collapsing them is the bug. See
    # `chief_of_staff.voice.load_state` for why `unverified` exists and why
    # nothing probes to remove it.
    state: Literal["absent", "unverified", "ready", "unloadable"]
    # Lemonade's own words when `state` is `unloadable`, never a status code.
    detail: str | None = None
    # Which `whispercpp` backend we name on every load. Reported because an
    # unloadable model is usually a *backend* problem rather than a model
    # one, and the field is the first thing to check.
    backend: str
    # `{"rocm": "installed", "vulkan": "installed", "cpu": "installed"}`, as
    # the running server reports them -- the only place that knows. `npu` is
    # filtered out upstream: anything built from this is a picker, and
    # offering a backend we will never ask for is how it gets chosen.
    #
    # Empty when the server could not be asked, which is honest and is not an
    # error: whether the *model* is present is still answerable.
    backends: dict[str, str] = {}


class ModelActivity(BaseModel):
    id: str
    model: str
    status: Literal["downloading", "loading", "ready", "failed", "unknown"]
    percent: float | None = None
    detail: str | None = None
    bytes_downloaded: int | None = None
    bytes_total: int | None = None
    file: str | None = None
    file_index: int | None = None
    total_files: int | None = None


class ModelActivitySnapshot(BaseModel):
    activities: list[ModelActivity]


class ModelPrepareRequest(BaseModel):
    purpose: Literal["voice", "chat", "embedding", "pipeline"]


class ModelPrepareResponse(ModelActivitySnapshot):
    ready: bool


class VoiceAsrDownload(BaseModel):
    """One speech-model download, as the server owns it.

    Real numbers or none. Lemonade's ``POST /v1/pull`` with ``stream=true,
    subscribe=false`` starts a **server-owned job** and answers immediately,
    and ``GET /v1/downloads`` reports its byte progress -- so there is an
    honest percentage to show and no reason to invent one. ``percent`` is
    ``None`` before the job has sized the download, which is a state the UI
    renders as indeterminate rather than as zero.

    The job survives this process and the window that started it, which is
    why progress is a *read* rather than a stream held open by whoever
    happened to click.
    """

    model: str
    # `downloading`, `paused`, `cancelled`, `completed` or `error`, passed
    # through from Lemonade rather than remapped: a name we invented would
    # drift from the one the server uses the first time it grows a state.
    status: str
    complete: bool
    percent: int | None = None
    bytes_downloaded: int | None = None
    bytes_total: int | None = None
    error: str | None = None
    # Which file of how many. A multi-file model needs "file 1 of 2" rather
    # than a percentage that climbs to 100 and starts again -- which reads as
    # a download that restarted itself.
    file: str | None = None
    file_index: int | None = None
    total_files: int | None = None


class VoiceTranscript(BaseModel):
    """Both fields contain the same speech transcript for client compatibility."""

    transcript: str
    text: str
    # Wall-clock for the whole round trip, which is the number that decides
    # whether dictation feels usable. Reported rather than budgeted: there is
    # no threshold to enforce until someone has watched it on real hardware.
    ms: int


# A note on what FastAPI does with these, because it is load-bearing rather
# than incidental: as `response_model`, it builds the model from whatever the
# handler returned and **drops every field not declared above**. That drop is
# the narrowing this module exists to perform -- it is how `GET /tasks` stops
# sending all 27 columns of the `tasks` table. It also means a handler that
# quietly stops producing a declared field raises here, in our tests, rather
# than arriving as `undefined` in the UI.


class ChatRetention(BaseModel):
    enabled: bool
    limit: int
