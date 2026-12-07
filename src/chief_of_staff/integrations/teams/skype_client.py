# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Teams reads, via the internal API teams.microsoft.com itself uses.

**This is not a supported contract.** AMD's tenant blocks Graph's ``Chat.Read``,
so the only way to read Teams messages is the path the web client takes:
FOCI-swap the Graph refresh token for one scoped to ``api.spaces.skype.com``,
exchange that at ``authsvc/v1.0/authz`` for a Skype token, and call the
regional messaging service with it.

Microsoft can change any part of that without notice or deprecation. The
connector is therefore built to *degrade*, not to work: every failure here
produces ``AuthState.UNAVAILABLE`` with an explanation, and the briefing
continues without Teams. Treating this as reliable is the mistake to avoid.

The Skype token is cached because minting one costs two round trips, and it
lives in the credential store rather than a file: it is a bearer credential for
the user's entire message history, and it should not be readable by every
process running as that user.
"""

from __future__ import annotations

import base64
import json
import re
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from urllib.parse import quote, urlsplit

import httpx

from ...auth.graph_auth import GraphAuth
from ...auth.secrets import SecretStore
from ...errors import AuthError, UpstreamError
from ...events import emit
from ...net.tls import ssl_context
from ...time_utils import parse_iso

SERVICE = "teams"

# Pre-authorized at AMD -- they have to be, or teams.microsoft.com could not
# work in a browser either.
SKYPE_RESOURCE = "https://api.spaces.skype.com"
SKYPE_SCOPE = f"{SKYPE_RESOURCE}/.default offline_access"
AUTHZ_URL = "https://teams.microsoft.com/api/authsvc/v1.0/authz"

DEFAULT_MSG_BASE = "https://teams.microsoft.com/api/chatsvc/amer/v1"

CACHE_NAME = "teams.skypetoken"

# Skype tokens last roughly a day. Re-mint well before expiry so a briefing
# never fails halfway through.
EXPIRY_SKEW_S = 600.0
TIMEOUT_S = 30.0

# Per-conversation history. Kept as constants because this is the part of an
# unsupported API most likely to need adjusting after a live probe: the path
# template, the view string, and the parameter names are what the web client
# sends today, nothing more.
HISTORY_PATH = "/users/ME/conversations/{conversation_id}/messages"
HISTORY_VIEW = "msnp24Equivalent|supportsMessageProperties"
HISTORY_PAGE_SIZE_PARAM = "pageSize"
HISTORY_START_PARAM = "startTime"
# Characters left unescaped when the conversation id goes into the path.
HISTORY_ID_SAFE = ""
DEFAULT_HISTORY_PAGE_SIZE = 50
DEFAULT_HISTORY_MAX_PAGES = 3

# The Skype token's ``skypeid`` claim: "orgid:{AAD object id}".
_SKYPEID_RE = re.compile(r"(?:8:)?orgid:([0-9a-f-]{36})", re.IGNORECASE)


@dataclass(frozen=True)
class MessageHistory:
    """One conversation's history, newest first, as far back as was read.

    ``truncated`` means a page cap stopped the walk while older messages inside
    the requested range may still exist -- the caller has *some* of the window,
    not necessarily all of it.
    """

    messages: list[dict[str, Any]] = field(default_factory=list)
    truncated: bool = False
    pages: int = 0


class SkypeUnavailable(UpstreamError):
    """The unsupported path stopped working. Expected eventually, not a crash."""

    def __init__(self, detail: str) -> None:
        super().__init__(SERVICE, 0, detail)


class SkypeClient:
    def __init__(
        self, auth: GraphAuth | None = None, store: SecretStore | None = None
    ) -> None:
        self._auth = auth or GraphAuth()
        self._store = store or SecretStore()

    # -- tokens -----------------------------------------------------------

    def is_configured(self) -> bool:
        """Teams needs no setup of its own -- being signed in to Graph is it."""
        return self._auth.is_authenticated()

    def _cached(self) -> dict[str, Any]:
        return self._store.get_json(CACHE_NAME) or {}

    def session(self) -> tuple[str, str]:
        """(skype token, messaging base url), minting only when needed."""
        if self._auth.is_personal_account():
            # An earlier organizational sign-in may still have a live Teams token.
            raise SkypeUnavailable("Teams requires a work or school Microsoft account")
        cached = self._cached()
        if cached.get("expires_at", 0) - EXPIRY_SKEW_S > time.time():
            token = str(cached.get("skypetoken") or "")
            if token:
                return token, str(cached.get("messaging_base") or DEFAULT_MSG_BASE)
        return self._mint()

    def _mint(self) -> tuple[str, str]:
        # Step one: the FOCI swap. An AuthError here is a real sign-in problem
        # and is allowed to propagate as such.
        aad = self._auth.foci_token(SKYPE_SCOPE)

        # Step two: the unsupported exchange. Everything from here down is
        # wrapped, because this is the part that can vanish.
        try:
            response = httpx.post(
                AUTHZ_URL,
                headers={"Authorization": f"Bearer {aad}", "Accept": "application/json"},
                content=b"",
                verify=ssl_context(),
                timeout=TIMEOUT_S,
            )
        except httpx.HTTPError as exc:
            raise SkypeUnavailable(f"authsvc unreachable: {exc}") from exc

        if response.status_code >= 400:
            raise SkypeUnavailable(f"authsvc/authz returned HTTP {response.status_code}")

        try:
            body = response.json()
        except ValueError as exc:
            raise SkypeUnavailable("authsvc/authz returned a non-JSON body") from exc

        tokens = body.get("tokens") or {}
        skypetoken = tokens.get("skypeToken") or body.get("skypeToken") or ""
        if not skypetoken:
            raise SkypeUnavailable("authsvc/authz returned no skypeToken")

        expires_in = int(tokens.get("expiresIn") or 3600)
        messaging_base = (body.get("regionGtms") or {}).get("messagingService") or DEFAULT_MSG_BASE

        self._store.set_json(
            CACHE_NAME,
            {
                "skypetoken": skypetoken,
                "messaging_base": messaging_base,
                "expires_at": time.time() + max(expires_in - 300, 600),
            },
        )
        emit("teams.skypetoken.minted", expires_in=expires_in)
        return skypetoken, messaging_base

    def forget(self) -> None:
        self._store.delete(CACHE_NAME)

    def self_id(self) -> str | None:
        """The signed-in user's AAD object id, from the Skype token's claims.

        The payload is decoded without verification: this is our own token,
        read only for an id we would otherwise have to ask Graph for. Never
        raises and never logs the token -- None means "unknown".
        """
        try:
            token, _ = self.session()
            payload = token.split(".")[1]
            claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
            match = _SKYPEID_RE.fullmatch(str(claims.get("skypeid") or ""))
        except KeyboardInterrupt:
            raise
        except BaseException:
            return None
        return match.group(1).lower() if match else None

    # -- requests ---------------------------------------------------------

    def get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        """GET against the regional messaging service.

        ``path`` is relative to the messaging base, or an absolute URL the
        service itself handed back (a paging link). An absolute URL must point
        at the same host as the base: the request carries the Skype token, and
        a link that came out of a response body is not trusted to send it
        anywhere else.

        One retry on 401: a Skype token can be revoked before it expires, and
        re-minting is cheap compared with losing the source for a day.
        """
        skypetoken, base = self.session()
        for attempt in range(2):
            url = _resolve(base, path)
            try:
                response = httpx.get(
                    url,
                    headers={
                        "X-Skypetoken": skypetoken,
                        "Accept": "application/json",
                    },
                    params=params,
                    verify=ssl_context(),
                    timeout=TIMEOUT_S,
                )
            except httpx.HTTPError as exc:
                raise SkypeUnavailable(f"messaging service unreachable: {exc}") from exc

            if response.status_code == 401 and attempt == 0:
                self.forget()
                skypetoken, base = self._mint()
                continue

            if response.status_code >= 400:
                raise SkypeUnavailable(f"messaging service returned HTTP {response.status_code}")

            try:
                return response.json()
            except ValueError as exc:
                raise SkypeUnavailable("messaging service returned a non-JSON body") from exc

        raise SkypeUnavailable("messaging service kept rejecting the Skype token")

    def conversations(self, limit: int = 50) -> list[dict[str, Any]]:
        payload = self.get(
            "/users/ME/conversations",
            params={"view": "msnp24Equivalent", "pageSize": str(limit)},
        )
        conversations = payload.get("conversations") or []
        return [c for c in conversations if isinstance(c, dict)]

    def messages(
        self,
        conversation_id: str,
        since: datetime,
        *,
        page_size: int = DEFAULT_HISTORY_PAGE_SIZE,
        max_pages: int = DEFAULT_HISTORY_MAX_PAGES,
    ) -> MessageHistory:
        """A conversation's messages back to ``since``, newest first.

        Pages follow ``_metadata.backwardLink``. The walk stops at the first of:
        a page whose oldest message predates ``since`` (everything older is
        outside the range), a page with no backward link or no messages (the
        start of the conversation), or ``max_pages`` -- the last being the only
        case reported as truncated, and only when a further page was offered.
        Messages older than ``since`` on the final page are returned as-is;
        filtering to a window is the caller's job.
        """
        if max_pages < 1:
            return MessageHistory(truncated=True)
        path = HISTORY_PATH.format(conversation_id=quote(conversation_id, safe=HISTORY_ID_SAFE))
        params: dict[str, Any] | None = {
            "view": HISTORY_VIEW,
            HISTORY_PAGE_SIZE_PARAM: str(page_size),
            HISTORY_START_PARAM: str(int(since.timestamp() * 1000)),
        }
        collected: list[dict[str, Any]] = []
        pages = 0
        while True:
            payload = self.get(path, params=params)
            pages += 1
            if not isinstance(payload, dict):
                raise SkypeUnavailable("message history returned an unexpected body")
            page = [m for m in payload.get("messages") or [] if isinstance(m, dict)]
            collected.extend(page)

            link = str((payload.get("_metadata") or {}).get("backwardLink") or "")
            if not page or not link or _reaches_before(page, since):
                return MessageHistory(collected, truncated=False, pages=pages)
            if pages >= max_pages:
                return MessageHistory(collected, truncated=True, pages=pages)
            # The link carries its own query string.
            path, params = link, None


def composed_at(message: dict[str, Any]) -> datetime | None:
    """When a message was sent, tolerating Teams' 7-digit fractions."""
    raw = str(message.get("composetime") or message.get("originalarrivaltime") or "")
    if not raw:
        return None
    if "." in raw:
        head, _, rest = raw.partition(".")
        digits = "".join(c for c in rest if c.isdigit())[:6]
        raw = f"{head}.{digits}Z"
    try:
        return parse_iso(raw)
    except ValueError:
        return None


def _reaches_before(page: list[dict[str, Any]], since: datetime) -> bool:
    """Whether a page already goes back past ``since``.

    Judged by the oldest *dated* message rather than the last element, so an
    undated control message at the end of a page cannot end the walk early.
    """
    times = [t for t in (composed_at(m) for m in page) if t is not None]
    return bool(times) and min(times) < since


def _resolve(base: str, path: str) -> str:
    if not path.lower().startswith(("http://", "https://")):
        return f"{base}{path}"
    target, origin = urlsplit(path), urlsplit(base)
    if (target.scheme, target.netloc.lower()) != (origin.scheme, origin.netloc.lower()):
        raise SkypeUnavailable(f"refusing to follow a paging link to {target.netloc}")
    return path


def describe_failure(exc: BaseException) -> str:
    """A user-facing explanation that names the real cause.

    "Teams is broken" is unhelpful; "the unsupported internal API changed" tells
    the user this is expected and not something they can fix.
    """
    if isinstance(exc, AuthError):
        return f"Microsoft sign-in problem: {exc}"
    if isinstance(exc, SkypeUnavailable):
        return (
            f"{exc}. Teams reads use an internal API that Microsoft does not "
            "support for third parties; it can change without notice."
        )
    return f"{type(exc).__name__}: {exc}"
