# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The two endpoints that had no tests at all.

``POST /chat`` and ``POST /sync`` were not referenced anywhere in the API
suite, which matters more for these two than for most: chat is the surface
that can propose calendar writes, and sync is the one that starts a
multi-minute background job from a request that returns instantly.

``TestChatReportsRouting`` is the one worth keeping. ``routed_correctly:
False`` means the turn silently ran on the policy's fallback model instead of
the one its tag was assigned -- the failure this codebase treats as serious,
because it returns a perfectly plausible answer from the wrong model. If the
flag stops reaching the client, nothing breaks and nothing is logged; the UI
simply stops being able to say so.
"""

from __future__ import annotations

from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient
from openai import APIConnectionError, APIStatusError

from chief_of_staff.agent.conversation import Reply
from chief_of_staff.api.app import create_app
from chief_of_staff.api.deps import conversation_dep, db_dep, gate_dep, settings_dep
from chief_of_staff.calendar.args import Action
from chief_of_staff.calendar.gate import CalendarGate
from chief_of_staff.config import Settings
from chief_of_staff.storage.db import connect
from chief_of_staff.storage.migrate import migrate

TOKEN = "t" * 43
ME = "me@example.com"
MINE = "AAMkEventMine01"


@pytest.fixture(autouse=True)
def stored_token(monkeypatch):
    monkeypatch.setattr("chief_of_staff.api.security.current_token", lambda: TOKEN)


@pytest.fixture
def settings(tmp_path):
    return Settings(data_dir=tmp_path, api_port=8765)


@pytest.fixture
def db(tmp_path, settings):
    conn = connect(settings.db_path)
    migrate(conn)
    return conn


class FakeConversation:
    """Stands in for the agent. The route's job is to render a Reply, not to
    think, so the model never needs to run for this to be meaningful."""

    def __init__(self, reply: Reply, thread_id: str = "thread-1"):
        self.thread_id = thread_id
        self._reply = reply
        self.asked: list[str] = []
        # One entry per turn, including the empty string. The route must send
        # *something* for this argument on every call, so a list that is
        # shorter than `asked` is itself the bug.
        self.focused: list[str] = []

    def ask(self, message: str, *, focus_task_key: str = "") -> Reply:
        self.asked.append(message)
        self.focused.append(focus_task_key)
        return self._reply


def client_for(settings, db, reply, gate=None):
    app = create_app(settings, with_scheduler=False)
    conversation = FakeConversation(reply)
    app.dependency_overrides[db_dep] = lambda: db
    app.dependency_overrides[settings_dep] = lambda: settings
    app.dependency_overrides[conversation_dep] = lambda: conversation
    if gate is not None:
        app.dependency_overrides[gate_dep] = lambda: gate
    test_client = TestClient(app, base_url="http://127.0.0.1:8765")
    test_client.headers.update({"Authorization": f"Bearer {TOKEN}"})
    return test_client, conversation


class TestChat:
    def test_a_plain_answer_round_trips(self, settings, db):
        reply = Reply(text="Two things need you today.", tools_used=("list_tasks",))
        client, conversation = client_for(settings, db, reply)
        body = client.post("/chat", json={"message": "what needs me?"}).json()

        assert body["text"] == "Two things need you today."
        assert body["tools_used"] == ["list_tasks"]
        assert body["needs_approval"] is False
        assert body["proposals"] == []
        assert conversation.asked == ["what needs me?"]

    def test_tools_are_deduplicated_in_order(self, settings, db):
        """A turn often calls the same tool several times. The UI shows this
        as a list of what was consulted, not a call log."""
        reply = Reply(text="ok", tools_used=("get_task", "search_items", "get_task"))
        client, _ = client_for(settings, db, reply)
        assert client.post("/chat", json={"message": "hi"}).json()["tools_used"] == [
            "get_task",
            "search_items",
        ]

    def test_an_empty_message_is_refused(self, settings, db):
        client, _ = client_for(settings, db, Reply(text="unused"))
        assert client.post("/chat", json={"message": "   "}).status_code == 422

    def test_the_thread_id_comes_back_for_the_next_turn(self, settings, db):
        client, _ = client_for(settings, db, Reply(text="ok"))
        assert client.post("/chat", json={"message": "hi"}).json()["thread_id"]

    @pytest.mark.parametrize("disconnected", [False, True])
    def test_upstream_errors_end_the_activity_without_creating_a_session(
        self, settings, db, monkeypatch, disconnected
    ):
        client, conversation = client_for(settings, db, Reply(text="unused"))
        conversation._base_url = "http://fixture"
        request = httpx.Request("POST", "http://fixture/api/v1/chat/completions")
        error = (
            APIConnectionError(request=request) if disconnected
            else APIStatusError(
                "Provider key was rejected",
                response=httpx.Response(401, request=request), body=None,
            )
        )
        recorded = []

        def fail(*args, **kwargs):
            raise error

        monkeypatch.setattr(conversation, "ask", fail)
        monkeypatch.setattr(
            "chief_of_staff.api.routes.model_activities.coordinator",
            lambda base: SimpleNamespace(
                failed=lambda *args, **kwargs: recorded.append(kwargs)
            ),
        )
        response = client.post("/chat", json={"message": "hello"})
        assert response.status_code == 502
        assert recorded == [{"disconnected": disconnected}]
        assert db.execute("SELECT COUNT(*) FROM chat_sessions").fetchone()[0] == 0


class TestChatCarriesTheSelectedTask:
    """What the desktop has starred as its current task, for this turn only.

    The route is the only place the key can be dropped silently: the agent
    would answer perfectly well without it, so a pass-through that stopped
    working would look exactly like a model that ignored the context. Nothing
    else in the stack can notice.
    """

    def test_a_body_without_the_field_still_asks(self, settings, db):
        """The field is optional -- `cos chat` and every existing client send
        a body without it, and those turns must keep working."""
        client, conversation = client_for(settings, db, Reply(text="ok"))
        assert client.post("/chat", json={"message": "hi"}).status_code == 200
        assert conversation.focused == [""]

    def test_the_key_reaches_the_conversation(self, settings, db):
        client, conversation = client_for(settings, db, Reply(text="ok"))
        client.post("/chat", json={"message": "hi", "focus_task_key": "k1"})
        assert conversation.focused == ["k1"]


class TestChatReportsRouting:
    def test_a_fallback_turn_is_reported_as_one(self, settings, db):
        """See the module docstring. This flag is the only evidence the user
        has that an answer came from the wrong model."""
        reply = Reply(text="plausible", model="Qwen3-0.6B-GGUF", routed_correctly=False)
        client, _ = client_for(settings, db, reply)
        body = client.post("/chat", json={"message": "hi"}).json()
        assert body["routed_correctly"] is False
        assert body["model"] == "Qwen3-0.6B-GGUF"

    def test_a_correctly_routed_turn_says_so(self, settings, db):
        client, _ = client_for(settings, db, Reply(text="ok", model="amdoai.gpt-6-sol"))
        assert client.post("/chat", json={"message": "hi"}).json()["routed_correctly"]


class TestChatProposals:
    @pytest.fixture
    def gate(self, db, settings):
        class FakeGraph:
            def request(self, method, path, **kwargs):
                return {"id": MINE, "isOrganizer": True}

            def get(self, path, **kwargs):
                return self.request("GET", path)

            def me(self):
                return {"mail": ME}

        return CalendarGate(db, client=FakeGraph(), settings=settings, me=ME)

    def test_a_proposed_write_is_rendered_and_flagged(self, settings, db, gate):
        """Chat can propose a calendar change but never performs one. The
        response has to carry enough for the UI to show an approval card."""
        db.execute(
            """
            INSERT INTO items (item_key, source, kind, external_id, cluster_key,
                title, body, author, content_hash, first_seen_run, last_seen_run,
                last_seen_at, occurs_at, signals_json, raw_json)
            VALUES (?, 'outlook_calendar', 'event', ?, ?, 'Design review', '', ?,
                    'h', 'r0', 'r0', '2026-09-29T00:00:00Z', '2026-10-01T14:00:00Z',
                    '{"i_authored": true}', '{"attendees": []}')
            """,
            (f"outlook_calendar:event:{MINE}", MINE, f"calendar:{MINE}", ME),
        )
        proposal = gate.propose(
            Action.CANCEL, {"event_id": MINE}, thread_id="t", batch_id="b"
        )
        reply = Reply(text="I can cancel that.", proposals=(proposal,))
        client, _ = client_for(settings, db, reply, gate=gate)

        body = client.post("/chat", json={"message": "cancel it"}).json()
        assert body["needs_approval"] is True
        [rendered] = body["proposals"]
        assert rendered["proposal_id"] == proposal.proposal_id
        # `propose_` stripped: the wire says what it does, not which tool did it.
        assert rendered["action"] == "cancel"
        assert rendered["preview"]["headline"]
        assert rendered["text"]


class TestSync:
    """Patched at `api.routes.system.run_sync`, not at its definition.

    `system.py` does `from ...scheduler.jobs import run_sync` at module level,
    so the name the handler calls is bound in *that* module. Patching
    `scheduler.jobs.run_sync` leaves the handler's reference untouched -- the
    first version of this test did exactly that and kicked off a real sync
    against live Graph, GitHub and Teams from the test suite.
    """
    def test_it_answers_immediately_and_schedules_the_work(self, settings, db, monkeypatch):
        """A full pass takes minutes. Holding the request open would time out
        in any client and report nothing on the way, which is what /events is
        for -- so this must return before the run starts."""
        started: list[dict] = []
        monkeypatch.setattr(
            "chief_of_staff.api.routes.system.run_sync",
            lambda **kwargs: started.append(kwargs),
        )
        monkeypatch.setattr(
            "chief_of_staff.api.routes.system.for_collection", lambda _conn: [object()]
        )
        client, _ = client_for(settings, db, Reply(text="unused"))

        response = client.post("/sync")
        assert response.status_code == 200
        assert response.json() == {
            "started": True,
            "detail": "Watch /events for progress.",
        }
        assert started and started[0]["trigger"] == "manual"

    def test_it_refuses_sync_without_an_eligible_source(self, settings, db, monkeypatch):
        """A manual request must not claim it began when collection has nowhere to read."""
        from chief_of_staff.briefing.collect import NO_SOURCES_MESSAGE
        from chief_of_staff.scheduler.jobs import first_sync_started

        started: list[dict] = []
        monkeypatch.setattr(
            "chief_of_staff.api.routes.system.run_sync",
            lambda **kwargs: started.append(kwargs),
        )
        monkeypatch.setattr(
            "chief_of_staff.api.routes.system.for_collection",
            lambda _conn: [],
        )
        client, _ = client_for(settings, db, Reply(text="unused"))

        response = client.post("/sync")

        assert response.status_code == 409
        assert response.json()["detail"] == NO_SOURCES_MESSAGE
        assert started == []
        assert first_sync_started(db) is False

    def test_the_window_and_extract_flag_are_passed_through(
        self, settings, db, monkeypatch
    ):
        """`extract=false` is the index-only path -- fetch and index without
        running the model stages or writing a briefing."""
        started: list[dict] = []
        monkeypatch.setattr(
            "chief_of_staff.api.routes.system.run_sync",
            lambda **kwargs: started.append(kwargs),
        )
        monkeypatch.setattr(
            "chief_of_staff.api.routes.system.for_collection", lambda _conn: [object()]
        )
        client, _ = client_for(settings, db, Reply(text="unused"))

        client.post("/sync?hours=6&extract=false")
        assert started[0]["hours"] == 6
        assert started[0]["extract"] is False
