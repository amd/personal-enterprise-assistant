# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The diagnostic preview's one raw file, shared with the native host and installer."""

from __future__ import annotations

import os
import sys
from pathlib import Path

RAW_LOG_NAME = "ChiefOfStaff-diagnostics.log"
MAX_RAW_BYTES = 100 * 1024 * 1024
LIMIT_NOTICE = b"\nDiagnostic log reached its 100 MiB limit; further trace data is omitted.\n"


def append_raw(log_dir: Path, data: bytes) -> None:
    # All three writers lock byte zero of this separate file before appending.
    # The native host locks the whole file, which includes that byte.
    with (log_dir / "diagnostics.lock").open("a+b") as lock:
        if sys.platform == "win32":
            import msvcrt

            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl

            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        try:
            if os.fstat(lock.fileno()).st_size:
                return
            with (log_dir / RAW_LOG_NAME).open("ab") as output:
                available = MAX_RAW_BYTES - output.tell()
                if available > len(LIMIT_NOTICE):
                    if len(data) + len(LIMIT_NOTICE) <= available:
                        output.write(data)
                    else:
                        output.write(LIMIT_NOTICE)
                        lock.truncate(1)
        finally:
            if sys.platform == "win32":
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(lock.fileno(), fcntl.LOCK_UN)
