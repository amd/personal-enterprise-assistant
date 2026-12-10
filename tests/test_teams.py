# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The Teams connector.

Teams rides an API Microsoft does not support for third parties, so the tests
that matter most are the ones about *failing well*. ``TestDegradation`` asserts
that every way the path can break produces a flagged source with an honest
explanation rather than an exception -- because this connector will eventually
break, and when it does the other five must still produce a briefing.

``TestSenderId`` covers the reason ``chain_ids`` exists: Teams identifies people
by AAD object id and never by address, so the org chain cannot be matched the
way every other source matches it.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from chief_of_staff.connectors.base import AuthState, FetchContext, Outcome
from chief_of_staff.connectors.registry import safe_auth, safe_fetch
from chief_of_staff.connectors.teams import (
    HISTORY_MAX_PAGES,
    MAX_HISTORY_REQUESTS,
    REAL_THREAD_TYPES,
    TeamsConnector,
    is_readable,
    sender_id,
)
from chief_of_staff.errors import AuthError
from chief_of_staff.integrations.teams import skype_client
from chief_of_staff.integrations.teams.skype_client import (
    MessageHistory,
    SkypeClient,
    SkypeUnavailable,
    describe_failure,
)
from chief_of_staff.time_utils import Window

NOW = datetime(2026, 9, 24, 18, 0, tzinfo=UTC)
WINDOW = Window(NOW - timedelta(hours=24), NOW, 24, "default")
ME_ID = "bbbbbbbb-cccc-dddd-eeee-ffffffffffff"
BOSS_ID = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"


def ctx(chain_ids=None) -> FetchContext:
    return FetchContext(
        window=WINDOW, me="me@example.com", chain_ids=chain_ids or {}, max_items=50
    )


def conversation(
    *,
    thread_type: str = "chat",
    topic: str = "",
    author: str = BOSS_ID,
    content: str = "can you review this",
    composetime: str = "2026-09-24T17:46:58.3170000Z",
    message_type: str = "Text",
    conversation_id: str = "19:abc@thread.v2",
    message_id: str = "1790272018317",
    last_message: dict | None = ...,  # type: ignore[assignment]
) -> dict:
    message = (
        {
            "id": message_id,
            "content": content,
            "messagetype": message_type,
            "composetime": composetime,
            "imdisplayname": "Reed, Dana",
            "from": f"https://teams.microsoft.com/api/chatsvc/amer/v1/users/ME/contacts/8:orgid:{author}",
        }
        if last_message is ...
        else last_message
    )
    return {
        "id": conversation_id,
        "threadProperties": {"threadType": thread_type, "topic": topic},
        "lastMessage": message,
    }


class FakeSkype:
    def __init__(
        self, conversations=None, *, raises=None, configured=True, history=None, me=None
    ):
        self._conversations = conversations or []
        self._raises = raises
        self._configured = configured
        self._me = me
        # conversation id -> list of pages (newest first), or an exception.
        self._history = history or {}
        self.history_calls: list[tuple[str, datetime, int]] = []

    def is_configured(self) -> bool:
        return self._configured

    def session(self):
        if self._raises:
            raise self._raises
        return "token", "https://base/v1"

    def conversations(self, limit=50):
        if self._raises:
            raise self._raises
        return self._conversations[:limit]

    def self_id(self):
        return self._me

    def messages(self, conversation_id, since, *, page_size=50, max_pages=3):
        self.history_calls.append((conversation_id, since, max_pages))
        pages = self._history.get(conversation_id, [[]])
        if isinstance(pages, BaseException):
            raise pages
        taken = pages[:max_pages]
        collected = [m for page in taken for m in page]
        truncated = len(pages) > max_pages
        return MessageHistory(collected, truncated=truncated, pages=len(taken))


def message(
    message_id: str,
    content: str = "hello",
    composetime: str = "2026-09-24T17:00:00.0000000Z",
    *,
    message_type: str = "Text",
    author: str = BOSS_ID,
    name: str = "Reed, Dana",
) -> dict:
    return {
        "id": message_id,
        "content": content,
        "messagetype": message_type,
        "composetime": composetime,
        "imdisplayname": name,
        "from": f"https://teams.microsoft.com/api/chatsvc/amer/v1/users/ME/contacts/8:orgid:{author}",
    }


class FakeGraph:
    def __init__(self, names=None, *, raises=None):
        self._names = names or {}
        self._raises = raises
        self.calls: list[tuple[str, dict]] = []

    # Keyword-only and named exactly as GraphClient.request's, so a call the
    # real client would reject fails here too (see test_fake_graph_matches_real).
    def post(self, path, *, json_body=None):
        self.calls.append((path, json_body))
        if self._raises:
            raise self._raises
        return {
            "value": [
                {"id": i, "displayName": self._names[i]}
                for i in json_body["ids"]
                if i in self._names
            ]
        }


def test_fake_graph_matches_real():
    # Read from source, not the live class: other test modules swap Graph
    # fakes in, so the runtime signature depends on test order.
    import ast
    import inspect

    from chief_of_staff.integrations.graph import client as graph_client

    tree = ast.parse(inspect.getsource(graph_client))
    request = next(
        node
        for cls in tree.body
        if isinstance(cls, ast.ClassDef) and cls.name == "GraphClient"
        for node in cls.body
        if isinstance(node, ast.FunctionDef) and node.name == "request"
    )
    real = {arg.arg for arg in request.args.kwonlyargs}
    assert "json_body" in real
    fake = inspect.signature(FakeGraph.post).parameters
    for name, param in fake.items():
        if param.kind is inspect.Parameter.KEYWORD_ONLY:
            assert name in real, f"GraphClient.request has no {name!r} keyword"


def connector(client, graph=None) -> TeamsConnector:
    made = TeamsConnector.__new__(TeamsConnector)
    made._client = client  # type: ignore[assignment]
    made._graph = graph if graph is not None else FakeGraph()  # type: ignore[assignment]
    return made


class TestSenderId:
    def test_extracts_the_object_id_from_the_contact_url(self):
        url = f"https://teams.microsoft.com/api/chatsvc/amer/v1/users/ME/contacts/8:orgid:{ME_ID}"
        assert sender_id(url) == ME_ID

    def test_is_lowercased_for_lookup(self):
        assert sender_id(f"8:orgid:{ME_ID.upper()}") == ME_ID

    @pytest.mark.parametrize("value", [None, "", "8:orgid:not-a-guid", "https://example.com"])
    def test_absent_id_is_empty_not_an_error(self, value):
        assert sender_id(value) == ""


class TestReadable:
    @pytest.mark.parametrize("kind", ["Text", "RichText", "RichText/Html", "text"])
    def test_human_written_types(self, kind):
        assert is_readable({"messagetype": kind})

    @pytest.mark.parametrize(
        "kind", ["ThreadActivity/AddMember", "Event/Call", "Control/Typing", ""]
    )
    def test_control_messages_are_not_readable(self, kind):
        """Joins, calls and reactions are plumbing, not things a person said."""
        assert not is_readable({"messagetype": kind})


class TestFetch:
    def test_maps_a_chat_message(self):
        result = connector(FakeSkype([conversation()])).fetch(ctx())
        item = result.items[0]
        assert item.body == "can you review this"
        assert item.thread_key == "19:abc@thread.v2"
        assert item.external_id == "19:abc@thread.v2:1790272018317"

    def test_item_id_is_per_message_not_per_conversation(self):
        """A new message in the same chat is a new item. Keying by conversation
        would silently overwrite yesterday's message with today's."""
        a = connector(FakeSkype([conversation(message_id="1")])).fetch(ctx()).items[0]
        b = connector(FakeSkype([conversation(message_id="2")])).fetch(ctx()).items[0]
        assert a.external_id != b.external_id
        assert a.thread_key == b.thread_key

    def test_topic_becomes_the_title(self):
        item = connector(FakeSkype([conversation(topic="OSS Weekly")])).fetch(ctx()).items[0]
        assert item.title == "OSS Weekly"

    def test_untitled_chat_names_the_person(self):
        item = connector(FakeSkype([conversation()])).fetch(ctx()).items[0]
        assert item.title == "Chat with Reed, Dana"

    @pytest.mark.parametrize(
        "thread_type", ["streamofnotifications", "streamofcalllogs", "streamofmentions"]
    )
    def test_system_streams_are_skipped(self, thread_type):
        """These duplicate content already surfaced elsewhere."""
        result = connector(FakeSkype([conversation(thread_type=thread_type)])).fetch(ctx())
        assert result.items == []
        assert result.stats["skipped_thread_type"] == 1

    @pytest.mark.parametrize("thread_type", sorted(REAL_THREAD_TYPES))
    def test_real_thread_types_are_kept(self, thread_type):
        result = connector(FakeSkype([conversation(thread_type=thread_type)])).fetch(ctx())
        assert len(result.items) == 1

    def test_messages_before_the_window_are_dropped(self):
        old = conversation(composetime="2026-09-20T10:00:00.0000000Z")
        result = connector(FakeSkype([old])).fetch(ctx())
        assert result.items == []
        assert result.stats["skipped_outside_window"] == 1

    def test_empty_conversation_is_skipped(self):
        result = connector(FakeSkype([conversation(last_message={})])).fetch(ctx())
        assert result.items == []

    def test_seven_digit_fractional_seconds_parse(self):
        """Teams emits 7 digits; fromisoformat accepts at most 6."""
        item = connector(FakeSkype([conversation()])).fetch(ctx()).items[0]
        assert item.created_at == datetime(2026, 9, 24, 17, 46, 58, 317000, tzinfo=UTC)

    def test_unparseable_time_is_dropped_not_crashed(self):
        bad = conversation(composetime="whenever")
        assert connector(FakeSkype([bad])).fetch(ctx()).items == []


class TestSignals:
    def test_chain_resolves_by_object_id(self):
        """The whole reason chain_ids exists -- Teams never gives an address."""
        item = connector(FakeSkype([conversation()])).fetch(ctx({BOSS_ID: 1})).items[0]
        assert item.signals.from_chain
        assert item.signals.chain_distance == 1

    def test_unknown_sender_has_no_distance(self):
        item = connector(FakeSkype([conversation()])).fetch(ctx()).items[0]
        assert not item.signals.from_chain
        assert item.signals.chain_distance is None

    def test_my_own_message_is_authored(self):
        item = connector(FakeSkype([conversation(author=ME_ID)])).fetch(ctx({ME_ID: 0})).items[0]
        assert item.signals.i_authored
        assert not item.signals.awaiting_me

    def test_direct_chat_from_someone_else_is_awaiting_me(self):
        item = connector(FakeSkype([conversation()])).fetch(ctx()).items[0]
        assert item.signals.awaiting_me

    def test_group_threads_are_not_awaiting_me(self):
        """A topic or meeting thread is a broadcast surface; being in it is not
        someone waiting on you."""
        item = connector(FakeSkype([conversation(thread_type="topic")])).fetch(ctx()).items[0]
        assert not item.signals.awaiting_me

    def test_mentions_me_is_not_claimed(self):
        """Detecting a mention needs message history, which one conversation
        list does not carry. False rather than guessed."""
        item = connector(FakeSkype([conversation(content="hey @me")])).fetch(ctx()).items[0]
        assert not item.signals.mentions_me


class TestDegradation:
    """This path will break one day. It must break quietly."""

    def test_unsupported_api_failure_is_reported_not_raised(self):
        client = FakeSkype(raises=SkypeUnavailable("authsvc/authz returned HTTP 404"))
        result = connector(client).fetch(ctx())
        assert result.outcome is Outcome.FAILED
        assert "does not support" in result.error

    def test_auth_status_says_unavailable_not_forbidden(self):
        """The user cannot fix this, so it must not read like a permission
        problem they should go and solve."""
        client = FakeSkype(raises=SkypeUnavailable("gone"))
        status = connector(client).check_auth()
        assert status.state is AuthState.UNAVAILABLE
        assert "unaffected" in status.remedy

    def test_sign_in_problems_stay_distinguishable(self):
        client = FakeSkype(raises=AuthError("graph", "expired"))
        status = connector(client).check_auth()
        assert status.state is AuthState.EXPIRED
        assert status.remedy == "cos auth graph"

    def test_not_signed_in(self):
        status = connector(FakeSkype(configured=False)).check_auth()
        assert status.state is AuthState.NEEDS_SIGN_IN

    @pytest.mark.parametrize("exc", [SystemExit(1), RuntimeError("boom"), TimeoutError("slow")])
    def test_nothing_escapes_safe_fetch(self, exc):
        assert not safe_fetch(connector(FakeSkype(raises=exc)), ctx()).ok

    def test_nothing_escapes_safe_auth(self):
        assert safe_auth(connector(FakeSkype(raises=SystemExit(1)))).state is AuthState.UNKNOWN

    def test_failure_description_names_the_real_cause(self):
        """"Teams is broken" is unhelpful; naming the unsupported API tells the
        user this is expected and not theirs to fix."""
        text = describe_failure(SkypeUnavailable("HTTP 410"))
        assert "internal API" in text
        assert "without notice" in text

    def test_malformed_conversations_are_skipped_individually(self):
        result = connector(FakeSkype([conversation(), {"id": "x"}, {}])).fetch(ctx())
        assert len(result.items) == 1

CHAT = "19:abc@thread.v2"
LINK = "https://base/v1/users/ME/conversations/19%3Aabc%40thread.v2/messages?syncState=x"


class TestHistory:
    """A chat between syncs is more than its last message (#163)."""

    def test_two_messages_between_syncs_both_become_items(self):
        """The case that motivated this: an alarm, then a retraction under it.
        lastMessage alone would only ever show the retraction."""
        escaped = message("1", "blurpy escaped", "2026-09-24T17:40:00.0000000Z")
        ignore = message("2", "please ignore", "2026-09-24T17:46:58.3170000Z")
        chat = conversation(message_id="2", content="please ignore")
        client = FakeSkype([chat], history={CHAT: [[ignore, escaped]]})
        result = connector(client).fetch(ctx())
        assert [i.body for i in result.items] == ["blurpy escaped", "please ignore"]
        assert [i.external_id for i in result.items] == [f"{CHAT}:1", f"{CHAT}:2"]
        assert result.stats["history_requests"] == 1
        assert result.stats["history_messages"] == 2
        assert client.history_calls == [(CHAT, WINDOW.start, HISTORY_MAX_PAGES)]

    def test_chat_outside_the_window_makes_no_history_request(self):
        old = conversation(composetime="2026-09-20T10:00:00.0000000Z")
        client = FakeSkype([old], history={CHAT: [[message("9")]]})
        result = connector(client).fetch(ctx())
        assert client.history_calls == []
        assert result.items == []
        assert result.stats["history_requests"] == 0

    def test_last_message_and_history_are_deduplicated(self):
        last = conversation()
        same = message("1790272018317", "can you review this", "2026-09-24T17:46:58.3170000Z")
        result = connector(FakeSkype([last], history={CHAT: [[same]]})).fetch(ctx())
        assert len(result.items) == 1

    def test_resync_over_the_same_window_yields_the_same_ids(self):
        pages = {CHAT: [[message("2"), message("1", composetime="2026-09-24T16:00:00Z")]]}
        chat = conversation(message_id="2")
        first = connector(FakeSkype([chat], history=pages)).fetch(ctx())
        second = connector(FakeSkype([chat], history=pages)).fetch(ctx())
        ids = [i.external_id for i in first.items]
        assert ids == [i.external_id for i in second.items]
        assert len(ids) == len(set(ids)) == 2

    def test_history_older_than_the_window_is_not_emitted(self):
        stale = message("0", "last week", "2026-09-20T10:00:00.0000000Z")
        result = connector(FakeSkype([conversation()], history={CHAT: [[stale]]})).fetch(ctx())
        assert [i.body for i in result.items] == ["can you review this"]

    def test_non_readable_history_is_skipped(self):
        join = message("5", "<addmember/>", message_type="ThreadActivity/AddMember")
        call = message("6", "", message_type="Event/Call")
        text = message("7", "real words", message_type="RichText/Html")
        client = FakeSkype([conversation()], history={CHAT: [[join, call, text]]})
        bodies = {i.body for i in connector(client).fetch(ctx()).items}
        assert bodies == {"real words", "can you review this"}

    def test_control_last_message_still_fetches_history(self):
        """A reaction after a question is activity in the window; the question
        before it must not be lost because the last thing was not text."""
        chat = conversation(message_type="Control/Typing", content="")
        question = message("3", "are you free at 3?")
        result = connector(FakeSkype([chat], history={CHAT: [[question]]})).fetch(ctx())
        assert [i.body for i in result.items] == ["are you free at 3?"]

    @pytest.mark.parametrize(
        "exc", [SkypeUnavailable("HTTP 404"), RuntimeError("boom"), SystemExit(1)]
    )
    def test_history_failure_keeps_the_last_message(self, exc):
        client = FakeSkype([conversation()], history={CHAT: exc})
        result = connector(client).fetch(ctx())
        assert result.outcome is Outcome.OK
        assert [i.body for i in result.items] == ["can you review this"]
        assert result.stats["history_failed"] == 1

    def test_keyboard_interrupt_is_not_swallowed(self):
        client = FakeSkype([conversation()], history={CHAT: KeyboardInterrupt()})
        with pytest.raises(KeyboardInterrupt):
            connector(client).fetch(ctx())

    def test_per_chat_page_cap_truncates(self):
        pages = [[message(f"{p}-{n}", composetime=f"2026-09-24T{17 - p:02d}:{50 - n:02d}:00Z")
                  for n in range(2)] for p in range(HISTORY_MAX_PAGES + 2)]
        client = FakeSkype([conversation()], history={CHAT: pages})
        result = connector(client).fetch(ctx())
        assert result.stats["history_requests"] == HISTORY_MAX_PAGES
        assert result.stats["history_truncated"] == 1
        assert result.stats["history_messages"] == HISTORY_MAX_PAGES * 2
        assert len(result.items) == HISTORY_MAX_PAGES * 2 + 1

    def test_per_sync_request_cap_falls_back_to_last_message(self):
        chats = 15
        convs = [
            conversation(conversation_id=f"19:c{i}@thread.v2", message_id=f"last{i}")
            for i in range(chats)
        ]
        # Every chat offers more pages than the per-chat cap.
        history = {
            f"19:c{i}@thread.v2": [[message(f"{i}-{p}")] for p in range(HISTORY_MAX_PAGES + 1)]
            for i in range(chats)
        }
        client = FakeSkype(convs, history=history)
        result = connector(client).fetch(ctx())
        stats = result.stats
        assert stats["history_requests"] == MAX_HISTORY_REQUESTS
        served = MAX_HISTORY_REQUESTS // HISTORY_MAX_PAGES
        assert len(client.history_calls) == served
        assert stats["history_skipped_cap"] == chats - served
        assert stats["history_truncated"] == served
        # Capped chats still contribute their last message.
        ids = {i.external_id for i in result.items}
        assert all(f"19:c{i}@thread.v2:last{i}" in ids for i in range(chats))

    def test_sync_cap_shrinks_the_last_chats_allowance(self, monkeypatch):
        monkeypatch.setattr("chief_of_staff.connectors.teams.MAX_HISTORY_REQUESTS", 4)
        convs = [conversation(conversation_id=f"19:c{i}@thread.v2") for i in range(3)]
        history = {f"19:c{i}@thread.v2": [[message("x")]] * 5 for i in range(3)}
        client = FakeSkype(convs, history=history)
        result = connector(client).fetch(ctx())
        assert [c[2] for c in client.history_calls] == [HISTORY_MAX_PAGES, 1]
        assert result.stats["history_requests"] == 4
        assert result.stats["history_skipped_cap"] == 1


class RecordingSkype(SkypeClient):
    """SkypeClient with ``get`` replaced by canned pages keyed by path."""

    def __init__(self, pages):
        self._pages = pages
        self.calls: list[tuple[str, dict | None]] = []

    def get(self, path, params=None):
        self.calls.append((path, params))
        return self._pages[path]


def page(messages, link=""):
    return {"messages": messages, "_metadata": {"backwardLink": link} if link else {}}


FIRST = "/users/ME/conversations/19%3Aabc%40thread.v2/messages"


class TestClientHistory:
    def test_first_request_shape(self):
        client = RecordingSkype({FIRST: page([message("1")])})
        client.messages(CHAT, WINDOW.start, page_size=50)
        path, params = client.calls[0]
        assert path == FIRST
        assert params == {
            "view": skype_client.HISTORY_VIEW,
            "pageSize": "50",
            "startTime": str(int(WINDOW.start.timestamp() * 1000)),
        }

    def test_follows_backward_link_until_it_passes_since(self):
        p2 = "https://base/v1/p2"
        p3 = "https://base/v1/p3"
        client = RecordingSkype({
            FIRST: page([message("4", composetime="2026-09-24T17:00:00Z")], LINK),
            LINK: page([message("3", composetime="2026-09-24T12:00:00Z")], p2),
            p2: page([message("2", composetime="2026-09-23T10:00:00Z")], p3),
            p3: page([message("1")]),
        })
        result = client.messages(CHAT, WINDOW.start, max_pages=5)
        assert [c[0] for c in client.calls] == [FIRST, LINK, p2]
        assert client.calls[1][1] is None  # the link carries its own query
        assert [m["id"] for m in result.messages] == ["4", "3", "2"]
        assert not result.truncated
        assert result.pages == 3

    def test_stops_without_a_backward_link(self):
        client = RecordingSkype({FIRST: page([message("1")])})
        result = client.messages(CHAT, WINDOW.start)
        assert result.pages == 1 and not result.truncated

    def test_page_cap_reports_truncation(self):
        client = RecordingSkype({
            FIRST: page([message("2")], LINK),
            LINK: page([message("1")], "https://base/v1/more"),
        })
        result = client.messages(CHAT, WINDOW.start, max_pages=2)
        assert result.pages == 2
        assert result.truncated

    def test_paging_link_to_another_host_is_refused(self):
        """The request carries the Skype token; a link from a response body
        must not be able to send it elsewhere."""
        with pytest.raises(SkypeUnavailable):
            skype_client._resolve("https://teams.microsoft.com/api", "https://evil.example/x")
        assert skype_client._resolve("https://base/v1", LINK) == LINK
        assert skype_client._resolve("https://base/v1", "/x") == "https://base/v1/x"


OTHER_ID = "11111111-2222-3333-4444-555555555555"
DM = f"19:{OTHER_ID}_{ME_ID}@unq.gbl.spaces"
ME_NAME = "Self, User"
OTHER_NAME = "Other, User"


def dm(last: dict, conversation_id: str = DM) -> dict:
    return {
        "id": conversation_id,
        "threadProperties": {"threadType": "chat", "productThreadType": "OneToOneChat"},
        "lastMessage": last,
    }


def mine(message_id: str, content: str = "sure", composetime: str = "2026-09-24T17:30:00Z"):
    return message(message_id, content, composetime, author=ME_ID, name=ME_NAME)


def theirs(
    message_id: str, content: str = "can you check?", composetime: str = "2026-09-24T17:00:00Z"
):
    return message(message_id, content, composetime, author=OTHER_ID, name=OTHER_NAME)


class TestOneToOneTitles:
    """A 1:1 chat is named after the other person, never after the user (#163)."""

    def test_user_had_the_last_word(self):
        graph = FakeGraph()
        client = FakeSkype([dm(mine("2"))], history={DM: [[mine("2"), theirs("1")]]})
        result = connector(client, graph).fetch(ctx({ME_ID: 0}))
        assert {i.title for i in result.items} == {f"Chat with {OTHER_NAME}"}
        assert len(result.items) == 2
        assert graph.calls == []
        assert result.items[0].raw["counterpart_aad_id"] == OTHER_ID
        assert result.items[0].raw["counterpart_name"] == OTHER_NAME

    def test_other_person_had_the_last_word(self):
        graph = FakeGraph()
        client = FakeSkype([dm(theirs("1"))])
        result = connector(client, graph).fetch(ctx({ME_ID: 0}))
        assert [i.title for i in result.items] == [f"Chat with {OTHER_NAME}"]
        assert graph.calls == []
        assert result.stats["title_lookups"] == 0

    def test_name_from_graph_when_they_never_spoke_in_window(self):
        graph = FakeGraph({OTHER_ID: OTHER_NAME})
        client = FakeSkype([dm(mine("2"))], history={DM: [[mine("2"), mine("1")]]})
        result = connector(client, graph).fetch(ctx({ME_ID: 0}))
        assert {i.title for i in result.items} == {f"Chat with {OTHER_NAME}"}
        assert graph.calls == [
            ("/directoryObjects/getByIds", {"ids": [OTHER_ID], "types": ["user"]})
        ]
        assert result.stats["title_lookups"] == 1
        assert result.stats["title_lookup_failed"] == 0

    def test_one_graph_call_for_every_unresolved_chat(self):
        third = "99999999-8888-7777-6666-555555555555"
        other_dm = f"19:{ME_ID}_{third}@unq.gbl.spaces"
        graph = FakeGraph({OTHER_ID: OTHER_NAME, third: "Third, User"})
        client = FakeSkype([dm(mine("1")), dm(mine("2"), other_dm)])
        result = connector(client, graph).fetch(ctx({ME_ID: 0}))
        assert len(graph.calls) == 1
        assert sorted(graph.calls[0][1]["ids"]) == sorted([OTHER_ID, third])
        assert sorted(i.title for i in result.items) == [
            f"Chat with {OTHER_NAME}", "Chat with Third, User"
        ]

    @pytest.mark.parametrize("exc", [RuntimeError("boom"), SystemExit(1)])
    def test_graph_failure_never_titles_the_chat_after_me(self, exc):
        client = FakeSkype([dm(mine("1"))])
        result = connector(client, FakeGraph(raises=exc)).fetch(ctx({ME_ID: 0}))
        assert result.outcome is Outcome.OK
        assert [i.title for i in result.items] == ["Teams conversation"]
        assert ME_NAME not in result.items[0].title
        assert result.stats["title_lookup_failed"] == 1

    def test_unresolved_name_never_titles_the_chat_after_me(self):
        result = connector(FakeSkype([dm(mine("1"))]), FakeGraph()).fetch(ctx({ME_ID: 0}))
        assert [i.title for i in result.items] == ["Teams conversation"]

    def test_self_comes_from_the_skype_token_without_a_chain(self):
        client = FakeSkype([dm(mine("2"))], history={DM: [[theirs("1")]]}, me=ME_ID)
        result = connector(client).fetch(ctx())
        assert {i.title for i in result.items} == {f"Chat with {OTHER_NAME}"}
        by_id = {i.external_id: i for i in result.items}
        assert by_id[f"{DM}:2"].signals.i_authored
        assert not by_id[f"{DM}:1"].signals.i_authored

    def test_self_unknown_keeps_the_old_behaviour(self):
        graph = FakeGraph()
        result = connector(FakeSkype([dm(theirs("1"))]), graph).fetch(ctx())
        assert [i.title for i in result.items] == [f"Chat with {OTHER_NAME}"]
        assert graph.calls == []

    def test_group_chat_topic_is_unchanged(self):
        chat = conversation(topic="OSS Weekly", conversation_id=DM, author=ME_ID)
        graph = FakeGraph({OTHER_ID: OTHER_NAME})
        result = connector(FakeSkype([chat]), graph).fetch(ctx({ME_ID: 0}))
        assert [i.title for i in result.items] == ["OSS Weekly"]
        assert graph.calls == []

    def test_untitled_group_chat_is_unchanged(self):
        graph = FakeGraph()
        result = connector(FakeSkype([conversation()]), graph).fetch(ctx({ME_ID: 0}))
        assert [i.title for i in result.items] == ["Chat with Reed, Dana"]
        assert graph.calls == []


class TestSelfId:
    def _client(self, token):
        made = SkypeClient.__new__(SkypeClient)
        made.session = lambda: (token, "https://base/v1")  # type: ignore[method-assign]
        return made

    @staticmethod
    def _jwt(claims):
        import base64
        import json

        body = base64.urlsafe_b64encode(json.dumps(claims).encode()).rstrip(b"=").decode()
        return f"eyJhbGciOiJub25lIn0.{body}.sig"

    def test_reads_the_skypeid_claim(self):
        token = self._jwt({"skypeid": f"orgid:{ME_ID.upper()}"})
        assert self._client(token).self_id() == ME_ID

    @pytest.mark.parametrize("token", ["", "not-a-jwt", "a.%%%.c"])
    def test_garbage_is_none_not_an_error(self, token):
        assert self._client(token).self_id() is None

    def test_missing_claim_is_none(self):
        assert self._client(self._jwt({"sub": "x"})).self_id() is None

    def test_session_failure_is_none(self):
        made = SkypeClient.__new__(SkypeClient)

        def boom():
            raise SkypeUnavailable("gone")

        made.session = boom  # type: ignore[method-assign]
        assert made.self_id() is None