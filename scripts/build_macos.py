# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Build the Mac app and its disk image for Apple silicon.

Run with the Python that should ship inside the app, with .[build] installed.
Use one from `uv python install`: Homebrew's Python runs only on the macOS
version it was built for. See docs/releasing.md.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import plistlib
import shutil
import sys
import tomllib
from pathlib import Path

from build_installer import DESKTOP, ROOT, TAURI, run, write_root_notices
from native_notices import MACOS, write_native_notices

BUILD = ROOT / "build" / "macos"
SHELLS = TAURI / "target/release/bundle/macos"
# Lemonade's macOS build needs this version, so the app does too.
MINIMUM_MACOS = "26.0"
MACH_O = {b"\xcf\xfa\xed\xfe", b"\xca\xfe\xba\xbe"}


def sign(path: Path) -> None:
    """Ad-hoc. Apple silicon runs no code without at least this."""
    run(["/usr/bin/codesign", "--force", "--sign", "-", str(path)])


def is_mach_o(path: Path) -> bool:
    if path.is_symlink() or not path.is_file():
        return False
    with path.open("rb") as stream:
        return stream.read(4) in MACH_O


def build_backend(payload: Path) -> Path:
    run([
        sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean",
        "--distpath", str(payload), "--workpath", str(BUILD / "pyinstaller"),
        str(ROOT / "packaging" / "backend.spec"),
    ])
    backend = payload / "backend"
    # A frozen app can build and still miss a module, so run it once.
    run([str(backend / "cos"), "version"])
    return backend


def build_shell() -> Path:
    config = {"bundle": {"targets": ["app"], "macOS": {"minimumSystemVersion": MINIMUM_MACOS}}}
    # Cargo never clears this folder, and a stale app must not be picked up.
    shutil.rmtree(SHELLS, ignore_errors=True)
    run(["npm", "run", "tauri", "build", "--", "--config", json.dumps(config)], cwd=DESKTOP)
    (app,) = SHELLS.glob("*.app")
    return app


def assemble(shell: Path, backend: Path, archive: Path, notices: Path) -> Path:
    app = BUILD / "image" / shell.name
    shutil.rmtree(app.parent, ignore_errors=True)
    app.parent.mkdir(parents=True)
    shutil.copytree(shell, app, symlinks=True)
    resources = app / "Contents/Resources"
    shutil.copytree(backend, resources / "backend", symlinks=True)
    (resources / "backend/lemonade").mkdir()
    shutil.copy2(archive, resources / "backend/lemonade" / archive.name)
    shutil.copy2(notices, resources / notices.name)
    shutil.copy2(ROOT / "LICENSE", resources / "LICENSE")
    # `codesign --deep` skips Resources, so sign the backend's own code first.
    for path in sorted((resources / "backend").rglob("*")):
        if is_mach_o(path):
            sign(path)
    sign(app)
    run(["/usr/bin/codesign", "--verify", "--deep", "--strict", str(app)])
    return app


def check_versions(version: str, app: Path) -> None:
    info = plistlib.loads((app / "Contents/Info.plist").read_bytes())
    if info["CFBundleShortVersionString"] != version:
        raise RuntimeError(f"The app is {info['CFBundleShortVersionString']}, not {version}")


def build(archive: Path, *, bundle_only: bool = False) -> Path:
    if sys.platform != "darwin" or platform.machine() != "arm64":
        raise RuntimeError("Build on a Mac with Apple silicon")
    if not archive.name.endswith("-macos-arm64.tar.gz") or not archive.is_file():
        raise ValueError("Provide the Lemonade embeddable macos-arm64 archive")
    version = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]
    payload = BUILD / "payload"
    notices = payload / "setup/notices"
    notices.mkdir(parents=True, exist_ok=True)
    if bundle_only:
        backend = payload / "backend"
        (shell,) = SHELLS.glob("*.app")
    else:
        backend = build_backend(payload)
        shell = build_shell()
    check_versions(version, shell)
    shutil.copy2(DESKTOP / "build/third-party-frontend.txt", notices / "frontend.txt")
    write_native_notices(TAURI, archive, notices / "native.txt", target=MACOS)
    combined = BUILD / "THIRD_PARTY_NOTICES.html"
    write_root_notices(payload, combined)
    app = assemble(shell, backend, archive, combined)

    os.symlink("/Applications", app.parent / "Applications")
    dist = ROOT / "dist"
    dist.mkdir(exist_ok=True)
    image = dist / f"{app.stem.replace(' ', '-')}_{version}_aarch64.dmg"
    run([
        "/usr/bin/hdiutil", "create", "-quiet", "-ov", "-format", "UDZO",
        "-volname", app.stem, "-srcfolder", str(app.parent), str(image),
    ])
    print(f"Disk image staged at {image}")
    return image


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lemonade-archive", type=Path, required=True)
    parser.add_argument(
        "--bundle-only", action="store_true", help="Repackage the backend and shell already built"
    )
    args = parser.parse_args()
    build(args.lemonade_archive.resolve(), bundle_only=args.bundle_only)
