# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Resolve the current user's Downloads directory for requested exports."""

from __future__ import annotations

import sys
from pathlib import Path


def downloads_dir() -> Path:
    """Resolve Downloads through Windows' known-folder API when available."""
    if sys.platform == "win32":
        import pywintypes
        from win32com.shell import shell, shellcon

        try:
            return Path(shell.SHGetKnownFolderPath(shellcon.FOLDERID_Downloads, 0, None))
        except pywintypes.com_error as exc:
            raise OSError("Cannot locate Downloads") from exc
    else:
        return Path.home() / "Downloads"
