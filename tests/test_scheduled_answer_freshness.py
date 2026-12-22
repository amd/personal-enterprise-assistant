"""Follow a message from a scheduled refresh into an existing chat."""

from __future__ import annotations

import json
from contextlib import closing
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest
from freezegun import freeze_time
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from chief_of_staff.agent.conversation import Conversation
from chief_of_staff.agent.transcript import messages_of
from chief_of_staff.auth.secrets import SecretStore
from chief_of_staff.briefing import collect
from chief_of_staff.calendar.gate import CalendarGate
from chief_of_staff.config import Settings, Tag
from chief_of_staff.connectors.base import FetchContext, FetchResult, Item, Signals
from chief_of_staff.models import router
from chief_of_staff.scheduler import jobs
from chief_of_staff.scheduler.service import build_scheduler
from chief_of_staff.storage.checkpointer import build_checkpointer
from chief_of_staff.storage.db import close_thread_connection, connect
from chief_of_staff.storage.items_repo import ItemsRepo
from chief_of_staff.storage.migrate import migrate
from chief_of_staff.storage.runs_repo import RunsRepo
from chief_of_staff.storage.stages_repo import StagesRepo

NOW = datetime(2026, 12, 2, 15, tzinfo=UTC)
TOPIC = "Starling delivery location"


class InboxSnapshot:
    def __init__(self, source: str) -> None:
        self.name = source
        self.items: list[Item] = []

    def deliver(self, location: str, at: datetime) -> Item:
        item = Item(
            source=self.name,
            kind="message",
            external_id=str(len(self.items) + 1),
            title=TOPIC,
            body=f"Please confirm delivery to {location}.",
            created_at=at,
            updated_at=at,
            thread_key="starling",
            signals=Signals(awaiting_me=True),
        )
        self.items.append(item)
        return item

    def fetch(self, ctx: FetchContext) -> FetchResult:
        return FetchResult(
            source=self.name,
            items=[
                item
                for item in self.items
                if item.created_at and ctx.window.start <= item.created_at <= ctx.window.end
            ],
        )


class ModelServer:
    def __init__(self, *_args, **_kwargs) -> None:
        pass

    def complete(self, tag: Tag, _prompt: str, **_kwargs) -> SimpleNamespace:
        return SimpleNamespace(
            text={
                Tag.CLASSIFY: "ACTION",
                Tag.EXTRACT: '[{"intent":"reply","title":"Confirm Starling delivery"}]',
                Tag.ASSOCIATE: "[]",
                Tag.RANK: "[]",
            }[tag]
        )

    def embed(self, texts: list[str]) -> list[list[float]]:
        return [[1.0, 0.0] for _ in texts]


class EvidenceModel(BaseChatModel):
    """Turns the latest tool result into an answer without contacting an LLM."""

    @property
    def _llm_type(self) -> str:
        return "evidence-fixture"

    def bind_tools(self, tools: Any, **kwargs: Any) -> Any:
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs) -> ChatResult:
        last = messages[-1]
        if isinstance(last, ToolMessage):
            hits = json.loads(last.content)
            latest = max(hits, key=lambda hit: hit["when"])
            message = AIMessage(content=latest["text"])
        else:
            assert isinstance(last, HumanMessage)
            message = AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "activity",
                        "args": {"action": "search", "query": TOPIC},
                        "id": f"search-{last.id}",
                    }
                ],
            )
        return ChatResult(generations=[ChatGeneration(message=message)])


@pytest.mark.parametrize("source", ["outlook_mail", "teams"])
def test_scheduled_refresh_brings_new_message_into_existing_chat(tmp_path, monkeypatch, source):
    inbox = InboxSnapshot(source)
    inbox.deliver("Cedar", NOW - timedelta(minutes=2))
    monkeypatch.setattr(
        "chief_of_staff.connectors.account_collection.for_collection", lambda *_: [inbox]
    )
    monkeypatch.setattr(collect, "GraphClient", Mock)
    monkeypatch.setattr(collect, "resolve_identity", lambda *_a, **_k: collect.Identity(me="me"))
    monkeypatch.setattr(jobs, "_lemonade_url", lambda _settings: "http://fake-lemonade")
    monkeypatch.setattr(jobs, "_log_cloud_providers", lambda *_args: None)
    monkeypatch.setattr(SecretStore, "get", lambda *_args: None)
    monkeypatch.setattr(router, "ModelRouter", ModelServer)

    settings = Settings(data_dir=tmp_path, task_refresh_minutes=7, code_review_on_sync=False)
    scheduler = build_scheduler(settings)
    db = connect(settings.db_path)
    saver, checkpoint_conn = build_checkpointer(tmp_path / "chat.db")
    with closing(db), closing(checkpoint_conn), freeze_time(NOW) as clock:
        migrate(db)
        jobs.mark_first_sync_started(db)
        scheduler.start(catch_up_now=False)
        try:
            assert scheduler._scheduler is not None
            refresh = scheduler._scheduler.get_job("task-refresh")
            assert refresh is not None
            run_refresh = refresh.func
            first_tick = refresh.next_run_time
            next_tick = refresh.trigger.get_next_fire_time(first_tick, first_tick)
            assert first_tick == NOW + timedelta(minutes=7)
            assert next_tick == first_tick + timedelta(minutes=7)
        finally:
            scheduler.stop()

        conversation = Conversation(
            db,
            EvidenceModel(),  # type: ignore[arg-type]
            gate=CalendarGate(db, client=Mock(), settings=settings, me="me"),
            checkpointer=saver,
            settings=settings,
            base_url="http://fake-lemonade",
        )

        # Dispatch the registered handler at its fire times, without wall-clock waits.
        try:
            clock.move_to(first_tick)
            initial = run_refresh()
            assert initial.items == initial.tasks_new == initial.embedded == 1
            question = "What is the current Starling delivery location?"
            assert conversation.ask(question).text.endswith("delivery to Cedar.")

            clock.tick(timedelta(minutes=1))
            update = inbox.deliver("Birch", datetime.now(UTC))
            assert ItemsRepo(db).get(update.item_key) is None

            clock.move_to(next_tick)
            refreshed = run_refresh()
        finally:
            close_thread_connection()

        assert refreshed.outcome == "ok"
        assert refreshed.embedded == 1
        row = ItemsRepo(db).get(update.item_key)
        assert row is not None and row["first_seen_run"] == refreshed.run_id
        evidence = db.execute(
            "SELECT first_run FROM task_evidence WHERE item_key = ?", (update.item_key,)
        ).fetchone()
        assert evidence is not None and evidence["first_run"] == refreshed.run_id
        assessed = {"classify", "extract", "rank"}
        stage_counts = {
            row.stage: row.items_out
            for row in StagesRepo(db).for_run(refreshed.run_id)
            if row.stage in assessed
        }
        assert stage_counts == {stage: 1 for stage in assessed}

        answer = conversation.ask(question).text
        assert answer.endswith("delivery to Birch.")
        assert "Cedar" not in answer
        stored = messages_of(saver, conversation.thread_id)
        tool_results = [json.loads(msg.content) for msg in stored if isinstance(msg, ToolMessage)]
        original, current = tool_results
        assert update.item_key not in {hit["item_key"] for hit in original}
        assert update.item_key in {hit["item_key"] for hit in current}

        run = RunsRepo(db).get(refreshed.run_id)
        assert run is not None and run["trigger"] == "schedule"
