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
            assert "the traceback would go here" in path.read_text(encoding="utf-8")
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

        monkeypatch.setattr("logging.handlers.RotatingFileHandler.__init__", no)
        assert setup_file_logging(tmp_path) is None


class TestItDoesNotBecomeItsOwnProblem:
    def test_calling_it_twice_does_not_double_write(self, tmp_path):
        """`cos serve --reload` re-enters this, and so does any test. Two
        handlers would write every line twice and halve the useful history."""
        try:
            setup_file_logging(tmp_path)
            setup_file_logging(tmp_path)
            logging.getLogger("chief_of_staff.test").error("once")
            text = (tmp_path / LOG_NAME).read_text(encoding="utf-8")
            assert text.count("once") == 1
        finally:
            _detach(tmp_path)

    def test_it_rotates(self, tmp_path):
        """Unattended from logon, forever. An unrotated log eventually fills a
        laptop disk."""
        from chief_of_staff.logs import BACKUPS, MAX_BYTES

        try:
            setup_file_logging(tmp_path)
            root = logging.getLogger()
            handler = next(h for h in root.handlers if getattr(h, "_cos_tag", ""))
            assert handler.maxBytes == MAX_BYTES
            assert handler.backupCount == BACKUPS
            # Bounded at (backups + the live file) * maxBytes.
            assert (BACKUPS + 1) * MAX_BYTES <= 10 * 1024 * 1024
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
        logging.getLogger("sample").error("still logging")
        assert b"still logging" in path.read_bytes()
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


def test_export_across_live_rotation(tmp_path, monkeypatch):
    monkeypatch.setattr(logs, "MAX_BYTES", 100)
    try:
        setup_file_logging(tmp_path)
        for i in range(7):
            logging.getLogger("sample").warning("rotation record %d", i)
        snapshot = logs.snapshot_logs(tmp_path)
        assert len(list(tmp_path.iterdir())) == logs.BACKUPS + 1
        assert [line[-1:] for line in snapshot.splitlines()] == [b"2", b"3", b"4", b"5", b"6"]
    finally:
        _detach(tmp_path)
