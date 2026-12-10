# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Five files carry the version, and they have to agree.

Not pedantry about tidiness. The packaging scripts select artifacts *by*
version: the wheel by `chief_of_staff-<v>-*.whl`, the installer by
`*_<v>_*-setup.exe`. If `pyproject.toml` says 0.1.2 and `tauri.conf.json` still
says 0.1.1, the build succeeds, the package is assembled, and it ships a wheel
and an installer that disagree -- which is what v0.1.1 did, because the
installer was chosen with `Select-Object -First 1` from a bundle directory
cargo never cleans.

`openapi.json` embeds the version too, so `test_openapi_contract` already
fails on a bump that forgets to refresh it. This covers the other four.
"""

from __future__ import annotations

import json
import re
import tomllib
from pathlib import Path

import pytest

import chief_of_staff

REPO = Path(__file__).resolve().parents[1]


def pyproject_version() -> str:
    with (REPO / "pyproject.toml").open("rb") as handle:
        return str(tomllib.load(handle)["project"]["version"])


def json_version(relative: str) -> str:
    return str(json.loads((REPO / relative).read_text(encoding="utf-8"))["version"])


def cargo_version() -> str:
    text = (REPO / "desktop/src-tauri/Cargo.toml").read_text(encoding="utf-8")
    # The first `version` under [package], not a dependency's.
    match = re.search(r'^\s*version\s*=\s*"([^"]+)"', text, re.MULTILINE)
    assert match is not None, "no version in desktop/src-tauri/Cargo.toml"
    return match.group(1)


@pytest.mark.parametrize(
    ("name", "reader"),
    [
        ("chief_of_staff.__version__", lambda: chief_of_staff.__version__),
        ("desktop/package.json", lambda: json_version("desktop/package.json")),
        (
            "desktop/src-tauri/tauri.conf.json",
            lambda: json_version("desktop/src-tauri/tauri.conf.json"),
        ),
        ("desktop/src-tauri/Cargo.toml", cargo_version),
    ],
)
def test_it_matches_pyproject(name, reader):
    expected = pyproject_version()
    actual = reader()
    assert actual == expected, (
        f"{name} is {actual!r} but pyproject.toml is {expected!r}. "
        "Packaging selects artifacts by version, so a mismatch ships a wheel "
        "and an installer that disagree."
    )
