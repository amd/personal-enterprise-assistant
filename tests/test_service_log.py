# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The service log, which did not exist until it was needed.

`Settings.ensure_dirs` has always created a `logs` directory and nothing ever
wrote to it. The gap is invisible in a terminal -- `cos serve` prints its
traceback to a console that exists -- and total under the configuration a user
actually runs: the logon task launches `cosw.exe`, a `gui-scripts` entry point,
where `sys.stdout` and `sys.stderr` are both `None`.

Found when a 500 whose own remedy is "Check the service log for the traceback"
(`api/unhandled.py`) could not be followed, because the file it named was not
there. These tests pin the file into existence and pin the two properties that
keep it from becoming its own problem: bounded size, and no double-writing.
"""

from __future__ import annotations

import logging
import threading
from datetime import UTC, datetime, timedelta

import pytest

from chief_of_staff import logs
from chief_of_staff.logs import LOG_NAME, setup_file_logging


def _detach(path_dir):
    """Remove handlers this module added, so one test cannot leak into another."""
    root = logging.getLogger()
    for handler in list(root.handlers):
        if getattr(handler, "_cos_tag", ""):
            handler.close()
            root.removeHandler(handler)


class TestTheLogExists:
    def test_it_writes_what_a_module_logs(self, tmp_path):
        try:
            path = setup_file_logging(tmp_path)
            logging.getLogger("chief_of_staff.test").error("the traceback would go here")
            assert path is not None
            assert b"the traceback would go here" in logs.snapshot_logs(tmp_path)
        finally:
            _detach(tmp_path)

    def test_it_creates_the_directory(self, tmp_path):
        """`ensure_dirs` normally gets there first, but a service started with
        a hand-set data dir must not fail for want of a folder."""
        nested = tmp_path / "does" / "not" / "exist"
        try:
            assert setup_file_logging(nested) == nested / LOG_NAME
            assert nested.is_dir()
        finally:
            _detach(nested)

    def test_an_unwritable_directory_returns_none_rather_than_raising(self, tmp_path, monkeypatch):
        """A service that refuses to start because it cannot write a log would
        be a worse failure than the one this fixes."""
        def no(*a, **k):
            raise OSError("read-only")

        monkeypatch.setattr("logging.FileHandler.__init__", no)
        assert setup_file_logging(tmp_path) is None


class TestItDoesNotBecomeItsOwnProblem:
    def test_calling_it_twice_does_not_double_write(self, tmp_path):
        """`cos serve --reload` re-enters this, and so does any test. Two
        handlers would write every line twice and halve the useful history."""
        try:
            setup_file_logging(tmp_path)
            setup_file_logging(tmp_path)
            logging.getLogger("chief_of_staff.test").error("once")
            text = logs.snapshot_logs(tmp_path).decode()
            assert text.count("once") == 1
        finally:
            _detach(tmp_path)



def _line(when, text, *, legacy=False):
    if legacy:
        when = when.astimezone()
    stamp = when.strftime("%Y-%m-%d %H:%M:%S,%f")[:-3] + ("" if legacy else "Z")
    return f"{stamp} INFO    sample: {text}\r\n".encode()


def test_startup_and_snapshot_keep_whole_records_across_rotations(tmp_path, monkeypatch):
    now = datetime(2026, 5, 7, 12, tzinfo=UTC)
    monkeypatch.setattr(logs, "_now", lambda: now)
    cutoff = now - timedelta(days=1)
    expired = _line(cutoff - timedelta(milliseconds=1), "expired", legacy=True) + b"trace\r\n"
    edge = _line(cutoff, "at cutoff", legacy=True) + b"second line\r\n"
    recent = _line(cutoff + timedelta(milliseconds=1), "retained")
    path = tmp_path / LOG_NAME
    rotated = tmp_path / "cos.log.1"
    path.write_bytes(expired + recent)
    rotated.write_bytes(expired + edge)
    (tmp_path / "cos.log.2").write_bytes(expired)
    for name in ("cos.log.5", "cos.log.tmp", "diagnostics.log"):
        (tmp_path / name).write_bytes(_line(now, "unrelated"))
    try:
        setup_file_logging(tmp_path)
        assert path.read_bytes() == recent
        assert rotated.read_bytes() == edge
        assert not (tmp_path / "cos.log.2").exists()
        assert logs.snapshot_logs(tmp_path) == edge + recent
        now += timedelta(milliseconds=1)
        assert logs.snapshot_logs(tmp_path) == recent
        now += timedelta(milliseconds=1)
        assert logs.snapshot_logs(tmp_path) == b""
        assert b"unrelated" in (tmp_path / "cos.log.5").read_bytes()
    finally:
        _detach(tmp_path)


def test_idle_pruning_and_logging_after_export(tmp_path, monkeypatch):
    now = datetime.now(UTC)
    expired_at = now + timedelta(days=1, seconds=1)
    pruned = threading.Event()
    prune = logs._ServiceLog._prune

    def observe_pass(handler):
        expired = now >= expired_at
        prune(handler)
        if expired:
            pruned.set()

    monkeypatch.setattr(logs._ServiceLog, "_prune", observe_pass)
    monkeypatch.setattr(logs, "_now", lambda: now)
    monkeypatch.setattr(logs, "_PRUNE_SECONDS", 0.02)
    path = tmp_path / LOG_NAME
    rotated = tmp_path / "cos.log.1"
    rotated.write_bytes(_line(now, "older"))
    try:
        setup_file_logging(tmp_path)
        logging.getLogger("sample").error("before export")
        now += timedelta(seconds=1)
        assert b"before export" in logs.snapshot_logs(tmp_path)
        now = expired_at
        assert pruned.wait(timeout=5)
        assert not rotated.exists()
        assert path.read_bytes() == b""
        monkeypatch.setattr(logs, "_now", lambda: datetime.now(UTC))
        logging.getLogger("sample").error("still logging")
        assert b"still logging" in logs.snapshot_logs(tmp_path)
    finally:
        _detach(tmp_path)


def test_snapshot_distinguishes_empty_from_read_failure(tmp_path):
    assert logs.snapshot_logs(tmp_path) == b""
    (tmp_path / LOG_NAME).mkdir()
    with pytest.raises(OSError):
        logs.snapshot_logs(tmp_path)


def test_failed_replacement_preserves_original_and_next_write(tmp_path, monkeypatch):
    def fail_replace(*args):
        raise PermissionError("locked")

    monkeypatch.setattr(logs.Path, "replace", fail_replace)
    path = tmp_path / LOG_NAME
    expired = _line(datetime.now(UTC) - timedelta(days=2), "expired")
    path.write_bytes(expired)
    try:
        setup_file_logging(tmp_path)
        logging.getLogger("sample").warning("next write")
        assert path.read_bytes().startswith(expired)
        assert list(tmp_path.iterdir()) == [path]
        snapshot = logs.snapshot_logs(tmp_path)
        assert b"expired" not in snapshot
        assert b"next write" in snapshot
    finally:
        _detach(tmp_path)


def test_compaction_keeps_one_bounded_file(tmp_path, monkeypatch):
    monkeypatch.setattr(logs, "MAX_BYTES", 100)
    try:
        setup_file_logging(tmp_path)
        for i in range(7):
            logging.getLogger("sample").warning("rotation record %d", i)
        snapshot = logs.snapshot_logs(tmp_path)
        assert list(tmp_path.iterdir()) == [tmp_path / LOG_NAME]
        assert len(snapshot) <= logs.MAX_BYTES
        assert snapshot.rstrip().endswith(b"rotation record 6")
    finally:
        _detach(tmp_path)

def test_service_records_sync_metadata_without_tracing_or_polling_noise(tmp_path, monkeypatch):
    from chief_of_staff import diagnostics
    from chief_of_staff.events import emit

    monkeypatch.setattr(diagnostics, "_configured", False)
    try:
        setup_file_logging(tmp_path)
        logging.getLogger("httpx").info("HTTP Request: GET /private 200 OK")
        logging.getLogger("httpx").info('HTTP Request: POST /private "HTTP/1.1 503 Error"')
        emit("sync.started", trigger="manual", window_hours=24)
        emit("source.fetch.done", source="outlook_mail", items=5, duration_ms=37, body="private")
        diagnostics.record("stage.start", stage="rank", items_in=5)
        diagnostics.failure("stage.failed", ValueError("private"), stage="rank")
        try:
            raise RuntimeError("private")
        except RuntimeError:
            logging.getLogger("chief_of_staff.test").exception("operation failed")
        emit("sync.finished", tasks_new=3, outcome="ok", error="private")
        text = logs.snapshot_logs(tmp_path).decode()
        assert "sync.started" in text and "trigger=manual" in text
        assert "source.fetch.done" in text and "items=5" in text and "duration_ms=37" in text
        assert "stage.start" in text and "stage=rank" in text
        assert "stage.failed" in text and "ValueError" in text
        assert "sync.finished" in text and "tasks_new=3" in text
        assert "RuntimeError" in text and "test_service_log.py:" in text
        assert "503" in text
        assert "private" not in text and "200 OK" not in text
    finally:
        _detach(tmp_path)

def test_disk_budget_and_legacy_http_cleanup(tmp_path):
    assert logs.MAX_BYTES <= 10 * 1024 * 1024
    path = tmp_path / LOG_NAME
    now = datetime.now(UTC)
    poll = _line(now, 'HTTP Request: GET /private "HTTP/1.1 200 OK"')
    bad = _line(now, 'HTTP Request: GET /private "HTTP/1.1 403 Forbidden"')
    path.write_bytes((poll + bad).replace(b"sample:", b"httpx:"))
    snapshot = logs.snapshot_logs(tmp_path)
    assert b"status=403" in snapshot and b"private" not in snapshot
    assert len(snapshot.splitlines()) == 1


def test_failure_severity_and_safe_reasons(tmp_path):
    from chief_of_staff.events import emit

    try:
        path = setup_file_logging(tmp_path)
        emit("sync.started", trigger="manual")
        emit("source.fetch.done", source="gmail", outcome="failed", error="private")
        emit("stage.finished", stage="rank", outcome="degraded")
        emit("briefing.not_saved", reason="no source contributed")
        emit("sync.no_model", reason="private")
        emit("sync.finished", outcome="failed")
        lines = logs.snapshot_logs(tmp_path).decode().splitlines()
        assert [line.split()[2] for line in lines] == [
            "INFO", "ERROR", "WARNING", "WARNING", "WARNING", "ERROR",
        ]
        assert "reason=no_source_contributed" in lines[3]
        assert "private" not in path.read_text()
    finally:
        _detach(tmp_path)


def test_slow_disk_does_not_block_producers_and_export_waits(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    entered, release = threading.Event(), threading.Event()
    original = logs._ServiceLog.emit
    writers = set()

    def stalled(handler, record):
        writers.add(threading.get_ident())
        entered.set()
        release.wait(5)
        original(handler, record)

    monkeypatch.setattr(logs._ServiceLog, "emit", stalled)
    setup_file_logging(tmp_path)
    logger = logging.getLogger("sample")
    with ThreadPoolExecutor(max_workers=3) as pool:
        try:
            first = pool.submit(logger.warning, "first")
            assert entered.wait(2)
            first.result(timeout=1)
            pool.submit(logger.warning, "second").result(timeout=1)
            export = pool.submit(logs.snapshot_logs, tmp_path)
            assert not export.done()
            release.set()
            data = export.result(timeout=3)
            assert data.index(b"first") < data.index(b"second")
            assert len(writers) == 1
        finally:
            release.set()
            _detach(tmp_path)


def test_close_drains_all_pending_records(tmp_path):
    path = setup_file_logging(tmp_path)
    for i in range(100):
        logging.getLogger("sample").warning("queued %d", i)
    _detach(tmp_path)
    assert path.read_text().count("queued ") == 100
    assert path.read_text().rstrip().endswith("queued 99")

def test_full_queue_reports_loss_and_recovers(tmp_path, monkeypatch):
    entered, release = threading.Event(), threading.Event()
    original = logs._ServiceLog.emit

    def stalled(handler, record):
        entered.set()
        release.wait(5)
        original(handler, record)

    monkeypatch.setattr(logs, "_QUEUE_SIZE", 1)
    monkeypatch.setattr(logs._ServiceLog, "emit", stalled)
    setup_file_logging(tmp_path)
    logger = logging.getLogger("sample")
    try:
        logger.warning("first")
        assert entered.wait(2)
        logger.warning("second")
        logger.warning("discarded")
        release.set()
        data = logs.snapshot_logs(tmp_path)
        assert b"first" in data and b"second" in data
        assert b"discarded" not in data and b"dropped 1 log" in data
        logger.warning("recovered")
        assert b"recovered" in logs.snapshot_logs(tmp_path)
    finally:
        release.set()
        _detach(tmp_path)


def test_service_log_context_noise_and_redaction(tmp_path):
    from chief_of_staff import diagnostics

    token = diagnostics.current_run_id.set("run-123")
    try:
        setup_file_logging(tmp_path)
        scheduler = logging.getLogger("apscheduler.scheduler")
        scheduler.info("routine wake check")
        scheduler.warning("late job")
        logging.getLogger("httpx").info(
            'HTTP Request: GET https://test/me/messages/private?x=secret "HTTP/1.1 403 Denied"'
        )
        try:
            raise ConnectionError("secret")
        except ConnectionError as exc:
            diagnostics.failure("connector.fetch_failed", exc, source="gmail")
        diagnostics.record("desktop.action", action="open_log", outcome="timeout", duration_ms=5000)
        text = logs.snapshot_logs(tmp_path).decode()
        assert "routine wake" not in text and "late job" in text
        assert "method=GET status=403 endpoint=messages run_id=run-123" in text
        assert "connector.fetch_failed run_id=run-123" in text
        assert "exception=ConnectionError frames=test_service_log.py:" in text
        assert "ERROR   chief_of_staff.activity: desktop.action" in text
        assert "secret" not in text and "private" not in text
    finally:
        diagnostics.current_run_id.reset(token)
        _detach(tmp_path)


def test_sync_correlates_failure_and_resets_context(tmp_path, monkeypatch):
    from chief_of_staff import diagnostics
    from chief_of_staff.config import Settings
    from chief_of_staff.events import emit
    from chief_of_staff.scheduler import jobs

    ids = []

    def collect(*args, **kwargs):
        run_id = diagnostics.current_run_id.get()
        ids.append(run_id)
        emit("sync.started", trigger="manual")
        emit("source.fetch.start", source="gmail")
        if len(ids) == 1:
            raise ConnectionError("sensitive")
        return jobs.SyncOutcome(ran=True, trigger="manual", run_id=run_id, outcome="ok")

    monkeypatch.setattr(jobs, "_collect", collect)
    settings = Settings(data_dir=tmp_path)
    try:
        setup_file_logging(tmp_path)
        with pytest.raises(ConnectionError):
            jobs.run_sync(settings=settings)
        assert diagnostics.current_run_id.get() == ""
        jobs.run_sync(settings=settings)
        assert diagnostics.current_run_id.get() == ""
        text = logs.snapshot_logs(tmp_path).decode()
        assert ids[0] and ids[1] and ids[0] != ids[1]
        for run_id in ids:
            assert f"sync.started run_id={run_id}" in text
            assert f"source.fetch.start run_id={run_id}" in text
        assert f"sync.failed run_id={ids[0]}" in text
        assert f"sync.finished trigger=manual run_id={ids[1]}" in text
        assert "sensitive" not in text
    finally:
        _detach(tmp_path)


@pytest.mark.parametrize(
    ("sources", "failed", "skipped", "reason"),
    [(0, (), 0, "no_eligible_sources"), (2, ("a", "b"), 1, "all_attempted_sources_failed")],
)
def test_sync_summary_distinguishes_no_sources_from_failed_fetches(
    tmp_path, monkeypatch, sources, failed, skipped, reason,
):
    from chief_of_staff.config import Settings
    from chief_of_staff.scheduler import jobs

    result = jobs.SyncOutcome(
        ran=True, trigger="manual", run_id="run-test", outcome="failed",
        sources=sources, failed_sources=failed, skipped_sources=skipped,
    )
    monkeypatch.setattr(jobs, "_collect", lambda *args, **kwargs: result)
    try:
        setup_file_logging(tmp_path)
        jobs.run_sync(settings=Settings(data_dir=tmp_path))
        text = logs.snapshot_logs(tmp_path).decode()
        assert f"sources={sources} failed_sources={len(failed) - skipped}" in text
        assert f"skipped_sources={skipped}" in text and f"reason={reason}" in text
        assert " failed=" not in text
    finally:
        _detach(tmp_path)


def test_stage_completion_is_logged_once_and_skips_remain(tmp_path):
    from chief_of_staff import diagnostics
    from chief_of_staff.events import emit

    try:
        setup_file_logging(tmp_path)
        diagnostics.record("stage.end", stage="rank", outcome="ok", model="example")
        emit("stage.finished", stage="rank", outcome="ok")
        emit("stage.finished", stage="extract", outcome="skipped")
        text = logs.snapshot_logs(tmp_path).decode()
        assert text.count("stage=rank") == 1 and "model=example" in text
        assert "stage=extract outcome=skipped" in text
    finally:
        _detach(tmp_path)
