# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""What to crawl, and more importantly what not to.

Measured on a real OneDrive tree before any of this existed: 20,787 files, of
which ~16,500 were machine-generated ML artifacts (``.onnx``, ``.npy``,
``.xmodel``, ``.turnkeybuild``) and 2,746 were ``.txt`` compile logs. Fewer than
900 were documents a person would recognise. **Exclusion is the feature here**;
an allowlist of extensions alone still let 3,291 files through, most of them
noise.

The rules are ported from DigUp (Sources/DigUpKit/Rules.swift), a local
file-search app that already paid for this knowledge. Three layers, because no
single one is sufficient:

1. **Folder names** -- the usual vendored-code suspects.
2. **Project markers** -- a folder holding ``.git`` or ``pyproject.toml`` is a
   code checkout, and *everything under it* is build input or build output. This
   is what actually removes the 16,500, because they live under project roots
   rather than in folders with recognisable names.
3. **Dataset shape** -- a folder holding hundreds of files whose names are
   hashes or zero-padded counters is a dataset, whatever the extension says.

The ``.txt`` problem is deliberately *not* solved here. A compile log and a
meeting transcript share an extension, a folder and a size; nothing at crawl
time separates them. They are separated later, per chunk, by
``files_extract.has_words`` -- a log is still worth keyword search, it just must
not reach the embedding space.
"""

from __future__ import annotations

import re
import sys
from collections.abc import Iterator
from pathlib import Path

# What a person would call a document. Deliberately narrow: every extension
# added here is a new way for the index to fill with build output.
DOCUMENT_EXTENSIONS = frozenset(
    {".pptx", ".pptm", ".docx", ".pdf", ".xlsx", ".md", ".markdown", ".txt"}
)

# Vendored code and tool caches. DigUp's `skippedFolderNames` (Rules.swift:13)
# plus the Python/JS caches this codebase's own tree carries.
SKIPPED_FOLDERS = frozenset(
    {
        "node_modules",
        "bower_components",
        "venv",
        ".venv",
        "site-packages",
        "__pycache__",
        "DerivedData",
        "Pods",
        "Carthage",
        ".git",
        ".svn",
        ".hg",
        ".tox",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        ".ipynb_checkpoints",
        "dist",
        "build",
        "target",
    }
)

# A folder containing any of these is a code project, and so is everything
# beneath it. DigUp's `projectMarkers` (Rules.swift:18).
PROJECT_MARKERS = frozenset(
    {
        ".git",
        "package.json",
        "Package.swift",
        "pyproject.toml",
        "setup.py",
        "requirements.txt",
        "Cargo.toml",
        "go.mod",
        "pom.xml",
        "build.gradle",
        "build.gradle.kts",
        "Gemfile",
        "composer.json",
        "CMakeLists.txt",
    }
)

# Extensions that say "this folder is a dataset or a build tree" when they
# arrive in bulk. Not skipped individually -- they are never in
# DOCUMENT_EXTENSIONS anyway -- but counted to condemn the folder around them.
ARTIFACT_EXTENSIONS = frozenset(
    {
        ".onnx",
        ".npy",
        ".npz",
        ".bin",
        ".xmodel",
        ".turnkeybuild",
        ".turnkeycache",
        ".weight",
        ".bias",
        ".pb",
        ".safetensors",
        ".ckpt",
        ".pt",
        ".pth",
        ".h5",
        ".tflite",
    }
)

# DigUp uses 300; this tree's artifact folders hold thousands, and a real
# document folder rarely passes 150. Lower because a false positive here costs
# one folder, while a false negative costs the whole index.
DATASET_MIN_FILES = 150
DATASET_MACHINE_RATIO = 0.7

# Hashes and UUIDs: "a3f91c8e", "9f2b-44ac-81de".
_HASH_NAME = re.compile(r"^[0-9a-f]{8,}([-_][0-9a-f]{4,})*$")
# Zero-padded counters: "clip_000123", "frame-0042", "out3".
_COUNTER_NAME = re.compile(r"^[a-z]{0,16}[-_. ]?\d{3,}([-_.]\d+)*$")
# A tool naming one case out of many: "conv_98_2697fa83", "layer_3", "op-12-a4f1".
# Broader than the two above, which both demand that digits end the name --
# generated names routinely carry a hash *after* the counter.
_GENERATED_NAME = re.compile(r"^[a-z][a-z0-9]{0,20}[-_]\d{1,6}([-_][0-9a-f]{4,})?$")
# Cameras name files this way and those folders are full of real photographs,
# so the counter rule must not condemn them.
_CAMERA_PREFIXES = (
    "img",
    "dsc",
    "pxl",
    "mvimg",
    "vid",
    "gopr",
    "dji",
    "photo",
    "whatsapp",
    "screenshot",
)

# Windows marks a OneDrive "Files On-Demand" placeholder with these. Opening
# one blocks on a network download -- or fails outright, which is how this was
# found. DigUp checks the same three (Files+Portable.swift:84).
FILE_ATTRIBUTE_OFFLINE = 0x1000
FILE_ATTRIBUTE_RECALL_ON_OPEN = 0x40000
FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS = 0x400000
_DATALESS = (
    FILE_ATTRIBUTE_OFFLINE | FILE_ATTRIBUTE_RECALL_ON_OPEN | FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS
)
_SF_DATALESS = 0x40000000  # macOS <sys/stat.h>

# Big enough for any real deck (the largest in the measured tree was 38 MB),
# small enough that a stray disk image does not stall a crawl.
MAX_BYTES = 40 * 1024 * 1024


def looks_machine_named(stem: str) -> bool:
    """A filename a program chose, not a person."""
    lowered = stem.lower()
    if lowered.startswith(_CAMERA_PREFIXES):
        return False
    return bool(
        _HASH_NAME.match(lowered)
        or _COUNTER_NAME.match(lowered)
        or _GENERATED_NAME.match(lowered)
    )


def is_cache_folder(name: str) -> bool:
    """A folder whose name says its contents are reproducible output."""
    lowered = name.lower()
    return lowered == "cache" or lowered.endswith("_cache") or lowered.endswith(".cache")


def is_dataless(path: Path) -> bool:
    """A cloud placeholder whose bytes are not on this machine.

    Checked *before* opening, because opening is what triggers the download.
    """
    try:
        if sys.platform == "win32":
            import ctypes

            attributes = ctypes.windll.kernel32.GetFileAttributesW(str(path))
            # -1 is INVALID_FILE_ATTRIBUTES
            return attributes != -1 and bool(attributes & _DATALESS)
        else:
            # OneDrive and iCloud on macOS. The field is absent on other platforms.
            return bool(getattr(path.stat(), "st_flags", 0) & _SF_DATALESS)
    except (OSError, AttributeError):
        return False


def has_project_marker(folder: Path) -> bool:
    for marker in PROJECT_MARKERS:
        if (folder / marker).exists():
            return True
    try:
        return any(child.suffix in (".xcodeproj", ".xcworkspace") for child in folder.iterdir())
    except OSError:
        return False


def looks_like_dataset(entries: list[Path]) -> bool:
    """Hundreds of files, mostly machine-named, mostly one artifact type."""
    files = [e for e in entries if e.is_file()]
    if len(files) < DATASET_MIN_FILES:
        return False
    artifacts = sum(1 for f in files if f.suffix.lower() in ARTIFACT_EXTENSIONS)
    if artifacts >= DATASET_MIN_FILES:
        return True
    machine = sum(1 for f in files if looks_machine_named(f.stem))
    return machine / len(files) >= DATASET_MACHINE_RATIO


class Skipped:
    """Why a crawl passed something over. Counted, so `cos docs status` can say
    where the files went -- a crawler that silently drops 90% of a tree is
    indistinguishable from one that is broken."""

    def __init__(self) -> None:
        self.counts: dict[str, int] = {}

    def note(self, reason: str, n: int = 1) -> None:
        self.counts[reason] = self.counts.get(reason, 0) + n

    @property
    def total(self) -> int:
        return sum(self.counts.values())


def walk(
    root: Path,
    skipped: Skipped,
    *,
    follow_links: bool = False,
    cloud: list[Path] | None = None,
) -> Iterator[Path]:
    """Document files under ``root``, with the three exclusion layers applied.

    Cloud placeholders are never yielded: they go to ``cloud`` when given, for
    the caller to hydrate deliberately, and are counted as skipped otherwise.

    Iterative rather than ``os.walk`` so a folder can be condemned *before* its
    children are queued -- the point of the project-marker rule is that it
    applies to descendants, and a walker that has already yielded them has lost.
    """
    stack = [root]
    while stack:
        folder = stack.pop()
        try:
            entries = list(folder.iterdir())
        except OSError:
            skipped.note("unreadable folder")
            continue

        # The root itself is exempt: the user picked it, so it means something
        # to them even if it looks like a checkout.
        if folder != root:
            if has_project_marker(folder):
                skipped.note("code project")
                continue
            if looks_like_dataset(entries):
                skipped.note("dataset folder")
                continue

        for entry in entries:
            try:
                if entry.is_dir():
                    if entry.is_symlink() and not follow_links:
                        continue
                    if entry.name in SKIPPED_FOLDERS or entry.name.startswith("."):
                        skipped.note("skipped folder")
                        continue
                    if is_cache_folder(entry.name):
                        skipped.note("cache folder")
                        continue
                    if entry.name.endswith(".noindex"):
                        skipped.note("skipped folder")
                        continue
                    stack.append(entry)
                    continue

                if entry.suffix.lower() not in DOCUMENT_EXTENSIONS:
                    continue
                # Office writes "~$name.docx" while a file is open.
                if entry.name.startswith("~$"):
                    continue
                if is_dataless(entry):
                    if cloud is not None:
                        cloud.append(entry)
                    else:
                        skipped.note("in the cloud, not downloaded")
                    continue
                yield entry
            except OSError:
                skipped.note("unreadable file")
                continue
