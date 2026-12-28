# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Collect redistribution notices for the desktop shell and its Lemonade archive."""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import tarfile
import zipfile
from collections.abc import Iterator
from pathlib import Path

SUPPLEMENTS = Path(__file__).resolve().parents[1] / "packaging/notices/native"
WINDOWS = "x86_64-pc-windows-msvc"
MACOS = "aarch64-apple-darwin"
# Component notices checked against exactly these Lemonade archives.
LEMONADE_SUPPLEMENTS = {
    "665c697182f775e0a4a22b40d012e145591b67adec910bc38db59859982fc5a7": (
        "lemonade-2026.43.3.txt",
    ),
    # The macOS build links the same components, and brotli.
    "53540e45a449773eabcd71d472e97639bf5f50e73d8efba3ce458edaf2738584": (
        "lemonade-2026.43.3.txt", "brotli-1.1.0.txt",
    ),
}
WEBVIEW2_LOADER = "89c6b872783b8f6c3cedbff618adb42082d455c615453ae10cfc753f1e8f25d8"
NOTICE_PREFIXES = ("license", "licence", "copying", "copyright", "notice", "unlicense")


def _tool(command: list[str], cwd: Path) -> str:
    return subprocess.check_output(command, cwd=cwd, text=True, encoding="utf-8")  # noqa: S603


def _crate_notices(tauri: Path, target: str) -> list[str]:
    metadata = json.loads(
        _tool(
            ["cargo", "metadata", "--locked", "--format-version", "1", "--filter-platform", target],
            tauri,
        )
    )
    # Production target and features, excluding host-only build scripts and proc macros.
    tree = _tool(
        [
            "cargo",
            "tree",
            "--locked",
            "--target",
            target,
            "--features",
            "tauri/custom-protocol",
            "--edges",
            "normal,no-proc-macro",
            "--prefix",
            "none",
            "--format",
            "{p}",
        ],
        tauri,
    ).splitlines()
    names = {line.removesuffix(" (*)") for line in tree[1:]}
    sections: list[str] = []
    for package in metadata["packages"]:
        name, version = package["name"], package["version"]
        label = f"{name} v{version}"
        if label not in names:
            continue
        names.remove(label)
        root = Path(package["manifest_path"]).parent
        files = sorted(
            path
            for path in root.rglob("*")
            if path.is_file() and path.name.lower().startswith(NOTICE_PREFIXES)
        )
        if name == "alloc-stdlib" and version == "0.3.0":
            files.append(SUPPLEMENTS / "alloc-stdlib-0.3.0.txt")
        if not files and package["repository"] == "https://github.com/madsmtm/objc2":
            # One project, whose crates leave out its license files.
            files.append(SUPPLEMENTS / "objc2-0.6.4.txt")
        if name in {"webview2-com", "webview2-com-sys"} and version == "0.39.1":
            files.append(SUPPLEMENTS / "webview2-com-0.39.1.txt")
        if name == "webview2-com-sys":
            loader = root / "x64/WebView2LoaderStatic.lib"
            if hashlib.sha256(loader.read_bytes()).hexdigest() != WEBVIEW2_LOADER:
                raise ValueError("Update the WebView2 SDK notices for the new static loader")
            files.append(SUPPLEMENTS / "webview2-loader-1.0.3800.47.txt")
        if not files:
            raise ValueError(f"No upstream license text for {label}")
        sections.append(f"{label} ({package['license'] or package['license_file']})")
        for file in files:
            sections.append(file.read_text(encoding="utf-8-sig").strip())
    if names:
        raise ValueError(f"Unresolved Cargo packages for {target}: {sorted(names)}")
    return sections


def _archive_files(archive: Path) -> Iterator[tuple[str, bytes]]:
    if tarfile.is_tarfile(archive):
        with tarfile.open(archive) as bundle:
            for member in sorted(bundle.getmembers(), key=lambda m: m.name):
                if member.isfile() and (stream := bundle.extractfile(member)):
                    yield member.name, stream.read()
        return
    with zipfile.ZipFile(archive) as zipped:
        for name in sorted(zipped.namelist()):
            if not name.endswith("/"):
                yield name, zipped.read(name)


def write_native_notices(
    tauri: Path, archive: Path, output: Path, *, target: str = WINDOWS
) -> None:
    shell = "macOS desktop shell" if target == MACOS else "Windows desktop shell"
    sections = [shell, *_crate_notices(tauri, target), f"Lemonade: {archive.name}"]
    has_license = False
    has_third_party_notices = False
    for name, content in _archive_files(archive):
        basename = Path(name).name.lower().replace("_", "-")
        third_party = basename.startswith(("third-party", "thirdparty"))
        if not (basename.startswith(NOTICE_PREFIXES) or third_party):
            continue
        body = content.decode("utf-8-sig").strip()
        if body:
            sections.extend((name, body))
            has_license |= basename.startswith(("license", "licence", "copying"))
            has_third_party_notices |= third_party
    if not has_license:
        raise ValueError(f"{archive.name} has no Lemonade license text")
    supplements = LEMONADE_SUPPLEMENTS.get(hashlib.sha256(archive.read_bytes()).hexdigest())
    if supplements:
        sections.extend((SUPPLEMENTS / name).read_text(encoding="utf-8") for name in supplements)
    elif not has_third_party_notices:
        raise ValueError(f"Supply THIRD-PARTY-NOTICES in {archive.name} for its components")

    if target == WINDOWS:
        sections.extend(
            (
                (SUPPLEMENTS / "wix-ui-3.14.1.txt").read_text(encoding="utf-8"),
                "Microsoft Visual C++ runtime (linked into native binaries). "
                "Copyright Microsoft Corporation. All rights reserved.",
            )
        )
    # Both the shell and the MSI preflight DLL use the Rust standard library.
    sysroot = Path(_tool(["rustc", "--print", "sysroot"], tauri).strip())
    std = sysroot / "share/doc/rust/COPYRIGHT-library.html"
    if not std.is_file():
        raise ValueError(
            "Install rust-docs for the release toolchain to include its library notices"
        )
    shutil.copyfile(std, output.parent / "rust-standard-library.html")
    sections.append("Rust standard library: see rust-standard-library.html.")
    output.write_text("\n\n".join(sections) + "\n", encoding="utf-8", newline="\n")
