# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Install a built disk image in a scratch folder and run its service.

Set COS_MACOS_TEST_IMAGE to the .dmg. The service gets its own data folder,
credentials and ports, and no window opens.
"""

from __future__ import annotations

import os
import plistlib
import shutil
import socket
import subprocess
import time
import uuid
from pathlib import Path

import httpx
import pytest

IMAGE = os.environ.get("COS_MACOS_TEST_IMAGE")
pytestmark = pytest.mark.skipif(not IMAGE, reason="set COS_MACOS_TEST_IMAGE to a built .dmg")


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


@pytest.fixture(scope="module")
def app(tmp_path_factory) -> Path:
    folder = tmp_path_factory.mktemp("image")
    mount, target = folder / "mount", folder / "installed"
    subprocess.run(
        ["/usr/bin/hdiutil", "attach", "-quiet", "-nobrowse", "-readonly",
         "-mountpoint", str(mount), str(IMAGE)], check=True,
    )
    try:
        assert (mount / "Applications").is_symlink()
        (source,) = mount.glob("*.app")
        shutil.copytree(source, target / source.name, symlinks=True)
    finally:
        subprocess.run(["/usr/bin/hdiutil", "detach", "-quiet", str(mount)], check=True)
    return target / source.name


def signature_holds(app: Path) -> bool:
    return subprocess.run(
        ["/usr/bin/codesign", "--verify", "--deep", "--strict", str(app)], check=False
    ).returncode == 0


def test_the_app_is_named_signed_and_licensed(app):
    info = plistlib.loads((app / "Contents/Info.plist").read_bytes())
    assert app.stem == info["CFBundleName"] == "Personal Enterprise Assistant"
    assert info["NSMicrophoneUsageDescription"]
    assert (app / "Contents/Resources/THIRD_PARTY_NOTICES.html").stat().st_size > 100_000
    assert signature_holds(app)


def test_the_service_sets_itself_up_on_first_launch(app, tmp_path):
    port, lemonade_port = free_port(), free_port()
    service = f"ChiefOfStaffTest-{uuid.uuid4().hex}"
    env = {
        # What Finder gives an app: no Homebrew, no shell profile.
        "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
        "HOME": os.environ["HOME"], "USER": os.environ.get("USER", ""),
        "TMPDIR": str(tmp_path),
        "COS_DATA_DIR": str(tmp_path / "data"), "COS_SECRET_SERVICE": service,
        "COS_API_PORT": str(port),
        "COS_LEMONADE__PREFERRED_PORT": str(lemonade_port), "COS_LEMONADE__ATTACH_PORTS": "[]",
    }
    cos = str(app / "Contents/Resources/backend/cos")
    process = subprocess.Popen([cos, "serve"], env=env, cwd="/")
    try:
        deadline = time.monotonic() + 120
        token, activities = "", 0
        while activities != 200:
            assert process.poll() is None, "the packaged service stopped"
            assert time.monotonic() < deadline, f"no working Lemonade (HTTP {activities})"
            time.sleep(1)
            try:
                if not token:
                    health = httpx.get(f"http://127.0.0.1:{port}/health", trust_env=False)
                    assert health.json()["status"] == "ok"
                    token = subprocess.run(
                        [cos, "internal", "api-token"], env=env, check=True,
                        capture_output=True, text=True,
                    ).stdout.strip()
                # Answers 200 only once the bundled Lemonade is staged and running.
                activities = httpx.get(
                    f"http://127.0.0.1:{port}/model-activities", trust_env=False, timeout=20,
                    headers={"Authorization": f"Bearer {token}"},
                ).status_code
            except httpx.TransportError:
                continue
        assert (tmp_path / "data/lemonade/lemond").is_file()
        subprocess.run([cos, "internal", "shutdown-backend"], env=env, check=True)
        assert process.wait(timeout=30) == 0
        with pytest.raises(httpx.TransportError):
            httpx.get(f"http://127.0.0.1:{lemonade_port}/live", trust_env=False)
        assert signature_holds(app), "running the app changed it"
    finally:
        if process.poll() is None:
            process.terminate()
            process.wait(timeout=30)
        subprocess.run(
            ["/usr/bin/security", "delete-generic-password", "-s", service],
            capture_output=True, check=False,
        )
