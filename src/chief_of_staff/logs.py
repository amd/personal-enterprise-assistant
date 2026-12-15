# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""One rolling service log, pruned at startup and every minute, even while idle.

Keep recent records from legacy rotations until they expire. New writes compact
the active file in place at the disk limit. Separate diagnostic traces are opt-in.
"""

from __future__ import annotations

import copy
import logging
import queue
import re
import tempfile
import threading
import time
from contextlib import nullcontext, suppress
from datetime import UTC, datetime, timedelta
from pathlib import Path

from .diagnostics import current_run_id, endpoint_label, frame_locations

LOG_NAME = "cos.log"
MAX_BYTES = 10 * 1024 * 1024
_LEGACY_BACKUPS = 4
_QUEUE_SIZE = 4096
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
    legacy = [log_dir / f"{LOG_NAME}.{i}" for i in range(_LEGACY_BACKUPS, 0, -1)]
    return [*legacy, log_path(log_dir)]


def _read(path: Path) -> bytes:
    try:
        if path.is_symlink():
            raise OSError("Unexpected service log link")
        return path.read_bytes()
    except FileNotFoundError:
        return b""


_HTTP = re.compile(
    rb"^(\S+ \S+) (?:INFO|DEBUG) +(?:httpx2?|httpcore2?(?:\.[^:]+)?|uvicorn\.access): "
)
_STATUS = re.compile(rb"HTTP/[\d.]+[\x22 ]+([45]\d\d)\b")


def _service_record(entry: bytes) -> bytes:
    # Apply the same rule when pruning pre-upgrade files and writing new entries.
    http = _HTTP.match(entry)
    if not http:
        return entry
    if status := _STATUS.search(entry):
        return http[1] + b" WARNING http: request failed status=" + status[1] + b"\r\n"
    return b""


def _recent(data: bytes, now: datetime, *, exporting: bool = False) -> bytes:
    """Filter whole records, including any traceback lines after a header."""
    cutoff = now - _WINDOW
    result = bytearray()
    start = None
    for match in _HEADER.finditer(data):
        if start is not None:
            result.extend(_service_record(data[start:match.start()]))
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
        result.extend(_service_record(data[start:]))
    return bytes(result)


def snapshot_logs(log_dir: Path) -> bytes:
    """Drain earlier entries, copy under the writer lock, then filter off-lock."""
    handler = None
    for target in logging.getLogger().handlers:
        if isinstance(target, _QueuedLog):
            target.flush()
            handler = target.sink
            break
    with handler.lock if handler and handler.lock else nullcontext():
        files = [_read(path) for path in _files(log_dir)]
    now = _now()
    return b"".join(_recent(data, now, exporting=True) for data in files)


def save_support_log(downloads: Path, data: bytes) -> Path:
    """Refresh one snapshot atomically, preserving the previous copy on failure."""
    path = downloads / "Chief-of-Staff-support.log"
    _replace(path, data)
    return path


def _replace(path: Path, data: bytes) -> None:
    # A failed write (e.g. disk full) must leave the original intact.
    with tempfile.NamedTemporaryFile(dir=path.parent, delete_on_close=False) as tmp:
        tmp.write(data)
        tmp.close()
        Path(tmp.name).replace(path)


class _ServiceLog(logging.FileHandler):
    def __init__(self, path: Path) -> None:
        super().__init__(path, encoding="utf-8")
        self._prune()

    def emit(self, record: logging.LogRecord) -> None:
        try:
            entry = _service_record((self.format(record) + "\n").encode("utf-8"))
            if not entry:
                return
            if self.stream is None:
                self.stream = self._open()
            text = entry.decode("utf-8").replace("\r\n", "\n")
            size = len(entry) + text.count("\n")
            if size > MAX_BYTES:
                text = text[:24] + " WARNING service: oversized record omitted\n"
                size = len(text.encode("utf-8")) + 1
            if self.stream.tell() + size > MAX_BYTES:
                path = Path(self.baseFilename)
                # Keep whole records and reserve headroom for the next burst.
                data = _read(path)
                budget = min(MAX_BYTES // 2, MAX_BYTES - size)
                start = _HEADER.search(data, max(0, len(data) - budget))
                self.stream.close()
                self.stream = None
                _replace(path, data[start.start():] if start else b"")
                self.stream = self._open()
            self.stream.write(text)
            self.flush()
        except Exception:
            self.handleError(record)

    def _prune(self) -> None:
        active = Path(self.baseFilename)
        now = _now()
        for path in _files(active.parent):
            # A temporarily locked rotation must not disable service logging.
            # Retry it on the next pass. Never log into our own handler here.
            with self.lock or nullcontext(), suppress(OSError):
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


class _QueuedLog(logging.Handler):
    """Serialize writes and pruning without taking the file lock on producers."""

    _cos_tag = _TAG

    def __init__(self, sink: _ServiceLog) -> None:
        super().__init__()
        self.sink = sink
        self._queue: queue.Queue[logging.LogRecord | threading.Event | None] = queue.Queue(
            maxsize=_QUEUE_SIZE
        )
        self._closing = False
        self._dropped = 0
        self._drop_lock = threading.Lock()
        self._worker = threading.Thread(target=self._run, name="service-log-writer", daemon=True)
        self._worker.start()

    def emit(self, record: logging.LogRecord) -> None:
        if self._closing:
            return
        try:
            # API middleware already logs local requests with safe route templates.
            if record.levelno < logging.WARNING and (
                record.name.startswith("apscheduler.") or record.name == "uvicorn.access"
            ):
                return
            # Freeze arguments and discard traceback objects before enqueueing.
            item = copy.copy(record)
            item.msg = record.getMessage()
            if record.name in {"httpx", "httpx2"}:
                # Never enqueue the URL, headers, query or response text.
                status = _STATUS.search(item.msg.encode())
                if not status and record.levelno < logging.WARNING:
                    return
                method = re.match(
                    r"HTTP Request: (GET|POST|PUT|DELETE|PATCH|HEAD|OPTIONS) (\S+)", item.msg
                )
                code = int(status[1]) if status else 0
                item.name = "http"
                severity = logging.ERROR if code >= 500 else logging.WARNING
                item.levelno = max(record.levelno, severity)
                item.levelname = logging.getLevelName(item.levelno)
                verb = method[1] if method else "unknown"
                item.msg = f"request failed method={verb} status={code}"
                if method:
                    item.msg += f" endpoint={endpoint_label(method[2])}"
                if run_id := current_run_id.get():
                    item.msg += f" run_id={run_id}"
            item.args = ()
            item.exc_text = None
            item.exc_info = None
            if record.exc_info and record.exc_info[1] is not None:
                frames = frame_locations(record.exc_info[2])
                item.exc_text = "\n".join([
                    type(record.exc_info[1]).__name__,
                    *(f"  {file}:{line} in {fn}" for file, line, fn in frames),
                ])
            self._queue.put_nowait(item)
        except queue.Full:
            with self._drop_lock:
                self._dropped += 1
        except Exception:
            self.handleError(record)

    def _run(self) -> None:
        deadline = time.monotonic() + _PRUNE_SECONDS
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                self.sink._prune()
                deadline = time.monotonic() + _PRUNE_SECONDS
                continue
            try:
                item = self._queue.get(timeout=remaining)
            except queue.Empty:
                continue
            with self._drop_lock:
                count, self._dropped = self._dropped, 0
            if count:
                self.sink.handle(logging.LogRecord(
                    "service", logging.WARNING, __file__, 0,
                    "Log queue full: dropped %d log entries", (count,), None,
                ))
            if isinstance(item, threading.Event):
                item.set()
            elif item is not None:
                self.sink.handle(item)
            self._queue.task_done()
            if item is None:
                return

    def flush(self) -> None:
        # A FIFO marker waits only for earlier writes, even under continuous load.
        if self._closing:
            return
        done = threading.Event()
        try:
            self._queue.put(done, timeout=5)
        except queue.Full as exc:
            raise OSError("Service log queue is full") from exc
        if not done.wait(5):
            raise OSError("Service log writer is unavailable")

    def close(self) -> None:
        # logging.shutdown also calls close at normal interpreter exit.
        with self.lock or nullcontext():
            if self._closing:
                return
            self._closing = True
        self._queue.put(None)
        self._worker.join()
        self.sink.close()
        super().close()


def setup_file_logging(log_dir: Path, *, level: int = logging.INFO) -> Path | None:
    """Attach a rolling file handler to the root logger. Never raises.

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
        if isinstance(existing, _QueuedLog):
            return Path(existing.sink.baseFilename)

    try:
        log_dir.mkdir(parents=True, exist_ok=True)
        if log_path(log_dir).is_symlink():
            return None
        sink = _ServiceLog(log_path(log_dir))
    except OSError:
        return None

    formatter = logging.Formatter(FORMAT)
    formatter.converter = time.gmtime
    formatter.default_msec_format = "%s,%03dZ"
    sink.setFormatter(formatter)
    try:
        handler = _QueuedLog(sink)
    except RuntimeError:  # Thread creation failed. Keep the service available.
        sink.close()
        return None
    handler.setLevel(level)
    root.addHandler(handler)
    # Only raise the root's level, never lower it: a caller that has already
    # asked for DEBUG somewhere should keep it.
    if root.level == logging.NOTSET or root.level > level:
        root.setLevel(level)
    return log_path(log_dir)
