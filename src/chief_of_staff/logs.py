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
bounds it at 10 MB forever.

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
from pathlib import Path

LOG_NAME = "cos.log"
MAX_BYTES = 2 * 1024 * 1024
BACKUPS = 4

#: Marks the handler as ours, so re-running `setup_file_logging` is a no-op
#: rather than a second handler writing every line twice. `cos serve --reload`
#: re-enters this, and so does any test that calls it.
_TAG = "cos.file"

FORMAT = "%(asctime)s %(levelname)-7s %(name)s: %(message)s"


def log_path(log_dir: Path) -> Path:
    return log_dir / LOG_NAME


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
        handler = logging.handlers.RotatingFileHandler(
            log_path(log_dir), maxBytes=MAX_BYTES, backupCount=BACKUPS, encoding="utf-8"
        )
    except OSError:
        return None

    handler.setFormatter(logging.Formatter(FORMAT))
    handler.setLevel(level)
    handler._cos_tag = _TAG  # type: ignore[attr-defined]
    root.addHandler(handler)
    # Only raise the root's level, never lower it: a caller that has already
    # asked for DEBUG somewhere should keep it.
    if root.level == logging.NOTSET or root.level > level:
        root.setLevel(level)
    return log_path(log_dir)
