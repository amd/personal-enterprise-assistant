# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Save a verified personal Gmail account as one credential-store record."""

from __future__ import annotations

from .secrets import SecretStore


class GmailAuth:
    _key = "gmail.personal.imap"

    def __init__(self, store: SecretStore | None = None) -> None:
        self._store = store or SecretStore()

    def credentials(self) -> tuple[str, str] | None:
        record = self._store.get_json(self._key)
        if isinstance(record, dict):
            email, password = record.get("email"), record.get("app_password")
            if isinstance(email, str) and isinstance(password, str) and email and password:
                return email, password
        return None

    def connect(self, email: str, app_password: str) -> None:
        from ..integrations.gmail_imap import verify_mailbox

        verify_mailbox(email, app_password)
        self._store.set_json(self._key, {"email": email, "app_password": app_password})
