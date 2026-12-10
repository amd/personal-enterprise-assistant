# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

from __future__ import annotations

import json
import os
import subprocess
import sys

from chief_of_staff import diagnostics
from chief_of_staff.diagnostic_file import LIMIT_NOTICE, RAW_LOG_NAME, append_raw


def test_installation_marker_enables_future_launches_without_flags(tmp_path, monkeypatch):
    monkeypatch.setenv("COS_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("COS_VERBOSE", raising=False)
    assert not diagnostics.enabled()
    (tmp_path / "diagnostics.enabled").write_text("diagnostic-preview")
    assert diagnostics.enabled()
    monkeypatch.setenv("COS_VERBOSE", "0")
    assert not diagnostics.enabled()


def test_multiple_processes_append_to_one_valid_raw_log(tmp_path):
    script = (
        "import json,sys; from pathlib import Path; "
        "from chief_of_staff.diagnostic_file import append_raw; "
        "[append_raw(Path(sys.argv[1]), "
        "(json.dumps({'writer':sys.argv[2],'seq':n})+'\\n').encode()) for n in range(80)]"
    )
    processes = [
        subprocess.Popen([sys.executable, "-c", script, str(tmp_path), str(i)])
        for i in range(4)
    ]
    for process in processes:
        assert process.wait(timeout=30) == 0
    rows = [json.loads(line) for line in (tmp_path / RAW_LOG_NAME).read_text().splitlines()]
    assert len(rows) == 320
    assert {(r["writer"], r["seq"]) for r in rows} == {
        (str(i), n) for i in range(4) for n in range(80)
    }


def test_raw_log_limit_is_visible_and_does_not_replace_earlier_evidence(tmp_path, monkeypatch):
    monkeypatch.setattr("chief_of_staff.diagnostic_file.MAX_RAW_BYTES", 200)
    append_raw(tmp_path, b"installer evidence\n")
    append_raw(tmp_path, b"x" * 250)
    append_raw(tmp_path, b"should not be appended")
    text = (tmp_path / RAW_LOG_NAME).read_bytes()
    assert text == b"installer evidence\n" + LIMIT_NOTICE
    assert len(text) <= 200


def test_bootstrap_uses_persistent_marker_and_shared_log(tmp_path):
    (tmp_path / "diagnostics.enabled").write_text("diagnostic-preview")
    env = {**os.environ, "COS_DATA_DIR": str(tmp_path), "COS_API_PORT": "invalid"}
    env.pop("COS_VERBOSE", None)
    result = subprocess.run(
        [sys.executable, "-c", "from chief_of_staff.bootstrap import main; main()", "serve"],
        env=env, capture_output=True, timeout=30,
    )
    assert result.returncode != 0
    rows = [
        json.loads(line)
        for line in (tmp_path / "logs" / RAW_LOG_NAME).read_text(encoding="utf-8").splitlines()
    ]
    assert rows[0]["event"] == "process.start"
    assert any(r["event"] == "cli.failed" for r in rows)
