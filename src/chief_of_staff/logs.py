# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""A log file, because under ``cosw.exe`` there is nowhere else for one to go.

``Settings.ensure_dirs`` has always created ``%LOCALAPPDATA%\\ChiefOfStaff\\logs``
and nothing has ever written to it. That is worse than having no directory: it
reads as a place to look, and looking there finds an empty folder.

The gap is only visible in the configuration that matters. Run ``cos serve`` in
a terminal and a traceback goes to the console, so every developer sees their
errors. Run it the way a user does -- the logon task, ``cosw.exe``, a
``gui-scripts`` entry point, i.e. pythonw -- and ``sys.stdout`` and
``sys.stderr`` are ``None`` (see the long note in ``cli.serve``). uvicorn's
re-raise, every unhandled traceback, and anything any module logs all go
nowhere at all.

That is not hypothetical, and it is what this module was written for: a 500
whose own remedy is *"Check the service log for the traceback"*
(``api/unhandled.py``) could not be followed, because the thing it names did
not exist. The error the user sees names a file; the file now exists.

**Rotating, and small.** A log nobody rotates is a log that eventually fills
a laptop disk, and this one runs unattended from logon. Five files of 2 MB
bounds it at 10 MB. Prune at startup and every minute even when idle.

**Never the credential.** The formatter writes whatever a caller passes, so
the rule is the same one the rest of the codebase follows: fingerprint a
secret, never log it. What this module adds is a destination, not a new
licence -- and the one place that was already careful about it,
``api/unhandled.py``, keeps the exception text out of the *response* while
putting it here, which is exactly the split that makes this safe.
"""

from __future__ import annotations

import logging
import logging.handlers
import re
import tempfile
import threading
import time
from contextlib import nullcontext, suppress
from datetime import UTC, datetime, timedelta
from pathlib import Path

LOG_NAME = "cos.log"
MAX_BYTES = 2 * 1024 * 1024
BACKUPS = 4
_PRUNE_SECONDS = 60
_WINDOW = timedelta(hours=24)
_HEADER = re.compile(rb"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d,\d{3}Z?) ", re.MULTILINE)

#: Marks the handler as ours, so re-running `setup_file_logging` is a no-op
#: rather than a second handler writing every line twice. `cos serve --reload`
#: re-enters this, and so does any test that calls it.
_TAG = "cos.file"

FORMAT = "%(asctime)s %(levelname)-7s %(name)s: %(message)s"


def log_path(log_dir: Path) -> Path:
    return log_dir / LOG_NAME


def _now() -> datetime:
    return datetime.now(UTC)


def _files(log_dir: Path) -> list[Path]:
    return [log_dir / f"{LOG_NAME}.{i}" for i in range(BACKUPS, 0, -1)] + [log_path(log_dir)]


def _read(path: Path) -> bytes:
    try:
        if path.is_symlink():
            raise OSError("Unexpected service log link")
        return path.read_bytes()
    except FileNotFoundError:
        return b""


def _recent(data: bytes, now: datetime, *, exporting: bool = False) -> bytes:
    """Filter whole records, including any traceback lines after a header."""
    cutoff = now - _WINDOW
    result = bytearray()
    start = None
    for match in _HEADER.finditer(data):
        if start is not None:
            result.extend(data[start:match.start()])
        start = None
        try:
            # astimezone interprets pre-upgrade timestamps without a zone as
            # local wall time. New records carry Z to avoid DST ambiguity.
            stamp = datetime.fromisoformat(match[1].decode()).astimezone(UTC)
        except (ValueError, OSError, OverflowError):
            continue
        if stamp >= cutoff and (not exporting or stamp <= now):
            start = match.start()
    if start is not None:
        result.extend(data[start:])
    return bytes(result)


def snapshot_logs(log_dir: Path) -> bytes:
    """Copy only service logs under the rotation lock, then filter off-lock."""
    handler = next((h for h in logging.getLogger().handlers if isinstance(h, _ServiceLog)), None)
    with handler.lock if handler and handler.lock else nullcontext():
        files = [_read(path) for path in _files(log_dir)]
    now = _now()
    return b"".join(_recent(data, now, exporting=True) for data in files)


def _replace(path: Path, data: bytes) -> None:
    # A failed write (e.g. disk full) must leave the original intact.
    with tempfile.NamedTemporaryFile(dir=path.parent, delete_on_close=False) as tmp:
        tmp.write(data)
        tmp.close()
        Path(tmp.name).replace(path)


class _ServiceLog(logging.handlers.RotatingFileHandler):
    _cos_tag = _TAG

    def __init__(self, path: Path) -> None:
        self._stop = threading.Event()
        super().__init__(path, maxBytes=MAX_BYTES, backupCount=BACKUPS, encoding="utf-8")
        self._prune()
        threading.Thread(target=self._maintain, name="service-log-retention", daemon=True).start()

    def _maintain(self) -> None:
        while not self._stop.wait(_PRUNE_SECONDS):
            self._prune()

    def _prune(self) -> None:
        active = Path(self.baseFilename)
        now = _now()
        for path in _files(active.parent):
            # A temporarily locked rotation must not disable service logging.
            # Retry it on the next pass. Never log into our own handler here.
            with self.lock or nullcontext(), suppress(OSError):
                if self._stop.is_set():
                    return
                data = _read(path)
                kept = _recent(data, now)
                if data == kept:
                    continue
                if path != active and not kept:
                    path.unlink()
                    continue
                if path == active and self.stream is not None:
                    # Windows requires closing the file before replacement.
                    # FileHandler reopens it on the next emit, even on failure.
                    self.stream.close()
                    self.stream = None
                _replace(path, kept)

    def close(self) -> None:
        self._stop.set()
        super().close()


def setup_file_logging(log_dir: Path, *, level: int = logging.INFO) -> Path | None:
    """Attach a rotating file handler to the root logger. Never raises.

    Returns the path, or ``None`` if the log could not be opened -- a service
    that refuses to start because it cannot write a log file would be a worse
    failure than the one this fixes.

    The root logger is the target on purpose. uvicorn, httpx and every module
    here propagate to it, so one handler catches the lot; attaching to named
    loggers would mean maintaining a list that silently goes stale as modules
    are added.
    """
    root = logging.getLogger()
    for existing in root.handlers:
        if getattr(existing, "_cos_tag", "") == _TAG:
            return getattr(existing, "baseFilename", None)

    try:
        log_dir.mkdir(parents=True, exist_ok=True)
        if log_path(log_dir).is_symlink():
            return None
        handler = _ServiceLog(log_path(log_dir))
    except OSError:
        return None

    formatter = logging.Formatter(FORMAT)
    formatter.converter = time.gmtime
    formatter.default_msec_format = "%s,%03dZ"
    handler.setFormatter(formatter)
    handler.setLevel(level)
    root.addHandler(handler)
    # Only raise the root's level, never lower it: a caller that has already
    # asked for DEBUG somewhere should keep it.
    if root.level == logging.NOTSET or root.level > level:
        root.setLevel(level)
    return log_path(log_dir)
