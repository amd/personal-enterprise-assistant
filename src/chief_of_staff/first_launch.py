# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Setup the packaged Mac app does for itself when its service starts.

On Windows the installer stages Lemonade, backs up the database, configures the
model server and registers the logon task. A Mac app is only dragged into
Applications, so the service does the same work. Every step is safe to repeat,
and an updated app repeats the ones its new version needs.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from . import launch_agent
from .config import Settings
from .diagnostics import failure
from .errors import CosError
from .events import emit
from .models.lemonade import Bundle
from .platforms import MACOS

_STAGED = "_staged.sha256"
_AGENT_MARKER = "login-agent-registered"


def packaged() -> bool:
    return MACOS and bool(getattr(sys, "frozen", False))


def _archive() -> Path | None:
    found = sorted((Path(sys.executable).parent / "lemonade").glob("*.tar.gz"))
    return found[0] if found else None


def stage_lemonade(bundle: Bundle, settings: Settings) -> None:
    """Unpack the Lemonade shipped in the app, once per shipped version.

    `lemond` keeps its configuration, backends and model cache in the folder it
    runs from, so it cannot run inside the signed app. An update replaces only
    the files the archive contains and leaves the rest alone. A folder chosen in
    the settings holds someone else's copy.
    """
    archive = _archive()
    if archive is None or settings.lemonade.bundle_dir is not None:
        return
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    marker = bundle.root / _STAGED
    if bundle.is_staged() and marker.is_file() and marker.read_text().strip() == digest:
        return
    bundle.root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=bundle.root, prefix="_staging-") as temporary:
        fresh = Bundle(Path(temporary))
        fresh.stage_from(archive)
        # Replaced, never overwritten in place: macOS kills a program whose
        # signed file changes underneath the signature it already checked.
        for item in fresh.root.iterdir():
            target = bundle.root / item.name
            if target.is_dir():
                shutil.rmtree(target)
            item.replace(target)
    marker.write_text(digest)
    emit("lemonade.staged", archive=archive.name)


def configure_lemonade(bundle: Bundle, port: int | None, api_key: str, settings: Settings) -> None:
    """Keep more than one local model loaded, as `cos lemonade capacity-setup` does."""
    wanted = settings.lemonade.max_loaded_models
    try:
        done = subprocess.run(  # noqa: S603 -- fixed argv from config, no shell
            [str(bundle.cli), "--port", str(port), "config", "set", f"max_loaded_models={wanted}"],
            capture_output=True, text=True, timeout=60, check=False,
            # In the environment, never argv: `ps` shows every process's arguments.
            env={**os.environ, "LEMONADE_API_KEY": api_key},
        )
    except (OSError, subprocess.SubprocessError) as exc:
        failure("lemonade.configure_failed", exc)
        return
    emit("lemonade.configured", ok=done.returncode == 0, max_loaded_models=wanted)


def back_up_database(settings: Settings) -> None:
    """Snapshot existing data before a new version migrates it.

    A failure propagates and stops the service, as it stops the installer.
    """
    if not packaged() or not settings.db_path.is_file():
        return
    from .installation import backup_database
    from .storage.db import get_connection
    from .storage.migrate import pending

    if pending(get_connection(settings.db_path)):
        saved = backup_database(settings.db_path)
        emit("database.backed_up", file=saved.name if saved else None)


def register_login_agent(settings: Settings) -> None:
    """Start the service at the next login, for the morning briefing.

    Only from an Applications folder: an app opened from its disk image or from
    Downloads has a path that will not exist at the next login. Only once, so
    `cos service remove` stays removed, unless the app has since moved.
    """
    # launchd would not pass on a data folder chosen through the environment.
    if not packaged() or os.environ.get("COS_DATA_DIR"):
        return
    command = Path(sys.executable)
    applications = (Path("/Applications"), Path.home() / "Applications")
    if not any(command.is_relative_to(folder) for folder in applications):
        return
    marker = settings.data_dir / _AGENT_MARKER
    registered = launch_agent.registered_command()
    if registered == command or (registered is None and marker.is_file()):
        return
    try:
        launch_agent.register_for_next_login(command)
        marker.touch()
        emit("login_agent.registered")
    except (OSError, CosError) as exc:
        failure("login_agent.failed", exc)
