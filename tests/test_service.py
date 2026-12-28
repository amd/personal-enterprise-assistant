# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The logon task that runs `cos serve`.

None of these register anything. The task definition is a pure function of
what it should run, which is deliberate: the three settings most likely to be
wrong are also the three that are invisible when wrong -- a task that runs
perfectly for three days, a laptop that only briefs when plugged in, and a
command that registers successfully and executes the wrong path.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from xml.etree import ElementTree

import pytest

from chief_of_staff import service
from chief_of_staff.errors import ConfigError


@pytest.fixture(autouse=True)
def on_windows(monkeypatch):
    """Task Scheduler. `test_macos_runtime.py` covers launchd."""
    monkeypatch.setattr("chief_of_staff.service.MACOS", False)
    monkeypatch.setattr("chief_of_staff.readiness.MACOS", False)


NS = {"t": "http://schemas.microsoft.com/windows/2004/02/mit/task"}


def parse(xml: str) -> ElementTree.Element:
    # The declaration says UTF-16; ElementTree reads a str fine, but only if
    # the declaration is not fighting it, so parse the body.
    return ElementTree.fromstring(xml.split("?>", 1)[1])


class TestTaskDefinition:
    def test_the_command_and_its_arguments_are_separate_elements(self):
        """The whole reason this registers through XML rather than `/TR`.

        `schtasks /TR` takes one string, so a path with a space has to be
        quoted inside the quoting schtasks already applies -- and getting it
        wrong produces a task that registers successfully and runs something
        else. Separate elements cannot be mis-split.
        """
        root = parse(service.task_xml(Path(r"C:\Program Files\With Space\cosw.exe")))
        exec_node = root.find(".//t:Actions/t:Exec", NS)
        assert exec_node is not None
        assert exec_node.findtext("t:Command", namespaces=NS) == (
            r"C:\Program Files\With Space\cosw.exe"
        )
        assert exec_node.findtext("t:Arguments", namespaces=NS) == "serve"

    def test_there_is_no_execution_time_limit(self):
        """The default is PT72H. A long-running service registered with it
        dies on the third day, and nothing in the app reports why."""
        root = parse(service.task_xml("cosw.exe"))
        assert root.findtext(".//t:Settings/t:ExecutionTimeLimit", namespaces=NS) == "PT0S"

    @pytest.mark.parametrize(
        "field", ["DisallowStartIfOnBatteries", "StopIfGoingOnBatteries"]
    )
    def test_battery_does_not_stop_it(self, field):
        """Both default to true. This is a laptop application, so the defaults
        mean "no briefing unless it is plugged in at 7am"."""
        root = parse(service.task_xml("cosw.exe"))
        assert root.findtext(f".//t:Settings/t:{field}", namespaces=NS) == "false"

    def test_a_second_logon_does_not_start_a_second_server(self):
        """Two uvicorns racing for 8765; the loser's failure is a stack trace
        in a window nobody is looking at."""
        root = parse(service.task_xml("cosw.exe"))
        assert (
            root.findtext(".//t:Settings/t:MultipleInstancesPolicy", namespaces=NS)
            == "IgnoreNew"
        )

    def test_it_triggers_on_logon_as_the_interactive_user(self):
        """Not a Windows service: every credential this reads is scoped to the
        interactive user -- DPAPI blobs and Credential Manager both -- so a
        session-0 principal would start and then read nothing."""
        root = parse(service.task_xml("cosw.exe", user="CORP\\someone"))
        assert root.find(".//t:Triggers/t:LogonTrigger", NS) is not None
        assert root.findtext(".//t:Triggers/t:LogonTrigger/t:UserId", namespaces=NS) == (
            "CORP\\someone"
        )
        assert root.findtext(
            ".//t:Principals/t:Principal/t:LogonType", namespaces=NS
        ) == "InteractiveToken"


class TestWindowlessExecutable:
    def test_it_names_cosw_and_how_to_get_it(self, monkeypatch, tmp_path):
        """An editable install predating the gui-scripts entry point will not
        have it, which is far likelier here than a broken environment -- so
        the error has to name the fix rather than just the missing file."""
        monkeypatch.setattr(service.sys, "executable", str(tmp_path / "python.exe"))
        with pytest.raises(ConfigError) as caught:
            service.windowless_executable()
        assert "cosw" in str(caught.value)
        assert "reinstall" in str(caught.value).lower()

    def test_it_returns_the_path_when_present(self, monkeypatch, tmp_path):
        (tmp_path / "cosw.exe").write_bytes(b"")
        monkeypatch.setattr(service.sys, "executable", str(tmp_path / "python.exe"))
        assert service.windowless_executable() == tmp_path / "cosw.exe"


class TestState:
    @staticmethod
    def _fake(returncode: int, stdout: str = "", stderr: str = ""):
        def run(args, **kwargs):
            return subprocess.CompletedProcess(args, returncode, stdout, stderr)

        return run

    def test_an_absent_task_is_reported_as_absent(self, monkeypatch):
        monkeypatch.setattr(
            subprocess, "run", self._fake(1, stderr="ERROR: The system cannot find the file")
        )
        current = service.state()
        assert not current.registered
        assert "cannot find" in current.detail

    def test_a_registered_task_reports_what_it_runs(self, monkeypatch):
        monkeypatch.setattr(
            subprocess,
            "run",
            self._fake(
                0,
                stdout=(
                    "Folder: \\\r\n"
                    "HostName:      LAPTOP\r\n"
                    "TaskName:      \\ChiefOfStaff\r\n"
                    "Status:        Ready\r\n"
                    "Task To Run:   C:\\venv\\Scripts\\cosw.exe serve\r\n"
                ),
            ),
        )
        current = service.state()
        assert current.registered
        assert current.status == "Ready"
        assert current.command == "C:\\venv\\Scripts\\cosw.exe serve"


class TestSchtasksIsResolvedAbsolutely:
    def test_it_does_not_rely_on_path(self, monkeypatch, tmp_path):
        """This runs with whatever PATH the caller had. A `schtasks.exe`
        earlier in it would be executed in place of the real one."""
        system32 = tmp_path / "System32"
        system32.mkdir()
        (system32 / "schtasks.exe").write_bytes(b"")
        monkeypatch.setenv("SystemRoot", str(tmp_path))
        assert service._schtasks_path() == str(system32 / "schtasks.exe")


class TestLastResult:
    """Issue #36: a crashed `cos serve` reported healthy.

    ``Last Result`` is schtasks' own verdict on the last run, and it is the
    only place that distinguishes "never run", "running right now" and
    "crashed" -- `Status` alone cannot, because a task that crashed a second
    ago and one that is idle between runs both read `Status: Ready`.
    """

    @staticmethod
    def _fake(stdout: str):
        def run(args, **kwargs):
            return subprocess.CompletedProcess(args, 0, stdout, "")

        return run

    def test_a_running_task_is_not_reported_as_failed(self, monkeypatch):
        """267009 (0x41301, SCHED_S_TASK_RUNNING) is success, not a crash code."""
        from chief_of_staff import readiness
        from chief_of_staff.readiness import State

        monkeypatch.setattr(
            subprocess,
            "run",
            self._fake(
                "Folder: \\\r\n"
                "HostName:      LAPTOP\r\n"
                "TaskName:      \\ChiefOfStaff\r\n"
                "Status:        Running\r\n"
                "Task To Run:   C:\\venv\\Scripts\\cosw.exe serve\r\n"
                "Last Result:   267009\r\n"
            ),
        )
        current = service.state()
        assert current.last_result == 267009

        monkeypatch.setattr(service, "state", lambda: current)
        step = readiness._service()
        assert step.state is State.OK

    def test_a_crash_result_is_reported_as_failed(self, monkeypatch):
        from chief_of_staff import readiness
        from chief_of_staff.readiness import State

        monkeypatch.setattr(
            service,
            "state",
            lambda: service.ServiceState(registered=True, status="Ready", last_result=1),
        )
        step = readiness._service()
        assert step.state is State.FAILED
        assert step.remedy

    def test_a_stopped_task_is_not_called_a_crash(self, monkeypatch):
        """267014 (0x41306, SCHED_S_TASK_TERMINATED) means someone ran
        `schtasks /End` -- which `install.ps1` does on purpose before it
        replaces the runtime. Seen live mid-upgrade, where `cos doctor`
        reported `the service crashed on startup (last result 267014)`: a
        false alarm, at the one moment the user is already wondering whether
        the install worked.
        """
        from chief_of_staff import readiness
        from chief_of_staff.readiness import State

        monkeypatch.setattr(
            service,
            "state",
            lambda: service.ServiceState(
                registered=True, status="Ready", last_result=service.TASK_TERMINATED
            ),
        )
        step = readiness._service()
        assert step.state is State.WARN
        assert "crash" not in step.detail.lower() or "not a crash" in step.detail.lower()
        assert "stopped" in step.detail.lower()

    def test_a_clean_exit_means_the_service_is_down_not_ok(self, monkeypatch):
        """`Last Result: 0` is "ran and exited" -- for a long-running server
        that means it is not running anymore, which is a warning, not OK."""
        from chief_of_staff import readiness
        from chief_of_staff.readiness import State

        monkeypatch.setattr(
            subprocess,
            "run",
            self._fake(
                "Folder: \\\r\n"
                "TaskName:      \\ChiefOfStaff\r\n"
                "Status:        Ready\r\n"
                "Task To Run:   C:\\venv\\Scripts\\cosw.exe serve\r\n"
                "Last Result:   0\r\n"
            ),
        )
        step = readiness._service()
        assert step.state is State.WARN

    def test_never_run_yet_warns_rather_than_fails(self, monkeypatch):
        """267011 (0x41303) is schtasks' "has not run yet" -- a fresh install,
        not a crash."""
        from chief_of_staff import readiness
        from chief_of_staff.readiness import State

        monkeypatch.setattr(
            subprocess,
            "run",
            self._fake(
                "Folder: \\\r\n"
                "TaskName:      \\ChiefOfStaff\r\n"
                "Status:        Ready\r\n"
                "Task To Run:   C:\\venv\\Scripts\\cosw.exe serve\r\n"
                "Last Result:   267011\r\n"
            ),
        )
        assert readiness._service().state is State.WARN

    def test_access_denied_is_explained_rather_than_recited(self, monkeypatch):
        """0x80070005, seen live on this machine for a week.

        It fell into the catch-all above and reported "the service crashed on
        startup (last result 2147942405)" with `schtasks /Run` as the remedy --
        a number the reader cannot act on, and a command that reproduces the
        refusal. The task had not crashed: Windows refused to launch it,
        because endpoint security blocks the windowless `cosw.exe` the task
        names. WARN rather than FAILED because the app starts the service
        itself now, so what is lost is the unattended briefing.
        """
        from chief_of_staff import readiness
        from chief_of_staff.readiness import State

        monkeypatch.setattr(
            service,
            "state",
            lambda: service.ServiceState(
                registered=True,
                status="Ready",
                command=str(Path(__file__)),  # exists, so the next check cannot fire
                last_result=service.TASK_ACCESS_DENIED,
            ),
        )
        step = readiness._service()
        assert step.state is State.WARN
        assert "access denied" in step.detail.lower()
        assert "2147942405" not in step.detail
        assert "schtasks /Run" not in (step.remedy or "")

    def test_a_task_pointing_at_a_deleted_binary_says_so(self, monkeypatch):
        """What a failed upgrade leaves behind: the task survives, `Status:
        Ready` reads healthy, and every run fails against a file that is not
        there. Nothing checked the command still resolved."""
        from chief_of_staff import readiness
        from chief_of_staff.readiness import State

        monkeypatch.setattr(
            service,
            "state",
            lambda: service.ServiceState(
                registered=True,
                status="Ready",
                command=r"C:\nowhere\Scripts\cosw.exe serve",
                last_result=1,
            ),
        )
        step = readiness._service()
        assert step.state is State.WARN
        assert "no longer exists" in step.detail

    def test_the_arguments_are_not_mistaken_for_the_path(self, monkeypatch):
        """`schtasks` reports `Task To Run` as the command *and* its arguments
        -- `...\\cosw.exe serve`. Testing the whole string would report every
        healthy install as broken, which is the obvious way to write this."""
        from chief_of_staff import readiness

        real = Path(__file__)
        monkeypatch.setattr(
            service,
            "state",
            lambda: service.ServiceState(
                registered=True,
                status="Ready",
                command=f'"{real}" serve',
                last_result=1,
            ),
        )
        step = readiness._service()
        assert "no longer exists" not in step.detail

    def test_install_is_not_recommended_when_it_cannot_work(self, monkeypatch):
        """`cos service install` needs `cosw.exe`; without it the command exits
        1 with the same message every time. Recommending it there sends the
        reader round a loop."""
        from chief_of_staff import readiness
        from chief_of_staff.readiness import State

        monkeypatch.setattr(
            service, "state", lambda: service.ServiceState(registered=False)
        )

        def no_cosw():
            raise ConfigError("cosw.exe not found")

        monkeypatch.setattr(service, "windowless_executable", no_cosw)

        step = readiness._service()
        assert step.state is State.WARN
        assert "cosw.exe" in step.detail
        assert step.remedy != "cos service install"

    def test_a_locale_without_the_label_yields_unknown_not_a_crash(self, monkeypatch):
        """Same tolerance `state()` already applies to `Status` and `Task To
        Run`: a label it cannot find is unknown, never absent."""
        monkeypatch.setattr(
            subprocess,
            "run",
            self._fake(
                "Carpeta: \\\r\n"
                "Nombre de host:   LAPTOP\r\n"
                "Nombre de tarea:  \\ChiefOfStaff\r\n"
                "Estado:           Listo\r\n"
            ),
        )
        current = service.state()
        assert current.last_result is None
