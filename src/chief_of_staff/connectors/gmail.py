# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""A personal Gmail inbox, independent of the Microsoft mail connector."""

from __future__ import annotations

from ..auth.gmail_auth import GmailAuth
from ..errors import AuthError, CosError
from .base import AuthState, AuthStatus, FetchContext, FetchResult, Outcome
from .registry import register

SOURCE = "gmail"


@register(SOURCE)
class GmailConnector:
    name = SOURCE
    credential = SOURCE

    def __init__(self, auth: GmailAuth | None = None) -> None:
        self._auth = auth or GmailAuth()

    def is_configured(self) -> bool:
        return bool(self._auth.credentials())

    def check_auth(self) -> AuthStatus:
        from ..integrations.gmail_imap import verify_mailbox

        credentials = self._auth.credentials()
        if not credentials:
            return AuthStatus(
                SOURCE, AuthState.NEEDS_SIGN_IN, remedy="Connect Gmail in Onboarding."
            )
        try:
            verify_mailbox(*credentials)
        except AuthError as exc:
            return AuthStatus(SOURCE, AuthState.EXPIRED, str(exc), remedy="Reconnect Gmail.")
        except CosError as exc:
            return AuthStatus(SOURCE, AuthState.UNREACHABLE, str(exc))
        return AuthStatus(SOURCE, AuthState.OK, account=credentials[0])

    def fetch(self, ctx: FetchContext) -> FetchResult:
        from ..integrations.gmail_imap import inbox_page

        credentials = self._auth.credentials()
        if not credentials:
            return FetchResult(SOURCE, outcome=Outcome.SKIPPED, error="Gmail is not connected.")
        try:
            page = inbox_page(*credentials, ctx.window.start, ctx.max_items, ctx.read_imap_cursor)
        except CosError as exc:
            return FetchResult(SOURCE, outcome=Outcome.FAILED, error=str(exc))
        return FetchResult(
            SOURCE,
            items=page.messages,
            imap_cursor=(page.cursor_key, page.last_uid),
            gmail_unread=page.unread,
            stats={"fetched": len(page.messages)},
        )
