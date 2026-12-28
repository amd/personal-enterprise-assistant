# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Running ``cos serve`` at login on macOS, as a per-user LaunchAgent.

The counterpart of the scheduled task in ``service.py``, which dispatches here.
An agent rather than a daemon because every credential is scoped to the user.
"""

from __future__ import annotations

import os
import plistlib
import re
import subprocess
import sys
import time
from pathlib import Path

from .errors import ConfigError

LABEL = "com.amd.chiefofstaff.service"
_STOP_TIMEOUT_S = 30.0


def plist_path() -> Path:
    return Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"


def executable() -> Path:
    """The ``cos`` to run at login: the frozen app's, or the virtualenv's."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable)
    # Not resolved: a virtualenv's python is a symlink out of the virtualenv.
    candidate = Path(sys.executable).parent / "cos"
    if candidate.is_file():
        return candidate
    raise ConfigError(f"{candidate} not found. Reinstall with `pip install -e .`.")


def _launchctl(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 -- absolute executable, no shell
        ["/bin/launchctl", *args], capture_output=True, text=True, check=False
    )


def _domain() -> str:
    return f"gui/{os.getuid()}"  # type: ignore[attr-defined,unused-ignore]


def _loaded() -> bool:
    return _launchctl("print", f"{_domain()}/{LABEL}").returncode == 0


def definition(command: Path) -> bytes:
    return plistlib.dumps({
        "Label": LABEL,
        "ProgramArguments": [str(command), "serve"],
        "RunAtLoad": True,
        # Not restarted on exit: the app's "stop the backend" must stay stopped.
        "KeepAlive": False,
        "ProcessType": "Interactive",
        "StandardOutPath": "/dev/null",
        "StandardErrorPath": "/dev/null",
    })


def install(command: Path | None = None) -> Path:
    """Register (or replace) the agent, which also starts it. Returns its command."""
    command = command or executable()
    path = plist_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    previous = path.read_bytes() if path.is_file() else None
    _launchctl("bootout", f"{_domain()}/{LABEL}")
    # `bootout` returns before the service has stopped, and `bootstrap` fails until then.
    deadline = time.monotonic() + _STOP_TIMEOUT_S
    while _loaded() and time.monotonic() < deadline:
        time.sleep(0.2)
    path.write_bytes(definition(command))
    result = _launchctl("bootstrap", _domain(), str(path))
    if result.returncode != 0:
        if previous is None:
            path.unlink(missing_ok=True)
        else:
            path.write_bytes(previous)
        detail = (result.stderr or result.stdout).strip()
        raise ConfigError(f"Could not register the {LABEL} login agent: {detail}")
    return command


def register_for_next_login(command: Path) -> None:
    """Register without starting: the caller is already the running service."""
    path = plist_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(definition(command))


def registered_command() -> Path | None:
    """The executable the agent starts, or None when there is no usable agent."""
    try:
        return Path(plistlib.loads(plist_path().read_bytes())["ProgramArguments"][0])
    except (OSError, KeyError, IndexError, TypeError, plistlib.InvalidFileException):
        return None


def remove() -> bool:
    """Unregister the agent and stop it. False when there was nothing to remove."""
    registered = plist_path().is_file()
    _launchctl("bootout", f"{_domain()}/{LABEL}")
    plist_path().unlink(missing_ok=True)
    return registered


def state() -> tuple[bool, str, str, int | None]:
    """Registered, status, command and last exit code."""
    try:
        contents = plistlib.loads(plist_path().read_bytes())
        command = " ".join(map(str, contents["ProgramArguments"]))
    except FileNotFoundError:
        return False, "", "", None
    except (OSError, KeyError, TypeError, plistlib.InvalidFileException) as exc:
        return True, f"unreadable ({type(exc).__name__})", "", None
    result = _launchctl("print", f"{_domain()}/{LABEL}")
    if result.returncode != 0:
        return True, "not loaded", command, None
    status = re.search(r"^\tstate = (.+)$", result.stdout, re.MULTILINE)
    code = re.search(r"^\tlast exit code = (-?\d+)", result.stdout, re.MULTILINE)
    return (
        True, status[1] if status else "", command, int(code[1]) if code else None
    )
