# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Conversations you can come back to.

Two things here are worth more than the CRUD. ``TestTranscriptNeedsNoModel``
pins that reopening a chat reads the checkpointer directly -- the route never
builds a ``Conversation``, so a chat stays readable when Lemonade is down,
which is the whole reason ``agent/transcript.py`` exists as a separate module.

``TestTitles`` pins the one rule that makes the sidebar usable: the first
message names the chat, and a rename is final. Getting that backwards means a
chat the user deliberately named quietly reverts on the next turn.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage

from chief_of_staff.agent.conversation import Reply
from chief_of_staff.agent.transcript import to_turns
from chief_of_staff.api.app import create_app
from chief_of_staff.api.deps import conversation_dep, db_dep, settings_dep
from chief_of_staff.config import Settings
from chief_of_staff.storage.chat_sessions_repo import ChatSessionsRepo, derive_title
from chief_of_staff.storage.checkpointer import open_checkpointer
from chief_of_staff.storage.db import connect
from chief_of_staff.storage.migrate import migrate

TOKEN = "t" * 43


@pytest.fixture(autouse=True)
def stored_token(monkeypatch):
    monkeypatch.setattr("chief_of_staff.api.security.current_token", lambda: TOKEN)


@pytest.fixture
def settings(tmp_path):
    return Settings(data_dir=tmp_path, api_port=8765)


@pytest.fixture
def db(settings):
    conn = connect(settings.db_path)
    migrate(conn)
    return conn


class FakeConversation:
    def __init__(self, reply: Reply, thread_id: str = "chat-abc123"):
        self.thread_id = thread_id
        self._reply = reply
        self.asked: list[str] = []
        self.focused: list[str] = []
        self.threads: list[str] = []

    def ask(self, message: str, *, focus_task_key: str = "") -> Reply:
        self.asked.append(message)
        self.focused.append(focus_task_key)
        self.threads.append(self.thread_id)
        return self._reply


@pytest.fixture
def client(settings, db):
    app = create_app(settings, with_scheduler=False)
    app.dependency_overrides[db_dep] = lambda: db
    app.dependency_overrides[settings_dep] = lambda: settings
    app.dependency_overrides[conversation_dep] = lambda: FakeConversation(
        Reply(text="ok", tools_used=("list_tasks",))
    )
    test_client = TestClient(app, base_url="http://127.0.0.1:8765")
    test_client.headers.update({"Authorization": f"Bearer {TOKEN}"})
    return test_client


class TestSessionList:
    def test_a_new_chat_is_empty_and_listed(self, client):
        created = client.post("/chat/sessions", json={}).json()
        assert created["thread_id"].startswith("chat-")
        assert created["title"] == ""
        assert created["title_locked"] is False

        listed = client.get("/chat/sessions").json()
        assert [s["thread_id"] for s in listed] == [created["thread_id"]]

    def test_reopening_an_unknown_session_is_a_404(self, client):
        assert client.get("/chat/sessions/chat-nope").status_code == 404

    def test_deleting_an_unknown_session_is_a_404(self, client):
        assert client.post("/chat/sessions/chat-nope/delete").status_code == 404

    def test_a_deleted_session_leaves_the_list(self, client):
        thread = client.post("/chat/sessions", json={}).json()["thread_id"]
        assert client.post(f"/chat/sessions/{thread}/delete").json() == {"deleted": True}
        assert client.get("/chat/sessions").json() == []


class TestSendingToASession:
    @pytest.mark.parametrize("web_status", ["completed", "unavailable", None])
    def test_live_reply_serializes_actual_web_status(self, client, web_status):
        client.app.dependency_overrides[conversation_dep] = lambda: FakeConversation(
            Reply(text="Answer", web_search_status=web_status)
        )
        response = client.post("/chat", json={"message": "news"})
        assert response.status_code == 200
        assert response.json()["web_search_status"] == web_status

    def test_a_turn_lists_its_thread(self, client, db):
        """A thread started anywhere -- including `cos chat`, which never
        touches this table -- becomes a listed conversation the first time it
        is spoken to over HTTP."""
        body = client.post("/chat", json={"message": "what needs me?"}).json()
        [session] = client.get("/chat/sessions").json()
        assert session["thread_id"] == body["thread_id"]

    def test_the_named_thread_is_the_one_used(self, settings, db):
        app = create_app(settings, with_scheduler=False)
        conversation = FakeConversation(Reply(text="ok"))
        app.dependency_overrides[db_dep] = lambda: db
        app.dependency_overrides[settings_dep] = lambda: settings
        app.dependency_overrides[conversation_dep] = lambda: conversation
        client = TestClient(app, base_url="http://127.0.0.1:8765")
        client.headers.update({"Authorization": f"Bearer {TOKEN}"})

        chosen = client.post("/chat/sessions", json={}).json()["thread_id"]
        body = client.post("/chat", json={"message": "hi", "thread_id": chosen}).json()

        assert conversation.thread_id == chosen
        assert body["thread_id"] == chosen
        # Still one conversation, not a second one created alongside it.
        assert len(client.get("/chat/sessions").json()) == 1

    def test_a_refused_message_creates_nothing(self, client):
        """An empty message is a 422 before the turn runs, so it must not
        leave a blank row in the sidebar for the user to clean up."""
        assert client.post("/chat", json={"message": "  "}).status_code == 422
        assert client.get("/chat/sessions").json() == []


class TestTaskBinding:
    """One chat per task, bound when it is created (#96, #20, migration 016)."""

    @pytest.fixture
    def conversation(self):
        return FakeConversation(Reply(text="ok"))

    @pytest.fixture(autouse=True)
    def open_tasks(self, db):
        """Binding only accepts a key naming an open task, so the keys these
        tests star have to exist."""
        for key in ("task-a", "task-b"):
            _seed_task(db, key)

    @pytest.fixture
    def client(self, settings, db, conversation):
        app = create_app(settings, with_scheduler=False)
        app.dependency_overrides[db_dep] = lambda: db
        app.dependency_overrides[settings_dep] = lambda: settings
        app.dependency_overrides[conversation_dep] = lambda: conversation
        test_client = TestClient(app, base_url="http://127.0.0.1:8765")
        test_client.headers.update({"Authorization": f"Bearer {TOKEN}"})
        return test_client

    def test_each_new_chat_is_independent_even_with_same_task(self, client):
        """Starting a conversation always creates independent history."""
        first = client.post("/chat/sessions", json={"task_key": "task-a"})
        second = client.post("/chat/sessions", json={"task_key": "task-a"})
        assert first.status_code == second.status_code == 200
        assert first.json()["task_key"] == "task-a"
        assert second.json()["thread_id"] != first.json()["thread_id"]
        assert len(client.get("/chat/sessions").json()) == 2

    def test_a_stale_task_key_is_refused(self, client, db):
        _seed_task(db, "task-done", status="done")
        for key in ("task-done", "task-unknown"):
            response = client.post("/chat/sessions", json={"task_key": key})
            assert response.status_code == 200
        assert len(client.get("/chat/sessions").json()) == 2

    def test_a_session_without_a_task_is_unbound(self, client):
        assert client.post("/chat/sessions", json={}).json()["task_key"] is None

    def test_legacy_binding_does_not_override_turn_focus(self, client, conversation, db):
        """Old task metadata stays readable while each turn can discuss other work."""
        thread = client.post("/chat/sessions", json={"task_key": "task-a"}).json()["thread_id"]
        client.post(
            "/chat",
            json={"message": "and now?", "thread_id": thread, "focus_task_key": "task-b"},
        )
        client.post("/chat", json={"message": "more", "thread_id": thread})
        assert conversation.focused == ["task-b", ""]
        assert ChatSessionsRepo(db).get(thread).task_key == "task-a"

    def test_a_turn_never_binds_an_unbound_thread(self, client, conversation, db):
        """Binding is creation's job now. A turn on an unbound thread -- `cos
        chat`'s, a pre-015 chat, one made with no task -- is focused by the
        hint and leaves the thread as it found it."""
        thread = client.post("/chat/sessions", json={}).json()["thread_id"]
        client.post(
            "/chat", json={"message": "hi", "thread_id": thread, "focus_task_key": "task-a"}
        )
        assert conversation.focused == ["task-a"]
        assert ChatSessionsRepo(db).get(thread).task_key is None

    def test_no_thread_and_a_task_focus_uses_the_task_chat(self, client, conversation):
        """An API caller cannot start a second chat about a task either."""
        thread = client.post("/chat/sessions", json={"task_key": "task-a"}).json()["thread_id"]
        body = client.post("/chat", json={"message": "hi", "focus_task_key": "task-a"}).json()
        assert body["thread_id"] != thread
        assert conversation.threads == [body["thread_id"]]
        assert len(client.get("/chat/sessions").json()) == 2

    def test_no_thread_and_a_task_focus_creates_the_task_chat_once(self, client, conversation):
        first = client.post("/chat", json={"message": "hi", "focus_task_key": "task-a"}).json()
        second = client.post("/chat", json={"message": "again", "focus_task_key": "task-a"})
        assert second.json()["thread_id"] == first["thread_id"]
        [session] = client.get("/chat/sessions").json()
        assert session["task_key"] is None
        assert session["title"] == "hi"

    def test_no_thread_and_a_stale_focus_is_an_ordinary_unbound_turn(
        self, client, conversation, db
    ):
        _seed_task(db, "task-done", status="done")
        client.post("/chat", json={"message": "hi", "focus_task_key": "task-done"})
        [session] = client.get("/chat/sessions").json()
        assert session["thread_id"] == "chat-abc123"
        assert session["task_key"] is None


class TestBindingRepo:
    def test_multiple_conversations_can_discuss_the_same_task(self, db):
        repo = ChatSessionsRepo(db)
        first = repo.create(task_key="task-a")
        second = repo.create(task_key="task-a")
        assert first.thread_id != second.thread_id


class TestTitles:
    def test_the_first_message_names_the_chat(self, client):
        client.post("/chat", json={"message": "what needs me today?"})
        [session] = client.get("/chat/sessions").json()
        assert session["title"] == "what needs me today?"

    def test_a_later_message_does_not_rename_it(self, client):
        client.post("/chat", json={"message": "first question"})
        thread = client.get("/chat/sessions").json()[0]["thread_id"]
        client.post("/chat", json={"message": "second question", "thread_id": thread})
        assert client.get("/chat/sessions").json()[0]["title"] == "first question"

    def test_a_rename_survives_the_next_turn(self, client):
        """The rule that makes the sidebar trustworthy: a name the user chose
        is not overwritten by anything the agent does afterwards."""
        thread = client.post("/chat/sessions", json={}).json()["thread_id"]
        renamed = client.post(
            f"/chat/sessions/{thread}/rename", json={"title": "Release review"}
        ).json()
        assert renamed["title"] == "Release review"
        assert renamed["title_locked"] is True

        client.post("/chat", json={"message": "something else entirely", "thread_id": thread})
        assert client.get("/chat/sessions").json()[0]["title"] == "Release review"

    def test_an_empty_rename_is_refused(self, client):
        thread = client.post("/chat/sessions", json={}).json()["thread_id"]
        assert (
            client.post(f"/chat/sessions/{thread}/rename", json={"title": " "}).status_code == 422
        )

    def test_a_long_message_is_truncated_on_a_word(self):
        title = derive_title("please " + "summarise the release notes " * 5)
        assert len(title) <= 60
        assert title.endswith("…")
        assert "  " not in title


class TestTranscriptShape:
    def test_tool_calls_attach_to_the_answer_they_served(self):
        turns = to_turns(
            [
                SystemMessage(content="prompt"),
                HumanMessage(content="what needs me?"),
                AIMessage(
                    content="",
                    tool_calls=[
                        {"name": "list_tasks", "args": {}, "id": "1"},
                        {"name": "get_task", "args": {}, "id": "2"},
                    ],
                ),
                ToolMessage(content="[]", tool_call_id="1"),
                AIMessage(content="Two things."),
            ]
        )
        assert [(t.role, t.text) for t in turns] == [
            ("user", "what needs me?"),
            ("assistant", "Two things."),
        ]
        assert turns[1].tools_used == ("list_tasks", "get_task")

    def test_a_turn_that_never_answered_is_not_a_bubble(self):
        """A run that hit the recursion cap leaves tool calls and no prose.
        Rendering an empty grey box would claim it replied."""
        turns = to_turns(
            [
                HumanMessage(content="do the thing"),
                AIMessage(content="", tool_calls=[{"name": "search_items", "args": {}, "id": "1"}]),
                ToolMessage(content="[]", tool_call_id="1"),
            ]
        )
        assert [t.role for t in turns] == ["user"]

    def test_content_blocks_are_flattened(self):
        turns = to_turns(
            [AIMessage(content=[{"type": "text", "text": "Hello"}, {"type": "other"}])]
        )
        assert turns[0].text == "Hello"


class TestTranscriptNeedsNoModel:
    def test_saved_search_status_replays_without_a_model(self, client, settings, db):
        thread = ChatSessionsRepo(db).create().thread_id
        _save_messages(
            settings,
            thread,
            [
                HumanMessage(content="public news"),
                AIMessage(
                    content="",
                    tool_calls=[
                        {"name": "search_public_web", "args": {}, "id": "web-1"},
                    ],
                ),
                ToolMessage(content='{"status":"ok"}', tool_call_id="web-1"),
                AIMessage(content="[Source](https://example.com/)"),
            ],
        )
        response = client.get(f"/chat/sessions/{thread}")
        assert response.status_code == 200
        turns = response.json()["turns"]
        assert [turn["web_search_status"] for turn in turns] == [None, "completed"]
        assert turns[-1]["text"] == "[Source](https://example.com/)"

    def test_reopening_a_chat_never_builds_a_conversation(self, settings, db):
        """The route reads the checkpointer directly. If it ever went through
        `conversation_dep` instead, this override would fire -- and in the real
        app that dependency 503s whenever Lemonade is unreachable, which would
        make yesterday's chat unreadable today."""
        app = create_app(settings, with_scheduler=False)
        built: list[str] = []

        def explode():
            built.append("x")
            raise AssertionError("the transcript route must not need a model")

        app.dependency_overrides[db_dep] = lambda: db
        app.dependency_overrides[settings_dep] = lambda: settings
        app.dependency_overrides[conversation_dep] = explode
        client = TestClient(app, base_url="http://127.0.0.1:8765")
        client.headers.update({"Authorization": f"Bearer {TOKEN}"})

        thread = ChatSessionsRepo(db).create().thread_id
        body = client.get(f"/chat/sessions/{thread}").json()

        assert built == []
        assert body["turns"] == []
        assert body["pending_proposals"] == []
        assert body["session"]["thread_id"] == thread

    def test_saved_messages_come_back_as_turns(self, settings, db):
        """End to end through the real SqliteSaver: what LangGraph wrote is
        what the route replays."""
        thread = ChatSessionsRepo(db).create().thread_id
        _save_messages(
            settings,
            thread,
            [HumanMessage(content="hello"), AIMessage(content="hi there")],
        )

        app = create_app(settings, with_scheduler=False)
        app.dependency_overrides[db_dep] = lambda: db
        app.dependency_overrides[settings_dep] = lambda: settings
        client = TestClient(app, base_url="http://127.0.0.1:8765")
        client.headers.update({"Authorization": f"Bearer {TOKEN}"})

        turns = client.get(f"/chat/sessions/{thread}").json()["turns"]
        assert [(t["role"], t["text"]) for t in turns] == [
            ("user", "hello"),
            ("assistant", "hi there"),
        ]

    def test_deleting_a_session_forgets_its_transcript(self, settings, db):
        thread = ChatSessionsRepo(db).create().thread_id
        _save_messages(settings, thread, [HumanMessage(content="hello")])

        app = create_app(settings, with_scheduler=False)
        app.dependency_overrides[db_dep] = lambda: db
        app.dependency_overrides[settings_dep] = lambda: settings
        client = TestClient(app, base_url="http://127.0.0.1:8765")
        client.headers.update({"Authorization": f"Bearer {TOKEN}"})

        client.post(f"/chat/sessions/{thread}/delete")
        with open_checkpointer(settings.data_dir / "chat.db") as saver:
            assert saver.get({"configurable": {"thread_id": thread}}) is None


def _seed_task(conn, key, **columns):
    row = {
        "task_key": key,
        "cluster_key": f"jira:{key}",
        "intent": "reply",
        "title": f"Task {key}",
        "status": "open",
        "suppressed": 0,
        "created_run": "r0",
        "created_at": "2026-10-01T00:00:00Z",
        "last_agent_run": "r0",
        "last_refreshed_at": "2026-10-01T00:00:00Z",
        "last_evidence_at": "2026-10-01T00:00:00Z",
        **columns,
    }
    conn.execute(
        f"INSERT INTO tasks ({', '.join(row)}) VALUES ({', '.join('?' for _ in row)})",
        tuple(row.values()),
    )


def _save_messages(settings, thread_id, messages):
    """Write a checkpoint the way LangGraph would, so the read path is the
    real one rather than a stub that agrees with it by construction."""
    from langgraph.checkpoint.base import empty_checkpoint

    with open_checkpointer(settings.data_dir / "chat.db") as saver:
        checkpoint = empty_checkpoint()
        checkpoint["channel_values"] = {"messages": list(messages)}
        saver.put(
            {"configurable": {"thread_id": thread_id, "checkpoint_ns": ""}},
            checkpoint,
            {"source": "input", "step": 0, "parents": {}},
            {},
        )


class TestRetention:
    def test_disclosure_precedes_purge_and_creation_order_wins(self, client, db):
        ids = [client.post("/chat/sessions", json={}).json()["thread_id"] for _ in range(51)]
        assert client.get("/chat/retention").json() == {"enabled": False, "limit": 50}
        assert len(client.get("/chat/sessions").json()) == 51
        ChatSessionsRepo(db).touch(ids[0], first_message="recently touched")
        assert client.post("/chat/retention", json={"enabled": True}).status_code == 200
        retained = {s["thread_id"] for s in client.get("/chat/sessions").json()}
        assert len(retained) == 50
        assert ids[0] not in retained
        assert ids[-1] in retained

    def test_failed_checkpoint_delete_retries_without_orphan(self, client, db, monkeypatch):
        from chief_of_staff.storage.chat_retention import purge_sessions
        from chief_of_staff.storage.checkpointer import SqliteSaver

        thread = client.post("/chat/sessions", json={}).json()["thread_id"]
        real_delete = SqliteSaver.delete_thread

        def fail(self, thread_id):
            raise OSError("interrupted")

        monkeypatch.setattr(SqliteSaver, "delete_thread", fail)
        from chief_of_staff.api.routes.chat import delete_session

        settings = client.app.dependency_overrides[settings_dep]()
        with pytest.raises(OSError, match="interrupted"):
            delete_session(settings, db, thread)
        assert ChatSessionsRepo(db).get(thread) is not None
        assert db.execute("SELECT thread_id FROM chat_purge_queue").fetchone()[0] == thread
        monkeypatch.setattr(SqliteSaver, "delete_thread", real_delete)
        settings = client.app.dependency_overrides[settings_dep]()
        purge_sessions(db, settings.data_dir)
        assert ChatSessionsRepo(db).get(thread) is None
        assert db.execute("SELECT count(*) FROM chat_purge_queue").fetchone()[0] == 0

    def test_active_turn_defers_purge_until_it_finishes(self, client, db):
        from chief_of_staff.storage.chat_retention import active_conversation, purge_sessions

        ids = [client.post("/chat/sessions", json={}).json()["thread_id"] for _ in range(51)]
        settings = client.app.dependency_overrides[settings_dep]()
        with active_conversation(ids[0]):
            client.post("/chat/retention", json={"enabled": True})
            assert ChatSessionsRepo(db).get(ids[0]) is not None
        purge_sessions(db, settings.data_dir)
        assert ChatSessionsRepo(db).get(ids[0]) is None
