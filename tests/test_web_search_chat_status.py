# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Only actual search results can mark a reply as search-backed."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from chief_of_staff.agent import transcript
from chief_of_staff.agent.conversation import Conversation
from chief_of_staff.config import Settings


def call(text: str = "", *, name: str = "search_public_web", identifier: str = "web-1"):
    return AIMessage(content=text, tool_calls=[{"name": name, "id": identifier, "args": {}}])


def result(content: str = '{"status":"ok"}', *, name: str | None = "search_public_web",
           identifier: str = "web-1"):
    return ToolMessage(content=content, tool_call_id=identifier, name=name)


@pytest.mark.parametrize("content,expected", [
    ('{"status":"ok"}', "completed"),
    ('{"status":"timeout"}', "unavailable"),
    ('{"status":"no_search"}', "unavailable"),
    ('{"status":"incomplete"}', "unavailable"),
    ('[]', "unavailable"), ('not json', "unavailable"), ('{}', "unavailable"),
])
@pytest.mark.parametrize("name", ["web", "search_public_web"])
def test_current_turn_status_comes_from_actual_tool_result(content, expected, name):
    messages = [HumanMessage(content="latest public news"), call(name=name),
                result(content, name=name),
                AIMessage(content="The answer.")]
    assert transcript.web_search_status(messages) == expected
    assert transcript.to_turns(messages)[-1].web_search_status == expected


def test_requesting_a_search_does_not_claim_completion():
    messages = [HumanMessage(content="news"), call("Searching..."), AIMessage(content="No result")]
    assert transcript.web_search_status(messages) is None
    assert all(turn.web_search_status is None for turn in transcript.to_turns(messages))


def test_narration_before_tool_is_unmarked_and_result_status_is_consumed_once():
    messages = [HumanMessage(content="news"), call("Searching..."), result(),
                AIMessage(content="The answer."), AIMessage(content="One more note.")]
    turns = transcript.to_turns(messages)
    assert [(turn.text, turn.web_search_status) for turn in turns] == [
        ("news", None), ("Searching...", None), ("The answer.", "completed"),
        ("One more note.", None),
    ]
    assert transcript.web_search_status(messages) is None


def test_failed_tool_message_cannot_claim_success_with_ok_content():
    messages = [HumanMessage(content="news"), call(),
                ToolMessage(content='{"status":"ok"}', tool_call_id="web-1", status="error"),
                AIMessage(content="Could not search")]
    assert transcript.web_search_status(messages) == "unavailable"


def test_missing_tool_name_is_resolved_from_call_id():
    messages = [HumanMessage(content="news"), call("Searching..."), result(name=None),
                AIMessage(content="Found it")]
    assert transcript.web_search_status(messages) == "completed"
    assert transcript.to_turns(messages)[-1].web_search_status == "completed"


def test_nonweb_tool_and_unresolved_unnamed_tool_do_not_mark_reply():
    messages = [HumanMessage(content="tasks"), call(name="list_tasks"),
                result(name=None), result(name=None, identifier="unknown"),
                AIMessage(content="Tasks")]
    assert transcript.web_search_status(messages) is None
    assert transcript.to_turns(messages)[-1].web_search_status is None


@pytest.mark.parametrize("contents, expected", [
    (['{"status":"timeout"}', '{"status":"ok"}'], "completed"),
    (['{"status":"ok"}', '{"status":"timeout"}'], "completed"),
    (['{}', '{"status":"timeout"}'], "unavailable"),
])
def test_multiple_actual_results_prefer_any_success(contents, expected):
    messages = [HumanMessage(content="news"), call(), *[result(body) for body in contents],
                AIMessage(content="Result")]
    assert transcript.web_search_status(messages) == expected
    assert transcript.to_turns(messages)[-1].web_search_status == expected


def test_previous_turn_search_does_not_mark_next_local_answer():
    messages = [HumanMessage(content="news"), call(), result(), AIMessage(content="News"),
                HumanMessage(content="my tasks"), AIMessage(content="Tasks")]
    assert transcript.web_search_status(messages) is None
    assert [turn.web_search_status for turn in transcript.to_turns(messages)] == [
        None, "completed", None, None,
    ]


def test_unanswered_search_cannot_leak_past_next_human_message():
    messages = [HumanMessage(content="news"), call(), result(),
                HumanMessage(content="never mind"), AIMessage(content="Okay")]
    assert transcript.web_search_status(messages) is None
    assert transcript.to_turns(messages)[-1].web_search_status is None


@pytest.mark.parametrize("followup, expected", [(False, "completed"), (True, None)])
def test_live_reply_matches_replay_for_current_user_turn(monkeypatch, followup, expected):
    messages = [HumanMessage(content="news"), call(), result(), AIMessage(content="News")]
    if followup:
        messages += [HumanMessage(content="tasks"), AIMessage(content="Tasks")]
    conversation = object.__new__(Conversation)
    conversation._settings = Settings()
    conversation._gate = SimpleNamespace(proposals=SimpleNamespace(batch=lambda _: []))
    conversation.thread_id = "chat-test"
    for method in ("_record_route", "_record_usage", "_record_stage"):
        monkeypatch.setattr(conversation, method, Mock())
    monkeypatch.setattr("chief_of_staff.agent.conversation.check_route", lambda *args: True)
    monkeypatch.setattr("chief_of_staff.agent.conversation.route_of", lambda *args: ("", "test"))
    reply = conversation._reply(messages, "batch-test")
    assert reply.web_search_status == expected
    assert transcript.to_turns(messages)[-1].web_search_status == expected
