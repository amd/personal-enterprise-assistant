# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Opt-in metadata-only diagnostics; never serialize event payloads or exception text."""

from __future__ import annotations

import json
import logging
import logging.handlers
import os
import re
import sys
import threading
import time
import traceback
from contextvars import ContextVar
from pathlib import Path
from types import TracebackType
from typing import Any
from urllib.parse import urlsplit
from uuid import uuid4

from . import __version__
from .diagnostic_file import append_raw
from .platforms import local_app_data

_logger = logging.getLogger("cos.diagnostics")
_logger.propagate = False
_logger.setLevel(logging.INFO)
_started = time.monotonic()
_session = uuid4().hex
_configured = False
_METRICS = {
    "attempt",
    "connections",
    "accounts",
    "reauth_required",
    "unconfigured",
    "skipped_sources",
    "failed_sources",
    "batches",
    "briefing_hour",
    "bytes",
    "calls",
    "chunks",
    "clusters",
    "considered",
    "delay_s",
    "duration_ms",
    "edited",
    "embedded",
    "enabled",
    "env_var_set",
    "expires_in",
    "failed",
    "images",
    "inserted",
    "items",
    "items_in",
    "items_out",
    "lookback_hours",
    "max_items",
    "models_discovered",
    "notifies",
    "output_tokens",
    "pending",
    "people",
    "port",
    "proposals",
    "reviewed",
    "reviews",
    "shortened",
    "size",
    "tasks",
    "tasks_new",
    "sources",
    "tools",
    "input_tokens",
    "status",
    "status_code",
    "errno",
    "winerror",
    "unchanged",
    "updated",
    "window_hours",
}


OFF, BASIC, DETAILED, DEBUG = 0, 1, 2, 3
# A marker without a number predates levels; the diagnostic preview meant "detailed".
_MARKER_DEFAULT = DETAILED
_FRAMEWORK_LEVEL = {BASIC: logging.WARNING, DETAILED: logging.INFO, DEBUG: logging.DEBUG}
_level = OFF


def _parse(value: str, default: int) -> int:
    text = value.strip().lower()
    if text in {"0", "false", "no", "off"}:
        return OFF
    if text in {"true", "yes", "on"}:
        return BASIC
    if text.isdigit():
        return min(int(text), DEBUG)
    return default


def level() -> int:
    """`COS_VERBOSE` wins when set (unknown text = off); otherwise the marker's number."""
    value = os.environ.get("COS_VERBOSE")
    if value is not None:
        return _parse(value, OFF)
    try:
        text = (_data_dir() / "diagnostics.enabled").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return OFF
    return _parse(text, _MARKER_DEFAULT)


def enabled() -> bool:
    return level() >= BASIC


def _data_dir() -> Path:
    root = os.environ.get("COS_DATA_DIR")
    return Path(root) if root else Path(local_app_data() or ".") / "ChiefOfStaff"


current_run_id: ContextVar[str] = ContextVar("current_run_id", default="")
_service = logging.getLogger("chief_of_staff.activity")


def endpoint_label(url: str) -> str:
    """Only fixed operation names can cross the log boundary, never a URL or ID."""
    try:
        parts = urlsplit(url).path.split("/")
    except ValueError:
        return "other"
    for name in reversed(parts):
        if name in {
            "calendarView", "events", "messages", "mailFolders", "users", "manager", "me",
            "notebooks", "sections", "pages", "sites", "drive", "chats", "issues", "pulls",
            "search", "repositories", "models", "system-info", "completions", "embeddings",
            "health", "token", "userinfo", "devicecode", "profiles", "threads", "labels",
        }:
            return name
    return "other"


def frame_locations(tb: TracebackType | None) -> list[tuple[str, int, str]]:
    """Bounded traceback metadata without reading source, locals or exception text."""
    return [
        (Path(frame.f_code.co_filename).name, line, frame.f_code.co_name)
        for frame, line in traceback.walk_tb(tb)
    ][-32:]


def _activity(
    event: str, fields: dict[str, Any], frames: list[tuple[str, int, str]] | None = None,
) -> None:
    # Use the same metadata boundary as event tracing, even when tracing is off.
    if not _service.isEnabledFor(logging.INFO) or not any(
        getattr(h, "_cos_tag", None) == "cos.file" for h in logging.getLogger().handlers
    ):
        return
    if run_id := current_run_id.get():
        fields = {"run_id": run_id, **fields}
    safe = _event_fields(fields)
    # Many reasons are raw exception strings. Only known outcomes are shareable.
    reason = fields.get("reason")
    if isinstance(reason, str) and reason in {
        "no_eligible_sources", "all_attempted_sources_failed",
        "already_running", "first_sync_pending", "lemonade_unreachable", "no source contributed",
    }:
        safe["reason"] = reason.replace(" ", "_")
    outcome = safe.get("outcome")
    severity = logging.INFO
    if "exception" in safe or event.endswith(".failed") or outcome in {"failed", "timeout"}:
        severity = logging.ERROR
    elif outcome in {"degraded", "partial", "retry", "missing", "empty"} or event in {
        "sync.no_model", "briefing.not_saved", "index.incomplete", "fetch.no_sources",
    } or event.endswith(".unrecorded"):
        severity = logging.WARNING
    summary = " ".join(f"{key}={value}" for key, value in safe.items() if value != "")
    if frames:
        summary += " frames=" + ">".join(f"{file}:{line}:{fn}" for file, line, fn in frames[-12:])
    _service.log(severity, "%s%s", event, f" {summary}" if summary else "")


def record(event: str, **fields: Any) -> None:
    if event in {
        "stage.start", "stage.end", "graph.request", "desktop.action",
        "fetch.selection", "source.unconfigured", "connection.attempt", "connection.connected",
    }:
        _activity(event, fields)
    if not _configured:
        return
    _logger.info(
        json.dumps(
            {
                "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "pid": os.getpid(),
                "thread": threading.get_ident(),
                "session": _session,
                "elapsed_ms": round((time.monotonic() - _started) * 1000),
                "event": event,
                **fields,
            },
            ensure_ascii=True,
        )
    )


def detail(event: str, **fields: Any) -> None:
    """Per-request events: level 2 and above, too frequent for the default."""
    if _level >= DETAILED:
        record(event, **fields)


def failure(event: str, exc: BaseException, **fields: Any) -> None:
    # No exception message, source lines or locals: all can contain source data or keys.
    codes = {
        key: value
        for key in ("status", "status_code", "errno", "winerror")
        if isinstance(value := getattr(exc, key, None), int)
    }
    response_status = getattr(getattr(exc, "response", None), "status_code", None)
    if isinstance(response_status, int):
        codes.setdefault("status_code", response_status)
    frames = frame_locations(exc.__traceback__)
    metadata = {**fields, **codes, "exception": type(exc).__name__}
    if event != "framework.exception":
        _activity(event, metadata, frames)
    if _configured:
        record(event, **metadata, frames=[
            {"file": file, "line": line, "function": fn} for file, line, fn in frames
        ])


def _event_fields(data: dict[str, Any]) -> dict[str, Any]:
    return {
        key: value
        for key, value in data.items()
        if (key in _METRICS and isinstance(value, (bool, int, float)))
        or (
            key
            in {
                "exception",
                "exception_type",
                "action",
                "section",
                "method",
                "endpoint",
                "request_id",
                "run_id",
                "stage",
                "source",
                "tag",
                "trigger",
                "model",
                "route_to",
                "provider",
                "mode",
                "outcome",
            }
            and isinstance(value, str)
            and len(value) <= 80
            and all(c.isalnum() or c in "._-" for c in value)
        )
    }


def record_event(type_: str, data: dict[str, Any]) -> None:
    lifecycle = type_.startswith((
        "sync.", "scheduler.", "source.", "fetch.", "collect.", "stage.", "chat.turn_",
        "models.", "router.", "index.", "lemonade.", "review.", "briefing.",
    )) or type_.endswith(".failed")
    # Persistence replays stages already timed by stage.end. Retain skipped
    # stages (no span) and final downgrades after a caller handled an error.
    replay = type_ == "stage.finished" and data.get("outcome") not in {"skipped", "degraded"}
    if lifecycle and not replay and type_ not in {"sync.progress", "sync.log"}:
        _activity(type_, data)
    if _configured:
        record(f"bus.{type_}", **_event_fields(data))


class _FrameworkHandler(logging.Handler):
    def emit(self, record_: logging.LogRecord) -> None:
        record(
            "framework.log",
            logger=record_.name,
            level=record_.levelname,
            file=Path(record_.pathname).name,
            line=record_.lineno,
        )
        if record_.exc_info and isinstance(record_.exc_info[1], BaseException):
            failure("framework.exception", record_.exc_info[1])


class _SharedHandler(logging.Handler):
    def __init__(self, log_dir: Path) -> None:
        super().__init__()
        self.log_dir = log_dir

    def emit(self, record_: logging.LogRecord) -> None:
        try:
            append_raw(self.log_dir, (self.format(record_) + "\n").encode("utf-8"))
        except OSError:
            self.handleError(record_)


def configure(log_dir: Path) -> None:
    """Called before importing the CLI, including in the windowless entry point."""
    global _configured, _level
    current = level()
    if _configured or current < BASIC:
        return
    try:
        log_dir.mkdir(parents=True, exist_ok=True)
        # Per-process files avoid Windows rotating-file races between CLI and service.
        old: list[tuple[float, Path]] = []
        for path in log_dir.glob("diagnostics-*.log*"):
            if re.fullmatch(r"diagnostics-\d+\.log(?:\.1)?", path.name):
                try:
                    old.append((path.stat().st_mtime, path))
                except FileNotFoundError:
                    continue  # Another CLI process may be pruning at the same time.
        old.sort(key=lambda entry: entry[0], reverse=True)
        for _, path in old[18:]:
            try:
                path.unlink(missing_ok=True)
            except OSError as exc:
                if sys.stderr is not None:
                    print(f"Diagnostic retention skipped: {type(exc).__name__}", file=sys.stderr)
        handler = logging.handlers.RotatingFileHandler(
            log_dir / f"diagnostics-{os.getpid()}.log",
            maxBytes=2 * 1024 * 1024,
            backupCount=1,
            encoding="utf-8",
        )
    except OSError as exc:
        if sys.stderr is not None:
            print(f"Chief of Staff diagnostics unavailable: {type(exc).__name__}", file=sys.stderr)
        return
    _logger.addHandler(handler)
    _logger.addHandler(_SharedHandler(log_dir))
    _configured = True
    _level = current
    framework_level = _FRAMEWORK_LEVEL[current]
    root = logging.getLogger()
    root.addHandler(_FrameworkHandler(level=framework_level))
    # Only ever lowered. cos.log's handler keeps its own level, so this widens
    # what reaches the diagnostics handler without making cos.log noisier.
    if root.level == logging.NOTSET or root.level > framework_level:
        root.setLevel(framework_level)
    previous = sys.excepthook

    def unhandled(
        kind: type[BaseException],
        exc: BaseException,
        tb: TracebackType | None,
    ) -> None:
        failure("process.unhandled", exc)
        previous(kind, exc, tb)

    sys.excepthook = unhandled
    previous_thread = threading.excepthook

    def thread_unhandled(args: threading.ExceptHookArgs) -> None:
        if args.exc_value is not None:
            failure("thread.unhandled", args.exc_value)
        previous_thread(args)

    threading.excepthook = thread_unhandled
    record("process.start", python=sys.version.split()[0], version=__version__, verbose=current)


def configure_from_environment() -> None:
    if enabled():
        configure(_data_dir() / "logs")
