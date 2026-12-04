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


def write_backend_notices(entries: Sequence[tuple[str, str, str]], output: Path) -> None:
    sources = {os.path.normcase(os.path.normpath(src)) for _, src, _ in entries}
    site_packages = os.path.normcase(sysconfig.get_path("purelib")) + os.sep
    unowned = {src for src in sources if src.startswith(site_packages)}
    sections = [
        "Frozen Python backend third-party notices",
        "cos.exe and cosw.exe contain the stock PyInstaller bootloaders. The upstream "
        "COPYING.txt reproduced below specifies GPL-2.0-or-later with its Bootloader "
        "Exception for the linked bootloader and Apache-2.0 for the runtime hooks.",
        f"CPython {sys.version.split()[0]}\n"
        + (Path(sys.base_prefix) / "LICENSE.txt").read_text(encoding="utf-8"),
    ]
    # Copied from python/licenses in Astral's 20260805 Windows CPython 3.12.13
    # full archive. The install-only archive omits these native library notices.
    runtime_files = {
        Path(src).name.lower() for _, src, kind in entries if kind in {"BINARY", "EXTENSION"}
    }
    for component, binary in (
        ("expat", "pyexpat.pyd"),
        ("libffi", "libffi-8.dll"),
        ("liblzma", "_lzma.pyd"),
        ("libuuid", "_uuid.pyd"),
        ("mpdecimal", "_decimal.pyd"),
        ("openssl-3", "libssl-3-x64.dll"),
        ("sqlite", "sqlite3.dll"),
        ("zlib", "zlib"),
    ):
        if binary in runtime_files or binary in sys.builtin_module_names:
            notice = SUPPLEMENTS / "cpython-windows" / f"LICENSE.{component}.txt"
            sections.append(
                f"CPython Windows runtime: {component} ({binary})\n{notice.read_text('utf-8')}"
            )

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
