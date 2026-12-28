# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Credential storage over OS-backed secret stores.

Nothing secret is ever written to ``cos.db``, to a config file, or to a log.

This module is the reason the product is portable. The prototype read the
Microsoft Graph token out of ``~/.config/microsoft-graph/token.json`` and the
Jira PAT out of Claude Code's ``~/.claude.json`` -- so it only worked on one
machine, for one user, with Claude Code installed. Everything here is owned by
this application.

**Two backends, chosen by size.** Windows Credential Manager caps a credential
blob at 2560 bytes, and keyring stores values as UTF-16, so the practical limit
is about 1200 characters. That is ample for an API key and nowhere near enough
for a Graph token: a real one measured 5136 characters -- 10272 bytes UTF-16 --
and ``CredWrite`` fails with the distinctly unhelpful
``error 1783: The stub received bad data``.

So short values go to Credential Manager, and anything larger is encrypted with
**DPAPI** (``CryptProtectData``) and written to a file under the app data
directory. DPAPI keys the ciphertext to the current Windows user account, which
is the same trust boundary Credential Manager uses -- another user on the same
machine cannot decrypt it, and neither can the file alone if copied elsewhere.
Callers see one API and never choose.

**macOS has no size cap**, so everything goes through keyring there. Its native
backend asks for the login password once per secret after an app update, so
``keychain_vault`` replaces it.
"""

from __future__ import annotations

import json
import os
import secrets as _secrets
from pathlib import Path
from typing import Any

import keyring
from keyring.errors import KeyringError

from ..platforms import MACOS

SERVICE = "ChiefOfStaff"


def service_name() -> str:
    """The credential namespace. ``COS_SECRET_SERVICE`` isolates a second
    instance, which ``COS_DATA_DIR`` alone does not."""
    return os.environ.get("COS_SECRET_SERVICE") or SERVICE


# Credential Manager's blob cap is 2560 bytes; keyring encodes UTF-16, and the
# username and target name share the budget. 1000 characters keeps a safe margin.
KEYRING_MAX_CHARS = 1000
KEYRING_CAPPED = not MACOS

# `PYTHON_KEYRING_BACKEND` still wins, so a run can choose another backend.
if MACOS and not os.environ.get("PYTHON_KEYRING_BACKEND"):
    from .keychain_vault import KeychainVault

    keyring.set_keyring(KeychainVault())


def _vault_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / ".local" / "share")
    path = Path(base) / "ChiefOfStaff" / "vault"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _dpapi_available() -> bool:
    try:
        import win32crypt  # noqa: F401
    except ImportError:
        return False
    return True


class SecretStore:
    """Named secrets in OS-backed storage.

    Keys are dotted and stable, e.g. ``graph.token``, ``jira.pat``,
    ``lemonade.api_key``, ``cloud.amdgw.key``. Small values live in Credential
    Manager; large ones are DPAPI-encrypted on disk. See the module docstring.
    """

    def __init__(self, service: str | None = None) -> None:
        self._service = service or service_name()

    # ---- large-value backend --------------------------------------------

    def _vault_path(self, key: str) -> Path:
        # Keys are dotted identifiers we control, but normalize anyway so a key
        # can never escape the vault directory.
        safe = "".join(c if c.isalnum() or c in "._-" else "_" for c in key)
        return _vault_dir() / f"{safe}.dpapi"

    def _vault_set(self, key: str, value: str) -> None:
        import win32crypt

        blob = win32crypt.CryptProtectData(
            value.encode("utf-8"), self._service, None, None, None, 0
        )
        path = self._vault_path(key)
        tmp = path.with_suffix(".tmp")
        tmp.write_bytes(blob)
        tmp.replace(path)  # atomic; never leaves a half-written credential

    def _vault_get(self, key: str) -> str | None:
        if not KEYRING_CAPPED:
            return None
        path = self._vault_path(key)
        if not path.is_file():
            return None
        import win32crypt

        try:
            _, plaintext = win32crypt.CryptUnprotectData(path.read_bytes(), None, None, None, 0)
        except Exception:
            # Undecryptable means a different user or a corrupt file. Either
            # way it is unusable; drop it rather than wedging sign-in.
            path.unlink(missing_ok=True)
            return None
        return str(plaintext.decode("utf-8"))

    # ---- primitives -----------------------------------------------------

    def get(self, key: str) -> str | None:
        try:
            value = keyring.get_password(self._service, key)
        except KeyringError as exc:  # pragma: no cover - backend-specific
            raise RuntimeError(f"Credential store unavailable: {exc}") from exc
        if value is not None:
            return value
        return self._vault_get(key)

    def set(self, key: str, value: str) -> None:
        """Store a secret, choosing a backend by size."""
        if not KEYRING_CAPPED:
            keyring.set_password(self._service, key, value)
            return
        if len(value) <= KEYRING_MAX_CHARS:
            keyring.set_password(self._service, key, value)
            # A previous large value under the same key would otherwise shadow
            # nothing but linger on disk.
            self._vault_path(key).unlink(missing_ok=True)
            return

        if not _dpapi_available():  # pragma: no cover - non-Windows
            raise RuntimeError(
                f"Secret {key!r} is {len(value)} chars, over the "
                f"{KEYRING_MAX_CHARS}-char credential-store limit, and DPAPI is "
                "unavailable on this platform."
            )
        self._vault_set(key, value)
        # Ensure the small-value backend does not hold a stale copy that would
        # win on read.
        try:
            keyring.delete_password(self._service, key)
        except keyring.errors.PasswordDeleteError:
            pass

    def delete(self, key: str) -> None:
        try:
            keyring.delete_password(self._service, key)
        except keyring.errors.PasswordDeleteError:
            pass
        if KEYRING_CAPPED:
            self._vault_path(key).unlink(missing_ok=True)

    def has(self, key: str) -> bool:
        return self.get(key) is not None

    # ---- convenience ----------------------------------------------------

    def get_json(self, key: str) -> Any | None:
        raw = self.get(key)
        if raw is None:
            return None
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            # A corrupt blob is not recoverable and must not wedge sign-in.
            self.delete(key)
            return None

    def set_json(self, key: str, value: Any) -> None:
        self.set(key, json.dumps(value, separators=(",", ":")))

    def ensure_random(self, key: str, *, nbytes: int = 32) -> str:
        """Return a stored secret, generating and persisting one if absent.

        Used for the Lemonade sidecar API key: it must be stable across restarts
        so an attached instance keeps working, but it is never shown to anyone.
        """
        existing = self.get(key)
        if existing:
            return existing
        value = _secrets.token_urlsafe(nbytes)
        # Atomic across processes where the backend offers it; see `KeychainVault`.
        setdefault = getattr(keyring.get_keyring(), "setdefault", None)
        if setdefault is not None:
            return str(setdefault(self._service, key, value))
        self.set(key, value)
        return value


def available() -> tuple[bool, str]:
    """Whether a usable keyring backend exists. Surfaced by ``cos doctor``."""
    try:
        backend = keyring.get_keyring()
        name = type(backend).__name__
        if "fail" in name.lower():
            return False, f"No usable keyring backend ({name})"
        return True, name
    except Exception as exc:  # pragma: no cover - backend-specific
        return False, str(exc)
