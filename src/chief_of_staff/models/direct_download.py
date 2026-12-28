# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Fetch what Lemonade could not, for the Lemonade this app started on macOS.

Lemonade's macOS build does not use the certificates macOS trusts, so its own
downloads fail on a network whose proxy signs HTTPS traffic. This process does
use them (``net.tls``), and fetches the same files:

* after Lemonade fails, a model's files into the Hugging Face cache Lemonade
  reports, checked against the SHA-256 Hugging Face publishes;
* before a load that needs one, a backend's archive into
  ``bin/<recipe>/<backend>``, checked against the SHA-256 GitHub publishes when
  that can be read.

Lemonade looks for both only when it starts, so it is restarted afterwards.
"""

from __future__ import annotations

import hashlib
import re
import tarfile
import tempfile
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx

from ..errors import CosError
from ..events import emit
from ..net.tls import ssl_context
from .lemonade import LemonadeSupervisor, Mode

HUGGING_FACE = "https://huggingface.co"
ATTEMPTS = 20
# Files Lemonade uses only on hardware a Mac does not have.
_OTHER_HARDWARE = {"npu_cache"}
_SHARD = re.compile(r"^(.+)[-._]\d{5}-of-\d{5}\.gguf$", re.IGNORECASE)

# file, bytes so far, total bytes
Progress = Callable[[str, int, int], None]


class DownloadError(Exception):
    pass


def resolve_files(checkpoint: str, repo_files: list[str]) -> list[str]:
    """Which files a ``repo[:variant]`` checkpoint names, in Lemonade's own order.

    ``*`` takes every GGUF, an explicit filename is used as is, and no variant
    takes the first GGUF that is not a projector. Otherwise it is a root file
    ending in ``<variant>.gguf``, a root shard series whose stem ends in the
    variant, or a folder named for it. Ambiguity is an error, never a guess.
    """
    variant = checkpoint.partition(":")[2]
    ggufs = sorted(f for f in repo_files if f.lower().endswith(".gguf"))
    lower = variant.lower()
    if variant == "*":
        return ggufs
    if lower.endswith((".gguf", ".bin")):
        if variant not in repo_files:
            raise DownloadError(f"{checkpoint}: {variant} is not in the repository")
        return [variant]
    plain = [f for f in ggufs if "mmproj" not in f.lower()]
    if not variant:
        if not plain:
            raise DownloadError(f"{checkpoint}: no .gguf files in the repository")
        return [plain[0]]
    root = [f for f in plain if "/" not in f]
    named = [f for f in root if f.lower().endswith(f"{lower}.gguf")]
    if len(named) > 1:
        raise DownloadError(f"{checkpoint}: several files match {variant}: {named}")
    if named:
        return named
    series: dict[str, list[str]] = {}
    for name in root:
        match = _SHARD.match(name)
        if match and re.search(rf"[-._]{re.escape(lower)}$", match[1].lower()):
            series.setdefault(match[1], []).append(name)
    if len(series) > 1:
        raise DownloadError(f"{checkpoint}: several shard series match {variant}")
    if series:
        return next(iter(series.values()))
    folder = [f for f in plain if f.lower().startswith(f"{lower}/")] or [
        f for f in plain
        if "/" in f and f.split("/", 1)[0].lower().endswith((f"-{lower}", f"_{lower}"))
    ]
    if not folder:
        raise DownloadError(f"{checkpoint}: no .gguf files for variant {variant}")
    return folder


class DirectDownload:
    """The fallback for one Lemonade that this process started."""

    def __init__(
        self,
        supervisor: LemonadeSupervisor,
        restarted: Callable[[], None] = lambda: None,
        *,
        busy_timeout: float = 120.0,
    ) -> None:
        self._supervisor = supervisor
        self._restarted = restarted
        self._busy_timeout = busy_timeout
        self._lock = threading.Lock()
        self._queue_lock = threading.Lock()
        self._queued = 0
        self._restart_due = False
        self._stop = threading.Event()
        # Lets an observer tell "Lemonade went away" from "we restarted it".
        self.restarts = 0
        self.available = threading.Event()
        self.available.set()

    def close(self) -> None:
        """Stop at the next chunk. The partial file is resumed next time."""
        self._stop.set()

    def supply(self, model: str, recipe_backend: str | None, progress: Progress) -> bool:
        """Install whatever the model lacks. False when it lacks nothing.

        One download at a time, and one restart after the last of them. A restart
        after each would unload the models that finished before it.
        """
        with self._queue_lock:
            self._queued += 1
        supplied = False
        with self._lock:
            before = self.restarts
            try:
                supplied = self._supply(model, recipe_backend, progress)
                self._restart_due |= supplied
            finally:
                # Also after a failure: an earlier model may be waiting for the restart.
                # Still under the lock, so nothing new starts against a stopped Lemonade.
                with self._queue_lock:
                    self._queued -= 1
                    restart = self._queued == 0 and self._restart_due
                    self._restart_due &= not restart
                if restart and not self._stop.is_set():
                    self._restart()
        while supplied and self.restarts == before and not self._stop.is_set():
            self._stop.wait(0.2)
        if supplied:
            self.available.wait(timeout=self._busy_timeout)
        return supplied

    def _supply(self, model: str, recipe_backend: str | None, progress: Progress) -> bool:
        status = self._supervisor.status
        if status.mode is not Mode.SPAWNED or not status.base_url:
            return False
        info = self._get("system-info")
        rows = {str(r.get("id")): r for r in self._get("models?show_all=true")["data"]}
        row = rows.get(model)
        if row is None:
            return False
        supplied = self._supply_backend(row, recipe_backend, info, progress)
        if not row.get("downloaded"):
            self._supply_model(row, Path(str(info["model_storage"]["path"])), progress)
            supplied = True
        return supplied

    # -- Lemonade --------------------------------------------------------

    def _request(self, method: str, path: str, **kwargs: Any) -> Any:
        response = httpx.request(
            method, f"{self._supervisor.status.base_url}/api/v1/{path}",
            headers={"Authorization": f"Bearer {self._supervisor.api_key}"}, timeout=60, **kwargs,
        )
        if response.status_code >= 400:
            raise DownloadError(f"Lemonade {path}: {response.status_code} {response.text[:200]}")
        return response.json()

    def _get(self, path: str) -> Any:
        return self._request("GET", path)

    def _answering(self) -> bool:
        try:
            loaded = self._get("health").get("all_models_loaded") or []
        except (DownloadError, httpx.HTTPError):
            return False  # Not healthy enough to wait for. The restart may fix it.
        return any(m.get("backend_health") == "busy" for m in loaded)

    def _restart(self) -> None:
        # Another model may be answering. Its request should finish first.
        deadline = time.monotonic() + self._busy_timeout
        while time.monotonic() < deadline and self._answering():
            self._stop.wait(1)
        before = self._supervisor.status.base_url
        self.available.clear()
        self.restarts += 1
        try:
            self._supervisor.stop()
            if self._stop.is_set():
                return  # Shutdown stops it too. Starting it now would leave it behind.
            status = self._supervisor.start()
        finally:
            self.available.set()
        if status.mode is not Mode.SPAWNED or status.base_url != before:
            raise DownloadError(f"Lemonade did not restart: {status.detail or status.mode}")
        emit("lemonade.restarted", reason="direct_download")
        self._restarted()

    # -- backends --------------------------------------------------------

    @staticmethod
    def missing_backend(
        row: dict[str, Any], wanted: str | None, info: dict[str, Any]
    ) -> str | None:
        """The backend to install before loading this model, if any.

        Checked before every load. Lemonade would download it during the load, and
        while that fails, for a minute, it evicts every other model and removes a
        copy installed in the meantime.
        """
        details = (info.get("recipes") or {}).get(str(row.get("recipe"))) or {}
        backends = details.get("backends") or {}
        usable = [n for n, b in backends.items() if b.get("state") != "unsupported"]
        backend = wanted or details.get("default_backend") or (usable[0] if usable else None)
        if backend not in usable or backends[backend].get("state") == "installed":
            return None
        return str(backend)

    def _supply_backend(
        self, row: dict[str, Any], wanted: str | None, info: dict[str, Any], progress: Progress
    ) -> bool:
        backend = self.missing_backend(row, wanted, info)
        if backend is None:
            return False
        recipe = str(row["recipe"])
        plan = self._request(
            "POST", "install/dry-run", json={"recipe": recipe, "backend": backend}
        )
        if plan.get("supports_split_archive") or not str(plan["filename"]).endswith(".tar.gz"):
            raise DownloadError(f"{plan['filename']} is not an archive this app can install")
        filename, version = str(plan["filename"]), str(plan["version"])
        target = self._supervisor.bundle.root / "bin" / recipe / backend
        installed = target / "version.txt"
        if installed.is_file() and installed.read_text() == version:
            return True  # Fetched for another model. Lemonade sees it after the restart.
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=target.parent, prefix=".download-") as temporary:
            archive, staged = Path(temporary) / filename, Path(temporary) / "staged"
            with self._client() as client:
                digest = _published_digest(client, str(plan["repo"]), version, filename)
                self._fetch(client, str(plan["url"]), archive, digest, progress)
            staged.mkdir()
            with tarfile.open(archive) as tf:
                tf.extractall(staged, filter="data")
            (staged / "version.txt").write_text(version)
            # The working copy is replaced only by one that is complete.
            if target.exists():
                target.rename(Path(temporary) / "previous")
            staged.rename(target)
        emit("lemonade.backend.supplied", backend=backend, version=version, verified=bool(digest))
        return True

    # -- models ----------------------------------------------------------

    def _supply_model(self, row: dict[str, Any], hub: Path, progress: Progress) -> None:
        if row.get("registry_source", "huggingface") != "huggingface":
            raise DownloadError(f"{row['id']} does not come from Hugging Face")
        checkpoints = row.get("checkpoints") or {"main": row["checkpoint"]}
        with self._client() as client:
            for use, checkpoint in checkpoints.items():
                if use not in _OTHER_HARDWARE:
                    self._fetch_checkpoint(client, str(checkpoint), hub, progress)
        emit("lemonade.model.supplied", model=row["id"])

    def _fetch_checkpoint(
        self, client: httpx.Client, checkpoint: str, hub: Path, progress: Progress
    ) -> None:
        repo = checkpoint.partition(":")[0]
        response = client.get(
            f"{HUGGING_FACE}/api/models/{repo}/revision/main", params={"blobs": "true"}
        )
        response.raise_for_status()
        info = response.json()
        commit = str(info["sha"])
        if not re.fullmatch(r"[0-9a-f]{40}", commit):
            raise DownloadError(f"{repo}: unexpected revision")
        published = {str(s["rfilename"]): s for s in info.get("siblings") or []}
        root = hub / f"models--{repo.replace('/', '--')}"
        snapshot = root / "snapshots" / commit
        for name in resolve_files(checkpoint, list(published)):
            target = snapshot / name
            if not target.resolve().is_relative_to(hub.resolve()):
                raise DownloadError(f"{repo}: unsafe file name")
            if target.is_file():
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            digest = (published[name].get("lfs") or {}).get("sha256")
            url = f"{HUGGING_FACE}/{repo}/resolve/{commit}/{name}"
            self._fetch(client, url, target, digest, progress)
        (root / "refs").mkdir(parents=True, exist_ok=True)
        (root / "refs" / "main").write_text(commit)

    # -- transfer --------------------------------------------------------

    @staticmethod
    def _client() -> httpx.Client:
        return httpx.Client(
            verify=ssl_context(), follow_redirects=True, timeout=httpx.Timeout(30, read=300)
        )

    def _fetch(
        self, client: httpx.Client, url: str, target: Path, sha256: str | None, progress: Progress
    ) -> None:
        """Resume until complete, verify, then give the file its real name."""
        partial = target.with_name(f"{target.name}.part")
        total = 0
        for _ in range(ATTEMPTS):
            have = partial.stat().st_size if partial.exists() else 0
            headers = {"Range": f"bytes={have}-"} if have else {}
            try:
                with client.stream("GET", url, headers=headers) as response:
                    if response.status_code == 416:
                        break  # Nothing after what we have.
                    response.raise_for_status()
                    if response.status_code != 206:
                        have = 0
                    total = have + int(response.headers.get("content-length") or 0)
                    with partial.open("ab" if have else "wb") as stream:
                        for chunk in response.iter_bytes(1 << 20):
                            if self._stop.is_set():
                                raise DownloadError("The app is closing. Retry to continue.")
                            stream.write(chunk)
                            have += len(chunk)
                            progress(target.name, have, total)
                break
            except httpx.TransportError:
                self._stop.wait(1)  # Proxies drop long transfers.
        else:
            raise DownloadError(f"{target.name}: the download kept failing. Retry to continue.")
        size = partial.stat().st_size
        if total and size != total:
            raise DownloadError(f"{target.name}: received {size} of {total} bytes")
        if sha256:
            with partial.open("rb") as finished:
                actual = hashlib.file_digest(finished, "sha256").hexdigest()
            if actual != sha256:
                partial.unlink()
                raise DownloadError(f"{target.name} does not match its published SHA-256")
        partial.replace(target)


def _published_digest(client: httpx.Client, repo: str, tag: str, filename: str) -> str | None:
    """GitHub's SHA-256 for a release asset. It limits anonymous requests, so may be None."""
    try:
        response = client.get(f"https://api.github.com/repos/{repo}/releases/tags/{tag}")
        response.raise_for_status()
        for asset in response.json().get("assets") or []:
            if asset.get("name") == filename:
                return str(asset.get("digest") or "").removeprefix("sha256:") or None
    except (httpx.HTTPError, ValueError):
        pass
    return None


# What a failed attempt raises, beyond Lemonade going away.
FAILURES = (DownloadError, CosError, httpx.HTTPError, OSError, tarfile.TarError, KeyError)
