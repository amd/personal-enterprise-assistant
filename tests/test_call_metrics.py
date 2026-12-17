# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Invocation accounting for chat tools and routed model calls."""

from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest
from langchain_core.messages import ToolMessage

from chief_of_staff.agent.conversation import Conversation, _timing_middleware
from chief_of_staff.config import ModelSettings, Settings, Tag
from chief_of_staff.errors import UpstreamError
from chief_of_staff.models.router import ModelRouter
from chief_of_staff.storage.call_metrics import CallTimings
from chief_of_staff.storage.db import connect
from chief_of_staff.storage.migrate import migrate
from chief_of_staff.storage.stage_log import StageLog
from chief_of_staff.storage.stages_repo import StagesRepo


@pytest.fixture
def db(tmp_path):
    conn = connect(tmp_path / "cos.db")
    migrate(conn)
    yield conn
    conn.close()


def test_middleware_counts_successes_and_failures() -> None:
    metrics = CallTimings()
    model, tool = _timing_middleware(metrics)

    assert model.wrap_model_call(None, lambda _: object()) is not None
    assert tool.wrap_tool_call(
        None, lambda _: ToolMessage(content="ok", tool_call_id="tool-1")
    ).content == "ok"

    with pytest.raises(RuntimeError, match="model failed"):
        model.wrap_model_call(None, lambda _: (_ for _ in ()).throw(RuntimeError("model failed")))
    with pytest.raises(RuntimeError, match="tool failed"):
        tool.wrap_tool_call(None, lambda _: (_ for _ in ()).throw(RuntimeError("tool failed")))

    tool.wrap_tool_call(
        None, lambda _: ToolMessage(content="failed", tool_call_id="tool-2", status="error")
    )
    detail = metrics.detail()
    assert detail["inference_calls"]["count"] == 2
    assert detail["inference_calls"]["failed"] == 1
    assert detail["tool_calls"]["count"] == 3
    assert detail["tool_calls"]["failed"] == 2


def test_parallel_tools_sum_their_invocation_durations() -> None:
    metrics = CallTimings()

    def invoke() -> None:
        metrics.measure("tool_calls", lambda: time.sleep(0.01))

    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(lambda _: invoke(), range(8)))

    tools = metrics.detail()["tool_calls"]
    assert tools["count"] == 8
    # The handlers overlap. This total is their accumulated work rather than
    # the enclosing turn's elapsed wall time.
    assert tools["duration_ms"] >= 40


def test_sub_millisecond_chat_calls_accumulate_before_rounding(monkeypatch) -> None:
    metrics = CallTimings()
    ticks = iter((0.0, 0.0004, 0.0004, 0.0008, 0.0008, 0.0012))
    monkeypatch.setattr(
        "chief_of_staff.storage.call_metrics.time.perf_counter", lambda: next(ticks)
    )
    for _ in range(3):
        metrics.measure("tool_calls", lambda: None)
    assert metrics.detail()["tool_calls"]["duration_ms"] == 1


def test_sub_millisecond_routed_calls_accumulate_before_rounding(monkeypatch) -> None:
    ticks = iter((0.0, 0.0004, 0.0004, 0.0008, 0.0008, 0.0012))
    monkeypatch.setattr(
        "chief_of_staff.storage.call_metrics.time.perf_counter", lambda: next(ticks)
    )
    monkeypatch.setattr(
        httpx,
        "post",
        lambda *args, **kwargs: httpx.Response(
            200,
            json={"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}]},
        ),
    )
    log = StageLog()
    with log.span("rank"):
        for _ in range(3):
            ModelRouter("http://fixture", ModelSettings()).complete(Tag.RANK, "rank")
    assert log.spans[0].detail["inference_calls"]["duration_ms"] == 1


def test_new_stages_carry_zeroed_metrics() -> None:
    log = StageLog()
    with log.span("fetch"):
        pass

    assert log.spans[0].detail == {
        "inference_calls": {"count": 0, "duration_ms": 0, "failed": 0},
        "tool_calls": {"count": 0, "duration_ms": 0, "failed": 0},
    }


def test_routed_inference_records_success_and_failure(monkeypatch) -> None:
    def success(*args, **kwargs):
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}]},
        )

    monkeypatch.setattr(httpx, "post", success)
    successful = StageLog()
    with successful.span("rank"):
        ModelRouter("http://fixture", ModelSettings()).complete(Tag.RANK, "rank")

    assert successful.spans[0].detail["inference_calls"]["count"] == 1
    assert successful.spans[0].detail["inference_calls"]["failed"] == 0

    monkeypatch.setattr(
        httpx,
        "post",
        lambda *args, **kwargs: httpx.Response(503, json={"error": {"message": "down"}}),
    )
    failed = StageLog()
    with failed.span("rank"), pytest.raises(UpstreamError):
        ModelRouter("http://fixture", ModelSettings()).complete(Tag.RANK, "rank")

    assert failed.spans[0].detail["inference_calls"]["count"] == 1
    assert failed.spans[0].detail["inference_calls"]["failed"] == 1


def test_failed_chat_turn_keeps_partial_invocation_measurements(monkeypatch, db, tmp_path) -> None:
    """A failure after calls must not flush the stage with its initial zeroes."""

    class FailingAgent:
        def __init__(self, middleware):
            self._model, self._tool = middleware[-2:]

        def invoke(self, state, config):
            del state, config
            self._tool.wrap_tool_call(
                None, lambda _: ToolMessage(content="ok", tool_call_id="tool-1")
            )
            self._model.wrap_model_call(None, lambda _: object())
            raise RuntimeError("agent stopped")

    conversation = object.__new__(Conversation)
    conversation._conn = db
    conversation._settings = Settings(data_dir=tmp_path)
    conversation._model = object()
    conversation._gate = object()
    conversation._checkpointer = object()
    conversation._base_url = ""
    conversation._managed_embeddings = False
    conversation.thread_id = "chat-metrics"
    conversation._focus_task = lambda key: None
    conversation._system_prompt = lambda *, focus=None: ""

    monkeypatch.setattr(
        "chief_of_staff.agent.conversation.build_read_tools", lambda *a, **k: []
    )
    monkeypatch.setattr(
        "chief_of_staff.agent.conversation.build_calendar_tools", lambda *a, **k: []
    )
    monkeypatch.setattr("chief_of_staff.agent.conversation.build_web_tools", lambda *a, **k: [])
    monkeypatch.setattr(
        "langchain.agents.create_agent", lambda *args, **kwargs: FailingAgent(kwargs["middleware"])
    )

    with pytest.raises(RuntimeError, match="agent stopped"):
        conversation.ask("hello")

    [row] = StagesRepo(db).for_thread("chat-metrics")
    assert row.detail["inference_calls"]["count"] == 1
    assert row.detail["tool_calls"]["count"] == 1
