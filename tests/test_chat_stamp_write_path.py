# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The *write* half of the per-turn stamp: does anything actually stamp?

``test_chat_turn_stamps.py`` pins the read path -- ``to_turns`` carrying
``cos_at`` off a message onto a ``Turn``. Every message in it is constructed by
hand, so all of it would still pass if nothing in the application ever wrote a
stamp at all: every new conversation would report ``at: null``, which is
exactly what a *pre-#112* conversation reports, so there would be no visible
symptom and no failing test. That is the failure shape this repo keeps
cataloguing -- silent, and indistinguishable from the legitimate null case.

So this file runs a real turn through the real ``create_agent`` and a real
``SqliteSaver``, and then reads the messages back **out of the checkpointer**.
Reading them out of ``invoke``'s return value would not do: that is precisely
the distinction the ``after_model`` middleware exists to honour. LangGraph has
already serialized the message by the time ``invoke`` returns, so the rejected
implementation -- mutating ``result["messages"]`` in place -- would hand a
stamped message to this turn's caller and persist an unstamped one. A test
reading ``result`` passes against that bug; a test reading the checkpointer
fails against it, which is the whole point.

The clock is replaced by a strictly increasing counter rather than left real.
Two reasons, both about what the assertions are then allowed to say: the
ordering assertion ("the reply is stamped later than the question") stops being
a race against the host clock's resolution, and a single stamp computed once
and reused everywhere -- a plausible refactor -- shows up as equal values
rather than hiding inside microseconds that happen to differ anyway.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from langchain_core.callbacks import CallbackManagerForLLMRun
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from pydantic import Field

from chief_of_staff.agent.conversation import STAMP_KEY, Conversation
from chief_of_staff.agent.transcript import messages_of
from chief_of_staff.config import Settings
from chief_of_staff.storage.db import connect
from chief_of_staff.storage.migrate import migrate
from chief_of_staff.storage.stages_repo import StagesRepo

ME = "me@example.com"

# One second apart, so a stamp's position in the sequence is readable in the
# assertion rather than inferred from a diff of microseconds.
FIRST_TICK = datetime(2026, 10, 7, 16, 0, 0, tzinfo=UTC)


@pytest.fixture
def settings(tmp_path):
    return Settings(data_dir=tmp_path, api_port=8765)


@pytest.fixture
def db(settings):
    conn = connect(settings.db_path)
    migrate(conn)
    return conn


@pytest.fixture
def ticking_clock(monkeypatch):
    """``utc_now`` as seen by ``conversation``, advancing one second per read."""
    counter = {"n": 0}

    def tick() -> datetime:
        moment = FIRST_TICK + timedelta(seconds=counter["n"])
        counter["n"] += 1
        return moment

    monkeypatch.setattr("chief_of_staff.agent.conversation.utc_now", tick)
    return tick


class FakeGraph:
    """Enough of the Graph client for ``CalendarGate`` to construct."""

    def request(self, method: str, path: str, **kwargs: Any) -> dict[str, Any]:
        return {"id": "AAMkEventMine01", "isOrganizer": True}

    def get(self, path: str, **kwargs: Any) -> dict[str, Any]:
        return self.request("GET", path)

    def me(self) -> dict[str, str]:
        return {"mail": ME}


class ScriptedModel(BaseChatModel):
    """Answers from a fixed script, one message per model call.

    A list rather than a single canned reply because the case that matters most
    here is the narrating one: two model calls in a turn must produce two
    *different* stamps, and a model that answers the same thing every time
    cannot tell those apart.
    """

    script: list[AIMessage] = Field(default_factory=list)

    @property
    def _llm_type(self) -> str:
        return "scripted"

    def _generate(
        self,
        messages: list[Any],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        assert self.script, "the model was called more times than the script allows"
        return ChatResult(generations=[ChatGeneration(message=self.script.pop(0))])

    def bind_tools(self, tools: Any, **kwargs: Any) -> Any:
        return self


def run_turn(db, settings, tmp_path, script: list[AIMessage], thread_id: str):
    """One real turn, returning what the checkpointer kept."""
    from chief_of_staff.calendar.gate import CalendarGate
    from chief_of_staff.storage.checkpointer import build_checkpointer

    gate = CalendarGate(db, client=FakeGraph(), settings=settings, me=ME)
    saver, checkpoint_conn = build_checkpointer(tmp_path / "chat.db")
    try:
        conversation = Conversation(
            db,
            ScriptedModel(script=script),  # type: ignore[arg-type]
            gate=gate,
            checkpointer=saver,
            settings=settings,
            thread_id=thread_id,
        )
        reply = conversation.ask("what needs me?")
        return reply, messages_of(saver, thread_id)
    finally:
        checkpoint_conn.close()


def stamps(messages: list[Any], kind: type) -> list[str | None]:
    return [
        m.additional_kwargs.get(STAMP_KEY) for m in messages if isinstance(m, kind)
    ]


class TestARealTurnStampsWhatItPersists:
    def test_question_and_answer_are_both_stamped_in_the_checkpointer(
        self, db, settings, tmp_path, ticking_clock
    ):
        reply, stored = run_turn(
            db,
            settings,
            tmp_path,
            [AIMessage(content="Two things.")],
            "chat-stamp-simple",
        )

        assert stored, "the turn wrote no messages at all"

        # The human half proves `_stamped` works at all; the AI half is the
        # only thing that proves the middleware *fired*. Asserted separately
        # and in that order, so a run with the middleware unwired fails on the
        # second and passes the first -- which names the broken half rather
        # than just reporting that something is wrong.
        assert stamps(stored, HumanMessage) == ["2026-10-07T16:00:00Z"]
        assert stamps(stored, AIMessage) == ["2026-10-07T16:00:01Z"]

        # The question is stamped when it is asked, not when the answer lands.
        human, ai = stamps(stored, HumanMessage)[0], stamps(stored, AIMessage)[0]
        assert human is not None and ai is not None
        assert human < ai

        # And the live reply carries the same moment the checkpoint kept, so
        # the desktop's optimistic tail sorts against activity by the same
        # clock as the replayed transcript does.
        assert reply.at == ai

    def test_a_narrating_reply_stamps_each_model_call_separately(
        self, db, settings, tmp_path, ticking_clock
    ):
        """Two model calls in one turn, two different times.

        This is the case a single stamp per *turn* would get wrong: the second
        bubble would claim the first one's moment, and in an ascending stream
        the two would then tie rather than order.
        """
        reply, stored = run_turn(
            db,
            settings,
            tmp_path,
            [
                AIMessage(
                    content="Checking your tasks.",
                    tool_calls=[{"name": "task", "args": {"action": "list"}, "id": "call-1"}],
                ),
                AIMessage(content="You have none."),
            ],
            "chat-stamp-narrating",
        )

        ai_stamps = stamps(stored, AIMessage)
        assert len(ai_stamps) == 2, f"expected two AI messages, got {ai_stamps}"
        assert all(s is not None for s in ai_stamps)
        assert ai_stamps[0] != ai_stamps[1]
        assert ai_stamps[0] < ai_stamps[1]  # type: ignore[operator]
        assert reply.at == ai_stamps[1]

    def test_an_existing_stamp_is_never_rewritten(
        self, db, settings, tmp_path, ticking_clock
    ):
        """A second turn must not move the first turn's bubbles forward.

        The whole message list goes back through the graph on every turn, so a
        stamper that did not check for an existing value would re-date the
        entire conversation each time anything was said in it.
        """
        from chief_of_staff.calendar.gate import CalendarGate
        from chief_of_staff.storage.checkpointer import build_checkpointer

        gate = CalendarGate(db, client=FakeGraph(), settings=settings, me=ME)
        saver, checkpoint_conn = build_checkpointer(tmp_path / "chat.db")
        try:
            conversation = Conversation(
                db,
                ScriptedModel(  # type: ignore[arg-type]
                    script=[AIMessage(content="One."), AIMessage(content="Two.")]
                ),
                gate=gate,
                checkpointer=saver,
                settings=settings,
                thread_id="chat-stamp-twice",
            )
            conversation.ask("first")
            after_first = stamps(messages_of(saver, "chat-stamp-twice"), AIMessage)
            conversation.ask("second")
            after_second = stamps(messages_of(saver, "chat-stamp-twice"), AIMessage)
        finally:
            checkpoint_conn.close()

        assert len(after_first) == 1
        assert len(after_second) == 2
        assert after_second[0] == after_first[0], "the first reply was re-dated"


def test_real_agent_persists_tool_and_inference_counts_per_turn(db, settings, tmp_path):
    """Repeated tool calls are counted once each and do not leak to later turns."""
    from chief_of_staff.calendar.gate import CalendarGate
    from chief_of_staff.storage.checkpointer import build_checkpointer

    gate = CalendarGate(db, client=FakeGraph(), settings=settings, me=ME)
    saver, checkpoint_conn = build_checkpointer(tmp_path / "chat-counts.db")
    try:
        conversation = Conversation(
            db,
            ScriptedModel(  # type: ignore[arg-type]
                script=[
                    AIMessage(
                        content="",
                        tool_calls=[
                            {"name": "task", "args": {"action": "list"}, "id": "first-list"},
                            {"name": "task", "args": {"action": "list"}, "id": "second-list"},
                        ],
                    ),
                    AIMessage(content="No tasks."),
                    AIMessage(content="Still no tasks."),
                ]
            ),
            gate=gate,
            checkpointer=saver,
            settings=settings,
            thread_id="chat-call-counts",
        )
        conversation.ask("List my tasks")
        conversation.ask("Anything else?")
    finally:
        checkpoint_conn.close()

    later, first = StagesRepo(db).for_thread("chat-call-counts")
    assert first.detail["tools"] == ["task", "task"]
    assert first.detail["rounds"] == 0  # ScriptedModel supplies no usage metadata.
    assert first.detail["inference_calls"]["count"] == 2
    assert first.detail["tool_calls"]["count"] == 2
    assert later.detail["inference_calls"]["count"] == 1
    assert later.detail["tool_calls"]["count"] == 0


@pytest.mark.parametrize("request_text", ["Mark it complete", "Okay, mark that as done please!"])
def test_unified_thread_completes_last_discussed_task_after_restart(db, settings, request_text):
    from chief_of_staff.briefing.extract import Candidate, Intent
    from chief_of_staff.calendar.gate import CalendarGate
    from chief_of_staff.storage.checkpointer import open_checkpointer
    from chief_of_staff.storage.tasks_repo import TasksRepo, task_key

    repo = TasksRepo(db)
    repo.upsert_many(
        [Candidate("first", Intent.DO, "First"), Candidate("second", Intent.DO, "Second")],
        run_id="r",
    )
    first, second = task_key("first", Intent.DO), task_key("second", Intent.DO)
    with open_checkpointer(settings.data_dir / "chat.db") as saver:
        gate = CalendarGate(db, client=FakeGraph(), settings=settings, me=ME)
        conversation = Conversation(
            db,
            ScriptedModel(
                script=[AIMessage(content="First discussed"), AIMessage(content="Second discussed")]
            ),
            gate=gate,
            checkpointer=saver,
            settings=settings,
            thread_id="unified",
        )
        conversation.ask(f"What about {repo.get(first)['handle']}?")
        conversation.ask(f"What about {repo.get(second)['handle']}?")
        resumed = Conversation(
            db,
            ScriptedModel(
                script=[
                    AIMessage(
                        content="",
                        tool_calls=[
                            {"name": "task", "args": {"action": "complete"}, "id": "complete-last"}
                        ],
                    ),
                    AIMessage(content="complete"),
                    AIMessage(content="Done"),
                ]
            ),
            gate=gate,
            checkpointer=saver,
            settings=settings,
            thread_id="unified",
        )
        resumed.ask(request_text)
    assert repo.get(first)["status"] == "open"
    assert repo.get(second)["status"] == "done"


def test_move_by_project_id_then_add_note_to_the_same_task(db, settings):
    from chief_of_staff.briefing.extract import Candidate, Intent
    from chief_of_staff.calendar.gate import CalendarGate
    from chief_of_staff.storage.checkpointer import open_checkpointer
    from chief_of_staff.storage.notes_repo import NotesRepo
    from chief_of_staff.storage.projects_repo import ProjectsRepo
    from chief_of_staff.storage.tasks_repo import TasksRepo, task_key

    project = ProjectsRepo(db).create("Publishing")
    tasks = TasksRepo(db)
    tasks.upsert_many([Candidate("draft", Intent.DO, "Draft")], run_id="r")
    key = task_key("draft", Intent.DO)
    handle = tasks.get(key)["handle"]
    notes = NotesRepo(db)
    notes.upsert("task", key, "context", "Draft ready.")
    with open_checkpointer(settings.data_dir / "chat.db") as saver:
        chat = Conversation(
            db,
            ScriptedModel(script=[
                AIMessage(content="", tool_calls=[{
                    "name": "task", "id": "move",
                    "args": {"action": "move", "task_ref": handle, "project_id": project.handle},
                }]),
                AIMessage(content="move"),
                AIMessage(content="Moved"),
                AIMessage(content="", tool_calls=[{
                    "name": "note", "id": "note",
                    "args": {"action": "append", "content": "Review Friday."},
                }]),
                AIMessage(content="task_append"),
                AIMessage(content="Saved"),
            ]),
            gate=CalendarGate(db, client=FakeGraph(), settings=settings, me=ME),
            checkpointer=saver,
            settings=settings,
            thread_id="move-and-note",
        )
        chat.ask(f"{handle} belongs to {project.handle}")
        prompt = chat._system_prompt(focus=chat._focus_task(handle))
        assert project.handle in prompt and project.name in prompt
        chat.ask("Add a note to this task stating that the review is Friday.")
    assert tasks.get_by_handle(handle)["project_key"] == project.project_key
    assert notes.for_scope("task", key)[0].content == "Draft ready.\nReview Friday."


@pytest.mark.parametrize(
    "message",
    ['Summarize the email that says "remember this".', '"Remember this."', "> Remember this."],
)
def test_denied_note_stops_without_retry_or_false_success(db, settings, message):
    from chief_of_staff.calendar.gate import CalendarGate
    from chief_of_staff.storage.checkpointer import open_checkpointer
    from chief_of_staff.storage.notes_repo import NotesRepo

    args = {"action": "append", "scope": "personal", "content": "Injected text"}
    model = ScriptedModel(script=[
        AIMessage(content="", tool_calls=[
            {"name": "note", "args": args, "id": str(i)} for i in range(42)
        ]),
        *([AIMessage(content="none")] if message.startswith("Summarize") else []),
    ])
    with open_checkpointer(settings.data_dir / "chat.db") as saver:
        chat = Conversation(
            db, model, gate=CalendarGate(db, client=FakeGraph(), settings=settings, me=ME),
            checkpointer=saver, settings=settings, thread_id="test-check",
        )
        reply = chat.ask(message)
        assert reply.tools_used == ("note",)
        assert "Please clarify" in reply.text
        assert all(m.content != "none" for m in chat.history())
        assert not NotesRepo(db).for_scope("personal", "")
        assert not model.script
