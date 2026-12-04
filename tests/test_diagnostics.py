# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
import threading

import pytest
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.testclient import TestClient

from chief_of_staff import diagnostics
from chief_of_staff.api.diagnostics import DiagnosticsMiddleware
from chief_of_staff.events import EventBus
from chief_of_staff.storage.stage_log import StageLog


@pytest.fixture
def capture(tmp_path, monkeypatch, request):
    root = logging.getLogger()
    before = list(root.handlers)
    before_level = root.level
    monkeypatch.setattr(diagnostics, "_level", diagnostics.OFF)
    monkeypatch.setenv("COS_VERBOSE", str(getattr(request, "param", 2)))
    monkeypatch.setattr(diagnostics, "_configured", False)
    monkeypatch.setattr(sys, "excepthook", sys.excepthook)
    monkeypatch.setattr(threading, "excepthook", threading.excepthook)
    diagnostics.configure(tmp_path)
    try:
        yield lambda: [
            json.loads(line)
            for path in tmp_path.glob("diagnostics-*.log")
            for line in path.read_text(encoding="utf-8").splitlines()
        ]
    finally:
        root.setLevel(before_level)
        for handler in list(diagnostics._logger.handlers):
            diagnostics._logger.removeHandler(handler)
            handler.close()
        for handler in list(root.handlers):
            if handler not in before:
                root.removeHandler(handler)
                handler.close()


def test_off_creates_nothing(tmp_path, monkeypatch):
    monkeypatch.delenv("COS_VERBOSE", raising=False)
    monkeypatch.setattr(diagnostics, "_configured", False)
    diagnostics.configure(tmp_path)
    EventBus().emit("sync.started", trigger="manual")
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize(
    ("env", "marker", "want"),
    [
        ("0", "3", 0), ("1", None, 1), ("true", None, 1), ("2", None, 2), ("3", None, 3),
        ("7", None, 3), ("junk", "3", 0), (None, None, 0), (None, "1", 1), (None, "3", 3),
        (None, "diagnostic-preview", 2), (None, "", 2),
    ],
)
def test_level_comes_from_env_then_marker(tmp_path, monkeypatch, env, marker, want):
    monkeypatch.setenv("COS_DATA_DIR", str(tmp_path))
    if env is None:
        monkeypatch.delenv("COS_VERBOSE", raising=False)
    else:
        monkeypatch.setenv("COS_VERBOSE", env)
    if marker is not None:
        (tmp_path / "diagnostics.enabled").write_text(marker)
    assert diagnostics.level() == want


@pytest.mark.parametrize(("capture", "requests", "debug"), [(1, False, False), (2, True, False),
                                                            (3, True, True)],
                         indirect=["capture"])
def test_each_level_adds_detail(capture, requests, debug):
    diagnostics.record("lifecycle")
    diagnostics.detail("per.request")
    logging.getLogger("third.party").debug("private debug text")
    logging.getLogger("third.party").warning("private warning text")
    rows = capture()
    events = [r["event"] for r in rows]
    assert "lifecycle" in events
    assert ("per.request" in events) is requests
    levels = {r["level"] for r in rows if r["event"] == "framework.log"}
    assert "WARNING" in levels
    assert ("DEBUG" in levels) is debug
    assert "private" not in json.dumps(rows)


def test_events_without_subscribers_and_failed_stage_are_captured_without_content(capture):
    EventBus().emit(
        "sync.started",
        trigger="manual",
        window_hours=24,
        prompt="private prompt",
        error="Bearer secret",
        source="outlook_mail",
        access_token=123456,
    )
    with pytest.raises(ValueError), StageLog("run-123").span("fetch", items_in=3):
        raise ValueError("private message, token=secret")
    rows = capture()
    assert any(r["event"] == "bus.sync.started" and r["window_hours"] == 24 for r in rows)
    assert any(r["event"] == "stage.start" and r["run_id"] == "run-123" for r in rows)
    failed = next(r for r in rows if r["event"] == "stage.failed")
    assert failed["exception"] == "ValueError"
    assert failed["frames"][-1]["file"] == "test_diagnostics.py"
    end = next(r for r in rows if r["event"] == "stage.end")
    assert end["outcome"] == "failed"
    text = json.dumps(rows)
    assert "private" not in text
    assert "secret" not in text
    assert "123456" not in text


def test_framework_exception_does_not_log_messages_or_locals(capture):
    try:
        raise RuntimeError("credential=secret")
    except RuntimeError:
        logging.getLogger("test.framework").exception("private body")
    rows = capture()
    assert any(r["event"] == "framework.exception" for r in rows)
    assert "private body" not in json.dumps(rows)
    assert "credential" not in json.dumps(rows)


def test_request_capture_uses_template_not_raw_ids_queries_or_body(capture):
    async def endpoint(request):
        await request.body()
        return JSONResponse({"ok": True})

    app = Starlette(routes=[Route("/items/{item_id}", endpoint, methods=["POST"])])
    app.add_middleware(DiagnosticsMiddleware)
    with TestClient(app) as client:
        response = client.post(
            "/items/private-item?token=secret",
            content="private-body",
            headers={"Authorization": "Bearer secret"},
        )
    assert response.status_code == 200
    rows = capture()
    assert any(r.get("route") == "/items/{item_id}" for r in rows)
    assert any(r.get("status") == 200 for r in rows)
    assert any(r.get("kind") == "lifespan.startup.complete" for r in rows)
    text = json.dumps(rows)
    assert "private-item" not in text
    assert "private-body" not in text
    assert "secret" not in text


def test_repeated_configuration_does_not_duplicate_handlers(capture, tmp_path):
    diagnostics.configure(tmp_path)
    diagnostics.record("unique.marker")
    assert sum(r["event"] == "unique.marker" for r in capture()) == 1


def test_entry_point_captures_settings_failure_before_serve_logging(tmp_path):
    env = {
        **os.environ,
        "COS_VERBOSE": "1",
        "COS_DATA_DIR": str(tmp_path),
        "COS_API_PORT": "invalid-port-private-value",
    }
    result = subprocess.run(
        [sys.executable, "-c", "from chief_of_staff.bootstrap import main; main()", "serve"],
        env=env,
        capture_output=True,
        timeout=30,
    )
    assert result.returncode != 0
    text = next((tmp_path / "logs").glob("diagnostics-*.log")).read_text(encoding="utf-8")
    rows = [json.loads(line) for line in text.splitlines()]
    assert rows[0]["event"] == "process.start"
    assert any(r["event"] == "cli.failed" and r["exception"] == "ValidationError" for r in rows)
    assert "invalid-port-private-value" not in text
    assert not (tmp_path / "logs" / "cos.log").exists()


def test_entry_point_records_ordinary_exit_code_not_a_failure(tmp_path):
    env = {**os.environ, "COS_VERBOSE": "1", "COS_DATA_DIR": str(tmp_path)}
    result = subprocess.run(
        [sys.executable, "-c", "from chief_of_staff.bootstrap import main; main()",
         "no-such-command", "private search text"],
        env=env,
        capture_output=True,
        timeout=30,
    )
    assert result.returncode == 2
    text = next((tmp_path / "logs").glob("diagnostics-*.log")).read_text(encoding="utf-8")
    rows = [json.loads(line) for line in text.splitlines()]
    assert {"event": "cli.exit", "code": 2}.items() <= next(
        r for r in rows if r["event"] == "cli.exit"
    ).items()
    assert next(r for r in rows if r["event"] == "cli.imported")["command"] == "no-such-command"
    assert not any(r["event"] == "cli.failed" for r in rows)
    assert "private search text" not in text


def test_model_transport_metadata_does_not_contain_prompts_or_auth(capture, respx_mock):
    import httpx

    from chief_of_staff.config import ModelSettings
    from chief_of_staff.errors import UpstreamError
    from chief_of_staff.models.router import ModelRouter

    respx_mock.post("http://lemonade.test/api/v1/embeddings").mock(
        return_value=httpx.Response(503, text="private response body"),
    )
    router = ModelRouter("http://lemonade.test", ModelSettings(), api_key="private-key")
    with pytest.raises(UpstreamError):
        router._post(
            "/api/v1/embeddings",
            {"model": "embedding-model", "input": ["private prompt"]},
        )
    rows = capture()
    start = next(r for r in rows if r["event"] == "model.request_start")
    end = next(r for r in rows if r["event"] == "model.response")
    assert start["request_id"] == end["request_id"]
    assert end["status"] == 503
    assert end["duration_ms"] >= 0
    assert "private" not in json.dumps(rows)
