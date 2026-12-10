# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Create an Enterprise wrapper profile with a release-signed update repository."""

from __future__ import annotations

import argparse
import base64
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from chief_of_staff.auth.secrets import SecretStore

FIELD = "COS_SIGNED_UPDATE_REPOSITORY"
DOMAIN = b"chief-of-staff/update-repository/v1\n"
DESKTOP = Path(__file__).resolve().parents[1] / "desktop"
KEY_NAME = "updates.signing.private-key"


def policy(repository: str) -> bytes:
    if not re.fullmatch(
        r"https://[A-Za-z0-9.-]+(?::[0-9]+)?/[\w.-]+/[\w.-]+", repository, re.ASCII
    ):
        raise ValueError("Use the credential-free HTTPS repository URL, without a trailing slash.")
    if any(segment in {".", ".."} for segment in repository.split("/")):
        raise ValueError("Invalid repository path.")
    return DOMAIN + repository.encode("ascii")


def signed_profile(deployment: str, message: bytes, signature: str) -> str:
    if any(line.partition("=")[0].strip() == FIELD for line in deployment.splitlines()):
        raise ValueError("Start from a deployment profile without an existing update policy.")
    encoded = base64.b64encode(message).decode("ascii")
    base64.b64decode(signature, validate=True)
    deployment = deployment.rstrip("\r\n")
    result = f"{deployment}\n{FIELD}={encoded}.{signature}\n"
    if len(result.encode("utf-8")) > 64 * 1024:
        raise ValueError("The signed deployment profile exceeds 64 KiB.")
    return result


def write_profile(repository: str, profile: Path, output: Path) -> None:
    message = policy(repository)
    deployment = profile.read_text(encoding="utf-8-sig")
    node = shutil.which("node")
    cli = DESKTOP / "node_modules/@tauri-apps/cli/tauri.js"
    if not node or not cli.is_file():
        raise RuntimeError("Install desktop dependencies with npm ci before signing.")
    environment = os.environ.copy()
    if not environment.get("TAURI_SIGNING_PRIVATE_KEY"):
        key = SecretStore().get(KEY_NAME)
        if not key:
            raise RuntimeError("Restore the existing release signing key before signing.")
        environment["TAURI_SIGNING_PRIVATE_KEY"] = key
    environment.setdefault("TAURI_SIGNING_PRIVATE_KEY_PASSWORD", "")
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "repository.policy"
        path.write_bytes(message)
        subprocess.run(  # noqa: S603 -- pinned local CLI, fixed signer arguments
            [node, str(cli), "signer", "sign", str(path)],
            env=environment,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=True,
        )
        result = signed_profile(deployment, message, Path(f"{path}.sig").read_text().strip())
    with output.open("x", encoding="utf-8", newline="\n") as dest:
        dest.write(result)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repository", required=True)
    parser.add_argument("--profile", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    write_profile(args.repository, args.profile, args.output)
