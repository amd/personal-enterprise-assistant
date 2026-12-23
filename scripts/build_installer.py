# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Build the complete MSI with its signed Tauri update artifact.

Run with .venv/Scripts/python.exe; install .[dev,build] first. A first-time
publisher initializes a key explicitly; other publishers must import that
same key into SecretStore or provide TAURI_SIGNING_PRIVATE_KEY securely.
"""

from __future__ import annotations

import argparse
import html
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

from msi_package import write_template
from native_notices import write_native_notices

from chief_of_staff.auth.secrets import SecretStore

ROOT = Path(__file__).resolve().parents[1]
DESKTOP = ROOT / "desktop"
TAURI = DESKTOP / "src-tauri"
PUBLIC_KEY = ROOT / "packaging" / "updater.pub"
KEY_NAME = "updates.signing.private-key"


def write_root_notices(payload: Path, destination: Path) -> None:
    """Combine the four installed notices into one standalone release document."""
    sections = [
        '<!doctype html><html lang="en"><meta charset="utf-8">',
        "<title>Personal Enterprise Assistant third-party notices</title>",
        "<body><h1>Personal Enterprise Assistant third-party notices</h1>",
    ]
    for relative in (
        "setup/notices/frontend.txt",
        "setup/notices/native.txt",
        "backend/_internal/PYTHON-NOTICES.txt",
    ):
        content = (payload / relative).read_text(encoding="utf-8")
        sections.append(f"<h2>{relative}</h2><pre>{html.escape(content, quote=False)}</pre>")
    rust = (payload / "setup/notices/rust-standard-library.html").read_text(encoding="utf-8")
    body = re.search(r"<body\b[^>]*>(.*)</body\s*>", rust, re.IGNORECASE | re.DOTALL)
    if body is None:
        raise ValueError("Rust standard library notice has no HTML body")
    sections.extend([body[1], "</body></html>"])
    destination.write_text("\n".join(sections) + "\n", encoding="utf-8", newline="\n")


def run(command: list[str], *, cwd: Path = ROOT, env: dict[str, str] | None = None) -> None:
    subprocess.run(command, cwd=cwd, env=env, check=True)  # noqa: S603 -- local build tools


def initialize_key() -> None:
    if PUBLIC_KEY.exists() or SecretStore().get(KEY_NAME):
        raise RuntimeError("An updater identity already exists. Preserve it; do not regenerate it.")
    with tempfile.TemporaryDirectory(prefix="priority-updater-") as temporary:
        key = Path(temporary) / "updater.key"
        # The CLI prints key material, so neither stdout nor stderr may reach logs.
        npx = shutil.which("npx.cmd")
        if not npx:
            raise RuntimeError("Install Node.js before initializing the updater key")
        subprocess.run(  # noqa: S603 -- resolved local Tauri CLI
            [npx, "tauri", "signer", "generate", "--ci", "-p", "", "-w", str(key)],
            cwd=DESKTOP,
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        SecretStore().set(KEY_NAME, key.read_text(encoding="utf-8"))
        PUBLIC_KEY.write_text(key.with_suffix(".key.pub").read_text(), encoding="utf-8")
    print("Updater identity created; private key saved in the Windows secret store.")


def build(
    archive: Path,
    *,
    skip_backend: bool = False,
    bundle_only: bool = False,
    repository: str | None = None,
) -> None:
    if bundle_only and not skip_backend:
        raise ValueError("--bundle-only requires --skip-backend and an unchanged shell/backend")
    if not archive.is_file() or archive.suffix.lower() != ".zip":
        raise ValueError("Provide the supported Lemonade embeddable ZIP")
    if repository is None:
        repository = subprocess.check_output(
            ["git", "remote", "get-url", "origin"],  # noqa: S607
            cwd=ROOT,
            text=True,
        )
    elif bundle_only:
        raise ValueError("A repository override requires rebuilding the desktop shell")
    repository = repository.strip().rstrip("/").removesuffix(".git")
    if not re.fullmatch(r"https://[\w.-]+(?::\d+)?/[\w.-]+/[\w.-]+", repository):
        raise ValueError("Supply a credential-free HTTPS distribution repository.")
    releases = repository + "/releases"
    public_key = PUBLIC_KEY.read_text(encoding="utf-8").strip()
    private_key = os.environ.get("TAURI_SIGNING_PRIVATE_KEY") or SecretStore().get(KEY_NAME)
    if not private_key or not public_key:
        raise RuntimeError("The release updater key is missing; restore it, do not regenerate.")
    payload = TAURI / "payload"
    payload.mkdir(exist_ok=True)
    if not skip_backend:
        run(
            [
                sys.executable,
                "-m",
                "PyInstaller",
                "--noconfirm",
                "--clean",
                "--distpath",
                str(payload),
                "--workpath",
                str(ROOT / "build" / "backend"),
                str(ROOT / "packaging" / "backend.spec"),
            ]
        )
    for launcher in ("cos.exe", "cosw.exe"):
        if not (payload / "backend" / launcher).is_file():
            raise RuntimeError(f"Frozen runtime is missing {launcher}")
    if not (payload / "backend/_internal/PYTHON-NOTICES.txt").is_file():
        raise RuntimeError("Rebuild the frozen runtime to include its third-party notices")
    setup = payload / "setup"
    lemonade = setup / "lemonade"
    lemonade.mkdir(parents=True, exist_ok=True)
    for stale in lemonade.glob("*.zip"):
        stale.unlink()
    shutil.copy2(archive, lemonade / archive.name)
    shutil.copy2(ROOT / "LICENSE", setup / "LICENSE")
    shutil.copy2(ROOT / "scripts" / "install.ps1", setup / "install.ps1")
    shutil.copy2(ROOT / "packaging" / "lifecycle.ps1", setup / "lifecycle.ps1")
    # WiX enumerates the payload before Tauri builds the shell. Build the web
    # assets here so its notices describe exactly the assets embedded below.
    environment = {**os.environ, "VITE_MSI_RELEASES_URL": releases}
    if not bundle_only:
        run(["npm.cmd", "run", "build"], cwd=DESKTOP, env=environment)
    notices = setup / "notices"
    notices.mkdir(exist_ok=True)
    shutil.copy2(DESKTOP / "build/third-party-frontend.txt", notices / "frontend.txt")
    for source in ("installer.wxs", "cos-installer-ui.wxs"):
        shutil.copy2(ROOT / "packaging" / source, notices / source)
    write_native_notices(TAURI, archive, notices / "native.txt")
    powershell = Path(os.environ["WINDIR"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    run(
        [
            str(powershell),
            "-NoProfile",
            "-NonInteractive",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(ROOT / "packaging/compile-msi-actions.ps1"),
            "-Output",
            str(payload / "CosMsiActions.exe"),
        ]
    )
    msi_template = payload / "installer.wxs"
    write_template(payload, ROOT / "packaging/installer.wxs", msi_template)
    config = {
        "build": {"beforeBuildCommand": ""},
        "bundle": {
            "homepage": repository,
            "targets": ["msi"],
            "createUpdaterArtifacts": True,
            "resources": {"payload/backend/": "backend/", "payload/setup/": "setup/"},
            "windows": {
                "wix": {
                    "template": str(msi_template),
                    "fragmentPaths": [str(ROOT / "packaging/cos-installer-ui.wxs")],
                    "upgradeCode": "993475e1-2f10-5b5a-b5ee-01a616c66bc3",
                },
            },
        },
        "plugins": {
            "updater": {
                "pubkey": public_key,
                "endpoints": [releases + "/latest/download/latest.json"],
                "windows": {"installMode": "passive"},
            }
        },
    }
    config_path = payload / "tauri.release.json"
    config_path.write_text(json.dumps(config, indent=2), encoding="utf-8")
    environment["TAURI_SIGNING_PRIVATE_KEY"] = private_key
    environment.setdefault("TAURI_SIGNING_PRIVATE_KEY_PASSWORD", "")
    command = [
        "npm.cmd",
        "run",
        "tauri",
        "bundle" if bundle_only else "build",
        "--",
        "--config",
        str(config_path),
    ]
    run(
        command,
        cwd=DESKTOP,
        env=environment,
    )
    version = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]
    msis = list((TAURI / "target/release/bundle/msi").glob(f"*_{version}_x64_*.msi"))
    if len(msis) != 1:
        raise RuntimeError("Expected one version-matched MSI")
    assets = [
        msis[0],
        msis[0].with_suffix(".msi.sig"),
    ]
    if not all(asset.is_file() for asset in assets):
        raise RuntimeError("The MSI requires an update signature")
    dist = ROOT / "dist"
    dist.mkdir(exist_ok=True)
    for asset in assets:
        shutil.copy2(asset, dist / asset.name)
    write_root_notices(payload, ROOT / "THIRD_PARTY_NOTICES.html")
    print(f"Complete MSI and update signature staged in {dist}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--init-update-key", action="store_true")
    parser.add_argument("--repository", help="Generic distribution repository; defaults to origin")
    parser.add_argument("--lemonade-archive", type=Path)
    parser.add_argument("--skip-backend", action="store_true")
    parser.add_argument(
        "--bundle-only",
        action="store_true",
        help="Repackage unchanged binaries for installer-only changes",
    )
    args = parser.parse_args()
    if args.init_update_key:
        initialize_key()
    if args.lemonade_archive:
        build(
            args.lemonade_archive.resolve(),
            skip_backend=args.skip_backend,
            bundle_only=args.bundle_only,
            repository=args.repository,
        )
    elif not args.init_update_key:
        parser.error("--lemonade-archive is required for a build")
