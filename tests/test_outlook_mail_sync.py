# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""A new Outlook message reaches task processing on the next normal collection pass."""

from __future__ import annotations

import json
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from unittest.mock import Mock

from chief_of_staff.briefing import collect as collector
from chief_of_staff.config import Tag
from chief_of_staff.connectors.base import FetchContext, Outcome
from chief_of_staff.connectors.outlook_mail import PREFER_TEXT, OutlookMailConnector
from chief_of_staff.errors import CosError
from chief_of_staff.integrations.graph.client import GraphClient
from chief_of_staff.models.router import Completion
from chief_of_staff.storage.db import connect
from chief_of_staff.storage.items_repo import ItemsRepo
from chief_of_staff.storage.migrate import migrate
from chief_of_staff.storage.runs_repo import RunsRepo
from chief_of_staff.storage.scopes_repo import ScopesRepo
from chief_of_staff.storage.tasks_repo import TasksRepo
from chief_of_staff.time_utils import Window, isoformat, parse_iso

MAILBOX = "owner@example.test"
FIRST_SYNC = datetime(2026, 11, 18, 9, tzinfo=UTC)
SECOND_SYNC = FIRST_SYNC + timedelta(hours=1)


def message(message_id: str, conversation_id: str, received_at: datetime, *, body: str) -> dict:
    return {
        "id": message_id,
        "conversationId": conversation_id,
        "subject": "Review the project plan",
        "from": {"emailAddress": {"address": "colleague@example.test", "name": "Colleague"}},
        "toRecipients": [{"emailAddress": {"address": MAILBOX}}],
        "ccRecipients": [],
        "receivedDateTime": isoformat(received_at),
        "isRead": False,
        "isDraft": False,
        "body": {"contentType": "text", "content": body},
        "bodyPreview": body,
        "webLink": f"https://mail.example.test/messages/{message_id}",
    }


class InboxGraph(GraphClient):
    """Serve a mutable Inbox snapshot to the real Outlook mail connector."""

    def __init__(self) -> None:
        from chief_of_staff.auth.graph_auth import GraphAuth

        auth = Mock(spec=GraphAuth)
        auth.is_authenticated.return_value = True
        super().__init__(auth=auth)
        self.messages: list[dict] = []
        self.sent: list[dict] = []
        self.inbox_calls: list[tuple[dict, dict | None]] = []

    def request(self, method, path, *, params=None, json_body=None, extra_headers=None):
        assert method == "GET", "Syncing Outlook mail must never write to Graph"
        if path == "/me":
            return {"mail": MAILBOX}
        if path == "/me/mailFolders/sentitems/messages":
            assert params["$orderby"] == "sentDateTime desc"
            assert params["$filter"].startswith("sentDateTime ge ")
            return {"value": deepcopy(self.sent)}
        assert path == "/me/mailFolders/inbox/messages"
        assert params is not None
        self.inbox_calls.append((params, extra_headers))
        since = parse_iso(str(params["$filter"]).removeprefix("receivedDateTime ge "))
        return {
            "value": [
                deepcopy(row)
                for row in self.messages
                if parse_iso(row["receivedDateTime"]) >= since
            ]
        }


class DeterministicRouter:
    """Keep the real collection stages deterministic without a model server."""

    def complete(self, tag, prompt, *, system="", **_kwargs):
        if tag == Tag.CLASSIFY:
            return Completion(text="ACTION", tag=tag)
        if tag == Tag.EXTRACT:
            return Completion(
                text=json.dumps(
                    [
                        {
                            "intent": "review",
                            "title": "Review the project plan",
                            "why": "A colleague requested a review.",
                        }
                    ]
                ),
                tag=tag,
            )
        if tag == Tag.ASSOCIATE:
            return Completion(text='{"1": "administrative"}', tag=tag)
        if tag == Tag.RANK:
            return Completion(text="[]", tag=tag)
        raise AssertionError(f"Unexpected task tag: {tag}")


def test_new_inbox_message_reaches_task_processing_on_next_sync(tmp_path, monkeypatch):
    graph = InboxGraph()
    connector = OutlookMailConnector(graph)
    monkeypatch.setattr(collector, "for_collection", lambda *_: [connector])

    first = message(
        "first-message",
        "first-conversation",
        FIRST_SYNC - timedelta(minutes=20),
        body="Please review the first draft.",
    )
    new = message(
        "new-message",
        "new-conversation",
        FIRST_SYNC + timedelta(minutes=15),
        body="Please review the revised project plan today.",
    )

    db = connect(tmp_path / "cos.db")
    try:
        migrate(db)
        items = ItemsRepo(db)
        tasks = TasksRepo(db)
        runs = RunsRepo(db)
        scopes = ScopesRepo(db)
        router = DeterministicRouter()

        def sync(at: datetime, run_id: str):
            return collector.collect(
                Window(at - timedelta(hours=2), at, 2, "manual"),
                items_repo=items,
                scopes_repo=scopes,
                runs_repo=runs,
                tasks_repo=tasks,
                router=router,
                graph=graph,
                run_id=run_id,
                with_chain=False,
                narrate=False,
                review=False,
            )

        graph.messages = [first]
        first_result = sync(FIRST_SYNC, "first-sync")
        first_key = "outlook_mail:message:first-message"
        assert first_result.write.inserted == first_result.tasks.created == 1
        assert items.count() == tasks.count() == 1

        graph.messages = [new, first]
        second_result = sync(SECOND_SYNC, "second-sync")
        new_key = "outlook_mail:message:new-message"

        assert second_result.write.inserted == 1
        assert second_result.write.unchanged == 1
        assert second_result.tasks.created == 1
        assert items.count() == tasks.count() == 2
        assert items.get(new_key)["body"] == new["body"]["content"]
        assert items.revisions_for(first_key) == []
        assert db.execute(
            "SELECT COUNT(*) FROM task_evidence WHERE item_key = ?", (first_key,)
        ).fetchone()[0] == 1

        task = db.execute(
            "SELECT task_key, project_key FROM tasks WHERE task_key IN "
            "(SELECT task_key FROM task_evidence WHERE item_key = ?)",
            (new_key,),
        ).fetchone()
        assert task is not None
        assert task["project_key"] == "administrative"
        evidence = tasks.evidence_for(task["task_key"])
        assert [(row["source"], row["item_key"]) for row in evidence] == [
            ("outlook_mail", new_key)
        ]

        assert len(graph.inbox_calls) == 2
        assert all(headers == PREFER_TEXT for _, headers in graph.inbox_calls)
        assert all("receivedDateTime ge " in params["$filter"] for params, _ in graph.inbox_calls)
        # An outgoing question with a quoted request must not keep the old
        # direct-address bonus, even if the model would repeat that request.
        sent = message("reply", "new-conversation", SECOND_SYNC, body="Did you receive it?")
        sent["from"]["emailAddress"]["address"] = MAILBOX
        sent["sentDateTime"] = isoformat(SECOND_SYNC)
        sent["body"]["content"] += "\nFrom: Jo\nPlease review the draft by Friday."
        graph.sent = [sent]
        sync(SECOND_SYNC, "third-sync")
        row = tasks.get(task["task_key"])
        signals, excluded, _ = tasks.rank_facts(row)
        assert not signals["awaiting_me"] and not signals["has_deadline"]
        assert not excluded and row["status"] == "open"
        assert len(tasks.evidence_for(task["task_key"])) == 2
        assert len(tasks.open_tasks()) == 2
    finally:
        db.close()


def test_sent_and_inbox_share_the_cap_and_sent_failure_preserves_inbox():
    client = Mock(spec=GraphClient)
    connector = OutlookMailConnector(client)
    ctx = FetchContext(Window(FIRST_SYNC, SECOND_SYNC, 1, "manual"), MAILBOX, max_items=1)
    incoming = message("one", "topic", FIRST_SYNC, body="Can you approve by Friday?")
    sent = message("two", "topic", SECOND_SYNC, body="Yes.\nFrom: Lee\nPlease approve by Friday.")
    sent["from"]["emailAddress"]["address"] = MAILBOX
    sent["sentDateTime"] = isoformat(SECOND_SYNC)
    client.paged.side_effect = [[incoming], [sent], [incoming], CosError("Offline")]
    [latest] = connector.fetch(ctx).items
    assert latest.signals.i_authored and not latest.signals.has_deadline
    assert latest.created_at == SECOND_SYNC
    partial = connector.fetch(ctx)
    assert partial.outcome == Outcome.PARTIAL
    assert [item.external_id for item in partial.items] == ["one"]
