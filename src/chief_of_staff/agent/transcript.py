# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Replaying a saved conversation, without starting one.

Reopening a chat must not need a model. ``Conversation`` cannot be built
without one -- and ``conversation_dep`` 503s when Lemonade is down -- so a
transcript read that went through it would make yesterday's chat unreadable
whenever the sidecar happened to be off. Nothing about rendering what was
already said requires the thing that said it, so this reads the checkpointer
directly.

What comes back is the *rendered* shape, not the raw message list. A turn in
the checkpointer is several messages -- an AI message carrying tool calls, the
tool results, then an AI message carrying prose -- and the UI shows one bubble
with a "checked your tasks" line above it. Collapsing that here rather than in
the client keeps the live reply (``POST /chat``) and the replayed one built by
the same rule; they diverged in the prototype, and a reloaded chat showing
different tool attributions than the chat you just had is a bug nobody reports
because it looks like forgetting.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage

type WebSearchStatus = Literal["completed", "unavailable"]


@dataclass
class _WebSearchResults:
    """Track result provenance, never the model's claim that it searched."""

    status: WebSearchStatus | None = None
    calls: dict[str, str] = field(default_factory=dict)

    def observe(self, message: BaseMessage) -> None:
        if isinstance(message, HumanMessage):
            self.status = None
            self.calls.clear()
        elif isinstance(message, AIMessage):
            for call in message.tool_calls:
                identifier = call.get("id")
                if identifier:
                    self.calls[identifier] = call["name"]
        elif isinstance(message, ToolMessage):
            name = message.name or self.calls.get(message.tool_call_id)
            if name not in {"web", "search_public_web"}:
                return
            try:
                result = json.loads(message.content) if isinstance(message.content, str) else None
            except (ValueError, TypeError):
                result = None
            succeeded = (
                message.status != "error"
                and isinstance(result, dict)
                and result.get("status") == "ok"
            )
            if succeeded:
                self.status = "completed"
            elif self.status is None:
                self.status = "unavailable"


def web_search_status(messages: Sequence[BaseMessage]) -> WebSearchStatus | None:
    """Outcome attached to the latest prose in this user turn, matching replay."""
    results = _WebSearchResults()
    latest: WebSearchStatus | None = None
    for message in messages:
        results.observe(message)
        if isinstance(message, HumanMessage):
            latest = None
        elif isinstance(message, AIMessage) and text_of(message):
            latest = results.status
            results.status = None
    return latest


@dataclass(frozen=True, slots=True)
class Turn:
    """One bubble."""

    role: str  # "user" | "assistant"
    text: str
    tools_used: tuple[str, ...] = ()
    # When this message was said, UTC ISO-8601 with a trailing Z -- read from
    # the source message's own `additional_kwargs["cos_at"]`, which the write
    # path stamps (`Conversation`).
    #
    # `None` is the honest answer for every message written before that stamp
    # existed, and there is no backfill that could recover one: the time was
    # never recorded. Deriving it from the run that happened to be nearby, or
    # from the conversation's `created_at`, would put a precise-looking time on
    # a bubble nothing timed. The client renders no time at all for `None`.
    at: str | None = None
    web_search_status: WebSearchStatus | None = None


def text_of(message: BaseMessage | None) -> str:
    """Flatten content that may be a string or a list of content blocks."""
    if message is None:
        return ""
    content = message.content
    if isinstance(content, str):
        return content.strip()
    parts = [
        str(block.get("text", ""))
        for block in content
        if isinstance(block, dict) and block.get("type") == "text"
    ]
    return "\n".join(p for p in parts if p).strip()


def messages_of(checkpointer: Any, thread_id: str) -> list[BaseMessage]:
    """Everything said in a thread, oldest first. Empty for an unknown one."""
    state = checkpointer.get({"configurable": {"thread_id": thread_id}})
    if not state:
        return []
    channel_values = state.get("channel_values") or {}
    return list(channel_values.get("messages") or [])


def to_turns(messages: list[BaseMessage]) -> list[Turn]:
    """Collapse a message list into the bubbles a client renders.

    Tool calls are attributed to the *next* prose message, because that is the
    answer they were made in service of. A tool call with no answer after it --
    a turn that hit the recursion cap, or a process killed mid-turn -- is
    dropped rather than emitted as a bubble with no text: the user asked a
    question and got nothing, and showing an empty grey box claims otherwise.
    """
    turns: list[Turn] = []
    pending: list[str] = []
    web_results = _WebSearchResults()

    for message in messages:
        web_results.observe(message)
        if isinstance(message, HumanMessage):
            turns.append(Turn(role="user", text=text_of(message), at=_at(message)))
            continue
        if not isinstance(message, AIMessage):
            # Tool results and the system prompt. Neither is a bubble.
            continue

        pending.extend(call["name"] for call in (message.tool_calls or []))
        text = text_of(message)
        if not text:
            continue
        turns.append(
            Turn(
                role="assistant",
                text=text,
                tools_used=tuple(dict.fromkeys(pending)),
                # This message's own stamp, never the previous one's. Tool
                # names are carried forward across messages deliberately; the
                # time must not be, or a narrating reply's second bubble would
                # claim the first one's moment.
                at=_at(message),
                web_search_status=web_results.status,
            )
        )
        pending.clear()
        # One status belongs to the prose following those results, never the
        # narration before them or a later unrelated assistant bubble.
        web_results.status = None

    return turns


def _at(message: BaseMessage) -> str | None:
    """The stamp this message was written with, or ``None`` if it has none."""
    value = message.additional_kwargs.get("cos_at")
    return value if isinstance(value, str) and value else None
