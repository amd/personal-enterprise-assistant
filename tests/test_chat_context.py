# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from chief_of_staff.agent.context import MAX_HISTORY_CHARS, recent_messages


def test_recent_history_preserves_latest_turn_and_full_stored_content():
    old = HumanMessage(content="old" * 10000)
    latest = HumanMessage(content="latest question")
    source = [old, AIMessage(content="old answer" * 1000), latest]
    bounded = recent_messages(source)
    assert bounded[-1].content == "latest question"
    assert sum(len(m.content) for m in bounded) <= MAX_HISTORY_CHARS
    assert len(old.content) == 30000


def test_tool_round_remains_valid_and_large_results_are_clipped():
    source = [
        HumanMessage(content="question"),
        AIMessage(content="", tool_calls=[{"id": "call1", "name": "search", "args": {}}]),
        ToolMessage(content="x" * 30000, tool_call_id="call1"),
    ]
    bounded = recent_messages(source)
    assert len(bounded) == 3
    assert bounded[1].tool_calls[0]["id"] == bounded[2].tool_call_id
    assert sum(len(m.content) for m in bounded) <= MAX_HISTORY_CHARS
