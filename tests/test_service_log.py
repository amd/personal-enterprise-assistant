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
