# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""A fixed recent-history fallback for model input, leaving checkpoints intact."""

from __future__ import annotations

from langchain_core.messages import BaseMessage, HumanMessage

MAX_HISTORY_CHARS = 12_000
MAX_MESSAGE_CHARS = 4_000


def recent_messages(messages: list[BaseMessage]) -> list[BaseMessage]:
    """Keep recent user-turn groups without orphaning tool replies.

    Copies are used only for inference. The checkpointer retains full messages.
    """
    if not messages:
        return []
    groups: list[list[BaseMessage]] = []
    for message in messages:
        if not groups or isinstance(message, HumanMessage):
            groups.append([])
        groups[-1].append(message)
    selected: list[list[BaseMessage]] = []
    remaining = MAX_HISTORY_CHARS
    for group in reversed(groups):
        cost = sum(min(len(str(m.content)), MAX_MESSAGE_CHARS) for m in group)
        if selected and cost > remaining:
            break
        selected.append(group)
        remaining -= cost
    flat = [m for group in reversed(selected) for m in group]
    # Divide the available space across a large active tool round. This keeps
    # the latest question and complete tool-call/reply structure in the input.
    per_message = min(MAX_MESSAGE_CHARS, max(1, MAX_HISTORY_CHARS // len(flat)))
    return [m.model_copy(update={"content": str(m.content)[:per_message]}) for m in flat]
