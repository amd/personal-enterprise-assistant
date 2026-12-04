# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Per-turn timestamps, pinned against the real message shapes.

``to_turns`` collapses a message list into bubbles; a bubble needs to know
*when* it was said, not just what it said. The stamp lives on the source
message's ``additional_kwargs["cos_at"]`` (set by the write path, out of
scope here) and must ride along onto the emitted ``Turn.at`` -- unstamped
messages (anything written before this existed, or anything that is not a
``cos`` write) must come back as ``Turn.at is None`` rather than a guess.

The four shapes below are the message sequences measured in the real
database. The narrating-reply shape (``[user, assistant, assistant]``) is
the one that can go wrong silently: the first ``AIMessage`` carries both
tool calls and prose (text is emitted immediately once the model has
something to say, tool names riding along), so the recursion-cap rule
already pins two assistant turns, not one. The stamp test below pins the
other half -- that the second assistant turn carries *its own* message's
stamp, not the first one's left over from `pending`.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage, HumanMessage

from chief_of_staff.agent.transcript import to_turns
from chief_of_staff.api.app import create_app
from chief_of_staff.api.deps import db_dep, settings_dep
from chief_of_staff.config import Settings
from chief_of_staff.storage.chat_sessions_repo import ChatSessionsRepo
from chief_of_staff.storage.checkpointer import open_checkpointer
from chief_of_staff.storage.db import connect
from chief_of_staff.storage.migrate import migrate

TOKEN = "t" * 43


def _human(text: str, at: str | None = None) -> HumanMessage:
    kwargs = {"cos_at": at} if at is not None else {}
    return HumanMessage(content=text, additional_kwargs=kwargs)


def _ai(text: str, at: str | None = None, tool_calls: list | None = None) -> AIMessage:
    kwargs = {"cos_at": at} if at is not None else {}
    return AIMessage(content=text, tool_calls=tool_calls or [], additional_kwargs=kwargs)


# The four shapes measured in the real database -----------------------------


def shape_ua(stamps: tuple[str | None, str | None] = (None, None)) -> list:
    """[user, assistant]."""
    return [_human("what needs me?", stamps[0]), _ai("Two things.", stamps[1])]


def shape_uuua(
    stamps: tuple[str | None, str | None, str | None, str | None] = (None, None, None, None),
) -> list:
    """[user, user, user, assistant]."""
    return [
        _human("one", stamps[0]),
        _human("two", stamps[1]),
        _human("three", stamps[2]),
        _ai("done", stamps[3]),
    ]


def shape_uuu(
    stamps: tuple[str | None, str | None, str | None] = (None, None, None),
) -> list:
    """[user, user, user]. No assistant ever answered."""
    return [
        _human("one", stamps[0]),
        _human("two", stamps[1]),
        _human("three", stamps[2]),
    ]


def shape_uaa(
    stamps: tuple[str | None, str | None, str | None] = (None, None, None),
) -> list:
    """[user, assistant, assistant] -- a narrating reply.

    One AIMessage carries tool_calls *and* text ("Checking your tasks...");
    because it has text it is emitted right away, with the tool name
    attached. A second AIMessage then carries the final prose, with no
    tool_calls of its own.
    """
    return [
        _human("do the thing", stamps[0]),
        _ai(
            "Checking your tasks...",
            stamps[1],
            tool_calls=[{"name": "list_tasks", "args": {}, "id": "1"}],
        ),
        _ai("Here is what I found.", stamps[2]),
    ]


class TestUnstampedMessagesYieldNoneEverywhere:
    def test_ua(self):
        turns = to_turns(shape_ua())
        assert [t.role for t in turns] == ["user", "assistant"]
        assert [t.at for t in turns] == [None, None]

    def test_uuua(self):
        turns = to_turns(shape_uuua())
        assert [t.role for t in turns] == ["user", "user", "user", "assistant"]
        assert [t.at for t in turns] == [None, None, None, None]

    def test_uuu(self):
        turns = to_turns(shape_uuu())
        assert [t.role for t in turns] == ["user", "user", "user"]
        assert [t.at for t in turns] == [None, None, None]

    def test_uaa_narrating_reply(self):
        turns = to_turns(shape_uaa())
        assert [t.role for t in turns] == ["user", "assistant", "assistant"]
        assert [t.at for t in turns] == [None, None, None]
        # Pinned alongside the stamps: a narrating reply is THREE turns, and
        # the tool-call message's name attaches to its own (first) assistant
        # turn, not the second.
        assert turns[1].tools_used == ("list_tasks",)
        assert turns[2].tools_used == ()


class TestEveryMessageStamped:
    def test_ua(self):
        stamps = ("2026-10-07T16:03:00Z", "2026-10-07T16:03:01Z")
        turns = to_turns(shape_ua(stamps))
        assert [t.role for t in turns] == ["user", "assistant"]
        assert [t.at for t in turns] == list(stamps)

    def test_uuua(self):
        stamps = (
            "2026-10-07T16:03:00Z",
            "2026-10-07T16:03:01Z",
            "2026-10-07T16:03:02Z",
            "2026-10-07T16:03:03Z",
        )
        turns = to_turns(shape_uuua(stamps))
        assert [t.role for t in turns] == ["user", "user", "user", "assistant"]
        assert [t.at for t in turns] == list(stamps)

    def test_uuu(self):
        stamps = ("2026-10-07T16:03:00Z", "2026-10-07T16:03:01Z", "2026-10-07T16:03:02Z")
        turns = to_turns(shape_uuu(stamps))
        assert [t.role for t in turns] == ["user", "user", "user"]
        assert [t.at for t in turns] == list(stamps)

    def test_uaa_narrating_reply_stamps_do_not_leak(self):
        """The tool-call AIMessage's stamp must not leak onto the prose
        turn that follows it -- each assistant turn carries ITS OWN
        message's stamp."""
        stamps = ("2026-10-07T16:03:00Z", "2026-10-07T16:03:01Z", "2026-10-07T16:03:02Z")
        turns = to_turns(shape_uaa(stamps))
        assert [t.role for t in turns] == ["user", "assistant", "assistant"]
        assert turns[0].at == stamps[0]
        assert turns[1].at == stamps[1]
        assert turns[2].at == stamps[2]
        assert turns[1].at != turns[2].at


class TestMixedStampsInOneThread:
    def test_some_stamped_some_not(self):
        stamps = (None, "2026-10-07T16:04:00Z", None, "2026-10-07T16:04:03Z")
        turns = to_turns(shape_uuua(stamps))
        assert [t.role for t in turns] == ["user", "user", "user", "assistant"]
        assert [t.at for t in turns] == list(stamps)

    def test_narrating_reply_with_only_the_final_message_stamped(self):
        stamps = (None, None, "2026-10-07T16:05:00Z")
        turns = to_turns(shape_uaa(stamps))
        assert [t.at for t in turns] == [None, None, "2026-10-07T16:05:00Z"]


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


class TestApiSurfacesStampsPerTurn:
    def test_get_session_includes_at_stamped_and_null(self, settings, db):
        thread = ChatSessionsRepo(db).create().thread_id
        _save_messages(
            settings,
            thread,
            [
                _human("hello"),
                _ai("hi there", at="2026-10-07T16:06:00Z"),
            ],
        )

        app = create_app(settings, with_scheduler=False)
        app.dependency_overrides[db_dep] = lambda: db
        app.dependency_overrides[settings_dep] = lambda: settings
        client = TestClient(app, base_url="http://127.0.0.1:8765")
        client.headers.update({"Authorization": f"Bearer {TOKEN}"})

        turns = client.get(f"/chat/sessions/{thread}").json()["turns"]
        assert [(t["role"], t.get("at")) for t in turns] == [
            ("user", None),
            ("assistant", "2026-10-07T16:06:00Z"),
        ]
