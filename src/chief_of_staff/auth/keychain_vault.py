# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""macOS credential storage that never asks for the login password.

keyring's own macOS backend creates one Keychain item per secret from inside
whichever Python is running. macOS ties each item to that binary: for ad-hoc
signed code the item's partition list is ``cdhash:<hash>``, so any other build
that reads it gets a login-password dialog *per item*, whatever the item's
access list says. An app update is a different build.

So this mirrors the Windows design in ``secrets.py``: a key the OS guards, and
ciphertext in a file.

* One Keychain item holds a random 256-bit key. Only ``/usr/bin/security``
  creates or reads it. That binary is signed by Apple and stable, so the item
  keeps matching it across updates, rebuilds and developer environments.
* Every secret lives in one AES-GCM file under the data directory, mode 0600.
  The Keychain is reached once per process, so no request waits on it.

The secrets are not stored in the Keychain item directly because ``security -i``
is the only way to pass a value without exposing it in ``ps``, and it refuses
lines over about 4 KB. A Graph token cache is larger.

Any process running as this user can read the key with ``security``. That is
the boundary Credential Manager and DPAPI give on Windows. The file alone,
copied off the machine, is useless.
"""

from __future__ import annotations

import base64
import contextlib
import json
import logging
import os
import re
import secrets as _secrets
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO, Protocol

from keyring.backend import KeyringBackend
from keyring.compat import properties
from keyring.errors import KeyringError, PasswordDeleteError

from ..platforms import MACOS

log = logging.getLogger(__name__)

SECURITY = "/usr/bin/security"
KEY_ACCOUNT = "vault-key"
_MAGIC = b"COSVAULT1\n"
_NONCE_BYTES = 12
# `security` exit statuses: the low byte of errSecItemNotFound and
# errSecDuplicateItem.
_NOT_FOUND, _DUPLICATE = 44, 45
# The service name goes onto a `security -i` command line, unquoted.
_SAFE_SERVICE = re.compile(r"^[A-Za-z0-9._-]+$")


class KeyStore(Protocol):
    """Where the vault key lives. ``SecurityCLI`` in production."""

    def get(self, service: str) -> bytes | None: ...

    def create(self, service: str, key: bytes) -> bool:
        """Store ``key``; False if one already exists (another process won)."""
        ...


class SecurityCLI:
    """The vault key, through ``/usr/bin/security`` and nothing else."""

    def _run(self, args: list[str], stdin: str | None = None) -> subprocess.CompletedProcess[str]:
        try:
            # The wait only matters when the login keychain is locked, the one
            # case where `security` itself shows a dialog (to unlock it).
            return subprocess.run(  # noqa: S603 -- absolute executable, no shell
                [SECURITY, *args], input=stdin, capture_output=True, text=True,
                timeout=120, check=False,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise KeyringError(f"{SECURITY} could not run ({type(exc).__name__}).") from None

    def get(self, service: str) -> bytes | None:
        done = self._run(["find-generic-password", "-s", service, "-a", KEY_ACCOUNT, "-w"])
        if done.returncode == _NOT_FOUND:
            return None
        if done.returncode != 0:
            raise KeyringError(f"Keychain read failed ({done.returncode}): {done.stderr.strip()}")
        try:
            key = base64.b64decode(done.stdout.strip(), validate=True)
        except ValueError:
            raise KeyringError("The vault key in the Keychain is not valid base64.") from None
        if len(key) != 32:
            raise KeyringError("The vault key in the Keychain has the wrong length.")
        return key

    def create(self, service: str, key: bytes) -> bool:
        # Writing without a default keychain makes macOS show a dialog that
        # offers to reset the user's keychains. Looking for one shows nothing.
        if self._run(["default-keychain"]).returncode != 0:
            raise KeyringError(
                "This account has no default keychain. Create or select one in "
                "Keychain Access, then try again."
            )
        # On stdin, never argv: `ps` shows every process's arguments. No `-U`:
        # replacing an existing key would orphan the file it encrypts.
        done = self._run(["-i"], stdin=(
            f'add-generic-password -s {service} -a {KEY_ACCOUNT} '
            f'-j "Encrypts the Personal Enterprise Assistant credential vault" '
            f'-w {base64.b64encode(key).decode()}\n'
        ))
        if done.returncode == _DUPLICATE:
            return False
        if done.returncode != 0:
            # stderr is dropped on purpose: `security -i` echoes the command
            # line that failed, key included.
            raise KeyringError(f"Keychain write failed ({done.returncode}).")
        return True


def _lock_file(handle: IO[str]) -> None:
    """Wait for other processes' updates. Released when the file closes."""
    if sys.platform != "win32":
        import fcntl

        fcntl.flock(handle, fcntl.LOCK_EX)


def default_root() -> Path:
    from ..config import Settings

    return Settings().data_dir


@dataclass
class _Namespace:
    lock: threading.Lock = field(default_factory=threading.Lock)
    key: bytes | None = None
    data: dict[str, str] | None = None
    signature: tuple[int, int, int] | None = None


class KeychainVault(KeyringBackend):
    """A keyring backend: one Keychain key plus one encrypted file per service.

    ``secrets.py`` installs it explicitly on macOS.
    """

    @properties.classproperty
    def priority(cls) -> float:
        # Subclassing registers this class with keyring's auto-detection, which
        # must never choose it over the native backend.
        if not MACOS:
            raise RuntimeError("The Keychain vault is macOS-only.")
        return 0.1

    def __init__(
        self, *, root: Callable[[], Path] = default_root, keystore: KeyStore | None = None
    ) -> None:
        super().__init__()  # type: ignore[no-untyped-call]
        self._root = root
        self._keystore: KeyStore = keystore or SecurityCLI()
        self._spaces: dict[str, _Namespace] = {}
        self._spaces_lock = threading.Lock()

    # ---- keyring API ------------------------------------------------------

    def get_password(self, service: str, username: str) -> str | None:
        """The stored value, re-reading the file only when it has changed."""
        space, path = self._space(service), self._path(service)
        with space.lock:
            signature = self._signature(path)
            if space.data is None or signature != space.signature:
                space.data, space.signature = self._read(service, space, path), signature
            return space.data.get(username)

    def set_password(self, service: str, username: str, password: str) -> None:
        with self._updating(service) as secrets:
            secrets[username] = password

    def delete_password(self, service: str, username: str) -> None:
        if self.get_password(service, username) is None:
            raise PasswordDeleteError(username)
        with self._updating(service) as secrets:
            secrets.pop(username, None)

    def setdefault(self, service: str, username: str, value: str) -> str:
        """The stored value, or ``value`` stored, atomically across processes.

        On first launch ``cos serve`` and the shell's ``cos internal api-token``
        both create the API token at the same moment. With get-then-set each
        could keep a different one, which reads as a permanent 401.
        """
        with self._updating(service) as secrets:
            return secrets.setdefault(username, value)

    # ---- storage ----------------------------------------------------------

    def _space(self, service: str) -> _Namespace:
        with self._spaces_lock:
            return self._spaces.setdefault(service, _Namespace())

    def _path(self, service: str) -> Path:
        if not _SAFE_SERVICE.match(service):
            raise KeyringError(f"Unsupported credential namespace {service!r}.")
        return self._root() / "vault" / f"{service}.vault"

    @staticmethod
    def _signature(path: Path) -> tuple[int, int, int] | None:
        try:
            st = path.stat()
        except FileNotFoundError:
            return None
        return (st.st_ino, st.st_mtime_ns, st.st_size)

    def _read(self, service: str, space: _Namespace, path: Path) -> dict[str, str]:
        try:
            blob = path.read_bytes()
        except FileNotFoundError:
            return {}
        if space.key is None:
            space.key = self._keystore.get(service)
        if space.key is None:
            return self._unreadable(path, "no key for it in the Keychain")
        if not blob.startswith(_MAGIC):
            return self._unreadable(path, "not a vault file")
        secrets = self._decrypt(space.key, service, blob)
        if secrets is None:
            # Another process may have replaced the key since we cached it.
            current = self._keystore.get(service)
            if current is not None and current != space.key:
                space.key = current
                secrets = self._decrypt(current, service, blob)
        if secrets is None:
            return self._unreadable(path, "it does not decrypt with the Keychain's key")
        return secrets

    @staticmethod
    def _decrypt(key: bytes, service: str, blob: bytes) -> dict[str, str] | None:
        from cryptography.exceptions import InvalidTag
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM

        body = blob[len(_MAGIC):]
        try:
            stored = json.loads(AESGCM(key).decrypt(
                body[:_NONCE_BYTES], body[_NONCE_BYTES:], service.encode()
            ))["secrets"]
            return {str(name): str(value) for name, value in stored.items()}
        except (InvalidTag, ValueError, KeyError, TypeError, AttributeError):
            return None

    @staticmethod
    def _unreadable(path: Path, why: str) -> dict[str, str]:
        # Moved aside, not deleted: a restored Keychain could read it again.
        # Treated as empty so the app asks for sign-in instead of wedging.
        aside = path.with_name(f"{path.name}.unreadable-{time.time_ns()}")
        with contextlib.suppress(OSError):
            path.replace(aside)
        log.warning("credential vault is unreadable (%s); moved to %s", why, aside.name)
        return {}

    @contextlib.contextmanager
    def _updating(self, service: str) -> Iterator[dict[str, str]]:
        """Read, change and replace the file, serialised across processes."""
        space, path = self._space(service), self._path(service)
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with space.lock, open(path.with_suffix(".lock"), "a") as handle:
            _lock_file(handle)
            # From disk, not the cache: another process may have written since.
            secrets = self._read(service, space, path)
            yield secrets
            self._write(service, space, path, secrets)
            space.data, space.signature = secrets, self._signature(path)

    def _write(self, service: str, space: _Namespace, path: Path, secrets: dict[str, str]) -> None:
        if space.key is None:
            space.key = self._keystore.get(service)
        if space.key is None:
            key = _secrets.token_bytes(32)
            created = self._keystore.create(service, key)
            space.key = key if created else self._keystore.get(service)
        if space.key is None:
            raise KeyringError("Could not create the credential vault key.")
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM

        nonce = _secrets.token_bytes(_NONCE_BYTES)
        plain = json.dumps({"secrets": secrets}, separators=(",", ":")).encode()
        blob = _MAGIC + nonce + AESGCM(space.key).encrypt(nonce, plain, service.encode())
        tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
        with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "wb") as out:
            out.write(blob)
        tmp.replace(path)  # atomic: a reader sees the old vault or the new one
