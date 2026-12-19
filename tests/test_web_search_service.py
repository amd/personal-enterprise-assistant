# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Public search is isolated from task state and is replayed without networking."""

import json

import pytest

from chief_of_staff.storage.chat_sessions_repo import ChatSessionsRepo
from chief_of_staff.storage.db import connect
from chief_of_staff.storage.migrate import migrate
from chief_of_staff.storage.settings_repo import SettingsRepo
from chief_of_staff.web_search.service import execute, history


@pytest.fixture
def conn(tmp_path):
    db = connect(tmp_path / "cos.db")
    migrate(db)
    ChatSessionsRepo(db).create(thread_id="chat-test")
    yield db
    db.close()


def test_search_is_available_without_setup_and_ignores_legacy_disabled_setting(conn, monkeypatch):
    SettingsRepo(conn).set("web_search", {"enabled": False, "model": "obsolete-model"})
    calls = []

    def fake(query, *, model):
        calls.append((query, model))
        return {"status": "empty", "usage": {}}

    monkeypatch.setattr("chief_of_staff.web_search.gateway.search", fake)
    execute(conn, "chat-test", "python documentation")
    assert calls == [("python documentation", "gpt-4.1")]


def test_only_query_and_model_are_passed_and_results_survive_restart(conn, monkeypatch):
    captured = []

    def fake(query, *, model):
        captured.append((query, model))
        return {
            "status": "ok", "answer": "Public answer", "model": model,
            "citations": [{"title": "Docs", "url": "https://example.com/docs"}],
            "completed_searches": [{"type": "web_search_call", "status": "completed"}],
            "retrieved_at": "2026-11-20T16:00:00Z",
            "usage": {"input_tokens": 123, "output_tokens": 12,
                      "cached_input_tokens": 20},
        }

    monkeypatch.setattr("chief_of_staff.web_search.gateway.search", fake)
    result = execute(conn, "chat-test", "python documentation")
    assert captured == [("python documentation", "gpt-4.1")]
    assert result["result"]["citations"][0]["url"] == "https://example.com/docs"
    assert history(conn, "chat-test") == [result]
    assert len(captured) == 1
    usage = conn.execute("SELECT * FROM token_usage WHERE tag='web_search'").fetchone()
    assert (usage["input_tokens"], usage["cached_input_tokens"], usage["output_tokens"]) == (
        123, 20, 12
    )
    assert usage["placement"] == "cloud"
    session = ChatSessionsRepo(conn).get("chat-test")
    assert session is not None and session.task_key is None


def test_failure_is_persisted_without_retry(conn, monkeypatch):
    calls = []

    def timeout(query, *, model):
        calls.append(query)
        return {"status": "timeout", "error": "Search timed out", "usage": {}}

    monkeypatch.setattr("chief_of_staff.web_search.gateway.search", timeout)
    record = execute(conn, "chat-test", "python documentation")
    assert record["result"]["status"] == "timeout"
    assert len(history(conn, "chat-test")) == len(calls) == 1


def test_tool_is_always_available_and_saves_sources(conn, monkeypatch):
    from chief_of_staff.agent.tools.web import build_web_tools

    monkeypatch.setattr("chief_of_staff.web_search.gateway.search", lambda *a, **k: {
        "status": "no_search", "error": "No completed search", "usage": {}
    })
    tools = build_web_tools(conn, thread_id="chat-test")
    assert [tool.name for tool in tools] == ["web"]
    response = json.loads(tools[0].invoke({"action": "search", "query": "python docs"}))
    assert response["status"] == "no_search"
    assert "local" not in response
    assert len(history(conn, "chat-test")) == 1


def test_deleting_chat_also_deletes_web_evidence(conn, monkeypatch):
    monkeypatch.setattr("chief_of_staff.web_search.gateway.search", lambda *a, **k: {
        "status": "empty", "usage": {}, "error": "Empty answer"
    })
    execute(conn, "chat-test", "python docs")
    assert ChatSessionsRepo(conn).delete("chat-test")
    assert history(conn, "chat-test") == []


def test_deleted_chat_is_not_recreated_by_inflight_search(conn, monkeypatch):

    def deleting_search(*args, **kwargs):
        ChatSessionsRepo(conn).delete("chat-test")
        return {"status": "empty", "usage": {"input_tokens": 9}}

    monkeypatch.setattr("chief_of_staff.web_search.gateway.search", deleting_search)
    with pytest.raises(ValueError, match="deleted"):
        execute(conn, "chat-test", "python docs")
    assert ChatSessionsRepo(conn).get("chat-test") is None
    assert history(conn, "chat-test") == []
    assert conn.execute("SELECT input_tokens FROM token_usage").fetchone()[0] == 9
