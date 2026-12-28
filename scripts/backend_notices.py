# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Write notices for the interpreter and wheel files selected by PyInstaller."""

from __future__ import annotations

import os
import re
import sys
import sysconfig
from collections.abc import Sequence
from importlib import metadata
from pathlib import Path

SUPPLEMENTS = Path(__file__).resolve().parents[1] / "packaging/notices/backend"
LICENSE_NAME = re.compile(r"(licen[cs]e|copying|copyright|notice)s?($|[._-])", re.I)


def is_notice(path: Path) -> bool:
    return any(
        parent.name == "licenses" and parent.parent.name.endswith(".dist-info")
        for parent in path.parents
    ) or bool(LICENSE_NAME.match(path.name) and path.suffix.lower() not in {".py", ".pyc"})


# Library notice, and the file or built-in module that carries the library.
WINDOWS_RUNTIME = (
    ("expat", "pyexpat.pyd"),
    ("libffi", "libffi-8.dll"),
    ("liblzma", "_lzma.pyd"),
    ("libuuid", "_uuid.pyd"),
    ("mpdecimal", "_decimal.pyd"),
    ("openssl-3", "libssl-3-x64.dll"),
    ("sqlite", "sqlite3.dll"),
    ("zlib", "zlib"),
)
# From `license_paths` in PYTHON.json of Astral's 20261215 macOS CPython 3.12.16.
MACOS_RUNTIME = (
    ("bzip2", "_bz2"),
    ("expat", "pyexpat"),
    ("libedit", "readline"),
    ("libffi", "_ctypes"),
    ("liblzma", "_lzma"),
    ("libuuid", "_uuid"),
    ("mpdecimal", "_decimal"),
    ("ncurses", "_curses"),
    ("openssl-3", "_ssl"),
    ("sqlite", "_sqlite3"),
    ("zlib", "zlib"),
    ("zlib-ng", "zlib"),
)


def python_license() -> str:
    for path in (
        Path(sys.base_prefix) / "LICENSE.txt",
        Path(sysconfig.get_path("stdlib", vars={"installed_base": sys.base_prefix}))
        / "LICENSE.txt",
    ):
        if path.is_file():
            return path.read_text(encoding="utf-8")
    raise ValueError(
        f"No LICENSE.txt in {sys.base_prefix}. "
        "Build with a Python installed by `uv python install`."
    )


def runtime_notices(runtime_files: set[str]) -> list[str]:
    """Notices for the native libraries built into the interpreter that ships."""
    macos = sys.platform == "darwin"
    # Astral's archives share these texts. macOS adds its own beside them.
    folders = ("cpython-macos", "cpython-windows") if macos else ("cpython-windows",)
    present = runtime_files | set(sys.builtin_module_names)
    if macos:
        present |= {name.split(".")[0] for name in runtime_files}
    sections = []
    for component, binary in MACOS_RUNTIME if macos else WINDOWS_RUNTIME:
        if binary in present:
            notice = next(
                path for folder in folders
                if (path := SUPPLEMENTS / folder / f"LICENSE.{component}.txt").is_file()
            )
            platform = "macOS" if macos else "Windows"
            sections.append(
                f"CPython {platform} runtime: {component} ({binary})\n{notice.read_text('utf-8')}"
            )
    return sections


def write_backend_notices(entries: Sequence[tuple[str, str, str]], output: Path) -> None:
    sources = {os.path.normcase(os.path.normpath(src)) for _, src, _ in entries}
    site_packages = os.path.normcase(sysconfig.get_path("purelib")) + os.sep
    unowned = {src for src in sources if src.startswith(site_packages)}
    sections = [
        "Frozen Python backend third-party notices",
        ("cos contains" if sys.platform == "darwin" else "cos.exe and cosw.exe contain")
        + " the stock PyInstaller bootloaders. The upstream "
        "COPYING.txt reproduced below specifies GPL-2.0-or-later with its Bootloader "
        "Exception for the linked bootloader and Apache-2.0 for the runtime hooks.",
        f"CPython {sys.version.split()[0]}\n" + python_license(),
    ]
    # Copied from python/licenses in Astral's 20260805 Windows CPython 3.12.13
    # full archive. The install-only archive omits these native library notices.
    runtime_files = {
        Path(src).name.lower() for _, src, kind in entries if kind in {"BINARY", "EXTENSION"}
    }
    sections.extend(runtime_notices(runtime_files))

    for dist in sorted(metadata.distributions(), key=lambda d: d.metadata["Name"].lower()):
        name = dist.metadata["Name"]
        files = dist.files or []
        matched = sources.intersection(
            os.path.normcase(os.path.normpath(f.locate())) for f in files
        )
        unowned.difference_update(matched)
        if name.lower() == "chief-of-staff" or (not matched and name.lower() != "pyinstaller"):
            continue
        notices = [f for f in files if is_notice(Path(f))]
        # These wheels omit the upstream license files. Copies are from the matching
        # v<version> tags of github.com/langchain-ai/langsmith-sdk and github.com/asg017/sqlite-vec.
        supplements = (SUPPLEMENTS / f"{name.lower()}-{dist.version}").glob("LICENSE*")
        contents = {str(f): Path(f.locate()) for f in notices}
        contents.update({p.name: p for p in supplements})
        if not contents:
            raise ValueError(f"Missing license text for frozen distribution {name} {dist.version}")
        sections.append(f"Python distribution: {name} {dist.version}")
        seen: set[str] = set()
        for label, path in sorted(contents.items()):
            body = path.read_text(encoding="utf-8-sig")
            if body not in seen:
                sections.append(f"{label}\n{body}")
                seen.add(body)
    if unowned:
        raise ValueError(f"Frozen site-packages files missing wheel ownership: {sorted(unowned)}")
    output.write_text("\n\n".join(sections) + "\n", encoding="utf-8")
