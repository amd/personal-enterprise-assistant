# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The platform switch for code that type-checks on every platform.

mypy evaluates ``sys.platform`` itself and reports the other platform's half as
unreachable. Use ``sys.platform`` directly only around imports that exist on one.
"""

import os
import sys
from pathlib import Path

MACOS: bool = sys.platform == "darwin"
WINDOWS: bool = sys.platform == "win32"


def packaged_mac() -> bool:
    return MACOS and bool(getattr(sys, "frozen", False))


def local_app_data() -> str | None:
    """The per-user directory that holds ``ChiefOfStaff``, where one is defined."""
    if local := os.environ.get("LOCALAPPDATA"):
        return local
    return str(Path.home() / ".local" / "share") if MACOS else None
