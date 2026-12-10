# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""What the release zip has to contain, checked against what the docs promise.

`install.md` travels *inside* the package, so a path it names is a path the
recipient will try. It named `python scripts/import_gateway_key.py` while the
zip shipped five entries -- the installer, the doc, the app, the wheel and the
sidecar -- and no script at all. The reader hits that at the one step the
install cannot proceed without, because without the gateway key every
cloud-routed tag answers `404 model_not_found`.

Read as text rather than by building a package: `package.ps1` needs a wheel, a
Tauri build and a Lemonade build, none of which exist in a test run. The bug
was a missing `Copy-Item`, so the shape of the script is enough.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "scripts" / "package.ps1"
INSTALL_DOC = ROOT / "docs" / "install.md"


@pytest.fixture(scope="module")
def package() -> str:
    return PACKAGE.read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def doc() -> str:
    return INSTALL_DOC.read_text(encoding="utf-8")


class TestEveryScriptTheDocNamesIsShipped:
    def test_the_gateway_import_script_is_copied_in(self, package: str):
        assert "import_gateway_key.py" in package

    def test_the_script_exists_to_be_copied(self):
        assert (ROOT / "scripts" / "import_gateway_key.py").is_file()

    def test_the_doc_names_it_where_it_will_actually_be(self, doc: str):
        """Copied to the package root, so the doc must not say `scripts/`.

        The doc no longer has to name it at all: setup now steers readers to a
        new per-app key pasted in onboarding, not one lifted from another tool.
        """
        named = re.findall(r"`python ([^`]*import_gateway_key\.py)`", doc)
        for path in named:
            assert "/" not in path, f"doc points at {path!r}, which is not where it ships"


class TestTheDocDoesNotPromiseAnythingElseMissing:
    def test_no_other_scripts_path_survives_in_the_doc(self, doc: str):
        """A general form of the same bug: any `scripts/...` the reader is
        told to run is a dead reference, because the package has no such
        directory."""
        stale = re.findall(r"`[^`]*\bscripts/[A-Za-z0-9_\-]+\.py[^`]*`", doc)
        assert not stale, f"install.md points into scripts/: {stale}"
