# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Exercise publication sequencing without writing to Git or GitHub."""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize(
    "draft,fail_upload,missing_msi",
    [
        (False, False, False),
        (True, False, False),
        (False, True, False),
        (False, False, True),
    ],
)
def test_release_is_published_only_after_every_asset_and_feed(
    tmp_path: Path, draft: bool, fail_upload: bool, missing_msi: bool
):
    powershell = shutil.which("powershell")
    if not powershell:
        pytest.skip("Windows PowerShell required")
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    for name in ("release.ps1", "release_manifest.py"):
        shutil.copy(ROOT / "scripts" / name, scripts / name)
    (tmp_path / "pyproject.toml").write_text('[project]\nversion = "0.2.3"\n')
    dist = tmp_path / "dist"
    dist.mkdir()
    extra = dist / "unrelated.whl"
    extra.write_bytes(b"preserve unrelated files")
    (dist / "App_0.2.3_x64-setup.exe").write_bytes(b"test installer")
    (dist / "App_0.2.3_x64-setup.exe.sig").write_text("c2lnbmF0dXJl")
    if not missing_msi:
        (dist / "App_0.2.3_x64_en-US.msi").write_bytes(b"test MSI")
        (dist / "App_0.2.3_x64_en-US.msi.sig").write_text("bXNp")
    log = tmp_path / "calls.jsonl"
    harness = tmp_path / "release-test.ps1"
    harness.write_text(
        r"""
Import-Module Microsoft.PowerShell.Utility
function git {
    $global:LASTEXITCODE = 0
    switch ($args[0]) {
        'remote' { 'https://gitenterprise.example/team/app.git' }
        'rev-parse' { '1234567890abcdef' }
        'credential' { 'password=fixture-token' }
    }
}
function Invoke-RestMethod {
    param($Uri, $Headers, $Method = 'Get', $Body, $ContentType, $InFile)
    @{method=$Method; uri=$Uri; file=$InFile; body=$Body} |
        ConvertTo-Json -Compress | Add-Content $env:TEST_LOG
    if ($Method -eq 'Get' -and $Uri -match '/repos/team/app$') {
        return @{permissions=@{push=$true}}
    }
    if ($Method -eq 'Get') { return @() }
    if ($Method -eq 'Post' -and $Uri -match '/releases$') {
        return @{id=9; upload_url='https://gitenterprise.example/uploads{?name,label}';
                 html_url='https://gitenterprise.example/team/app/releases/tag/v0.2.3'}
    }
    if ($InFile) {
        if ($env:TEST_FAIL -eq '1') { throw 'fixture upload failed' }
        $name = [IO.Path]::GetFileName($InFile)
        return @{name=$name; browser_download_url="https://gitenterprise.example/team/app/releases/download/untagged-draft/$name"}
    }
}
$extra = @{}
if ($env:TEST_DRAFT -eq '1') { $extra.Draft = $true }
& $env:TEST_RELEASE -SkipBuild -Python $env:TEST_PYTHON @extra
""",
        encoding="utf-8",
    )
    result = subprocess.run(
        [powershell, "-NoProfile", "-NonInteractive", "-File", str(harness)],
        env={
            **os.environ,
            "TEST_LOG": str(log),
            "TEST_RELEASE": str(scripts / "release.ps1"),
            "TEST_PYTHON": sys.executable,
            "TEST_FAIL": "1" if fail_upload else "0",
            "TEST_DRAFT": "1" if draft else "0",
        },
        capture_output=True,
        text=True,
        timeout=30,
    )
    calls = [json.loads(line) for line in log.read_text(encoding="utf-8-sig").splitlines()]
    assert extra.read_bytes() == b"preserve unrelated files"
    assert not any(c["method"] == "Delete" for c in calls)
    if missing_msi:
        assert result.returncode != 0
        assert not any(c["method"] == "Post" for c in calls)
        return
    assert any(c["method"] == "Post" for c in calls), result.stdout + result.stderr
    created = next(c for c in calls if c["method"] == "Post" and c["uri"].endswith("/releases"))
    assert json.loads(created["body"])["draft"] is True
    published = [c for c in calls if c["method"] == "Patch"]
    if fail_upload:
        assert result.returncode != 0
        assert not published
    else:
        assert result.returncode == 0, result.stderr
        assert [Path(c["file"]).name for c in calls if c["file"]] == [
            "App_0.2.3_x64_en-US.msi",
            "latest.json",
        ]
        assert bool(published) is (not draft)
        if published:
            assert calls[-1]["method"] == "Patch"
        feed = json.loads((dist / "latest.json").read_text())
        assert feed["platforms"]["windows-x86_64-msi"]["url"].startswith(
            "https://gitenterprise.example/team/app/releases/download/v0.2.3/"
        )
        assert feed["platforms"]["windows-x86_64-msi"]["url"].endswith(".msi")
        assert "untagged-" not in json.dumps(feed)
        assert set(feed["platforms"]) == {"windows-x86_64-msi"}
