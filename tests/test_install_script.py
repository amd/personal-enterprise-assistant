# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Installer idempotency and bundled-runtime upgrade regressions.

The older guards inspect command shape because the failures were missing
flags. The version-aware upgrade tests execute the installer's real helper
with a fake CLI and mocked process control. The separate
`scripts/test_install_upgrade.ps1` rehearses complete old/new packages in a
temporary installation without starting the app or service.

**Why it is worth a test at all.** `install.md` promises "It is idempotent --
safe to re-run, and re-running is the intended way to make progress", and
`cos doctor` prints a list that the reader is expected to work down by
re-running. Current uv refuses *any* occupied venv target, so without
`--allow-existing` that promise is false on every machine that has already
installed once -- and on one left half-installed by an interrupted run, the
documented remedy cannot ever clear it.

The failure is also quiet in the worst way: over a healthy runtime the
install still *succeeds*, because `uv pip install` targets the venv's
python.exe directly, so the only symptom is a block of red text in the middle
of a working install. Nothing fails, and the next person to read it learns to
ignore installer errors.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "install.ps1"


@pytest.fixture(scope="module")
def script() -> str:
    return SCRIPT.read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def venv_line(script: str) -> str:
    lines = [ln.strip() for ln in script.splitlines() if re.match(r"^\s*uv venv\b", ln)]
    assert len(lines) == 1, f"expected exactly one `uv venv` invocation, found {lines}"
    return lines[0]


class TestTheVenvIsCreatedIdempotently:
    def test_it_tolerates_a_target_that_already_exists(self, venv_line: str):
        """The whole bug. Without this, a second run dies on
        "A virtual environment already exists at"."""
        assert "--allow-existing" in venv_line

    def test_it_does_not_clear_the_target(self, venv_line: str):
        """`--clear` would also make the command succeed, and would throw away
        a working runtime on every ordinary re-run. The wheel install that
        follows overwrites what it needs to; nothing needs the rest gone."""
        assert "--clear" not in venv_line

    def test_the_interpreter_stays_pinned(self, venv_line: str):
        """Unrelated to idempotency and easy to lose while editing the same
        line: without `--python` the venv inherits whatever is first on PATH."""
        assert "--python 3.12" in venv_line


class TestTheInstallIsStillVerified:
    def test_a_missing_cos_exe_is_fatal(self, script: str):
        """The check that turned the uv failure into a clear error instead of
        a silently broken install. It must stay fatal -- `--allow-existing`
        removes the cause, not the need for the check."""
        assert "cos.exe is missing" in script

    def test_the_installers_exit_code_is_actually_read(self, script: str):
        """This check existed and did not work.

        `Test-Path cos.exe` was the only gate, and `cos.exe` *survives* the
        failure this machine hits -- uv writes the console script, then dies
        writing the windowless one. So a real install error printed a block of
        red text and then "cos installed" in green directly beneath it, which
        is worse than having no check at all: it teaches the reader that
        installer errors are noise.
        """
        assert "$installExit = $LASTEXITCODE" in script
        assert "$installExit -ne 0" in script

    def test_cosw_exe_is_verified_by_name(self, script: str):
        """The binary the logon task actually runs, and the one that goes
        missing. Left unchecked it surfaced a hundred lines later as "Could not
        register the logon task", which names neither the file nor the cause."""
        assert "cosw.exe" in script

    def test_a_degraded_install_is_not_reported_as_a_failed_one(self, script: str):
        """A non-zero uv exit must not become a blanket `throw`. Measured: after
        this failure the package is fully installed and importable and only the
        launcher is missing, so aborting would turn a usable degraded install
        into no install at all. The runtime, not the exit code, decides."""
        assert "--help" in script
        assert "degraded install" in script.lower()

    def test_but_the_dependencies_are_checked_too(self, script: str):
        """`cos --help` proves the console script and the top-level import, and
        nothing about the packages imported lazily underneath -- which is
        exactly the half a partial `uv` run leaves out. An install missing
        python-docx passes `--help` and then indexes every document in the
        user's OneDrive as a title with no text, silently, for as long as the
        install lasts."""
        assert "importlib.import_module" in script
        for package in ("docx", "pptx", "pypdf", "openpyxl"):
            assert f'"{package}"' in script

    def test_the_check_imports_rather_than_looking_for_a_spec(self, script: str):
        """`find_spec` answers yes for a package whose files are on disk and
        whose import raises -- which is exactly what an interrupted `uv pip
        install` leaves behind. A guard weaker than its own bug reports the
        all-clear on it."""
        called = [
            ln for ln in script.splitlines()
            if "find_spec" in ln and not ln.strip().startswith("#")
        ]
        assert not called, f"find_spec is used again: {called}"

    def test_a_missing_dependency_stops_the_install(self, script: str):
        """Not a warning. The symptom appears weeks later as "this product
        gives empty answers", with nothing connecting it back to here."""
        assert "packages missing" in script


class TestTheServiceStartsBeforeTheStepsThatNeedIt:
    """Ordering, asserted because nothing else can catch it.

    `embed-setup`, `capacity-setup`, `context-setup` and `lemonade provider`
    all register something *with* a running Lemonade, and the only thing that
    starts Lemonade is `cos serve` -- which the service step launches. With
    those four ahead of it, every one of them warned on every fresh install, so
    a genuinely broken install was indistinguishable from a normal first pass.
    A reordering is exactly the kind of change a later edit undoes by accident.
    """

    @staticmethod
    def _at(script: str, needle: str) -> int:
        index = script.find(needle)
        assert index != -1, f"{needle!r} is no longer in install.ps1"
        return index

    def test_the_service_step_comes_first(self, script: str):
        service = self._at(script, 'Write-Step "Background service"')
        for later in (
            'Write-Step "Embedding capacity"',
            'Write-Step "Model capacity"',
            'Write-Step "Chat context"',
            'Write-Step "Cloud gateway"',
        ):
            assert service < self._at(script, later), f"{later} must come after the service"

    def test_it_waits_for_lemonade_in_between(self, script: str):
        """Starting the service is not enough on its own: it answers
        immediately and brings Lemonade up on a background thread allowed two
        minutes, so without a wait the four steps race it and lose."""
        wait = self._at(script, "lemonade status --wait")
        assert self._at(script, 'Write-Step "Background service"') < wait
        assert wait < self._at(script, 'Write-Step "Embedding capacity"')

    def test_the_service_is_started_even_when_the_logon_task_cannot_be(self, script: str):
        """Measured on the machine this change came from: the logon task could
        not be registered at all, so nothing started Lemonade and all four
        steps warned anyway -- the reordering above bought nothing. The task is
        one way to run `cos serve`, not the only one, so fall back to running
        it directly rather than printing a list of things that did not happen.
        """
        assert "Start-Process -FilePath $cos -ArgumentList 'serve'" in script
        # Never a second one: a service already listening is left alone.
        assert "Test-Listening 8765" in script

    def test_the_fallback_respects_skipservice(self, script: str):
        """`-SkipService` means the user does not want us starting things.
        The fallback lives inside the `else` branch, so the whole block is
        skipped -- asserted by position, since that is what makes it true."""
        skip = self._at(script, "if ($SkipService) {")
        fallback = self._at(script, "Start-Process -FilePath $cos -ArgumentList 'serve'")
        wait_step = self._at(script, 'Write-Step "Waiting for Lemonade"')
        assert skip < fallback < wait_step


class TestTheGatewayKeyIsNotLeftToTheUser:
    """Three things conspired to make a first install fail at the gateway, in
    the least legible way available.

    Without the key Lemonade reports the provider as *registered* and serves
    **zero** models from it, so every chat turn dies on `404 model_not_found:
    Model 'amdoai.gpt-6-sol' was not found` -- which reaches the user as "The
    Chief of Staff service hit an unexpected error" and mentions no key. The
    registration also has to be re-asserted after any Lemonade restart,
    because the key lives in `lemond` process memory.
    """

    def test_the_installer_registers_the_provider(self, script: str):
        assert "lemonade provider" in script

    def test_it_names_both_ways_to_get_the_key(self, script: str):
        """`cos auth gateway` for a key you have, the import script for one
        already in `~/.claude.json`. A remedy that names only one sends half
        the readers looking for something they do not need."""
        assert "cos auth gateway" in script
        assert "import_gateway_key.py" in script

    def test_the_remedy_does_not_point_into_a_scripts_directory(self, script: str):
        """The package has no `scripts/` folder. `install.md` told the reader
        to run `python scripts/import_gateway_key.py` and the zip shipped five
        entries, none of them a script -- a dead reference at the one step the
        install cannot proceed without."""
        assert "scripts/import_gateway_key" not in script


class TestTheLogSaysEachThingOnce:
    """The install log was four reports of one problem.

    A blocked `cosw.exe` produced: uv's own red error block, a "degraded
    install" warning, a five-line explanation, and then `cos service install`'s
    nine-line `ConfigError` a hundred lines further down under its own heading.
    A reader cannot distinguish four reports of one fault from four faults, and
    the install read as far more broken than it was. Separately, `cos setup`
    printed a full readiness table *before* the service, Lemonade and gateway
    steps ran, which the closing `cos doctor` then superseded row for row.
    """

    def test_uv_output_is_captured_and_streamed_only_in_diagnostic_mode(self, script: str):
        """Normal installs stay quiet; diagnostic installs also retain live progress."""
        assert (
            "$installOutput = & uv @pipArgs $wheel.FullName 2>&1 | ForEach-Object {\n"
            "        if ($traceInstall) { Write-Host $_ }\n"
            "        $_\n"
        ) in script
        assert "Out-File -FilePath $installLog" in script

    def test_the_raw_error_still_surfaces_on_a_real_failure(self, script: str):
        """The quieting must not extend to a genuine break. When the runtime
        does not run, uv's own words are the only thing that says why."""
        assert "$installOutput | ForEach-Object { Write-Host $_ }" in script

    def test_the_service_step_is_not_attempted_when_cosw_is_known_missing(
        self, script: str
    ):
        """`cos service install` resolves `cosw.exe` and fails loudly without
        it -- a fact the Python runtime step has already established and
        explained. Calling it anyway only repeats that in a louder format."""
        assert "$coswMissing" in script
        assert "elseif ($coswMissing)" in script

    def test_the_fallback_is_not_nested_inside_the_task_branch(self, script: str):
        """The regression this guards: with the fallback inside the `else`
        that runs `cos service install`, the machine that *cannot* register a
        task -- the one the fallback exists for -- skipped it."""
        assert "if (-not $SkipService -and -not $serviceStarted) {" in script

    def test_only_one_readiness_table_is_printed(self, script: str):
        """`cos db migrate` early, `cos doctor` at the end. `cos setup` is
        migrate-then-report, and its report ran before anything that could fix
        what it reported.

        Asserted on the *invocation*, not on any mention of the words: the
        comments explain at length why the early report was dropped, and a test
        that forbade naming it would forbid saying why.
        """
        assert "& $cos setup" not in script
        assert "$cos db migrate" in script
        assert script.count("& $cos doctor") == 1


class TestCapturingUvDoesNotAbortTheInstall:
    """`2>&1` on a native command is a trap under `$ErrorActionPreference =
    'Stop'`, and this file already records it for `schtasks`.

    Merging stderr makes *any* line written there a terminating
    NativeCommandError. uv writes ordinary progress to stderr -- "Using Python
    3.12.14 environment at ..." -- so the first capture attempt aborted a clean
    install at that line, before the exit code the capture exists to read could
    be looked at. Measured on 0.1.29: `FullyQualifiedErrorId :
    NativeCommandError`, and nothing after it.
    """

    def test_the_preference_is_relaxed_around_the_capture(self, script: str):
        assert "$ErrorActionPreference = 'Continue'" in script

    def test_and_restored_afterwards(self, script: str):
        """In a `finally`, so a throw inside the capture cannot leave the rest
        of the install running under `Continue` -- which would turn every later
        guard in this script into a warning nobody acts on."""
        assert "} finally {" in script
        assert "$ErrorActionPreference = $previousEap" in script


class TestThePortCheckCannotHangTheInstall:
    """`Get-NetTCPConnection` is the obvious cmdlet here and it is unusable.

    Measured on the target machine: no result in over 200 seconds. It loads the
    NetTCPIP CIM module and queries through WMI, which endpoint security can
    make arbitrarily slow -- and the failure shape is the worst available,
    because the installer stops with no output at all. Reported from a real
    run: the log ended at `==> Background service` and sat there.

    A loopback connect answers the same question in ~400ms with no module, no
    WMI and no provider in the way.
    """

    def test_the_slow_cmdlet_is_not_invoked(self, script: str):
        lines = [
            ln for ln in script.splitlines()
            if "Get-NetTCPConnection" in ln and not ln.strip().startswith("#")
        ]
        assert not lines, f"Get-NetTCPConnection is called again: {lines}"

    def test_a_loopback_connect_is_used_instead(self, script: str):
        assert "function Test-Listening" in script
        assert "ConnectAsync('127.0.0.1', $Port)" in script

    def test_the_connect_is_bounded(self, script: str):
        """Unbounded is the same bug with a different cause: a port that drops
        rather than refuses would hang just as completely."""
        assert ".Wait(400)" in script


@pytest.fixture(scope="module")
def fake_lemonade(tmp_path_factory):
    powershell = shutil.which("powershell")
    if powershell is None:
        pytest.skip("Windows PowerShell is required for installer execution tests")
    directory = tmp_path_factory.mktemp("fake-lemonade")
    executable = directory / "lemonade.exe"
    compiler = directory / "compile.ps1"
    compiler.write_text(
        """
Add-Type -OutputType ConsoleApplication -OutputAssembly $env:TEST_EXE -TypeDefinition @'
using System;
public class FakeLemonade {
    public static int Main(string[] args) {
        Console.WriteLine(Environment.GetEnvironmentVariable("TEST_VERSION"));
        return 0;
    }
}
'@
""",
        encoding="utf-8",
    )
    subprocess.run(
        [powershell, "-NoProfile", "-NonInteractive", "-File", str(compiler)],
        env={**os.environ, "TEST_EXE": str(executable)},
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
    )
    return powershell, executable


class TestBundledLemonadeUpgrade:
    @staticmethod
    def run(tmp_path, fake_lemonade, version, *, fail=False, stop_error=False, exited=False):
        powershell, executable = fake_lemonade
        bundle = tmp_path / "lemonade"
        bundle.mkdir()
        if version is not None:
            shutil.copy(executable, bundle / "lemonade.exe")
        calls = tmp_path / "calls.txt"
        cos = tmp_path / "cos.ps1"
        cos.write_text(
            "'bootstrap ' + ($args -join ' ') | Add-Content $env:TEST_CALLS\n"
            "$global:LASTEXITCODE = [int]$env:TEST_EXIT\n",
            encoding="utf-8",
        )
        harness = tmp_path / "upgrade.ps1"
        harness.write_text(
            """
$ErrorActionPreference = 'Stop'
$ast = [System.Management.Automation.Language.Parser]::ParseFile(
    $env:TEST_INSTALLER, [ref]$null, [ref]$null)
$definitions = $ast.FindAll({
    param($node)
    $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and
    $node.Name -in @('Stop-InstallationProcess', 'Install-BundledLemonade')
}, $true)
if ($definitions.Count -ne 2) { throw 'No bundled-runtime upgrade implementation' }
$definitions | ForEach-Object { Invoke-Expression $_.Extent.Text }
function Write-Note { param($Text) }
function Get-Process {
    @(
        [pscustomobject]@{ Id = 101; Path = (Join-Path $env:TEST_BUNDLE 'lemond.exe') }
        [pscustomobject]@{ Id = 202; Path = 'C:\\another-app\\lemond.exe' }
    ) | ForEach-Object {
        $_ | Add-Member NoteProperty HasExited ($env:TEST_EXITED -eq '1')
        $_ | Add-Member ScriptMethod WaitForExit { param($Timeout) return $true }
        $_
    }
}
function Stop-Process {
    param([int]$Id, [switch]$Force)
    "stop $Id" | Add-Content $env:TEST_CALLS
    if ($env:TEST_STOP_ERROR -eq '1') { throw 'Process could not be stopped' }
}
Install-BundledLemonade -Cos $env:TEST_COS -BundleRoot $env:TEST_BUNDLE `
    -Archive (Join-Path $env:TEMP 'lemonade-embeddable-2026.43.3-windows-x64.zip')
""",
            encoding="utf-8",
        )
        result = subprocess.run(
            [powershell, "-NoProfile", "-NonInteractive", "-File", str(harness)],
            env={
                **os.environ,
                "TEST_INSTALLER": str(SCRIPT),
                "TEST_BUNDLE": str(bundle),
                "TEST_COS": str(cos),
                "TEST_CALLS": str(calls),
                "TEST_VERSION": version or "",
                "TEST_EXIT": "1" if fail else "0",
                "TEST_STOP_ERROR": "1" if stop_error else "0",
                "TEST_EXITED": "1" if exited else "0",
            },
            capture_output=True,
            text=True,
            timeout=30,
        )
        return result, calls.read_text(encoding="utf-8-sig") if calls.exists() else ""

    def test_an_old_runtime_is_refreshed_and_only_its_process_is_stopped(
        self, tmp_path, fake_lemonade
    ):
        result, calls = self.run(tmp_path, fake_lemonade, "lemonade version 2026.42.0~1657")
        assert result.returncode == 0, result.stderr
        assert "stop 101" in calls
        assert "stop 202" not in calls
        assert "--force" in calls
        assert "--from" in calls

    def test_a_fresh_install_stages_the_bundled_runtime(self, tmp_path, fake_lemonade):
        result, calls = self.run(tmp_path, fake_lemonade, None)
        assert result.returncode == 0, result.stderr
        assert "--from" in calls
        assert "bootstrap lemonade bootstrap" in calls

    @pytest.mark.parametrize("version", ["2026.43.3", "2026.44.0"])
    def test_a_compatible_runtime_is_not_overwritten(self, tmp_path, fake_lemonade, version):
        result, calls = self.run(tmp_path, fake_lemonade, f"lemonade version {version}")
        assert result.returncode == 0, result.stderr
        assert "stop " not in calls
        assert "--force" not in calls

    def test_an_unreadable_version_stops_the_install(self, tmp_path, fake_lemonade):
        result, calls = self.run(tmp_path, fake_lemonade, "not a version")
        assert result.returncode != 0
        assert "version" in result.stderr.lower()
        assert calls == ""

    def test_a_failed_bootstrap_stops_the_install(self, tmp_path, fake_lemonade):
        result, _ = self.run(
            tmp_path, fake_lemonade, "lemonade version 2026.42.0", fail=True
        )
        assert result.returncode != 0
        assert "stage Lemonade" in result.stderr

    def test_a_process_that_already_exited_does_not_abort_the_upgrade(
        self, tmp_path, fake_lemonade
    ):
        result, calls = self.run(
            tmp_path, fake_lemonade, "lemonade version 2026.42.0",
            stop_error=True, exited=True,
        )
        assert result.returncode == 0, result.stderr
        assert "--force" in calls

    def test_a_process_that_cannot_be_stopped_blocks_replacement(
        self, tmp_path, fake_lemonade
    ):
        result, calls = self.run(
            tmp_path, fake_lemonade, "lemonade version 2026.42.0", stop_error=True
        )
        assert result.returncode != 0
        assert "could not be stopped" in result.stderr
        assert "bootstrap " not in calls

    def test_the_installer_uses_the_upgrade_path(self, script):
        assert "Install-BundledLemonade -Cos $cos" in script
        assert "Stop-Process -Name" not in script
        assert "$runtimePrefix" in script
        assert "if (-not $SkipService) {" in script


DEV_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "ensure_dev_environment.ps1"


@pytest.fixture(scope="module")
def dev_script() -> str:
    return DEV_SCRIPT.read_text(encoding="utf-8")


class TestTheDevEnvironmentTracksItsOwnDependencies:
    """The way four packages went missing on a reviewer's machine.

    The script's entire test used to be "does a venv exist". A branch adds a
    dependency, somebody who already has a venv checks it out, and the editable
    install hands them the branch's *code* against the previous branch's
    *packages*. Nothing errors at startup, because the imports that need the
    new package are lazy -- so the first symptom is a store full of documents
    with no text, found by a reviewer rather than by the tooling.
    """

    def test_it_compares_against_the_file_that_declares_them(self, dev_script: str):
        assert "pyproject.toml" in dev_script
        assert "LastWriteTimeUtc" in dev_script

    def test_the_existence_of_a_venv_is_no_longer_sufficient(self, dev_script: str):
        """The precise regression to guard: an early `exit 0` that asks only
        whether the interpreter is on disk."""
        gate = re.search(r"if \((.*?)\) \{\s*\n\s*exit 0", dev_script, re.S)
        assert gate, "expected a single early-exit gate"
        assert "current" in gate.group(1), f"gate ignores the stamp: {gate.group(1)}"

    def test_the_stamp_lives_inside_the_venv(self, dev_script: str):
        """Deleting the venv must not leave a stamp behind claiming that the
        contents of a directory that no longer exists are up to date."""
        assert "Join-Path $venv '.dependencies-installed'" in dev_script

    def test_the_stamp_is_written_only_after_a_successful_install(self, dev_script: str):
        """A stamp beside a failed install claims the very state the next run
        needs to go and fix."""
        install = dev_script.index("pip install -e")
        guard = dev_script.index("exit $LASTEXITCODE", install)
        assert dev_script.index("Set-Content -Path $stamp") > guard
