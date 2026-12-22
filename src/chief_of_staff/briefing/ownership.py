# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Source facts shared by extraction and re-ranking of existing suggestions."""

from __future__ import annotations

import re
from datetime import UTC, datetime

from ..connectors.base import Item

MESSAGES = {"teams", "outlook_mail", "outlook_calendar"}
_COMMIT = re.compile(
    r"\bi(?:['\u2019]ll| will| can take| am going to| need to| owe| commit to)\b", re.I
)
_ASK = re.compile(
    r"\?|\b(?:please|can you|could you|would you|you (?:need to|own|must)|"
    r"assigned to you|your (?:action|approval|decision|review) (?:is )?(?:needed|required))\b",
    re.I,
)
_TRANSFER = re.compile(
    r"\b(?:no (?:further )?action (?:is )?(?:needed|required)|"
    r"you (?:can stand down|no longer need to)|(?:i|we)['\u2019]ll take (?:it|over|this)|"
    r"(?:reassigned|handed (?:it )?over) to (?!you\b)|\w+ (?:now owns|has taken over))\b",
    re.I,
)
_PREP = re.compile(
    r"\b(?:prep(?:are)?|present|bring|draft|submit|send|review|provide|share)\b", re.I
)
_ATTEND = re.compile(r"^(?:please )?(?:join|attend|participate in|dial in|show up)\b", re.I)
_CLEAR = re.compile(
    r"\b(?:unblocked|(?:not|no longer) (?:blocked|waiting|on hold)|(?:blocker|dependency) "
    r"(?:is )?(?:resolved|removed)|"
    r"(?:approval|access) (?:has been |is )?(?:granted|received)|(?:you )?can (?:now )?proceed)\b",
    re.I,
)


def acknowledgement(text: str) -> bool:
    return bool(
        re.fullmatch(
            r"(?:ok(?:ay)?|thanks(?: a lot)?|thank you|sounds good|got it|acknowledged)[!. ,]*",
            text,
            re.I,
        )
    )


def dependency_penalty(text: str, *, note_history: bool = False) -> int:
    # Chat appends updates. Use the latest state, skipping continuation lines.
    updates = reversed(text.splitlines()) if note_history else (text,)
    for update in updates:
        if _CLEAR.search(update) or re.search(
            r"\b(?:waiting (?:on|for)|awaiting) (?:you|your|me|my)\b", update, re.I
        ):
            return 0
        if re.search(r"\b(?:blocked|cannot proceed|can['\u2019]t proceed|on hold)\b", update, re.I):
            return 25
        if re.search(
            r"\b(?:waiting (?:on|for)|awaiting|pending (?:approval|input|access))\b", update, re.I
        ):
            return 20
    return 0


def recent_first(items: list[Item]) -> list[Item]:
    return sorted(
        items,
        key=lambda i: (
            i.updated_at or i.created_at or datetime.min.replace(tzinfo=UTC),
            i.item_key,
        ),
        reverse=True,
    )


def promised_action(text: str) -> str:
    """Recover a concrete first-person promise omitted by a small model."""
    match = re.search(
        r"\bi(?:['\u2019]ll| will| am going to) "
        r"((?:send|share|publish|deliver|prepare|draft|submit|update|fix|file|review|"
        r"investigate|follow up|check|write|create|provide|finish)\s+[^.!?\n]+)(?:[.!]|$)",
        text,
        re.I,
    )
    if not match:
        return ""
    action = match[1].strip()
    return action[:1].upper() + action[1:]


def excludes_work(messages: list[tuple[bool, str]], title: str = "", intent: str = "") -> bool:
    """Newest first. A direct message is evidence of delivery, not of an ask."""
    if _ATTEND.search(title) or (
        intent == "attend"
        and not (_PREP.search(title) and any(_PREP.search(body) for _, body in messages))
    ):
        return True
    messages = [(mine, text) for mine, text in messages if not acknowledgement(text)]
    if not messages:
        return False
    mine, text = messages[0]
    if _ATTEND.search(text) and not _PREP.search(text):
        return True
    # Asking for clarification does not hand off an existing obligation.
    # An answer to that question must preserve the same work too.
    owned = intent in {"do", "review"} and any(
        _COMMIT.search(prev) if own else _ASK.search(prev) for own, prev in messages[1:]
    )
    if mine:
        if _COMMIT.search(text):
            return intent in {"reply", "decide"} and "?" in text
        if owned:
            return False
        return bool(_ASK.search(text) or intent in {"reply", "decide"})
    if _TRANSFER.search(text) and not _ASK.search(text):
        return True
    if _ASK.search(text):
        return False
    if re.match(
        r"i(?:['\u2019]ll| will) (?:get back to you|let you know|check and reply)", text, re.I
    ):
        return True
    if intent == "follow_up" and not any(
        _COMMIT.search(prev) if own else _ASK.search(prev) for own, prev in messages
    ):
        return True
    # A short answer to my question does not transfer the decision back to me.
    for authored, previous in messages[1:]:
        if authored:
            return not owned and bool(_ASK.search(previous) and not _COMMIT.search(previous))
        if _ASK.search(previous):
            break
    return False
