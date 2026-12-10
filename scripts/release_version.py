# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Print the release version for a main-branch increment; print nothing for a no-op."""

import json
import re
import sys
import tomllib
from pathlib import Path


def version_tuple(version: str) -> tuple[int, ...]:
    if not re.fullmatch(r"(0|[1-9][0-9]*)(\.(0|[1-9][0-9]*)){2}", version):
        raise ValueError(f"Expected a plain major.minor.patch version, got {version!r}")
    return tuple(map(int, version.split(".")))


def release_version(previous: str) -> str:
    current = tomllib.loads(Path("pyproject.toml").read_text())["project"]["version"]
    if version_tuple(current) < version_tuple(previous):
        raise ValueError(f"Version decreased from {previous} to {current}")
    desktop = Path("desktop")
    rust = desktop / "src-tauri"
    lock = json.loads((desktop / "package-lock.json").read_bytes())
    versions = {
        "npm": json.loads((desktop / "package.json").read_bytes())["version"],
        "npm lock": lock["version"],
        "npm root package": lock["packages"][""]["version"],
        "Tauri": json.loads((rust / "tauri.conf.json").read_bytes())["version"],
        "Cargo": tomllib.loads((rust / "Cargo.toml").read_text())["package"]["version"],
        "OpenAPI": json.loads(Path("openapi.json").read_bytes())["info"]["version"],
    }
    backend = Path("src/chief_of_staff/__init__.py").read_text()
    if f'__version__ = "{current}"' not in backend.splitlines():
        raise ValueError(f"Backend version must match {current}")
    for path, package in [(rust / "Cargo.lock", "desktop"), (Path("uv.lock"), "chief-of-staff")]:
        entries = tomllib.loads(path.read_text())["package"]
        versions[str(path)] = next(row["version"] for row in entries if row["name"] == package)
    for source, version in versions.items():
        if version != current:
            raise ValueError(f"{source} version {version} must match {current}")
    return current if current != previous else ""


if __name__ == "__main__":
    print(release_version(tomllib.loads(sys.stdin.read())["project"]["version"]))
