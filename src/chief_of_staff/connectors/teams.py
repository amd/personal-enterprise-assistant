# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Microsoft Teams connector: recent chat activity.

Built on an API Microsoft does not support for third parties -- see
``integrations.teams.skype_client``. The design consequence is that this
connector's job is to *degrade well*, not to be reliable: everything it can
fail at produces ``AuthState.UNAVAILABLE`` or a failed ``FetchResult``, with an
explanation that says the path is unsupported rather than implying the user
broke something.

One conversation list is fetched first. It carries each conversation's most
recent message, which is enough to answer "where was there activity". It is not
enough to answer "what was said": a message followed by another before the next
sync would be gone, so "blurpy escaped" became invisible the moment someone
wrote "please ignore" under it.

So for every real chat whose last message falls inside the window, the
connector also reads that chat's history back to the window start and emits one
item per readable message. Chats whose last activity predates the window make
no history request at all -- nothing in them can be new -- which keeps the
request count proportional to activity, not to the size of the chat list.

The limits are deliberate and reported in ``stats``:

- at most ``HISTORY_MAX_PAGES`` pages of ``HISTORY_PAGE_SIZE`` per chat, so one
  very busy chat yields its newest messages and is counted in
  ``history_truncated``;
- at most ``MAX_HISTORY_REQUESTS`` history requests per sync; chats beyond that
  fall back to their last message only (``history_skipped_cap``);
- a history call that fails for any reason falls back to that chat's last
  message (``history_failed``) and does not fail the source -- this endpoint is
  as unsupported as the rest.

Item identity is ``{conversation_id}:{message_id}`` for both paths, and a
message seen both as ``lastMessage`` and in history is emitted once, so a
re-sync over the same window produces the same items rather than duplicates.

A 1:1 chat has no topic and Teams lists no members, so titling it after the
last sender named it after the *user* whenever they had the last word. Its id
(``19:{a}_{b}@unq.gbl.spaces``) carries both members' AAD ids; the one that is
not the user's -- known from the org chain's distance-0 entry or the Skype
token's own ``skypeid`` -- is the counterpart. Their name comes from their own
newest message, else from one batched Graph ``getByIds`` per sync
(``title_lookups``, ``title_lookup_failed``), and titles every item in the chat.
When nothing resolves, the title is never the user's own name.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from ..errors import AuthError, CosError
from ..integrations.graph.client import GraphClient
from ..integrations.teams.skype_client import (
    MessageHistory,
    SkypeClient,
    SkypeUnavailable,
    composed_at,
    describe_failure,
)
from .base import (
    AuthState,
    AuthStatus,
    FetchContext,
    FetchResult,
    Item,
    Outcome,
    Signals,
)
from .registry import register
from .text import clean_text, mentions_deadline

SOURCE = "teams"

BODY_CHARS = 8_000
PREVIEW_CHARS = 240
MAX_CONVERSATIONS = 50

HISTORY_PAGE_SIZE = 50
HISTORY_MAX_PAGES = 3
# Requests, not chats: a chat walking three pages spends three.
MAX_HISTORY_REQUESTS = 30

# Real conversations. The other thread types are the client's own plumbing --
# notification, call-log and mention feeds that duplicate content already
# surfaced elsewhere and would triple the noise.
REAL_THREAD_TYPES = frozenset({"chat", "meeting", "topic", "space"})

# Only Text and RichText carry something a person wrote. Everything else is
# a control message: someone joined, a call started, a reaction landed.
READABLE_MESSAGE_TYPES = ("text", "richtext")

# "https://.../contacts/8:orgid:<uuid>" -- the AAD object id is the tail.
_ORGID_RE = re.compile(r"8:orgid:([0-9a-f-]{36})", re.IGNORECASE)

# A 1:1 chat's id carries both members' AAD ids, in no reliable order.
_ONE_TO_ONE_RE = re.compile(
    r"^19:([0-9a-f-]{36})_([0-9a-f-]{36})@unq\.gbl\.spaces$", re.IGNORECASE
)

# Resolves AAD ids to names with the User.ReadBasic.All the Graph token
# already carries -- no change to auth.graph_auth.SCOPES (constraint #1).
DIRECTORY_LOOKUP_PATH = "/directoryObjects/getByIds"


def sender_id(from_url: str | None) -> str:
    """The AAD object id of a message's sender.

    Teams names people by object id in a URL, never by address, which is why
    ``FetchContext.chain_ids`` exists.
    """
    match = _ORGID_RE.search(from_url or "")
    return match.group(1).lower() if match else ""


def is_readable(message: dict[str, Any]) -> bool:
    kind = str(message.get("messagetype") or "").lower()
    return any(kind.startswith(prefix) for prefix in READABLE_MESSAGE_TYPES)


class TeamsConnector:
    name = SOURCE
    # No credential of its own: the Skype token is a FOCI swap off the Graph
    # refresh token, so signing in to Microsoft is what enables Teams. This is
    # why Teams is not a sign-in screen.
    credential = "graph"

    def __init__(
        self, client: SkypeClient | None = None, graph: GraphClient | None = None
    ) -> None:
        self._client = client or SkypeClient()
        # Built on first use: most syncs name every 1:1 chat from its messages
        # and never need Graph at all.
        self._graph = graph

    # -- contract ---------------------------------------------------------

    def is_configured(self) -> bool:
        # Nothing of its own: the Graph sign-in covers Teams through the FOCI
        # swap, so being signed in is the whole configuration.
        return self._client.is_configured()

    def check_auth(self) -> AuthStatus:
        if not self._client.is_configured():
            return AuthStatus(
                source=SOURCE,
                state=AuthState.NEEDS_SIGN_IN,
                detail="No Microsoft Graph token.",
                remedy="cos auth graph",
            )
        try:
            self._client.session()
        except AuthError as exc:
            return AuthStatus(
                source=SOURCE,
                state=AuthState.EXPIRED,
                detail=str(exc),
                remedy=exc.remedy or "cos auth graph",
            )
        except SkypeUnavailable as exc:
            # The expected eventual failure. Not the user's fault and not
            # fixable by signing in again, so say so plainly.
            return AuthStatus(
                source=SOURCE,
                state=AuthState.UNAVAILABLE,
                detail=describe_failure(exc),
                remedy="Teams will be skipped; every other source is unaffected.",
            )
        except CosError as exc:
            return AuthStatus(source=SOURCE, state=AuthState.UNKNOWN, detail=str(exc))
        return AuthStatus(source=SOURCE, state=AuthState.OK, account="teams")

    def fetch(self, ctx: FetchContext) -> FetchResult:
        try:
            conversations = self._client.conversations(limit=MAX_CONVERSATIONS)
        except CosError as exc:
            return FetchResult(
                source=SOURCE, outcome=Outcome.FAILED, error=describe_failure(exc)
            )

        chats: list[_Chat] = []
        skipped_type = 0
        skipped_old = 0
        history = _HistoryBudget()
        self_ids = self._self_ids(ctx)

        for conversation in conversations:
            thread = conversation.get("threadProperties") or {}
            if str(thread.get("threadType") or "").lower() not in REAL_THREAD_TYPES:
                skipped_type += 1
                continue

            last = conversation.get("lastMessage") or {}
            if not last:
                continue

            # The last message decides whether the chat had activity in the
            # window at all, readable or not: a reaction landing after a real
            # question still means the question is in the window.
            when = _composed_at(last)
            if when is None or when < ctx.window.start:
                skipped_old += 1
                continue

            messages = [*self._history(conversation, ctx, history), last]
            chats.append(_Chat(conversation, thread, messages))

        lookups, lookup_failed = self._name_counterparts(chats, self_ids)
        items: list[Item] = []
        for chat in chats:
            items.extend(self._chat_items(chat, ctx, self_ids))

        return FetchResult(
            source=SOURCE,
            items=items,
            outcome=Outcome.OK,
            stats={
                "conversations": len(conversations),
                "skipped_thread_type": skipped_type,
                "skipped_outside_window": skipped_old,
                "history_requests": history.requests,
                "history_messages": history.messages,
                "history_truncated": history.truncated,
                "history_failed": history.failed,
                "history_skipped_cap": history.skipped_cap,
                "title_lookups": lookups,
                "title_lookup_failed": lookup_failed,
                "unsupported_api": True,
            },
        )

    # -- history ----------------------------------------------------------

    def _history(
        self, conversation: dict[str, Any], ctx: FetchContext, budget: _HistoryBudget
    ) -> list[dict[str, Any]]:
        """The chat's messages back to the window start, or [] to fall back.

        Never raises: a failure here costs this chat its history, not the
        source its run (constraint #9 -- ``SystemExit`` included).
        """
        conversation_id = str(conversation.get("id") or "")
        if not conversation_id:
            return []
        allowance = min(HISTORY_MAX_PAGES, MAX_HISTORY_REQUESTS - budget.requests)
        if allowance < 1:
            budget.skipped_cap += 1
            return []
        try:
            result: MessageHistory = self._client.messages(
                conversation_id,
                ctx.window.start,
                page_size=HISTORY_PAGE_SIZE,
                max_pages=allowance,
            )
        except KeyboardInterrupt:
            raise
        except BaseException:
            # How many pages went out before it failed is unknown; charging the
            # whole allowance keeps the per-sync cap a real ceiling.
            budget.requests += allowance
            budget.failed += 1
            return []
        budget.requests += result.pages
        budget.messages += len(result.messages)
        budget.truncated += int(result.truncated)
        return result.messages

    # -- 1:1 titles -------------------------------------------------------

    def _self_ids(self, ctx: FetchContext) -> frozenset[str]:
        """Every AAD id that means "me": the org chain's distance-0 entries,
        plus the Skype token's own claim, which works with an empty chain."""
        ids = {aad.lower() for aad, distance in ctx.chain_ids.items() if distance == 0}
        try:
            own = self._client.self_id()
        except KeyboardInterrupt:
            raise
        except BaseException:
            own = None
        if own:
            ids.add(own.lower())
        return frozenset(ids)

    def _name_counterparts(
        self, chats: list[_Chat], self_ids: frozenset[str]
    ) -> tuple[int, int]:
        """Name the other person in every 1:1 chat.

        A 1:1 chat has no topic and no member list, so the title would
        otherwise come from whoever spoke last -- which is the user's own name
        whenever they had the last word. The id encodes both members; the one
        that is not "me" is the counterpart. Their name comes from their own
        newest message, else from one batched Graph lookup per sync.

        Returns ``(ids sent to Graph, failed lookups)``. Never raises.
        """
        if not self_ids:
            return 0, 0
        unresolved: list[_Chat] = []
        for chat in chats:
            other = _counterpart_id(chat.conversation, chat.thread, self_ids)
            if other is None:
                continue
            chat.counterpart_id = other
            chat.counterpart_name = _name_from_messages(chat.messages, other)
            if not chat.counterpart_name:
                unresolved.append(chat)

        ids = sorted({chat.counterpart_id for chat in unresolved if chat.counterpart_id})
        if not ids:
            return 0, 0
        try:
            names = self._lookup_names(ids)
        except KeyboardInterrupt:
            raise
        except BaseException:
            return len(ids), 1
        for chat in unresolved:
            chat.counterpart_name = names.get(chat.counterpart_id or "", "")
        return len(ids), 0

    def _lookup_names(self, ids: list[str]) -> dict[str, str]:
        if self._graph is None:
            self._graph = GraphClient()
        payload = self._graph.post(
            DIRECTORY_LOOKUP_PATH, json_body={"ids": ids, "types": ["user"]}
        )
        values = payload.get("value") if isinstance(payload, dict) else None
        names: dict[str, str] = {}
        for entry in values or []:
            if isinstance(entry, dict) and entry.get("id") and entry.get("displayName"):
                names[str(entry["id"]).lower()] = str(entry["displayName"])
        return names

    def _chat_title(self, chat: _Chat, self_ids: frozenset[str]) -> str | None:
        """One title for every item in a 1:1 chat, or None for the default.

        Applied regardless of who sent each message: the chat is *with* the
        counterpart even when the user is the one talking. If no name was
        found, the user's own name is never used -- that is the defect this
        exists to fix.
        """
        if chat.counterpart_id is None:
            return None
        if chat.counterpart_name:
            return f"Chat with {chat.counterpart_name}"
        last = chat.conversation.get("lastMessage") or {}
        last_name = str(last.get("imdisplayname") or "")
        if sender_id(last.get("from")) in self_ids or not last_name:
            return "Teams conversation"
        return f"Chat with {last_name}"

    def _chat_items(
        self, chat: _Chat, ctx: FetchContext, self_ids: frozenset[str]
    ) -> list[Item]:
        """One item per readable in-window message, each message once."""
        seen: set[str] = set()
        dated: list[tuple[datetime, dict[str, Any]]] = []
        for message in chat.messages:
            key = str(message.get("id") or "")
            if key in seen or not is_readable(message):
                continue
            when = _composed_at(message)
            if when is None or when < ctx.window.start:
                continue
            seen.add(key)
            dated.append((when, message))
        dated.sort(key=lambda pair: pair[0])
        title = self._chat_title(chat, self_ids)
        extra: dict[str, Any] = {}
        if chat.counterpart_id is not None:
            extra = {
                "counterpart_aad_id": chat.counterpart_id,
                "counterpart_name": chat.counterpart_name,
            }
        return [
            self._to_item(
                chat.conversation,
                message,
                chat.thread,
                ctx,
                when,
                title=title,
                self_ids=self_ids,
                raw_extra=extra,
            )
            for when, message in dated
        ]

    # -- mapping ----------------------------------------------------------

    def _to_item(
        self,
        conversation: dict[str, Any],
        message: dict[str, Any],
        thread: dict[str, Any],
        ctx: FetchContext,
        when: datetime,
        *,
        title: str | None = None,
        self_ids: frozenset[str] = frozenset(),
        raw_extra: dict[str, Any] | None = None,
    ) -> Item:
        author_id = sender_id(message.get("from"))
        author_name = str(message.get("imdisplayname") or "")
        body = clean_text(message.get("content"))
        preview = body[:PREVIEW_CHARS]

        topic = str(thread.get("topic") or "").strip()
        if title is None:
            title = topic or (f"Chat with {author_name}" if author_name else "Teams conversation")

        distance = ctx.distance_by_id(author_id)
        # thread.isCreator is about the conversation, not this message; the
        # sender id is what says who spoke last.
        i_authored = bool(author_id) and (distance == 0 or author_id in self_ids)

        # A direct chat with someone, where they spoke last, is the closest
        # Teams equivalent of "waiting on you". Meetings and topic threads are
        # broadcast surfaces and are deliberately excluded.
        is_direct = str(thread.get("threadType") or "").lower() == "chat"

        signals = Signals(
            is_recent=True,
            i_authored=i_authored,
            i_participated=True,  # it is on the user's own conversation list
            awaiting_me=is_direct and not i_authored,
            mentions_me=False,  # not detected from message content yet
            from_chain=distance is not None,
            chain_distance=distance,
            is_unread=False,  # the conversation list carries no read state
            has_deadline=mentions_deadline(title, preview),
        )

        conversation_id = str(conversation.get("id") or "")
        return Item(
            source=SOURCE,
            kind="message",
            # The message id, not the conversation id: a new message in the
            # same chat is a new item, not a silent overwrite of the old one.
            external_id=f"{conversation_id}:{message.get('id', '')}",
            title=title,
            url=_web_url(conversation_id),
            body=body[:BODY_CHARS],
            author=author_name,
            scope=str(thread.get("threadType") or "chat"),
            created_at=when,
            updated_at=when,
            # Every message in a conversation clusters under that conversation.
            thread_key=conversation_id or None,
            signals=signals,
            raw={
                "conversation_id": conversation_id,
                "thread_type": thread.get("threadType", ""),
                "topic": topic,
                "author_aad_id": author_id,
                "author_name": author_name,
                "message_type": message.get("messagetype", ""),
                "unsupported_api": True,
                **(raw_extra or {}),
            },
        )


@dataclass
class _Chat:
    """One in-window conversation, gathered before any item is built so 1:1
    names can be resolved in a single batch across the whole sync."""

    conversation: dict[str, Any]
    thread: dict[str, Any]
    messages: list[dict[str, Any]]
    counterpart_id: str | None = None
    counterpart_name: str = ""


def _counterpart_id(
    conversation: dict[str, Any], thread: dict[str, Any], self_ids: frozenset[str]
) -> str | None:
    """The other member of an untitled 1:1 chat, or None if this is not one.

    ``19:{a}_{b}@unq.gbl.spaces`` names both members in no reliable order; the
    one that is not "me" is the counterpart. A chat with myself (both ids mine)
    or one where neither id is mine has no usable answer.
    """
    if str(thread.get("threadType") or "").lower() != "chat":
        return None
    if str(thread.get("topic") or "").strip():
        return None
    match = _ONE_TO_ONE_RE.match(str(conversation.get("id") or ""))
    if not match:
        return None
    others = {match.group(1).lower(), match.group(2).lower()} - self_ids
    if len(others) != 1:
        return None
    return next(iter(others))


def _name_from_messages(messages: list[dict[str, Any]], other_id: str) -> str:
    """The counterpart's display name from their newest message, if any."""
    best: tuple[datetime, str] | None = None
    for message in messages:
        name = str(message.get("imdisplayname") or "").strip()
        if not name or sender_id(message.get("from")) != other_id:
            continue
        when = _composed_at(message)
        if when is None:
            continue
        if best is None or when > best[0]:
            best = (when, name)
    return best[1] if best else ""


@dataclass
class _HistoryBudget:
    """Per-sync history accounting, shared across every chat in one fetch."""

    requests: int = 0
    messages: int = 0
    truncated: int = 0
    failed: int = 0
    skipped_cap: int = 0


def _composed_at(message: dict[str, Any]) -> datetime | None:
    """When the message was sent, tolerating Teams' 7-digit fractions."""
    return composed_at(message)


def _web_url(conversation_id: str) -> str:
    if not conversation_id:
        return "https://teams.microsoft.com/"
    return f"https://teams.microsoft.com/l/chat/{conversation_id}/conversations"


@register(SOURCE)
def _build() -> TeamsConnector:
    return TeamsConnector()
