# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Running ``cos serve`` at logon, as a Windows Scheduled Task.

On macOS the same four operations go to ``launch_agent``.

The service is not an optional convenience. It holds the 7am schedule, and it
is where the desktop shell gets its API token -- ``resolve_cos_binary`` in the
Tauri host shells out to ``cos internal api-token`` and every view reads from
``127.0.0.1:8765``. So "start the app" has always meant "remember to start the
service first, in a terminal, and leave it open". That is a reasonable thing to
ask of the person who wrote it and an unreasonable thing to hand a colleague:
closing the window ends the morning briefing, silently, until someone notices
a day with no briefing in it.

A scheduled task rather than a Windows service, because a service runs in
session 0 with no user profile -- and every credential this reads is scoped to
the interactive user, by design. ``auth/secrets.py`` routes a Graph token to a
DPAPI blob tied to the Windows account, and Credential Manager is per-user too.
A session-0 service would start cleanly and then fail to read a single
credential.

**Registered through XML, not ``schtasks`` flags.** ``/TR`` takes the command
and its arguments as one string, so a path with a space needs quotes nested
inside the quoting ``schtasks`` already applies, and the failure is a task that
registers successfully and runs the wrong thing. ``Command`` and ``Arguments``
are separate elements in the XML, so there is nothing to quote.

**It runs ``cosw.exe``**, the ``gui-scripts`` twin of ``cos`` (see
``pyproject.toml``). A console entry point under a scheduled task owns a
console window: it sits in the taskbar, and a user who closes it stops the
service. ``cosw`` is linked against pythonw and creates no console at all --
the packaging-supported answer, rather than a .vbs shim or a hidden-PowerShell
wrapper, both of which only obscure the window they still create.
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

from .errors import ConfigError
from .platforms import MACOS

TASK_NAME = "ChiefOfStaff"

# Settings chosen against how this actually gets used, not the defaults:
#
# * `ExecutionTimeLimit` defaults to **3 days** (`PT72H`), after which the
#   Task Scheduler terminates the task. For anything long-running that is a
#   service that dies on Thursday for no visible reason. `PT0S` means no limit.
# * The battery settings default to *true*, which on a laptop means the
#   service does not start unless it is plugged in -- and this is a laptop
#   application.
# * `IgnoreNew` so logging in twice does not race a second uvicorn onto a port
#   the first one holds.
_TASK_XML = """<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Description>Chief of Staff: the local API, SSE stream and morning schedule.</Description>
    <URI>\\{task_name}</URI>
  </RegistrationInfo>
  <Triggers>
    <LogonTrigger>
      <Enabled>true</Enabled>
      <UserId>{user}</UserId>
    </LogonTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author">
      <UserId>{user}</UserId>
      <LogonType>InteractiveToken</LogonType>
      <RunLevel>LeastPrivilege</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <AllowHardTerminate>true</AllowHardTerminate>
    <StartWhenAvailable>true</StartWhenAvailable>
    <RunOnlyIfNetworkAvailable>false</RunOnlyIfNetworkAvailable>
    <IdleSettings>
      <StopOnIdleEnd>false</StopOnIdleEnd>
      <RestartOnIdle>false</RestartOnIdle>
    </IdleSettings>
    <AllowStartOnDemand>true</AllowStartOnDemand>
    <Enabled>true</Enabled>
    <Hidden>false</Hidden>
    <RunOnlyIfIdle>false</RunOnlyIfIdle>
    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>
    <Priority>7</Priority>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>{command}</Command>
      <Arguments>serve</Arguments>
    </Exec>
  </Actions>
</Task>
"""


# Task Scheduler result codes, named because the bare numbers read backwards.
# For a task that is *meant* to stay up, RUNNING is the success condition and a
# clean exit is the failure one.
TASK_RUNNING = 267009  # 0x41301 SCHED_S_TASK_RUNNING
TASK_NEVER_RAN = 267011  # 0x41303 SCHED_S_TASK_HAS_NOT_RUN
# 0x41306 SCHED_S_TASK_TERMINATED -- someone ran `schtasks /End`, which is a
# deliberate act, not a failure. `install.ps1` does exactly this before
# replacing the runtime, so an upgrade passes through this value every time.
TASK_TERMINATED = 267014
# 0x80070005 E_ACCESSDENIED, as Task Scheduler reports it. Not a crash and not
# a permissions mistake the user made: the task is registered correctly and
# Windows refused to launch the binary it names. Corporate endpoint security
# blocking a windowless executable under %LOCALAPPDATA% is the observed cause --
# a logon task starting one is a recognised persistence pattern, so an EDR
# blocking it is doing its job. It is indistinguishable from any other refusal
# here, which is why the remedy has to offer both readings.
TASK_ACCESS_DENIED = 2147942405


@dataclass(frozen=True, slots=True)
class ServiceState:
    """What the Task Scheduler says, or why it could not be asked."""

    registered: bool
    status: str = ""
    command: str = ""
    detail: str = ""
    # ``Last Result`` -- schtasks' verdict on the most recent run, and the only
    # field that separates "running", "never ran" and "crashed". ``Status``
    # cannot: a task that died a second ago and one that is idle between runs
    # both read ``Ready``. Its scale is inverted from a shell's: ``267009``
    # (``0x41301`` ``SCHED_S_TASK_RUNNING``) is the healthy value for a
    # long-running server, and ``0`` means the process exited -- i.e. down.
    # ``None`` when the label was absent or unparseable (see ``state()``).
    last_result: int | None = None


def current_user() -> str:
    """``DOMAIN\\user``, the form a LogonTrigger's ``UserId`` expects."""
    if MACOS:
        return os.environ.get("USER", "")
    domain = os.environ.get("USERDOMAIN", "")
    user = os.environ.get("USERNAME", "")
    return f"{domain}\\{user}" if domain else user


def windowless_executable() -> Path:
    """``cosw.exe`` beside the interpreter, or an explanation of its absence.

    An editable install from before ``gui-scripts`` was added will not have it
    until the package is reinstalled, and that is a far more likely cause here
    than a broken environment.
    """
    if MACOS:
        from . import launch_agent

        return launch_agent.executable()
    scripts = Path(sys.executable).resolve().parent
    candidate = scripts / "cosw.exe"
    if candidate.is_file():
        return candidate
    raise ConfigError(
        f"{candidate} not found. It is created by the `cosw` gui-scripts entry "
        "point, so a reinstall (`uv sync` or `pip install -e .`) is the fix "
        "when it was simply never built -- an editable install from before "
        "that entry point existed, for example.\n"
        "If a reinstall just failed to write it, that is the other cause and a "
        "reinstall will not help: endpoint security blocking a windowless "
        "executable under %LOCALAPPDATA% has been seen to do exactly this. The "
        "app starts the service itself, so only the 7am briefing on a morning "
        "you do not open it is lost."
    )


def _schtasks_path() -> str:
    """The absolute path to schtasks.exe.

    Absolute rather than relying on PATH: this runs with whatever PATH the
    caller had, and a `schtasks.exe` earlier in it would be executed instead.
    Falls back to the bare name only if System32 is somehow not there, which
    keeps a strange environment working rather than failing on the lookup.
    """
    system_root = os.environ.get("SystemRoot", r"C:\Windows")
    candidate = Path(system_root) / "System32" / "schtasks.exe"
    return str(candidate) if candidate.is_file() else "schtasks"


def _schtasks(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 -- absolute executable, no shell
        [_schtasks_path(), *args],
        capture_output=True,
        text=True,
        check=False,
    )


def task_xml(command: Path | str, *, user: str | None = None) -> str:
    """The task definition, as a pure function of what it should run.

    Separate from ``install`` so the parts that are easy to get wrong and
    invisible when wrong -- the execution time limit, the battery settings,
    and command/arguments being distinct elements -- can be asserted without
    registering anything on the machine running the tests.
    """
    return _TASK_XML.format(
        task_name=TASK_NAME,
        user=user if user is not None else current_user(),
        command=command,
    )


def install(executable: Path | None = None) -> Path:
    """Register (or replace) the logon task. Returns the command it will run."""
    if MACOS:
        from . import launch_agent

        return launch_agent.install(executable)
    command = executable or windowless_executable()
    xml = task_xml(command)
    # schtasks reads the file as UTF-16 when the declaration says so, and
    # silently mis-parses a UTF-8 file that claims otherwise.
    handle = tempfile.NamedTemporaryFile(
        "w", suffix=".xml", delete=False, encoding="utf-16", newline="\r\n"
    )
    try:
        handle.write(xml)
        handle.close()
        result = _schtasks("/Create", "/TN", TASK_NAME, "/XML", handle.name, "/F")
        if result.returncode != 0:
            detail = (result.stderr or result.stdout).strip()
            raise ConfigError(f"Could not register the {TASK_NAME} task: {detail}")
    finally:
        Path(handle.name).unlink(missing_ok=True)
    return command


def remove() -> bool:
    """Delete the task. False when there was nothing to delete."""
    if MACOS:
        from . import launch_agent

        return launch_agent.remove()
    result = _schtasks("/Delete", "/TN", TASK_NAME, "/F")
    return result.returncode == 0


def state() -> ServiceState:
    """Whether the task is registered, and what it is set to run.

    Parsed from ``/Query /FO LIST /V``, which is stable across locales in its
    *shape* but not in its labels -- so this reads the fields positionally by
    their English labels and treats anything it cannot find as unknown rather
    than as absent. Reporting "not registered" because a label was translated
    would send someone to re-register a task that is already there.
    """
    if MACOS:
        from . import launch_agent

        registered, status, command, code = launch_agent.state()
        return ServiceState(registered, status=status, command=command, last_result=code)
    result = _schtasks("/Query", "/TN", TASK_NAME, "/FO", "LIST", "/V")
    if result.returncode != 0:
        return ServiceState(registered=False, detail=(result.stderr or "").strip()[:120])

    fields: dict[str, str] = {}
    for line in result.stdout.splitlines():
        label, sep, value = line.partition(":")
        if sep:
            fields[label.strip().lower()] = value.strip()
    return ServiceState(
        registered=True,
        status=fields.get("status", ""),
        command=fields.get("task to run", ""),
        last_result=_as_int(fields.get("last result")),
    )


def _as_int(value: str | None) -> int | None:
    """``Last Result`` as a number, or ``None`` when it cannot be read.

    Same tolerance the rest of ``state()`` applies: a label this build does not
    recognise -- a translated one, or a schtasks that prints the code in hex --
    is *unknown*, not zero. Defaulting to ``0`` would be the worst available
    answer, because ``0`` is a meaningful value here that means the service
    exited.
    """
    if value is None:
        return None
    try:
        return int(value.strip())
    except ValueError:
        return None
