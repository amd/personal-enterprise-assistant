# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The connector contract.

Every source implements this, and the properties below are what make the PRD's
"a failed source is flagged in the app while the others keep contributing" a
structural fact rather than an aspiration.

Two rules that the rest of the system depends on:

1. **``fetch()`` never raises.** ``registry.safe_fetch`` enforces it, trapping
   ``SystemExit`` as well as ``Exception`` -- the upstream skill clients call
   ``sys.exit(1)`` on any HTTP error, and a scheduled briefing cannot have one
   source kill the process.
2. **Signals are computed here, never by a model.** ``i_authored``,
   ``awaiting_me`` and ``from_chain`` are deterministic functions of source data
   and the user's own identity. Asking an LLM "did I already reply to this?"
   is both expensive and unreliable; a string compare is neither.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Any, Protocol, runtime_checkable

from ..time_utils import Window


class AuthState(StrEnum):
    OK = "ok"
    NOT_CONFIGURED = "not_configured"  # user never connected this source
    NEEDS_SIGN_IN = "needs_sign_in"  # no token, or unrecoverable
    EXPIRED = "expired"  # refresh failed
    FORBIDDEN = "forbidden"  # tenant policy or scope denied
    # The credential is fine but the upstream path stopped working. Distinct
    # from FORBIDDEN because there is nothing the user can do about it, and
    # distinct from UNKNOWN because we know exactly what broke. Teams reads
    # ride an API Microsoft does not support, so this is expected eventually.
    UNAVAILABLE = "unavailable"
    # We could not reach the sign-in service, so we do not know whether the
    # credential is good. Deliberately distinct from both neighbours:
    # UNAVAILABLE claims the credential *is* fine and the upstream path is
    # not, which is a stronger claim than we can make here, and EXPIRED would
    # make being offline indistinguishable from being signed out -- the one
    # misreading that turns an auto-opening sign-in prompt into a nag on
    # every train journey.
    UNREACHABLE = "unreachable"
    UNKNOWN = "unknown"


class Outcome(StrEnum):
    OK = "ok"
    PARTIAL = "partial"  # some scopes succeeded, some did not
    FAILED = "failed"
    SKIPPED = "skipped"  # not configured, deliberately not an error


@dataclass(frozen=True, slots=True)
class AuthStatus:
    source: str
    state: AuthState
    detail: str = ""
    remedy: str = ""
    account: str | None = None

    @property
    def ok(self) -> bool:
        return self.state is AuthState.OK


@dataclass(frozen=True, slots=True)
class Signals:
    """Deterministic facts about an item, relative to the user.

    These do most of the work that would otherwise be asked of a model, and
    they do it reliably. ``i_authored`` plus ``awaiting_me`` is very nearly the
    whole of "is this handled?".
    """

    is_recent: bool = False
    i_authored: bool = False  # the user wrote the latest activity
    i_participated: bool = False  # the user appears anywhere in the thread
    awaiting_me: bool = False  # assigned, review-requested, or directly asked
    mentions_me: bool = False
    from_chain: bool = False  # author is in the user's reporting chain
    chain_distance: int | None = None  # 0 self, 1 manager/report, 2 skip/peer
    is_unread: bool = False
    has_deadline: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {
            "is_recent": self.is_recent,
            "i_authored": self.i_authored,
            "i_participated": self.i_participated,
            "awaiting_me": self.awaiting_me,
            "mentions_me": self.mentions_me,
            "from_chain": self.from_chain,
            "chain_distance": self.chain_distance,
            "is_unread": self.is_unread,
            "has_deadline": self.has_deadline,
        }


@dataclass(frozen=True, slots=True)
class Item:
    """One fetched thing, normalized across sources."""

    source: str  # "outlook_mail", "jira", ...
    kind: str  # "message", "event", "issue", "pull_request", ...
    external_id: str  # stable, source-assigned
    title: str
    url: str = ""
    body: str = ""
    author: str = ""  # canonical lowercase address where available
    scope: str = ""  # which configured scope produced this
    # When the item came into being and last changed. These mean the same thing
    # for every source, which is what lets "what changed since yesterday" and
    # content_hash work uniformly.
    created_at: datetime | None = None
    updated_at: datetime | None = None
    # When the item is *scheduled* -- a meeting's slot, a Jira due date. Kept
    # separate from updated_at because they answer different questions: an OOO
    # block created last month for two weeks in October changed once, happens
    # later, and conflating the two reports the wrong date for both.
    occurs_at: datetime | None = None
    ends_at: datetime | None = None
    thread_key: str | None = None  # conversation id, for clustering
    signals: Signals = field(default_factory=Signals)
    raw: dict[str, Any] = field(default_factory=dict)

    @property
    def item_key(self) -> str:
        """Permanently stable identity. Never derived from text."""
        return f"{self.source}:{self.kind}:{self.external_id}"

    @property
    def content_hash(self) -> str:
        """Changes when the item's substance changes, so unchanged items can be
        skipped before they cost any tokens."""
        stamp = self.updated_at.isoformat() if self.updated_at else ""
        digest = hashlib.sha256()
        digest.update(f"{self.title}\x00{self.body}\x00{stamp}".encode())
        return digest.hexdigest()


@dataclass(frozen=True, slots=True)
class FetchResult:
    """The outcome of one source's fetch. Returned, never raised."""

    source: str
    items: list[Item] = field(default_factory=list)
    outcome: Outcome = Outcome.OK
    error: str = ""
    duration_ms: int = 0
    stats: dict[str, Any] = field(default_factory=dict)
    # None means the fetch did not establish a complete source snapshot.
    # Present IDs are kept separate from stats because they are internal
    # reconciliation data, not telemetry.
    source_snapshot_ids: frozenset[str] | None = field(default=None, repr=False)

    imap_cursor: tuple[str, int] | None = None
    gmail_unread: dict[str, bool] = field(default_factory=dict, repr=False)

    @property
    def ok(self) -> bool:
        return self.outcome in (Outcome.OK, Outcome.PARTIAL)

    @property
    def contributed(self) -> bool:
        """Whether this source added anything the briefing can use."""
        return bool(self.items)


@dataclass(frozen=True, slots=True)
class ScopeRef:
    """One thing a source was told to watch.

    Kinded rather than a bare string because a single source legitimately has
    several sorts: GitHub needs both the repositories to read and the login that
    makes "assigned to me" meaningful. Flattening them would force every
    connector to guess which is which.
    """

    kind: str  # "repo" | "project" | "chat" | "topic" | "login" | "folder"
    value: str
    weight: float = 1.0


@dataclass(frozen=True, slots=True)
class FetchContext:
    """Everything a connector needs for one run, passed explicitly."""

    window: Window
    me: str  # canonical lowercase address of the signed-in user
    chain: dict[str, int] = field(default_factory=dict)  # address -> distance
    # Same people, keyed by AAD object id. Teams identifies participants only
    # this way, so without it the chain signal is unavailable there.
    chain_ids: dict[str, int] = field(default_factory=dict)
    scopes: tuple[ScopeRef, ...] = ()  # what this source was told to watch
    max_items: int = 200
    #: Called as ``(done, total)`` while a long fetch runs. Optional, and most
    #: sources never set it -- a mail pass is seconds and has nothing to report
    #: on the way. It exists for the two that are minutes: ``shared``, whose
    #: first run moves a gigabyte, and ``files``, which walks and extracts
    #: hundreds of documents. Use ``progress()`` rather than calling it.
    on_progress: Callable[[int, int], None] | None = None

    read_imap_cursor: Callable[[str], int] | None = None

    def progress(self, done: int, total: int) -> None:
        """Report "done of total" to whoever is listening, if anyone is.

        A method rather than a bare optional callback so a connector never
        writes ``if ctx.on_progress is not None``. The caller that cares is the
        sync pipeline, but the CLI and every test construct a context without
        one, and a source whose loop is littered with that check reads as
        though reporting were the point of the loop.

        Never raises. Progress is bookkeeping, and the rule this follows is
        ``stage_log``'s: a fetch that *failed because of* its progress
        reporting would be an absurd way to lose a sync.
        """
        if self.on_progress is None:
            return
        try:
            self.on_progress(done, total)
        except Exception:  # bookkeeping must never fail a fetch
            return

    def distance(self, address: str | None) -> int | None:
        if not address:
            return None
        return self.chain.get(address.lower())

    def distance_by_id(self, aad_id: str | None) -> int | None:
        if not aad_id:
            return None
        return self.chain_ids.get(aad_id.lower())

    def of_kind(self, kind: str) -> tuple[str, ...]:
        """Scope values of one kind, in configured order."""
        return tuple(scope.value for scope in self.scopes if scope.kind == kind)

    def one_of_kind(self, kind: str) -> str:
        """The single scope value of a kind, or "" -- for at-most-one settings
        like a GitHub login."""
        values = self.of_kind(kind)
        return values[0] if values else ""


@runtime_checkable
class Connector(Protocol):
    """What every source implements."""

    name: str
    # Which stored credential this source signs in with -- "graph", "github",
    # "jira", or "none" for a source that needs no sign-in at all. Declared
    # here rather than mapped at the edge because three sources share one
    # Graph credential: a sign-in flow keyed on *sources* would ask for Graph
    # three times, so the wizard is keyed on credentials and fans back out to
    # sources for status. The alternative was a hardcoded map in the frontend
    # duplicating what each connector already knows, where a seventh connector
    # would show green in `/auth/status` while being invisible to every
    # sign-in screen, with nothing failing.
    credential: str

    def is_configured(self) -> bool:
        """False means 'user never set this up' -- a skip, not a failure."""
        ...

    def check_auth(self) -> AuthStatus:
        """Cheap credential check. Should not perform a full fetch."""
        ...

    def fetch(self, ctx: FetchContext) -> FetchResult:
        """Return items for the window. Must not raise -- see the module docstring."""
        ...
