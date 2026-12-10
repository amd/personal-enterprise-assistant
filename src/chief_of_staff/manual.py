# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Read the Help manual from one revision of the project's GitHub repository."""

from __future__ import annotations

import base64
import json
import os
import re
import subprocess
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path
from threading import Lock

import httpx
from pydantic import BaseModel, ValidationError

from .api.paths import repo_root
from .net.tls import ssl_context

HOST = "github.com"
REPO_API = "https://api.github.com/repos/amd/chief-of-staff"
INDEX = "docs/app_manual.md"
MAX_FILE = 4 * 1024 * 1024
MAX_TOTAL = 16 * 1024 * 1024
MAX_CACHE = 32 * 1024 * 1024
_SECTION = re.compile(r"^(?:\s*[-*+]\s+|\s*\d+[.)]\s+)\[([^\]\n]+)\]\(([^)\s]+)\)", re.M)
_SECTION_PATH = re.compile(r"manual/[A-Za-z0-9_-][A-Za-z0-9_.-]*\.md")
_IMAGE = re.compile(r"!\[[^\]\n]*\]\(([^)\s]+)\)")
_IMAGE_PATH = re.compile(r"\.\./images/([A-Za-z0-9_-][A-Za-z0-9_.-]*\.(?:png|jpg|jpeg|gif|webp))")
_SHA = re.compile(r"[0-9a-f]{40}")
_LOCK = Lock()


class ManualUnavailable(ValueError):
    """No complete, readable manual is available."""


class ManualSection(BaseModel):
    path: str
    title: str
    markdown: str


class Manual(BaseModel):
    sections: list[ManualSection]
    images: dict[str, str]
    cached: bool = False


class _Snapshot(BaseModel):
    revision: str
    manual: Manual


def _image_url(data: bytes) -> str:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        mime = "png"
    elif data.startswith(b"\xff\xd8\xff"):
        mime = "jpeg"
    elif data.startswith((b"GIF87a", b"GIF89a")):
        mime = "gif"
    elif data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        mime = "webp"
    else:
        raise ManualUnavailable("Unsupported manual image.")
    return f"data:image/{mime};base64,{base64.b64encode(data).decode('ascii')}"


def _assemble(read: Callable[[str], bytes]) -> Manual:
    total = 0

    def file(path: str) -> bytes:
        nonlocal total
        data = read(path)
        total += len(data)
        if len(data) > MAX_FILE or total > MAX_TOTAL:
            raise ManualUnavailable("Manual exceeds its size limit.")
        return data

    links = _SECTION.findall(file(INDEX).decode("utf-8-sig"))
    if not 1 <= len(links) <= 64:
        raise ManualUnavailable("Invalid manual index.")
    sections = []
    paths: set[str] = set()
    images: dict[str, str] = {}
    for title, link in links:
        if not _SECTION_PATH.fullmatch(link) or link in paths:
            raise ManualUnavailable("Invalid manual section path.")
        paths.add(link)
        path = f"docs/{link}"
        markdown = file(path).decode("utf-8-sig")
        for target in _IMAGE.findall(markdown):
            match = _IMAGE_PATH.fullmatch(target)
            if not match:
                raise ManualUnavailable("Invalid manual image path.")
            image_path = f"docs/images/{match[1]}"
            if image_path not in images:
                if len(images) >= 128:
                    raise ManualUnavailable("Too many manual images.")
                images[image_path] = _image_url(file(image_path))
        sections.append(ManualSection(path=path, title=title, markdown=markdown))
    return Manual(sections=sections, images=images)


def _git_token() -> str:
    # Match scripts/release.ps1's host-scoped credential. The desktop app
    # must never spawn an interactive sign-in window.
    try:
        result = subprocess.run(
            ["git", "-c", "credential.interactive=false", "credential", "fill"],  # noqa: S607
            input=f"protocol=https\nhost={HOST}\n\n",
            text=True,
            capture_output=True,
            timeout=3,
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never"},
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    if result.returncode:
        return ""
    return next((s[9:] for s in result.stdout.splitlines() if s.startswith("password=")), "")


def _get(client: httpx.Client, path: str, *, ref: str | None = None) -> bytes:
    params = {"ref": ref} if ref else {}
    headers = {"Accept": "application/vnd.github.raw" if ref else "application/vnd.github+json"}
    with client.stream("GET", f"{REPO_API}/{path}", params=params, headers=headers) as response:
        response.raise_for_status()
        data = bytearray()
        for chunk in response.iter_bytes(64 * 1024):
            data.extend(chunk)
            if len(data) > MAX_FILE:
                raise ManualUnavailable("Manual file exceeds its size limit.")
    return bytes(data)


def _remote(previous: _Snapshot | None) -> _Snapshot:
    with httpx.Client(timeout=5, verify=ssl_context(), follow_redirects=False) as client:
        try:
            ref = _get(client, "git/ref/heads/main")
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code not in (401, 403, 404) or not (token := _git_token()):
                raise
            client.headers["Authorization"] = f"Bearer {token}"
            ref = _get(client, "git/ref/heads/main")
        info = json.loads(ref)
        obj = info.get("object") if isinstance(info, dict) else None
        revision = obj.get("sha") if isinstance(obj, dict) else None
        if not isinstance(revision, str) or not _SHA.fullmatch(revision):
            raise ManualUnavailable("Invalid manual revision.")
        if previous and previous.revision == revision:
            return previous
        manual = _assemble(lambda path: _get(client, f"contents/{path}", ref=revision))
        return _Snapshot(revision=revision, manual=manual)


def _bounded_read(path: Path, maximum: int) -> bytes:
    with path.open("rb") as stream:
        data = stream.read(maximum + 1)
    if len(data) > maximum:
        raise ManualUnavailable("Manual file exceeds its size limit.")
    return data


def _bundled() -> Manual:
    root = getattr(sys, "_MEIPASS", None) or repo_root()
    if not root:
        raise ManualUnavailable("No bundled manual.")
    return _assemble(lambda path: _bounded_read(Path(root) / path, MAX_FILE))


def load_manual(data_dir: Path) -> Manual:
    if not getattr(sys, "frozen", False) and os.environ.get("COS_DEV_MANUAL") == "1":
        return _bundled()
    path = data_dir / "manual-cache-amd.json"
    with _LOCK:
        try:
            previous = _Snapshot.model_validate_json(_bounded_read(path, MAX_CACHE))
        except (OSError, ValidationError, ManualUnavailable):
            previous = None
        try:
            current = _remote(previous)
        except (httpx.HTTPError, ValueError, OSError):
            manual = previous.manual if previous else _bundled()
            return manual.model_copy(update={"cached": True})
        if current is not previous:
            # Publish a complete snapshot atomically, even if another app
            # process is reading the previous revision or we exit mid-write.
            try:
                tmp = tempfile.NamedTemporaryFile(dir=data_dir, delete=False)
                tmp_path = Path(tmp.name)
                try:
                    with tmp:
                        tmp.write(current.model_dump_json().encode("utf-8"))
                    tmp_path.replace(path)
                finally:
                    tmp_path.unlink(missing_ok=True)
            except OSError:
                pass  # A read-only cache still allows the online manual.
        return current.manual
