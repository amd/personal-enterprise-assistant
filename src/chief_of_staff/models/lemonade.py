# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Embeddable Lemonade sidecar: staging the bundle, and supervising lemond.

We ship the *embeddable* distribution rather than depending on a user-installed
Lemonade Server. That distribution is a per-release zip containing ``lemond.exe``,
the ``lemonade`` CLI and a ``resources/`` directory; backends and models are
fetched separately, so the artifact itself is small.

Two hazards this module exists to handle:

* **The SingleInstance mutex.** ``lemond`` takes a named Windows mutex, so a
  user-installed Lemonade Server blocks our spawn *regardless of which port we
  ask for*. This machine already runs one on 13305. So we probe first and
  **attach** to a healthy existing instance rather than fighting it -- that is
  the single most likely field failure, and it must be designed for rather than
  discovered.
* **Orphaned backends.** lemond supervises subprocesses (llama-server and
  friends) that can hold multiple GB. On Windows we put the whole tree in a Job
  Object with KILL_ON_JOB_CLOSE so a crash never strands them. macOS has no
  equivalent, so the next start stops a tree that a crash left behind.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import random
import shutil
import signal
import socket
import ssl
import subprocess
import sys
import tarfile
import threading
import time
import zipfile
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import cast
from urllib.parse import urlsplit

import httpx
from anyio import from_thread

from ..errors import ConfigError
from ..events import emit
from ..net.tls import ssl_context
from ..platforms import MACOS, WINDOWS

LEMONADE_VERSION = "2026.43.3"
EXE_SUFFIX = ".exe" if WINDOWS else ""


def embeddable_asset(version: str, platform: str = sys.platform) -> str:
    # Upstream publishes the macOS embeddable build for Apple silicon only.
    if platform == "darwin":
        return f"lemonade-embeddable-{version}-macos-arm64.tar.gz"
    return f"lemonade-embeddable-{version}-windows-x64.zip"


def release_url(version: str, platform: str = sys.platform) -> str:
    return (
        "https://github.com/lemonade-sdk/lemonade/releases/download/"
        f"v{version}/{embeddable_asset(version, platform)}"
    )


DOWNLOAD_URL = release_url(LEMONADE_VERSION)


# Discovery and every status read share this budget inside the desktop's ten seconds.
STATUS_REQUEST_BUDGET_S = 8.0
_STATUS_RETRY_DELAYS = (0.5, 1.0, 2.0)
_STATUS_CONNECT_TIMEOUT_S = 0.25
_TRANSIENT_STATUS_CODES = frozenset({408, 429, 500, 502, 503, 504})
_TRANSIENT_STATUS_ERRORS = (
    httpx.ConnectError, httpx.ConnectTimeout, httpx.ReadError, httpx.ReadTimeout,
    httpx.WriteError, httpx.WriteTimeout, httpx.PoolTimeout, httpx.RemoteProtocolError,
)


class StatusBudgetExhausted(Exception):
    """A bounded model-status check ran out of its shared wall-clock budget."""


class StatusBudget:
    """Share a deadline and three retries across status GETs in sync API workers.

    Async cancellation bounds the entire response, including trickling bodies
    that reset HTTPX's read timeout. Reuse the server loop so a cancelled DNS
    lookup can finish in its existing bounded executor without delaying the reply.
    """

    def __init__(self, seconds: float = STATUS_REQUEST_BUDGET_S) -> None:
        self._deadline = time.monotonic() + seconds
        self._retries = 0

    @property
    def remaining(self) -> float:
        return max(0.0, self._deadline - time.monotonic())

    def get(
        self, url: str, *, headers: dict[str, str] | None = None, timeout: float = 3.0,
        retry_connection_errors: bool = True,
    ) -> httpx.Response:
        async def request() -> httpx.Response:
            if self.remaining <= 0:
                raise StatusBudgetExhausted("Lemonade status check timed out.")
            try:
                async with asyncio.timeout(self.remaining), httpx.AsyncClient() as client:
                    while True:
                        request_timeout = min(timeout, self.remaining)
                        connect_timeout = request_timeout
                        if urlsplit(url).hostname in {"127.0.0.1", "::1", "localhost"}:
                            connect_timeout = min(_STATUS_CONNECT_TIMEOUT_S, request_timeout)
                        try:
                            response = await client.get(
                                url, headers=headers,
                                timeout=httpx.Timeout(request_timeout, connect=connect_timeout),
                            )
                        except _TRANSIENT_STATUS_ERRORS as exc:
                            cause: BaseException | None = exc
                            while cause is not None:
                                if isinstance(cause, ssl.SSLCertVerificationError):
                                    raise
                                cause = cause.__cause__
                            if (
                                isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout))
                                and not retry_connection_errors
                            ):
                                raise
                            if self._retries == len(_STATUS_RETRY_DELAYS):
                                raise
                        else:
                            if (
                                response.status_code not in _TRANSIENT_STATUS_CODES
                                or self._retries == len(_STATUS_RETRY_DELAYS)
                            ):
                                return response
                        delay = _STATUS_RETRY_DELAYS[self._retries] * random.uniform(0.8, 1.2)  # noqa: S311
                        if delay >= self.remaining:
                            raise StatusBudgetExhausted("Lemonade status check timed out.")
                        self._retries += 1
                        await asyncio.sleep(delay)
            except TimeoutError as exc:
                raise StatusBudgetExhausted("Lemonade status check timed out.") from exc

        return from_thread.run(request)


@dataclass(frozen=True, slots=True)
class BundleSource:
    """Which embeddable distribution to stage, and how to know it arrived whole.

    The public release above is the default and stays the default. This exists
    so a *patched* build can be staged without editing code -- see
    ``LemonadeSettings.bundle_url`` for why one is needed today.

    ``sha256`` is optional because the public GitHub release does not publish
    one we would be checking against anything. For an artifact we host it is
    the difference between "this zip is not the one you think" and lemond
    failing to spawn an hour of debugging later.
    """

    version: str = LEMONADE_VERSION
    url: str = DOWNLOAD_URL
    sha256: str = ""

    @classmethod
    def from_settings(cls, settings: object) -> BundleSource:
        """Resolve ``LemonadeSettings``' three overrides, blank meaning default.

        Takes the settings object rather than importing ``config`` so the
        dependency keeps pointing one way: ``config`` knows nothing about this
        module, and this module knows nothing about ``Settings``.
        """
        version = str(getattr(settings, "bundle_version", "") or LEMONADE_VERSION)
        url = str(getattr(settings, "bundle_url", "") or "")
        if not url:
            url = release_url(version)
        return cls(
            version=version,
            url=url,
            sha256=str(getattr(settings, "bundle_sha256", "") or "").strip().lower(),
        )


class Mode(StrEnum):
    SPAWNED = "spawned"  # we started it and we own its lifetime
    ATTACHED = "attached"  # someone else's instance; we must not stop it
    DOWN = "down"


@dataclass(frozen=True, slots=True)
class LemonadeStatus:
    mode: Mode
    base_url: str | None
    version: str | None = None
    port: int | None = None
    detail: str = ""

    @property
    def healthy(self) -> bool:
        return self.mode is not Mode.DOWN and self.base_url is not None


# ---------------------------------------------------------------------------
# Bundle staging
# ---------------------------------------------------------------------------


class Bundle:
    """The staged embeddable distribution on disk."""

    def __init__(self, root: Path, source: BundleSource | None = None) -> None:
        self.root = root
        self.source = source or BundleSource()

    @property
    def lemond(self) -> Path:
        return self.root / f"lemond{EXE_SUFFIX}"

    @property
    def cli(self) -> Path:
        return self.root / f"lemonade{EXE_SUFFIX}"

    @property
    def resources(self) -> Path:
        return self.root / "resources"

    @property
    def config(self) -> Path:
        return self.root / "config.json"

    def is_staged(self) -> bool:
        return self.lemond.is_file() and self.resources.is_dir()

    def download(self, *, force: bool = False) -> Path:
        """Fetch the release archive into the bundle root. Returns the archive path.

        A cached archive is re-verified rather than trusted: the usual way to
        hold a corrupt one is a download interrupted on a previous run, and
        that file is exactly the one this would otherwise skip.
        """
        self.root.mkdir(parents=True, exist_ok=True)
        suffix = ".tar.gz" if self.source.url.endswith(".tar.gz") else ".zip"
        archive = self.root / f"_embeddable{suffix}"
        if archive.is_file() and not force:
            self._verify(archive)
            return archive

        emit("lemonade.download.start", url=self.source.url)
        # Write beside the target and rename, so an interrupted download cannot
        # leave a half-written archive that looks cached to the branch above.
        partial = archive.with_name(f"{archive.name}.part")
        with httpx.stream(
            "GET", self.source.url, verify=ssl_context(), timeout=180, follow_redirects=True
        ) as response:
            response.raise_for_status()
            with partial.open("wb") as handle:
                for chunk in response.iter_bytes(65536):
                    handle.write(chunk)
        self._verify(partial)
        partial.replace(archive)
        emit("lemonade.download.done", bytes=archive.stat().st_size)
        return archive

    def _verify(self, archive: Path) -> None:
        """Check the archive against ``source.sha256``, when one is configured.

        No configured digest means no check -- the public release does not
        publish one, and inventing a pin for it would only break on the next
        upstream bump.
        """
        if not self.source.sha256:
            return
        digest = hashlib.sha256(archive.read_bytes()).hexdigest()
        if digest != self.source.sha256:
            archive.unlink(missing_ok=True)
            raise ConfigError(
                f"Lemonade bundle checksum mismatch for {self.source.url}: "
                f"expected {self.source.sha256}, got {digest}. The archive was "
                "discarded. Check `lemonade.bundle_sha256` and the hosted asset."
            )

    def extract(self, archive: Path) -> None:
        """Flatten the archive's single top-level directory into the bundle root."""
        if tarfile.is_tarfile(archive):
            self._extract_tar(archive)
            return
        with zipfile.ZipFile(archive) as zf:
            names = zf.namelist()
            prefixes = {n.split("/", 1)[0] for n in names if "/" in n}
            if len(prefixes) != 1:
                raise ConfigError(
                    f"Unexpected archive layout: {len(prefixes)} top-level entries"
                )
            prefix = prefixes.pop() + "/"

            for name in names:
                if name.endswith("/") or not name.startswith(prefix):
                    continue
                relative = name[len(prefix) :]
                target = self.root / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(name) as src, target.open("wb") as dst:
                    shutil.copyfileobj(src, dst)

    def _extract_tar(self, archive: Path) -> None:
        with tarfile.open(archive) as tf:
            members = tf.getmembers()
            prefixes = {m.name.split("/", 1)[0] for m in members}
            if len(prefixes) != 1:
                raise ConfigError(
                    f"Unexpected archive layout: {len(prefixes)} top-level entries"
                )
            prefix = prefixes.pop() + "/"
            for member in members:
                if member.name.startswith(prefix):
                    # The "data" filter refuses paths outside the root and keeps
                    # the executable bit `lemond` needs.
                    relative = member.replace(name=member.name[len(prefix) :], deep=False)
                    if member.isfile() and ".." not in Path(relative.name).parts:
                        # A new file, not new contents: macOS kills a program whose
                        # signed file changes after its signature was checked.
                        (self.root / relative.name).unlink(missing_ok=True)
                    tf.extract(relative, self.root, filter="data")

    def stage_from(self, archive: Path, *, force: bool = False) -> None:
        """Stage a local archive instead of downloading one.

        How a packaged install works: the sidecar travels *inside* the release
        zip, so there is no URL to resolve, nothing to fetch at install time,
        and no digest for the user to configure. A hosted asset would mean
        three environment variables set correctly on a machine whose owner has
        never seen this code.

        An explicit path rather than letting `install.ps1` drop a file at
        `<root>/_embeddable.zip` and relying on `download`'s cache branch to
        find it -- that works, and couples a shell script to a private
        filename. `source.sha256` is still honoured when one is configured.
        """
        if self.is_staged() and not force:
            return
        if not archive.is_file():
            raise ConfigError(f"No such archive: {archive}")
        self._verify(archive)
        self.extract(archive)
        self._assert_staged()

    def stage(self, *, force: bool = False) -> None:
        if self.is_staged() and not force:
            return
        archive = self.download(force=force)
        self.extract(archive)
        self._assert_staged()

    def _assert_staged(self) -> None:
        """Name the source, not just the missing file.

        With a configurable source the likely fault is *which* archive was
        used -- an asset that is not an embeddable distribution extracts
        cleanly and simply has no lemond in it.
        """
        if not self.is_staged():
            raise ConfigError(
                f"Bundle staging failed: {self.lemond} missing after extracting "
                f"{self.source.url}. That asset does not look like an embeddable "
                "Lemonade distribution."
            )


# ---------------------------------------------------------------------------
# Supervision
# ---------------------------------------------------------------------------


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def probe(
    base_url: str, *, api_key: str | None = None, timeout: float = 3.0,
    budget: StatusBudget | None = None,
) -> str | None:
    """Return the server version if a healthy Lemonade answers, else None.

    ``/api/v1/health`` may require auth; ``/live`` never does, which makes it the
    right pre-credential readiness probe.
    """
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    for path in ("/api/v1/health", "/live"):
        try:
            if budget is None:
                response = httpx.get(f"{base_url}{path}", headers=headers, timeout=timeout)
            else:
                # Try the fallback port immediately when connecting fails.
                response = budget.get(
                    f"{base_url}{path}", headers=headers, timeout=timeout,
                    retry_connection_errors=False,
                )
        except (httpx.ConnectError, httpx.ConnectTimeout):
            # Both paths use the same socket address. A failed connection
            # leaves the next configured port as the useful candidate.
            return None
        except httpx.HTTPError:
            continue
        if response.status_code == 200:
            try:
                return str(response.json().get("version") or "unknown")
            except ValueError:
                return "unknown"
        if response.status_code in (401, 403):
            # Alive, but it is not ours -- an attached instance we lack a key for.
            return "unauthorized"
    return None


def _signal_group(pid: int, number: int) -> bool:
    """Signal a process group on macOS. False once the whole group has gone."""
    if sys.platform != "win32":
        try:
            os.killpg(pid, number)
        except (ProcessLookupError, PermissionError):
            return False
    return True


def stop_orphans(bundle: Bundle, *, grace_s: float = 10.0) -> None:
    """Stop a `lemond` of ours, or its backends, left behind by a crash (macOS).

    Matches only this bundle's executables, and only once launchd has adopted them:
    a parent other than 1 means a running service or `lemond` still owns them.
    """
    listing = subprocess.run(
        ["/bin/ps", "-axo", "pid=,ppid=,command="],
        capture_output=True, text=True, check=False,
    ).stdout
    ours = (f"{bundle.lemond} {bundle.root} ", f"{bundle.root}/bin/")
    for line in listing.splitlines():
        fields = line.split(None, 2)
        if len(fields) != 3 or fields[1] != "1" or not fields[2].startswith(ours):
            continue
        pid = int(fields[0])
        emit("lemonade.orphan.stopping", pid=pid)
        alive = _signal_group(pid, signal.SIGTERM)
        deadline = time.monotonic() + grace_s
        while alive and time.monotonic() < deadline:
            time.sleep(0.1)
            alive = _signal_group(pid, 0)
        if alive:
            _signal_group(pid, 9)


class LemonadeSupervisor:
    """Owns the lemond process, or attaches to one already running."""

    def __init__(
        self,
        bundle: Bundle,
        *,
        api_key: str,
        preferred_port: int = 0,
        attach_ports: tuple[int, ...] = (13305,),
        startup_timeout_s: float = 120.0,
    ) -> None:
        self._bundle = bundle
        self._api_key = api_key
        self._preferred_port = preferred_port
        self._attach_ports = attach_ports
        self._startup_timeout = startup_timeout_s

        self._proc: subprocess.Popen[bytes] | None = None
        self._job: int | None = None  # Windows Job Object handle
        self._status = LemonadeStatus(Mode.DOWN, None)

    @property
    def bundle(self) -> Bundle:
        return self._bundle

    @property
    def api_key(self) -> str:
        return self._api_key

    @property
    def status(self) -> LemonadeStatus:
        return self._status

    @property
    def base_url(self) -> str | None:
        return self._status.base_url

    @property
    def healthy(self) -> bool:
        return self._status.healthy

    # -- attach ----------------------------------------------------------

    def find_existing(self, *, budget: StatusBudget | None = None) -> LemonadeStatus | None:
        ports = self._attach_ports
        if self._preferred_port:
            ports = (self._preferred_port, *ports)
        unauthorized = None
        for port in dict.fromkeys(ports):
            url = f"http://127.0.0.1:{port}"
            try:
                version = probe(url, api_key=self._api_key, budget=budget)
            except StatusBudgetExhausted:
                break
            if version is None:
                continue
            if version == "unauthorized":
                if unauthorized is None:
                    unauthorized = LemonadeStatus(
                        mode=Mode.ATTACHED,
                        base_url=None,
                        port=port,
                        detail="a Lemonade is running but requires a key we do not have",
                    )
                continue
            return LemonadeStatus(
                mode=Mode.ATTACHED,
                base_url=url,
                version=None if version == "unknown" else version,
                port=port,
                detail="attached to a running Lemonade; we did not start it and will not stop it",
            )
        return unauthorized

    # -- spawn -----------------------------------------------------------

    def _assign_job_object(self) -> None:
        """Tie the child tree to our lifetime so backends never orphan."""
        if not WINDOWS or self._proc is None:  # pragma: no cover - platform
            return
        try:
            import win32api
            import win32con
            import win32job

            # types-pywin32 declares CreateJobObject as returning None. It
            # actually returns a PyHANDLE -- compare TerminateJobObject in the
            # same stub, which types its hJob parameter as int. Cast once here
            # rather than spraying ignores over every call that takes it.
            job = cast(int, win32job.CreateJobObject(None, ""))
            limits = win32job.QueryInformationJobObject(
                job, win32job.JobObjectExtendedLimitInformation
            )
            limits["BasicLimitInformation"]["LimitFlags"] |= (
                win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            )
            win32job.SetInformationJobObject(
                job, win32job.JobObjectExtendedLimitInformation, limits
            )
            handle = win32api.OpenProcess(win32con.PROCESS_ALL_ACCESS, False, self._proc.pid)
            win32job.AssignProcessToJobObject(job, handle)
            # Assigned last: a half-configured job must not be recorded as ours
            # to close, or stop() would close a handle that never limited anything.
            self._job = job
        except Exception as exc:
            emit("lemonade.job_object.failed", error=str(exc))

    def start(self) -> LemonadeStatus:
        """Attach to an existing instance, or spawn our own."""
        if MACOS:
            stop_orphans(self._bundle)
        existing = self.find_existing()
        if existing is not None and existing.healthy:
            self._status = existing
            emit("lemonade.attached", port=existing.port, version=existing.version)
            return self._status

        if not self._bundle.is_staged():
            raise ConfigError(
                f"Lemonade bundle not staged at {self._bundle.root}. "
                "Run `cos lemonade bootstrap` first."
            )

        port = self._preferred_port or free_port()
        env = {
            **os.environ,
            "LEMONADE_API_KEY": self._api_key,
            # LEMONADE_ADMIN_API_KEY defaults to LEMONADE_API_KEY when unset,
            # so /internal/* is covered by the same secret.
        }
        creationflags = 0
        if sys.platform == "win32":
            creationflags = subprocess.CREATE_NEW_PROCESS_GROUP | 0x08000000  # NO_WINDOW

        emit("lemonade.spawn", port=port, bundle=str(self._bundle.root))
        self._proc = subprocess.Popen(  # noqa: S603 - fixed argv, no shell
            [str(self._bundle.lemond), str(self._bundle.root), "--port", str(port)],
            env=env,
            cwd=str(self._bundle.root),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=creationflags,
            # Its own group, so stop() can reach the backends it started.
            start_new_session=not WINDOWS,
        )
        self._assign_job_object()

        url = f"http://127.0.0.1:{port}"
        deadline = time.monotonic() + self._startup_timeout
        while time.monotonic() < deadline:
            if self._proc.poll() is not None:
                # Exited immediately -- overwhelmingly the SingleInstance mutex.
                existing = self.find_existing()
                if existing is not None and existing.healthy:
                    self._status = existing
                    emit("lemonade.attached", port=existing.port, reason="mutex_conflict")
                    return self._status
                self._status = LemonadeStatus(
                    Mode.DOWN, None, detail=f"lemond exited with code {self._proc.returncode}"
                )
                return self._status

            version = probe(url, api_key=self._api_key, timeout=2.0)
            if version is not None:
                self._status = LemonadeStatus(
                    Mode.SPAWNED, url, version=version, port=port, detail="spawned by cos"
                )
                emit("lemonade.ready", port=port, version=version)
                return self._status
            time.sleep(1.0)

        self.stop()
        self._status = LemonadeStatus(
            Mode.DOWN, None, detail=f"timed out after {self._startup_timeout:.0f}s"
        )
        return self._status

    def stop(self, *, grace_s: float = 10.0) -> None:
        """Stop only what we started. An attached instance is left alone."""
        if self._status.mode is Mode.ATTACHED:
            return
        if self._proc is not None and self._proc.poll() is None:
            try:
                self._proc.terminate()
                self._proc.wait(timeout=grace_s)
            except subprocess.TimeoutExpired:  # pragma: no cover
                if not WINDOWS:
                    _signal_group(self._proc.pid, 9)  # its backends too
                self._proc.kill()
        if self._proc is not None and not WINDOWS:
            _signal_group(self._proc.pid, signal.SIGTERM)  # backends that outlived it
        self._proc = None
        if self._job is not None:  # pragma: no cover - platform
            try:
                import win32api

                win32api.CloseHandle(self._job)
            except Exception as exc:
                # Closing the job handle is what kills the child tree, but the
                # process is already terminating -- surface it, never raise.
                emit("lemonade.job_object.close_failed", error=str(exc))
            self._job = None
        self._status = LemonadeStatus(Mode.DOWN, None, detail="stopped")


# ---------------------------------------------------------------------------
# Process-local endpoint reuse
# ---------------------------------------------------------------------------


_EndpointKey = tuple[str, BundleSource, int, tuple[int, ...], str]


class LemonadeAuthenticationRequired(ConfigError):
    """A discovered Lemonade rejected the configured key."""


@dataclass(frozen=True, slots=True, eq=False)
class LemonadeEndpoint:
    """A verified default endpoint and the cache generation that found it."""

    base_url: str
    key: _EndpointKey


@dataclass(slots=True)
class _Discovery:
    done: threading.Event = field(default_factory=threading.Event)
    auth_detail: str = ""


class LemonadeEndpointResolver:
    """Reuse a healthy endpoint and coordinate bounded rediscovery.

    A URL alone cannot safely identify the cached answer. A request started
    against an older generation can fail after another caller has rediscovered
    the same URL, and that late failure must not erase the newer result.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._endpoints: dict[_EndpointKey, LemonadeEndpoint] = {}
        self._pending: dict[_EndpointKey, _Discovery] = {}

    @staticmethod
    def _key(supervisor: LemonadeSupervisor) -> _EndpointKey:
        """Every setting that changes which local endpoint can be discovered."""
        return (
            str(supervisor._bundle.root),
            supervisor._bundle.source,
            supervisor._preferred_port,
            supervisor._attach_ports,
            hashlib.sha256(supervisor._api_key.encode()).hexdigest(),
        )

    def remember(
        self, supervisor: LemonadeSupervisor, status: LemonadeStatus
    ) -> LemonadeEndpoint | None:
        """Publish a healthy result obtained by startup or discovery."""
        if not status.healthy or not status.base_url:
            return None
        return self._publish(self._key(supervisor), status.base_url)

    def _publish(self, key: _EndpointKey, base_url: str) -> LemonadeEndpoint:
        with self._lock:
            current = self._endpoints.get(key)
            if current is not None:
                return current
            endpoint = LemonadeEndpoint(base_url.rstrip("/"), key)
            self._endpoints[key] = endpoint
            return endpoint

    def resolve(
        self, supervisor: LemonadeSupervisor, *, budget: StatusBudget | None = None,
        raise_for_auth: bool = False,
    ) -> LemonadeEndpoint | None:
        """Return a verified endpoint, sharing one discovery per configuration.

        Waiting callers honour their own status budget. If another worker's
        discovery outlives that budget, returning no result lets the caller
        surface its normal bounded-unavailable state instead of exceeding the
        desktop deadline.
        """
        key = self._key(supervisor)
        with self._lock:
            cached = self._endpoints.get(key)
            if cached is not None:
                return cached
            pending = self._pending.get(key)
            discover = pending is None
            if pending is None:
                pending = _Discovery()
                self._pending[key] = pending

        if discover:
            try:
                found = supervisor.find_existing(budget=budget)
                if found is not None:
                    if found.healthy and found.base_url:
                        return self._publish(key, found.base_url)
                    if found.mode is Mode.ATTACHED:
                        pending.auth_detail = found.detail
            finally:
                with self._lock:
                    del self._pending[key]
                    pending.done.set()
        else:
            timeout = budget.remaining if budget is not None else None
            if not pending.done.wait(timeout):
                return None

        with self._lock:
            endpoint = self._endpoints.get(key)
        if endpoint is None and raise_for_auth and pending.auth_detail:
            raise LemonadeAuthenticationRequired(pending.auth_detail)
        return endpoint

    def invalidate(self, endpoint: LemonadeEndpoint) -> bool:
        """Forget a failed endpoint only when it is still this generation."""
        with self._lock:
            current = self._endpoints.get(endpoint.key)
            if current is not endpoint:
                return False
            del self._endpoints[endpoint.key]
            return True


endpoint_resolver = LemonadeEndpointResolver()
