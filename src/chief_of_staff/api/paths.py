# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Where the bundled resources live.

Extracted so the CLI and the API agree on it. They used to each compute it,
which is the kind of duplication that survives every test and then breaks on
the packaged build, where ``__file__`` sits somewhere else entirely.
"""

from __future__ import annotations

from pathlib import Path

from ..config import get_settings


def repo_root() -> Path | None:
    """The checkout this is running from, or None for an installed package.

    Detected by the marker file rather than by path depth. ``parents[3]``
    happens to be the repo root from here *and* happens to be the virtualenv's
    ``Lib`` directory from an installed copy -- the same arithmetic landing
    somewhere plausible but wrong, which is precisely the failure this module
    was extracted to prevent and does not itself detect.
    """
    candidate = Path(__file__).resolve().parents[3]
    return candidate if (candidate / "pyproject.toml").is_file() else None


def bundle_root() -> Path:
    """Where the Lemonade sidecar is staged.

    Three cases, in order. An explicit ``bundle_dir`` always wins. A checkout
    keeps using gitignored ``resources/lemonade/``, so a developer's existing
    staged bundle is not abandoned.

    Otherwise the data directory -- *not* a path inside the virtualenv, which
    is where the old depth arithmetic resolved to. A staged bundle is on the
    order of a gigabyte once backends are fetched, and recreating the runtime
    (an upgrade, a reinstall, `install.ps1` run twice) would silently discard
    it and re-download. The data directory is the thing that is meant to
    outlive the runtime; `cos.db` already lives there for the same reason.
    """
    settings = get_settings()
    if settings.lemonade.bundle_dir is not None:
        return settings.lemonade.bundle_dir
    repo = repo_root()
    if repo is not None:
        return repo / "resources" / "lemonade"
    return settings.data_dir / "lemonade"
