# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import zipfile
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
POWERSHELL = shutil.which("powershell.exe")
pytestmark = pytest.mark.skipif(POWERSHELL is None, reason="Windows PowerShell required")


def run_script(script, *args, **kwargs):
    return subprocess.run(
        [POWERSHELL, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script), *args],
        capture_output=True,
        text=True,
        timeout=60,
        **kwargs,
    )


def test_collector_allowlist_redaction_and_size_limit(tmp_path):
    root = tmp_path / "data"
    logs = root / "logs"
    logs.mkdir(parents=True)
    (root / "cos-v2.db").write_text("private database")
    (logs / "vault.log").write_text("private vault")
    (logs / "cos.log").write_text("private service body")
    (logs / "diagnostics-123.log").write_text(
        "old prefix\n"
        + "x" * (2 * 1024 * 1024)
        + "\nBearer abc.secret\n"
        + "access_token=secret-value\nuser@example.com\n",
        encoding="utf-8",
    )
    output = tmp_path / "output"
    result = run_script(
        SCRIPTS / "diagnostics.ps1",
        "-Action",
        "Collect",
        "-Root",
        str(root),
        "-OutputDirectory",
        str(output),
    )
    assert result.returncode == 0, result.stdout + result.stderr
    with zipfile.ZipFile(next(output.glob("*.zip"))) as archive:
        assert set(archive.namelist()) == {"diagnostics-123.log", "manifest.json"}
        text = archive.read("diagnostics-123.log").decode("utf-8-sig")
        assert "old prefix" not in text
        assert "abc.secret" not in text
        assert "secret-value" not in text
        assert "user@example.com" not in text
        manifest = json.loads(archive.read("manifest.json").decode("utf-8-sig"))
        assert manifest["files"][0]["truncated"] is True
        assert manifest["files"][0]["bytesRead"] == 2 * 1024 * 1024


def test_collect_without_an_installation(tmp_path):
    output = tmp_path / "output"
    result = run_script(
        SCRIPTS / "diagnostics.ps1",
        "-Root",
        str(tmp_path / "missing"),
        "-OutputDirectory",
        str(output),
    )
    assert result.returncode == 0, result.stdout + result.stderr
    with zipfile.ZipFile(next(output.glob("*.zip"))) as archive:
        assert archive.namelist() == ["manifest.json"]


def test_old_installer_failure_is_captured_and_propagated(tmp_path):
    package = tmp_path / "package"
    package.mkdir()
    (package / "install.ps1").write_text(
        "param([string]$Root)\nWrite-Host 'step before failure'\n"
        "Write-Host \"verbose=$env:COS_VERBOSE\"\nthrow 'synthetic install failure'\n",
    )
    root = tmp_path / "data"
    result = run_script(
        SCRIPTS / "diagnostics.ps1",
        "-Action",
        "Install",
        "-Package",
        str(package),
        "-Root",
        str(root),
    )
    assert result.returncode != 0
    text = next((root / "logs").glob("install-trace-*.log")).read_text(encoding="utf-8-sig")
    assert "step before failure" in text
    assert "verbose=2" in text
    assert "synthetic install failure" in text


def test_new_installer_traces_failure_before_prerequisites(tmp_path):
    root = tmp_path / "data"
    env = {**os.environ, "COS_VERBOSE": "1"}
    result = run_script(
        SCRIPTS / "install.ps1",
        "-Package",
        str(tmp_path / "no-package"),
        "-Root",
        str(root),
        env=env,
    )
    assert result.returncode != 0
    text = next((root / "logs").glob("install-trace-*.log")).read_text(encoding="utf-8-sig")
    assert "No 'wheel' directory" in text
    assert "Install failed at" in text


def test_launcher_refuses_existing_backend_and_retains_failure_log(tmp_path):
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        env = {**os.environ, "COS_API_PORT": str(listener.getsockname()[1])}
        result = run_script(
            SCRIPTS / "diagnostics.ps1",
            "-Action",
            "Start",
            "-Root",
            str(tmp_path),
            env=env,
        )
    assert result.returncode != 0
    text = next((tmp_path / "logs").glob("launcher-trace-*.log")).read_text(encoding="utf-8-sig")
    assert "already listening" in text
    assert "No processes were stopped" in text
